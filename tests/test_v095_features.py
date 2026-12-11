"""
v0.9.5 Feature Tests:
1. /portal/access 4-Case Anti-Hijack & Anti-Enumeration Security Matrix (Email or Username + 6-Digit OTP).
2. Guest Sign Up on /portal/signup & 1-Hour Device-Bound Link + Cross-Device 8-Char Code Gate.
3. Personal Dashboard (/my-account) Isolation, Hide/Unhide OTP Toggle, Self-Edit & Linked Student History.
4. Notifications (Comment Reply, Admin-Only Feedback Reply, Mute Toggle, Staff Direct Message Permissions)
   + Simultaneous Teacher + Admin Message / Change Requests.
5. Admin Guests Hub, Guest/Student Dashboard Inspectors, Kurdish UI & 31-CSV Backup/Wipe/Restore.
"""
import io
import zipfile
from datetime import date, datetime, timedelta

from tests.conftest import verify_otp_for_email
from app import bcrypt
from app.models import (
    AdminNotification, ExamResult, GuestAccount, Page, PageComment,
    PortalAccessToken, PortalNotification, SecurityLog, Student,
    StudentTeacher, SubjectTeacher, TeacherNotification, User, UserFeedback
)
from app.routes.helpers import (
    generate_student_code, generate_unified_guest_code, generate_unique_portal_code
)


def _login(client, email, password):
    return client.post('/login', data={'email': email, 'password': password}, follow_redirects=True)


def _make_guest(db, name, email, birth_date=date(2000, 1, 1), gender='male', **kwargs):
    name_ku = kwargs.pop('name_ku', name)
    st = Student(
        is_student=False,
        name_en=name,
        name_ku=name_ku,
        email=email,
        email_verified=True,
        portal_code=None,
        birth_date=birth_date,
        gender=gender,
        department_en='',
        department_ku='',
        student_code=generate_unified_guest_code(8),
        **kwargs,
    )
    db.session.add(st)
    db.session.commit()
    return st


def _make_student(db, name_en, name_ku, email, creator, birth_date=date(2002, 5, 10), gender='female', **kwargs):
    st = Student(
        is_student=True,
        name_en=name_en,
        name_ku=name_ku,
        email=email,
        email_verified=True,
        portal_code=None,
        birth_date=birth_date,
        gender=gender,
        department_en='Statistics',
        department_ku='ئامار',
        student_code=generate_student_code(8),
        created_by_id=creator.id,
        **kwargs,
    )
    db.session.add(st)
    db.session.flush()
    db.session.add(StudentTeacher(student_id=st.id, teacher_id=creator.id))
    db.session.commit()
    return st


def test_portal_access_4_case_security_matrix(app, client, db, teacher_user):
    """Verify v0.9.7 Email + 8-Char Code login, unregistered email confirmation prompt, and Forgot Code on /portal/access."""
    ga = _make_guest(db, 'Ari Guest', 'ari.guest@example.com')
    st = _make_student(db, 'Sara Student', 'سارا', 'sara.student@example.com', teacher_user)
    app.extensions['outbox'] = []

    # Case 1: Real email + matching 8-char code for Guest -> immediate dashboard access, NO email sent
    r1 = client.post('/portal/access', data={
        'email': 'ari.guest@example.com',
        'access_code': ga.student_code,
    }, follow_redirects=True)
    assert r1.status_code == 200
    assert 'Ari Guest' in r1.get_data(as_text=True)
    assert 'My Account Settings' in r1.get_data(as_text=True)
    assert len(app.extensions.get('outbox', [])) == 0
    client.get('/portal/logout', follow_redirects=True)

    # Case 1b: Real email + matching 8-char code for Student -> immediate dashboard access, NO email sent
    r1b = client.post('/portal/access', data={
        'email': 'sara.student@example.com',
        'access_code': st.student_code,
    }, follow_redirects=True)
    assert r1b.status_code == 200
    assert 'Sara Student' in r1b.get_data(as_text=True)
    assert len(app.extensions.get('outbox', [])) == 0
    client.get('/portal/logout', follow_redirects=True)

    # Case 2: Real email + wrong 8-char code -> rejected cleanly (no auto-login)
    r2 = client.post('/portal/access', data={
        'email': 'sara.student@example.com',
        'access_code': 'WRONGCOD',
    }, follow_redirects=True)
    assert r2.status_code == 200
    assert 'Incorrect 8-character code' in r2.get_data(as_text=True)
    assert 'My Account Settings' not in r2.get_data(as_text=True)

    # Case 2b: Forgot Code sends exact 8-character code back to registered email
    app.extensions['outbox'] = []
    r_forgot = client.post('/portal/forgot-code', data={'email': 'sara.student@example.com'}, follow_redirects=True)
    assert r_forgot.status_code == 200
    assert any(
        m['template_key'] == 'guest_code_resend'
        and m['to'] == 'sara.student@example.com'
        and st.student_code in m['text_body']
        for m in app.extensions['outbox']
    )

    # Case 3: Unregistered email -> asks "Is <email> your real email address?" -> pre-fills auto-signup
    app.extensions['outbox'] = []
    r3 = client.post('/portal/access', data={
        'email': 'nonexistent.user@example.com',
        'access_code': ga.student_code,
    }, follow_redirects=True)
    r3_html = r3.get_data(as_text=True)
    assert 'nonexistent.user@example.com' in r3_html
    assert 'your real email address?' in r3_html
    assert 'tab=signup' in r3_html
    assert len(app.extensions.get('outbox', [])) == 0

    # Forgot Code on unregistered email sends 0 emails & prompts signup confirmation
    r4 = client.post('/portal/forgot-code', data={'email': 'unknown.person@example.com'}, follow_redirects=True)
    assert 'your real email address?' in r4.get_data(as_text=True)
    assert len(app.extensions.get('outbox', [])) == 0


def test_portal_guest_signup_and_cross_device_code_gate(app, client, db):
    """Guests sign up OTP-free on /portal/signup -> get 8-char code emailed; /portal/access 1-hr link auto-opens same device but demands 8-char code elsewhere."""
    login_html = client.get('/login').get_data(as_text=True)
    assert '/portal/access' in login_html

    r_signup = client.post('/portal/signup', data={
        'name_en': 'Zana Portal',
        'name_ku': 'زانا پۆرتاڵ',
        'email': 'new.portal.guest@example.com',
        'birth_date': '1999-07-14',
        'gender': 'male',
        'bio_en': 'Statistics enthusiast',
        'bio_ku': 'ئارەزوومەندی ئامار',
    }, follow_redirects=False)
    assert r_signup.status_code == 302

    ga = Student.query.filter_by(email='new.portal.guest@example.com', is_student=False).first()
    assert ga is not None and len(ga.student_code) == 8
    assert any(
        m['template_key'] == 'guest_unified_code'
        and ga.student_code in m['text_body']
        for m in app.extensions['outbox']
    )

    # Log in via Email + 8-char code -> issues 1-hour device-bound PortalAccessToken
    r_login = client.post('/portal/access', data={
        'email': 'new.portal.guest@example.com',
        'access_code': ga.student_code,
    }, follow_redirects=False)
    assert r_login.status_code == 302
    share_url = r_login.headers['Location']
    assert '/portal/link/' in share_url
    token_part = share_url.split('/portal/link/')[-1]

    # Same device follows 1-hour link straight into /my-account without 8-char prompt
    r_same = client.get(f'/portal/link/{token_part}', follow_redirects=True)
    assert r_same.status_code == 200
    assert 'Zana Portal' in r_same.get_data(as_text=True)

    # Second browser/device opening the same 1-hr link hits the 8-char code gate
    other_client = app.test_client()
    r_gate = other_client.get(f'/portal/link/{token_part}')
    assert r_gate.status_code == 200
    assert 'New Device Confirmation' in r_gate.get_data(as_text=True)

    # Wrong 8-char code denied
    r_bad_code = other_client.post(f'/portal/link/{token_part}/verify', data={'access_code': 'WRONGCODE'})
    assert r_bad_code.status_code == 403

    # Valid 8-char code unlocks /my-account on the second device
    r_good_code = other_client.post(
        f'/portal/link/{token_part}/verify',
        data={'access_code': ga.student_code},
        follow_redirects=True
    )
    assert r_good_code.status_code == 200
    assert 'Zana Portal' in r_good_code.get_data(as_text=True)

    # Expired (>1h) token returns 410 Expired
    tok_rec = PortalAccessToken.query.first()
    tok_rec.expires_at = datetime.utcnow() - timedelta(minutes=2)
    db.session.commit()
    r_exp = app.test_client().get(f'/portal/link/{token_part}')
    assert r_exp.status_code == 410
    assert 'Personal Link Expired' in r_exp.get_data(as_text=True)


def test_portal_dashboard_isolation_otp_toggle_self_edit_and_student_history(app, client, db, teacher_user, sample_subject, sample_page):
    """Dashboards isolate personal items, show 8-char access code, allow bilingual self-edit, and merge linked prior Guest history."""
    legacy_ga = GuestAccount(
        guest_code='LEGACYA1', email='legacy.alpha@example.com', name='Legacy Alpha',
        birth_date=date(2000, 1, 1), gender='male', email_verified=True,
    )
    db.session.add(legacy_ga)
    db.session.flush()

    ga_a = _make_guest(db, 'Guest Alpha', 'alpha@example.com', linked_guest_account_id=legacy_ga.id)
    ga_b = _make_guest(db, 'Guest Beta', 'beta@example.com')
    st_c = _make_student(
        db, 'Student Gamma', 'گاما', 'alpha.student@example.com',
        teacher_user, linked_guest_account_id=legacy_ga.id
    )

    db.session.add(ExamResult(score=88, correct_count=4, total_questions=5, subject_id=sample_subject.id, guest_account_id=legacy_ga.id))
    db.session.add(ExamResult(score=41, correct_count=2, total_questions=5, subject_id=sample_subject.id, student_record_id=ga_b.id))
    db.session.add(ExamResult(score=96, correct_count=5, total_questions=5, subject_id=sample_subject.id, student_record_id=st_c.id))
    db.session.add(PageComment(
        page_id=sample_page.id, student_record_id=ga_a.id,
        author_name='Guest Alpha', author_email=ga_a.email,
        author_birth_date=date(2000, 1, 1), comment_text='Alpha question on lecture'
    ))
    db.session.add(PageComment(
        page_id=sample_page.id, student_record_id=ga_b.id,
        author_name='Guest Beta', author_email=ga_b.email,
        author_birth_date=date(2000, 1, 1), comment_text='Secret Beta comment'
    ))
    notif_b = PortalNotification(
        recipient_type='guest', student_record_id=ga_b.id,
        notification_type='staff_message', title='Beta Only Notice', message='Private to Beta'
    )
    db.session.add(notif_b)
    db.session.commit()

    # Log in as Guest Alpha
    r_dash = client.post('/portal/access', data={'email': ga_a.email, 'access_code': ga_a.student_code}, follow_redirects=True)
    html = r_dash.get_data(as_text=True)
    assert 'Guest Alpha' in html
    assert 'Alpha question on lecture' in html
    assert '88%' in html
    assert ga_a.student_code in html
    assert '8-Char Access Code' in html
    # Strict isolation: Guest Beta items must NEVER appear
    assert 'Secret Beta comment' not in html
    assert 'Beta Only Notice' not in html
    assert '41%' not in html

    # Attempting to mark another Guest's notification read fails with 403
    assert client.post(f'/my-account/notifications/{notif_b.id}/read').status_code == 403

    # Self-edit updates allowed bilingual fields + switches locale
    r_edit = client.post('/my-account/profile', data={
        'name_en': 'Guest Alpha Updated',
        'name_ku': 'ئەلفای نوێکراوە',
        'birth_date': '1998-03-20',
        'gender': 'female',
        'bio_en': 'Updated bio note',
        'bio_ku': 'بایۆی نوێکراوە',
        'preferred_lang': 'ku',
    }, follow_redirects=True)
    assert r_edit.status_code == 200
    db.session.refresh(ga_a)
    assert ga_a.name_en == 'Guest Alpha Updated'
    assert ga_a.name_ku == 'ئەلفای نوێکراوە'
    assert ga_a.bio_en == 'Updated bio note'
    assert ga_a.bio_ku == 'بایۆی نوێکراوە'
    assert ga_a.gender == 'female'
    assert ga_a.preferred_lang == 'ku'
    assert ga_a.email_notifications_enabled is False  # unchecked switch turned off!
    client.get('/portal/logout', follow_redirects=True)
    client.get('/set-lang/en')

    # Student Gamma sees both own score (96%) and linked prior Guest score (88%)
    client_st = app.test_client()
    st_html = client_st.post('/portal/access', data={'email': st_c.email, 'access_code': st_c.student_code}, follow_redirects=True).get_data(as_text=True)
    assert 'Student Gamma' in st_html
    assert '96%' in st_html
    assert '88%' in st_html


def test_portal_notifications_replies_and_simultaneous_messaging(app, client, db, admin_user, teacher_user, sample_subject, sample_page):
    """Test comment reply notifications, mute toggle, Admin-only feedback replies, staff message auth, and dual Teacher+Admin requests."""
    unrelated_pw = bcrypt.generate_password_hash('other123').decode('utf-8')
    other_teacher = User(username='OtherTeacher', email='other@test.com', password_hash=unrelated_pw, is_admin=False)
    db.session.add(other_teacher)
    db.session.flush()
    db.session.add(SubjectTeacher(subject_id=sample_subject.id, teacher_id=teacher_user.id, is_primary=True, show_name=True))
    db.session.commit()

    ga = _make_guest(db, 'Lana Guest', 'lana@example.com')
    parent_c = PageComment(
        page_id=sample_page.id,
        student_record_id=ga.id,
        author_name='Lana Guest',
        author_email=ga.email,
        author_birth_date=date(2001, 2, 2),
        comment_text='Can you explain variance?',
    )
    db.session.add(parent_c)
    db.session.commit()

    # Teacher replies to Lana's comment -> creates PortalNotification + email
    app.extensions['outbox'] = []
    _login(client, 'teacher@test.com', 'teacher123')
    r_rep = client.post(
        f'/subject/{sample_subject.slug}/page/{sample_page.id}/comment/{parent_c.id}/reply',
        data={'comment_text': 'Sure! Variance is the average squared deviation.'},
        follow_redirects=True
    )
    assert r_rep.status_code == 200
    assert PortalNotification.query.filter_by(recipient_type='guest', student_record_id=ga.id, notification_type='comment_reply').count() == 1
    assert any(m['template_key'] == 'portal_comment_reply' and m['to'] == 'lana@example.com' for m in app.extensions['outbox'])

    # Unrelated teacher CANNOT message Lana or Student; Admin & subject teacher CAN
    client.get('/logout')
    _login(client, 'other@test.com', 'other123')
    assert client.post('/staff/portal/message', data={
        'recipient_type': 'guest', 'recipient_id': ga.id, 'title': 'Hi', 'message': 'Blocked'
    }).status_code == 403
    client.get('/logout')

    # Lana signs into /my-account, submits /feedback & simultaneous Teacher+Admin message
    client_g = app.test_client()
    client_g.post('/portal/access', data={'email': ga.email, 'access_code': ga.student_code}, follow_redirects=True)
    r_fb = client_g.post('/feedback', data={
        'source_page': '/my-account',
        'feedback_text': 'Loving the bilingual lectures!',
    }, follow_redirects=True)
    assert r_fb.status_code == 200
    fb = UserFeedback.query.filter_by(student_record_id=ga.id).first()
    assert fb is not None and fb.feedback_text == 'Loving the bilingual lectures!'

    # Simultaneous Teacher + Admin change request / message
    r_msg = client_g.post('/my-account/message', data={
        'request_kind': 'account_change_request',
        'teacher_id': str(teacher_user.id),
        'title': 'Update my department name',
        'message': 'Please enroll me in Applied Statistics.',
    }, follow_redirects=True)
    assert r_msg.status_code == 200
    assert TeacherNotification.query.filter_by(teacher_id=teacher_user.id, notification_type='portal_message').count() == 1
    assert AdminNotification.query.filter_by(notification_type='account_change_request', actor_id=ga.id).count() == 1

    # Teacher CANNOT reply to UserFeedback (Admin only!)
    _login(client, 'teacher@test.com', 'teacher123')
    assert client.post(f'/admin/feedback/{fb.id}/reply', data={'admin_reply': 'Not allowed'}).status_code == 403
    client.get('/logout')

    # Admin replies to UserFeedback -> sends feedback_reply notification + email; mute disables subsequent emails!
    app.extensions['outbox'] = []
    _login(client, 'admin@test.com', 'admin123')
    r_adm_rep = client.post(f'/admin/feedback/{fb.id}/reply', data={'admin_reply': 'Thank you Lana!'}, follow_redirects=True)
    assert r_adm_rep.status_code == 200
    db.session.refresh(fb)
    assert fb.admin_reply == 'Thank you Lana!'
    assert PortalNotification.query.filter_by(recipient_type='guest', student_record_id=ga.id, notification_type='feedback_reply').count() == 1
    assert any(m['template_key'] == 'portal_feedback_reply' and m['to'] == 'lana@example.com' for m in app.extensions['outbox'])

    # Mute notifications on Guest and verify in-app PortalNotification still arrives while email is suppressed
    ga.email_notifications_enabled = False
    db.session.commit()
    app.extensions['outbox'] = []
    r_staff = client.post('/staff/portal/message', data={
        'recipient_type': 'guest', 'recipient_id': ga.id, 'title': 'Quiet Alert', 'message': 'In-app only please.'
    }, follow_redirects=True)
    assert r_staff.status_code == 200
    assert PortalNotification.query.filter_by(student_record_id=ga.id, notification_type='staff_message').count() == 1
    assert len([m for m in app.extensions['outbox'] if m['to'] == 'lana@example.com']) == 0


def test_admin_guests_inspectors_kurdish_and_31csv_backup_restore(app, client, db, admin_user, teacher_user):
    """Admin can inspect unified guests/students/feedback, UI translates in KU, and 34-CSV backup roundtrips cleanly."""
    ga = _make_guest(db, 'Kardo Guest', 'kardo@example.com', name_ku='کاردۆ میوان')
    st = _make_student(db, 'Dara Student', 'دارا', 'dara@example.com', teacher_user)
    fb = UserFeedback(
        student_record_id=ga.id,
        author_name='Kardo Guest',
        author_email=ga.email,
        source_page='/',
        feedback_text='Great course!',
        admin_reply='Welcome Kardo!',
        replied_by_id=admin_user.id,
    )
    pn = PortalNotification(
        recipient_type='student',
        student_record_id=st.id,
        notification_type='staff_message',
        title='Exam Schedule',
        message='Exam is tomorrow at 9 AM.',
        sender_user_id=admin_user.id,
    )
    db.session.add_all([fb, pn])
    db.session.commit()

    _login(client, 'admin@test.com', 'admin123')
    assert 'Kardo Guest' in client.get('/admin/guests').get_data(as_text=True)
    assert 'Kardo Guest' in client.get(f'/admin/view_guest/{ga.id}').get_data(as_text=True)
    assert 'Dara Student' in client.get(f'/admin/view_student/{st.id}').get_data(as_text=True)
    assert 'Welcome Kardo!' in client.get('/admin/feedback').get_data(as_text=True)

    # Kurdish UI rendering on /portal/access and /my-account
    c_ku = app.test_client()
    c_ku.get('/set-lang/ku', follow_redirects=True)
    assert 'پۆرتاڵی میوان و قوتابی' in c_ku.get('/portal/access').get_data(as_text=True)
    r_ku_dash = c_ku.post('/portal/access', data={'email': ga.email, 'access_code': ga.student_code}, follow_redirects=True)
    assert 'ڕێکخستنەکانی هەژمارەکەم' in r_ku_dash.get_data(as_text=True)

    # 34-CSV full backup -> wipe -> restore roundtrip
    zip_bytes = client.get('/admin/export/full_backup').data
    with zipfile.ZipFile(io.BytesIO(zip_bytes), 'r') as zf:
        names = set(zf.namelist())
        assert '30_user_feedback.csv' in names
        assert '31_portal_notifications.csv' in names
        assert '32_automation_rules.csv' in names
        assert '33_private_exam_students.csv' in names
        assert '34_footer_contacts.csv' in names
        assert len(names) == 35

    client.post('/admin/system/wipe_clean', data={'confirm_wipe': 'y'}, follow_redirects=True)
    assert UserFeedback.query.count() == 0
    assert PortalNotification.query.count() == 0

    client.post('/setup', data={
        'username': 'TempAdmin', 'email': 'temp@test.com', 'password': 'temppassword', 'confirm_password': 'temppassword',
    })
    _login(client, 'temp@test.com', 'temppassword')
    r_restore = client.post(
        '/admin/system/restore',
        data={'backup_file': (io.BytesIO(zip_bytes), 'backup.zip'), 'confirm_wipe': 'y'},
        content_type='multipart/form-data',
        follow_redirects=True,
    )
    assert r_restore.status_code == 200
    restored_fb = UserFeedback.query.filter_by(author_email='kardo@example.com').first()
    assert restored_fb is not None and restored_fb.admin_reply == 'Welcome Kardo!'
    restored_pn = PortalNotification.query.filter_by(title='Exam Schedule').first()
    assert restored_pn is not None and restored_pn.recipient_type == 'student'
