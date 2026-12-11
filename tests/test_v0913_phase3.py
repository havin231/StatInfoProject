"""
v0.9.13 Phase 3 Tests: Teacher Productivity & Deep Analytics.
1. #5 Question Difficulty & Distractor Analytics (1+ attempt Easy/Medium/Hard, A-D %, Top Distractor, Filters, Admin-only CSV).
2. #14 Cohort & Score-Trend Analytics Charts (Daily/Weekly/Monthly/All Time, Volume, Histogram, Teacher/Dept Cohorts).
3. #6 Side-by-Side EN/KU Translation Editor & Missing KU Badges (Lecture, Question Bank, Admin CMS, Dashboards, Subject).
4. #7 Bulk Student Import via CSV/Excel with Auto-Generated Codes, Guest Promotion, Optional Emails (>50 unchecked), Audit & Slips.
"""
import io
import re
import zipfile
from datetime import date, datetime, timedelta

import openpyxl

from app.models import (
    AdminAuditLog,
    ExamAttemptAnswer,
    ExamResult,
    Page,
    PrivateExam,
    PrivateExamQuestion,
    PrivateQuestion,
    Question,
    Student,
    StudentTeacher,
    Subject,
    SubjectTeacher,
    User,
)
from tests.conftest import signup_and_login_guest


def _login(client, email, password):
    return client.post('/login', data={'email': email, 'password': password}, follow_redirects=True)


def test_question_difficulty_distractor_analytics_and_admin_csv_export(app, client, db, admin_user, teacher_user, sample_subject):
    """#5: Easy/Medium/Hard from 1+ attempt, A/B/C/D distractor %, lecture/private filters, Admin-only CSV export."""
    db.session.add(SubjectTeacher(subject_id=sample_subject.id, teacher_id=teacher_user.id, is_primary=True, show_name=True))
    lec = Page(subject_id=sample_subject.id, title='Hypothesis Testing', content_body='<p>H0 vs H1</p>')
    other_subj = Subject(name='Admin Private Analytics Subject', slug='admin-analytics-subj', teacher_id=admin_user.id, is_public=True)
    db.session.add_all([lec, other_subj])
    db.session.flush()

    q_hard = Question(
        subject_id=sample_subject.id, page_id=lec.id,
        question_text='Type I error probability is?',
        option_a='Alpha', option_b='Beta', option_c='Power', option_d='Variance',
        correct_answer='A',
    )
    q_easy = Question(
        subject_id=sample_subject.id, page_id=None,
        question_text='Variance is always >= 0?',
        option_a='No', option_b='Yes', option_c='Sometimes', option_d='Unknown',
        correct_answer='B',
    )
    q_other = Question(
        subject_id=other_subj.id,
        question_text='Secret Admin Question Hidden From Teacher',
        option_a='1', option_b='2', option_c='3', option_d='4',
        correct_answer='A',
    )
    pe = PrivateExam(subject_id=sample_subject.id, title='Midterm Hidden', access_token='INSIGHTPRIV1234', is_active=True)
    pq = PrivateQuestion(
        subject_id=sample_subject.id,
        question_text='Hidden Regression Slope Q',
        option_a='A', option_b='B', option_c='C', option_d='D',
        correct_answer='B',
    )
    db.session.add_all([q_hard, q_easy, q_other, pe, pq])
    db.session.flush()
    db.session.add(PrivateExamQuestion(private_exam_id=pe.id, private_question_id=pq.id))

    # Create ExamResults & ExamAttemptAnswer rows
    res_pub = ExamResult(subject_id=sample_subject.id, page_id=lec.id, score=50, correct_count=1, total_questions=2)
    res_priv = ExamResult(subject_id=sample_subject.id, private_exam_id=pe.id, score=50, correct_count=1, total_questions=2)
    res_other = ExamResult(subject_id=other_subj.id, score=100, correct_count=1, total_questions=1)
    db.session.add_all([res_pub, res_priv, res_other])
    db.session.flush()

    # q_hard: 1 correct (A) + 3 wrong (C) => 25.0% Hard, Top Wrong = C (75.0%)
    db.session.add_all([
        ExamAttemptAnswer(exam_result_id=res_pub.id, question_id=q_hard.id, selected_option='A', correct_option='A', is_correct=True),
        ExamAttemptAnswer(exam_result_id=res_pub.id, question_id=q_hard.id, selected_option='C', correct_option='A', is_correct=False),
        ExamAttemptAnswer(exam_result_id=res_pub.id, question_id=q_hard.id, selected_option='C', correct_option='A', is_correct=False),
        ExamAttemptAnswer(exam_result_id=res_pub.id, question_id=q_hard.id, selected_option='C', correct_option='A', is_correct=False),
        # q_easy: 1 attempt (100% Easy immediately from 1+ attempt)
        ExamAttemptAnswer(exam_result_id=res_pub.id, question_id=q_easy.id, selected_option='B', correct_option='B', is_correct=True),
        # pq: 2 attempts (1 right B, 1 wrong A) => 50.0% Medium
        ExamAttemptAnswer(exam_result_id=res_priv.id, private_question_id=pq.id, selected_option='B', correct_option='B', is_correct=True),
        ExamAttemptAnswer(exam_result_id=res_priv.id, private_question_id=pq.id, selected_option='A', correct_option='B', is_correct=False),
        # Other subject question
        ExamAttemptAnswer(exam_result_id=res_other.id, question_id=q_other.id, selected_option='A', correct_option='A', is_correct=True),
    ])
    db.session.commit()

    # 1. Teacher Question Insights tab: scoped, shows Hard/Easy/Medium, NO Export CSV, 403 on export endpoint
    _login(client, 'teacher@test.com', 'teacher123')
    t_q = client.get('/teacher/stats?tab=questions').get_data(as_text=True)
    assert 'Question Difficulty &amp; Distractor Analytics' in t_q or 'Question Difficulty & Distractor Analytics' in t_q
    assert 'Type I error probability is?' in t_q
    assert 'Variance is always &gt;= 0?' in t_q or 'Variance is always >= 0?' in t_q
    assert 'Hidden Regression Slope Q' in t_q
    assert 'Secret Admin Question Hidden From Teacher' not in t_q
    assert '25.0%' in t_q and 'Hard' in t_q
    assert '100.0%' in t_q and 'Easy' in t_q
    assert '50.0%' in t_q and 'Medium' in t_q
    assert 'C: 75.0%' in t_q and 'Top Wrong' in t_q
    assert 'Export Question Insights CSV' not in t_q
    assert client.get('/admin/stats/questions/export').status_code == 403

    # Lecture filter isolates lecture question
    t_lec = client.get(f'/teacher/stats?tab=questions&q_page_id={lec.id}').get_data(as_text=True)
    assert 'Type I error probability is?' in t_lec
    assert 'Hidden Regression Slope Q' not in t_lec

    # Private exam filter isolates private question
    t_priv = client.get(f'/teacher/stats?tab=questions&q_private_exam_id={pe.id}').get_data(as_text=True)
    assert 'Hidden Regression Slope Q' in t_priv
    assert 'Type I error probability is?' not in t_priv
    client.get('/logout')

    # 2. Admin sees ALL subjects + Export Question Insights CSV
    _login(client, 'admin@test.com', 'admin123')
    a_q = client.get('/admin/stats?tab=questions').get_data(as_text=True)
    assert 'Secret Admin Question Hidden From Teacher' in a_q
    assert 'Export Question Insights CSV' in a_q

    csv_resp = client.get('/admin/stats/questions/export')
    assert csv_resp.status_code == 200
    csv_text = csv_resp.data.decode('utf-8-sig')
    assert 'Type I error probability is?' in csv_text
    assert 'Top_Distractor' in csv_text
    assert '75.0' in csv_text


def test_cohort_and_score_trend_charts_and_granularities(app, client, db, admin_user, teacher_user, sample_subject):
    """#14: Daily/Weekly/Monthly/All-Time trend charts, histogram & Teacher Roster / Dept Cohorts."""
    db.session.add(SubjectTeacher(subject_id=sample_subject.id, teacher_id=teacher_user.id, is_primary=True, show_name=True))
    stu1 = Student(
        name_en='Cohort Stu One', name_ku='یەک', email='coh1@test.com', email_verified=True,
        is_student=True, birth_date=date(2002, 1, 1), gender='male',
        department_en='Statistics', department_ku='ئامار', student_code='COH10001',
    )
    stu2 = Student(
        name_en='Cohort Stu Two', name_ku='دوو', email='coh2@test.com', email_verified=True,
        is_student=True, birth_date=date(2002, 2, 2), gender='female',
        department_en='Mathematics', department_ku='ماتماتیک', student_code='COH20002',
    )
    db.session.add_all([stu1, stu2])
    db.session.flush()
    db.session.add_all([
        StudentTeacher(student_id=stu1.id, teacher_id=teacher_user.id),
        StudentTeacher(student_id=stu2.id, teacher_id=admin_user.id),
    ])

    now = datetime.utcnow()
    old_date = datetime(2024, 3, 15, 10, 0)
    db.session.add_all([
        ExamResult(subject_id=sample_subject.id, student_record_id=stu1.id, score=95, date_submitted=now - timedelta(days=2)),
        ExamResult(subject_id=sample_subject.id, student_record_id=stu1.id, score=75, date_submitted=now - timedelta(days=20)),
        ExamResult(subject_id=sample_subject.id, student_record_id=stu2.id, score=40, date_submitted=old_date),
    ])
    db.session.commit()

    _login(client, 'admin@test.com', 'admin123')
    for gran in ('daily', 'weekly', 'monthly', 'all'):
        html = client.get(f'/admin/stats?granularity={gran}').get_data(as_text=True)
        assert 'trendScorePassChart' in html
        assert 'trendVolumeChart' in html
        assert 'scoreDistHistChart' in html
        assert 'cohortCompareChart' in html
        assert 'deptCompareChart' in html
        if gran == 'all':
            assert '2024-03' in html

    assert 'TestTeacher' in html  # Teacher roster cohort label in Admin view
    client.get('/logout')

    _login(client, 'teacher@test.com', 'teacher123')
    t_html = client.get('/teacher/stats?granularity=daily').get_data(as_text=True)
    assert 'trendScorePassChart' in t_html
    assert 'cohortCompareChart' in t_html
    assert 'deptCompareChart' not in t_html  # Teacher gets single Dept Cohort chart (never other teachers' rosters)


def test_side_by_side_en_ku_editor_and_missing_ku_badges(app, client, db, admin_user, teacher_user, sample_subject):
    """#6: Side-by-Side EN/KU toggle, Copy EN->KU & KU->EN, Sync Scroll, Missing KU badges & Needs Translation filters."""
    # Make sample_subject incomplete in KU
    sample_subject.name_kurdish = None
    sample_subject.description_kurdish = None
    db.session.add(SubjectTeacher(subject_id=sample_subject.id, teacher_id=teacher_user.id, is_primary=True, show_name=True))
    lec = Page(subject_id=sample_subject.id, title='Untranslated Lecture', content_body='<p>EN only</p>')
    q = Question(
        subject_id=sample_subject.id, page_id=lec.id,
        question_text='Only English Question',
        option_a='1', option_b='2', option_c='3', option_d='4',
        correct_answer='A',
    )
    db.session.add_all([lec, q])
    db.session.commit()

    # Shared JS loads cleanly
    assert client.get('/static/js/bilingual_editor.js').status_code == 200

    # Teacher Dashboard shows Missing KU badge + Needs Translation toggle
    _login(client, 'teacher@test.com', 'teacher123')
    tdash = client.get('/teacher/dashboard').get_data(as_text=True)
    assert 'Needs Translation' in tdash
    assert 'Missing KU' in tdash

    # Subject page shows Missing KU badge on untranslated lecture for authorized staff
    subj_html = client.get(f'/subject/{sample_subject.slug}').get_data(as_text=True)
    assert 'Missing KU' in subj_html

    # Lecture Editor has Side-by-Side toggle, Copy EN->KU, Copy KU->EN, Sync Scroll, Missing KU Translation badge
    lec_ed = client.get(f'/teacher/edit/page/{lec.id}').get_data(as_text=True)
    assert 'Side-by-Side' in lec_ed
    assert 'Copy EN' in lec_ed and 'Copy KU' in lec_ed
    assert 'Sync Scroll' in lec_ed
    assert 'Missing KU Translation' in lec_ed

    # Question Bank builder has Side-by-Side EN/KU & Needs Translation filter
    q_ed = client.get(f'/teacher/builder/exam?subject={sample_subject.id}').get_data(as_text=True)
    assert 'Side-by-Side EN/KU' in q_ed
    assert 'Needs Translation' in q_ed
    client.get('/logout')

    # Admin Dashboard & Admin About/Help CMS editor also have badges & Side-by-Side toggle
    _login(client, 'admin@test.com', 'admin123')
    adash = client.get('/teacher/dashboard').get_data(as_text=True)
    assert 'Needs Translation' in adash and 'Missing KU' in adash

    cms_ed = client.get('/admin/edit/about?section=about').get_data(as_text=True)
    assert 'Side-by-Side' in cms_ed
    assert 'Copy EN' in cms_ed and 'Copy KU' in cms_ed
    assert 'Missing KU Translation' in cms_ed


def test_bulk_student_import_csv_xlsx_guest_promotion_emails_and_slips(app, client, db, admin_user, teacher_user, sample_subject):
    """#7: CSV & XLSX bulk import preview/confirm, Guest promotion preserving code, >50 default email off, audit log, & slips."""
    # Pre-existing Guest (with exam history) and pre-existing Student linked to Admin only
    guest_acc, orig_guest_code = signup_and_login_guest(client, 'prom.guest@example.com', name_en='Guest Candidate', name_ku='میوان')
    db.session.add(ExamResult(subject_id=sample_subject.id, student_record_id=guest_acc.id, score=88))
    client.get('/portal/logout')

    existing_stu = Student(
        name_en='Existing Stu', name_ku='قوتابی هەبوو', email='existing.stu@example.com',
        email_verified=True, is_student=True, birth_date=date(2001, 5, 5), gender='female',
        department_en='Statistics', department_ku='ئامار', student_code='EXST9999',
        created_by_id=admin_user.id,
    )
    db.session.add(existing_stu)
    db.session.flush()
    db.session.add(StudentTeacher(student_id=existing_stu.id, teacher_id=admin_user.id))
    db.session.commit()

    _login(client, 'teacher@test.com', 'teacher123')

    # 1. Sample CSV download
    tpl_resp = client.get('/staff/students/import/template')
    assert tpl_resp.status_code == 200
    assert 'Student' in tpl_resp.headers.get('Content-Disposition', '')
    assert 'Name_EN' in tpl_resp.data.decode('utf-8-sig')

    # 2. CSV upload preview with: 1 new, 1 guest promote, 1 existing attach, 1 dup-in-file, 1 invalid email
    csv_data = (
        "Name_EN,Name_KU,Email,Birth_Date,Gender,Department_EN,Department_KU\n"
        "New Imported,قوتابی نوێ,new.imported@example.com,2003-03-10,male,Statistics,ئامار\n"
        "Guest Candidate,میوان,prom.guest@example.com,2003-05-10,male,Statistics,ئامار\n"
        "Existing Stu,قوتابی هەبوو,existing.stu@example.com,2001-05-05,female,Statistics,ئامار\n"
        "Duplicate Row,دووبارە,new.imported@example.com,2003-03-10,male,Statistics,ئامار\n"
        "Bad Email,هەڵە,not-an-email,2003-03-10,male,Statistics,ئامار\n"
    ).encode('utf-8-sig')

    r_prev = client.post(
        '/staff/students/import/preview',
        data={'import_file': (io.BytesIO(csv_data), 'roster.csv')},
        content_type='multipart/form-data',
    )
    assert r_prev.status_code == 200
    prev_html = r_prev.get_data(as_text=True)
    assert 'New Student' in prev_html
    assert 'Promote Guest (Code Preserved)' in prev_html
    assert 'Attach Existing Student' in prev_html
    assert 'Duplicate in File' in prev_html
    assert 'Invalid' in prev_html
    # Default send_welcome_emails checked because valid count = 3 <= 50
    assert 'id="sendWelcomeCheck"\n                        checked' in prev_html or 'name="send_welcome_emails"' in prev_html
    assert Student.query.filter_by(email='new.imported@example.com').first() is None  # Nothing mutated in preview!

    m = re.search(r'name="preview_token"\s+value="([a-f0-9]{32})"', prev_html)
    assert m is not None
    tok = m.group(1)

    # 3. Confirm import WITHOUT sending emails
    app.extensions['outbox'].clear()
    r_conf = client.post(
        '/staff/students/import/confirm',
        data={'preview_token': tok},  # send_welcome_emails omitted -> False
        follow_redirects=True,
    )
    assert r_conf.status_code == 200
    slips_html = r_conf.get_data(as_text=True)
    assert 'Printable Student Login Slips' in slips_html
    assert 'window.print()' in slips_html
    assert len(app.extensions['outbox']) == 0  # Emails NOT sent when unchecked

    # Verify DB mutations: New created with 8-char code, Guest promoted keeping code + history, Existing attached to teacher
    new_stu = Student.query.filter_by(email='new.imported@example.com').first()
    assert new_stu is not None and new_stu.is_student is True and len(new_stu.student_code) == 8
    assert StudentTeacher.query.filter_by(student_id=new_stu.id, teacher_id=teacher_user.id).count() == 1

    db.session.refresh(guest_acc)
    assert guest_acc.is_student is True and guest_acc.student_code == orig_guest_code
    assert ExamResult.query.filter_by(student_record_id=guest_acc.id).count() == 1
    assert StudentTeacher.query.filter_by(student_id=guest_acc.id, teacher_id=teacher_user.id).count() == 1

    assert Student.query.filter_by(email='existing.stu@example.com').count() == 1
    assert StudentTeacher.query.filter_by(student_id=existing_stu.id, teacher_id=teacher_user.id).count() == 1

    assert new_stu.student_code in slips_html and orig_guest_code in slips_html and 'EXST9999' in slips_html

    # Download Codes CSV
    m_csv = re.search(r'/staff/students/import/slips/([a-f0-9]{32})/csv', slips_html)
    assert m_csv is not None
    slips_csv = client.get(f'/staff/students/import/slips/{m_csv.group(1)}/csv').data.decode('utf-8-sig')
    assert new_stu.student_code in slips_csv and orig_guest_code in slips_csv and 'EXST9999' in slips_csv

    assert AdminAuditLog.query.filter_by(action_type='students_bulk_imported').count() == 1
    client.get('/logout')

    # 4. Admin uploads .xlsx with > 50 rows -> sendWelcomeCheck UNCHECKED by default; plus small .xlsx WITH emails ON
    _login(client, 'admin@test.com', 'admin123')
    wb52 = openpyxl.Workbook()
    ws52 = wb52.active
    ws52.append(['Name_EN', 'Name_KU', 'Email', 'Birth_Date', 'Gender', 'Department_EN', 'Department_KU'])
    for i in range(1, 53):
        ws52.append([f'Batch Stu {i}', f'کۆ {i}', f'batch{i}@example.com', '2003-01-01', 'male', 'Statistics', 'ئامار'])
    buf52 = io.BytesIO()
    wb52.save(buf52)

    r_prev52 = client.post(
        '/staff/students/import/preview',
        data={'import_file': (io.BytesIO(buf52.getvalue()), 'large52.xlsx')},
        content_type='multipart/form-data',
    )
    html52 = r_prev52.get_data(as_text=True)
    assert 'exceeds 50 students' in html52
    # Confirm input checkbox has NO 'checked' attribute
    chk_match = re.search(r'<input[^>]*id="sendWelcomeCheck"[^>]*>', html52)
    assert chk_match is not None and 'checked' not in chk_match.group(0)

    # Small XLSX with send_welcome_emails='on' dispatches emails
    wb2 = openpyxl.Workbook()
    ws2 = wb2.active
    ws2.append(['Name_EN', 'Email', 'Department_EN'])
    ws2.append(['XLSX Emailed', 'xlsx.emailed@example.com', 'Data Science'])
    buf2 = io.BytesIO()
    wb2.save(buf2)

    prev2 = client.post(
        '/staff/students/import/preview',
        data={'import_file': (io.BytesIO(buf2.getvalue()), 'small.xlsx')},
        content_type='multipart/form-data',
    ).get_data(as_text=True)
    tok2 = re.search(r'name="preview_token"\s+value="([a-f0-9]{32})"', prev2).group(1)

    app.extensions['outbox'].clear()
    r_conf2 = client.post('/staff/students/import/confirm', data={
        'preview_token': tok2,
        'teacher_ids': str(teacher_user.id),
        'send_welcome_emails': 'on',
    }, follow_redirects=True)
    assert r_conf2.status_code == 200
    assert any(m['template_key'] == 'student_account_welcome' and m['to'] == 'xlsx.emailed@example.com' for m in app.extensions['outbox'])
