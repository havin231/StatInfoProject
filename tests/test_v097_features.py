"""
v0.9.7 Feature Verification Suite:
1. Bilingual Guest names (name_en, name_ku) & optional bios (bio_en, bio_ku).
2. Mobile UI/UX improvements, EN/KU Page Editor tabs, Question Bank & Hidden Exam Card/Table View toggles.
3. Organized 4-tab Admin HQ dashboard & dark-mode contrast safety (zero btn-outline-dark).
4. Teacher toggle (`accept_student_messages`) hiding opted-out teachers & rejecting direct student/guest messages.
5. Unified Student/Guest model (`is_student`), Admin creation of Guests & Students.
6. 8-char access code only (no 6-digit OTPs on Guest/Student sign-up, login, comments, exams, feedback).
7. Login gating across Exams/Quizzes/Hidden Exams/Comments/Feedback, unregistered email auto-signup prompt, Forgot Code.
8. Dedicated `/feedback` page linked from global footer button (no inline footer modal).
9. Admin Footer Contact Manager (order, CRUD, visibility, styling, normalized links, appearance config).
10. Staff live lookup & attach/promote existing Student/Guest with conditional email alerts.
11. Per-student Hidden Exam selection, strict 403 gating, and emailed link + 8-char student code.
12. 34-CSV backup/wipe/restore roundtrip & Sorani Kurdish (ku) catalog completeness (0 missing/fuzzy).
"""
import io
import json
import os
import zipfile
from datetime import date

from babel.messages import pofile
from app import bcrypt
from app.models import (
    AdminNotification, ExamResult, FooterContactItem, PageComment,
    PrivateExam, PrivateExamQuestion, PrivateExamStudent, PrivateQuestion,
    SiteInfo, Student, StudentTeacher, Subject, SubjectTeacher,
    TeacherNotification, User, UserFeedback
)
from tests.conftest import login_portal_account, signup_and_login_guest


def _login(client, email, password):
    return client.post('/login', data={'email': email, 'password': password}, follow_redirects=True)


def _create_teacher(db, username, email, pw='teacher2pw'):
    u = User(
        username=username,
        username_kurdish=username,
        email=email,
        password_hash=bcrypt.generate_password_hash(pw).decode('utf-8'),
        gender='male',
        is_admin=False,
        email_verified=True,
    )
    db.session.add(u)
    db.session.commit()
    return u


def test_bilingual_guest_names_bios_and_admin_creation(app, client, db, admin_user):
    """Guests require bilingual names, accept optional bilingual bios, and Admins can create/manage Guests."""
    # Public signup requires both name_en and name_ku
    r_missing_ku = client.post('/portal/signup', data={
        'name_en': 'Only English',
        'name_ku': '',
        'email': 'onlyen@example.com',
        'birth_date': '2003-01-05',
    }, follow_redirects=True)
    assert b'Both English and Kurdish names are required.' in r_missing_ku.data
    assert Student.query.filter_by(email='onlyen@example.com').count() == 0

    # Valid bilingual signup with EN & KU bios (no OTP)
    ga, ga_code = signup_and_login_guest(
        client,
        'rozhan.guest@example.com',
        name_en='Rozhan',
        name_ku='ڕۆژان',
        birth_date='2004-02-14',
        gender='female',
        bio_en='Biostatistics researcher',
        bio_ku='توێژەری ئاماری زیندەزانی',
    )
    assert ga.is_student is False
    assert ga.portal_code is None
    assert len(ga_code) == 8
    assert ga.name_en == 'Rozhan' and ga.name_ku == 'ڕۆژان'
    assert ga.bio_en == 'Biostatistics researcher' and ga.bio_ku == 'توێژەری ئاماری زیندەزانی'

    dash_en = client.get('/my-account').get_data(as_text=True)
    assert 'Rozhan' in dash_en
    assert 'Biostatistics researcher' in dash_en

    client.get('/set-lang/ku', follow_redirects=True)
    dash_ku = client.get('/my-account').get_data(as_text=True)
    assert 'ڕۆژان' in dash_ku
    assert 'توێژەری ئاماری زیندەزانی' in dash_ku
    client.get('/set-lang/en', follow_redirects=True)
    client.get('/portal/logout')

    # Admin creates bilingual Guest via /admin/guests/create, regenerates code, and deletes cleanly
    _login(client, 'admin@test.com', 'admin123')
    app.extensions['outbox'] = []
    r_adm = client.post('/admin/guests/create', data={
        'name_en': 'Admin Made Guest',
        'name_ku': 'میوانی بەڕێوەبەر',
        'email': 'adm.guest@example.com',
        'birth_date': '2002-08-08',
        'gender': 'male',
        'bio_en': 'Created in Admin Guests Hub',
        'bio_ku': 'دروستکراوە لە بەشی میوانان',
        'preferred_lang': 'ku',
    }, follow_redirects=True)
    assert r_adm.status_code == 200
    g2 = Student.query.filter_by(email='adm.guest@example.com', is_student=False).first()
    assert g2 is not None and g2.bio_ku == 'دروستکراوە لە بەشی میوانان'
    assert any(m['template_key'] == 'guest_unified_code' and m['to'] == 'adm.guest@example.com' for m in app.extensions['outbox'])

    old_code = g2.student_code
    client.post(f'/admin/guests/{g2.id}/regenerate_code', follow_redirects=True)
    db.session.refresh(g2)
    assert g2.student_code != old_code and len(g2.student_code) == 8
    assert any(m['template_key'] == 'student_code_regenerated' and m['to'] == 'adm.guest@example.com' for m in app.extensions['outbox'])

    client.post(f'/admin/guests/{g2.id}/delete', follow_redirects=True)
    assert Student.query.filter_by(email='adm.guest@example.com').count() == 0


def test_mobile_editors_card_views_admin_hq_and_dark_mode_safety(client, db, admin_user, teacher_user, sample_subject, sample_page):
    """Verify phone EN/KU tabs, Question Card/Table toggle, 4-tab Admin HQ, and zero btn-outline-dark contrast bugs."""
    db.session.add(SubjectTeacher(subject_id=sample_subject.id, teacher_id=teacher_user.id, is_primary=True, show_name=True))
    db.session.commit()

    # Public page includes 4-item icon-only mobile nav (no text labels, no feedback button) and dark-mode safe buttons
    pub_html = client.get('/').get_data(as_text=True)
    assert 'mobile-bottom-nav' in pub_html
    assert 'mobile-nav-label' not in pub_html
    assert 'btn-outline-dark' not in pub_html

    # Teacher Page Editor & Exam/Hidden Exam Builders include EN/KU tabs + Card/Table toggles
    _login(client, 'teacher@test.com', 'teacher123')
    editor_html = client.get(f'/teacher/edit/page/{sample_page.id}').get_data(as_text=True)
    for marker in ('lecTabEnBtn', 'lecTabKuBtn', 'btnCardView', 'btnTableView', 'questionsCardsContainer', 'questionsTableContainer'):
        assert marker in editor_html
    assert 'btn-outline-dark' not in editor_html

    exam_builder_html = client.get(f'/teacher/builder/exam?subject={sample_subject.id}').get_data(as_text=True)
    for marker in ('btnCardView', 'btnTableView', 'questionsCardsContainer', 'questionsTableContainer'):
        assert marker in exam_builder_html
    assert 'btn-outline-dark' not in exam_builder_html

    priv_html = client.get(f'/teacher/builder/private_exams?subject={sample_subject.id}').get_data(as_text=True)
    for marker in ('btnPrivateCardView', 'btnPrivateTableView', 'privateQuestionsCardsContainer', 'privateQuestionsTableContainer', 'createSelectAllStudents'):
        assert marker in priv_html
    assert 'btn-outline-dark' not in priv_html
    client.get('/logout')

    # Admin HQ dashboard has 4 organized tabs & zero btn-outline-dark
    _login(client, 'admin@test.com', 'admin123')
    adm_html = client.get('/teacher/dashboard').get_data(as_text=True)
    assert 'id="adminHqTabs"' in adm_html
    for tab_label in ('Overview & Alerts', 'Subjects & Curriculum', 'People & Accounts', 'Site & System'):
        assert tab_label in adm_html
    assert 'btn-outline-dark' not in adm_html


def test_teacher_message_opt_out_and_direct_rejection(client, db, admin_user, teacher_user):
    """Teachers can disable student/guest messages, disappearing from portal dropdown and rejecting direct messages."""
    t2 = _create_teacher(db, 'AcceptingTeacher', 'accept@test.com')
    ga, _code = signup_and_login_guest(client, 'msg.guest@example.com', name_en='Msg Guest')
    client.get('/portal/logout')

    # Teacher 1 toggles student/guest messages OFF
    _login(client, 'teacher@test.com', 'teacher123')
    client.post('/teacher/toggle_student_messages', follow_redirects=True)
    db.session.refresh(teacher_user)
    assert teacher_user.accept_student_messages is False
    assert 'Student Messages: Off' in client.get('/teacher/dashboard').get_data(as_text=True)
    client.get('/logout')

    # Signed-in Guest visits /my-account -> opted-out teacher absent from dropdown, AcceptingTeacher still present
    login_portal_account(client, ga.email, ga.student_code)
    dash_html = client.get('/my-account').get_data(as_text=True)
    assert f'value="{teacher_user.id}"' not in dash_html
    assert 'AcceptingTeacher' in dash_html

    # Forged POST targeting opted-out teacher directly is rejected without notifying teacher_user
    r_blocked = client.post('/my-account/message', data={
        'request_kind': 'portal_message',
        'teacher_id': str(teacher_user.id),
        'title': 'Direct Attempt',
        'message': 'Please reply',
    }, follow_redirects=True)
    assert 'not currently accepting direct messages' in r_blocked.get_data(as_text=True)
    assert TeacherNotification.query.filter_by(teacher_id=teacher_user.id).count() == 0

    # Message with empty teacher_id still delivers to Administrators
    r_adm = client.post('/my-account/message', data={
        'request_kind': 'portal_message',
        'teacher_id': '',
        'title': 'General Note',
        'message': 'Question for admins',
    }, follow_redirects=True)
    assert 'Admin' in r_adm.get_data(as_text=True)
    assert AdminNotification.query.filter_by(notification_type='portal_message', actor_id=ga.id).count() == 1
    assert TeacherNotification.query.filter_by(teacher_id=teacher_user.id).count() == 0


def test_login_gating_unregistered_prompt_forgot_code_and_dedicated_feedback(
    app, client, db, admin_user, teacher_user, sample_subject, sample_page, sample_questions
):
    """Unauthenticated Exams/Quizzes/Hidden Exams/Comments/Feedback gate to /portal/access; unregistered email prompts auto-signup; /feedback works cleanly."""
    pe = PrivateExam(
        subject_id=sample_subject.id,
        title='Gated Hidden',
        access_token='GATEDTOKEN777777',
        restrict_to_assigned_students=True,
        created_by_id=teacher_user.id,
    )
    db.session.add(pe)
    db.session.commit()

    # 1. All 5 public interactive endpoints redirect anonymous users to /portal/access
    for method, path in [
        ('get', f'/subject/{sample_subject.slug}/exam'),
        ('get', f'/subject/{sample_subject.slug}/lecture/{sample_page.id}/quiz'),
        ('get', f'/exam/link/{pe.access_token}'),
        ('get', '/feedback'),
        ('post', f'/subject/{sample_subject.slug}/page/{sample_page.id}/comment'),
    ]:
        resp = client.get(path) if method == 'get' else client.post(path, data={'comment_text': 'hi'})
        assert resp.status_code == 302
        assert '/portal/access' in resp.headers['Location']

    # 2. OTP API rejects Guest/Student OTPs cleanly
    assert client.post('/api/email/send-otp', json={'email': 'anyone@example.com', 'purpose': 'guest'}).status_code == 400

    # 3. Unregistered email prompt -> asks "Is <email> your real email address?" -> links to prefilled Sign Up
    r_unreg = client.post('/portal/access', data={
        'email': 'brandnew.visitor@example.com',
        'access_code': '',
    }, follow_redirects=True)
    unreg_html = r_unreg.get_data(as_text=True)
    assert 'brandnew.visitor@example.com' in unreg_html
    assert 'your real email address?' in unreg_html
    assert 'tab=signup' in unreg_html

    # Prefilled signup link shows auto-filled email in Sign Up tab
    signup_page_html = client.get('/portal/access?tab=signup&email=brandnew.visitor@example.com').get_data(as_text=True)
    assert 'value="brandnew.visitor@example.com"' in signup_page_html

    # 4. Complete signup -> Forgot Code sends 8-char code back -> Login -> /feedback page & Admin reply history
    client.post('/portal/signup', data={
        'name_en': 'Brand New',
        'name_ku': 'میوانی نوێ',
        'email': 'brandnew.visitor@example.com',
        'birth_date': '2003-09-09',
        'gender': 'male',
    }, follow_redirects=True)
    acc = Student.query.filter_by(email='brandnew.visitor@example.com').first()
    assert acc is not None and len(acc.student_code) == 8

    app.extensions['outbox'] = []
    client.post('/portal/forgot-code', data={'email': 'brandnew.visitor@example.com'}, follow_redirects=True)
    assert any(
        m['template_key'] == 'guest_code_resend' and acc.student_code in m['text_body']
        for m in app.extensions['outbox']
    )

    login_portal_account(client, acc.email, acc.student_code)
    assert 'id="footerFeedbackModal"' not in client.get('/').get_data(as_text=True)

    r_fb_get = client.get('/feedback')
    assert r_fb_get.status_code == 200
    assert 'Share Your Feedback' in r_fb_get.get_data(as_text=True)

    client.post('/feedback', data={'feedback_text': 'Dedicated page is super clean!'}, follow_redirects=True)
    fb = UserFeedback.query.filter_by(student_record_id=acc.id).first()
    assert fb is not None

    # Admin replies and user sees reply right on /feedback
    c_adm = app.test_client()
    _login(c_adm, 'admin@test.com', 'admin123')
    c_adm.post(f'/admin/feedback/{fb.id}/reply', data={'admin_reply': 'Thanks for testing v0.9.7!'}, follow_redirects=True)
    c_adm.get('/logout')

    fb_after = client.get('/feedback').get_data(as_text=True)
    assert 'Dedicated page is super clean!' in fb_after
    assert 'Thanks for testing v0.9.7!' in fb_after


def test_footer_contacts_manager_and_appearance_customization(client, db, admin_user, teacher_user):
    """Admins customize footer contacts (Email, Phone, FB, IG, X), ordering, visibility, and card/button styling."""
    # Non-admins blocked from footer manager routes
    _login(client, 'teacher@test.com', 'teacher123')
    assert client.post('/admin/footer/config', data={'layout': 'cards'}).status_code == 403
    assert client.post('/admin/footer/item/add', data={'item_type': 'custom', 'value': 'x'}).status_code == 403
    client.get('/logout')

    _login(client, 'admin@test.com', 'admin123')
    cms_html = client.get('/admin/edit/about?section=footer').get_data(as_text=True)
    assert 'Footer Contacts Order' in cms_html
    assert 'id="addFooterTypeSelect"' in cms_html
    # 5 default contact starters seeded automatically
    assert FooterContactItem.query.count() == 5

    # Update global footer layout & heading
    client.post('/admin/footer/config', data={
        'heading_en': 'Reach StatInfoPRO',
        'heading_ku': 'پەیوەندیمان پێوە بکە',
        'layout': 'cards',
        'button_style': 'filled',
        'show_feedback_btn': 'on',
        'feedback_label_en': 'Give Feedback',
        'feedback_label_ku': 'فیدباک بنێرە',
    }, follow_redirects=True)

    # Edit default items & add a custom channel
    fb_item = FooterContactItem.query.filter_by(item_type='facebook').first()
    client.post(f'/admin/footer/item/{fb_item.id}/edit', data={
        'item_type': 'facebook',
        'value': 'statinfopro.official',
        'label_en': 'Our Facebook',
        'label_ku': 'فەیسبووکمان',
        'display_mode': 'icon_and_label',
        'color_style': 'primary',
        'is_visible': 'on',
    }, follow_redirects=True)

    phone_item = FooterContactItem.query.filter_by(item_type='phone').first()
    client.post(f'/admin/footer/item/{phone_item.id}/edit', data={
        'item_type': 'phone',
        'value': '+964 750 123 4567',
        'label_en': 'Call Us',
        'label_ku': 'پەیوەندی',
        'display_mode': 'icon_and_value',
        'color_style': 'success',
        'is_visible': 'on',
    }, follow_redirects=True)

    client.post('/admin/footer/item/add', data={
        'item_type': 'telegram',
        'value': '@statinfopro_tg',
        'label_en': 'Telegram',
        'label_ku': 'تێلیگرام',
        'display_mode': 'icon_and_label',
        'color_style': 'custom',
        'custom_color': '#229ED9',
        'is_visible': 'on',
    }, follow_redirects=True)
    tg_item = FooterContactItem.query.filter_by(item_type='telegram').first()
    assert tg_item is not None and tg_item.resolved_href() == 'https://t.me/statinfopro_tg'

    # Move Telegram up & test visibility toggle
    old_order = tg_item.sort_order
    client.post(f'/admin/footer/item/{tg_item.id}/move/up', follow_redirects=True)
    db.session.refresh(tg_item)
    assert tg_item.sort_order < old_order

    x_item = FooterContactItem.query.filter_by(item_type='x').first()
    client.post(f'/admin/footer/item/{x_item.id}/toggle', follow_redirects=True)
    db.session.refresh(x_item)
    assert x_item.is_visible is True
    client.post(f'/admin/footer/item/{x_item.id}/toggle', follow_redirects=True)
    db.session.refresh(x_item)
    assert x_item.is_visible is False

    # Verify public footer reflects normalized links, heading, feedback button, and excludes hidden X
    pub_html = client.get('/').get_data(as_text=True)
    assert 'Reach StatInfoPRO' in pub_html
    assert 'Give Feedback' in pub_html
    assert 'https://facebook.com/statinfopro.official' in pub_html
    assert 'tel:+9647501234567' in pub_html
    assert 'https://t.me/statinfopro_tg' in pub_html
    assert 'https://x.com/' not in pub_html

    # Delete added Telegram item
    client.post(f'/admin/footer/item/{tg_item.id}/delete', follow_redirects=True)
    assert FooterContactItem.query.filter_by(item_type='telegram').count() == 0


def test_staff_lookup_attach_student_and_promote_guest_with_email_rules(app, client, db, admin_user, teacher_user, sample_subject):
    """Teachers lookup & attach existing Students/Guests: emails on teacher add when alerts enabled, and always emails on Guest->Student promotion."""
    t2 = _create_teacher(db, 'SecondTeacher', 'teacher2@test.com')
    db.session.add(SubjectTeacher(subject_id=sample_subject.id, teacher_id=teacher_user.id, is_primary=True, show_name=True))

    # Student 1 with notifications ON, Student 2 with notifications OFF
    s1 = Student(
        is_student=True, name_en='Nali Notified', name_ku='نالی', email='nali@example.com',
        birth_date=date(2002, 1, 1), gender='male', department_en='Math', department_ku='بیرکاری',
        student_code='NALI1111', email_notifications_enabled=True, created_by_id=teacher_user.id,
    )
    s2 = Student(
        is_student=True, name_en='Maha Muted', name_ku='مەها', email='maha@example.com',
        birth_date=date(2002, 2, 2), gender='female', department_en='Stats', department_ku='ئامار',
        student_code='MAHA2222', email_notifications_enabled=False, created_by_id=teacher_user.id,
    )
    guest_u = Student(
        is_student=False, name_en='Chnar Guest', name_ku='چنار', email='chnar.guest@example.com',
        birth_date=date(2001, 6, 6), gender='female', department_en='', department_ku='',
        student_code='CHNAR333', bio_en='Early visitor', bio_ku='سەردانیکەر', email_notifications_enabled=False,
    )
    db.session.add_all([s1, s2, guest_u])
    db.session.flush()
    db.session.add_all([
        StudentTeacher(student_id=s1.id, teacher_id=teacher_user.id),
        StudentTeacher(student_id=s2.id, teacher_id=teacher_user.id),
        ExamResult(score=92, correct_count=9, total_questions=10, subject_id=sample_subject.id, student_record_id=guest_u.id),
    ])
    db.session.commit()

    # Teacher 2 searches via /staff/students/lookup
    _login(client, 'teacher2@test.com', 'teacher2pw')
    lookup_res = client.get('/staff/students/lookup?q=chnar').get_json()['results']
    assert len(lookup_res) == 1
    assert lookup_res[0]['role'] == 'guest' and lookup_res[0]['code'] == ''

    # Attach s1 (notifications ON) -> sends student_new_teacher_assigned
    app.extensions['outbox'] = []
    client.post('/staff/students/attach', data={'account_id': s1.id}, follow_redirects=True)
    assert StudentTeacher.query.filter_by(student_id=s1.id, teacher_id=t2.id).count() == 1
    assert any(m['template_key'] == 'student_new_teacher_assigned' and m['to'] == 'nali@example.com' for m in app.extensions['outbox'])

    # Attach s2 (notifications OFF) -> links WITHOUT sending email
    app.extensions['outbox'] = []
    client.post('/staff/students/attach', data={'account_id': s2.id}, follow_redirects=True)
    assert StudentTeacher.query.filter_by(student_id=s2.id, teacher_id=t2.id).count() == 1
    assert not any(m['to'] == 'maha@example.com' for m in app.extensions['outbox'])

    # Attach Guest Chnar -> promotes to Student, preserves CHNAR333 & 92% score, emails guest_promoted_to_student!
    app.extensions['outbox'] = []
    client.post('/staff/students/attach', data={
        'account_id': guest_u.id,
        'department_en': 'Applied Statistics',
        'department_ku': 'ئاماری کارپێکراو',
    }, follow_redirects=True)
    db.session.refresh(guest_u)
    assert guest_u.is_student is True
    assert guest_u.student_code == 'CHNAR333'
    assert guest_u.department_en == 'Applied Statistics'
    assert ExamResult.query.filter_by(student_record_id=guest_u.id, score=92).count() == 1
    assert any(
        m['template_key'] == 'guest_promoted_to_student'
        and m['to'] == 'chnar.guest@example.com'
        and 'CHNAR333' in m['text_body']
        for m in app.extensions['outbox']
    )

    # Admin can create a Guest directly from /staff/students too
    client.get('/logout')
    _login(client, 'admin@test.com', 'admin123')
    client.post('/staff/students', data={
        'account_role': 'guest',
        'name_en': 'StaffHub Guest',
        'name_ku': 'میوانی ستاف',
        'email': 'staffhub.guest@example.com',
        'birth_date': '2003-03-03',
        'gender': 'male',
    }, follow_redirects=True)
    sg = Student.query.filter_by(email='staffhub.guest@example.com').first()
    assert sg is not None and sg.is_student is False and len(sg.student_code) == 8


def test_per_student_hidden_exam_selection_403_and_emails_plus_34csv_roundtrip(
    app, client, db, admin_user, teacher_user, sample_subject
):
    """Hidden exams restrict access strictly to selected students, email link + 8-char code, and roundtrip in 34-CSV backup."""
    db.session.add(SubjectTeacher(subject_id=sample_subject.id, teacher_id=teacher_user.id, is_primary=True, show_name=True))
    stu_a = Student(
        is_student=True, name_en='Selected Ali', name_ku='عەلی', email='ali.sel@example.com',
        birth_date=date(2002, 4, 1), gender='male', department_en='Stats', department_ku='ئامار',
        student_code='ALICODE1', created_by_id=teacher_user.id,
    )
    stu_b = Student(
        is_student=True, name_en='Excluded Tara', name_ku='تارا', email='tara.exc@example.com',
        birth_date=date(2002, 5, 2), gender='female', department_en='Stats', department_ku='ئامار',
        student_code='TARACOD2', created_by_id=teacher_user.id,
    )
    pq = PrivateQuestion(
        subject_id=sample_subject.id, question_text='Confidential Q?',
        option_a='Yes', option_b='No', option_c='Maybe', option_d='None', correct_answer='A',
    )
    db.session.add_all([stu_a, stu_b, pq])
    db.session.flush()
    db.session.add_all([
        StudentTeacher(student_id=stu_a.id, teacher_id=teacher_user.id),
        StudentTeacher(student_id=stu_b.id, teacher_id=teacher_user.id),
    ])
    db.session.commit()

    # Teacher creates hidden exam choosing ONLY stu_a
    _login(client, 'teacher@test.com', 'teacher123')
    app.extensions['outbox'] = []
    client.post(f'/teacher/private_exam/{sample_subject.id}/create', data={
        'title': 'Selected Group Midterm',
        'title_kurdish': 'تاقیکردنەوەی گرووپی هەڵبژێردراو',
        'student_ids': [str(stu_a.id)],
    }, follow_redirects=True)
    pe = PrivateExam.query.filter_by(title='Selected Group Midterm').first()
    assert pe is not None and pe.restrict_to_assigned_students is True
    assert [link.student_id for link in PrivateExamStudent.query.filter_by(private_exam_id=pe.id).all()] == [stu_a.id]

    # Attach pq to pe
    db.session.add(PrivateExamQuestion(private_exam_id=pe.id, private_question_id=pq.id))
    db.session.commit()

    # ONLY stu_a received 'hidden_exam_assigned' with link + their 8-char code!
    a_mails = [m for m in app.extensions['outbox'] if m['template_key'] == 'hidden_exam_assigned' and m['to'] == 'ali.sel@example.com']
    b_mails = [m for m in app.extensions['outbox'] if m['template_key'] == 'hidden_exam_assigned' and m['to'] == 'tara.exc@example.com']
    assert len(a_mails) == 1
    assert pe.access_token in a_mails[0]['text_body']
    assert 'ALICODE1' in a_mails[0]['text_body']
    assert len(b_mails) == 0
    client.get('/logout')

    # Unselected student Tara -> strict 403 block on GET and POST submit!
    c_b = app.test_client()
    login_portal_account(c_b, stu_b.email, stu_b.student_code)
    r_b_get = c_b.get(f'/exam/link/{pe.access_token}')
    assert r_b_get.status_code == 403
    assert b'Confidential Q?' not in r_b_get.data
    r_b_post = c_b.post(f'/exam/link/{pe.access_token}/submit', data={f'q_{pq.id}': 'A'})
    assert r_b_post.status_code == 403

    # Selected student Ali -> 200 & submits for 100%
    c_a = app.test_client()
    login_portal_account(c_a, stu_a.email, stu_a.student_code)
    r_a_get = c_a.get(f'/exam/link/{pe.access_token}')
    assert r_a_get.status_code == 200
    assert b'Confidential Q?' in r_a_get.data
    r_a_sub = c_a.post(f'/exam/link/{pe.access_token}/submit', data={f'q_{pq.id}': 'A'}, follow_redirects=True)
    assert b'Score: 1/1 (100%)' in r_a_sub.data

    # Update assigned students using Select All -> adds ONLY stu_b and emails ONLY stu_b!
    _login(client, 'teacher@test.com', 'teacher123')
    app.extensions['outbox'] = []
    client.post(f'/teacher/private_exam/{pe.id}/students', data={'select_all_students': 'on'}, follow_redirects=True)
    assert PrivateExamStudent.query.filter_by(private_exam_id=pe.id).count() == 2
    assert any(m['template_key'] == 'hidden_exam_assigned' and m['to'] == 'tara.exc@example.com' and 'TARACOD2' in m['text_body'] for m in app.extensions['outbox'])
    assert not any(m['template_key'] == 'hidden_exam_assigned' and m['to'] == 'ali.sel@example.com' for m in app.extensions['outbox'])
    assert c_b.get(f'/exam/link/{pe.access_token}').status_code == 200
    client.get('/logout')

    # Full 34-CSV Backup -> Wipe -> Restore preserves PrivateExamStudent, FooterContactItem, accept_student_messages, Student bilingual fields
    teacher_user.accept_student_messages = False
    db.session.commit()

    _login(client, 'admin@test.com', 'admin123')
    client.post('/admin/footer/config', data={'heading_en': 'Saved Footer Title', 'heading_ku': 'پێپەڕە', 'layout': 'inline', 'button_style': 'outline', 'show_feedback_btn': 'on'})
    client.post('/admin/footer/item/add', data={'item_type': 'youtube', 'value': 'statinfopro_yt', 'label_en': 'YouTube', 'label_ku': 'یوتیوب', 'is_visible': 'on'})
    zip_bytes = client.get('/admin/export/full_backup').data
    with zipfile.ZipFile(io.BytesIO(zip_bytes), 'r') as zf:
        names = set(zf.namelist())
        assert '33_private_exam_students.csv' in names
        assert '34_footer_contacts.csv' in names
        assert len(names) == 39

    client.post('/admin/system/wipe_clean', data={'confirm_wipe': 'y'}, follow_redirects=True)
    assert PrivateExamStudent.query.count() == 0
    assert FooterContactItem.query.filter_by(item_type='youtube').count() == 0

    client.post('/setup', data={
        'username': 'TempAdmin', 'email': 'tmp@test.com', 'password': 'tmppassword', 'confirm_password': 'tmppassword',
    })
    _login(client, 'tmp@test.com', 'tmppassword')
    r_res = client.post(
        '/admin/system/restore',
        data={'backup_file': (io.BytesIO(zip_bytes), 'backup.zip'), 'confirm_wipe': 'y'},
        content_type='multipart/form-data',
        follow_redirects=True,
    )
    assert r_res.status_code == 200
    assert PrivateExamStudent.query.count() == 2
    assert FooterContactItem.query.filter_by(item_type='youtube').count() == 1
    restored_t = User.query.filter_by(email='teacher@test.com').first()
    assert restored_t is not None and restored_t.accept_student_messages is False
    restored_cfg = SiteInfo.query.filter_by(key='footer_config').first()
    assert restored_cfg is not None and 'Saved Footer Title' in (restored_cfg.content or '')


def test_sorani_kurdish_po_catalog_has_zero_missing_or_fuzzy():
    """Verify compiled Sorani Kurdish catalog has zero empty or fuzzy strings."""
    po_path = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        'app', 'translations', 'ku', 'LC_MESSAGES', 'messages.po'
    )
    with open(po_path, 'rb') as f:
        cat = pofile.read_po(f)
    untranslated = [m.id for m in cat if m.id and not isinstance(m.id, tuple) and (not m.string or m.fuzzy or 'fuzzy' in m.flags)]
    assert untranslated == [], f"Missing/fuzzy Kurdish entries found: {untranslated}"
