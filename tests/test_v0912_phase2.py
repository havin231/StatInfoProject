"""
v0.9.12 Phase 2 Tests: Assessment & Learning Loop + 38-CSV Backup/Restore.
1. #4 Question Bank Randomization, Option Shuffling, Lock Options & Session Persistence.
2. #1 Exam Mistake Review & Study Sheet (Public, Quiz & Private Exams + EN/KU + Portal Re-open).
3. #3 Spaced-Repetition "Weak Topics" Practice Mode (Public-only, 2-in-a-row mastery, Teacher/Admin Insights).
4. #2 Lecture Reading Progress & Bookmarks (Manual Portal Student & Guest toggles + Generalized/Scoped/Admin stats).
5. Full 38-CSV Backup -> Dry-Run Preview -> Wipe -> Restore Roundtrip.
"""
from datetime import date
import io
import re
import secrets
import zipfile

from app.models import (
    ExamAttemptAnswer,
    ExamResult,
    LectureProgress,
    Page,
    PrivateExam,
    PrivateExamQuestion,
    PrivateExamStudent,
    PrivateQuestion,
    Question,
    Student,
    StudentTeacher,
    Subject,
    SubjectTeacher,
    WeakTopicMastery,
)
from tests.conftest import login_portal_account, signup_and_login_guest


def _login_staff(client, email, password):
    return client.post('/login', data={'email': email, 'password': password}, follow_redirects=True)


def _create_student(db, teacher, name_en='Student A', email='studenta@test.com', code='STUA0001'):
    stu = Student(
        name_en=name_en,
        name_ku=name_en,
        email=email,
        email_verified=True,
        is_student=True,
        birth_date=date(2002, 5, 10),
        gender='male',
        department_en='Statistics',
        department_ku='ئامار',
        student_code=code,
        created_by_id=teacher.id,
    )
    db.session.add(stu)
    db.session.flush()
    db.session.add(StudentTeacher(student_id=stu.id, teacher_id=teacher.id))
    db.session.commit()
    return stu


def test_question_randomization_option_shuffle_lock_and_persistence(app, client, db, teacher_user, sample_subject):
    """#4: Randomization limit, N>total warning banner + fallback, lock_options, session persistence & grading."""
    db.session.add(SubjectTeacher(subject_id=sample_subject.id, teacher_id=teacher_user.id, is_primary=True, show_name=True))
    lecture = Page(
        subject_id=sample_subject.id,
        title='Sampling Theory',
        title_kurdish='تیۆری نموونەگرتن',
        content_body='<p>Random sampling notes.</p>',
    )
    db.session.add(lecture)
    db.session.flush()

    # Add 5 public questions (4 attached to lecture, 1 unlocked & 1 explicitly locked)
    q_ids = []
    for idx in range(1, 6):
        q = Question(
            subject_id=sample_subject.id,
            page_id=lecture.id if idx <= 4 else None,
            question_text=f'Public Question #{idx}',
            option_a=f'OptA-{idx}',
            option_b=f'OptB-{idx}',
            option_c=f'OptC-{idx}',
            option_d=f'OptD-{idx}',
            correct_answer='B',
            lock_options=(idx == 1),
            explanation_en=f'Explanation EN for Q{idx}',
            explanation_ku=f'ڕوونکردنەوەی KU بۆ Q{idx}',
        )
        db.session.add(q)
        db.session.flush()
        q_ids.append(q.id)

    # Also test API persistence of lock_options + explanation_en + explanation_ku
    pe = PrivateExam(
        subject_id=sample_subject.id,
        title='Hidden Random Test',
        access_token='RANDPRIVTOKEN123',
        is_active=True,
        created_by_id=teacher_user.id,
    )
    db.session.add(pe)
    db.session.flush()

    stu = _create_student(db, teacher_user, email='randstu@test.com', code='RAND0001')
    db.session.add(PrivateExamStudent(private_exam_id=pe.id, student_id=stu.id))
    for p_idx in range(1, 4):
        pq = PrivateQuestion(
            subject_id=sample_subject.id,
            question_text=f'Private Q#{p_idx}',
            option_a='PA', option_b='PB', option_c='PC', option_d='PD',
            correct_answer='C',
            lock_options=(p_idx == 1),
            explanation_en=f'Private Exp {p_idx}',
        )
        db.session.add(pq)
        db.session.flush()
        db.session.add(PrivateExamQuestion(private_exam_id=pe.id, private_question_id=pq.id))
    db.session.commit()

    _login_staff(client, 'teacher@test.com', 'teacher123')

    # Save N > total first -> builder shows warning banner & exam gracefully shows all 5
    r_over = client.post(f'/teacher/subject/{sample_subject.id}/exam_settings', data={
        'exam_shuffle_questions': '1',
        'exam_shuffle_options': '1',
        'exam_question_limit': '99',
    }, follow_redirects=True)
    assert r_over.status_code == 200
    over_html = r_over.get_data(as_text=True)
    assert 'exceeds available questions' in over_html

    # Update via save_questions_api keeping all 5 and verifying lock_options & explanations persist
    api_payload = [
        {
            'id': q.id, 'page_id': q.page_id, 'text': q.question_text,
            'a': q.option_a, 'b': q.option_b, 'c': q.option_c, 'd': q.option_d,
            'correct': q.correct_answer, 'lock_options': (i == 0),
            'explanation_en': f'Updated Exp EN {i+1}', 'explanation_ku': f'ڕوونکردنەوەی نوێ {i+1}',
        }
        for i, q in enumerate(Question.query.filter_by(subject_id=sample_subject.id).order_by(Question.id.asc()).all())
    ]
    r_api = client.post(f'/teacher/api/save_questions/{sample_subject.id}', json=api_payload)
    assert r_api.status_code == 200 and r_api.get_json()['status'] == 'success'
    assert Question.query.get(q_ids[0]).lock_options is True
    assert Question.query.get(q_ids[1]).lock_options is False
    assert Question.query.get(q_ids[0]).explanation_en == 'Updated Exp EN 1'

    # Now set final limit = 3, lecture quiz limit = 2, private exam limit = 2
    client.post(f'/teacher/subject/{sample_subject.id}/exam_settings', data={
        'exam_shuffle_questions': '1',
        'exam_shuffle_options': '1',
        'exam_question_limit': '3',
    })
    client.post(f'/teacher/page/{lecture.id}/quiz_settings', data={
        'quiz_shuffle_questions': '1',
        'quiz_shuffle_options': '1',
        'quiz_question_limit': '2',
    })
    client.post(f'/teacher/private_exam/{pe.id}/settings', data={
        'shuffle_questions': '1',
        'shuffle_options': '1',
        'question_limit': '2',
    })
    client.get('/logout')

    # Student logs into portal & starts final exam twice -> same 3 questions & option order on refresh
    login_portal_account(client, 'randstu@test.com', 'RAND0001')
    html_1 = client.get(f'/subject/{sample_subject.slug}/exam').get_data(as_text=True)
    html_2 = client.get(f'/subject/{sample_subject.slug}/exam').get_data(as_text=True)

    rendered_q1 = re.findall(r'name="q_(\d+)"', html_1)
    rendered_q2 = re.findall(r'name="q_(\d+)"', html_2)
    # Each question has 4 radio inputs with name="q_<id>"
    unique_q1 = list(dict.fromkeys(rendered_q1))
    unique_q2 = list(dict.fromkeys(rendered_q2))
    assert len(unique_q1) == 3
    assert unique_q1 == unique_q2

    # Check option ordering persistence across refreshes
    opts_1 = re.findall(r'name="q_(\d+)"\s+[^>]*value="([ABCD])"', html_1)
    opts_2 = re.findall(r'name="q_(\d+)"\s+[^>]*value="([ABCD])"', html_2)
    assert opts_1 == opts_2

    # Locked question (q_ids[0]) if drawn must stay strictly A, B, C, D
    if q_ids[0] in unique_q1:
        q0_opts = [val for qid_s, val in opts_1 if int(qid_s) == q_ids[0]]
        assert q0_opts == ['A', 'B', 'C', 'D']

    # Submit the 3 selected questions (2 right 'B', 1 wrong 'A') -> total_questions == 3
    sub_data = {f'q_{qid}': ('B' if idx < 2 else 'A') for idx, qid in enumerate(unique_q1)}
    r_sub = client.post(f'/subject/{sample_subject.slug}/exam/submit', data=sub_data, follow_redirects=False)
    assert r_sub.status_code == 302
    assert '/exam/review/' in r_sub.location

    res = ExamResult.query.order_by(ExamResult.id.desc()).first()
    assert res.total_questions == 3
    assert res.correct_count == 2
    assert ExamAttemptAnswer.query.filter_by(exam_result_id=res.id).count() == 3

    # Also verify lecture quiz picks 2 questions & private exam picks 2 questions
    quiz_html = client.get(f'/subject/{sample_subject.slug}/lecture/{lecture.id}/quiz').get_data(as_text=True)
    assert len(list(dict.fromkeys(re.findall(r'name="q_(\d+)"', quiz_html)))) == 2

    priv_html = client.get('/exam/link/RANDPRIVTOKEN123').get_data(as_text=True)
    assert len(list(dict.fromkeys(re.findall(r'name="q_(\d+)"', priv_html)))) == 2


def test_exam_mistake_review_and_study_sheet(app, client, db, teacher_user, sample_subject):
    """#1: Mistake Review shows All + Missed Only toggle, explanations EN/KU, lecture links & portal history re-open."""
    db.session.add(SubjectTeacher(subject_id=sample_subject.id, teacher_id=teacher_user.id, is_primary=True, show_name=True))
    lec = Page(subject_id=sample_subject.id, title='Regression Analysis', title_kurdish='شیکاری ڕیگرێشن', content_body='<p>Notes</p>')
    db.session.add(lec)
    db.session.flush()

    q1 = Question(
        subject_id=sample_subject.id, page_id=lec.id,
        question_text='Slope of OLS line?',
        option_a='Covariance / Variance', option_b='Mean / SD', option_c='Median', option_d='Mode',
        correct_answer='A',
        explanation_en='OLS slope equals Cov(X,Y)/Var(X).',
        explanation_ku='لاری OLS یەکسانە بە Cov(X,Y)/Var(X).',
    )
    q2 = Question(
        subject_id=sample_subject.id, page_id=None,
        question_text='R-squared range?',
        option_a='0 to 1', option_b='-1 to 1', option_c='0 to 100', option_d='All reals',
        correct_answer='A',
        explanation_en='Coefficient of determination lies between 0 and 1.',
        explanation_ku='هاوکۆلکەی دیاریکردن لە نێوان ٠ و ١ دایە.',
    )
    db.session.add_all([q1, q2])
    stu_owner = _create_student(db, teacher_user, name_en='Owner Stu', email='owner@test.com', code='OWNR0001')
    _other_stu = _create_student(db, teacher_user, name_en='Other Stu', email='other@test.com', code='OTHR0002')
    db.session.commit()

    # Portal student submits exam with Q1 correct and Q2 wrong
    login_portal_account(client, 'owner@test.com', 'OWNR0001')
    r_sub = client.post(
        f'/subject/{sample_subject.slug}/exam/submit',
        data={f'q_{q1.id}': 'A', f'q_{q2.id}': 'B'},
        follow_redirects=True,
    )
    assert r_sub.status_code == 200
    html_en = r_sub.get_data(as_text=True)
    assert 'Exam Mistake Review &amp; Study Sheet' in html_en or 'Exam Mistake Review & Study Sheet' in html_en
    assert 'All Questions (2)' in html_en
    assert 'Missed Only (1)' in html_en
    assert 'OLS slope equals Cov(X,Y)/Var(X).' in html_en
    assert 'Coefficient of determination lies between 0 and 1.' in html_en
    assert f'/subject/{sample_subject.slug}/page/{lec.id}' in html_en
    assert 'data-correct="1"' in html_en and 'data-correct="0"' in html_en

    # Bilingual KU check
    res = ExamResult.query.order_by(ExamResult.id.desc()).first()
    client.get('/set-lang/ku')
    html_ku = client.get(f'/exam/review/{res.id}').get_data(as_text=True)
    assert 'لاری OLS یەکسانە بە Cov(X,Y)/Var(X).' in html_ku
    client.get('/set-lang/en')

    # Portal /my-account shows Review button to re-open past review later
    portal_html = client.get('/my-account').get_data(as_text=True)
    assert f'/exam/review/{res.id}' in portal_html

    # Unrelated portal user is blocked with 403
    client.get('/portal/logout')
    login_portal_account(client, 'other@test.com', 'OTHR0002')
    assert client.get(f'/exam/review/{res.id}').status_code == 403

    # Unified Guest also gets immediate review access upon submitting lecture quiz
    client.get('/portal/logout')
    signup_and_login_guest(client, 'revguest@example.com', name_en='Review Guest')
    r_q = client.post(
        f'/subject/{sample_subject.slug}/exam/submit',
        data={'page_id': str(lec.id), f'q_{q1.id}': 'C'},
        follow_redirects=True,
    )
    assert r_q.status_code == 200
    q_html = r_q.get_data(as_text=True)
    assert 'Missed Only (1)' in q_html
    assert 'OLS slope equals Cov(X,Y)/Var(X).' in q_html


def test_weak_topics_spaced_repetition_and_teacher_admin_insights(app, client, db, admin_user, teacher_user, sample_subject):
    """#3: Public misses populate WeakTopicMastery, private misses excluded, 2-in-a-row clears, 0 ExamResults added, teacher/admin insights shown."""
    db.session.add(SubjectTeacher(subject_id=sample_subject.id, teacher_id=teacher_user.id, is_primary=True, show_name=True))
    q_miss = Question(
        subject_id=sample_subject.id,
        question_text='Chi-square test is used for?',
        option_a='Independence of categorical variables', option_b='Mean of normal data', option_c='Median', option_d='Range',
        correct_answer='A',
        explanation_en='Chi-square tests categorical independence.',
    )
    q_right = Question(
        subject_id=sample_subject.id,
        question_text='Mean of [2, 4]?',
        option_a='3', option_b='2', option_c='4', option_d='6',
        correct_answer='A',
    )
    db.session.add_all([q_miss, q_right])
    stu = _create_student(db, teacher_user, email='weakstu@test.com', code='WEAK0001')

    # Private exam with a question student misses — MUST NOT enter WeakTopicMastery
    pe = PrivateExam(subject_id=sample_subject.id, title='Hidden Exam No Weak', access_token='NOWEAKPRIV1234', is_active=True)
    db.session.add(pe)
    db.session.flush()
    db.session.add(PrivateExamStudent(private_exam_id=pe.id, student_id=stu.id))
    pq = PrivateQuestion(
        subject_id=sample_subject.id,
        question_text='Hidden Q Never Weak',
        option_a='X', option_b='Y', option_c='Z', option_d='W',
        correct_answer='A',
    )
    db.session.add(pq)
    db.session.flush()
    db.session.add(PrivateExamQuestion(private_exam_id=pe.id, private_question_id=pq.id))
    db.session.commit()

    login_portal_account(client, 'weakstu@test.com', 'WEAK0001')

    # Miss Private Exam -> review created, WeakTopicMastery still empty!
    client.post('/exam/link/NOWEAKPRIV1234/submit', data={f'q_{pq.id}': 'B'}, follow_redirects=True)
    assert WeakTopicMastery.query.filter_by(student_record_id=stu.id).count() == 0

    # Take Public Exam: miss q_miss, pass q_right
    client.post(f'/subject/{sample_subject.slug}/exam/submit', data={f'q_{q_miss.id}': 'D', f'q_{q_right.id}': 'A'}, follow_redirects=True)
    wt = WeakTopicMastery.query.filter_by(student_record_id=stu.id, question_id=q_miss.id).first()
    assert wt is not None and wt.is_mastered is False and wt.miss_count == 1 and wt.practice_correct_streak == 0
    assert WeakTopicMastery.query.filter_by(student_record_id=stu.id, question_id=q_right.id).first() is None

    results_before_practice = ExamResult.query.count()

    # Open practice page with subject filter & limit=5
    prac_html = client.get(f'/my-account/practice?subject_id={sample_subject.id}&limit=5').get_data(as_text=True)
    assert 'Chi-square test is used for?' in prac_html

    # Practice #1 RIGHT -> streak=1, NOT yet mastered
    r_p1 = client.post('/my-account/practice', data={'subject_id': str(sample_subject.id), 'limit': '5', 'wt_id': str(wt.id), f'q_{q_miss.id}': 'A'})
    assert r_p1.status_code == 200
    db.session.refresh(wt)
    assert wt.practice_correct_streak == 1 and wt.is_mastered is False

    # Practice #2 WRONG -> resets streak=0, increments miss_count=2
    client.post('/my-account/practice', data={'wt_id': str(wt.id), f'q_{q_miss.id}': 'C'})
    db.session.refresh(wt)
    assert wt.practice_correct_streak == 0 and wt.miss_count == 2 and wt.is_mastered is False

    # Practice #3 RIGHT (streak=1) -> Practice #4 RIGHT (streak=2 => mastered!)
    client.post('/my-account/practice', data={'wt_id': str(wt.id), f'q_{q_miss.id}': 'A'})
    client.post('/my-account/practice', data={'wt_id': str(wt.id), f'q_{q_miss.id}': 'A'})
    db.session.refresh(wt)
    assert wt.practice_correct_streak == 2 and wt.is_mastered is True

    # Strictly ZERO new ExamResult rows created during practice!
    assert ExamResult.query.count() == results_before_practice

    # Queue is now clear
    empty_prac = client.get('/my-account/practice').get_data(as_text=True)
    assert 'No Weak Questions Remaining!' in empty_prac

    # Teacher & Admin stats both show Weak Topics Insights
    client.get('/portal/logout')
    _login_staff(client, 'teacher@test.com', 'teacher123')
    t_stats = client.get('/teacher/stats').get_data(as_text=True)
    assert 'Weak Topics Insights' in t_stats
    assert 'Chi-square test is used for?' in t_stats
    client.get('/logout')

    _login_staff(client, 'admin@test.com', 'admin123')
    a_stats = client.get('/admin/stats').get_data(as_text=True)
    assert 'Weak Topics Insights' in a_stats
    assert 'Chi-square test is used for?' in a_stats


def test_lecture_progress_bookmarks_and_visibility_across_dashboards(app, client, db, admin_user, teacher_user, sample_subject):
    """#2: Manual completion/bookmarks for Students & Guests; generalized public stats, teacher subject-scoped, admin full details."""
    db.session.add(SubjectTeacher(subject_id=sample_subject.id, teacher_id=teacher_user.id, is_primary=True, show_name=True))
    lec1 = Page(subject_id=sample_subject.id, title='Bayes Theorem', title_kurdish='تیۆرمی بایز', content_body='<p>Bayes</p>')
    lec2 = Page(subject_id=sample_subject.id, title='ANOVA Basics', title_kurdish='بنەماکانی ANOVA', content_body='<p>ANOVA</p>')
    db.session.add_all([lec1, lec2])

    # Create a separate admin-owned subject that teacher_user does NOT teach
    other_subj = Subject(name='Admin Only Subject', slug='admin-only-subj', teacher_id=admin_user.id, is_public=True)
    db.session.add(other_subj)
    db.session.flush()
    other_lec = Page(subject_id=other_subj.id, title='Admin Secret Lecture', content_body='<p>Admin</p>')
    db.session.add(other_lec)

    stu = _create_student(db, teacher_user, name_en='Progress Student', email='progstu@test.com', code='PROG0001')
    db.session.commit()

    # 1. Student uses manual buttons & AJAX endpoint
    login_portal_account(client, 'progstu@test.com', 'PROG0001')
    page_html = client.get(f'/subject/{sample_subject.slug}/page/{lec1.id}').get_data(as_text=True)
    assert 'Mark as Completed' in page_html and 'Bookmark' in page_html

    client.post(f'/portal/lecture/{lec1.id}/toggle-complete', follow_redirects=True)
    r_ajax = client.post(
        f'/portal/lecture/{lec1.id}/toggle-bookmark',
        headers={'Accept': 'application/json'},
    )
    assert r_ajax.status_code == 200 and r_ajax.get_json()['is_bookmarked'] is True

    # Subject page displays Completed & Bookmarked badges
    subj_html = client.get(f'/subject/{sample_subject.slug}').get_data(as_text=True)
    assert 'Completed' in subj_html and 'Bookmarked' in subj_html

    # Portal dashboard shows split Assigned & Bookmarked Subject cards with progress & grouped bookmarked lectures
    dash_html = client.get('/my-account').get_data(as_text=True)
    assert 'Assigned Subjects' in dash_html
    assert 'Bookmarked Subjects' in dash_html
    assert 'Bayes Theorem' in dash_html
    assert '1/2' in dash_html

    # 2. Guest also uses manual reading progress & bookmarks (on ANOVA Basics & Admin Secret Lecture)
    client.get('/portal/logout')
    _ga, _ga_code = signup_and_login_guest(client, 'progguest@example.com', name_en='Progress Guest')
    client.post(f'/portal/lecture/{lec2.id}/toggle-complete', follow_redirects=True)
    client.post(f'/portal/lecture/{other_lec.id}/toggle-complete', follow_redirects=True)
    client.post(f'/portal/lecture/{other_lec.id}/toggle-bookmark', follow_redirects=True)
    client.get('/portal/logout')

    # 3. Public /public/stats shows ONLY generalized counts (NO personal student/guest names/emails)
    pub_html = client.get('/public/stats').get_data(as_text=True)
    assert 'Public Lectures' in pub_html
    assert 'Lecture Completions' in pub_html
    assert 'Saved Bookmarks' in pub_html
    assert 'Progress Student' not in pub_html
    assert 'Progress Guest' not in pub_html
    assert 'progstu@test.com' not in pub_html

    # 4. Teacher /teacher/stats sees their own subjects ONLY (no Admin Only Subject, no Admin Student Details table)
    _login_staff(client, 'teacher@test.com', 'teacher123')
    t_html = client.get('/teacher/stats').get_data(as_text=True)
    assert 'Lecture Reading Progress' in t_html
    assert 'Bayes Theorem' in t_html
    assert 'Admin Secret Lecture' not in t_html
    assert 'Student &amp; Guest Reading Progress Details' not in t_html
    assert 'Student & Guest Reading Progress Details' not in t_html
    client.get('/logout')

    # 5. Admin /admin/stats sees ALL lectures AND detailed Student & Guest Reading Progress table
    _login_staff(client, 'admin@test.com', 'admin123')
    a_html = client.get('/admin/stats').get_data(as_text=True)
    assert 'Lecture Reading Progress (Per Lecture)' in a_html
    assert 'Student &amp; Guest Reading Progress Details' in a_html or 'Student & Guest Reading Progress Details' in a_html
    assert 'Admin Secret Lecture' in a_html
    assert 'Progress Student' in a_html
    assert 'Progress Guest' in a_html


def test_v0912_38csv_backup_preview_wipe_and_restore_roundtrip(app, client, db, admin_user, teacher_user, sample_subject):
    """Verify all 38 CSVs, Dry-Run Preview counts, wipe cascade, and lossless restore of Phase 2 data."""
    db.session.add(SubjectTeacher(subject_id=sample_subject.id, teacher_id=teacher_user.id, is_primary=True, show_name=True))
    sample_subject.exam_shuffle_questions = True
    sample_subject.exam_shuffle_options = True
    sample_subject.exam_question_limit = 5

    lec = Page(
        subject_id=sample_subject.id,
        title='Backup Lecture',
        content_body='<p>Content</p>',
        quiz_shuffle_questions=True,
        quiz_question_limit=2,
    )
    db.session.add(lec)
    db.session.flush()

    q = Question(
        subject_id=sample_subject.id,
        page_id=lec.id,
        question_text='Backup Q',
        option_a='1', option_b='2', option_c='3', option_d='4',
        correct_answer='A',
        lock_options=True,
        explanation_en='Backup exp EN',
        explanation_ku='ڕوونکردنەوەی KU',
    )
    db.session.add(q)

    pe = PrivateExam(
        subject_id=sample_subject.id,
        title='Backup Private',
        access_token='BAKPRIV' + secrets.token_hex(4).upper(),
        shuffle_questions=True,
        shuffle_options=True,
        question_limit=4,
    )
    pq = PrivateQuestion(
        subject_id=sample_subject.id,
        question_text='Backup Priv Q',
        option_a='A', option_b='B', option_c='C', option_d='D',
        correct_answer='B',
        lock_options=True,
        explanation_en='Priv exp EN',
    )
    db.session.add_all([pe, pq])
    db.session.flush()
    db.session.add(PrivateExamQuestion(private_exam_id=pe.id, private_question_id=pq.id))

    stu = _create_student(db, teacher_user, name_en='Backup Learner', email='bakstu@test.com', code='BAKS0001')
    res = ExamResult(subject_id=sample_subject.id, page_id=lec.id, student_record_id=stu.id, score=0, correct_count=0, total_questions=1)
    db.session.add(res)
    db.session.flush()

    db.session.add(ExamAttemptAnswer(
        exam_result_id=res.id, question_id=q.id, selected_option='B', correct_option='A', is_correct=False
    ))
    db.session.add(WeakTopicMastery(
        student_record_id=stu.id, question_id=q.id, subject_id=sample_subject.id, miss_count=2, practice_correct_streak=1, is_mastered=False
    ))
    db.session.add(LectureProgress(
        student_record_id=stu.id, page_id=lec.id, subject_id=sample_subject.id, is_completed=True, is_bookmarked=True
    ))
    db.session.commit()

    _login_staff(client, 'admin@test.com', 'admin123')
    zip_bytes = client.get('/admin/export/full_backup').data
    with zipfile.ZipFile(io.BytesIO(zip_bytes), 'r') as zf:
        names = set(zf.namelist())
        assert len(names) == 40
        assert '36_exam_attempt_answers.csv' in names
        assert '37_weak_topic_mastery.csv' in names
        assert '38_lecture_progress.csv' in names

    # Dry-run preview identifies 40-CSV (v1.0.0+) & accurate CSV counts
    prev_resp = client.post(
        '/admin/system/restore/preview',
        data={'backup_file': (io.BytesIO(zip_bytes), 'backup38.zip')},
        content_type='multipart/form-data',
    )
    assert prev_resp.status_code == 200
    prev_html = prev_resp.get_data(as_text=True)
    assert '40-CSV (v1.0.0+)' in prev_html
    assert 'Exam Attempt Answers' in prev_html
    assert 'Weak Topic Mastery' in prev_html
    assert 'Lecture Reading Progress' in prev_html

    # Wipe clean clears Phase 2 tables in InnoDB FK order without errors
    client.post('/admin/system/wipe_clean', data={'confirm_wipe': 'y'}, follow_redirects=True)
    assert ExamAttemptAnswer.query.count() == 0
    assert WeakTopicMastery.query.count() == 0
    assert LectureProgress.query.count() == 0

    client.post('/setup', data={
        'username': 'TempAdmin', 'email': 'tmp@test.com', 'password': 'tmppassword', 'confirm_password': 'tmppassword',
    })
    _login_staff(client, 'tmp@test.com', 'tmppassword')
    r_res = client.post(
        '/admin/system/restore',
        data={'backup_file': (io.BytesIO(zip_bytes), 'backup38.zip'), 'confirm_wipe': 'y'},
        content_type='multipart/form-data',
        follow_redirects=True,
    )
    assert r_res.status_code == 200

    # Verify lossless roundtrip of every Phase 2 model & column
    restored_subj = Subject.query.filter_by(slug=sample_subject.slug).first()
    assert restored_subj.exam_shuffle_questions is True
    assert restored_subj.exam_shuffle_options is True
    assert restored_subj.exam_question_limit == 5

    restored_lec = Page.query.filter_by(title='Backup Lecture').first()
    assert restored_lec.quiz_shuffle_questions is True and restored_lec.quiz_question_limit == 2

    restored_q = Question.query.filter_by(question_text='Backup Q').first()
    assert restored_q.lock_options is True
    assert restored_q.explanation_en == 'Backup exp EN'
    assert restored_q.explanation_ku == 'ڕوونکردنەوەی KU'

    restored_pe = PrivateExam.query.filter_by(title='Backup Private').first()
    assert restored_pe.shuffle_questions is True and restored_pe.shuffle_options is True and restored_pe.question_limit == 4

    restored_pq = PrivateQuestion.query.filter_by(question_text='Backup Priv Q').first()
    assert restored_pq.lock_options is True and restored_pq.explanation_en == 'Priv exp EN'

    assert ExamAttemptAnswer.query.filter_by(question_id=restored_q.id, selected_option='B', correct_option='A', is_correct=False).count() == 1
    assert WeakTopicMastery.query.filter_by(question_id=restored_q.id, miss_count=2, practice_correct_streak=1, is_mastered=False).count() == 1
    assert LectureProgress.query.filter_by(page_id=restored_lec.id, is_completed=True, is_bookmarked=True).count() == 1
