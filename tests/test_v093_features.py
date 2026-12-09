"""
Verification suite for StatInfoPRO v0.9.3 features:
1. Real email validation (syntax, disposable domain blocking) and 6-digit OTP enforcement + brute-force lockout.
2. Duplicate Guest email rejection without 8-char code, 1-click Resend My Code, and unified 8-char Guest Code
   auto-generation & cross-feature reuse (Comments <-> Feedback <-> Public Exams/Quizzes, blocked on PrivateExams).
3. Teacher signup real-email OTP, approval/rejection emails, staff welcome email, staff email change OTP, and /teacher/verify_email.
4. Admin Automated Emails Center (/admin/emails): sender settings, API key preservation, bilingual EN/KU templates & RTL HTML,
   test email & log clearing, and Brevo HTTP API request payload verification.
5. 26-CSV Full Backup & Zero-Loss Restore preserving GuestAccount, EmailSettings, EmailTemplate, and EmailLog.
"""
import io
import json
import zipfile
from datetime import date

from app.email_service import get_email_settings
from app.models import (
    AdminNotification, EmailLog, EmailSettings, EmailTemplate,
    EmailVerification, ExamResult, GuestAccount, PageComment,
    PrivateExam, PrivateExamQuestion, PrivateQuestion, Student,
    TeacherRequest, User
)
from tests.conftest import verify_otp_for_email


def _login(client, email, password):
    return client.post('/login', data={'email': email, 'password': password}, follow_redirects=True)


def test_real_email_validation_and_otp_enforcement(app, client, db, sample_subject, sample_page, sample_questions):
    """Invalid/disposable emails and missing/incorrect/locked-out OTPs are rejected across Guest and Teacher Apply flows."""
    # 1. Disposable and invalid emails rejected on /api/email/send-otp (400)
    for bad_email in ('not-an-email', 'spammer@mailinator.com', 'throwaway@yopmail.com'):
        r_bad = client.post('/api/email/send-otp', json={'email': bad_email, 'purpose': 'guest'})
        assert r_bad.status_code == 400
        assert r_bad.get_json()['status'] == 'error'

    # 2. Disposable emails rejected on Comment, Feedback, Public Exam, and Teacher Apply
    client.post(f'/subject/{sample_subject.slug}/page/{sample_page.id}/comment', data={
        'guest_mode': 'details',
        'author_name': 'Spammer',
        'author_email': 'spam@mailinator.com',
        'author_birth_date': '2001-01-01',
        'comment_text': 'Spam comment',
    }, follow_redirects=True)
    assert PageComment.query.filter_by(author_name='Spammer').count() == 0

    client.post('/feedback', data={
        'next_url': '/',
        'feedback_text': 'Spam feedback',
        'guest_mode': 'details',
        'author_name': 'SpammerFB',
        'author_email': 'spam@temp-mail.org',
        'author_birth_date': '2001-01-01',
    }, follow_redirects=True)
    assert AdminNotification.query.filter(AdminNotification.message.contains('Spam feedback')).count() == 0

    client.post(f'/subject/{sample_subject.slug}/exam/submit', data={
        'taker_mode': 'guest',
        'taker_name': 'SpamExam',
        'taker_email': 'spam@guerrillamail.com',
        'taker_birth_date': '2001-01-01',
        'taker_gender': 'male',
        f'q_{sample_questions[0].id}': 'A',
    }, follow_redirects=True)
    assert ExamResult.query.count() == 0

    client.post('/teacher/apply', data={
        'name_en': 'Fake Teacher',
        'name_ku': 'مامۆستای ساختە',
        'email': 'fake@mailinator.com',
        'password': 'password123',
        'confirm_password': 'password123',
        'gender': 'male',
        'birth_date': '1990-01-01',
        'reason': 'Applying with a disposable address that should fail.',
    }, follow_redirects=True)
    assert TeacherRequest.query.count() == 0

    # 3. Real email requested -> missing/wrong OTP rejected, and 5 wrong attempts lock out OTP
    real_email = 'leyla.student@example.com'
    otp = verify_otp_for_email(app, client, real_email, purpose='guest')

    # Missing OTP on comment fails
    client.post(f'/subject/{sample_subject.slug}/page/{sample_page.id}/comment', data={
        'guest_mode': 'details',
        'author_name': 'Leyla',
        'author_email': real_email,
        'author_birth_date': '2003-05-05',
        'comment_text': 'Missing OTP should fail',
    }, follow_redirects=True)
    assert PageComment.query.count() == 0

    # 5 incorrect attempts lock out the OTP record
    wrong_otp = '000000' if otp != '000000' else '999999'
    for _i in range(5):
        client.post('/feedback', data={
            'next_url': '/',
            'feedback_text': 'Wrong OTP attempt',
            'guest_mode': 'details',
            'author_name': 'Leyla',
            'author_email': real_email,
            'email_otp': wrong_otp,
            'author_birth_date': '2003-05-05',
        })
    ev_locked = EmailVerification.query.filter_by(email=real_email, purpose='guest').order_by(EmailVerification.id.desc()).first()
    assert ev_locked is not None and ev_locked.attempts >= 5 and ev_locked.is_used is True

    # Even the previously valid OTP now fails because record was locked out
    r_after_lock = client.post(f'/subject/{sample_subject.slug}/page/{sample_page.id}/comment', data={
        'guest_mode': 'details',
        'author_name': 'Leyla',
        'author_email': real_email,
        'email_otp': otp,
        'author_birth_date': '2003-05-05',
        'comment_text': 'Should fail after lockout',
    }, follow_redirects=True)
    assert PageComment.query.count() == 0
    assert b'No active verification code' in r_after_lock.data


def test_duplicate_guest_email_rejected_and_unified_code_cross_use(
    app, client, db, teacher_user, sample_subject, sample_page, sample_questions
):
    """
    First verified Guest gets one unified 8-char code emailed; retrying that email without code is rejected across
    Comments/Feedback/Exams; /api/guest/resend-code resends it; unified code works across all public features
    and stays blocked from PrivateExams and student_only exams.
    """
    quiz_q = Question(
        question_text='Lesson Quiz Q1', option_a='10', option_b='20', option_c='30', option_d='40',
        correct_answer='A', subject_id=sample_subject.id, page_id=sample_page.id
    )
    pe = PrivateExam(
        subject_id=sample_subject.id, title='Hidden Exam', access_token='HIDDEN93TOKEN123',
        created_by_id=teacher_user.id
    )
    pq = PrivateQuestion(
        subject_id=sample_subject.id, question_text='Private Q1', option_a='A', option_b='B',
        option_c='C', option_d='D', correct_answer='A'
    )
    db.session.add_all([quiz_q, pe, pq])
    db.session.flush()
    db.session.add(PrivateExamQuestion(private_exam_id=pe.id, private_question_id=pq.id))
    db.session.commit()

    guest_email = 'arina.guest@example.com'
    otp = verify_otp_for_email(app, client, guest_email, purpose='guest')

    # 1. First verified comment auto-creates unified GuestAccount and emails 'guest_unified_code'
    r_c1 = client.post(f'/subject/{sample_subject.slug}/page/{sample_page.id}/comment', data={
        'guest_mode': 'details',
        'author_name': 'Arina',
        'author_email': guest_email,
        'email_otp': otp,
        'author_birth_date': '2002-07-12',
        'personality_info': 'Likes statistics',
        'comment_text': 'Hello from Arina!',
    }, follow_redirects=True)
    assert r_c1.status_code == 200
    ga = GuestAccount.query.filter_by(email=guest_email).first()
    assert ga is not None and len(ga.guest_code) == 8 and ga.email_verified is True

    outbox = app.extensions.get('outbox', [])
    welcome_mails = [m for m in outbox if m['template_key'] == 'guest_unified_code' and m['to'] == guest_email]
    assert len(welcome_mails) == 1
    assert ga.guest_code in welcome_mails[0]['text_body']
    assert EmailLog.query.filter_by(template_key='guest_unified_code', recipient_email=guest_email).count() == 1

    # Fresh anonymous client (without session cache) tests duplicate email enforcement
    anon_client = app.test_client()
    r_dup_otp = anon_client.post('/api/email/send-otp', json={'email': guest_email, 'purpose': 'guest'})
    assert r_dup_otp.status_code == 409
    assert r_dup_otp.get_json()['status'] == 'already_used'

    r_dup_comment = anon_client.post(f'/subject/{sample_subject.slug}/page/{sample_page.id}/comment', data={
        'guest_mode': 'details',
        'author_name': 'Arina Clone',
        'author_email': guest_email,
        'email_otp': '123456',
        'author_birth_date': '2002-07-12',
        'comment_text': 'Duplicate email comment',
    }, follow_redirects=True)
    assert b'used before' in r_dup_comment.data
    assert PageComment.query.filter_by(comment_text='Duplicate email comment').count() == 0

    r_dup_fb = anon_client.post('/feedback', data={
        'next_url': '/',
        'feedback_text': 'Duplicate email feedback',
        'guest_mode': 'details',
        'author_name': 'Arina Clone',
        'author_email': guest_email,
        'email_otp': '123456',
        'author_birth_date': '2002-07-12',
    }, follow_redirects=True)
    assert b'used before' in r_dup_fb.data
    assert AdminNotification.query.filter(AdminNotification.message.contains('Duplicate email feedback')).count() == 0

    r_dup_exam = anon_client.post(f'/subject/{sample_subject.slug}/exam/submit', data={
        'taker_mode': 'guest',
        'taker_name': 'Arina Clone',
        'taker_email': guest_email,
        'email_otp': '123456',
        'taker_birth_date': '2002-07-12',
        'taker_gender': 'female',
        f'q_{sample_questions[0].id}': 'A',
    }, follow_redirects=True)
    assert b'used before' in r_dup_exam.data
    assert ExamResult.query.count() == 0

    # 2. /api/guest/resend-code emails 'guest_code_resend' with the exact saved code
    r_resend = anon_client.post('/api/guest/resend-code', json={'email': guest_email})
    assert r_resend.status_code == 200
    assert r_resend.get_json()['status'] == 'sent'
    resend_mails = [m for m in app.extensions['outbox'] if m['template_key'] == 'guest_code_resend' and m['to'] == guest_email]
    assert len(resend_mails) == 1
    assert ga.guest_code in resend_mails[0]['text_body']

    # 3. Single unified 8-char code works seamlessly across Comment -> Feedback -> Public Exam -> Lecture Quiz
    r_fb_ok = anon_client.post('/feedback', data={
        'next_url': '/',
        'source_page': '/about',
        'feedback_text': 'Unified code feedback works!',
        'guest_mode': 'code',
        'comment_guest_code': ga.guest_code,
    }, follow_redirects=True)
    assert r_fb_ok.status_code == 200
    assert AdminNotification.query.filter(AdminNotification.message.contains('Unified code feedback works!')).count() == 1

    r_exam_ok = anon_client.post(f'/subject/{sample_subject.slug}/exam/submit', data={
        'taker_mode': 'guest_code',
        'exam_guest_code': ga.guest_code,
        f'q_{sample_questions[0].id}': 'A',
        f'q_{sample_questions[1].id}': 'A',
        f'q_{sample_questions[2].id}': 'A',
        f'q_{quiz_q.id}': 'A',
    }, follow_redirects=True)
    assert b'Examination Submitted. Score: 4/4 (100%)' in r_exam_ok.data
    er_pub = ExamResult.query.filter_by(subject_id=sample_subject.id, page_id=None, guest_account_id=ga.id).first()
    assert er_pub is not None and er_pub.taker_email == guest_email

    r_quiz_ok = anon_client.post(f'/subject/{sample_subject.slug}/exam/submit', data={
        'page_id': str(sample_page.id),
        'taker_mode': 'guest_code',
        'exam_guest_code': ga.guest_code,
        f'q_{quiz_q.id}': 'A',
    }, follow_redirects=True)
    assert b'Examination Submitted. Score: 1/1 (100%)' in r_quiz_ok.data
    assert ExamResult.query.filter_by(page_id=sample_page.id, guest_account_id=ga.id).count() == 1

    # 4. Unified Guest code MUST remain blocked from PrivateExam and exam_student_only exams
    assert Student.query.count() == 0
    r_priv_deny = anon_client.post(f'/exam/link/{pe.access_token}/unlock', data={'student_code': ga.guest_code}, follow_redirects=True)
    assert b'Invalid or unauthorized Student Code' in r_priv_deny.data

    sample_subject.exam_student_only = True
    db.session.commit()
    r_stud_only_deny = anon_client.post(f'/subject/{sample_subject.slug}/exam/submit', data={
        'taker_mode': 'guest_code',
        'exam_guest_code': ga.guest_code,
        f'q_{sample_questions[0].id}': 'A',
    }, follow_redirects=True)
    assert b'Invalid or missing Student Code' in r_stud_only_deny.data


from app.models import Question  # noqa: E402


def test_teacher_signup_otp_and_staff_email_lifecycle_emails(app, client, db, admin_user, teacher_user):
    """Existing staff stay verified; teacher applications require OTP and email on approve/reject; staff welcome + email changes work."""
    # Existing staff default to email_verified=True
    assert admin_user.email_verified is True
    assert teacher_user.email_verified is True

    # 1. /teacher/apply rejects missing OTP, accepts verified OTP
    r_no_otp = client.post('/teacher/apply', data={
        'name_en': 'Karwan Applicant',
        'name_ku': 'کاروان',
        'email': 'karwan.apply@example.com',
        'password': 'password123',
        'confirm_password': 'password123',
        'gender': 'male',
        'birth_date': '1991-03-14',
        'bio': 'Stat instructor',
        'reason': 'I teach probability and inference at university level.',
    }, follow_redirects=True)
    assert TeacherRequest.query.filter_by(email='karwan.apply@example.com').count() == 0
    assert b'Send 6-Digit Code' in r_no_otp.data

    otp1 = verify_otp_for_email(app, client, 'karwan.apply@example.com', purpose='teacher_apply')
    r_ok1 = client.post('/teacher/apply', data={
        'name_en': 'Karwan Applicant',
        'name_ku': 'کاروان',
        'email': 'karwan.apply@example.com',
        'email_otp': otp1,
        'password': 'password123',
        'confirm_password': 'password123',
        'gender': 'male',
        'birth_date': '1991-03-14',
        'bio': 'Stat instructor',
        'reason': 'I teach probability and inference at university level.',
    }, follow_redirects=True)
    assert r_ok1.status_code == 200
    req_approve = TeacherRequest.query.filter_by(email='karwan.apply@example.com').first()
    assert req_approve is not None and req_approve.status == 'pending'

    # Second applicant for rejection test
    client2 = app.test_client()
    otp2 = verify_otp_for_email(app, client2, 'rejected.apply@example.com', purpose='teacher_apply')
    client2.post('/teacher/apply', data={
        'name_en': 'Rejected Applicant',
        'name_ku': 'داواکار',
        'email': 'rejected.apply@example.com',
        'email_otp': otp2,
        'password': 'password123',
        'confirm_password': 'password123',
        'gender': 'female',
        'birth_date': '1993-08-20',
        'reason': 'Testing the rejection automated email notification flow.',
    }, follow_redirects=True)
    req_reject = TeacherRequest.query.filter_by(email='rejected.apply@example.com').first()
    assert req_reject is not None

    # Admin approves req1 and rejects req2 -> triggers 'teacher_request_approved' & 'teacher_request_rejected'
    _login(client, 'admin@test.com', 'admin123')
    client.post(f'/admin/teacher-requests/{req_approve.id}/approve', data={'admin_note': 'Welcome aboard!'}, follow_redirects=True)
    created_t = User.query.filter_by(email='karwan.apply@example.com').first()
    assert created_t is not None and created_t.email_verified is True

    client.post(f'/admin/teacher-requests/{req_reject.id}/reject', data={'admin_note': 'Need more experience.'}, follow_redirects=True)
    outbox = app.extensions['outbox']
    assert any(m['template_key'] == 'teacher_request_approved' and m['to'] == 'karwan.apply@example.com' for m in outbox)
    assert any(m['template_key'] == 'teacher_request_rejected' and m['to'] == 'rejected.apply@example.com' for m in outbox)

    # 2. Admin /admin/add_teacher sends 'staff_account_welcome'
    client.post('/admin/add_teacher', data={
        'username': 'DirectStaff',
        'username_kurdish': 'ستافی نوێ',
        'email': 'direct.staff@example.com',
        'password': 'password123',
        'gender': 'female',
        'birth_date': '1989-11-02',
        'bio': 'Direct add',
    }, follow_redirects=True)
    direct_u = User.query.filter_by(email='direct.staff@example.com').first()
    assert direct_u is not None and direct_u.email_verified is False
    assert any(m['template_key'] == 'staff_account_welcome' and m['to'] == 'direct.staff@example.com' for m in app.extensions['outbox'])
    client.get('/logout')

    # 3. DirectStaff verifies their unverified email via POST /teacher/verify_email
    _login(client, 'direct.staff@example.com', 'password123')
    otp_verify = verify_otp_for_email(app, client, 'direct.staff@example.com', purpose='staff_email')
    r_v = client.post('/teacher/verify_email', data={'email_otp': otp_verify}, follow_redirects=True)
    assert r_v.status_code == 200
    db.session.refresh(direct_u)
    assert direct_u.email_verified is True

    # 4. Teacher updating profile without changing email succeeds without OTP; changing email requires staff_email OTP
    client.post('/teacher/profile/update', data={
        'username': 'DirectStaff',
        'username_kurdish': 'ستافی نوێ',
        'email': 'direct.staff@example.com',
        'bio': 'Updated bio without OTP',
        'profile_public': 'y',
        'profile_show_name': 'y',
    }, follow_redirects=True)
    db.session.refresh(direct_u)
    assert direct_u.bio == 'Updated bio without OTP'

    # Attempting email change without OTP fails
    client.post('/teacher/profile/update', data={
        'username': 'DirectStaff',
        'email': 'new.staff.email@example.com',
        'profile_public': 'y',
    }, follow_redirects=True)
    db.session.refresh(direct_u)
    assert direct_u.email == 'direct.staff@example.com'

    # Email change with valid staff_email OTP succeeds
    fresh_client = app.test_client()
    _login(fresh_client, 'direct.staff@example.com', 'password123')
    otp_change = verify_otp_for_email(app, fresh_client, 'new.staff.email@example.com', purpose='staff_email')
    fresh_client.post('/teacher/profile/update', data={
        'username': 'DirectStaff',
        'email': 'new.staff.email@example.com',
        'email_otp': otp_change,
        'profile_public': 'y',
    }, follow_redirects=True)
    db.session.refresh(direct_u)
    assert direct_u.email == 'new.staff.email@example.com' and direct_u.email_verified is True


def test_admin_automated_emails_center_sender_templates_logs_and_brevo_api(
    app, client, db, monkeypatch, admin_user, teacher_user
):
    """Admin can manage sender email, preserve secrets, edit EN/KU templates with RTL rendering, test/clear logs, and dispatch via Brevo HTTP API."""
    # Non-admins cannot access /admin/emails
    assert client.get('/admin/emails').status_code in (302, 403)
    _login(client, 'teacher@test.com', 'teacher123')
    assert client.get('/admin/emails').status_code == 403
    client.get('/logout')

    # Admin loads /admin/emails
    _login(client, 'admin@test.com', 'admin123')
    r_center = client.get('/admin/emails')
    assert r_center.status_code == 200
    assert b'Automated Emails Center' in r_center.data

    # Admin configures custom sender_email + api_key, then saves again with blank api_key (secret preserved!)
    client.post('/admin/emails/settings', data={
        'provider': 'console',
        'sender_email': 'mailer@kurdstat.org',
        'sender_name': 'KurdStat Portal',
        'api_key': 'xkeysib-secret-12345',
        'smtp_host': 'smtp.gmail.com',
        'smtp_port': '587',
        'smtp_use_tls': 'y',
        'check_mx_records': 'y',
        'require_email_verification': 'y',
    }, follow_redirects=True)
    client.post('/admin/emails/settings', data={
        'provider': 'console',
        'sender_email': 'mailer@kurdstat.org',
        'sender_name': 'KurdStat Portal',
        'api_key': '',
        'smtp_host': 'smtp.gmail.com',
        'smtp_port': '587',
        'smtp_use_tls': 'y',
        'check_mx_records': 'y',
        'require_email_verification': 'y',
    }, follow_redirects=True)
    es = get_email_settings()
    assert es.sender_email == 'mailer@kurdstat.org'
    assert es.api_key == 'xkeysib-secret-12345'

    # Admin edits EN & KU subject/body of 'guest_unified_code'
    client.post('/admin/emails/template/guest_unified_code', data={
        'subject_en': 'EN Custom Code: {code}',
        'subject_ku': 'KU Custom Code: {code}',
        'body_en': 'Hello {name}, custom EN body with code {code}.',
        'body_ku': 'سڵاو {name}، دەقی تایبەتی کوردی بە کۆدی {code}.',
        'is_enabled': 'y',
    }, follow_redirects=True)

    # Admin triggers Send Test Email and Clear Logs
    client.post('/admin/emails/test', data={'test_recipient_email': 'qa.tester@example.com'}, follow_redirects=True)
    assert EmailLog.query.filter_by(template_key='test_email', recipient_email='qa.tester@example.com').count() == 1
    test_msg = app.extensions['outbox'][-1]
    assert test_msg['from_email'] == 'mailer@kurdstat.org'

    client.post('/admin/emails/logs/clear', follow_redirects=True)
    assert EmailLog.query.count() == 0

    # Verify EN vs KU/RTL rendering via Guest template delivery
    from app.email_service import send_templated_email
    send_templated_email('guest_unified_code', 'en.user@example.com', context={'name': 'Zana', 'code': 'ABCD1234'}, lang='en')
    en_mail = app.extensions['outbox'][-1]
    assert en_mail['subject'] == 'EN Custom Code: ABCD1234'
    assert 'dir="ltr"' in en_mail['html_body']
    assert en_mail['from_email'] == 'mailer@kurdstat.org'

    send_templated_email('guest_unified_code', 'ku.user@example.com', context={'name': 'ژین', 'code': 'WXYZ9876'}, lang='ku')
    ku_mail = app.extensions['outbox'][-1]
    assert ku_mail['subject'] == 'KU Custom Code: WXYZ9876'
    assert 'dir="rtl"' in ku_mail['html_body']
    assert 'دەقی تایبەتی کوردی' in ku_mail['text_body']

    # Verify Brevo HTTP API request payload with monkeypatched urllib.request.urlopen
    captured = {}

    class _FakeResp:
        status = 201
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False

    def _fake_urlopen(req, timeout=15):
        captured['url'] = req.full_url
        captured['headers'] = {k.lower(): v for k, v in req.header_items()}
        captured['payload'] = json.loads(req.data.decode('utf-8'))
        return _FakeResp()

    monkeypatch.setattr('urllib.request.urlopen', _fake_urlopen)
    client.post('/admin/emails/settings', data={
        'provider': 'brevo_api',
        'sender_email': 'brevo-sender@kurdstat.org',
        'sender_name': 'KurdStat Brevo',
        'api_key': '',
        'smtp_port': '587',
        'check_mx_records': 'y',
        'require_email_verification': 'y',
    }, follow_redirects=True)
    r_brevo_test = client.post('/admin/emails/test', data={'test_recipient_email': 'brevo.ok@example.com'}, follow_redirects=True)
    assert r_brevo_test.status_code == 200
    assert captured['url'] == 'https://api.brevo.com/v3/smtp/email'
    assert captured['headers']['api-key'] == 'xkeysib-secret-12345'
    assert captured['payload']['sender']['email'] == 'brevo-sender@kurdstat.org'
    assert captured['payload']['to'] == [{'email': 'brevo.ok@example.com'}]
    assert EmailLog.query.filter_by(recipient_email='brevo.ok@example.com', provider='brevo_api', status='sent').count() == 1


def test_26csv_backup_and_restore_preserves_guest_accounts_and_email_center(app, client, db, admin_user):
    """Full 26-CSV backup & zero-loss restore preserves GuestAccount, custom EmailSettings, EmailTemplate, and EmailLog."""
    ga = GuestAccount(
        guest_code='UNIF93AB',
        email='backup.guest@example.com',
        email_verified=True,
        name='Backup Guest',
        birth_date=date(2000, 1, 15),
        gender='female',
        personality_info='Stats major',
    )
    es = get_email_settings()
    es.provider = 'brevo_api'
    es.sender_email = 'custom-sender@example.org'
    es.sender_name = 'Custom Sender'
    es.api_key = 'saved-key-999'

    from app.email_service import ensure_default_email_templates
    ensure_default_email_templates()
    tpl = EmailTemplate.query.filter_by(template_key='guest_unified_code').first()
    tpl.subject_en = 'Backed Up Subject: {code}'
    tpl.body_ku = 'دەقی پاشەکەوتکراو {code}'

    log_row = EmailLog(
        recipient_email='backup.guest@example.com',
        sender_email='custom-sender@example.org',
        template_key='guest_unified_code',
        subject='Backed Up Subject: UNIF93AB',
        body_preview='Preview text',
        provider='brevo_api',
        status='sent',
    )
    db.session.add_all([ga, log_row])
    db.session.commit()

    _login(client, 'admin@test.com', 'admin123')
    zip_bytes = client.get('/admin/export/full_backup').data
    with zipfile.ZipFile(io.BytesIO(zip_bytes), 'r') as zf:
        names = set(zf.namelist())
        assert len(names) == 32
        for expected in ('23_guest_accounts.csv', '24_email_settings.csv', '25_email_templates.csv', '26_email_logs.csv', '27_email_senders.csv', '28_error_reports.csv', '29_security_logs.csv', '30_user_feedback.csv', '31_portal_notifications.csv', '32_automation_rules.csv'):
            assert expected in names

    # Wipe clean, re-setup temp admin, and restore from 26-CSV zip
    client.post('/admin/system/wipe_clean', data={'confirm_wipe': 'y'}, follow_redirects=True)
    assert GuestAccount.query.count() == 0

    client.post('/setup', data={
        'username': 'TempAdmin',
        'email': 'temp@test.com',
        'password': 'temppassword',
        'confirm_password': 'temppassword',
    })
    _login(client, 'temp@test.com', 'temppassword')
    resp = client.post(
        '/admin/system/restore',
        data={'backup_file': (io.BytesIO(zip_bytes), 'backup.zip'), 'confirm_wipe': 'y'},
        content_type='multipart/form-data',
        follow_redirects=True,
    )
    assert resp.status_code == 200

    restored_ga = GuestAccount.query.filter_by(guest_code='UNIF93AB').first()
    assert restored_ga is not None and restored_ga.email == 'backup.guest@example.com' and restored_ga.name == 'Backup Guest'
    restored_es = EmailSettings.query.first()
    assert restored_es is not None and restored_es.sender_email == 'custom-sender@example.org' and restored_es.api_key == 'saved-key-999'
    restored_tpl = EmailTemplate.query.filter_by(template_key='guest_unified_code').first()
    assert restored_tpl is not None and restored_tpl.subject_en == 'Backed Up Subject: {code}' and restored_tpl.body_ku == 'دەقی پاشەکەوتکراو {code}'
    assert EmailLog.query.filter_by(recipient_email='backup.guest@example.com', status='sent').count() == 1
