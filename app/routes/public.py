import random
from datetime import datetime, date
from types import SimpleNamespace
from flask import Blueprint, render_template, url_for, flash, redirect, request, jsonify, session, abort
from flask_babel import gettext as _, get_locale
from flask_login import current_user, login_required
from sqlalchemy import func, or_

from app import db, bcrypt, limiter
from app.models import (
    User, Subject, ExamResult, SiteInfo, Page, Question,
    PageComment, AdminNotification, TeacherNotification, SubjectTeacher,
    Student, PrivateExam, PrivateExamStudent, GuestAccount, CommentGuest, ExamGuest, FaqItem,
    TeacherRequest, ErrorReport, UserFeedback, calculate_age,
    ExamAttemptAnswer, WeakTopicMastery, LectureProgress, SubjectBookmark
)
from app.forms import SetupForm, CommentForm, CommentReplyForm
from app.routes.helpers import (
    can_edit_subject, can_student_access_subject, can_student_access_private_exam,
    get_reply_display_name, get_comment_author_profile_url,
    generate_unified_guest_code, find_account_by_email, find_account_by_code,
    find_guest_by_email, resolve_guest_by_code
)
from app.email_service import (
    validate_real_email, create_and_send_otp, send_templated_email,
    mirror_admin_notification_emails, mirror_comment_email_to_admins,
    parse_unsubscribe_token, log_security_event
)

public = Blueprint('public', __name__)

# ==============================================================================
# SECTION 1: SYSTEM UTILITIES & CORE SETUP
# ==============================================================================

@public.route('/keep_alive')
def keep_alive():
    """
    THE HEARTBEAT ROUTE (The 'Secret Door')

    Purpose:
    This route provides a lightweight endpoint for UptimeRobot to ping.
    It resets the PythonAnywhere sleep timer without querying the database.

    Returns:
        JSON response indicating server health.
    """
    return jsonify(
        status="alive",
        timestamp=datetime.utcnow().isoformat(),
        version="2.0.4",
        message="StatInfoPRO System is active."
    )


@public.route('/setup', methods=['GET', 'POST'])
@limiter.limit("10 per 15 minutes", methods=["POST"])
def setup():
    """
    SYSTEM INITIALIZATION ROUTE

    Purpose:
    Allows the creation of the primary Administrator (Headmaster).
    Blocked once an admin already exists in the system.
    """
    # 1. Verification: Does an administrator already exist?
    existing_admin = User.query.filter_by(is_admin=True).first()

    if existing_admin:
        flash(_('System is already initialized. Access to setup is restricted.'), 'warning')
        return redirect(url_for('auth.login'))

    # 2. Setup Form
    form = SetupForm()

    # 3. Validation and User Creation
    if form.validate_on_submit():
        email_ok, clean_email, email_err = validate_real_email(form.email.data, check_mx=False)
        if not email_ok:
            flash(email_err, 'danger')
            return render_template('setup.html', form=form)

        # Verify email uniqueness
        check_email = User.query.filter_by(email=clean_email).first()
        if check_email:
            flash(_('Error: This email is already registered in our systems.'), 'danger')
            return render_template('setup.html', form=form)

        # Secure password hashing using Bcrypt
        hashed_password = bcrypt.generate_password_hash(form.password.data).decode('utf-8')

        # Create user object
        master_admin = User(
            username=form.username.data.strip(),
            email=clean_email,
            email_verified=True,
            password_hash=hashed_password,
            is_admin=True
        )

        try:
            db.session.add(master_admin)
            db.session.commit()
            flash(_('Admin Account Created! Please login to begin managing the school.'), 'success')
            return redirect(url_for('auth.login'))
        except Exception as database_error:
            db.session.rollback()
            flash(_('Critical Database Error: %(error)s', error=str(database_error)), 'danger')

    return render_template('setup.html', form=form)


# ==============================================================================
# SECTION 2: PUBLIC USER INTERFACE
# ==============================================================================

@public.route('/')
def index():
    """
    HOMEPAGE

    Lists all academic subjects currently offered, with support for search.
    """
    search_query = request.args.get('q', '').strip()
    
    if search_query:
        subject_list = Subject.query.filter(
            Subject.is_public == True,
            or_(
                Subject.name.ilike(f'%{search_query}%'),
                Subject.name_kurdish.ilike(f'%{search_query}%'),
                Subject.description.ilike(f'%{search_query}%'),
                Subject.description_kurdish.ilike(f'%{search_query}%')
            )
        ).all()
        
        page_list = Page.query.join(Subject).filter(
            Subject.is_public == True,
            or_(
                Page.title.ilike(f'%{search_query}%'),
                Page.title_kurdish.ilike(f'%{search_query}%'),
                Page.content_body.ilike(f'%{search_query}%'),
                Page.content_body_kurdish.ilike(f'%{search_query}%')
            )
        ).all()
    else:
        subject_list = Subject.query.filter_by(is_public=True).all()
        page_list = []

    subject_bookmark_stats = {}
    subject_bookmarks_map = {}
    _is_staff, _prole, portal_acc = _current_viewer_portal_or_staff()
    if portal_acc and subject_list:
        sids = [s.id for s in subject_list]
        total_rows = (
            db.session.query(Page.subject_id, func.count(Page.id))
            .filter(Page.subject_id.in_(sids))
            .group_by(Page.subject_id)
            .all()
        )
        totals_map = {sid: int(cnt or 0) for sid, cnt in total_rows}

        prog_rows = (
            LectureProgress.query
            .filter(
                LectureProgress.student_record_id == portal_acc.id,
                LectureProgress.subject_id.in_(sids),
            )
            .all()
        )
        bmk_counts = {}
        done_counts = {}
        for pr in prog_rows:
            if pr.is_bookmarked:
                bmk_counts[pr.subject_id] = bmk_counts.get(pr.subject_id, 0) + 1
            if pr.is_completed:
                done_counts[pr.subject_id] = done_counts.get(pr.subject_id, 0) + 1

        sb_rows = (
            SubjectBookmark.query
            .filter(
                SubjectBookmark.student_record_id == portal_acc.id,
                SubjectBookmark.subject_id.in_(sids),
            )
            .all()
        )
        sb_by_sid = {sb.subject_id: sb for sb in sb_rows}

        for sid in sids:
            tot = totals_map.get(sid, 0)
            bmk = bmk_counts.get(sid, 0)
            cmp_cnt = done_counts.get(sid, 0)
            sb = sb_by_sid.get(sid)
            subject_bookmark_stats[sid] = {
                'total': tot,
                'bookmarked': bmk,
                'completed': cmp_cnt,
                'completed_pct': min(100, round((cmp_cnt * 100.0) / tot)) if tot > 0 else 0,
                'bookmark_pct': min(100, round((bmk * 100.0) / tot)) if tot > 0 else 0,
            }
            subject_bookmarks_map[sid] = {
                'is_bookmarked': sb is not None,
                'is_locked': bool(sb.is_locked) if sb else False,
            }

    return render_template(
        'index.html',
        subjects=subject_list,
        pages=page_list,
        search_query=search_query,
        subject_bookmark_stats=subject_bookmark_stats,
        subject_bookmarks_map=subject_bookmarks_map,
    )


@public.route('/about')
def about():
    """
    ABOUT US & HELP PAGE (2 Tabs)

    Tab 1 ('about'): Public 'About Us' rich text from SiteInfo(key='about').
    Tab 2 ('help'): Two expandable sections:
        1. 'How to Use This Website' (role-based SiteInfo guides: guest / teacher / admin sees all 3).
        2. 'Frequently Asked Questions' (shared bilingual FaqItem accordion).
    """
    guide_keys = ['about', 'help_guest', 'help_teacher', 'help_admin']
    info_map = {
        row.key: row
        for row in SiteInfo.query.filter(SiteInfo.key.in_(guide_keys)).all()
    }
    faqs = FaqItem.query.order_by(FaqItem.sort_order.asc(), FaqItem.id.asc()).all()
    active_tab = 'help' if request.args.get('tab') == 'help' else 'about'

    if current_user.is_authenticated and current_user.is_admin:
        user_role = 'admin'
        visible_guides = [
            ('admin', info_map.get('help_admin')),
            ('teacher', info_map.get('help_teacher')),
            ('guest', info_map.get('help_guest')),
        ]
    elif current_user.is_authenticated:
        user_role = 'teacher'
        visible_guides = [
            ('teacher', info_map.get('help_teacher')),
        ]
    else:
        user_role = 'guest'
        visible_guides = [
            ('guest', info_map.get('help_guest')),
        ]

    from app.cms_placeholders import compute_live_placeholder_values, render_cms_placeholders
    cur_lang = get_locale().language
    live_vals = compute_live_placeholder_values(lang=cur_lang)

    about_rec = info_map.get('about')
    raw_about = about_rec.display_content(cur_lang) if about_rec else ''
    rendered_about_html = render_cms_placeholders(raw_about, allow_all=True, lang=cur_lang, values_cache=live_vals) if raw_about else ''

    rendered_guides = {}
    for rk, gi in visible_guides:
        raw_g = gi.display_content(cur_lang) if gi else ''
        rendered_guides[rk] = render_cms_placeholders(raw_g, allow_all=True, lang=cur_lang, values_cache=live_vals) if raw_g else ''

    return render_template(
        'about.html',
        info=about_rec,
        rendered_about_html=rendered_about_html,
        visible_guides=visible_guides,
        rendered_guides=rendered_guides,
        user_role=user_role,
        faqs=faqs,
        active_tab=active_tab
    )


@public.route('/public/stats')
def public_stats():
    """
    ANALYTICS OVERVIEW (PUBLIC)

    Calculates high-level metrics for public display using SQL aggregations.
    """
    lang = get_locale().language

    # 1. Subject performance aggregation (bilingual subject names)
    subject_scores = db.session.query(
        Subject,
        func.avg(ExamResult.score)
    ).join(ExamResult).filter(Subject.is_public == True).group_by(Subject.id).all()

    # 2. Extract localized labels and rounded values for Chart.js
    chart_labels = [row[0].display_name(lang) for row in subject_scores]
    chart_values = [round(row[1], 1) for row in subject_scores]

    # 3. Global counters
    total_completed_exams = ExamResult.query.count()
    total_subjects_count = Subject.query.filter_by(is_public=True).count()

    # 4. Global Average score
    avg_aggregate = db.session.query(func.avg(ExamResult.score)).scalar()
    global_average_percent = round(avg_aggregate, 1) if avg_aggregate else 0

    # 5. Success/Failure metrics
    passing_grade_count = ExamResult.query.filter(ExamResult.score >= 50).count()
    failing_grade_count = ExamResult.query.filter(ExamResult.score < 50).count()

    # 6. Generalized Lecture Reading Progress & Bookmarks (v0.9.12)
    public_completed_lectures = db.session.query(LectureProgress).join(Subject).filter(
        Subject.is_public == True,
        LectureProgress.is_completed == True,
    ).count()
    public_bookmarked_lectures = db.session.query(LectureProgress).join(Subject).filter(
        Subject.is_public == True,
        LectureProgress.is_bookmarked == True,
    ).count()
    total_public_lectures = db.session.query(Page).join(Subject).filter(Subject.is_public == True).count()

    return render_template(
        'stats.html',
        labels=chart_labels,
        values=chart_values,
        total_exams=total_completed_exams,
        total_subjects=total_subjects_count,
        global_average=global_average_percent,
        pass_count=passing_grade_count,
        fail_count=failing_grade_count,
        public_completed_lectures=public_completed_lectures,
        public_bookmarked_lectures=public_bookmarked_lectures,
        total_public_lectures=total_public_lectures,
    )

@public.route('/test-lang')
@login_required
def test_lang():
    """
    Admin-only test route to verify translations are working correctly.
    This helps debug language switching issues.
    """
    if not current_user.is_admin:
        abort(403)

    from flask import current_app
    from flask_babel import get_locale
    
    current_app.logger.info(f"test_lang: Current locale from get_locale(): {get_locale()}")
    current_app.logger.info(f"test_lang: Session contents: {dict(session)}")
    current_app.logger.info(f"test_lang: Session lang: {session.get('lang')}")
    
    # Test some translations
    test_translations = {
        'welcome': _('Welcome'),
        'toggle_language': _('Toggle Language'),
        'home': _('Home'),
        'about_us': _('About Us')
    }
    
    return {
        'current_locale': str(get_locale()),
        'session_lang': session.get('lang'),
        'translations': test_translations,
        'is_rtl': get_locale().language == 'ku'
    }


@public.route('/set-lang/<lang>')
def set_lang(lang):
    """
    Sets the user's preferred language.
    Stored in session FIRST (always), then persisted to DB for cross-device use.
    """
    from flask import current_app
    from flask_babel import refresh

    ALLOWED_LANGS = ['en', 'ku']

    current_app.logger.info(f"set_lang called with lang='{lang}'")
    current_app.logger.info(f"Current session before change: {dict(session)}")

    if lang not in ALLOWED_LANGS:
        flash(_('Invalid language selected.'), 'danger')
        current_app.logger.error(f"Invalid language '{lang}' attempted")
        return redirect(request.referrer or url_for('public.index'))
    
    # 1. SESSION FIRST — this is the single source of truth for select_locale()
    session['lang'] = lang
    current_app.logger.info(f"set_lang: session['lang'] set to '{lang}'")
    current_app.logger.info(f"Session after change: {dict(session)}")

    # 2. Persist to DB for cross-device/cross-session recall
    if current_user and current_user.is_authenticated and hasattr(current_user, 'preferred_lang'):
        try:
            current_user.preferred_lang = lang
            db.session.commit()
            current_app.logger.info(f"set_lang: User {current_user.id} preferred_lang updated to '{lang}'")
        except Exception as e:
            db.session.rollback()
            current_app.logger.error(f"set_lang: Failed to update user preferred_lang: {e}")
    
    # 3. FORCE REFRESH BABEL CACHE - This is the key fix!
    try:
        refresh()
        current_app.logger.info("set_lang: Babel cache refreshed successfully")
    except Exception as e:
        current_app.logger.warning(f"set_lang: Failed to refresh Babel cache: {e}")
    
    flash(_('Language changed successfully.'), 'success')
    current_app.logger.info(f"Language successfully changed to '{lang}', redirecting to: {request.referrer or url_for('public.index')}")
    return redirect(request.referrer or url_for('public.index'))


# ==============================================================================
# SECTION 3: COURSE & LECTURE BROWSING
# ==============================================================================

@public.route('/subject/<slug>')
def subject_detail(slug):
    """
    SUBJECT REPOSITORY VIEW

    Lists all lectures (Pages) within a specific subject.
    Open to visitors and staff.
    Shows ONLY currently assigned teachers who opted to show their name.
    """
    target_subject = Subject.query.filter_by(slug=slug).first_or_404()

    # Visibility Check: If hidden, restrict access to staff only
    if not target_subject.is_public and not (current_user.is_authenticated and can_edit_subject(target_subject)):
        abort(403)

    current_assignments = SubjectTeacher.query.filter_by(subject_id=target_subject.id).all()
    visible_teachers = [a.teacher for a in current_assignments if a.show_name and a.teacher]
    can_edit = current_user.is_authenticated and can_edit_subject(target_subject)

    _is_staff, _prole, portal_acc = _current_viewer_portal_or_staff()
    progress_by_page_id = {}
    if portal_acc:
        prog_rows = LectureProgress.query.filter_by(
            student_record_id=portal_acc.id,
            subject_id=target_subject.id,
        ).all()
        progress_by_page_id = {pr.page_id: pr for pr in prog_rows}

    return render_template(
        'subject.html',
        subject=target_subject,
        visible_teachers=visible_teachers,
        can_edit=can_edit,
        portal_account=portal_acc,
        progress_by_page_id=progress_by_page_id,
        new_exam_guest_code=session.pop('new_exam_guest_code', None)
    )


@public.route('/teacher/<int:user_id>/profile')
def teacher_public_profile(user_id):
    """
    PUBLIC TEACHER PROFILE PAGE (With Granular Teacher Privacy Controls)
    Returns 404 to non-admin visitors if teacher disabled `profile_public`.
    """
    teacher = User.query.get_or_404(user_id)
    is_privileged = current_user.is_authenticated and (current_user.is_admin or current_user.id == teacher.id)
    if not bool(teacher.profile_public) and not is_privileged:
        abort(404)

    public_subjects = []
    if teacher.profile_show_name:
        assigns = SubjectTeacher.query.filter_by(teacher_id=teacher.id, show_name=True).all()
        public_subjects = [a.subject for a in assigns if a.subject and a.subject.is_public]

    return render_template(
        'teacher_profile.html',
        teacher=teacher,
        public_subjects=public_subjects
    )


@public.route('/subject/<slug>/page/<int:page_id>')
def view_page(slug, page_id):
    """
    LECTURE / CHAPTER CONTENT VIEW

    Displays bilingual content, clickable teachers, attached resources, and threaded comments.
    """
    target_lecture = Page.query.get_or_404(page_id)
    target_subject = Subject.query.filter_by(slug=slug).first_or_404()

    if not target_subject.is_public and not (current_user.is_authenticated and can_edit_subject(target_subject)):
        abort(403)

    if target_lecture.subject_id != target_subject.id:
        abort(404)

    specific_questions_exist = Question.query.filter_by(
        page_id=target_lecture.id
    ).first() is not None

    current_assignments = SubjectTeacher.query.filter_by(subject_id=target_subject.id).all()
    visible_teachers = [a.teacher for a in current_assignments if a.show_name and a.teacher]

    # Fetch top-level comments (replies are eager/lazy accessed via c.replies)
    comments = PageComment.query.filter_by(
        page_id=target_lecture.id,
        parent_id=None
    ).order_by(PageComment.created_at.desc()).all()
    comment_form = CommentForm()
    reply_form = CommentReplyForm()

    can_moderate = current_user.is_authenticated and can_edit_subject(target_subject)
    new_comment_guest_code = session.pop('new_comment_guest_code', None)
    new_exam_guest_code = session.pop('new_exam_guest_code', None)

    _is_staff, _prole, portal_acc = _current_viewer_portal_or_staff()
    lecture_progress = None
    if portal_acc:
        lecture_progress = LectureProgress.query.filter_by(
            student_record_id=portal_acc.id,
            page_id=target_lecture.id,
        ).first()

    from app.cms_placeholders import compute_live_placeholder_values, render_cms_placeholders
    cur_lang = get_locale().language
    allow_all_ph = bool(getattr(target_lecture, 'last_edited_by_admin', False))
    live_vals = compute_live_placeholder_values(subject=target_subject, page=target_lecture, lang=cur_lang)
    rendered_body_en = render_cms_placeholders(
        target_lecture.content_body or '',
        subject=target_subject,
        page=target_lecture,
        allow_all=allow_all_ph,
        lang=cur_lang,
        values_cache=live_vals,
    )
    rendered_body_ku = render_cms_placeholders(
        target_lecture.content_body_kurdish or '',
        subject=target_subject,
        page=target_lecture,
        allow_all=allow_all_ph,
        lang=cur_lang,
        values_cache=live_vals,
    ) if target_lecture.content_body_kurdish else ''

    return render_template(
        'page.html',
        page=target_lecture,
        rendered_body_en=rendered_body_en,
        rendered_body_ku=rendered_body_ku,
        subject=target_subject,
        visible_teachers=visible_teachers,
        has_quiz=specific_questions_exist,
        comments=comments,
        comment_form=comment_form,
        reply_form=reply_form,
        can_moderate=can_moderate,
        portal_account=portal_acc,
        lecture_progress=lecture_progress,
        new_comment_guest_code=new_comment_guest_code,
        new_exam_guest_code=new_exam_guest_code,
        get_reply_display_name=get_reply_display_name,
        get_comment_author_profile_url=get_comment_author_profile_url
    )


def _current_viewer_portal_or_staff():
    """Return `(is_staff, portal_role, portal_student_obj)` for the active viewer."""
    if current_user.is_authenticated:
        return True, None, None
    from app.routes.portal import get_active_portal_account
    acc_role, acc_obj = get_active_portal_account()
    return False, acc_role, acc_obj


@public.route('/subject/<slug>/page/<int:page_id>/comment', methods=['POST'])
@limiter.limit("15/minute")
def add_page_comment(slug, page_id):
    """
    LOGIN-GATED LECTURE COMMENT SUBMISSION (v0.9.7)

    - Logged-in Teacher/Admin: posts directly.
    - Logged-in Portal Guest/Student: posts directly via unified Student record.
    - Unauthenticated visitor: redirected to /portal/access?next=...&reason=comment.
    """
    target_subject = Subject.query.filter_by(slug=slug).first_or_404()
    target_lecture = Page.query.get_or_404(page_id)

    if not target_subject.is_public and not (current_user.is_authenticated and can_edit_subject(target_subject)):
        abort(403)

    if target_lecture.subject_id != target_subject.id:
        abort(404)

    dest_url = url_for('public.view_page', slug=slug, page_id=page_id) + '#comments-section'
    is_staff, portal_role, portal_acc = _current_viewer_portal_or_staff()

    if not is_staff and not portal_acc:
        flash(_('Please sign in with your email and 8-character code to post a comment.'), 'info')
        return redirect(url_for('portal.portal_access', next=dest_url, reason='comment'))

    comment_text = (request.form.get('comment_text') or '').strip()
    if not comment_text:
        flash(_('Comment text cannot be empty.'), 'danger')
        return redirect(dest_url)
    if len(comment_text) > 2000:
        flash(_('Comment must be 2000 characters or fewer.'), 'danger')
        return redirect(dest_url)

    # 1. Direct staff comment (logged-in Teacher or Admin)
    if is_staff:
        staff_comment = PageComment(
            page_id=target_lecture.id,
            parent_id=None,
            author_user_id=current_user.id,
            is_teacher_reply=True,
            is_read_by_admin=True,
            author_name=current_user.display_name('en'),
            author_birth_date=current_user.birth_date,
            author_age=current_user.age,
            comment_text=comment_text
        )
        try:
            db.session.add(staff_comment)
            db.session.commit()
            from app.automation_engine import emit_event
            emit_event('comment_posted', {
                'author_name': current_user.display_name('en'),
                'actor_name': current_user.display_name('en'),
                'actor_type': 'user',
                'actor_id': current_user.id,
                'actor_email': current_user.email,
                'author_email': current_user.email,
                'author_type': 'admin' if current_user.is_admin else 'teacher',
                'subject_id': target_subject.id,
                'page_id': target_lecture.id,
                'subject_name': target_subject.name,
                'lesson_title': target_lecture.title,
                'comment_text': comment_text,
            })
            flash(_('Your comment has been posted!'), 'success')
        except Exception as e:
            db.session.rollback()
            flash(_('Error posting comment: %(error)s', error=str(e)), 'danger')
        return redirect(dest_url)

    # 2. Authenticated Portal Guest or Student
    author_name = portal_acc.display_name('en')
    author_email = portal_acc.email
    birth_date = portal_acc.birth_date
    computed_age = portal_acc.age
    personality_info = portal_acc.display_bio('en')

    new_comment = PageComment(
        page_id=target_lecture.id,
        parent_id=None,
        student_record_id=portal_acc.id,
        guest_account_id=portal_acc.linked_guest_account_id,
        is_teacher_reply=False,
        is_read_by_admin=False,
        author_name=author_name,
        author_email=author_email,
        author_birth_date=birth_date,
        author_age=computed_age,
        personality_info=personality_info,
        comment_text=comment_text
    )

    detail_lines = [
        f"Subject: {target_subject.name} | Lesson: {target_lecture.title}",
        f"By: {author_name} ({portal_role.title()} Code: {portal_acc.student_code})"
        + (f" — Email: {author_email}" if author_email else "")
    ]
    if personality_info:
        detail_lines.append(f"About: {personality_info}")
    detail_lines.append(f"Comment: {comment_text}")
    notif_title = f"{target_subject.name} — {target_lecture.title}"
    notif_body = "\n".join(detail_lines)

    try:
        db.session.add(new_comment)

        assignments = SubjectTeacher.query.filter_by(subject_id=target_subject.id).all()
        recipient_teacher_ids = {a.teacher_id for a in assignments}
        if target_subject.teacher_id:
            recipient_teacher_ids.add(target_subject.teacher_id)

        for tid in recipient_teacher_ids:
            db.session.add(TeacherNotification(
                teacher_id=tid,
                notification_type='comment',
                title=notif_title,
                message=notif_body,
                related_subject_id=target_subject.id,
                related_page_id=target_lecture.id
            ))

        db.session.commit()
        mirror_comment_email_to_admins(new_comment, target_subject, target_lecture)
        from app.automation_engine import emit_event
        emit_event('comment_posted', {
            'author_name': author_name,
            'actor_name': author_name,
            'actor_type': portal_role,
            'actor_id': portal_acc.id,
            'actor_email': author_email,
            'author_email': author_email,
            'author_type': portal_role,
            'subject_id': target_subject.id,
            'page_id': target_lecture.id,
            'subject_name': target_subject.name,
            'lesson_title': target_lecture.title,
            'comment_text': comment_text,
        })
        flash(_('Your comment has been posted!'), 'success')
    except Exception as e:
        db.session.rollback()
        flash(_('Error posting comment: %(error)s', error=str(e)), 'danger')

    return redirect(dest_url)


# ==============================================================================
# SECTION 4: EXAM ENGINE (PUBLIC & STUDENT-CODE-GATED QUIZZES/EXAMS)
# ==============================================================================

def _resolve_unlocked_student(target_subject):
    """Return authorized Student if unlocked via query param or session for target_subject."""
    code = (request.args.get('code') or session.get(f'unlocked_code_{target_subject.id}') or '').strip().upper()
    if not code:
        return None
    candidate = find_account_by_code(code)
    if candidate and can_student_access_subject(candidate, target_subject):
        return candidate
    return None


def _prepare_exam_questions(attempt_key, all_questions, shuffle_q=False, shuffle_opt=False, q_limit=None):
    """
    Build or reuse a session-seeded randomized question subset & option order.
    Guarantees page refreshes within the same attempt keep identical questions & option ordering.
    """
    q_by_id = {q.id: q for q in all_questions}
    all_state = session.get('exam_attempt_state')
    if not isinstance(all_state, dict):
        all_state = {}

    saved = all_state.get(attempt_key)
    if isinstance(saved, dict):
        saved_qids = [qid for qid in (saved.get('q_ids') or []) if qid in q_by_id]
        expected_len = min(len(all_questions), q_limit) if (q_limit and q_limit > 0) else len(all_questions)
        if saved_qids and len(saved_qids) == expected_len and len(saved_qids) == len(saved.get('q_ids') or []):
            ordered_qs = [q_by_id[qid] for qid in saved_qids]
            opt_map = {}
            raw_opts = saved.get('opt_orders') or {}
            for q in ordered_qs:
                if q.lock_options or not shuffle_opt:
                    opt_map[q.id] = ['A', 'B', 'C', 'D']
                else:
                    saved_o = raw_opts.get(str(q.id))
                    opt_map[q.id] = saved_o if (isinstance(saved_o, list) and set(saved_o) == {'A', 'B', 'C', 'D'}) else ['A', 'B', 'C', 'D']
            return ordered_qs, opt_map

    pool = list(all_questions)
    if shuffle_q:
        random.shuffle(pool)
    if q_limit and q_limit > 0 and q_limit < len(pool):
        pool = pool[:q_limit]

    opt_map = {}
    opt_store = {}
    for q in pool:
        if shuffle_opt and not getattr(q, 'lock_options', False):
            letters = ['A', 'B', 'C', 'D']
            random.shuffle(letters)
        else:
            letters = ['A', 'B', 'C', 'D']
        opt_map[q.id] = letters
        opt_store[str(q.id)] = letters

    # Keep only recent 8 attempt keys in session cookie to avoid bloat
    if len(all_state) >= 8:
        oldest_key = next(iter(all_state))
        all_state.pop(oldest_key, None)
    all_state[attempt_key] = {'q_ids': [q.id for q in pool], 'opt_orders': opt_store}
    session['exam_attempt_state'] = all_state
    session.modified = True
    return pool, opt_map


def _consume_attempt_questions(attempt_key, all_questions):
    """If a randomized subset was issued in take_exam(), grade against that exact subset and clear it."""
    all_state = session.get('exam_attempt_state')
    if not isinstance(all_state, dict) or attempt_key not in all_state:
        return all_questions
    saved = all_state.pop(attempt_key, None) or {}
    session['exam_attempt_state'] = all_state
    session.modified = True
    q_by_id = {q.id: q for q in all_questions}
    qids = [qid for qid in (saved.get('q_ids') or []) if qid in q_by_id]
    return [q_by_id[qid] for qid in qids] if qids else all_questions


def _grant_exam_review_access(result_id):
    """Record result_id in session so any submitter (including guests) can open /exam/review/<id> immediately."""
    allowed = session.get('allowed_exam_review_ids')
    if not isinstance(allowed, list):
        allowed = []
    if result_id not in allowed:
        allowed.append(result_id)
    session['allowed_exam_review_ids'] = allowed[-20:]
    session.modified = True


def _grade_questions_submission(expected_questions, form_data):
    """Grade all expected questions against submitted form selections and return per-question breakdown."""
    correct_choices_count = 0
    total_exam_questions = len(expected_questions)
    answer_records = []
    if total_exam_questions > 0:
        for question in expected_questions:
            selection = (form_data.get(f'q_{question.id}') or '').strip().upper()[:5]
            is_ok = bool(selection and selection == question.correct_answer)
            if is_ok:
                correct_choices_count += 1
            answer_records.append({
                'question': question,
                'selected': selection or None,
                'correct': question.correct_answer,
                'is_correct': is_ok,
            })
        final_percentage = int((correct_choices_count / total_exam_questions) * 100)
    else:
        final_percentage = 0
    return correct_choices_count, total_exam_questions, final_percentage, answer_records


def _handle_student_unlock(target_subject, dest_url, private_exam=None):
    """Shared handler to validate an 8-char Student Code and store unlock session."""
    raw_code = (request.form.get('student_code') or '').strip().upper()
    if not raw_code:
        flash(_('Please enter your Student Code.'), 'danger')
        return redirect(dest_url)

    student = find_account_by_code(raw_code)
    if private_exam is not None:
        if not student or not can_student_access_private_exam(student, private_exam):
            flash(_('Access denied: this Student Code is not assigned to this hidden exam.'), 'danger')
            return redirect(dest_url)
    elif not student or not can_student_access_subject(student, target_subject):
        flash(_('Invalid or unauthorized Student Code for this teacher/subject.'), 'danger')
        return redirect(dest_url)

    session[f'unlocked_code_{target_subject.id}'] = student.student_code
    flash(_('Exam unlocked for %(name)s.', name=student.display_name(get_locale().language)), 'success')
    return redirect(dest_url)


@public.route('/subject/<slug>/unlock_exam', methods=['POST'])
@limiter.limit("20/minute")
def unlock_exam(slug):
    """Validate an 8-char Student Code to unlock a hidden/restricted exam or quiz."""
    target_subject = Subject.query.filter_by(slug=slug).first_or_404()
    page_id = request.form.get('page_id', type=int)
    dest_url = (
        url_for('public.take_exam', slug=slug, page_id=page_id)
        if page_id else url_for('public.take_exam', slug=slug)
    )
    return _handle_student_unlock(target_subject, dest_url)


def _render_staff_exam_preview(target_subject, lecture_record, private_exam, correct_cnt, total_cnt, score_pct, answer_records, retake_url):
    """Render Mistake Review & Study Sheet in memory for Teachers/Admins without writing to DB or analytics."""
    preview_res = SimpleNamespace(
        id=0,
        score=score_pct,
        correct_count=correct_cnt,
        total_questions=total_cnt,
        page=lecture_record,
        private_exam=private_exam,
        date_submitted=datetime.utcnow(),
    )
    preview_answers = []
    for ar in answer_records:
        q_item = ar['question']
        if private_exam is not None:
            ans_ns = SimpleNamespace(
                question=None,
                private_question=q_item,
                selected_option=ar['selected'],
                correct_option=ar['correct'],
                is_correct=ar['is_correct'],
            )
        else:
            ans_ns = SimpleNamespace(
                question=q_item,
                private_question=None,
                selected_option=ar['selected'],
                correct_option=ar['correct'],
                is_correct=ar['is_correct'],
            )
        preview_answers.append(ans_ns)

    return render_template(
        'exam_review.html',
        result=preview_res,
        subject=target_subject,
        answers=preview_answers,
        portal_account=None,
        preview_mode=True,
        retake_url=retake_url,
    )


@public.route('/subject/<slug>/exam')
@public.route('/subject/<slug>/lecture/<int:page_id>/quiz')
def take_exam(slug, page_id=None):
    """
    EXAM ENGINE (LOGIN-GATED + BILINGUAL QUESTIONS + STUDENT-CODE RESTRICTION + STAFF PREVIEW)
    """
    lang = get_locale().language
    target_subject = Subject.query.filter_by(slug=slug).first_or_404()

    if not target_subject.is_public and not (current_user.is_authenticated and can_edit_subject(target_subject)):
        abort(403)

    if page_id:
        lecture_record = Page.query.get_or_404(page_id)
        if lecture_record.subject_id != target_subject.id:
            abort(404)
        is_restricted = bool(lecture_record.quiz_student_only)
        active_questions = Question.query.filter_by(page_id=page_id).all()
        exam_title_text = _('Quiz: %(title)s', title=lecture_record.display_title(lang))
        next_dest = url_for('public.take_exam', slug=slug, page_id=page_id)
        reason = 'quiz'
    else:
        is_restricted = bool(target_subject.exam_student_only)
        active_questions = Question.query.filter_by(subject_id=target_subject.id).all()
        exam_title_text = _('%(name)s Final Examination', name=target_subject.display_name(lang))
        next_dest = url_for('public.take_exam', slug=slug)
        reason = 'exam'

    is_staff, _portal_role, portal_acc = _current_viewer_portal_or_staff()
    is_staff_viewer = bool(is_staff)
    unlocked_student = None if is_staff_viewer else _resolve_unlocked_student(target_subject)
    if not is_staff_viewer and not unlocked_student and portal_acc and can_student_access_subject(portal_acc, target_subject):
        unlocked_student = portal_acc

    if not is_staff_viewer and not portal_acc and not unlocked_student:
        flash(_('Please sign in with your email and 8-character code before starting.'), 'info')
        return redirect(url_for('portal.portal_access', next=next_dest, reason=reason))

    if is_restricted and not unlocked_student and not is_staff_viewer:
        return render_template(
            'exam_gate.html',
            subject=target_subject,
            page_id=page_id,
            quiz_title=exam_title_text,
            portal_account=portal_acc,
            restricted_msg=_('This exam/quiz is restricted to Students assigned to this subject\'s teacher.'),
        )

    if page_id:
        attempt_key = f'pub_{target_subject.id}_p_{page_id}'
        shuffle_q = bool(lecture_record.quiz_shuffle_questions)
        shuffle_opt = bool(lecture_record.quiz_shuffle_options)
        q_limit = lecture_record.quiz_question_limit
    else:
        attempt_key = f'pub_{target_subject.id}_final'
        shuffle_q = bool(target_subject.exam_shuffle_questions)
        shuffle_opt = bool(target_subject.exam_shuffle_options)
        q_limit = target_subject.exam_question_limit

    prepared_questions, option_orders = _prepare_exam_questions(
        attempt_key, active_questions, shuffle_q=shuffle_q, shuffle_opt=shuffle_opt, q_limit=q_limit
    )

    return render_template(
        'exam.html',
        subject=target_subject,
        questions=prepared_questions,
        option_orders=option_orders,
        quiz_title=exam_title_text,
        page_id=page_id,
        is_restricted=is_restricted,
        unlocked_student=unlocked_student,
        portal_account=portal_acc,
        is_staff_viewer=is_staff_viewer,
        staff_preview_mode=is_staff_viewer,
    )


@public.route('/exam/link/<token>')
def take_private_exam(token):
    """Per-Student Hidden Exam / Quiz Link (Login-Gated + Strict Per-Student Assignment + One-Time Only)."""
    lang = get_locale().language
    pe = PrivateExam.query.filter_by(access_token=token, is_active=True).first_or_404()
    target_subject = pe.subject
    exam_title_text = pe.display_title(lang)

    is_staff, _portal_role, portal_acc = _current_viewer_portal_or_staff()
    is_staff_viewer = is_staff and can_edit_subject(target_subject)
    unlocked_student = None if is_staff_viewer else _resolve_unlocked_student(target_subject)

    if not is_staff_viewer and not portal_acc and not unlocked_student:
        flash(_('Please sign in with your email and 8-character Student Code to access this hidden exam.'), 'info')
        return redirect(url_for(
            'portal.portal_access',
            next=url_for('public.take_private_exam', token=token),
            reason='private_exam',
        ))

    candidate = unlocked_student or (portal_acc if (portal_acc and portal_acc.is_student) else None)
    if not is_staff_viewer:
        if not candidate or not can_student_access_private_exam(candidate, pe):
            return render_template(
                'exam_gate.html',
                subject=target_subject,
                page_id=None,
                quiz_title=exam_title_text,
                unlock_action=url_for('public.unlock_private_exam', token=token),
                portal_account=portal_acc,
                restricted_msg=_('Access denied: this hidden exam is only open to the specific students selected by the teacher.'),
            ), 403
        unlocked_student = candidate

        existing_res = ExamResult.query.filter_by(
            private_exam_id=pe.id,
            student_record_id=candidate.id,
        ).order_by(ExamResult.date_submitted.desc()).first()
        if existing_res:
            _grant_exam_review_access(existing_res.id)
            return render_template(
                'exam_gate.html',
                subject=target_subject,
                page_id=None,
                quiz_title=exam_title_text,
                portal_account=portal_acc,
                already_completed_result=existing_res,
            )

    prepared_questions, option_orders = _prepare_exam_questions(
        f'priv_{pe.id}',
        pe.assigned_questions,
        shuffle_q=bool(pe.shuffle_questions),
        shuffle_opt=bool(pe.shuffle_options),
        q_limit=pe.question_limit,
    )

    return render_template(
        'exam.html',
        subject=target_subject,
        questions=prepared_questions,
        option_orders=option_orders,
        quiz_title=exam_title_text,
        page_id=None,
        is_restricted=True,
        unlocked_student=unlocked_student,
        portal_account=portal_acc,
        is_staff_viewer=is_staff_viewer,
        staff_preview_mode=is_staff_viewer,
        private_exam=pe,
        submit_action=url_for('public.submit_private_exam', token=token)
    )


@public.route('/exam/link/<token>/unlock', methods=['POST'])
@limiter.limit("20/minute")
def unlock_private_exam(token):
    """Validate an authorized Student Code assigned to this PrivateExam."""
    pe = PrivateExam.query.filter_by(access_token=token, is_active=True).first_or_404()
    return _handle_student_unlock(
        pe.subject,
        url_for('public.take_private_exam', token=token),
        private_exam=pe,
    )


@public.route('/exam/link/<token>/submit', methods=['POST'])
def submit_private_exam(token):
    """Grade & persist ExamResult for a per-student-restricted PrivateExam link."""
    pe = PrivateExam.query.filter_by(access_token=token, is_active=True).first_or_404()
    target_subject = pe.subject
    retry_url = url_for('public.take_private_exam', token=token)

    is_staff, _portal_role, portal_acc = _current_viewer_portal_or_staff()
    raw_code = (request.form.get('student_code') or '').strip().upper()
    student = None
    if portal_acc:
        student = portal_acc
    elif raw_code:
        student = find_account_by_code(raw_code)
    elif not is_staff:
        return redirect(url_for('portal.portal_access', next=retry_url, reason='private_exam'))

    if not is_staff:
        if not student or not can_student_access_private_exam(student, pe):
            flash(_('Access denied: you are not assigned to this hidden exam.'), 'danger')
            return render_template(
                'exam_gate.html',
                subject=target_subject,
                page_id=None,
                quiz_title=pe.display_title(get_locale().language),
                unlock_action=url_for('public.unlock_private_exam', token=token),
                portal_account=portal_acc,
                restricted_msg=_('Access denied: you are not assigned to this hidden exam.'),
            ), 403

        existing_res = ExamResult.query.filter_by(
            private_exam_id=pe.id,
            student_record_id=student.id,
        ).order_by(ExamResult.date_submitted.desc()).first()
        if existing_res:
            _grant_exam_review_access(existing_res.id)
            flash(_('You have already completed this hidden exam. It can only be taken once.'), 'warning')
            return redirect(url_for('public.exam_review', result_id=existing_res.id))

    expected_pqs = _consume_attempt_questions(f'priv_{pe.id}', pe.assigned_questions)
    correct_choices_count, total_exam_questions, final_percentage, answer_records = _grade_questions_submission(
        expected_pqs, request.form
    )

    if is_staff and not raw_code and can_edit_subject(target_subject):
        flash(
            _('Staff Preview Mode: %(correct)s/%(total)s (%(grade)s%%) — NOT counted or saved.',
              correct=correct_choices_count, total=total_exam_questions, grade=final_percentage),
            'info'
        )
        return _render_staff_exam_preview(
            target_subject, None, pe, correct_choices_count, total_exam_questions, final_percentage, answer_records, retry_url
        )

    try:
        exam_res = ExamResult(
            score=final_percentage,
            correct_count=correct_choices_count,
            total_questions=total_exam_questions,
            subject_id=target_subject.id,
            page_id=None,
            private_exam_id=pe.id,
            student_record_id=student.id if student else None,
            taker_name=student.display_name('en') if student else current_user.display_name('en'),
            taker_email=student.email if student else current_user.email,
            taker_birth_date=student.birth_date if student else current_user.birth_date,
            taker_gender=student.gender if student else current_user.gender,
        )
        db.session.add(exam_res)
        db.session.flush()
        for ar in answer_records:
            db.session.add(ExamAttemptAnswer(
                exam_result_id=exam_res.id,
                private_question_id=ar['question'].id,
                selected_option=ar['selected'],
                correct_option=ar['correct'],
                is_correct=ar['is_correct'],
            ))
        db.session.commit()
        _grant_exam_review_access(exam_res.id)
        from app.automation_engine import emit_event
        emit_event('exam_submitted', {
            'score': final_percentage,
            'correct_count': correct_choices_count,
            'total_questions': total_exam_questions,
            'subject_id': target_subject.id,
            'subject_name': target_subject.name,
            'exam_type': 'private',
            'taker_type': 'student' if student else 'staff',
            'actor_type': 'student' if student else 'user',
            'actor_id': student.id if student else current_user.id,
            'actor_name': student.name_en if student else current_user.username,
            'taker_name': student.name_en if student else current_user.username,
            'actor_email': student.email if student else current_user.email,
            'taker_email': student.email if student else current_user.email,
            'taker_gender': (student.gender if student else current_user.gender) or '',
        })
    except Exception as e:
        db.session.rollback()
        flash(_('Error saving exam result: %(error)s', error=str(e)), 'danger')
        return redirect(retry_url)

    flash(
        _('Examination Submitted. Score: %(correct)s/%(total)s (%(grade)s%%)',
          correct=correct_choices_count, total=total_exam_questions, grade=final_percentage),
        'success'
    )
    return redirect(url_for('public.exam_review', result_id=exam_res.id))


@public.route('/subject/<slug>/exam/submit', methods=['POST'])
def submit_exam(slug):
    """
    EXAM GRADING SYSTEM & LIVE STATS PERSISTENCE (v0.9.7)
    Uses the logged-in unified Guest/Student portal account (or unlocked Student Code / Staff preview).
    """
    target_subject = Subject.query.filter_by(slug=slug).first_or_404()

    if not target_subject.is_public and not (current_user.is_authenticated and can_edit_subject(target_subject)):
        abort(403)

    page_id = request.form.get('page_id', type=int)
    retry_url = (
        url_for('public.take_exam', slug=slug, page_id=page_id)
        if page_id else url_for('public.take_exam', slug=slug)
    )

    if page_id:
        lecture_record = Page.query.get_or_404(page_id)
        if lecture_record.subject_id != target_subject.id:
            abort(404)
        is_restricted = bool(lecture_record.quiz_student_only)
        expected_questions = Question.query.filter_by(page_id=page_id).all()
    else:
        is_restricted = bool(target_subject.exam_student_only)
        expected_questions = Question.query.filter_by(subject_id=target_subject.id).all()

    is_staff, _portal_role, portal_acc = _current_viewer_portal_or_staff()
    raw_code = (request.form.get('student_code') or '').strip().upper()
    raw_guest_code = (request.form.get('exam_guest_code') or '').strip().upper()

    if not is_staff and not portal_acc and not raw_code and not raw_guest_code:
        flash(_('Please sign in with your email and 8-character code before submitting.'), 'info')
        return redirect(url_for(
            'portal.portal_access',
            next=retry_url,
            reason='quiz' if page_id else 'exam',
        ))

    student_record_id = None
    guest_account_id = None
    exam_guest_id = None
    taker_name = None
    taker_email = None
    parsed_dob = None
    taker_gender = None
    acc_obj = None

    if raw_code:
        acc_obj = find_account_by_code(raw_code)
        if not acc_obj:
            flash(_('Invalid or missing 8-character Student Code.'), 'danger')
            return redirect(retry_url)
    elif portal_acc:
        acc_obj = portal_acc
    elif raw_guest_code:
        acc_obj = find_account_by_code(raw_guest_code)
        if not acc_obj:
            kind, legacy_g = resolve_guest_by_code(raw_guest_code)
            if kind == 'exam_legacy' and legacy_g:
                exam_guest_id = legacy_g.id
                taker_name = legacy_g.taker_name
                taker_email = legacy_g.email
                parsed_dob = legacy_g.taker_birth_date
                taker_gender = legacy_g.taker_gender
            elif kind == 'unified' and legacy_g:
                guest_account_id = legacy_g.id
                taker_name = legacy_g.name
                taker_email = legacy_g.email
                parsed_dob = legacy_g.birth_date
                taker_gender = legacy_g.gender
            else:
                flash(_('Invalid 8-character Access Code.'), 'danger')
                return redirect(retry_url)

    if is_restricted and not acc_obj and not is_staff:
        flash(_('This assessment is restricted to Students assigned to this subject\'s teacher.'), 'danger')
        return redirect(retry_url)

    if acc_obj:
        if is_restricted and not can_student_access_subject(acc_obj, target_subject):
            flash(_('This assessment is restricted to Students assigned to this subject\'s teacher.'), 'danger')
            return redirect(retry_url)
        student_record_id = acc_obj.id
        guest_account_id = acc_obj.linked_guest_account_id
        taker_name = acc_obj.display_name('en')
        taker_email = acc_obj.email
        parsed_dob = acc_obj.birth_date
        taker_gender = acc_obj.gender
    elif is_staff and not exam_guest_id and not guest_account_id:
        taker_name = current_user.display_name('en')
        taker_email = current_user.email
        parsed_dob = current_user.birth_date
        taker_gender = current_user.gender

    attempt_key = f'pub_{target_subject.id}_p_{page_id}' if page_id else f'pub_{target_subject.id}_final'
    expected_questions = _consume_attempt_questions(attempt_key, expected_questions)
    correct_choices_count, total_exam_questions, final_percentage, answer_records = _grade_questions_submission(
        expected_questions, request.form
    )

    if is_staff and not acc_obj and not guest_account_id and not exam_guest_id:
        flash(
            _('Staff Preview Mode: %(correct)s/%(total)s (%(grade)s%%) — NOT counted or saved.',
              correct=correct_choices_count, total=total_exam_questions, grade=final_percentage),
            'info'
        )
        return _render_staff_exam_preview(
            target_subject,
            lecture_record if page_id else None,
            None,
            correct_choices_count,
            total_exam_questions,
            final_percentage,
            answer_records,
            retry_url,
        )

    try:
        exam_res = ExamResult(
            score=final_percentage,
            correct_count=correct_choices_count,
            total_questions=total_exam_questions,
            subject_id=target_subject.id,
            page_id=page_id,
            student_record_id=student_record_id,
            guest_account_id=guest_account_id,
            exam_guest_id=exam_guest_id,
            taker_name=taker_name,
            taker_email=taker_email,
            taker_birth_date=parsed_dob,
            taker_gender=taker_gender
        )
        db.session.add(exam_res)
        db.session.flush()
        now_utc = datetime.utcnow()
        missed_qids = []
        for ar in answer_records:
            q_obj = ar['question']
            db.session.add(ExamAttemptAnswer(
                exam_result_id=exam_res.id,
                question_id=q_obj.id,
                selected_option=ar['selected'],
                correct_option=ar['correct'],
                is_correct=ar['is_correct'],
            ))
            if not ar['is_correct'] and student_record_id:
                missed_qids.append(q_obj.id)

        # Record missed public Subject/Lecture questions in WeakTopicMastery (never Private Exams)
        if student_record_id and missed_qids:
            existing_wt = {
                wt.question_id: wt
                for wt in WeakTopicMastery.query.filter(
                    WeakTopicMastery.student_record_id == student_record_id,
                    WeakTopicMastery.question_id.in_(missed_qids),
                ).all()
            }
            for qid in missed_qids:
                wt = existing_wt.get(qid)
                if wt:
                    wt.miss_count = int(wt.miss_count or 0) + 1
                    wt.practice_correct_streak = 0
                    wt.is_mastered = False
                    wt.last_missed_at = now_utc
                else:
                    db.session.add(WeakTopicMastery(
                        student_record_id=student_record_id,
                        question_id=qid,
                        subject_id=target_subject.id,
                        miss_count=1,
                        practice_correct_streak=0,
                        is_mastered=False,
                        last_missed_at=now_utc,
                    ))

        db.session.commit()
        _grant_exam_review_access(exam_res.id)
        from app.automation_engine import emit_event
        ev_taker_type = acc_obj.account_role if acc_obj else ('staff' if is_staff else 'legacy_guest')
        ev_actor_type = acc_obj.account_role if acc_obj else ('user' if is_staff else '')
        ev_actor_id = student_record_id or (current_user.id if is_staff else None)
        emit_event('exam_submitted', {
            'score': final_percentage,
            'correct_count': correct_choices_count,
            'total_questions': total_exam_questions,
            'subject_id': target_subject.id,
            'page_id': page_id,
            'subject_name': target_subject.name,
            'exam_type': 'quiz' if page_id else 'final',
            'taker_type': ev_taker_type,
            'actor_type': ev_actor_type,
            'actor_id': ev_actor_id,
            'actor_name': taker_name or 'Guest',
            'taker_name': taker_name or 'Guest',
            'actor_email': taker_email or '',
            'taker_email': taker_email or '',
            'taker_gender': taker_gender or '',
        })
    except Exception as e:
        db.session.rollback()
        flash(_('Error saving exam result: %(error)s', error=str(e)), 'danger')
        return redirect(retry_url)

    flash(
        _('Examination Submitted. Score: %(correct)s/%(total)s (%(grade)s%%)',
          correct=correct_choices_count, total=total_exam_questions, grade=final_percentage),
        'success'
    )
    return redirect(url_for('public.exam_review', result_id=exam_res.id))


@public.route('/exam/review/<int:result_id>')
def exam_review(result_id):
    """
    EXAM MISTAKE REVIEW & STUDY SHEET (v0.9.12)
    Accessible immediately after submission (session), by the owning portal user, or authorized staff.
    Shows ALL attempted questions with a Missed-Only filter toggle, bilingual explanations, & lecture links.
    """
    res = ExamResult.query.get_or_404(result_id)
    target_subject = res.subject

    is_staff, _prole, portal_acc = _current_viewer_portal_or_staff()
    is_authorized_staff = is_staff and target_subject and can_edit_subject(target_subject)
    is_owner = bool(portal_acc and res.student_record_id and portal_acc.id == res.student_record_id)
    allowed_session_ids = session.get('allowed_exam_review_ids') or []
    is_session_submitter = (result_id in allowed_session_ids)

    if not (is_authorized_staff or is_owner or is_session_submitter):
        abort(403)

    answers = ExamAttemptAnswer.query.filter_by(exam_result_id=res.id).order_by(ExamAttemptAnswer.id.asc()).all()
    return render_template(
        'exam_review.html',
        result=res,
        subject=target_subject,
        answers=answers,
        portal_account=portal_acc,
    )


def _safe_local_redirect(candidate, fallback_endpoint='public.index'):
    """Allow only safe relative local redirects (preventing open-redirect injection)."""
    target = (candidate or '').strip()
    if target.startswith('/') and not target.startswith('//') and '\r' not in target and '\n' not in target:
        return target
    return url_for(fallback_endpoint)


@public.route('/feedback', methods=['GET', 'POST'])
@limiter.limit("12/minute", methods=["POST"])
def feedback_page():
    """
    DEDICATED FEEDBACK PAGE & SUBMISSION (v0.9.7)

    - Accessed via the footer "Send Feedback" button.
    - Unauthenticated visitors are automatically prompted to sign in via /portal/access.
    - Displays submission composer AND user's own previous feedback + Admin replies.
    """
    is_staff, portal_role, portal_acc = _current_viewer_portal_or_staff()
    if not is_staff and not portal_acc:
        flash(_('Please sign in with your email and 8-character code to send feedback.'), 'info')
        return redirect(url_for('portal.portal_access', next=url_for('public.feedback_page'), reason='feedback'))

    if request.method == 'POST':
        next_url = _safe_local_redirect(request.form.get('next_url'), 'public.feedback_page')
        source_page = (request.form.get('source_page') or request.referrer or '/feedback').strip()[:200]

        feedback_text = (request.form.get('feedback_text') or '').strip()
        if not feedback_text:
            flash(_('Feedback message cannot be empty.'), 'danger')
            return redirect(url_for('public.feedback_page'))
        if len(feedback_text) > 2000:
            flash(_('Feedback message must be 2000 characters or fewer.'), 'danger')
            return redirect(url_for('public.feedback_page'))

        fb_guest_id = None
        fb_student_id = None
        fb_user_id = None
        fb_author_email = None

        if is_staff:
            actor_type = 'admin' if current_user.is_admin else 'teacher'
            actor_id = current_user.id
            actor_name = current_user.display_name('en')
            fb_user_id = current_user.id
            fb_author_email = current_user.email
            role_label = 'Admin' if current_user.is_admin else 'Teacher'
            detail_lines = [
                f"From: {actor_name} ({role_label})",
                f"Page: {source_page}",
                f"Feedback: {feedback_text}",
            ]
        else:
            actor_type = portal_role
            actor_id = portal_acc.id
            actor_name = portal_acc.display_name('en')
            fb_author_email = portal_acc.email
            fb_student_id = portal_acc.id
            fb_guest_id = portal_acc.linked_guest_account_id
            role_label = f"{portal_role.title()} ({portal_acc.student_code})"
            detail_lines = [
                f"From: {actor_name} ({role_label})",
                f"Email: {portal_acc.email or 'N/A'}",
                f"Page: {source_page}",
                f"Feedback: {feedback_text}",
            ]

        feedback_rec = UserFeedback(
            guest_account_id=fb_guest_id,
            student_record_id=fb_student_id,
            user_id=fb_user_id,
            author_name=actor_name[:100],
            author_email=fb_author_email,
            source_page=source_page,
            feedback_text=feedback_text,
        )
        notif = AdminNotification(
            notification_type='user_feedback',
            title=f"Feedback from {actor_name}"[:200],
            message="\n".join(detail_lines),
            actor_type=actor_type,
            actor_id=actor_id,
            actor_name=actor_name[:100]
        )

        try:
            db.session.add(feedback_rec)
            db.session.add(notif)
            db.session.commit()
            mirror_admin_notification_emails(notif, action_url=url_for('portal.admin_feedback', _external=True))
            from app.automation_engine import emit_event
            emit_event('feedback_submitted', {
                'author_name': actor_name,
                'actor_name': actor_name,
                'actor_type': portal_role if portal_acc else 'user',
                'actor_id': fb_student_id or fb_user_id,
                'actor_email': fb_author_email,
                'author_email': fb_author_email,
                'source_page': source_page,
                'feedback_text': feedback_text,
            })
            flash(_('Thank you! Your feedback has been sent to the administrators.'), 'success')
        except Exception as e:
            db.session.rollback()
            flash(_('Error sending feedback: %(error)s', error=str(e)), 'danger')

        return redirect(next_url or url_for('public.feedback_page'))

    # GET /feedback -> load user's previous feedback items
    my_feedbacks = []
    if is_staff:
        my_feedbacks = (
            UserFeedback.query
            .filter_by(user_id=current_user.id)
            .order_by(UserFeedback.created_at.desc())
            .all()
        )
    elif portal_acc:
        fb_clauses = [UserFeedback.student_record_id == portal_acc.id]
        if portal_acc.linked_guest_account_id:
            fb_clauses.append(UserFeedback.guest_account_id == portal_acc.linked_guest_account_id)
        my_feedbacks = (
            UserFeedback.query
            .filter(or_(*fb_clauses))
            .order_by(UserFeedback.created_at.desc())
            .all()
        )

    return render_template(
        'feedback.html',
        my_feedbacks=my_feedbacks,
        is_staff=is_staff,
        portal_account=portal_acc,
        source_page=request.args.get('from') or request.referrer or '/',
    )


@public.route('/api/email/send-otp', methods=['POST'])
@limiter.limit("10 per 15 minutes", methods=["POST"])
def send_email_otp_api():
    """
    Validate a real email address and send a 6-digit verification code for Staff onboarding
    (`teacher_apply` or `staff_email`). Guest/Student accounts use 8-char codes only.
    """
    data = request.get_json(silent=True) or request.form
    raw_email = (data.get('email') or '').strip()
    purpose = (data.get('purpose') or '').strip().lower()
    if purpose == 'guest':
        return jsonify(
            status='error',
            message=_('Guest and Student accounts now use their 8-character access code directly without 6-digit OTPs.')
        ), 400
    if purpose not in ('teacher_apply', 'staff_email'):
        return jsonify(status='error', message=_('Invalid verification purpose.')), 400

    email_ok, clean_email, email_err = validate_real_email(raw_email)
    if not email_ok:
        return jsonify(status='error', message=email_err), 400

    if purpose == 'teacher_apply':
        if User.query.filter_by(email=clean_email).first() or TeacherRequest.query.filter_by(email=clean_email, status='pending').first():
            return jsonify(
                status='error',
                message=_('An account or pending application with this email already exists.')
            ), 409
    elif purpose == 'staff_email':
        if not current_user.is_authenticated:
            return jsonify(status='error', message=_('Authentication required.')), 403
        existing_user = User.query.filter_by(email=clean_email).first()
        if existing_user and existing_user.id != current_user.id:
            return jsonify(
                status='error',
                message=_('Another staff account is already using this email.')
            ), 409

    ok, err = create_and_send_otp(clean_email, purpose)
    if not ok:
        return jsonify(
            status='error',
            message=_('Could not send verification email: %(error)s', error=err or 'Delivery error')
        ), 500

    return jsonify(
        status='sent',
        message=_('A 6-digit verification code has been sent to %(email)s.', email=clean_email)
    ), 200


@public.route('/api/guest/resend-code', methods=['POST'])
@limiter.limit("5/minute")
def resend_guest_code_api():
    """Resend an existing 8-character Guest/Student Code to a registered email."""
    data = request.get_json(silent=True) or request.form
    raw_email = (data.get('email') or '').strip()

    email_ok, clean_email, email_err = validate_real_email(raw_email, check_mx=False)
    if not email_ok:
        return jsonify(status='error', message=email_err), 400

    acc = find_account_by_email(clean_email)
    if acc:
        lang = acc.preferred_lang if acc.preferred_lang in ('en', 'ku') else 'en'
        name = acc.display_name(lang)
        code = acc.student_code
    else:
        guest_obj = find_guest_by_email(clean_email)
        if not guest_obj:
            return jsonify(status='error', message=_('No Access Code was found for this email address.')), 404
        if isinstance(guest_obj, GuestAccount):
            name = guest_obj.display_name()
        elif isinstance(guest_obj, CommentGuest):
            name = guest_obj.author_name
        else:
            name = getattr(guest_obj, 'taker_name', None) or _('Guest')
        code = guest_obj.guest_code

    ok, err = send_templated_email(
        'guest_code_resend',
        clean_email,
        context={'name': name, 'code': code, 'email': clean_email}
    )
    if not ok:
        return jsonify(
            status='error',
            message=_('Could not resend Access Code: %(error)s', error=err or 'Delivery error')
        ), 500

    return jsonify(
        status='sent',
        message=_('Your 8-character Access Code has been sent to %(email)s.', email=clean_email)
    ), 200


@public.route('/error-report/<ref_code>/feedback', methods=['POST'])
@limiter.limit("10 per 15 minutes", methods=["POST"])
def submit_error_feedback(ref_code):
    """Attach the affected user's explanation and optional contact email to a captured 500 ErrorReport."""
    report = ErrorReport.query.filter_by(ref_code=ref_code).first_or_404()
    explanation = (request.form.get('user_feedback') or '').strip()
    if not explanation:
        flash(_('Please describe what you were doing when the error happened.'), 'warning')
        return redirect(url_for('public.index'))

    raw_email = (request.form.get('reporter_email') or '').strip()
    if raw_email:
        ok, clean_email, err = validate_real_email(raw_email, check_mx=False)
        if ok:
            report.reporter_email = clean_email
        else:
            flash(err, 'warning')
            return redirect(url_for('public.index'))

    report.user_feedback = explanation[:2000]
    try:
        db.session.commit()
        notif = AdminNotification(
            notification_type='error_report',
            title=f"User Crash Explanation ({report.ref_code})"[:200],
            message=(
                f"Error Reference: {report.ref_code} ({report.error_type})\n"
                f"Route: {report.request_method} {report.request_path}\n"
                f"Contact Email: {report.reporter_email or 'Not provided'}\n"
                f"What happened: {report.user_feedback}"
            ),
            actor_type='visitor',
            actor_name=report.reporter_email or _('Visitor'),
        )
        db.session.add(notif)
        db.session.commit()
        mirror_admin_notification_emails(
            notif,
            action_url=url_for('admin.admin_errors', _external=True),
            email_category='essential',
        )
        flash(_('Thank you! Your report (%(code)s) has been sent to our administrators.', code=report.ref_code), 'success')
    except Exception as e:
        db.session.rollback()
        flash(_('Could not save error feedback: %(error)s', error=str(e)), 'danger')

    return redirect(url_for('public.index'))


@public.route('/email/unsubscribe/<token>', methods=['GET', 'POST'])
def unsubscribe_email_notifications(token):
    """Allow 1-click muting of non-essential notification emails via signed URL."""
    parsed = parse_unsubscribe_token(token)
    if not parsed:
        return render_template('unsubscribe.html', valid=False, muted=False, target_email=None), 400

    entity_type, entity_id = parsed
    target = None
    if entity_type == 'user':
        target = User.query.get(entity_id)
    elif entity_type in ('guest', 'student'):
        target = Student.query.get(entity_id)
        if not target and entity_type == 'guest':
            legacy = GuestAccount.query.get(entity_id)
            if legacy and legacy.email:
                target = find_account_by_email(legacy.email) or legacy
            elif legacy:
                target = legacy

    if not target:
        return render_template('unsubscribe.html', valid=False, muted=False, target_email=None), 404

    if request.method == 'POST':
        target.email_notifications_enabled = False
        db.session.commit()
        log_security_event(
            'email_notifications_muted',
            getattr(target, 'username', None) or getattr(target, 'name', None) or getattr(target, 'name_en', 'Account'),
            target.email,
            f'Muted non-essential emails via 1-click link ({entity_type}:{entity_id})'
        )
        return render_template(
            'unsubscribe.html',
            valid=True,
            muted=True,
            target_email=target.email,
            token=token,
        )

    return render_template(
        'unsubscribe.html',
        valid=True,
        muted=not bool(target.email_notifications_enabled),
        target_email=target.email,
        token=token,
    )


