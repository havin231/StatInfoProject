import csv
import hmac
import io
import json
import os
import re
import secrets
import zipfile
from datetime import datetime, date, timedelta
from flask import (
    Blueprint, render_template, url_for, flash, redirect, request,
    abort, Response, current_app, has_request_context, jsonify, send_file
)
from flask_babel import gettext as _, get_locale
from flask_login import login_required, current_user
from sqlalchemy import desc, func, or_
from sqlalchemy.orm import joinedload

from app import db, csrf
from app.models import (
    User, Subject, Page, Question, ExamResult,
    SiteInfo, Resource, SystemCommand, Tool,
    SubjectTeacher, AdminNotification, PageComment, TeacherNotification,
    Student, StudentTeacher, TeacherRequest,
    PrivateExam, PrivateQuestion, PrivateExamQuestion, PrivateExamStudent,
    GuestAccount, CommentGuest, ExamGuest, FaqItem, FooterContactItem,
    EmailSettings, EmailTemplate, EmailVerification, EmailLog,
    EmailSenderAccount, PasswordResetToken, ErrorReport, SecurityLog,
    PortalAccessToken, PortalNotification, UserFeedback, AutomationRule,
    AdminAuditLog, ExamAttemptAnswer, WeakTopicMastery, LectureProgress, EmailQueueJob,
    SubjectBookmark, Department
)
from app.forms import (
    InfoPageForm, FaqForm, RestoreBackupForm, WipeCleanForm, AutoBackupSettingsForm
)
from app.email_service import (
    get_email_settings, get_email_pool_status, send_templated_email,
    validate_real_email, log_security_event, send_daily_digests,
    process_email_queue
)
from app.routes.helpers import (
    CONTACT_TYPE_DEFAULTS, normalize_contact_url,
    get_footer_config, ensure_default_footer_contacts, log_admin_audit
)

analytics = Blueprint('analytics', __name__)


_RESULT_LOADS = (
    joinedload(ExamResult.student_record),
    joinedload(ExamResult.guest_account),
    joinedload(ExamResult.exam_guest),
    joinedload(ExamResult.page),
    joinedload(ExamResult.private_exam),
    joinedload(ExamResult.subject),
)


def _parse_date(val):
    if not val:
        return None
    for fmt in ('%Y-%m-%d', '%Y-%m-%d %H:%M:%S.%f', '%Y-%m-%d %H:%M:%S'):
        try:
            return datetime.strptime(val.strip(), fmt).date()
        except ValueError:
            continue
    return None


def _parse_dt(val, default_now=False):
    if not val:
        return datetime.utcnow() if default_now else None
    for fmt in ('%Y-%m-%d %H:%M:%S.%f', '%Y-%m-%d %H:%M:%S', '%Y-%m-%d'):
        try:
            return datetime.strptime(val.strip(), fmt)
        except ValueError:
            continue
    return datetime.utcnow() if default_now else None


def _compute_stats_payload(results_list, subjects_list, lang):
    """Build aggregated KPIs, chart datasets, gender & age breakdowns from ExamResult rows."""
    total_attempts = len(results_list)
    avg_score = round(sum(r.score for r in results_list) / total_attempts, 1) if total_attempts else 0
    pass_count = sum(1 for r in results_list if r.score >= 50)
    fail_count = total_attempts - pass_count
    final_count = sum(1 for r in results_list if r.page_id is None)
    quiz_count = total_attempts - final_count

    # Per-subject aggregation
    subj_buckets = {s.id: [] for s in subjects_list}
    for r in results_list:
        if r.subject_id in subj_buckets:
            subj_buckets[r.subject_id].append(r.score)

    chart_labels = []
    chart_values = []
    for s in subjects_list:
        scores = subj_buckets.get(s.id, [])
        if scores:
            chart_labels.append(s.display_name(lang))
            chart_values.append(round(sum(scores) / len(scores), 1))

    # Gender & Age breakdowns
    gender_counts = {'male': 0, 'female': 0, 'unknown': 0}
    age_groups = {'<18': 0, '18-22': 0, '23-30': 0, '30+': 0, 'unknown': 0}
    for r in results_list:
        g = (r.resolved_gender or '').lower()
        if g in ('male', 'female'):
            gender_counts[g] += 1
        else:
            gender_counts['unknown'] += 1

        age = r.taker_age
        if age is None:
            age_groups['unknown'] += 1
        elif age < 18:
            age_groups['<18'] += 1
        elif age <= 22:
            age_groups['18-22'] += 1
        elif age <= 30:
            age_groups['23-30'] += 1
        else:
            age_groups['30+'] += 1

    return {
        'total_attempts': total_attempts,
        'avg_score': avg_score,
        'pass_count': pass_count,
        'fail_count': fail_count,
        'final_count': final_count,
        'quiz_count': quiz_count,
        'chart_labels': chart_labels,
        'chart_values': chart_values,
        'gender_counts': gender_counts,
        'age_groups': age_groups,
    }


def _student_stats_rows(students_list, results_list):
    """Aggregate attempts and average scores per Student record (including linked Guest history)."""
    by_sid = {}
    by_gid = {}
    for r in results_list:
        if r.student_record_id:
            by_sid.setdefault(r.student_record_id, []).append(r)
        if r.guest_account_id:
            by_gid.setdefault(r.guest_account_id, []).append(r)

    rows = []
    for stu in students_list:
        seen_ids = set()
        stu_res = []
        for r in by_sid.get(stu.id, []):
            if r.id not in seen_ids:
                seen_ids.add(r.id)
                stu_res.append(r)
        if stu.linked_guest_account_id:
            for r in by_gid.get(stu.linked_guest_account_id, []):
                if r.id not in seen_ids:
                    seen_ids.add(r.id)
                    stu_res.append(r)
        stu_res.sort(key=lambda x: x.date_submitted or datetime.min, reverse=True)
        attempts = len(stu_res)
        avg = round(sum(r.score for r in stu_res) / attempts, 1) if attempts else None
        rows.append({
            'student': stu,
            'attempts': attempts,
            'avg_score': avg,
            'last_date': stu_res[0].date_submitted if stu_res else None
        })
    return rows


# ==============================================================================
# SECTION 11: TEACHER & ADMIN STATISTICS PAGES (v0.9.0)
# ==============================================================================

@analytics.route('/teacher/analytics')
@login_required
def teacher_analytics():
    """Redirect legacy analytics route to the new Teacher Statistics page."""
    return redirect(url_for('analytics.teacher_stats'))


def _compute_learning_and_weak_stats(subject_ids, lang='en', include_student_details=False):
    """Compute Weak Topics Insights and Lecture Reading Progress metrics scoped to subject_ids."""
    if not subject_ids:
        return {
            'weak_summary': {'total_entries': 0, 'unmastered': 0, 'mastered': 0, 'mastery_rate': 0},
            'weak_top_questions': [],
            'lecture_progress_rows': [],
            'student_progress_details': [],
        }

    wt_rows = (
        WeakTopicMastery.query
        .options(joinedload(WeakTopicMastery.question), joinedload(WeakTopicMastery.subject))
        .filter(WeakTopicMastery.subject_id.in_(subject_ids))
        .all()
    )
    total_wt = len(wt_rows)
    mastered_wt = sum(1 for w in wt_rows if w.is_mastered)
    unmastered_wt = total_wt - mastered_wt
    mastery_rate = round((mastered_wt / total_wt) * 100, 1) if total_wt > 0 else 0

    q_agg = {}
    for w in wt_rows:
        if not w.question:
            continue
        bucket = q_agg.setdefault(w.question_id, {
            'question': w.question,
            'subject_name': w.subject.display_name(lang) if w.subject else '',
            'total_misses': 0,
            'active_learners': 0,
        })
        bucket['total_misses'] += int(w.miss_count or 1)
        if not w.is_mastered:
            bucket['active_learners'] += 1

    weak_top_questions = sorted(
        q_agg.values(),
        key=lambda x: (-x['active_learners'], -x['total_misses'])
    )[:10]

    pages_in_scope = Page.query.options(joinedload(Page.subject)).filter(Page.subject_id.in_(subject_ids)).all()
    lp_rows = LectureProgress.query.filter(LectureProgress.subject_id.in_(subject_ids)).all()
    lp_by_page = {}
    for lp in lp_rows:
        b = lp_by_page.setdefault(lp.page_id, {'completed': 0, 'bookmarked': 0})
        if lp.is_completed:
            b['completed'] += 1
        if lp.is_bookmarked:
            b['bookmarked'] += 1

    lecture_progress_rows = []
    for p in pages_in_scope:
        counts = lp_by_page.get(p.id, {'completed': 0, 'bookmarked': 0})
        lecture_progress_rows.append({
            'page': p,
            'subject_name': p.subject.display_name(lang) if p.subject else '',
            'completed_count': counts['completed'],
            'bookmarked_count': counts['bookmarked'],
        })

    student_progress_details = []
    if include_student_details:
        stu_lp = {}
        for lp in lp_rows:
            sb = stu_lp.setdefault(lp.student_record_id, {'completed': 0, 'bookmarked': 0, 'weak': 0})
            if lp.is_completed:
                sb['completed'] += 1
            if lp.is_bookmarked:
                sb['bookmarked'] += 1
        for w in wt_rows:
            if not w.is_mastered:
                sb = stu_lp.setdefault(w.student_record_id, {'completed': 0, 'bookmarked': 0, 'weak': 0})
                sb['weak'] += 1
        if stu_lp:
            stus = {s.id: s for s in Student.query.filter(Student.id.in_(list(stu_lp.keys()))).all()}
            for sid, metrics in stu_lp.items():
                st_obj = stus.get(sid)
                if st_obj:
                    student_progress_details.append({
                        'student': st_obj,
                        'completed': metrics['completed'],
                        'bookmarked': metrics['bookmarked'],
                        'weak_active': metrics['weak'],
                    })
            student_progress_details.sort(key=lambda x: (-x['completed'], -x['weak_active']))

    return {
        'weak_summary': {
            'total_entries': total_wt,
            'unmastered': unmastered_wt,
            'mastered': mastered_wt,
            'mastery_rate': mastery_rate,
        },
        'weak_top_questions': weak_top_questions,
        'lecture_progress_rows': lecture_progress_rows,
        'student_progress_details': student_progress_details[:50],
    }


def _compute_question_insights(subject_ids, lang='en', q_subject_id=None, q_page_id=None, q_private_exam_id=None):
    """Compute per-question difficulty (Easy/Medium/Hard from 1+ attempt) & A/B/C/D distractor stats."""
    if not subject_ids:
        return {
            'question_insights': [],
            'qi_pages': [],
            'qi_private_exams': [],
            'q_subject_id': q_subject_id,
            'q_page_id': q_page_id,
            'q_private_exam_id': q_private_exam_id,
        }

    qi_pages = (
        Page.query.options(joinedload(Page.subject))
        .filter(Page.subject_id.in_(subject_ids))
        .order_by(Page.title.asc())
        .all()
    )
    qi_private_exams = (
        PrivateExam.query.options(joinedload(PrivateExam.subject))
        .filter(PrivateExam.subject_id.in_(subject_ids))
        .order_by(PrivateExam.title.asc())
        .all()
    )

    target_sids = [q_subject_id] if (q_subject_id and q_subject_id in subject_ids) else subject_ids
    ans_query = (
        db.session.query(ExamAttemptAnswer, ExamResult)
        .join(ExamResult, ExamAttemptAnswer.exam_result_id == ExamResult.id)
        .filter(ExamResult.subject_id.in_(target_sids))
    )
    if q_private_exam_id:
        ans_query = ans_query.filter(ExamResult.private_exam_id == q_private_exam_id)

    pairs = ans_query.all()
    pub_qids = {ans.question_id for ans, _res in pairs if ans.question_id}
    priv_qids = {ans.private_question_id for ans, _res in pairs if ans.private_question_id}

    pub_map = (
        {
            q.id: q
            for q in Question.query.options(joinedload(Question.subject), joinedload(Question.page))
            .filter(Question.id.in_(list(pub_qids)))
            .all()
        }
        if pub_qids else {}
    )
    priv_map = (
        {
            pq.id: pq
            for pq in PrivateQuestion.query.options(joinedload(PrivateQuestion.subject))
            .filter(PrivateQuestion.id.in_(list(priv_qids)))
            .all()
        }
        if priv_qids else {}
    )
    priv_exam_map = {pe.id: pe for pe in qi_private_exams}

    buckets = {}
    for ans, res in pairs:
        if ans.question_id and ans.question_id in pub_map:
            q_obj = pub_map[ans.question_id]
            if q_page_id and q_obj.page_id != q_page_id and res.page_id != q_page_id:
                continue
            key = ('public', q_obj.id)
            source_type = 'public'
            context_label = q_obj.page.display_title(lang) if q_obj.page else _('Final Exam')
        elif ans.private_question_id and ans.private_question_id in priv_map:
            if q_page_id:
                continue
            q_obj = priv_map[ans.private_question_id]
            key = ('private', q_obj.id)
            source_type = 'private'
            pe_obj = priv_exam_map.get(res.private_exam_id) if res.private_exam_id else None
            context_label = pe_obj.display_title(lang) if pe_obj else _('Hidden Exam')
        else:
            continue

        b = buckets.setdefault(key, {
            'question': q_obj,
            'source_type': source_type,
            'subject_name': q_obj.subject.display_name(lang) if q_obj.subject else '',
            'context_label': context_label,
            'attempts': 0,
            'correct': 0,
            'opt_counts': {'A': 0, 'B': 0, 'C': 0, 'D': 0, 'blank': 0},
        })
        b['attempts'] += 1
        if ans.is_correct:
            b['correct'] += 1
        sel = (ans.selected_option or '').strip().upper()
        if sel in ('A', 'B', 'C', 'D'):
            b['opt_counts'][sel] += 1
        else:
            b['opt_counts']['blank'] += 1

    insights = []
    for _key, b in buckets.items():
        att = b['attempts']
        if att < 1:
            continue
        q_obj = b['question']
        correct_pct = round((b['correct'] / att) * 100, 1)
        if correct_pct >= 70.0:
            diff_level = 'easy'
            diff_label = _('Easy')
        elif correct_pct >= 40.0:
            diff_level = 'medium'
            diff_label = _('Medium')
        else:
            diff_level = 'hard'
            diff_label = _('Hard')

        opt_pcts = {
            opt: round((b['opt_counts'][opt] / att) * 100, 1)
            for opt in ('A', 'B', 'C', 'D')
        }
        wrong_opts = [
            (opt, b['opt_counts'][opt], opt_pcts[opt])
            for opt in ('A', 'B', 'C', 'D')
            if opt != q_obj.correct_answer and b['opt_counts'][opt] > 0
        ]
        wrong_opts.sort(key=lambda t: (-t[1], t[0]))
        top_distractor = wrong_opts[0][0] if wrong_opts else None
        top_distractor_pct = wrong_opts[0][2] if wrong_opts else 0.0

        insights.append({
            'id': q_obj.id,
            'question': q_obj,
            'source_type': b['source_type'],
            'subject_name': b['subject_name'],
            'context_label': b['context_label'],
            'attempts': att,
            'correct_count': b['correct'],
            'correct_pct': correct_pct,
            'difficulty': diff_level,
            'difficulty_label': diff_label,
            'opt_counts': b['opt_counts'],
            'opt_pcts': opt_pcts,
            'top_distractor': top_distractor,
            'top_distractor_pct': top_distractor_pct,
        })

    insights.sort(key=lambda x: (x['correct_pct'], -x['attempts']))
    return {
        'question_insights': insights,
        'qi_pages': qi_pages,
        'qi_private_exams': qi_private_exams,
        'q_subject_id': q_subject_id,
        'q_page_id': q_page_id,
        'q_private_exam_id': q_private_exam_id,
    }


def _compute_trend_and_cohort_charts(results, lang='en', granularity='weekly', include_teacher_cohorts=False):
    """Build Daily/Weekly/Monthly/All-Time trend datasets, score histogram, and cohort comparison charts."""
    gran = (granularity or 'weekly').strip().lower()
    if gran not in ('daily', 'weekly', 'monthly', 'all'):
        gran = 'weekly'

    now_d = datetime.utcnow().date()
    bucket_keys = []
    bucket_labels = []

    def _add_months(ym_year, ym_month, delta):
        idx = ym_year * 12 + (ym_month - 1) + delta
        return idx // 12, (idx % 12) + 1

    if gran == 'daily':
        for offset in range(29, -1, -1):
            d = now_d - timedelta(days=offset)
            bucket_keys.append(d.strftime('%Y-%m-%d'))
            bucket_labels.append(d.strftime('%m-%d'))
        def _key_fn(dt):
            return dt.date().strftime('%Y-%m-%d')
    elif gran == 'weekly':
        cur_mon = now_d - timedelta(days=now_d.weekday())
        for w_off in range(11, -1, -1):
            wk = cur_mon - timedelta(weeks=w_off)
            iso = wk.isocalendar()
            bucket_keys.append(f"{iso[0]}-W{iso[1]:02d}")
            bucket_labels.append(wk.strftime('%m/%d'))
        def _key_fn(dt):
            d = dt.date()
            mon = d - timedelta(days=d.weekday())
            iso = mon.isocalendar()
            return f"{iso[0]}-W{iso[1]:02d}"
    else:
        # monthly (last 12m) OR all (every month spanned by results)
        if gran == 'all':
            dated = [r.date_submitted for r in results if r.date_submitted]
            if dated:
                min_dt = min(dated)
                max_dt = max(max(dated), datetime.utcnow())
                cur_y, cur_m = min_dt.year, min_dt.month
                end_idx = max_dt.year * 12 + (max_dt.month - 1)
                while (cur_y * 12 + (cur_m - 1)) <= end_idx:
                    ym = f"{cur_y:04d}-{cur_m:02d}"
                    bucket_keys.append(ym)
                    bucket_labels.append(ym)
                    cur_y, cur_m = _add_months(cur_y, cur_m, 1)
            else:
                for offset in range(5, -1, -1):
                    y, m = _add_months(now_d.year, now_d.month, -offset)
                    ym = f"{y:04d}-{m:02d}"
                    bucket_keys.append(ym)
                    bucket_labels.append(ym)
        else:
            for offset in range(11, -1, -1):
                y, m = _add_months(now_d.year, now_d.month, -offset)
                ym = f"{y:04d}-{m:02d}"
                bucket_keys.append(ym)
                bucket_labels.append(ym)
        def _key_fn(dt):
            return dt.strftime('%Y-%m')

    buckets = {k: [] for k in bucket_keys}
    dist_bins = [0, 0, 0, 0]  # 0-49, 50-69, 70-89, 90-100
    for r in results:
        sc = int(r.score or 0)
        if sc < 50:
            dist_bins[0] += 1
        elif sc < 70:
            dist_bins[1] += 1
        elif sc < 90:
            dist_bins[2] += 1
        else:
            dist_bins[3] += 1
        if r.date_submitted:
            k = _key_fn(r.date_submitted)
            if k in buckets:
                buckets[k].append(sc)

    trend_avg_scores = []
    trend_pass_rates = []
    trend_volumes = []
    for k in bucket_keys:
        vals = buckets[k]
        if vals:
            trend_avg_scores.append(round(sum(vals) / len(vals), 1))
            trend_pass_rates.append(round((sum(1 for v in vals if v >= 50) / len(vals)) * 100, 1))
            trend_volumes.append(len(vals))
        else:
            trend_avg_scores.append(None)
            trend_pass_rates.append(None)
            trend_volumes.append(0)

    # Cohort Comparison: Departments across student attempts + optional Teacher Roster Cohorts (Admin only)
    dept_map = {}
    for r in results:
        if r.student_record:
            d_lbl = r.student_record.display_department(lang) or _('Unspecified')
            dept_map.setdefault(d_lbl, []).append(int(r.score or 0))
    dept_sorted = sorted(dept_map.items(), key=lambda kv: (-round(sum(kv[1]) / len(kv[1]), 1), kv[0]))
    dept_chart_labels = [kv[0] for kv in dept_sorted]
    dept_chart_avgs = [round(sum(kv[1]) / len(kv[1]), 1) for kv in dept_sorted]
    dept_chart_attempts = [len(kv[1]) for kv in dept_sorted]

    cohort_labels = list(dept_chart_labels)
    cohort_avg_scores = list(dept_chart_avgs)
    cohort_attempts = list(dept_chart_attempts)
    cohort_mode = 'department'

    if include_teacher_cohorts:
        cohort_mode = 'teacher'
        st_links = (
            StudentTeacher.query
            .options(joinedload(StudentTeacher.teacher), joinedload(StudentTeacher.student))
            .all()
        )
        t_names = {}
        stu_to_teachers = {}
        guest_to_teachers = {}
        for lk in st_links:
            if not lk.teacher:
                continue
            t_names[lk.teacher_id] = lk.teacher.display_name(lang)
            stu_to_teachers.setdefault(lk.student_id, set()).add(lk.teacher_id)
            if lk.student and lk.student.linked_guest_account_id:
                guest_to_teachers.setdefault(lk.student.linked_guest_account_id, set()).add(lk.teacher_id)

        t_scores = {tid: [] for tid in t_names}
        for r in results:
            matched_tids = set()
            if r.student_record_id and r.student_record_id in stu_to_teachers:
                matched_tids.update(stu_to_teachers[r.student_record_id])
            elif r.guest_account_id and r.guest_account_id in guest_to_teachers:
                matched_tids.update(guest_to_teachers[r.guest_account_id])
            for tid in matched_tids:
                t_scores[tid].append(int(r.score or 0))

        t_rows = [
            (t_names[tid], round(sum(scs) / len(scs), 1), len(scs))
            for tid, scs in t_scores.items()
            if scs
        ]
        t_rows.sort(key=lambda x: (-x[1], -x[2]))
        cohort_labels = [x[0] for x in t_rows]
        cohort_avg_scores = [x[1] for x in t_rows]
        cohort_attempts = [x[2] for x in t_rows]

    return {
        'granularity': gran,
        'trend_labels': bucket_labels,
        'trend_avg_scores': trend_avg_scores,
        'trend_pass_rates': trend_pass_rates,
        'trend_volumes': trend_volumes,
        'score_dist_labels': ['0–49%', '50–69%', '70–89%', '90–100%'],
        'score_dist_values': dist_bins,
        'cohort_mode': cohort_mode,
        'cohort_labels': cohort_labels,
        'cohort_avg_scores': cohort_avg_scores,
        'cohort_attempts': cohort_attempts,
        'dept_chart_labels': dept_chart_labels,
        'dept_chart_avgs': dept_chart_avgs,
        'dept_chart_attempts': dept_chart_attempts,
    }


@analytics.route('/teacher/stats')
@login_required
def teacher_stats():
    """
    TEACHER-SCOPED STATISTICS PAGE (View-Only Subject Picker)
    Shows the teacher's assigned subjects and linked students (Admins can pass ?teacher_id=).
    """
    lang = get_locale().language
    req_tid = request.args.get('teacher_id', type=int)
    if req_tid and current_user.is_admin:
        target_teacher = User.query.get_or_404(req_tid)
    else:
        target_teacher = current_user

    assignments = SubjectTeacher.query.filter_by(teacher_id=target_teacher.id).all()
    teacher_subjects = [a.subject for a in assignments if a.subject]
    allowed_ids = [s.id for s in teacher_subjects]

    selected_ids = [sid for sid in request.args.getlist('subjects', type=int) if sid in allowed_ids]
    active_ids = selected_ids if selected_ids else allowed_ids
    active_subjects = [s for s in teacher_subjects if s.id in active_ids]

    if active_ids:
        results = ExamResult.query.options(*_RESULT_LOADS).filter(
            ExamResult.subject_id.in_(active_ids)
        ).order_by(ExamResult.date_submitted.desc()).all()
    else:
        results = []

    my_students = Student.query.join(StudentTeacher).filter(
        StudentTeacher.teacher_id == target_teacher.id,
        Student.is_student == True,
    ).order_by(Student.name_en.asc()).all()

    payload = _compute_stats_payload(results, active_subjects, lang)
    student_rows = _student_stats_rows(my_students, results)
    learning_stats = _compute_learning_and_weak_stats(active_ids, lang, include_student_details=False)

    active_tab = (request.args.get('tab') or 'overview').strip().lower()
    if active_tab not in ('overview', 'questions'):
        active_tab = 'overview'
    granularity = request.args.get('granularity', 'weekly')
    q_subject_id = request.args.get('q_subject_id', type=int)
    q_page_id = request.args.get('q_page_id', type=int)
    q_private_exam_id = request.args.get('q_private_exam_id', type=int)

    trend_cohort = _compute_trend_and_cohort_charts(
        results, lang=lang, granularity=granularity, include_teacher_cohorts=False
    )
    question_analytics = _compute_question_insights(
        active_ids, lang=lang, q_subject_id=q_subject_id, q_page_id=q_page_id, q_private_exam_id=q_private_exam_id
    )

    return render_template(
        'teacher/stats.html',
        all_subjects=teacher_subjects,
        selected_ids=active_ids,
        results=results,
        student_rows=student_rows,
        inspected_teacher=target_teacher if target_teacher.id != current_user.id else None,
        active_tab=active_tab,
        **payload,
        **learning_stats,
        **trend_cohort,
        **question_analytics,
    )


def _compute_department_stats(selected_dept_id=None, lang='en'):
    """Compute per-Department KPIs and (optionally) detailed Teacher/Subject/Student breakdown for selected_dept_id."""
    departments = Department.query.order_by(Department.name_en.asc()).all()
    all_rows = []
    selected_detail = None

    for d in departments:
        teachers = User.query.filter_by(department_id=d.id).order_by(User.username.asc()).all()
        t_ids = [t.id for t in teachers]
        students = Student.query.filter_by(is_student=True, department_id=d.id).order_by(Student.name_en.asc()).all()
        s_ids = [s.id for s in students]

        co_sub_ids = {
            r[0] for r in SubjectTeacher.query.with_entities(SubjectTeacher.subject_id)
            .filter(SubjectTeacher.teacher_id.in_(t_ids)).all()
        } if t_ids else set()
        subjects = Subject.query.filter(
            (Subject.department_id == d.id)
            | (Subject.teacher_id.in_(t_ids) if t_ids else False)
            | (Subject.id.in_(list(co_sub_ids)) if co_sub_ids else False)
        ).order_by(Subject.name.asc()).all()
        sub_ids = [sub.id for sub in subjects]

        lectures_count = Page.query.filter(Page.subject_id.in_(sub_ids)).count() if sub_ids else 0

        if s_ids:
            results = ExamResult.query.filter(ExamResult.student_record_id.in_(s_ids)).all()
        elif sub_ids:
            results = ExamResult.query.filter(ExamResult.subject_id.in_(sub_ids)).all()
        else:
            results = []

        att_cnt = len(results)
        avg_sc = round(sum(r.score for r in results) / att_cnt, 1) if att_cnt else 0.0
        pass_cnt = sum(1 for r in results if r.score >= 50)
        pass_rt = round((pass_cnt / att_cnt) * 100.0, 1) if att_cnt else 0.0

        lp_completed = LectureProgress.query.filter(
            LectureProgress.student_record_id.in_(s_ids),
            LectureProgress.is_completed.is_(True),
        ).count() if s_ids else 0
        lp_bookmarked = LectureProgress.query.filter(
            LectureProgress.student_record_id.in_(s_ids),
            LectureProgress.is_bookmarked.is_(True),
        ).count() if s_ids else 0
        weak_pending = WeakTopicMastery.query.filter(
            WeakTopicMastery.student_record_id.in_(s_ids),
            WeakTopicMastery.is_mastered.is_(False),
        ).count() if s_ids else 0
        weak_mastered = WeakTopicMastery.query.filter(
            WeakTopicMastery.student_record_id.in_(s_ids),
            WeakTopicMastery.is_mastered.is_(True),
        ).count() if s_ids else 0

        summary = {
            'dept': d,
            'teachers_count': len(teachers),
            'students_count': len(students),
            'subjects_count': len(subjects),
            'lectures_count': lectures_count,
            'attempts_count': att_cnt,
            'avg_score': avg_sc,
            'pass_rate': pass_rt,
            'completed_lectures': lp_completed,
            'bookmarked_lectures': lp_bookmarked,
            'weak_pending': weak_pending,
            'weak_mastered': weak_mastered,
        }
        all_rows.append(summary)

        if selected_dept_id and d.id == selected_dept_id:
            t_detail = []
            for t in teachers:
                t_co = {
                    r[0] for r in SubjectTeacher.query.with_entities(SubjectTeacher.subject_id)
                    .filter_by(teacher_id=t.id).all()
                }
                t_subs = Subject.query.filter(
                    (Subject.teacher_id == t.id) | (Subject.id.in_(list(t_co)) if t_co else False)
                ).count()
                t_detail.append({'teacher': t, 'subjects_count': t_subs})

            sub_detail = []
            for sub in subjects:
                sub_lecs = Page.query.filter_by(subject_id=sub.id).count()
                sub_res = [r for r in results if r.subject_id == sub.id] if s_ids else ExamResult.query.filter_by(subject_id=sub.id).all()
                sr_cnt = len(sub_res)
                sr_avg = round(sum(r.score for r in sub_res) / sr_cnt, 1) if sr_cnt else 0.0
                sr_pass = round((sum(1 for r in sub_res if r.score >= 50) / sr_cnt) * 100.0, 1) if sr_cnt else 0.0
                sub_detail.append({
                    'subject': sub,
                    'lectures_count': sub_lecs,
                    'attempts': sr_cnt,
                    'avg_score': sr_avg,
                    'pass_rate': sr_pass,
                })

            stu_detail = []
            lp_by_stu = {}
            if s_ids:
                for lp in LectureProgress.query.filter(LectureProgress.student_record_id.in_(s_ids)).all():
                    b = lp_by_stu.setdefault(lp.student_record_id, [0, 0])
                    if lp.is_completed:
                        b[0] += 1
                    if lp.is_bookmarked:
                        b[1] += 1
            weak_by_stu = {}
            if s_ids:
                for wm in WeakTopicMastery.query.filter(
                    WeakTopicMastery.student_record_id.in_(s_ids),
                    WeakTopicMastery.is_mastered.is_(False),
                ).all():
                    weak_by_stu[wm.student_record_id] = weak_by_stu.get(wm.student_record_id, 0) + 1

            for stu in students:
                stu_res = [r for r in results if r.student_record_id == stu.id]
                sc = len(stu_res)
                s_avg = round(sum(r.score for r in stu_res) / sc, 1) if sc else 0.0
                lc_cnt, lb_cnt = lp_by_stu.get(stu.id, [0, 0])
                stu_detail.append({
                    'student': stu,
                    'attempts': sc,
                    'avg_score': s_avg,
                    'completed': lc_cnt,
                    'bookmarked': lb_cnt,
                    'weak_active': weak_by_stu.get(stu.id, 0),
                })

            selected_detail = {
                'summary': summary,
                'teachers': t_detail,
                'subjects': sub_detail,
                'students': stu_detail,
            }

    return all_rows, selected_detail


def _filtered_admin_results_and_context():
    lang = get_locale().language
    all_subjects = Subject.query.order_by(Subject.name.asc()).all()
    all_teachers = User.query.order_by(User.username.asc()).all()

    selected_ids = [sid for sid in request.args.getlist('subjects', type=int)]
    valid_sids = {s.id for s in all_subjects}
    selected_ids = [sid for sid in selected_ids if sid in valid_sids]

    teacher_id = request.args.get('teacher_id', type=int)
    gender_filter = (request.args.get('gender') or 'all').strip().lower()
    taker_type = (request.args.get('taker_type') or 'all').strip().lower()
    exam_type = (request.args.get('exam_type') or 'all').strip().lower()
    dept_filter = (request.args.get('department') or '').strip().lower()

    active_subjects = [s for s in all_subjects if s.id in selected_ids] if selected_ids else list(all_subjects)
    if teacher_id:
        t_sub_ids = {st.subject_id for st in SubjectTeacher.query.filter_by(teacher_id=teacher_id).all()}
        active_subjects = [s for s in active_subjects if s.id in t_sub_ids or s.teacher_id == teacher_id]

    active_ids = [s.id for s in active_subjects]
    query = ExamResult.query.options(*_RESULT_LOADS)
    if active_ids:
        query = query.filter(ExamResult.subject_id.in_(active_ids))
    else:
        query = query.filter(db.literal(False))

    if exam_type == 'final':
        query = query.filter(ExamResult.page_id.is_(None), ExamResult.private_exam_id.is_(None))
    elif exam_type == 'quiz':
        query = query.filter(ExamResult.page_id.isnot(None))
    elif exam_type == 'private':
        query = query.filter(ExamResult.private_exam_id.isnot(None))

    if taker_type == 'student':
        query = query.filter(ExamResult.student_record.has(Student.is_student == True))
    elif taker_type == 'guest':
        query = query.filter(or_(
            ExamResult.student_record_id.is_(None),
            ExamResult.student_record.has(Student.is_student == False),
        ))

    raw_results = query.order_by(ExamResult.date_submitted.desc()).all()

    # Apply resolved demographic & department filters cleanly
    filtered_results = []
    for r in raw_results:
        if gender_filter in ('male', 'female') and (r.resolved_gender or '').lower() != gender_filter:
            continue
        if dept_filter:
            if not r.student_record:
                continue
            d_en = (r.student_record.department_en or '').lower()
            d_ku = (r.student_record.department_ku or '').lower()
            if dept_filter not in d_en and dept_filter not in d_ku:
                continue
        filtered_results.append(r)

    all_students = Student.query.filter_by(is_student=True).order_by(Student.name_en.asc()).all()
    if dept_filter:
        all_students = [
            s for s in all_students
            if dept_filter in (s.department_en or '').lower() or dept_filter in (s.department_ku or '').lower()
        ]
    if gender_filter in ('male', 'female'):
        all_students = [s for s in all_students if (s.gender or '').lower() == gender_filter]

    payload = _compute_stats_payload(filtered_results, active_subjects, lang)
    student_rows = _student_stats_rows(all_students, filtered_results)
    learning_stats = _compute_learning_and_weak_stats(active_ids, lang, include_student_details=True)

    active_tab = (request.args.get('tab') or 'overview').strip().lower()
    if active_tab not in ('overview', 'questions', 'departments'):
        active_tab = 'overview'
    dept_stats_id = request.args.get('dept_stats_id', type=int)
    department_stats_rows, selected_dept_detail = _compute_department_stats(
        selected_dept_id=dept_stats_id, lang=lang
    )
    granularity = request.args.get('granularity', 'weekly')
    q_subject_id = request.args.get('q_subject_id', type=int)
    q_page_id = request.args.get('q_page_id', type=int)
    q_private_exam_id = request.args.get('q_private_exam_id', type=int)

    trend_cohort = _compute_trend_and_cohort_charts(
        filtered_results, lang=lang, granularity=granularity, include_teacher_cohorts=True
    )
    question_analytics = _compute_question_insights(
        active_ids, lang=lang, q_subject_id=q_subject_id, q_page_id=q_page_id, q_private_exam_id=q_private_exam_id
    )

    # Department averages across student attempts
    dept_buckets = {}
    for r in filtered_results:
        if r.student_record:
            d_name = r.student_record.display_department(lang)
            dept_buckets.setdefault(d_name, []).append(r.score)
    dept_stats = [
        {'name': d, 'attempts': len(scores), 'avg': round(sum(scores) / len(scores), 1)}
        for d, scores in sorted(dept_buckets.items())
    ]

    return {
        'all_subjects': all_subjects,
        'all_teachers': all_teachers,
        'selected_ids': active_ids if selected_ids else [s.id for s in all_subjects],
        'teacher_id': teacher_id,
        'gender_filter': gender_filter,
        'taker_type': taker_type,
        'exam_type': exam_type,
        'department_filter': request.args.get('department', ''),
        'results': filtered_results,
        'student_rows': student_rows,
        'dept_stats': dept_stats,
        'department_stats_rows': department_stats_rows,
        'dept_stats_id': dept_stats_id,
        'selected_dept_detail': selected_dept_detail,
        'active_tab': active_tab,
        **payload,
        **learning_stats,
        **trend_cohort,
        **question_analytics,
    }


@analytics.route('/admin/stats')
@login_required
def admin_stats():
    """ADMIN FULL GRANULAR STATISTICS PAGE."""
    if not current_user.is_admin:
        abort(403)
    ctx = _filtered_admin_results_and_context()
    return render_template('admin/stats.html', **ctx)


@analytics.route('/admin/stats/export')
@login_required
def export_admin_stats():
    """Export filtered Admin statistics attempt log as UTF-8 BOM CSV."""
    if not current_user.is_admin:
        abort(403)
    ctx = _filtered_admin_results_and_context()
    s_obj = io.StringIO()
    s_obj.write('\ufeff')
    w = csv.writer(s_obj, quoting=csv.QUOTE_ALL)
    w.writerow([
        'Attempt_ID', 'Date_Submitted', 'Subject', 'Exam_Type', 'Lecture_Title',
        'Taker_Type', 'Student_Code', 'Email', 'Name_EN', 'Name_KU', 'Department_EN',
        'Department_KU', 'Gender', 'Birth_Date', 'Age', 'Correct', 'Total', 'Score_Percent'
    ])
    for r in ctx['results']:
        stu = r.student_record
        ga = r.guest_account
        eg = r.exam_guest
        if r.private_exam:
            ex_label = f"Hidden: {r.private_exam.title}"
        elif r.page_id:
            ex_label = 'Lecture Quiz'
        else:
            ex_label = 'Final Exam'
        w.writerow([
            r.id,
            r.date_submitted.strftime('%Y-%m-%d %H:%M:%S') if r.date_submitted else '',
            r.subject.name if r.subject else '',
            ex_label,
            r.page.title if r.page else (r.private_exam.title if r.private_exam else ''),
            'Student' if (stu and stu.is_student) else ('Guest' if stu else ('Guest Code' if (ga or eg) else 'Guest')),
            stu.student_code if stu else (ga.guest_code if ga else (eg.guest_code if eg else '')),
            r.taker_email or (ga.email if ga else ''),
            stu.name_en if stu else (r.taker_name or 'Anonymous'),
            stu.name_ku if stu else '',
            stu.department_en if stu else '',
            stu.department_ku if stu else '',
            r.resolved_gender or '',
            (stu.birth_date if stu else r.taker_birth_date) or '',
            r.taker_age if r.taker_age is not None else '',
            r.correct_count if r.correct_count is not None else '',
            r.total_questions if r.total_questions is not None else '',
            r.score
        ])
    ts = datetime.now().strftime('%Y_%m_%d_%H%M')
    return Response(
        s_obj.getvalue(),
        mimetype='text/csv',
        headers={'Content-Disposition': f'attachment;filename=StatInfo_Stats_{ts}.csv'}
    )


@analytics.route('/admin/stats/questions/export')
@login_required
def export_admin_question_insights():
    """Export Admin Question Difficulty & Distractor Analytics as UTF-8 BOM CSV (Admin only)."""
    if not current_user.is_admin:
        abort(403)
    ctx = _filtered_admin_results_and_context()
    lang = get_locale().language

    s_obj = io.StringIO()
    s_obj.write('\ufeff')
    w = csv.writer(s_obj, quoting=csv.QUOTE_ALL)
    w.writerow([
        'Source', 'Question_ID', 'Subject', 'Lecture_Or_Exam', 'Question_Text',
        'Correct_Option', 'Attempts', 'Correct_Count', 'Correct_Pct', 'Difficulty',
        'Pct_A', 'Pct_B', 'Pct_C', 'Pct_D', 'Top_Distractor', 'Top_Distractor_Pct'
    ])
    for item in ctx['question_insights']:
        q_obj = item['question']
        w.writerow([
            'Private' if item['source_type'] == 'private' else 'Public',
            item['id'],
            item['subject_name'],
            item['context_label'],
            q_obj.get_text(lang) if q_obj else '',
            q_obj.correct_answer if q_obj else '',
            item['attempts'],
            item['correct_count'],
            item['correct_pct'],
            item['difficulty'].capitalize(),
            item['opt_pcts']['A'],
            item['opt_pcts']['B'],
            item['opt_pcts']['C'],
            item['opt_pcts']['D'],
            item['top_distractor'] or '',
            item['top_distractor_pct'] if item['top_distractor'] else '',
        ])
    ts = datetime.now().strftime('%Y_%m_%d_%H%M')
    return Response(
        s_obj.getvalue(),
        mimetype='text/csv',
        headers={'Content-Disposition': f'attachment;filename=StatInfo_Question_Insights_{ts}.csv'}
    )


@analytics.route('/admin/stats/departments/export')
@login_required
def export_admin_department_stats():
    """Export all Departments summary OR detailed breakdown for a selected Department as UTF-8-SIG CSV."""
    if not current_user.is_admin:
        abort(403)

    dept_stats_id = request.args.get('dept_stats_id', type=int) or request.args.get('department_id', type=int)
    lang = get_locale().language
    all_rows, detail = _compute_department_stats(selected_dept_id=dept_stats_id, lang=lang)

    s_obj = io.StringIO()
    s_obj.write('\ufeff')
    w = csv.writer(s_obj, quoting=csv.QUOTE_ALL)

    if detail:
        sd = detail['summary']
        d = sd['dept']
        w.writerow([
            'Section', 'Department_EN', 'Department_KU', 'Name_Or_Title', 'Code_Or_Email',
            'Secondary', 'Attempts', 'Avg_Score_Pct', 'Pass_Rate_Pct',
            'Completed_Lectures', 'Bookmarked_Lectures', 'Active_Weak_Topics'
        ])
        w.writerow([
            'Department Summary', d.name_en, d.name_ku or '', d.name_en, f'ID:{d.id}',
            f"Teachers:{sd['teachers_count']} | Students:{sd['students_count']} | Subjects:{sd['subjects_count']}",
            sd['attempts_count'], sd['avg_score'], sd['pass_rate'],
            sd['completed_lectures'], sd['bookmarked_lectures'], sd['weak_pending']
        ])
        for tr in detail['teachers']:
            t = tr['teacher']
            w.writerow([
                'Teacher', d.name_en, d.name_ku or '', t.username, t.email,
                f"Subjects:{tr['subjects_count']}", '', '', '', '', '', ''
            ])
        for sr in detail['subjects']:
            sub = sr['subject']
            w.writerow([
                'Subject', d.name_en, d.name_ku or '', sub.name, sub.slug,
                f"Lectures:{sr['lectures_count']}", sr['attempts'], sr['avg_score'], sr['pass_rate'], '', '', ''
            ])
        for strw in detail['students']:
            st = strw['student']
            w.writerow([
                'Student', d.name_en, d.name_ku or '', st.name_en, st.student_code,
                st.email or '', strw['attempts'], strw['avg_score'], '',
                strw['completed'], strw['bookmarked'], strw['weak_active']
            ])
        log_admin_audit(
            'department_stats_exported',
            target_type='department',
            target_id=d.id,
            summary=f'Exported detailed CSV analytics for department "{d.name_en}"',
            commit=True,
        )
        fname = f"StatInfo_Dept_{re.sub(r'[^A-Za-z0-9_-]+', '_', d.name_en)}_{datetime.now().strftime('%Y%m%d_%H%M')}.csv"
    else:
        w.writerow([
            'Department_ID', 'Name_EN', 'Name_KU', 'Teachers', 'Students', 'Subjects',
            'Lectures', 'Attempts', 'Avg_Score_Pct', 'Pass_Rate_Pct',
            'Completed_Lectures', 'Bookmarked_Lectures', 'Weak_Topics_Active', 'Weak_Topics_Mastered'
        ])
        for dr in all_rows:
            d = dr['dept']
            w.writerow([
                d.id, d.name_en, d.name_ku or '',
                dr['teachers_count'], dr['students_count'], dr['subjects_count'],
                dr['lectures_count'], dr['attempts_count'], dr['avg_score'],
                dr['pass_rate'], dr['completed_lectures'], dr['bookmarked_lectures'],
                dr['weak_pending'], dr['weak_mastered']
            ])
        log_admin_audit(
            'department_stats_exported',
            target_type='department',
            summary=f'Exported summary CSV analytics for all {len(all_rows)} departments',
            commit=True,
        )
        fname = f"StatInfo_All_Departments_Stats_{datetime.now().strftime('%Y%m%d_%H%M')}.csv"

    return Response(
        s_obj.getvalue(),
        mimetype='text/csv',
        headers={'Content-Disposition': f'attachment;filename={fname}'}
    )


# ==============================================================================
# ZERO-LOSS FULL SYSTEM BACKUP & RESTORE (ALL DOMAIN TABLES / 29 CSV FILES)
# ==============================================================================

def build_full_backup_zip_bytes():
    """
    Generate the complete zero-loss 41-CSV ZIP backup strictly in memory.
    Returns (zip_bytes, default_filename).
    """
    binary_stream = io.BytesIO()

    def write_csv(filename, headers, rows):
        s_obj = io.StringIO()
        s_obj.write('\ufeff')
        w = csv.writer(s_obj, quoting=csv.QUOTE_ALL)
        w.writerow(headers)
        for r in rows:
            w.writerow(r)
        master_zip.writestr(filename, s_obj.getvalue())

    with zipfile.ZipFile(binary_stream, 'w', zipfile.ZIP_DEFLATED) as master_zip:
        # 1. Users (includes v0.9.1 privacy, v0.9.3 email_verified, v0.9.4 notif/digest, v0.9.7 accept_student_messages, v1.1.0 Department_ID)
        write_csv(
            '1_users.csv',
            ['ID', 'Name', 'Name_KU', 'Email', 'Email_Verified', 'Password_Hash', 'Gender', 'Birth_Date', 'Bio', 'Bio_KU',
             'Is_Admin', 'Show_Name_On_Subject', 'Preferred_Lang',
             'Email_Notifications_Enabled', 'Admin_Email_Notif_Types', 'Email_Digest_Mode',
             'Accept_Student_Messages',
             'Profile_Public', 'Profile_Show_Name', 'Profile_Show_Bio',
             'Profile_Show_Age', 'Profile_Show_Gender', 'Department_ID'],
            [[u.id, u.username, u.username_kurdish or '', u.email, bool(u.email_verified), u.password_hash,
              u.gender or '', u.birth_date.isoformat() if u.birth_date else '',
              u.bio or '', u.bio_ku or '', u.is_admin, u.show_name_on_subject, u.preferred_lang or 'en',
              bool(u.email_notifications_enabled),
              '__DEFAULT__' if u.admin_email_notif_types is None else ('__EMPTY__' if u.admin_email_notif_types == '' else u.admin_email_notif_types),
              u.email_digest_mode or 'instant',
              bool(getattr(u, 'accept_student_messages', True)),
              bool(u.profile_public), bool(u.profile_show_name), bool(u.profile_show_bio),
              bool(u.profile_show_age), bool(u.profile_show_gender),
              u.department_id if getattr(u, 'department_id', None) else '']
             for u in User.query.order_by(User.id.asc()).all()]
        )

        # 2. Subjects
        write_csv(
            '2_subjects.csv',
            ['ID', 'Name', 'Name_KU', 'Slug', 'Description', 'Description_KU',
             'Teacher_ID', 'Department_ID', 'Is_Public', 'Exam_Student_Only',
             'Exam_Shuffle_Questions', 'Exam_Shuffle_Options', 'Exam_Question_Limit'],
            [[s.id, s.name, s.name_kurdish or '', s.slug, s.description or '',
              s.description_kurdish or '', s.teacher_id,
              s.department_id if getattr(s, 'department_id', None) else '',
              s.is_public, bool(s.exam_student_only),
              bool(getattr(s, 'exam_shuffle_questions', False)),
              bool(getattr(s, 'exam_shuffle_options', False)),
              s.exam_question_limit if getattr(s, 'exam_question_limit', None) else '']
             for s in Subject.query.order_by(Subject.id.asc()).all()]
        )

        # 3. SubjectTeacher
        write_csv(
            '3_subject_teachers.csv',
            ['ID', 'Subject_ID', 'Teacher_ID', 'Is_Primary', 'Show_Name', 'Added_At'],
            [[st.id, st.subject_id, st.teacher_id, st.is_primary, st.show_name,
              st.added_at.isoformat(sep=' ') if st.added_at else '']
             for st in SubjectTeacher.query.order_by(SubjectTeacher.id.asc()).all()]
        )

        # 4. Pages (Lectures)
        write_csv(
            '4_pages.csv',
            ['ID', 'Subject_ID', 'Title', 'Title_KU', 'Content_EN', 'Content_KU', 'Quiz_Student_Only',
             'Quiz_Shuffle_Questions', 'Quiz_Shuffle_Options', 'Quiz_Question_Limit', 'Last_Edited_By_Admin'],
            [[p.id, p.subject_id, p.title, p.title_kurdish or '', p.content_body,
              p.content_body_kurdish or '', bool(p.quiz_student_only),
              bool(getattr(p, 'quiz_shuffle_questions', False)),
              bool(getattr(p, 'quiz_shuffle_options', False)),
              p.quiz_question_limit if getattr(p, 'quiz_question_limit', None) else '',
              bool(getattr(p, 'last_edited_by_admin', False))]
             for p in Page.query.order_by(Page.id.asc()).all()]
        )

        # 5. Resources
        write_csv(
            '5_resources.csv',
            ['ID', 'Page_ID', 'Title', 'Title_KU', 'Link'],
            [[r.id, r.page_id, r.title, r.title_kurdish or '', r.link]
             for r in Resource.query.order_by(Resource.id.asc()).all()]
        )

        # 6. Questions (Dual EN & KU faces + v0.9.12 options lock & explanations)
        write_csv(
            '6_questions.csv',
            ['ID', 'Subject_ID', 'Page_ID', 'Question_Text', 'Question_Text_KU',
             'Option_A', 'Option_B', 'Option_C', 'Option_D',
             'Option_A_KU', 'Option_B_KU', 'Option_C_KU', 'Option_D_KU',
             'Correct', 'Is_Kurdish', 'Lock_Options', 'Explanation_EN', 'Explanation_KU'],
            [[q.id, q.subject_id, q.page_id if q.page_id else '',
              q.question_text, q.question_text_kurdish or '',
              q.option_a, q.option_b, q.option_c, q.option_d,
              q.option_a_kurdish or '', q.option_b_kurdish or '',
              q.option_c_kurdish or '', q.option_d_kurdish or '',
              q.correct_answer, q.is_kurdish,
              bool(getattr(q, 'lock_options', False)),
              getattr(q, 'explanation_en', None) or '',
              getattr(q, 'explanation_ku', None) or '']
             for q in Question.query.order_by(Question.id.asc()).all()]
        )

        # 7. ExamResults
        write_csv(
            '7_results.csv',
            ['ID', 'Subject_ID', 'Page_ID', 'Private_Exam_ID', 'Student_Record_ID',
             'Guest_Account_ID', 'Exam_Guest_ID', 'Score', 'Correct_Count', 'Total_Questions',
             'Taker_Name', 'Taker_Email', 'Taker_Birth_Date', 'Taker_Gender', 'Date_Submitted'],
            [[r.id, r.subject_id, r.page_id if r.page_id else '',
              r.private_exam_id if r.private_exam_id else '',
              r.student_record_id if r.student_record_id else '',
              r.guest_account_id if r.guest_account_id else '',
              r.exam_guest_id if r.exam_guest_id else '',
              r.score,
              r.correct_count if r.correct_count is not None else '',
              r.total_questions if r.total_questions is not None else '',
              r.taker_name or '',
              r.taker_email or '',
              r.taker_birth_date.isoformat() if r.taker_birth_date else '',
              r.taker_gender or '',
              r.date_submitted.isoformat(sep=' ') if r.date_submitted else '']
             for r in ExamResult.query.order_by(ExamResult.id.asc()).all()]
        )

        # 8. Students & Unified Guests (v0.9.7 Is_Student, Bio_EN, Bio_KU, v1.1.0 Department_ID)
        write_csv(
            '8_students.csv',
            ['ID', 'Name_EN', 'Name_KU', 'Email', 'Email_Verified', 'Email_Notifications_Enabled',
             'Preferred_Lang', 'Portal_Code', 'Birth_Date', 'Gender', 'Department_ID', 'Department_EN',
             'Department_KU', 'Is_Student', 'Bio_EN', 'Bio_KU',
             'Student_Code', 'Linked_Guest_Account_ID', 'Created_By_ID', 'Created_At'],
            [[s.id, s.name_en, s.name_ku, s.email or '', bool(s.email_verified),
              bool(s.email_notifications_enabled), s.preferred_lang or 'en', s.portal_code or '',
              s.birth_date.isoformat() if s.birth_date else '', s.gender or '',
              s.department_id if getattr(s, 'department_id', None) else '',
              s.department_en or '', s.department_ku or '', bool(getattr(s, 'is_student', True)),
              s.bio_en or '', s.bio_ku or '', s.student_code,
              s.linked_guest_account_id if s.linked_guest_account_id else '',
              s.created_by_id if s.created_by_id else '',
              s.created_at.isoformat(sep=' ') if s.created_at else '']
             for s in Student.query.order_by(Student.id.asc()).all()]
        )

        # 9. SystemCommands
        write_csv(
            '9_commands.csv',
            ['ID', 'Title', 'Title_KU', 'Command', 'Description', 'Description_KU'],
            [[c.id, c.title, c.title_kurdish or '', c.command_text,
              c.description or '', c.description_kurdish or '']
             for c in SystemCommand.query.order_by(SystemCommand.id.asc()).all()]
        )

        # 10. SiteInfo
        write_csv(
            '10_siteinfo.csv',
            ['ID', 'Key', 'Title', 'Title_KU', 'Content', 'Content_KU', 'Last_Updated'],
            [[i.id, i.key, i.title, i.title_kurdish or '', i.content or '',
              i.content_kurdish or '', i.last_updated.isoformat(sep=' ') if i.last_updated else '']
             for i in SiteInfo.query.order_by(SiteInfo.id.asc()).all()]
        )

        # 11. Tools
        write_csv(
            '11_tools.csv',
            ['ID', 'Title', 'Title_KU', 'Link', 'Description', 'Description_KU', 'Created_At'],
            [[t.id, t.title, t.title_kurdish or '', t.link, t.description or '',
              t.description_kurdish or '', t.created_at.isoformat(sep=' ') if t.created_at else '']
             for t in Tool.query.order_by(Tool.id.asc()).all()]
        )

        # 12. PageComments (Parents first, then replies; includes v0.9.7 Student_Record_ID)
        parents = PageComment.query.filter(PageComment.parent_id.is_(None)).order_by(PageComment.id.asc()).all()
        replies = PageComment.query.filter(PageComment.parent_id.isnot(None)).order_by(PageComment.id.asc()).all()
        write_csv(
            '12_comments.csv',
            ['ID', 'Page_ID', 'Parent_ID', 'Author_User_ID', 'Student_Record_ID',
             'Guest_Account_ID', 'Comment_Guest_ID',
             'Is_Teacher_Reply', 'Is_Read_By_Admin', 'Author_Name', 'Author_Email',
             'Author_Birth_Date', 'Author_Age', 'Personality_Info', 'Comment_Text', 'Created_At'],
            [[c.id, c.page_id, c.parent_id if c.parent_id else '',
              c.author_user_id if c.author_user_id else '',
              c.student_record_id if c.student_record_id else '',
              c.guest_account_id if c.guest_account_id else '',
              c.comment_guest_id if c.comment_guest_id else '',
              bool(c.is_teacher_reply), bool(c.is_read_by_admin),
              c.author_name, c.author_email or '',
              c.author_birth_date.isoformat() if c.author_birth_date else '',
              c.author_age if c.author_age is not None else '',
              c.personality_info or '', c.comment_text,
              c.created_at.isoformat(sep=' ') if c.created_at else '']
             for c in (parents + replies)]
        )

        # 13. StudentTeacher
        write_csv(
            '13_student_teachers.csv',
            ['ID', 'Student_ID', 'Teacher_ID', 'Assigned_At'],
            [[st.id, st.student_id, st.teacher_id,
              st.assigned_at.isoformat(sep=' ') if st.assigned_at else '']
             for st in StudentTeacher.query.order_by(StudentTeacher.id.asc()).all()]
        )

        # 14. TeacherRequest
        write_csv(
            '14_teacher_requests.csv',
            ['ID', 'Name_EN', 'Name_KU', 'Email', 'Password_Hash', 'Gender',
             'Birth_Date', 'Bio', 'Bio_KU', 'Reason', 'Reason_KU',
             'Department_ID', 'Custom_Department',
             'Status', 'Reviewed_By_ID',
             'Reviewed_At', 'Admin_Note', 'Created_At'],
            [[tr.id, tr.name_en, tr.name_ku, tr.email, tr.password_hash, tr.gender,
              tr.birth_date.isoformat() if tr.birth_date else '', tr.bio or '', tr.bio_ku or '',
              tr.reason, tr.reason_ku or '',
              tr.department_id if getattr(tr, 'department_id', None) else '',
              tr.custom_department or '',
              tr.status,
              tr.reviewed_by_id if tr.reviewed_by_id else '',
              tr.reviewed_at.isoformat(sep=' ') if tr.reviewed_at else '',
              tr.admin_note or '',
              tr.created_at.isoformat(sep=' ') if tr.created_at else '']
             for tr in TeacherRequest.query.order_by(TeacherRequest.id.asc()).all()]
        )

        # 15. AdminNotification
        write_csv(
            '15_admin_notifications.csv',
            ['ID', 'Notification_Type', 'Title', 'Message', 'Actor_Type', 'Actor_ID',
             'Actor_Name', 'Related_Subject_ID', 'Related_Page_ID', 'Related_Question_ID',
             'Is_Checked', 'Checked_At', 'Created_At', 'Is_Deleted', 'Delete_Scheduled_At'],
            [[an.id, an.notification_type, an.title, an.message, an.actor_type or '',
              an.actor_id if an.actor_id is not None else '', an.actor_name or '',
              an.related_subject_id if an.related_subject_id else '',
              an.related_page_id if an.related_page_id else '',
              an.related_question_id if an.related_question_id else '',
              bool(an.is_checked),
              an.checked_at.isoformat(sep=' ') if an.checked_at else '',
              an.created_at.isoformat(sep=' ') if an.created_at else '',
              bool(an.is_deleted),
              an.delete_scheduled_at.isoformat(sep=' ') if an.delete_scheduled_at else '']
             for an in AdminNotification.query.order_by(AdminNotification.id.asc()).all()]
        )

        # 16. TeacherNotification
        write_csv(
            '16_teacher_notifications.csv',
            ['ID', 'Teacher_ID', 'Sender_ID', 'Notification_Type', 'Title', 'Message',
             'Related_Subject_ID', 'Related_Page_ID', 'Is_Read', 'Created_At'],
            [[tn.id, tn.teacher_id, tn.sender_id if tn.sender_id else '',
              tn.notification_type, tn.title, tn.message,
              tn.related_subject_id if tn.related_subject_id else '',
              tn.related_page_id if tn.related_page_id else '',
              bool(tn.is_read),
              tn.created_at.isoformat(sep=' ') if tn.created_at else '']
             for tn in TeacherNotification.query.order_by(TeacherNotification.id.asc()).all()]
        )

        # 17. PrivateExam
        write_csv(
            '17_private_exams.csv',
            ['ID', 'Subject_ID', 'Title', 'Title_KU', 'Access_Token', 'Is_Active',
             'Restrict_To_Assigned_Students', 'Shuffle_Questions', 'Shuffle_Options',
             'Question_Limit', 'Created_By_ID', 'Created_At'],
            [[pe.id, pe.subject_id, pe.title, pe.title_kurdish or '', pe.access_token,
              bool(pe.is_active), bool(getattr(pe, 'restrict_to_assigned_students', False)),
              bool(getattr(pe, 'shuffle_questions', False)),
              bool(getattr(pe, 'shuffle_options', False)),
              pe.question_limit if getattr(pe, 'question_limit', None) else '',
              pe.created_by_id if pe.created_by_id else '',
              pe.created_at.isoformat(sep=' ') if pe.created_at else '']
             for pe in PrivateExam.query.order_by(PrivateExam.id.asc()).all()]
        )

        # 18. PrivateQuestion
        write_csv(
            '18_private_questions.csv',
            ['ID', 'Subject_ID', 'Question_Text', 'Question_Text_KU',
             'Option_A', 'Option_B', 'Option_C', 'Option_D',
             'Option_A_KU', 'Option_B_KU', 'Option_C_KU', 'Option_D_KU',
             'Correct', 'Lock_Options', 'Explanation_EN', 'Explanation_KU', 'Created_At'],
            [[pq.id, pq.subject_id, pq.question_text, pq.question_text_kurdish or '',
              pq.option_a, pq.option_b, pq.option_c, pq.option_d,
              pq.option_a_kurdish or '', pq.option_b_kurdish or '',
              pq.option_c_kurdish or '', pq.option_d_kurdish or '',
              pq.correct_answer,
              bool(getattr(pq, 'lock_options', False)),
              getattr(pq, 'explanation_en', None) or '',
              getattr(pq, 'explanation_ku', None) or '',
              pq.created_at.isoformat(sep=' ') if pq.created_at else '']
             for pq in PrivateQuestion.query.order_by(PrivateQuestion.id.asc()).all()]
        )

        # 19. PrivateExamQuestion
        write_csv(
            '19_private_exam_questions.csv',
            ['ID', 'Private_Exam_ID', 'Private_Question_ID'],
            [[peq.id, peq.private_exam_id, peq.private_question_id]
             for peq in PrivateExamQuestion.query.order_by(PrivateExamQuestion.id.asc()).all()]
        )

        # 20. CommentGuest
        write_csv(
            '20_comment_guests.csv',
            ['ID', 'Guest_Code', 'Email', 'Author_Name', 'Author_Birth_Date', 'Personality_Info', 'Created_At'],
            [[cg.id, cg.guest_code, cg.email or '', cg.author_name, cg.author_birth_date.isoformat() if cg.author_birth_date else '',
              cg.personality_info or '', cg.created_at.isoformat(sep=' ') if cg.created_at else '']
             for cg in CommentGuest.query.order_by(CommentGuest.id.asc()).all()]
        )

        # 21. ExamGuest
        write_csv(
            '21_exam_guests.csv',
            ['ID', 'Guest_Code', 'Email', 'Taker_Name', 'Taker_Birth_Date', 'Taker_Gender', 'Created_At'],
            [[eg.id, eg.guest_code, eg.email or '', eg.taker_name or '', eg.taker_birth_date.isoformat() if eg.taker_birth_date else '',
              eg.taker_gender, eg.created_at.isoformat(sep=' ') if eg.created_at else '']
             for eg in ExamGuest.query.order_by(ExamGuest.id.asc()).all()]
        )

        # 22. FaqItem
        write_csv(
            '22_faqs.csv',
            ['ID', 'Question', 'Question_KU', 'Answer', 'Answer_KU', 'Sort_Order', 'Created_At'],
            [[fq.id, fq.question, fq.question_kurdish or '', fq.answer,
              fq.answer_kurdish or '', fq.sort_order or 0,
              fq.created_at.isoformat(sep=' ') if fq.created_at else '']
             for fq in FaqItem.query.order_by(FaqItem.id.asc()).all()]
        )

        # 23. GuestAccount (Unified v0.9.3 / v0.9.4)
        write_csv(
            '23_guest_accounts.csv',
            ['ID', 'Guest_Code', 'Portal_Code', 'Email', 'Email_Verified',
             'Email_Notifications_Enabled', 'Preferred_Lang', 'Name', 'Birth_Date',
             'Gender', 'Personality_Info', 'Created_At'],
            [[ga.id, ga.guest_code, ga.portal_code or '', ga.email, bool(ga.email_verified),
              bool(ga.email_notifications_enabled), ga.preferred_lang or 'en', ga.name or '',
              ga.birth_date.isoformat() if ga.birth_date else '', ga.gender or '', ga.personality_info or '',
              ga.created_at.isoformat(sep=' ') if ga.created_at else '']
             for ga in GuestAccount.query.order_by(GuestAccount.id.asc()).all()]
        )

        # 24. EmailSettings
        write_csv(
            '24_email_settings.csv',
            ['ID', 'Provider', 'Sender_Email', 'Sender_Name', 'API_Key',
             'SMTP_Host', 'SMTP_Port', 'SMTP_Username', 'SMTP_Password',
             'SMTP_Use_TLS', 'SMTP_Use_SSL', 'Check_MX_Records', 'Require_Email_Verification',
             'Auto_Backup_Enabled', 'Backup_Interval_Hours', 'Backup_Recipient_Mode',
             'Backup_Custom_Emails', 'Backup_Cron_Token', 'Quota_Pause_Threshold_Pct',
             'Queue_Auto_Process', 'Queue_Policy_JSON', 'Backup_Emergency_Mode'],
            [[es.id, es.provider, es.sender_email, es.sender_name, es.api_key or '',
              es.smtp_host or '', es.smtp_port, es.smtp_username or '', es.smtp_password or '',
              bool(es.smtp_use_tls), bool(es.smtp_use_ssl),
              bool(es.check_mx_records), bool(es.require_email_verification),
              bool(es.auto_backup_enabled), int(es.backup_interval_hours or 6),
              es.backup_recipient_mode or 'first_admin', es.backup_custom_emails or '',
              es.backup_cron_token or '', int(es.quota_pause_threshold_pct or 85),
              bool(getattr(es, 'queue_auto_process', True)),
              getattr(es, 'queue_policy_json', None) or '',
              bool(getattr(es, 'backup_emergency_mode', True))]
             for es in EmailSettings.query.order_by(EmailSettings.id.asc()).all()]
        )

        # 25. EmailTemplate
        write_csv(
            '25_email_templates.csv',
            ['ID', 'Template_Key', 'Name_EN', 'Name_KU', 'Description_EN', 'Description_KU',
             'Subject_EN', 'Subject_KU', 'Body_EN', 'Body_KU', 'Placeholders_Hint', 'Is_Enabled'],
            [[et.id, et.template_key, et.name_en, et.name_ku or '',
              et.description_en or '', et.description_ku or '',
              et.subject_en, et.subject_ku or '', et.body_en, et.body_ku or '',
              et.placeholders_hint or '', bool(et.is_enabled)]
             for et in EmailTemplate.query.order_by(EmailTemplate.id.asc()).all()]
        )

        # 26. EmailLog
        write_csv(
            '26_email_logs.csv',
            ['ID', 'Recipient_Email', 'Sender_Email', 'Sender_Account_ID', 'Template_Key',
             'Email_Category', 'Subject', 'Body_Preview', 'Provider', 'Status',
             'Error_Message', 'Created_At'],
            [[el.id, el.recipient_email, el.sender_email or '',
              el.sender_account_id if el.sender_account_id else '',
              el.template_key or '', el.email_category or 'essential',
              el.subject, el.body_preview or '', el.provider or '', el.status,
              el.error_message or '', el.created_at.isoformat(sep=' ') if el.created_at else '']
             for el in EmailLog.query.order_by(EmailLog.id.asc()).all()]
        )

        # 27. EmailSenderAccount (Multi-sender pool v0.9.4)
        write_csv(
            '27_email_senders.csv',
            ['ID', 'Label', 'Priority', 'Provider', 'Sender_Email', 'Sender_Name',
             'API_Key', 'SMTP_Host', 'SMTP_Port', 'SMTP_Username', 'SMTP_Password',
             'SMTP_Use_TLS', 'SMTP_Use_SSL', 'Daily_Limit', 'Is_Active', 'Last_Error', 'Created_At'],
            [[sa.id, sa.label, sa.priority, sa.provider, sa.sender_email, sa.sender_name,
              sa.api_key or '', sa.smtp_host or '', sa.smtp_port, sa.smtp_username or '',
              sa.smtp_password or '', bool(sa.smtp_use_tls), bool(sa.smtp_use_ssl),
              sa.daily_limit, bool(sa.is_active), sa.last_error or '',
              sa.created_at.isoformat(sep=' ') if sa.created_at else '']
             for sa in EmailSenderAccount.query.order_by(EmailSenderAccount.id.asc()).all()]
        )

        # 28. ErrorReport (500 tracker v0.9.4)
        write_csv(
            '28_error_reports.csv',
            ['ID', 'Ref_Code', 'Fingerprint', 'Status_Code', 'Request_Path', 'Request_Method',
             'Error_Type', 'Error_Message', 'Traceback_Text', 'User_Role', 'User_ID',
             'Reporter_Email', 'User_Feedback', 'Hit_Count', 'Status', 'Admin_Note',
             'Resolved_By_ID', 'Resolved_At', 'Created_At',
             'Guest_Account_ID', 'Student_Record_ID', 'Last_Emailed_At'],
            [[er.id, er.ref_code, er.fingerprint, er.status_code, er.request_path or '',
              er.request_method or '', er.error_type, er.error_message or '', er.traceback_text or '',
              er.user_role or '', er.user_id if er.user_id else '',
              er.reporter_email or '', er.user_feedback or '', er.hit_count, er.status,
              er.admin_note or '', er.resolved_by_id if er.resolved_by_id else '',
              er.resolved_at.isoformat(sep=' ') if er.resolved_at else '',
              er.created_at.isoformat(sep=' ') if er.created_at else '',
              er.guest_account_id if er.guest_account_id else '',
              er.student_record_id if er.student_record_id else '',
              er.last_emailed_at.isoformat(sep=' ') if er.last_emailed_at else '']
             for er in ErrorReport.query.order_by(ErrorReport.id.asc()).all()]
        )

        # 29. SecurityLog (Audit trail v0.9.4)
        write_csv(
            '29_security_logs.csv',
            ['ID', 'Event_Type', 'Actor_Label', 'Actor_Email', 'IP_Address', 'Details', 'Created_At'],
            [[sl.id, sl.event_type, sl.actor_label or '', sl.actor_email or '',
              sl.ip_address or '', sl.details or '',
              sl.created_at.isoformat(sep=' ') if sl.created_at else '']
             for sl in SecurityLog.query.order_by(SecurityLog.id.asc()).all()]
        )

        # 30. UserFeedback (Persisted feedback & admin replies v0.9.5)
        write_csv(
            '30_user_feedback.csv',
            ['ID', 'Guest_Account_ID', 'Student_Record_ID', 'User_ID', 'Author_Name',
             'Author_Email', 'Source_Page', 'Feedback_Text', 'Admin_Reply',
             'Replied_By_ID', 'Replied_At', 'Created_At'],
            [[fb.id, fb.guest_account_id if fb.guest_account_id else '',
              fb.student_record_id if fb.student_record_id else '',
              fb.user_id if fb.user_id else '', fb.author_name, fb.author_email or '',
              fb.source_page or '', fb.feedback_text, fb.admin_reply or '',
              fb.replied_by_id if fb.replied_by_id else '',
              fb.replied_at.isoformat(sep=' ') if fb.replied_at else '',
              fb.created_at.isoformat(sep=' ') if fb.created_at else '']
             for fb in UserFeedback.query.order_by(UserFeedback.id.asc()).all()]
        )

        # 31. PortalNotification (Personal Guest/Student inbox v0.9.5)
        write_csv(
            '31_portal_notifications.csv',
            ['ID', 'Recipient_Type', 'Guest_Account_ID', 'Student_Record_ID',
             'Notification_Type', 'Title', 'Message', 'Sender_User_ID',
             'Related_URL', 'Is_Read', 'Created_At'],
            [[pn.id, pn.recipient_type,
              pn.guest_account_id if pn.guest_account_id else '',
              pn.student_record_id if pn.student_record_id else '',
              pn.notification_type, pn.title, pn.message,
              pn.sender_user_id if pn.sender_user_id else '',
              pn.related_url or '', bool(pn.is_read),
              pn.created_at.isoformat(sep=' ') if pn.created_at else '']
             for pn in PortalNotification.query.order_by(PortalNotification.id.asc()).all()]
        )

        # 32. AutomationRule (Modular IF-THEN Engine v0.9.6+)
        write_csv(
            '32_automation_rules.csv',
            ['ID', 'Name', 'Description', 'Trigger_Event', 'Match_Mode', 'Conditions_JSON',
             'Action_Channels', 'Recipient_Target', 'Custom_Recipients', 'Subject_EN', 'Subject_KU',
             'Body_EN', 'Body_KU', 'Is_Critical', 'Cooldown_Minutes', 'Is_Enabled',
             'Delivery_Mode', 'Is_Preset', 'Preset_Key', 'Trigger_Count', 'Last_Triggered_At',
             'Created_By_ID', 'Created_At'],
            [[ar.id, ar.name, ar.description or '', ar.trigger_event, ar.match_mode,
              ar.conditions_json, ar.action_channels, ar.recipient_target,
              ar.custom_recipients or '', ar.subject_en, ar.subject_ku or '',
              ar.body_en, ar.body_ku or '', bool(ar.is_critical), ar.cooldown_minutes,
              bool(ar.is_enabled), ar.delivery_mode or 'queue', bool(ar.is_preset), ar.preset_key or '',
              ar.trigger_count or 0,
              ar.last_triggered_at.isoformat(sep=' ') if ar.last_triggered_at else '',
              ar.created_by_id if ar.created_by_id else '',
              ar.created_at.isoformat(sep=' ') if ar.created_at else '']
             for ar in AutomationRule.query.order_by(AutomationRule.id.asc()).all()]
        )

        # 33. PrivateExamStudent (Per-Student Hidden Exam Authorization v0.9.7)
        write_csv(
            '33_private_exam_students.csv',
            ['ID', 'Private_Exam_ID', 'Student_ID', 'Assigned_At'],
            [[pes.id, pes.private_exam_id, pes.student_id,
              pes.assigned_at.isoformat(sep=' ') if pes.assigned_at else '']
             for pes in PrivateExamStudent.query.order_by(PrivateExamStudent.id.asc()).all()]
        )

        # 34. FooterContactItem (Admin-Customizable Footer Links v0.9.7)
        write_csv(
            '34_footer_contacts.csv',
            ['ID', 'Item_Type', 'Label_EN', 'Label_KU', 'Value', 'URL', 'Icon_Class',
             'Display_Mode', 'Color_Style', 'Custom_Color', 'Is_Visible', 'Sort_Order', 'Created_At'],
            [[fc.id, fc.item_type, fc.label_en, fc.label_ku or '', fc.value, fc.url or '',
              fc.icon_class, fc.display_mode, fc.color_style, fc.custom_color or '',
              bool(fc.is_visible), fc.sort_order or 0,
              fc.created_at.isoformat(sep=' ') if fc.created_at else '']
             for fc in FooterContactItem.query.order_by(FooterContactItem.id.asc()).all()]
        )

        # 35. AdminAuditLog (Immutable Staff/Admin Audit Log v0.9.11)
        write_csv(
            '35_admin_audit_logs.csv',
            ['ID', 'Actor_User_ID', 'Actor_Name', 'Actor_Email', 'Action_Type',
             'Target_Type', 'Target_ID', 'Summary', 'Details_JSON', 'IP_Address', 'Created_At'],
            [[al.id, al.actor_user_id or '', al.actor_name or 'System', al.actor_email or '',
              al.action_type, al.target_type or '', al.target_id or '', al.summary or '',
              al.details_json or '', al.ip_address or '',
              al.created_at.isoformat(sep=' ') if al.created_at else '']
             for al in AdminAuditLog.query.order_by(AdminAuditLog.id.asc()).all()]
        )

        # 36. ExamAttemptAnswers (v0.9.12 Mistake Review & Distractor History)
        write_csv(
            '36_exam_attempt_answers.csv',
            ['ID', 'Exam_Result_ID', 'Question_ID', 'Private_Question_ID',
             'Selected_Option', 'Correct_Option', 'Is_Correct', 'Created_At'],
            [[ea.id, ea.exam_result_id,
              ea.question_id if ea.question_id else '',
              ea.private_question_id if ea.private_question_id else '',
              ea.selected_option or '', ea.correct_option, bool(ea.is_correct),
              ea.created_at.isoformat(sep=' ') if ea.created_at else '']
             for ea in ExamAttemptAnswer.query.order_by(ExamAttemptAnswer.id.asc()).all()]
        )

        # 37. WeakTopicMastery (v0.9.12 Spaced-Repetition Practice Queue)
        write_csv(
            '37_weak_topic_mastery.csv',
            ['ID', 'Student_Record_ID', 'Question_ID', 'Subject_ID', 'Miss_Count',
             'Practice_Correct_Streak', 'Is_Mastered', 'Last_Missed_At', 'Last_Practiced_At'],
            [[wm.id, wm.student_record_id, wm.question_id, wm.subject_id,
              int(wm.miss_count or 0), int(wm.practice_correct_streak or 0),
              bool(wm.is_mastered),
              wm.last_missed_at.isoformat(sep=' ') if wm.last_missed_at else '',
              wm.last_practiced_at.isoformat(sep=' ') if wm.last_practiced_at else '']
             for wm in WeakTopicMastery.query.order_by(WeakTopicMastery.id.asc()).all()]
        )

        # 38. LectureProgress (v0.9.12 Manual Reading Progress & Bookmarks)
        write_csv(
            '38_lecture_progress.csv',
            ['ID', 'Student_Record_ID', 'Page_ID', 'Subject_ID',
             'Is_Completed', 'Is_Bookmarked', 'Completed_At', 'Updated_At'],
            [[lp.id, lp.student_record_id, lp.page_id, lp.subject_id,
              bool(lp.is_completed), bool(lp.is_bookmarked),
              lp.completed_at.isoformat(sep=' ') if lp.completed_at else '',
              lp.updated_at.isoformat(sep=' ') if lp.updated_at else '']
             for lp in LectureProgress.query.order_by(LectureProgress.id.asc()).all()]
        )

        # 39. EmailQueueJob (v0.9.14 Async Email Queue)
        write_csv(
            '39_email_queue_jobs.csv',
            ['ID', 'Recipient_Email', 'Subject', 'Text_Body', 'HTML_Body', 'Template_Key',
             'Email_Category', 'Unsubscribe_Token', 'Lang', 'Bypass_Quota', 'Status',
             'Attempts', 'Max_Retries', 'Next_Attempt_At', 'Last_Error', 'Sent_At', 'Created_At'],
            [[jq.id, jq.recipient_email, jq.subject, jq.text_body, jq.html_body or '',
              jq.template_key or '', jq.email_category or 'notification', jq.unsubscribe_token or '',
              jq.lang or 'en', bool(jq.bypass_quota), jq.status or 'pending',
              int(jq.attempts or 0), int(jq.max_retries or 3),
              jq.next_attempt_at.isoformat(sep=' ') if jq.next_attempt_at else '',
              jq.last_error or '',
              jq.sent_at.isoformat(sep=' ') if jq.sent_at else '',
              jq.created_at.isoformat(sep=' ') if jq.created_at else '']
             for jq in EmailQueueJob.query.order_by(EmailQueueJob.id.asc()).all()]
        )

        # 40. SubjectBookmark (v1.0.0 Portal Subject Bookmarks & Teacher Locks)
        write_csv(
            '40_subject_bookmarks.csv',
            ['ID', 'Student_Record_ID', 'Subject_ID', 'Is_Locked', 'Locked_By_Teacher_ID', 'Created_At'],
            [[sb.id, sb.student_record_id, sb.subject_id, bool(sb.is_locked),
              sb.locked_by_teacher_id or '',
              sb.created_at.isoformat(sep=' ') if sb.created_at else '']
             for sb in SubjectBookmark.query.order_by(SubjectBookmark.id.asc()).all()]
        )

        # 41. Departments (v1.1.0 Academic Departments)
        write_csv(
            '41_departments.csv',
            ['ID', 'Name_EN', 'Name_KU', 'Description_EN', 'Description_KU', 'Created_At'],
            [[d.id, d.name_en, d.name_ku or '', d.description_en or '', d.description_ku or '',
              d.created_at.isoformat(sep=' ') if d.created_at else '']
             for d in Department.query.order_by(Department.id.asc()).all()]
        )

    binary_stream.seek(0)
    current_time_str = datetime.utcnow().strftime("%Y_%m_%d_%H%M%S")
    backup_file_name = f"StatInfo_FULL_BACKUP_{current_time_str}.zip"
    return binary_stream.getvalue(), backup_file_name


def _get_auto_backup_dir():
    return os.path.join(current_app.instance_path, 'auto_backups')


def _get_latest_disk_backup_path():
    bdir = _get_auto_backup_dir()
    if not os.path.isdir(bdir):
        return None
    zips = sorted(
        [os.path.join(bdir, f) for f in os.listdir(bdir) if f.lower().endswith('.zip')],
        key=lambda p: os.path.getmtime(p),
        reverse=True,
    )
    return zips[0] if zips else None


def run_scheduled_backup(force=False):
    """
    Create the 29-CSV full backup ZIP, save ONLY the latest copy on disk (rotating out old copies),
    and email it to the configured backup recipients respecting adaptive Quota Protection intervals.
    """
    settings = get_email_settings()
    pool = get_email_pool_status()
    emergency_mode = bool(getattr(settings, 'backup_emergency_mode', True))
    effective_hours = (
        max(1, int(settings.backup_interval_hours or 6))
        if emergency_mode else pool['effective_backup_hours']
    )

    if not force:
        if not settings.auto_backup_enabled:
            return False, 'Auto-backup is paused.', None
        if settings.last_auto_backup_at:
            elapsed_hours = (datetime.utcnow() - settings.last_auto_backup_at).total_seconds() / 3600.0
            if elapsed_hours < (effective_hours - 0.15):
                return False, f'Not due yet (elapsed {elapsed_hours:.1f}h < {effective_hours}h).', None

    zip_bytes, filename = build_full_backup_zip_bytes()
    size_kb = max(1, (len(zip_bytes) + 1023) // 1024)

    # Save latest ZIP on disk and delete older copies so only 1 ZIP remains
    backup_dir = _get_auto_backup_dir()
    os.makedirs(backup_dir, exist_ok=True)
    new_disk_path = os.path.join(backup_dir, filename)
    with open(new_disk_path, 'wb') as f:
        f.write(zip_bytes)

    for existing_name in os.listdir(backup_dir):
        if existing_name.lower().endswith('.zip') and existing_name != filename:
            try:
                os.remove(os.path.join(backup_dir, existing_name))
            except OSError:
                pass

    # Determine recipients (default: first Admin only)
    mode = (settings.backup_recipient_mode or 'first_admin').strip().lower()
    raw_recipients = []
    if mode == 'all_admins':
        raw_recipients = [u.email for u in User.query.filter_by(is_admin=True).order_by(User.id.asc()).all()]
    elif mode == 'custom':
        raw_text = (settings.backup_custom_emails or '').replace('\n', ',')
        raw_recipients = [e.strip() for e in raw_text.split(',') if e.strip()]
    else:
        first_adm = User.query.filter_by(is_admin=True).order_by(User.id.asc()).first()
        if first_adm:
            raw_recipients = [first_adm.email]

    recipients = []
    seen = set()
    for em in raw_recipients:
        ok_em, clean_em, _err = validate_real_email(em, check_mx=False)
        if ok_em and clean_em not in seen:
            seen.add(clean_em)
            recipients.append(clean_em)

    try:
        restore_url = url_for('analytics.restore_system', _external=True) if has_request_context() else '/admin/system/restore'
        dl_url = url_for('analytics.download_latest_auto_backup', _external=True) if has_request_context() else '/admin/backup/download-latest'
    except Exception:
        restore_url = '/admin/system/restore'
        dl_url = '/admin/backup/download-latest'

    attachments = None
    attach_note = ''
    if len(zip_bytes) <= 8 * 1024 * 1024:
        attachments = [{'filename': filename, 'content_bytes': zip_bytes, 'mime_type': 'application/zip'}]
    else:
        attach_note = f"\nNote: Archive exceeds 8 MB ({size_kb} KB). Download latest directly: {dl_url}"

    backup_time_str = datetime.utcnow().strftime('%Y-%m-%d %H:%M UTC')
    sent_count = 0
    for rec in recipients:
        ok, _err = send_templated_email(
            'scheduled_backup_email',
            rec,
            context={
                'backup_time': backup_time_str,
                'filename': filename + attach_note,
                'size_kb': size_kb,
                'recipient_email': rec,
                'interval_hours': effective_hours,
                'restore_url': restore_url,
            },
            attachments=attachments,
            category='essential',
            emergency=emergency_mode,
        )
        if not ok and attachments is not None and emergency_mode:
            ok, _err = send_templated_email(
                'scheduled_backup_email',
                rec,
                context={
                    'backup_time': backup_time_str,
                    'filename': f"{filename}\nAttachment fallback — Download directly: {dl_url}",
                    'size_kb': size_kb,
                    'recipient_email': rec,
                    'interval_hours': effective_hours,
                    'restore_url': restore_url,
                },
                attachments=None,
                category='essential',
                emergency=True,
            )
        if ok:
            sent_count += 1

    settings.last_auto_backup_at = datetime.utcnow()
    settings.last_backup_filename = filename
    settings.last_backup_size_kb = size_kb
    if not recipients:
        settings.last_backup_status = 'Saved to disk (no valid recipient emails)'
    elif sent_count == len(recipients):
        settings.last_backup_status = f'Sent to {sent_count} recipient(s)'
    else:
        settings.last_backup_status = f'Partial ({sent_count}/{len(recipients)} sent)'
    db.session.commit()

    log_security_event(
        'auto_backup_sent',
        'System Scheduler' if not (current_user and current_user.is_authenticated) else current_user.username,
        details=f'{filename} ({size_kb} KB), Interval {effective_hours}h, Sent {sent_count}/{len(recipients)}'
    )
    return True, settings.last_backup_status, new_disk_path


@analytics.route('/admin/export/full_backup')
@login_required
def export_full_backup():
    """Download complete zero-loss 29-CSV backup ZIP."""
    if not current_user.is_admin:
        abort(403)
    zip_bytes, backup_file_name = build_full_backup_zip_bytes()
    return Response(
        zip_bytes,
        mimetype='application/zip',
        headers={"Content-Disposition": f"attachment;filename={backup_file_name}"}
    )


@analytics.route('/admin/export/selective')
@login_required
def selective_export_page():
    """Admin-only ultra-detailed selective CSV export center across all 39 tables."""
    if not current_user.is_admin:
        abort(403)
    from app.selective_export import build_selective_export_metadata
    cur_lang = get_locale().language
    export_meta = build_selective_export_metadata(cur_lang)
    return render_template('admin/selective_export.html', export_meta=export_meta)


@analytics.route('/admin/export/selective/preview', methods=['POST'])
@login_required
def selective_export_preview():
    """Return live filtered row counts and sample 10 rows per selected table without exporting."""
    if not current_user.is_admin:
        abort(403)
    from app.selective_export import TABLES_BY_KEY, query_filtered_rows

    data = request.get_json(silent=True) or {}
    tables_req = data.get('tables') or []
    previews = []
    for item in tables_req:
        if not isinstance(item, dict):
            continue
        tkey = (item.get('key') or '').strip()
        spec = TABLES_BY_KEY.get(tkey)
        if not spec:
            continue
        headers, rows, total_matched = query_filtered_rows(
            tkey,
            filter_cfg=item.get('filters') or {},
            selected_columns=item.get('columns') or None,
        )
        sample_rows = [
            [str(cell)[:120] for cell in r]
            for r in rows[:10]
        ]
        previews.append({
            'key': tkey,
            'filename': spec['filename'],
            'label_en': spec['label_en'],
            'label_ku': spec['label_ku'],
            'total_matched': total_matched,
            'returned_count': len(rows),
            'headers': headers,
            'rows': sample_rows,
        })
    return jsonify(status='ok', previews=previews), 200


@analytics.route('/admin/export/selective/download', methods=['POST'])
@login_required
def selective_export_download():
    """Download strictly filtered single CSV or multi-table ZIP bundle (Admin-only)."""
    if not current_user.is_admin:
        abort(403)
    from app.selective_export import build_selective_export_bundle

    if request.is_json:
        payload = request.get_json(silent=True) or {}
    else:
        raw = request.form.get('payload_json') or '{}'
        try:
            payload = json.loads(raw)
        except Exception:
            payload = {}

    tables_req = payload.get('tables') or []
    file_bytes, out_name, mime, summary = build_selective_export_bundle(tables_req)
    if file_bytes is None:
        if request.is_json:
            return jsonify(status='error', message=_('Select at least one valid CSV table to export.')), 400
        flash(_('Select at least one valid CSV table to export.'), 'warning')
        return redirect(url_for('analytics.selective_export_page'))

    log_admin_audit(
        'selective_csv_exported',
        target_type='export',
        summary=(
            f"Admin selective export ({out_name}): "
            + ', '.join(f"{e['filename']}={e['row_count']}rows" for e in summary[:12])
        ),
        details={'tables': [{'key': e['key'], 'rows': e['row_count'], 'cols': e['column_count']} for e in summary]},
    )
    db.session.commit()

    return Response(
        file_bytes,
        mimetype=mime,
        headers={'Content-Disposition': f'attachment; filename={out_name}'},
    )


# ==============================================================================
# SELECTIVE CSV / EXCEL IMPORT CENTER (Admin-Only v1.0.0)
# ==============================================================================

@analytics.route('/admin/import/selective')
@login_required
def selective_import_page():
    """Admin-only Selective CSV/Excel Import Center supporting all 40 tables."""
    if not current_user.is_admin:
        abort(403)
    from app.selective_import import build_selective_import_metadata
    import_meta = build_selective_import_metadata()
    return render_template('admin/selective_import.html', import_meta=import_meta)


@analytics.route('/admin/import/selective/template/<table_key>')
@login_required
def selective_import_template(table_key):
    """Download a clean UTF-8-SIG blank template CSV (with 1 example row) for a specific table."""
    if not current_user.is_admin:
        abort(403)
    from app.selective_import import generate_blank_template_csv
    csv_bytes, fname = generate_blank_template_csv(table_key)
    if csv_bytes is None:
        abort(404)
    return Response(
        csv_bytes,
        mimetype='text/csv; charset=utf-8',
        headers={'Content-Disposition': f'attachment; filename={fname}'},
    )


@analytics.route('/admin/import/selective/upload', methods=['POST'])
@login_required
def selective_import_upload():
    """Parse an uploaded .csv/.xlsx for a table+mode, validate strictly, compute diff, and open preview."""
    if not current_user.is_admin:
        abort(403)
    from app.selective_import import parse_uploaded_spreadsheet, validate_and_diff_import

    table_key = (request.form.get('table_key') or '').strip()
    mode = (request.form.get('mode') or 'upsert').strip().lower()
    uploaded = request.files.get('file')

    headers, rows_list, parse_err = parse_uploaded_spreadsheet(uploaded)
    if parse_err:
        return jsonify(ok=False, message=parse_err), 400

    res = validate_and_diff_import(
        table_key,
        mode,
        uploaded_headers=headers,
        rows_list=rows_list,
        current_admin_id=current_user.id,
    )
    res.pop('_parsed_rows', None)
    return jsonify(res), 200


@analytics.route('/admin/import/selective/validate', methods=['POST'])
@login_required
def selective_import_validate():
    """Re-validate inline-edited preview rows and return updated per-cell errors & Change Diff."""
    if not current_user.is_admin:
        abort(403)
    from app.selective_import import validate_and_diff_import

    data = request.get_json(silent=True) or {}
    table_key = (data.get('table_key') or '').strip()
    mode = (data.get('mode') or 'upsert').strip().lower()
    rows_list = data.get('rows') or []

    res = validate_and_diff_import(
        table_key,
        mode,
        uploaded_headers=None,
        rows_list=rows_list,
        current_admin_id=current_user.id,
    )
    res.pop('_parsed_rows', None)
    return jsonify(res), 200


@analytics.route('/admin/import/selective/commit', methods=['POST'])
@login_required
def selective_import_commit():
    """Save & email 41-CSV pre-import backup ZIP to Admin, commit import atomically, and log audit."""
    if not current_user.is_admin:
        abort(403)
    from app.selective_import import commit_selective_import

    data = request.get_json(silent=True) or {}
    table_key = (data.get('table_key') or '').strip()
    mode = (data.get('mode') or 'upsert').strip().lower()
    rows_list = data.get('rows') or []

    payload, status_code = commit_selective_import(
        table_key,
        mode,
        rows_list,
        current_admin_user=current_user,
    )
    if isinstance(payload, dict) and 'validation' in payload:
        payload['validation'].pop('_parsed_rows', None)
    return jsonify(payload), status_code


def _wipe_all_non_user_tables():
    """Delete all domain tables in strict InnoDB bottom-up foreign-key order."""
    db.session.query(AdminAuditLog).delete()
    db.session.query(ExamAttemptAnswer).delete()
    db.session.query(WeakTopicMastery).delete()
    db.session.query(SubjectBookmark).delete()
    db.session.query(LectureProgress).delete()
    db.session.query(AutomationRule).delete()
    db.session.query(PortalAccessToken).delete()
    db.session.query(PortalNotification).delete()
    db.session.query(UserFeedback).delete()
    db.session.query(EmailVerification).delete()
    db.session.query(PasswordResetToken).delete()
    db.session.query(EmailQueueJob).delete()
    db.session.query(EmailLog).delete()
    db.session.query(EmailSenderAccount).delete()
    db.session.query(EmailTemplate).delete()
    db.session.query(EmailSettings).delete()
    db.session.query(ErrorReport).delete()
    db.session.query(SecurityLog).delete()
    db.session.query(TeacherNotification).delete()
    db.session.query(AdminNotification).delete()
    db.session.query(PageComment).update({PageComment.parent_id: None}, synchronize_session=False)
    db.session.query(PageComment).delete()
    db.session.query(CommentGuest).delete()
    db.session.query(ExamResult).delete()
    db.session.query(ExamGuest).delete()
    db.session.query(PrivateExamStudent).delete()
    db.session.query(PrivateExamQuestion).delete()
    db.session.query(PrivateQuestion).delete()
    db.session.query(PrivateExam).delete()
    db.session.query(Question).delete()
    db.session.query(Resource).delete()
    db.session.query(Page).delete()
    db.session.query(StudentTeacher).delete()
    db.session.query(Student).delete()
    db.session.query(GuestAccount).delete()
    db.session.query(SubjectTeacher).delete()
    db.session.query(Subject).delete()
    db.session.query(TeacherRequest).delete()
    db.session.query(User).update({User.department_id: None}, synchronize_session=False)
    db.session.query(Department).delete()
    db.session.query(FooterContactItem).delete()
    db.session.query(FaqItem).delete()
    db.session.query(SiteInfo).delete()
    db.session.query(SystemCommand).delete()
    db.session.query(Tool).delete()


_PENDING_RESTORES_SUBDIR = 'pending_restores'

_RESTORE_INSPECT_SPECS = [
    ('1_users.csv', 'Users (Admin & Teachers)', lambda: User.query.count()),
    ('2_subjects.csv', 'Subjects', lambda: Subject.query.count()),
    ('3_subject_teachers.csv', 'Subject-Teacher Links', lambda: SubjectTeacher.query.count()),
    ('4_pages.csv', 'Lectures / Pages', lambda: Page.query.count()),
    ('5_resources.csv', 'Lecture Resources', lambda: Resource.query.count()),
    ('6_questions.csv', 'Public Question Bank', lambda: Question.query.count()),
    ('7_results.csv', 'Exam & Quiz Results', lambda: ExamResult.query.count()),
    ('8_students.csv', 'Students & Unified Guests', lambda: Student.query.count()),
    ('9_commands.csv', 'System Commands', lambda: SystemCommand.query.count()),
    ('10_siteinfo.csv', 'Site CMS Pages', lambda: SiteInfo.query.count()),
    ('11_tools.csv', 'Tools Directory', lambda: Tool.query.count()),
    ('12_comments.csv', 'Lecture Comments', lambda: PageComment.query.count()),
    ('13_student_teachers.csv', 'Student-Teacher Links', lambda: StudentTeacher.query.count()),
    ('14_teacher_requests.csv', 'Teacher Applications', lambda: TeacherRequest.query.count()),
    ('15_admin_notifications.csv', 'Admin Notifications', lambda: AdminNotification.query.count()),
    ('16_teacher_notifications.csv', 'Teacher Notifications', lambda: TeacherNotification.query.count()),
    ('17_private_exams.csv', 'Private Exams', lambda: PrivateExam.query.count()),
    ('18_private_questions.csv', 'Private Questions', lambda: PrivateQuestion.query.count()),
    ('19_private_exam_questions.csv', 'Private Exam Question Links', lambda: PrivateExamQuestion.query.count()),
    ('20_comment_guests.csv', 'Legacy Comment Guests', lambda: CommentGuest.query.count()),
    ('21_exam_guests.csv', 'Legacy Exam Guests', lambda: ExamGuest.query.count()),
    ('22_faqs.csv', 'FAQs', lambda: FaqItem.query.count()),
    ('23_guest_accounts.csv', 'Legacy Guest Accounts', lambda: GuestAccount.query.count()),
    ('24_email_settings.csv', 'Email Settings', lambda: EmailSettings.query.count()),
    ('25_email_templates.csv', 'Email Templates', lambda: EmailTemplate.query.count()),
    ('26_email_logs.csv', 'Email Logs', lambda: EmailLog.query.count()),
    ('27_email_senders.csv', 'Email Sender Pool', lambda: EmailSenderAccount.query.count()),
    ('28_error_reports.csv', 'Error Reports (500)', lambda: ErrorReport.query.count()),
    ('29_security_logs.csv', 'Security Logs', lambda: SecurityLog.query.count()),
    ('30_user_feedback.csv', 'User Feedback', lambda: UserFeedback.query.count()),
    ('31_portal_notifications.csv', 'Portal Notifications', lambda: PortalNotification.query.count()),
    ('32_automation_rules.csv', 'Automation Rules', lambda: AutomationRule.query.count()),
    ('33_private_exam_students.csv', 'Private Exam Assignments', lambda: PrivateExamStudent.query.count()),
    ('34_footer_contacts.csv', 'Footer Contacts', lambda: FooterContactItem.query.count()),
    ('35_admin_audit_logs.csv', 'Admin Audit Logs', lambda: AdminAuditLog.query.count()),
    ('36_exam_attempt_answers.csv', 'Exam Attempt Answers', lambda: ExamAttemptAnswer.query.count()),
    ('37_weak_topic_mastery.csv', 'Weak Topic Mastery', lambda: WeakTopicMastery.query.count()),
    ('38_lecture_progress.csv', 'Lecture Reading Progress', lambda: LectureProgress.query.count()),
    ('39_email_queue_jobs.csv', 'Email Queue Jobs', lambda: EmailQueueJob.query.count()),
    ('40_subject_bookmarks.csv', 'Subject Bookmarks', lambda: SubjectBookmark.query.count()),
    ('41_departments.csv', 'Departments', lambda: Department.query.count()),
]


def _get_pending_restores_dir():
    return os.path.join(current_app.instance_path, _PENDING_RESTORES_SUBDIR)


def _prune_pending_restores(max_age_minutes=30):
    pending_dir = _get_pending_restores_dir()
    if not os.path.isdir(pending_dir):
        return
    cutoff = datetime.utcnow() - timedelta(minutes=max_age_minutes)
    for fname in os.listdir(pending_dir):
        fpath = os.path.join(pending_dir, fname)
        try:
            if os.path.isfile(fpath):
                mtime = datetime.utcfromtimestamp(os.path.getmtime(fpath))
                if mtime < cutoff:
                    os.remove(fpath)
        except OSError:
            pass


def _inspect_backup_zip(zip_bytes):
    """Inspect backup ZIP in memory without modifying DB; return diff summary & validation status."""
    errors = []
    warnings = []
    tables = []
    archive_version = 'Unknown'

    try:
        buf = io.BytesIO(zip_bytes)
        with zipfile.ZipFile(buf, 'r') as archive:
            file_list = set(archive.namelist())
            for req in ('1_users.csv', '2_subjects.csv'):
                if req not in file_list:
                    errors.append(_('Missing required archive file: %(name)s', name=req))

            csv_count = sum(1 for n in file_list if n.lower().endswith('.csv'))
            if '41_departments.csv' in file_list:
                archive_version = '41-CSV (v1.1.0+)'
            elif '40_subject_bookmarks.csv' in file_list:
                archive_version = '40-CSV (v1.0.0)'
            elif '39_email_queue_jobs.csv' in file_list:
                archive_version = '39-CSV (v0.9.14–v0.9.15)'
            elif '38_lecture_progress.csv' in file_list:
                archive_version = '38-CSV (v0.9.12–v0.9.13)'
            elif '35_admin_audit_logs.csv' in file_list:
                archive_version = '35-CSV (v0.9.11)'
            elif '34_footer_contacts.csv' in file_list:
                archive_version = '34-CSV (v0.9.7–v0.9.10)'
            else:
                archive_version = f'Legacy ({csv_count} CSVs)'
                warnings.append(_('Older archive format detected; newer tables will start empty.'))

            total_current = 0
            total_backup = 0
            for csv_name, label, count_fn in _RESTORE_INSPECT_SPECS:
                cur_cnt = int(count_fn() or 0)
                bak_cnt = 0
                if csv_name in file_list:
                    try:
                        with archive.open(csv_name) as f:
                            text = io.TextIOWrapper(f, encoding='utf-8-sig', newline='')
                            reader = csv.DictReader(text)
                            rows = list(reader)
                            bak_cnt = len(rows)
                            if csv_name == '1_users.csv':
                                for idx, r in enumerate(rows, start=1):
                                    if not r.get('ID') or not r.get('Name') or not r.get('Email') or not r.get('Password_Hash'):
                                        errors.append(_('Invalid row %(idx)s in 1_users.csv (missing ID/Name/Email/Password_Hash).', idx=idx))
                                        break
                                    int(r['ID'])
                    except Exception as parse_err:
                        errors.append(_('Error parsing %(file)s: %(err)s', file=csv_name, err=str(parse_err)))
                total_current += cur_cnt
                total_backup += bak_cnt
                tables.append({
                    'csv': csv_name,
                    'label': label,
                    'current': cur_cnt,
                    'backup': bak_cnt,
                    'delta': bak_cnt - cur_cnt,
                })
    except zipfile.BadZipFile:
        errors.append(_('Uploaded file is not a valid ZIP archive.'))
        total_current = 0
        total_backup = 0
    except Exception as exc:
        errors.append(str(exc))
        total_current = 0
        total_backup = 0

    return {
        'valid': len(errors) == 0,
        'archive_version': archive_version,
        'errors': errors,
        'warnings': warnings,
        'tables': tables,
        'total_current': total_current,
        'total_backup': total_backup,
    }


def _render_restore_center_page(form, restore_preview=None, preview_token=None):
    es = get_email_settings()
    pool_status = get_email_pool_status()
    auto_backup_form = AutoBackupSettingsForm(obj=es)
    cron_url = url_for('analytics.cron_auto_backup', token=es.backup_cron_token, _external=True)
    digest_url = url_for('analytics.cron_daily_digest', token=es.backup_cron_token, _external=True)
    latest_disk = _get_latest_disk_backup_path()
    return render_template(
        'admin/restore_center.html',
        form=form,
        auto_backup_form=auto_backup_form,
        email_settings=es,
        pool_status=pool_status,
        cron_url=cron_url,
        digest_url=digest_url,
        latest_disk_exists=bool(latest_disk),
        restore_preview=restore_preview,
        preview_token=preview_token,
    )


def _execute_restore_from_zip_bytes(zip_bytes, audit_action='system_restore'):
    """Execute atomic wipe and restore from raw backup ZIP bytes."""
    zip_buffer = io.BytesIO(zip_bytes)
    with zipfile.ZipFile(zip_buffer, 'r') as archive:
                file_list = archive.namelist()
                required_files = ['1_users.csv', '2_subjects.csv']
                if not all(f in file_list for f in required_files):
                    raise ValueError(_('Invalid Backup Format. Missing core CSV files.'))

                def stream_csv(filename):
                    if filename not in file_list:
                        return
                    with archive.open(filename) as f:
                        text = io.TextIOWrapper(f, encoding='utf-8-sig', newline='')
                        reader = csv.DictReader(text)
                        for row in reader:
                            yield row

                def clean_newlines(text):
                    if not text:
                        return text
                    return text.replace('\r\n', '\n').replace('\r', '\n')

                # 0. Pre-validate: fully parse every CSV BEFORE touching the DB
                try:
                    user_rows = list(stream_csv('1_users.csv'))
                    for _fname in file_list:
                        if _fname.lower().endswith('.csv') and _fname != '1_users.csv':
                            for _row in stream_csv(_fname):
                                pass
                    for _r in user_rows:
                        int(_r['ID']); _r['Name']; _r['Email']; _r['Password_Hash']
                except Exception as parse_err:
                    raise ValueError(str(_('Invalid Backup Format. Missing core CSV files.')) + f' ({parse_err})')

                # 1. Wipe existing domain tables bottom-up (same transaction, no intermediate commit)
                _wipe_all_non_user_tables()
                db.session.flush()

                # A0. Departments FIRST so User, TeacherRequest, Subject & Student department_id FKs resolve
                for row in stream_csv('41_departments.csv'):
                    db.session.add(Department(
                        id=int(row['ID']),
                        name_en=row['Name_EN'],
                        name_ku=row.get('Name_KU') or None,
                        description_en=clean_newlines(row.get('Description_EN', '')) or None,
                        description_ku=clean_newlines(row.get('Description_KU', '')) or None,
                        created_at=_parse_dt(row.get('Created_At', ''), default_now=True),
                    ))
                db.session.flush()

                # A. Users (Upsert + remove stale users not in backup)
                restored_uids = {int(r['ID']) for r in user_rows}
                if restored_uids:
                    User.query.filter(~User.id.in_(restored_uids)).delete(synchronize_session=False)
                    db.session.flush()
                db.session.expire_all()
                for row in user_rows:
                    uid = int(row['ID'])
                    existing = User.query.get(uid)
                    target = existing if existing else User(id=uid)
                    target.username = row['Name']
                    target.username_kurdish = row.get('Name_KU') or None
                    target.email = row['Email']
                    target.email_verified = (row.get('Email_Verified', 'True') == 'True')
                    target.password_hash = row['Password_Hash']
                    target.gender = row.get('Gender') or None
                    target.birth_date = _parse_date(row.get('Birth_Date', ''))
                    target.bio = row.get('Bio') or None
                    target.bio_ku = row.get('Bio_KU') or None
                    target.is_admin = (row.get('Is_Admin') == 'True')
                    target.show_name_on_subject = (row.get('Show_Name_On_Subject') == 'True')
                    target.preferred_lang = row.get('Preferred_Lang') or 'en'
                    target.email_notifications_enabled = (row.get('Email_Notifications_Enabled', 'True') == 'True')
                    target.accept_student_messages = (row.get('Accept_Student_Messages', 'True') == 'True')
                    raw_types = row.get('Admin_Email_Notif_Types')
                    if 'Admin_Email_Notif_Types' in row:
                        if raw_types in (None, '', '__DEFAULT__'):
                            target.admin_email_notif_types = None
                        elif raw_types == '__EMPTY__':
                            target.admin_email_notif_types = ''
                        else:
                            target.admin_email_notif_types = raw_types
                    target.email_digest_mode = row.get('Email_Digest_Mode') or 'instant'
                    target.profile_public = (row.get('Profile_Public', 'True') == 'True')
                    target.profile_show_name = (row.get('Profile_Show_Name', 'True') == 'True')
                    target.profile_show_bio = (row.get('Profile_Show_Bio', 'True') == 'True')
                    target.profile_show_age = (row.get('Profile_Show_Age', 'True') == 'True')
                    target.profile_show_gender = (row.get('Profile_Show_Gender', 'True') == 'True')
                    target.department_id = int(row['Department_ID']) if row.get('Department_ID') else None
                    if not existing:
                        db.session.add(target)
                db.session.flush()

                # B. TeacherRequests
                for row in stream_csv('14_teacher_requests.csv'):
                    db.session.add(TeacherRequest(
                        id=int(row['ID']),
                        name_en=row['Name_EN'],
                        name_ku=row['Name_KU'],
                        email=row['Email'],
                        password_hash=row['Password_Hash'],
                        gender=row.get('Gender') or 'other',
                        birth_date=_parse_date(row.get('Birth_Date', '')) or date(2000, 1, 1),
                        bio=row.get('Bio') or None,
                        bio_ku=row.get('Bio_KU') or None,
                        reason=row['Reason'],
                        reason_ku=row.get('Reason_KU') or None,
                        department_id=int(row['Department_ID']) if row.get('Department_ID') else None,
                        custom_department=row.get('Custom_Department') or None,
                        status=row.get('Status') or 'pending',
                        reviewed_by_id=int(row['Reviewed_By_ID']) if row.get('Reviewed_By_ID') else None,
                        reviewed_at=_parse_dt(row.get('Reviewed_At', '')),
                        admin_note=row.get('Admin_Note') or None,
                        created_at=_parse_dt(row.get('Created_At', ''), default_now=True)
                    ))
                db.session.flush()

                # C. Subjects
                for row in stream_csv('2_subjects.csv'):
                    _ex_lim = (row.get('Exam_Question_Limit') or '').strip()
                    db.session.add(Subject(
                        id=int(row['ID']),
                        name=row['Name'],
                        name_kurdish=row.get('Name_KU') or None,
                        slug=row['Slug'],
                        description=clean_newlines(row.get('Description', '')),
                        description_kurdish=clean_newlines(row.get('Description_KU', '')) or None,
                        teacher_id=int(row['Teacher_ID']),
                        department_id=int(row['Department_ID']) if row.get('Department_ID') else None,
                        is_public=(row.get('Is_Public', 'True') == 'True'),
                        exam_student_only=(row.get('Exam_Student_Only', 'False') == 'True'),
                        exam_shuffle_questions=(row.get('Exam_Shuffle_Questions', 'False') == 'True'),
                        exam_shuffle_options=(row.get('Exam_Shuffle_Options', 'False') == 'True'),
                        exam_question_limit=int(_ex_lim) if _ex_lim.isdigit() and int(_ex_lim) > 0 else None,
                    ))
                db.session.flush()

                # D. SubjectTeachers (or auto-reconstruct from Subject.teacher_id on older backups)
                if '3_subject_teachers.csv' in file_list:
                    for row in stream_csv('3_subject_teachers.csv'):
                        db.session.add(SubjectTeacher(
                            id=int(row['ID']),
                            subject_id=int(row['Subject_ID']),
                            teacher_id=int(row['Teacher_ID']),
                            is_primary=(row.get('Is_Primary') == 'True'),
                            show_name=(row.get('Show_Name', 'True') == 'True'),
                            added_at=_parse_dt(row.get('Added_At', ''), default_now=True)
                        ))
                else:
                    for subj in Subject.query.all():
                        db.session.add(SubjectTeacher(
                            subject_id=subj.id,
                            teacher_id=subj.teacher_id,
                            is_primary=True,
                            show_name=bool(subj.teacher.show_name_on_subject) if subj.teacher else True
                        ))
                db.session.flush()

                # E0. Unified GuestAccounts BEFORE Students (so Student.linked_guest_account_id FK succeeds!)
                for row in stream_csv('23_guest_accounts.csv'):
                    db.session.add(GuestAccount(
                        id=int(row['ID']),
                        guest_code=row['Guest_Code'],
                        portal_code=row.get('Portal_Code') or None,
                        email=row['Email'],
                        email_verified=(row.get('Email_Verified', 'True') == 'True'),
                        email_notifications_enabled=(row.get('Email_Notifications_Enabled', 'True') == 'True'),
                        preferred_lang=row.get('Preferred_Lang') or 'en',
                        name=row.get('Name') or None,
                        birth_date=_parse_date(row.get('Birth_Date', '')) or date(2000, 1, 1),
                        gender=row.get('Gender') or None,
                        personality_info=row.get('Personality_Info') or None,
                        created_at=_parse_dt(row.get('Created_At', ''), default_now=True)
                    ))
                db.session.flush()

                # E. Students & Unified Guests
                for row in stream_csv('8_students.csv'):
                    db.session.add(Student(
                        id=int(row['ID']),
                        name_en=row['Name_EN'],
                        name_ku=row['Name_KU'],
                        email=row.get('Email') or None,
                        email_verified=(row.get('Email_Verified', 'True') == 'True'),
                        email_notifications_enabled=(row.get('Email_Notifications_Enabled', 'True') == 'True'),
                        preferred_lang=row.get('Preferred_Lang') or 'en',
                        portal_code=row.get('Portal_Code') or None,
                        birth_date=_parse_date(row.get('Birth_Date', '')) or date(2000, 1, 1),
                        gender=row.get('Gender') or 'other',
                        department_id=int(row['Department_ID']) if row.get('Department_ID') else None,
                        department_en=row.get('Department_EN') or '',
                        department_ku=row.get('Department_KU') or '',
                        is_student=(row.get('Is_Student', 'True') == 'True'),
                        bio_en=clean_newlines(row.get('Bio_EN', '')) or None,
                        bio_ku=clean_newlines(row.get('Bio_KU', '')) or None,
                        student_code=row['Student_Code'],
                        linked_guest_account_id=int(row['Linked_Guest_Account_ID']) if row.get('Linked_Guest_Account_ID') else None,
                        created_by_id=int(row['Created_By_ID']) if row.get('Created_By_ID') else None,
                        created_at=_parse_dt(row.get('Created_At', ''), default_now=True)
                    ))
                db.session.flush()

                # F. StudentTeachers
                for row in stream_csv('13_student_teachers.csv'):
                    db.session.add(StudentTeacher(
                        id=int(row['ID']),
                        student_id=int(row['Student_ID']),
                        teacher_id=int(row['Teacher_ID']),
                        assigned_at=_parse_dt(row.get('Assigned_At', ''), default_now=True)
                    ))
                db.session.flush()

                # G. Pages (Lectures)
                batch = []
                for row in stream_csv('4_pages.csv'):
                    _qz_lim = (row.get('Quiz_Question_Limit') or '').strip()
                    batch.append(Page(
                        id=int(row['ID']),
                        subject_id=int(row['Subject_ID']),
                        title=row['Title'],
                        title_kurdish=row.get('Title_KU') or None,
                        content_body=clean_newlines(row['Content_EN']),
                        content_body_kurdish=clean_newlines(row.get('Content_KU', '')) or None,
                        quiz_student_only=(row.get('Quiz_Student_Only', 'False') == 'True'),
                        quiz_shuffle_questions=(row.get('Quiz_Shuffle_Questions', 'False') == 'True'),
                        quiz_shuffle_options=(row.get('Quiz_Shuffle_Options', 'False') == 'True'),
                        quiz_question_limit=int(_qz_lim) if _qz_lim.isdigit() and int(_qz_lim) > 0 else None,
                        last_edited_by_admin=(row.get('Last_Edited_By_Admin', 'False') == 'True'),
                    ))
                    if len(batch) >= 50:
                        db.session.add_all(batch)
                        db.session.flush()
                        batch = []
                if batch:
                    db.session.add_all(batch)
                    db.session.flush()

                # H. Resources
                for row in stream_csv('5_resources.csv'):
                    db.session.add(Resource(
                        id=int(row['ID']),
                        page_id=int(row['Page_ID']),
                        title=row['Title'],
                        title_kurdish=row.get('Title_KU') or None,
                        link=row['Link']
                    ))
                db.session.flush()

                # I. Questions
                batch = []
                for row in stream_csv('6_questions.csv'):
                    pid = int(row['Page_ID']) if row.get('Page_ID') else None
                    batch.append(Question(
                        id=int(row['ID']),
                        subject_id=int(row['Subject_ID']),
                        page_id=pid,
                        question_text=clean_newlines(row['Question_Text']),
                        question_text_kurdish=clean_newlines(row.get('Question_Text_KU', '')) or None,
                        option_a=clean_newlines(row['Option_A']),
                        option_b=clean_newlines(row['Option_B']),
                        option_c=clean_newlines(row['Option_C']),
                        option_d=clean_newlines(row['Option_D']),
                        option_a_kurdish=clean_newlines(row.get('Option_A_KU', '')) or None,
                        option_b_kurdish=clean_newlines(row.get('Option_B_KU', '')) or None,
                        option_c_kurdish=clean_newlines(row.get('Option_C_KU', '')) or None,
                        option_d_kurdish=clean_newlines(row.get('Option_D_KU', '')) or None,
                        correct_answer=row['Correct'],
                        is_kurdish=(row.get('Is_Kurdish') == 'True'),
                        lock_options=(row.get('Lock_Options', 'False') == 'True'),
                        explanation_en=clean_newlines(row.get('Explanation_EN', '')) or None,
                        explanation_ku=clean_newlines(row.get('Explanation_KU', '')) or None,
                    ))
                    if len(batch) >= 100:
                        db.session.add_all(batch)
                        db.session.flush()
                        batch = []
                if batch:
                    db.session.add_all(batch)
                    db.session.flush()

                # I2. PrivateExams, PrivateQuestions, PrivateExamQuestions, CommentGuests & ExamGuests
                for row in stream_csv('17_private_exams.csv'):
                    _pq_lim = (row.get('Question_Limit') or '').strip()
                    db.session.add(PrivateExam(
                        id=int(row['ID']),
                        subject_id=int(row['Subject_ID']),
                        title=row['Title'],
                        title_kurdish=row.get('Title_KU') or None,
                        access_token=row['Access_Token'],
                        is_active=(row.get('Is_Active', 'True') == 'True'),
                        restrict_to_assigned_students=(row.get('Restrict_To_Assigned_Students', 'False') == 'True'),
                        shuffle_questions=(row.get('Shuffle_Questions', 'False') == 'True'),
                        shuffle_options=(row.get('Shuffle_Options', 'False') == 'True'),
                        question_limit=int(_pq_lim) if _pq_lim.isdigit() and int(_pq_lim) > 0 else None,
                        created_by_id=int(row['Created_By_ID']) if row.get('Created_By_ID') else None,
                        created_at=_parse_dt(row.get('Created_At', ''), default_now=True)
                    ))
                db.session.flush()

                for row in stream_csv('18_private_questions.csv'):
                    db.session.add(PrivateQuestion(
                        id=int(row['ID']),
                        subject_id=int(row['Subject_ID']),
                        question_text=clean_newlines(row['Question_Text']),
                        question_text_kurdish=clean_newlines(row.get('Question_Text_KU', '')) or None,
                        option_a=clean_newlines(row['Option_A']),
                        option_b=clean_newlines(row['Option_B']),
                        option_c=clean_newlines(row['Option_C']),
                        option_d=clean_newlines(row['Option_D']),
                        option_a_kurdish=clean_newlines(row.get('Option_A_KU', '')) or None,
                        option_b_kurdish=clean_newlines(row.get('Option_B_KU', '')) or None,
                        option_c_kurdish=clean_newlines(row.get('Option_C_KU', '')) or None,
                        option_d_kurdish=clean_newlines(row.get('Option_D_KU', '')) or None,
                        correct_answer=row['Correct'],
                        lock_options=(row.get('Lock_Options', 'False') == 'True'),
                        explanation_en=clean_newlines(row.get('Explanation_EN', '')) or None,
                        explanation_ku=clean_newlines(row.get('Explanation_KU', '')) or None,
                        created_at=_parse_dt(row.get('Created_At', ''), default_now=True)
                    ))
                db.session.flush()

                for row in stream_csv('19_private_exam_questions.csv'):
                    db.session.add(PrivateExamQuestion(
                        id=int(row['ID']),
                        private_exam_id=int(row['Private_Exam_ID']),
                        private_question_id=int(row['Private_Question_ID'])
                    ))
                db.session.flush()

                for row in stream_csv('20_comment_guests.csv'):
                    db.session.add(CommentGuest(
                        id=int(row['ID']),
                        guest_code=row['Guest_Code'],
                        email=row.get('Email') or None,
                        author_name=row['Author_Name'],
                        author_birth_date=_parse_date(row.get('Author_Birth_Date', '')) or date(2000, 1, 1),
                        personality_info=row.get('Personality_Info') or None,
                        created_at=_parse_dt(row.get('Created_At', ''), default_now=True)
                    ))

                for row in stream_csv('21_exam_guests.csv'):
                    db.session.add(ExamGuest(
                        id=int(row['ID']),
                        guest_code=row['Guest_Code'],
                        email=row.get('Email') or None,
                        taker_name=row.get('Taker_Name') or None,
                        taker_birth_date=_parse_date(row.get('Taker_Birth_Date', '')) or date(2000, 1, 1),
                        taker_gender=row.get('Taker_Gender') or 'other',
                        created_at=_parse_dt(row.get('Created_At', ''), default_now=True)
                    ))
                db.session.flush()

                # J. ExamResults
                batch = []
                for row in stream_csv('7_results.csv'):
                    batch.append(ExamResult(
                        id=int(row['ID']),
                        subject_id=int(row['Subject_ID']),
                        page_id=int(row['Page_ID']) if row.get('Page_ID') else None,
                        private_exam_id=int(row['Private_Exam_ID']) if row.get('Private_Exam_ID') else None,
                        student_record_id=int(row['Student_Record_ID']) if row.get('Student_Record_ID') else None,
                        guest_account_id=int(row['Guest_Account_ID']) if row.get('Guest_Account_ID') else None,
                        exam_guest_id=int(row['Exam_Guest_ID']) if row.get('Exam_Guest_ID') else None,
                        score=int(row['Score']),
                        correct_count=int(row['Correct_Count']) if row.get('Correct_Count') else None,
                        total_questions=int(row['Total_Questions']) if row.get('Total_Questions') else None,
                        taker_name=row.get('Taker_Name') or None,
                        taker_email=row.get('Taker_Email') or None,
                        taker_birth_date=_parse_date(row.get('Taker_Birth_Date', '')),
                        taker_gender=row.get('Taker_Gender') or None,
                        date_submitted=_parse_dt(row.get('Date_Submitted', ''), default_now=True)
                    ))
                    if len(batch) >= 100:
                        db.session.add_all(batch)
                        db.session.flush()
                        batch = []
                if batch:
                    db.session.add_all(batch)
                    db.session.flush()

                # K. PageComments (Top-level parents first, then replies)
                reply_rows = []
                for row in stream_csv('12_comments.csv'):
                    if row.get('Parent_ID'):
                        reply_rows.append((int(row['ID']), int(row['Parent_ID'])))
                    db.session.add(PageComment(
                        id=int(row['ID']),
                        page_id=int(row['Page_ID']),
                        parent_id=None,
                        author_user_id=int(row['Author_User_ID']) if row.get('Author_User_ID') else None,
                        student_record_id=int(row['Student_Record_ID']) if row.get('Student_Record_ID') else None,
                        guest_account_id=int(row['Guest_Account_ID']) if row.get('Guest_Account_ID') else None,
                        comment_guest_id=int(row['Comment_Guest_ID']) if row.get('Comment_Guest_ID') else None,
                        is_teacher_reply=(row.get('Is_Teacher_Reply') == 'True'),
                        is_read_by_admin=(row.get('Is_Read_By_Admin') == 'True'),
                        author_name=row['Author_Name'],
                        author_email=row.get('Author_Email') or None,
                        author_birth_date=_parse_date(row.get('Author_Birth_Date', '')),
                        author_age=int(row['Author_Age']) if row.get('Author_Age') else None,
                        personality_info=row.get('Personality_Info') or None,
                        comment_text=clean_newlines(row['Comment_Text']),
                        created_at=_parse_dt(row.get('Created_At', ''), default_now=True)
                    ))
                db.session.flush()

                db.session.flush()
                for _cid, _pid in reply_rows:
                    _c = db.session.get(PageComment, _cid)
                    if _c is not None:
                        _c.parent_id = _pid
                db.session.flush()

                # L. Commands, SiteInfo, Tools
                for row in stream_csv('9_commands.csv'):
                    cmd_kwargs = {
                        'title': row['Title'],
                        'title_kurdish': row.get('Title_KU') or None,
                        'command_text': row['Command'],
                        'description': clean_newlines(row.get('Description', '')) or None,
                        'description_kurdish': clean_newlines(row.get('Description_KU', '')) or None
                    }
                    if row.get('ID'):
                        cmd_kwargs['id'] = int(row['ID'])
                    db.session.add(SystemCommand(**cmd_kwargs))

                for row in stream_csv('10_siteinfo.csv'):
                    info_kwargs = {
                        'key': row['Key'],
                        'title': row['Title'],
                        'title_kurdish': row.get('Title_KU') or None,
                        'content': clean_newlines(row.get('Content', '')),
                        'content_kurdish': clean_newlines(row.get('Content_KU', '')) or None,
                        'last_updated': _parse_dt(row.get('Last_Updated', ''), default_now=True)
                    }
                    if row.get('ID'):
                        info_kwargs['id'] = int(row['ID'])
                    db.session.add(SiteInfo(**info_kwargs))
                db.session.flush()

                for row in stream_csv('11_tools.csv'):
                    db.session.add(Tool(
                        id=int(row['ID']),
                        title=row['Title'],
                        title_kurdish=row.get('Title_KU') or None,
                        link=row['Link'],
                        description=clean_newlines(row.get('Description', '')) or None,
                        description_kurdish=clean_newlines(row.get('Description_KU', '')) or None,
                        created_at=_parse_dt(row.get('Created_At', ''), default_now=True)
                    ))
                db.session.flush()

                # M. AdminNotifications & TeacherNotifications
                for row in stream_csv('15_admin_notifications.csv'):
                    db.session.add(AdminNotification(
                        id=int(row['ID']),
                        notification_type=row['Notification_Type'],
                        title=row['Title'],
                        message=clean_newlines(row['Message']),
                        actor_type=row.get('Actor_Type') or None,
                        actor_id=int(row['Actor_ID']) if row.get('Actor_ID') else None,
                        actor_name=row.get('Actor_Name') or None,
                        related_subject_id=int(row['Related_Subject_ID']) if row.get('Related_Subject_ID') else None,
                        related_page_id=int(row['Related_Page_ID']) if row.get('Related_Page_ID') else None,
                        related_question_id=int(row['Related_Question_ID']) if row.get('Related_Question_ID') else None,
                        is_checked=(row.get('Is_Checked') == 'True'),
                        checked_at=_parse_dt(row.get('Checked_At', '')),
                        is_deleted=(row.get('Is_Deleted') == 'True'),
                        delete_scheduled_at=_parse_dt(row.get('Delete_Scheduled_At', '')),
                        created_at=_parse_dt(row.get('Created_At', ''), default_now=True)
                    ))

                for row in stream_csv('16_teacher_notifications.csv'):
                    db.session.add(TeacherNotification(
                        id=int(row['ID']),
                        teacher_id=int(row['Teacher_ID']),
                        sender_id=int(row['Sender_ID']) if row.get('Sender_ID') else None,
                        notification_type=row['Notification_Type'],
                        title=row['Title'],
                        message=clean_newlines(row['Message']),
                        related_subject_id=int(row['Related_Subject_ID']) if row.get('Related_Subject_ID') else None,
                        related_page_id=int(row['Related_Page_ID']) if row.get('Related_Page_ID') else None,
                        is_read=(row.get('Is_Read') == 'True'),
                        created_at=_parse_dt(row.get('Created_At', ''), default_now=True)
                    ))

                # N. FaqItems (v0.9.2)
                for row in stream_csv('22_faqs.csv'):
                    faq_kwargs = {
                        'question': clean_newlines(row['Question']),
                        'question_kurdish': clean_newlines(row.get('Question_KU', '')) or None,
                        'answer': clean_newlines(row['Answer']),
                        'answer_kurdish': clean_newlines(row.get('Answer_KU', '')) or None,
                        'sort_order': int(row['Sort_Order']) if row.get('Sort_Order') else 0,
                        'created_at': _parse_dt(row.get('Created_At', ''), default_now=True)
                    }
                    if row.get('ID'):
                        faq_kwargs['id'] = int(row['ID'])
                    db.session.add(FaqItem(**faq_kwargs))

                # O. EmailSettings, EmailSenders, EmailTemplates, EmailLogs, ErrorReports & SecurityLogs (v0.9.3 / v0.9.4)
                for row in stream_csv('24_email_settings.csv'):
                    db.session.add(EmailSettings(
                        id=int(row['ID']),
                        provider=row.get('Provider') or 'console',
                        sender_email=row['Sender_Email'],
                        sender_name=row.get('Sender_Name') or 'StatInfoPRO',
                        api_key=row.get('API_Key') or None,
                        smtp_host=row.get('SMTP_Host') or None,
                        smtp_port=int(row['SMTP_Port']) if row.get('SMTP_Port') else 587,
                        smtp_username=row.get('SMTP_Username') or None,
                        smtp_password=row.get('SMTP_Password') or None,
                        smtp_use_tls=(row.get('SMTP_Use_TLS', 'True') == 'True'),
                        smtp_use_ssl=(row.get('SMTP_Use_SSL', 'False') == 'True'),
                        check_mx_records=(row.get('Check_MX_Records', 'True') == 'True'),
                        require_email_verification=(row.get('Require_Email_Verification', 'True') == 'True'),
                        auto_backup_enabled=(row.get('Auto_Backup_Enabled', 'True') == 'True'),
                        backup_interval_hours=int(row['Backup_Interval_Hours']) if row.get('Backup_Interval_Hours') else 6,
                        backup_recipient_mode=row.get('Backup_Recipient_Mode') or 'first_admin',
                        backup_custom_emails=row.get('Backup_Custom_Emails') or None,
                        backup_cron_token=row.get('Backup_Cron_Token') or None,
                        quota_pause_threshold_pct=int(row['Quota_Pause_Threshold_Pct']) if row.get('Quota_Pause_Threshold_Pct') else 85,
                        queue_auto_process=(row.get('Queue_Auto_Process', 'True') == 'True'),
                        queue_policy_json=row.get('Queue_Policy_JSON') or None,
                        backup_emergency_mode=(row.get('Backup_Emergency_Mode', 'True') == 'True'),
                    ))

                for row in stream_csv('27_email_senders.csv'):
                    db.session.add(EmailSenderAccount(
                        id=int(row['ID']),
                        label=row['Label'],
                        priority=int(row['Priority']) if row.get('Priority') else 1,
                        provider=row.get('Provider') or 'console',
                        sender_email=row['Sender_Email'],
                        sender_name=row.get('Sender_Name') or 'StatInfoPRO',
                        api_key=row.get('API_Key') or None,
                        smtp_host=row.get('SMTP_Host') or None,
                        smtp_port=int(row['SMTP_Port']) if row.get('SMTP_Port') else 587,
                        smtp_username=row.get('SMTP_Username') or None,
                        smtp_password=row.get('SMTP_Password') or None,
                        smtp_use_tls=(row.get('SMTP_Use_TLS', 'True') == 'True'),
                        smtp_use_ssl=(row.get('SMTP_Use_SSL', 'False') == 'True'),
                        daily_limit=int(row['Daily_Limit']) if row.get('Daily_Limit') else 300,
                        is_active=(row.get('Is_Active', 'True') == 'True'),
                        last_error=clean_newlines(row.get('Last_Error', '')) or None,
                        created_at=_parse_dt(row.get('Created_At', ''), default_now=True),
                    ))
                db.session.flush()

                for row in stream_csv('25_email_templates.csv'):
                    db.session.add(EmailTemplate(
                        id=int(row['ID']),
                        template_key=row['Template_Key'],
                        name_en=row['Name_EN'],
                        name_ku=row.get('Name_KU') or None,
                        description_en=clean_newlines(row.get('Description_EN', '')) or None,
                        description_ku=clean_newlines(row.get('Description_KU', '')) or None,
                        subject_en=row['Subject_EN'],
                        subject_ku=row.get('Subject_KU') or None,
                        body_en=clean_newlines(row['Body_EN']),
                        body_ku=clean_newlines(row.get('Body_KU', '')) or None,
                        placeholders_hint=row.get('Placeholders_Hint') or None,
                        is_enabled=(row.get('Is_Enabled', 'True') == 'True'),
                    ))

                for row in stream_csv('26_email_logs.csv'):
                    db.session.add(EmailLog(
                        id=int(row['ID']),
                        recipient_email=row['Recipient_Email'],
                        sender_email=row.get('Sender_Email') or None,
                        sender_account_id=int(row['Sender_Account_ID']) if row.get('Sender_Account_ID') else None,
                        template_key=row.get('Template_Key') or None,
                        email_category=row.get('Email_Category') or 'essential',
                        subject=row['Subject'],
                        body_preview=clean_newlines(row.get('Body_Preview', '')) or None,
                        provider=row.get('Provider') or None,
                        status=row.get('Status') or 'sent',
                        error_message=clean_newlines(row.get('Error_Message', '')) or None,
                        created_at=_parse_dt(row.get('Created_At', ''), default_now=True),
                    ))

                for row in stream_csv('28_error_reports.csv'):
                    db.session.add(ErrorReport(
                        id=int(row['ID']),
                        ref_code=row['Ref_Code'],
                        fingerprint=row['Fingerprint'],
                        status_code=int(row['Status_Code']) if row.get('Status_Code') else 500,
                        request_path=row.get('Request_Path') or None,
                        request_method=row.get('Request_Method') or None,
                        error_type=row['Error_Type'],
                        error_message=clean_newlines(row.get('Error_Message', '')) or None,
                        traceback_text=clean_newlines(row.get('Traceback_Text', '')) or None,
                        user_role=row.get('User_Role') or None,
                        user_id=int(row['User_ID']) if row.get('User_ID') else None,
                        reporter_email=row.get('Reporter_Email') or None,
                        user_feedback=clean_newlines(row.get('User_Feedback', '')) or None,
                        hit_count=int(row['Hit_Count']) if row.get('Hit_Count') else 1,
                        status=row.get('Status') or 'open',
                        admin_note=clean_newlines(row.get('Admin_Note', '')) or None,
                        resolved_by_id=int(row['Resolved_By_ID']) if row.get('Resolved_By_ID') else None,
                        resolved_at=_parse_dt(row.get('Resolved_At', '')),
                        guest_account_id=int(row['Guest_Account_ID']) if row.get('Guest_Account_ID') else None,
                        student_record_id=int(row['Student_Record_ID']) if row.get('Student_Record_ID') else None,
                        last_emailed_at=_parse_dt(row.get('Last_Emailed_At', '')),
                        created_at=_parse_dt(row.get('Created_At', ''), default_now=True),
                    ))

                for row in stream_csv('29_security_logs.csv'):
                    db.session.add(SecurityLog(
                        id=int(row['ID']),
                        event_type=row['Event_Type'],
                        actor_label=row.get('Actor_Label') or None,
                        actor_email=row.get('Actor_Email') or None,
                        ip_address=row.get('IP_Address') or None,
                        details=clean_newlines(row.get('Details', '')) or None,
                        created_at=_parse_dt(row.get('Created_At', ''), default_now=True),
                    ))

                for row in stream_csv('30_user_feedback.csv'):
                    db.session.add(UserFeedback(
                        id=int(row['ID']),
                        guest_account_id=int(row['Guest_Account_ID']) if row.get('Guest_Account_ID') else None,
                        student_record_id=int(row['Student_Record_ID']) if row.get('Student_Record_ID') else None,
                        user_id=int(row['User_ID']) if row.get('User_ID') else None,
                        author_name=row['Author_Name'],
                        author_email=row.get('Author_Email') or None,
                        source_page=row.get('Source_Page') or None,
                        feedback_text=clean_newlines(row['Feedback_Text']),
                        admin_reply=clean_newlines(row.get('Admin_Reply', '')) or None,
                        replied_by_id=int(row['Replied_By_ID']) if row.get('Replied_By_ID') else None,
                        replied_at=_parse_dt(row.get('Replied_At', '')),
                        created_at=_parse_dt(row.get('Created_At', ''), default_now=True),
                    ))

                for row in stream_csv('31_portal_notifications.csv'):
                    db.session.add(PortalNotification(
                        id=int(row['ID']),
                        recipient_type=row['Recipient_Type'],
                        guest_account_id=int(row['Guest_Account_ID']) if row.get('Guest_Account_ID') else None,
                        student_record_id=int(row['Student_Record_ID']) if row.get('Student_Record_ID') else None,
                        notification_type=row['Notification_Type'],
                        title=row['Title'],
                        message=clean_newlines(row.get('Message', '')),
                        sender_user_id=int(row['Sender_User_ID']) if row.get('Sender_User_ID') else None,
                        related_url=row.get('Related_URL') or None,
                        is_read=(row.get('Is_Read') == 'True'),
                        created_at=_parse_dt(row.get('Created_At', ''), default_now=True),
                    ))

                for row in stream_csv('32_automation_rules.csv'):
                    db.session.add(AutomationRule(
                        id=int(row['ID']),
                        name=row['Name'],
                        description=clean_newlines(row.get('Description', '')) or None,
                        trigger_event=row['Trigger_Event'],
                        match_mode=row.get('Match_Mode') or 'all',
                        conditions_json=row.get('Conditions_JSON') or '[]',
                        action_channels=row.get('Action_Channels') or 'both',
                        recipient_target=row.get('Recipient_Target') or 'all_admins',
                        custom_recipients=row.get('Custom_Recipients') or None,
                        subject_en=row['Subject_EN'],
                        subject_ku=row.get('Subject_KU') or None,
                        body_en=clean_newlines(row['Body_EN']),
                        body_ku=clean_newlines(row.get('Body_KU', '')) or None,
                        is_critical=(row.get('Is_Critical') == 'True'),
                        cooldown_minutes=int(row['Cooldown_Minutes']) if row.get('Cooldown_Minutes') else 0,
                        is_enabled=(row.get('Is_Enabled', 'True') == 'True'),
                        delivery_mode=(row.get('Delivery_Mode') or 'queue'),
                        is_preset=(row.get('Is_Preset') == 'True'),
                        preset_key=row.get('Preset_Key') or None,
                        trigger_count=int(row['Trigger_Count']) if row.get('Trigger_Count') else 0,
                        last_triggered_at=_parse_dt(row.get('Last_Triggered_At', '')),
                        created_by_id=int(row['Created_By_ID']) if row.get('Created_By_ID') else None,
                        created_at=_parse_dt(row.get('Created_At', ''), default_now=True),
                    ))

                for row in stream_csv('33_private_exam_students.csv'):
                    db.session.add(PrivateExamStudent(
                        id=int(row['ID']),
                        private_exam_id=int(row['Private_Exam_ID']),
                        student_id=int(row['Student_ID']),
                        assigned_at=_parse_dt(row.get('Assigned_At', ''), default_now=True),
                    ))

                for row in stream_csv('34_footer_contacts.csv'):
                    db.session.add(FooterContactItem(
                        id=int(row['ID']),
                        item_type=row.get('Item_Type') or 'custom',
                        label_en=row.get('Label_EN') or 'Link',
                        label_ku=row.get('Label_KU') or None,
                        value=row.get('Value') or '',
                        url=row.get('URL') or None,
                        icon_class=row.get('Icon_Class') or 'fas fa-link',
                        display_mode=row.get('Display_Mode') or 'icon_and_label',
                        color_style=row.get('Color_Style') or 'primary',
                        custom_color=row.get('Custom_Color') or None,
                        is_visible=(row.get('Is_Visible', 'True') == 'True'),
                        sort_order=int(row['Sort_Order']) if row.get('Sort_Order') else 0,
                        created_at=_parse_dt(row.get('Created_At', ''), default_now=True),
                    ))

                for row in stream_csv('35_admin_audit_logs.csv'):
                    db.session.add(AdminAuditLog(
                        id=int(row['ID']),
                        actor_user_id=int(row['Actor_User_ID']) if row.get('Actor_User_ID') else None,
                        actor_name=row.get('Actor_Name') or 'System',
                        actor_email=row.get('Actor_Email') or None,
                        action_type=row.get('Action_Type') or 'unknown',
                        target_type=row.get('Target_Type') or None,
                        target_id=row.get('Target_ID') or None,
                        summary=row.get('Summary') or '',
                        details_json=row.get('Details_JSON') or None,
                        ip_address=row.get('IP_Address') or None,
                        created_at=_parse_dt(row.get('Created_At', ''), default_now=True),
                    ))

                batch = []
                for row in stream_csv('36_exam_attempt_answers.csv'):
                    batch.append(ExamAttemptAnswer(
                        id=int(row['ID']),
                        exam_result_id=int(row['Exam_Result_ID']),
                        question_id=int(row['Question_ID']) if row.get('Question_ID') else None,
                        private_question_id=int(row['Private_Question_ID']) if row.get('Private_Question_ID') else None,
                        selected_option=row.get('Selected_Option') or None,
                        correct_option=row.get('Correct_Option') or 'A',
                        is_correct=(row.get('Is_Correct', 'False') == 'True'),
                        created_at=_parse_dt(row.get('Created_At', ''), default_now=True),
                    ))
                    if len(batch) >= 200:
                        db.session.add_all(batch)
                        db.session.flush()
                        batch = []
                if batch:
                    db.session.add_all(batch)
                    db.session.flush()

                for row in stream_csv('37_weak_topic_mastery.csv'):
                    db.session.add(WeakTopicMastery(
                        id=int(row['ID']),
                        student_record_id=int(row['Student_Record_ID']),
                        question_id=int(row['Question_ID']),
                        subject_id=int(row['Subject_ID']),
                        miss_count=int(row['Miss_Count']) if row.get('Miss_Count') else 1,
                        practice_correct_streak=int(row['Practice_Correct_Streak']) if row.get('Practice_Correct_Streak') else 0,
                        is_mastered=(row.get('Is_Mastered', 'False') == 'True'),
                        last_missed_at=_parse_dt(row.get('Last_Missed_At', ''), default_now=True),
                        last_practiced_at=_parse_dt(row.get('Last_Practiced_At', '')),
                    ))

                for row in stream_csv('38_lecture_progress.csv'):
                    db.session.add(LectureProgress(
                        id=int(row['ID']),
                        student_record_id=int(row['Student_Record_ID']),
                        page_id=int(row['Page_ID']),
                        subject_id=int(row['Subject_ID']),
                        is_completed=(row.get('Is_Completed', 'False') == 'True'),
                        is_bookmarked=(row.get('Is_Bookmarked', 'False') == 'True'),
                        completed_at=_parse_dt(row.get('Completed_At', '')),
                        updated_at=_parse_dt(row.get('Updated_At', ''), default_now=True),
                    ))

                for row in stream_csv('39_email_queue_jobs.csv'):
                    db.session.add(EmailQueueJob(
                        id=int(row['ID']),
                        recipient_email=row['Recipient_Email'],
                        subject=row['Subject'],
                        text_body=clean_newlines(row['Text_Body']),
                        html_body=clean_newlines(row.get('HTML_Body', '')) or None,
                        template_key=row.get('Template_Key') or None,
                        email_category=row.get('Email_Category') or 'notification',
                        unsubscribe_token=row.get('Unsubscribe_Token') or None,
                        lang=row.get('Lang') or 'en',
                        bypass_quota=(row.get('Bypass_Quota') == 'True'),
                        status=row.get('Status') or 'pending',
                        attempts=int(row['Attempts']) if row.get('Attempts') else 0,
                        max_retries=int(row['Max_Retries']) if row.get('Max_Retries') else 3,
                        next_attempt_at=_parse_dt(row.get('Next_Attempt_At', ''), default_now=True),
                        last_error=row.get('Last_Error') or None,
                        sent_at=_parse_dt(row.get('Sent_At', '')),
                        created_at=_parse_dt(row.get('Created_At', ''), default_now=True),
                    ))

                for row in stream_csv('40_subject_bookmarks.csv'):
                    db.session.add(SubjectBookmark(
                        id=int(row['ID']),
                        student_record_id=int(row['Student_Record_ID']),
                        subject_id=int(row['Subject_ID']),
                        is_locked=(row.get('Is_Locked', 'False') == 'True'),
                        locked_by_teacher_id=int(row['Locked_By_Teacher_ID']) if row.get('Locked_By_Teacher_ID') else None,
                        created_at=_parse_dt(row.get('Created_At', ''), default_now=True),
                    ))

                db.session.flush()
                db.session.commit()
                from app import migrate_legacy_guests_to_unified_records
                migrate_legacy_guests_to_unified_records()
                log_security_event('system_restore', current_user.username, current_user.email, 'Restored full 41-CSV backup archive.')
                log_admin_audit(
                    audit_action,
                    target_type='system',
                    summary='Restored full backup archive',
                    commit=True,
                )


@analytics.route('/admin/system/restore', methods=['GET', 'POST'])
@login_required
def restore_system():
    """
    FULL ZERO-LOSS SYSTEM RESTORE ROUTE.
    Supports both direct POST (legacy/tests) and Step-1 Preview -> Step-2 Confirm flow.
    """
    if not current_user.is_admin:
        abort(403)

    form = RestoreBackupForm()

    if form.validate_on_submit():
        file = form.backup_file.data
        if not file:
            flash(_('No file provided.'), 'danger')
            return redirect(request.url)

        try:
            _execute_restore_from_zip_bytes(file.read(), audit_action='system_restore')
            flash(_('SYSTEM RESTORE COMPLETED. Database re-hydrated successfully.'), 'success')
            return redirect(url_for('teacher.teacher_dashboard'))
        except Exception as e:
            db.session.rollback()
            flash(_('CRITICAL RESTORE FAILURE: %(error)s', error=str(e)), 'danger')
            return redirect(request.url)

    return _render_restore_center_page(form)


@analytics.route('/admin/system/restore/preview', methods=['POST'])
@login_required
def preview_restore_system():
    """Step 1: Inspect uploaded ZIP in memory without modifying DB and show table-by-table diff."""
    if not current_user.is_admin:
        abort(403)

    _prune_pending_restores(30)
    form = RestoreBackupForm()
    uploaded = request.files.get('backup_file')
    if not uploaded or not uploaded.filename:
        flash(_('Please select a backup ZIP file to inspect.'), 'danger')
        return redirect(url_for('analytics.restore_system'))

    zip_bytes = uploaded.read()
    preview = _inspect_backup_zip(zip_bytes)
    preview_token = None

    if preview['valid']:
        preview_token = secrets.token_hex(16)
        pending_dir = _get_pending_restores_dir()
        os.makedirs(pending_dir, exist_ok=True)
        temp_path = os.path.join(pending_dir, f'{preview_token}.zip')
        with open(temp_path, 'wb') as f:
            f.write(zip_bytes)

    return _render_restore_center_page(form, restore_preview=preview, preview_token=preview_token)


@analytics.route('/admin/system/restore/confirm', methods=['POST'])
@login_required
def confirm_restore_system():
    """Step 2: Save pre-restore safety backup, execute atomic restore from staged ZIP, and clean up."""
    if not current_user.is_admin:
        abort(403)

    _prune_pending_restores(30)
    token = (request.form.get('preview_token') or '').strip()
    if not re.fullmatch(r'[a-f0-9]{32}', token):
        flash(_('Invalid or expired restore preview token. Please upload again.'), 'danger')
        return redirect(url_for('analytics.restore_system'))

    if not request.form.get('confirm_wipe'):
        flash(_('You must check the confirmation box before restoring.'), 'danger')
        return redirect(url_for('analytics.restore_system'))

    temp_path = os.path.join(_get_pending_restores_dir(), f'{token}.zip')
    if not os.path.isfile(temp_path):
        flash(_('Restore preview expired or not found. Please upload the ZIP again.'), 'danger')
        return redirect(url_for('analytics.restore_system'))

    try:
        # Auto-save pre-restore safety backup before wiping
        safety_bytes, _safety_name = build_full_backup_zip_bytes()
        safety_dir = _get_auto_backup_dir()
        os.makedirs(safety_dir, exist_ok=True)
        safety_ts = datetime.utcnow().strftime('%Y_%m_%d_%H%M%S')
        with open(os.path.join(safety_dir, f'pre_restore_{safety_ts}.zip'), 'wb') as sf:
            sf.write(safety_bytes)

        with open(temp_path, 'rb') as pf:
            zip_bytes = pf.read()

        _execute_restore_from_zip_bytes(zip_bytes, audit_action='system_restore_confirmed')
        try:
            os.remove(temp_path)
        except OSError:
            pass
        flash(_('SYSTEM RESTORE COMPLETED. A pre-restore safety backup was saved automatically.'), 'success')
        return redirect(url_for('teacher.teacher_dashboard'))
    except Exception as e:
        db.session.rollback()
        flash(_('CRITICAL RESTORE FAILURE: %(error)s', error=str(e)), 'danger')
        return redirect(url_for('analytics.restore_system'))


@analytics.route('/admin/backup/settings', methods=['POST'])
@login_required
def update_auto_backup_settings():
    """Save Admin configuration for scheduled rotating 6-hour backups."""
    if not current_user.is_admin:
        abort(403)

    es = get_email_settings()
    form = AutoBackupSettingsForm()
    if form.validate_on_submit():
        es.auto_backup_enabled = bool(form.auto_backup_enabled.data)
        es.backup_interval_hours = max(1, int(form.backup_interval_hours.data or 6))
        es.backup_recipient_mode = form.backup_recipient_mode.data or 'first_admin'
        es.backup_custom_emails = (form.backup_custom_emails.data or '').strip()[:500] or None
        es.backup_emergency_mode = bool(form.backup_emergency_mode.data)
        log_admin_audit(
            'backup_settings_updated',
            target_type='email_settings',
            target_id=es.id,
            summary=f'Updated auto-backup settings (enabled={es.auto_backup_enabled}, interval={es.backup_interval_hours}h, emergency={es.backup_emergency_mode})',
        )
        db.session.commit()
        flash(_('Scheduled auto-backup settings saved.'), 'success')
    else:
        for errs in form.errors.values():
            for err in errs:
                flash(str(err), 'danger')
    return redirect(url_for('analytics.restore_system'))


@analytics.route('/admin/backup/send-now', methods=['POST'])
@login_required
def send_auto_backup_now():
    """Trigger an immediate backup, save latest to disk (rotating out old), and email it."""
    if not current_user.is_admin:
        abort(403)

    ok, msg, _path = run_scheduled_backup(force=True)
    flash(
        _('Backup generated, rotated on disk, and dispatched: %(status)s', status=msg),
        'success' if ok else 'warning'
    )
    return redirect(url_for('analytics.restore_system'))


@analytics.route('/admin/backup/download-latest')
@login_required
def download_latest_auto_backup():
    """Download the single latest rotating backup ZIP stored on disk."""
    if not current_user.is_admin:
        abort(403)

    latest_path = _get_latest_disk_backup_path()
    if not latest_path or not os.path.isfile(latest_path):
        flash(_('No auto-backup archive is currently saved on disk yet.'), 'info')
        return redirect(url_for('analytics.restore_system'))
    return send_file(latest_path, as_attachment=True, download_name=os.path.basename(latest_path))


def _extract_cron_token():
    """Accept cron token via Authorization: Bearer, X-Cron-Token header, or query/form param."""
    auth = (request.headers.get('Authorization') or '').strip()
    if auth.lower().startswith('bearer '):
        tok = auth[7:].strip()
        if tok:
            return tok
    tok = (request.headers.get('X-Cron-Token') or '').strip()
    if tok:
        return tok
    return (request.args.get('token') or request.form.get('token') or '').strip()


@analytics.route('/cron/auto-backup', methods=['GET', 'POST'])
@csrf.exempt
def cron_auto_backup():
    """External cron endpoint (e.g. cron-job.org on PythonAnywhere Free) protected by secret token."""
    es = get_email_settings()
    token = _extract_cron_token()
    if not token or not es.backup_cron_token or not hmac.compare_digest(token, es.backup_cron_token):
        return jsonify(status='forbidden', message='Invalid cron token'), 403

    force = (request.args.get('force') == '1')
    ran, msg, _path = run_scheduled_backup(force=force)
    return jsonify(status=('ran' if ran else 'skipped'), message=msg), 200


@analytics.route('/cron/daily-digest', methods=['GET', 'POST'])
@csrf.exempt
def cron_daily_digest():
    """External cron endpoint triggering daily Admin notification digests."""
    es = get_email_settings()
    token = _extract_cron_token()
    if not token or not es.backup_cron_token or not hmac.compare_digest(token, es.backup_cron_token):
        return jsonify(status='forbidden', message='Invalid cron token'), 403

    count = send_daily_digests()
    return jsonify(status='ok', digests_sent=count), 200


@analytics.route('/cron/process-email-queue', methods=['GET', 'POST'])
@csrf.exempt
def cron_process_email_queue():
    """External cron endpoint draining due asynchronous EmailQueueJob rows."""
    es = get_email_settings()
    token = _extract_cron_token()
    if not token or not es.backup_cron_token or not hmac.compare_digest(token, es.backup_cron_token):
        return jsonify(status='forbidden', message='Invalid cron token'), 403

    batch_size = request.args.get('batch', type=int) or 50
    batch_size = max(1, min(200, batch_size))
    stats = process_email_queue(batch_size=batch_size)
    return jsonify(status='ok', **stats), 200


@analytics.route('/admin/system/wipe_clean', methods=['POST'])
@login_required
def wipe_clean():
    """WIPE ALL DATA - Factory Reset in strict InnoDB bottom-up order."""
    if not current_user.is_admin:
        abort(403)

    form = WipeCleanForm()

    if form.validate_on_submit():
        try:
            _wipe_all_non_user_tables()
            db.session.query(User).delete()
            db.session.commit()

            flash(_('System wiped clean. Please create a new administrator account.'), 'warning')
            return redirect(url_for('public.setup'))

        except Exception as e:
            db.session.rollback()
            flash(_('CRITICAL WIPE FAILURE: %(error)s', error=str(e)), 'danger')
            return redirect(url_for('analytics.restore_system'))

    flash(_('Invalid form submission.'), 'danger')
    return redirect(url_for('analytics.restore_system'))


SITE_INFO_SECTIONS = {
    'about': ('About Us', 'دەربارەی ئێمە'),
    'help_guest': ('How to Use (Visitor / Guest)', 'چۆنیەتی بەکارهێنان (میوان)'),
    'help_teacher': ('How to Use (Teacher)', 'چۆنیەتی بەکارهێنان (مامۆستا)'),
    'help_admin': ('How to Use (Admin)', 'چۆنیەتی بەکارهێنان (بەڕێوەبەر)'),
}


@analytics.route('/admin/edit/about', methods=['GET', 'POST'])
@login_required
def edit_about():
    """Unified CMS & Help Manager for About Us, role-based How-to-Use guides, FAQs, Footer Contacts, and Placeholder Permissions."""
    if not current_user.is_admin:
        abort(403)

    from app.cms_placeholders import (
        CMS_PLACEHOLDER_CATALOG,
        CATEGORY_LABELS,
        build_tinymce_helper_context,
        get_teacher_allowed_placeholders,
    )

    section = (request.form.get('section') or request.args.get('section') or 'about').strip()
    if section not in SITE_INFO_SECTIONS and section not in ('faq', 'footer', 'placeholders'):
        section = 'about'

    faqs = FaqItem.query.order_by(FaqItem.sort_order.asc(), FaqItem.id.asc()).all()
    faq_form = FaqForm()
    footer_items = ensure_default_footer_contacts()
    footer_cfg = get_footer_config()
    cur_lang = get_locale().language

    if section in SITE_INFO_SECTIONS:
        default_en, default_ku = SITE_INFO_SECTIONS[section]
        info_record = SiteInfo.query.filter_by(key=section).first()
        if not info_record:
            info_record = SiteInfo(
                key=section,
                title=default_en,
                title_kurdish=default_ku,
                content='',
                content_kurdish=''
            )
        edit_form = InfoPageForm(obj=info_record)

        if request.method == 'POST':
            if edit_form.validate_on_submit():
                if not info_record.id:
                    db.session.add(info_record)
                info_record.title = (edit_form.title.data or '').strip() or default_en
                info_record.title_kurdish = (edit_form.title_kurdish.data or '').strip() or None
                info_record.content = edit_form.content.data or ''
                info_record.content_kurdish = edit_form.content_kurdish.data or ''
                try:
                    db.session.commit()
                    flash(_('Content updated successfully.'), 'success')
                    return redirect(url_for('analytics.edit_about', section=section))
                except Exception as e:
                    db.session.rollback()
                    flash(_('Error saving content: %(error)s', error=str(e)), 'danger')
            else:
                for errs in edit_form.errors.values():
                    for err in errs:
                        flash(str(err), 'danger')
    else:
        edit_form = InfoPageForm()

    helper_ctx = build_tinymce_helper_context(is_admin=True, lang=cur_lang)
    teacher_allowed_set = get_teacher_allowed_placeholders()

    return render_template(
        'admin/edit_about.html',
        section=section,
        form=edit_form,
        faq_form=faq_form,
        faqs=faqs,
        footer_items=footer_items,
        footer_cfg=footer_cfg,
        contact_type_defaults=CONTACT_TYPE_DEFAULTS,
        helper_ctx=helper_ctx,
        placeholder_catalog=CMS_PLACEHOLDER_CATALOG,
        placeholder_categories=CATEGORY_LABELS,
        teacher_allowed_set=teacher_allowed_set,
    )


@analytics.route('/admin/cms-placeholders/permissions', methods=['POST'])
@login_required
def update_cms_placeholder_permissions():
    """Admin-only: control which TinyMCE live DB placeholders Teachers may see and use."""
    if not current_user.is_admin:
        abort(403)

    from app.cms_placeholders import (
        CANONICAL_SET,
        DEFAULT_TEACHER_ALLOWED_PLACEHOLDERS,
        save_teacher_allowed_placeholders,
    )

    action_mode = (request.form.get('action_mode') or 'save').strip().lower()
    if action_mode == 'enable_all':
        chosen = list(CANONICAL_SET)
    elif action_mode == 'disable_all':
        chosen = []
    elif action_mode == 'defaults':
        chosen = list(DEFAULT_TEACHER_ALLOWED_PLACEHOLDERS)
    else:
        chosen = request.form.getlist('teacher_allowed_keys')

    saved = save_teacher_allowed_placeholders(chosen)
    log_admin_audit(
        'cms_placeholder_permissions_updated',
        target_type='site_info',
        summary=f'Updated teacher TinyMCE placeholder permissions ({len(saved)}/{len(CANONICAL_SET)} enabled)',
        details={'enabled_keys': saved, 'mode': action_mode},
    )
    db.session.commit()
    flash(_('Teacher placeholder access saved (%(count)d enabled).', count=len(saved)), 'success')
    return redirect(url_for('analytics.edit_about', section='placeholders'))


@analytics.route('/admin/footer/config', methods=['POST'])
@login_required
def update_footer_config():
    """Update global footer layout, appearance style, and feedback button visibility."""
    if not current_user.is_admin:
        abort(403)

    layout = (request.form.get('layout') or 'pills').strip().lower()
    if layout not in ('pills', 'inline', 'cards'):
        layout = 'pills'
    btn_style = (request.form.get('button_style') or 'outline').strip().lower()
    if btn_style not in ('filled', 'outline', 'ghost'):
        btn_style = 'outline'

    cfg = {
        'heading_en': (request.form.get('heading_en') or 'Connect With Us').strip()[:120] or 'Connect With Us',
        'heading_ku': (request.form.get('heading_ku') or 'پەیوەندیمان پێوە بکە').strip()[:120] or 'پەیوەندیمان پێوە بکە',
        'layout': layout,
        'button_style': btn_style,
        'show_feedback_btn': (request.form.get('show_feedback_btn') == 'on'),
        'feedback_label_en': (request.form.get('feedback_label_en') or 'Send Feedback').strip()[:80] or 'Send Feedback',
        'feedback_label_ku': (request.form.get('feedback_label_ku') or 'ناردنی سەرنج').strip()[:80] or 'ناردنی سەرنج',
    }
    rec = SiteInfo.query.filter_by(key='footer_config').first()
    if not rec:
        rec = SiteInfo(key='footer_config', title='Footer Config', title_kurdish='ڕێکخستنی پێپەڕە')
        db.session.add(rec)
    rec.content = json.dumps(cfg, ensure_ascii=False)
    rec.content_kurdish = rec.content
    db.session.commit()
    flash(_('Footer layout and appearance settings saved.'), 'success')
    return redirect(url_for('analytics.edit_about', section='footer'))


def _apply_footer_item_fields(item, form_data):
    """Populate a FooterContactItem cleanly from form submission."""
    item_type = (form_data.get('item_type') or 'custom').strip().lower()
    if item_type not in CONTACT_TYPE_DEFAULTS:
        item_type = 'custom'
    meta = CONTACT_TYPE_DEFAULTS[item_type]

    value = (form_data.get('value') or '').strip()[:250]
    raw_url = (form_data.get('url') or '').strip()[:500]
    display_mode = (form_data.get('display_mode') or 'icon_and_label').strip().lower()
    if display_mode not in ('icon_and_label', 'icon_only', 'icon_and_value'):
        display_mode = 'icon_and_label'

    color_style = (form_data.get('color_style') or 'primary').strip().lower()
    if color_style not in ('primary', 'secondary', 'info', 'success', 'warning', 'danger', 'dark', 'custom'):
        color_style = 'primary'
    custom_color = (form_data.get('custom_color') or '').strip()[:20] or None

    item.item_type = item_type
    item.label_en = (form_data.get('label_en') or meta['label_en']).strip()[:80] or meta['label_en']
    item.label_ku = (form_data.get('label_ku') or meta['label_ku']).strip()[:80] or meta['label_ku']
    item.value = value
    item.url = normalize_contact_url(item_type, value, raw_url) or raw_url
    item.icon_class = (form_data.get('icon_class') or meta['icon']).strip()[:80] or meta['icon']
    item.display_mode = display_mode
    item.color_style = color_style
    item.custom_color = custom_color
    item.is_visible = (form_data.get('is_visible') in ('on', '1', 'true'))


@analytics.route('/admin/footer/item/add', methods=['POST'])
@login_required
def add_footer_item():
    """Add a new customizable contact/social link to the global footer."""
    if not current_user.is_admin:
        abort(403)

    if not (request.form.get('value') or request.form.get('url') or '').strip():
        flash(_('Please provide a contact value or URL.'), 'danger')
        return redirect(url_for('analytics.edit_about', section='footer'))

    max_order = db.session.query(db.func.max(FooterContactItem.sort_order)).scalar()
    next_order = (max_order + 1) if max_order is not None else 0
    item = FooterContactItem(
        item_type='custom',
        label_en='Link',
        label_ku='بەستەر',
        value='',
        sort_order=next_order,
    )
    _apply_footer_item_fields(item, request.form)
    db.session.add(item)
    db.session.commit()
    flash(_('Footer contact item "%(label)s" added.', label=item.label_en), 'success')
    return redirect(url_for('analytics.edit_about', section='footer'))


@analytics.route('/admin/footer/item/<int:item_id>/edit', methods=['POST'])
@login_required
def edit_footer_item(item_id):
    """Update a footer contact item's info, label, icon, display mode, or colors."""
    if not current_user.is_admin:
        abort(403)

    item = FooterContactItem.query.get_or_404(item_id)
    _apply_footer_item_fields(item, request.form)
    db.session.commit()
    flash(_('Footer contact "%(label)s" updated.', label=item.label_en), 'success')
    return redirect(url_for('analytics.edit_about', section='footer'))


@analytics.route('/admin/footer/item/<int:item_id>/move/<direction>', methods=['POST'])
@login_required
def move_footer_item(item_id, direction):
    """Move a footer contact item earlier ('up') or later ('down') in display order."""
    if not current_user.is_admin:
        abort(403)
    if direction not in ('up', 'down'):
        abort(400)

    items = FooterContactItem.query.order_by(
        FooterContactItem.sort_order.asc(), FooterContactItem.id.asc()
    ).all()
    for idx, rec in enumerate(items):
        rec.sort_order = idx

    pos = next((i for i, rec in enumerate(items) if rec.id == item_id), None)
    if pos is None:
        abort(404)

    swap_pos = pos - 1 if direction == 'up' else pos + 1
    if 0 <= swap_pos < len(items):
        items[pos].sort_order, items[swap_pos].sort_order = items[swap_pos].sort_order, items[pos].sort_order
        db.session.commit()

    return redirect(url_for('analytics.edit_about', section='footer'))


@analytics.route('/admin/footer/item/<int:item_id>/toggle', methods=['POST'])
@login_required
def toggle_footer_item(item_id):
    """Show or hide a footer contact item."""
    if not current_user.is_admin:
        abort(403)
    item = FooterContactItem.query.get_or_404(item_id)
    item.is_visible = not bool(item.is_visible)
    db.session.commit()
    return redirect(url_for('analytics.edit_about', section='footer'))


@analytics.route('/admin/footer/item/<int:item_id>/delete', methods=['POST'])
@login_required
def delete_footer_item(item_id):
    """Delete a footer contact item permanently."""
    if not current_user.is_admin:
        abort(403)
    item = FooterContactItem.query.get_or_404(item_id)
    db.session.delete(item)
    db.session.commit()
    flash(_('Footer contact removed.'), 'info')
    return redirect(url_for('analytics.edit_about', section='footer'))


@analytics.route('/admin/faq/add', methods=['POST'])
@login_required
def add_faq():
    """Add a new bilingual FAQ entry (Admin Only)."""
    if not current_user.is_admin:
        abort(403)

    faq_form = FaqForm()
    if faq_form.validate_on_submit():
        q_en = (faq_form.question.data or '').strip()
        q_ku = (faq_form.question_kurdish.data or '').strip()
        a_en = (faq_form.answer.data or '').strip()
        a_ku = (faq_form.answer_kurdish.data or '').strip()
        new_faq = FaqItem(
            question=q_en or q_ku,
            question_kurdish=q_ku or None,
            answer=a_en or a_ku,
            answer_kurdish=a_ku or None,
            sort_order=faq_form.sort_order.data if faq_form.sort_order.data is not None else 0
        )
        try:
            db.session.add(new_faq)
            db.session.commit()
            flash(_('FAQ added successfully.'), 'success')
        except Exception as e:
            db.session.rollback()
            flash(_('Error adding FAQ: %(error)s', error=str(e)), 'danger')
    else:
        messages = [str(err) for errs in faq_form.errors.values() for err in errs]
        if messages:
            flash(' '.join(messages), 'danger')

    return redirect(url_for('analytics.edit_about', section='faq'))


@analytics.route('/admin/faq/<int:faq_id>/edit', methods=['POST'])
@login_required
def edit_faq(faq_id):
    """Update an existing bilingual FAQ entry (Admin Only)."""
    if not current_user.is_admin:
        abort(403)

    faq = FaqItem.query.get_or_404(faq_id)
    q_en = (request.form.get('question') or '').strip()
    q_ku = (request.form.get('question_kurdish') or '').strip()
    a_en = (request.form.get('answer') or '').strip()
    a_ku = (request.form.get('answer_kurdish') or '').strip()
    try:
        sort_order = int(request.form.get('sort_order') or 0)
    except ValueError:
        sort_order = 0

    if not (q_en or q_ku):
        flash(_('Please enter the question in English or Kurdish.'), 'danger')
        return redirect(url_for('analytics.edit_about', section='faq'))
    if not (a_en or a_ku):
        flash(_('Please enter the answer in English or Kurdish.'), 'danger')
        return redirect(url_for('analytics.edit_about', section='faq'))

    try:
        faq.question = q_en or q_ku
        faq.question_kurdish = q_ku or None
        faq.answer = a_en or a_ku
        faq.answer_kurdish = a_ku or None
        faq.sort_order = sort_order
        db.session.commit()
        flash(_('FAQ updated successfully.'), 'success')
    except Exception as e:
        db.session.rollback()
        flash(_('Error updating FAQ: %(error)s', error=str(e)), 'danger')

    return redirect(url_for('analytics.edit_about', section='faq'))


@analytics.route('/admin/faq/<int:faq_id>/delete', methods=['POST'])
@login_required
def delete_faq(faq_id):
    """Delete an FAQ entry (Admin Only)."""
    if not current_user.is_admin:
        abort(403)

    faq = FaqItem.query.get_or_404(faq_id)
    try:
        db.session.delete(faq)
        db.session.commit()
        flash(_('FAQ deleted.'), 'success')
    except Exception as e:
        db.session.rollback()
        flash(_('Error deleting FAQ: %(error)s', error=str(e)), 'danger')

    return redirect(url_for('analytics.edit_about', section='faq'))
