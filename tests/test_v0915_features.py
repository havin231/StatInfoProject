"""
v0.9.15 Comprehensive Tests covering all 11 implemented features:
1. Per-real-client-IP rate limiting (ProxyFix + get_real_client_ip, 10 per 15 minutes, POST-only on /teacher/apply).
2. Admin Email Queue Control Center (?tab=queue & /admin/emails/queue/policy) + per-type queue vs immediate routing.
3. Emergency Auto-Backup Delivery Mode (backup_emergency_mode=True bypassing quota/cooldowns/stretching).
4. Admin-only, mobile-only bottom Logout button rendered strictly on admin_dashboard.html.
5. Teacher Application Kurdish Bio (bio_ku) & Kurdish Purpose (reason_ku) -> review -> approval -> profile -> 39-CSV backup.
6. Admin-only Ultra-Detailed Selective CSV Export Center (/admin/export/selective, /preview, /download + audit log).
7. Hidden Exam shuffle controls editable at creation & via #editPrivExamModal settings update.
8. One-Time-Only Hidden Exams preventing repeat student attempts while keeping Mistake Review accessible.
9. Home page Subject-card Bookmarked Lectures % bar & Subject page direct AJAX Bookmark toggle button.
10. Staff Exam Preview Mode across Public Exam, Lecture Quiz & Hidden Exam with zero DB/analytics writes.
11. IF-THEN All Email Placeholders Reference Box (#allPlaceholdersRefBox) & build_placeholder_catalog().
"""
from datetime import date, datetime, timedelta
import io
import zipfile

from app import create_app, db as _db
from app.automation_engine import build_automation_ui_metadata, build_placeholder_catalog
from app.email_service import (
    enqueue_email,
    get_email_settings,
    send_email,
)
from app.models import (
    AdminAuditLog,
    EmailQueueJob,
    EmailSenderAccount,
    ExamAttemptAnswer,
    ExamResult,
    Page,
    PrivateExam,
    PrivateExamQuestion,
    PrivateExamStudent,
    PrivateQuestion,
    Student,
    StudentTeacher,
    SubjectTeacher,
    TeacherRequest,
    User,
    WeakTopicMastery,
)
from app.routes.analytics import run_scheduled_backup
from tests.conftest import TestConfig, login_portal_account, verify_otp_for_email


def _login_staff(client, email, password):
    return client.post('/login', data={'email': email, 'password': password}, follow_redirects=True)


def _create_student(db, teacher, name_en='Student Test', email='student.v0915@test.com', code='STUV9151'):
    stu = Student(
        name_en=name_en,
        name_ku=name_en,
        email=email,
        email_verified=True,
        is_student=True,
        birth_date=date(2002, 4, 15),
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


# ---------------------------------------------------------------------------
# 1. Per-Real-Client-IP Rate Limiting (10 per 15 minutes, POST-only)
# ---------------------------------------------------------------------------
def test_rate_limiting_per_real_ip_and_post_only():
    class RateLimitConfig(TestConfig):
        RATELIMIT_ENABLED = True
        RATELIMIT_STORAGE_URI = 'memory://'

    rl_app = create_app(RateLimitConfig)
    with rl_app.app_context():
        _db.create_all()
        try:
            rl_client = rl_app.test_client()

            # Repeated GET reloads on /teacher/apply MUST NOT trigger rate limiting
            for _ in range(15):
                r_get = rl_client.get(
                    '/teacher/apply',
                    environ_base={'HTTP_X_FORWARDED_FOR': '203.0.113.10'},
                )
                assert r_get.status_code == 200

            # 10 POST attempts from IP 203.0.113.10 succeed (not 429); 11th returns 429
            for i in range(10):
                r_post = rl_client.post(
                    '/teacher/apply',
                    data={'name_en': f'Spammer {i}', 'email': 'bad@example.com'},
                    environ_base={'HTTP_X_FORWARDED_FOR': '203.0.113.10'},
                )
                assert r_post.status_code != 429, f'POST #{i + 1} hit 429 early'

            r_blocked = rl_client.post(
                '/teacher/apply',
                data={'name_en': 'Spammer 11', 'email': 'bad@example.com'},
                environ_base={'HTTP_X_FORWARDED_FOR': '203.0.113.10'},
            )
            assert r_blocked.status_code == 429

            # Different client IP (phone / another user) MUST NOT be locked out
            r_other_ip = rl_client.post(
                '/teacher/apply',
                data={'name_en': 'Valid User', 'email': 'valid@example.com'},
                environ_base={'HTTP_X_FORWARDED_FOR': '203.0.113.20'},
            )
            assert r_other_ip.status_code != 429
        finally:
            _db.session.remove()
            _db.drop_all()


# ---------------------------------------------------------------------------
# 2. Admin Email Queue Control Center (?tab=queue & routing policy)
# ---------------------------------------------------------------------------
def test_email_queue_control_center_and_routing_policy(app, client, db, admin_user, teacher_user):
    # Teacher forbidden from saving queue policy
    _login_staff(client, 'teacher@test.com', 'teacher123')
    r_forbid = client.post('/admin/emails/queue/policy', data={'policy_automation_rules': 'immediate'})
    assert r_forbid.status_code == 403
    client.get('/logout')

    # Admin loads Queue Control tab
    _login_staff(client, 'admin@test.com', 'admin123')
    r_tab = client.get('/admin/emails?tab=queue')
    assert r_tab.status_code == 200
    html = r_tab.get_data(as_text=True)
    assert 'Queue Automation &amp; Email Routing Policy' in html or 'Queue Automation & Email Routing Policy' in html
    assert 'queue_auto_process' in html

    # Save policy: disable auto_process, route automation_rules -> immediate, portal_notifications -> queue
    r_save = client.post(
        '/admin/emails/queue/policy',
        data={
            'policy_portal_notifications': 'queue',
            'policy_admin_mirrors': 'queue',
            'policy_daily_digests': 'queue',
            'policy_automation_rules': 'immediate',
            'policy_bulk_welcome': 'queue',
            'policy_essential_fallback': 'queue',
        },
        follow_redirects=True,
    )
    assert r_save.status_code == 200

    es = get_email_settings()
    assert es.queue_auto_process is False
    audit = AdminAuditLog.query.filter_by(action_type='email_queue_policy_updated').first()
    assert audit is not None

    # Verify runtime routing honors the admin policy even when EMAIL_QUEUE_DEFER=True
    app.extensions['outbox'] = []
    app.config['EMAIL_QUEUE_DEFER'] = True
    try:
        ok_imm, err_imm = enqueue_email(
            'rule.hit@example.com',
            'Automation Immediate',
            'Sent right away',
            email_type='automation_rules',
        )
        assert ok_imm is True and err_imm is None
        assert len(app.extensions['outbox']) == 1
        assert EmailQueueJob.query.count() == 0

        ok_q, err_q = enqueue_email(
            'portal.stu@example.com',
            'Portal Queued',
            'Deferred to queue',
            email_type='portal_notifications',
        )
        assert ok_q is True and err_q is None
        assert len(app.extensions['outbox']) == 1
        assert EmailQueueJob.query.filter_by(status='pending', recipient_email='portal.stu@example.com').count() == 1
    finally:
        app.config['EMAIL_QUEUE_DEFER'] = False


# ---------------------------------------------------------------------------
# 3. Emergency Auto-Backup Delivery Mode
# ---------------------------------------------------------------------------
def test_emergency_auto_backup_bypasses_quota_cooldown_and_stretching(app, client, db, admin_user, tmp_path):
    app.instance_path = str(tmp_path)
    _login_staff(client, 'admin@test.com', 'admin123')

    # Save Emergency Mode via /admin/backup/settings
    r_cfg = client.post(
        '/admin/backup/settings',
        data={
            'auto_backup_enabled': 'y',
            'auto_backup_email': 'admin@test.com',
            'auto_backup_interval_hours': '6',
            'backup_emergency_mode': 'y',
        },
        follow_redirects=True,
    )
    assert r_cfg.status_code == 200

    es = get_email_settings()
    assert es.backup_emergency_mode is True
    assert es.auto_backup_enabled is True
    es.last_auto_backup_at = datetime.utcnow() - timedelta(hours=7)

    # Simulate active sender cooldown & tight limit on configured sender
    sender = EmailSenderAccount(
        label='Cooled Down Sender',
        provider='gmail',
        sender_email='sender@gmail.com',
        smtp_username='sender@gmail.com',
        smtp_password='app-pass',
        daily_limit=1,
        is_active=True,
        cooldown_until=datetime.utcnow() + timedelta(minutes=15),
        priority=1,
    )
    db.session.add(sender)
    db.session.commit()

    # Emergency scheduled backup MUST still deliver at all costs
    app.extensions['outbox'] = []
    sent_now, _msg_txt, zip_path = run_scheduled_backup(force=False)
    assert sent_now is True
    assert len(app.extensions['outbox']) == 1
    msg = app.extensions['outbox'][0]
    assert msg.get('to') == 'admin@test.com'
    assert msg.get('attachments') and msg['attachments'][0]['filename'].endswith('.zip')

    # Restore Center shows Emergency indicator
    r_rc = client.get('/admin/system/restore')
    assert r_rc.status_code == 200
    assert 'Emergency Delivery Active' in r_rc.get_data(as_text=True)


# ---------------------------------------------------------------------------
# 4. Admin-Only, Mobile-Only Bottom Logout Button Location
# ---------------------------------------------------------------------------
def test_admin_only_mobile_bottom_logout_strictly_scoped(app, client, db, admin_user, teacher_user):
    # Admin dashboard (/teacher/dashboard renders admin_dashboard.html for admins)
    _login_staff(client, 'admin@test.com', 'admin123')
    adm_html = client.get('/teacher/dashboard').get_data(as_text=True)
    assert 'id="adminMobileLogoutWrap"' in adm_html
    assert 'id="adminMobileLogoutBtn"' in adm_html
    assert 'd-md-none' in adm_html

    # Admin visiting /, /public/stats -> absent
    assert 'adminMobileLogoutBtn' not in client.get('/').get_data(as_text=True)
    assert 'adminMobileLogoutBtn' not in client.get('/public/stats').get_data(as_text=True)
    client.get('/logout')

    # Teacher visiting /teacher/dashboard, / -> absent
    _login_staff(client, 'teacher@test.com', 'teacher123')
    assert 'adminMobileLogoutBtn' not in client.get('/teacher/dashboard').get_data(as_text=True)
    assert 'adminMobileLogoutBtn' not in client.get('/').get_data(as_text=True)
    client.get('/logout')

    # Portal student visiting /my-account -> absent
    _create_student(db, teacher_user, email='mob.stu@test.com', code='MOBS9151')
    login_portal_account(client, 'mob.stu@test.com', 'MOBS9151')
    assert 'adminMobileLogoutBtn' not in client.get('/my-account').get_data(as_text=True)


# ---------------------------------------------------------------------------
# 5. Teacher Application Kurdish Bio & Purpose -> Approval -> Profile -> Backup
# ---------------------------------------------------------------------------
def test_teacher_apply_kurdish_bio_and_purpose_end_to_end(app, client, db, admin_user, sample_subject):
    app.extensions['outbox'] = []
    otp = verify_otp_for_email(app, client, 'kurdish.prof@example.com', purpose='teacher_apply')

    r_apply = client.post(
        '/teacher/apply',
        data={
            'name_en': 'Dr. Dara Hassan',
            'name_ku': 'د. دارا حەسەن',
            'email': 'kurdish.prof@example.com',
            'password': 'StrongPassword123!',
            'confirm_password': 'StrongPassword123!',
            'gender': 'male',
            'birth_date': '1990-05-10',
            'email_otp': otp,
            'bio': 'Professor of Applied Statistics',
            'bio_ku': 'پرۆفیسۆری ئاماری جێبەجێکراو',
            'reason': 'I want to teach Probability & Regression.',
            'reason_ku': 'دەمەوێت وانەی ئەگەر و پاشەکشێ بڵێمەوە.',
        },
        follow_redirects=True,
    )
    assert r_apply.status_code == 200

    req = TeacherRequest.query.filter_by(email='kurdish.prof@example.com').first()
    assert req is not None
    assert req.bio_ku == 'پرۆفیسۆری ئاماری جێبەجێکراو'
    assert req.reason_ku == 'دەمەوێت وانەی ئەگەر و پاشەکشێ بڵێمەوە.'

    # Admin sees both KU fields in teacher requests review page
    _login_staff(client, 'admin@test.com', 'admin123')
    reqs_html = client.get('/admin/teacher-requests').get_data(as_text=True)
    assert 'پرۆفیسۆری ئاماری جێبەجێکراو' in reqs_html
    assert 'دەمەوێت وانەی ئەگەر و پاشەکشێ بڵێمەوە.' in reqs_html

    # Approving copies bio_ku onto User
    r_appv = client.post(
        f'/admin/teacher-requests/{req.id}/approve',
        data={'admin_note': 'Welcome aboard'},
        follow_redirects=True,
    )
    assert r_appv.status_code == 200
    created_teacher = User.query.filter_by(email='kurdish.prof@example.com').first()
    assert created_teacher is not None
    assert created_teacher.bio_ku == 'پرۆفیسۆری ئاماری جێبەجێکراو'

    # Public teacher profile renders KU bio when site language is KU
    client.get('/set-lang/ku')
    prof_ku = client.get(f'/teacher/{created_teacher.id}/profile').get_data(as_text=True)
    assert 'پرۆفیسۆری ئاماری جێبەجێکراو' in prof_ku
    client.get('/set-lang/en')

    # Full 39-CSV backup preserves User.bio_ku & TeacherRequest.bio_ku/reason_ku
    z_resp = client.get('/admin/export/full_backup')
    assert z_resp.status_code == 200
    zf = zipfile.ZipFile(io.BytesIO(z_resp.data))
    users_csv = zf.read('1_users.csv').decode('utf-8-sig')
    reqs_csv = zf.read('14_teacher_requests.csv').decode('utf-8-sig')
    assert 'Bio_KU' in users_csv and 'پرۆفیسۆری ئاماری جێبەجێکراو' in users_csv
    assert 'Reason_KU' in reqs_csv and 'دەمەوێت وانەی ئەگەر و پاشەکشێ بڵێمەوە.' in reqs_csv


# ---------------------------------------------------------------------------
# 6. Admin-Only Ultra-Detailed Selective CSV Export Center
# ---------------------------------------------------------------------------
def test_selective_csv_export_center_admin_only_and_filters(app, client, db, admin_user, teacher_user, sample_subject, sample_questions):
    # Teacher & anonymous blocked with 403 / redirect
    assert client.get('/admin/export/selective').status_code in (302, 403)
    _login_staff(client, 'teacher@test.com', 'teacher123')
    assert client.get('/admin/export/selective').status_code == 403
    assert client.post('/admin/export/selective/preview', json={'tables': []}).status_code == 403
    assert client.post('/admin/export/selective/download', json={'tables': []}).status_code == 403
    client.get('/logout')

    # Admin loads page & executes filtered preview + CSV + multi-table ZIP download
    _login_staff(client, 'admin@test.com', 'admin123')
    r_page = client.get('/admin/export/selective')
    assert r_page.status_code == 200
    page_html = r_page.get_data(as_text=True)
    assert 'Selective CSV Export Center' in page_html
    assert '/teacher/dashboard' in page_html

    # Preview 1 filtered question row with selected columns only
    prev_payload = {
        'tables': [
            {
                'key': 'questions',
                'columns': ['ID', 'Question_Text'],
                'filters': {
                    'specific': {'subject_id': str(sample_subject.id)},
                    'column_rules': [{'column': 'Question_Text', 'op': 'contains', 'value': '2 + 2'}],
                },
            }
        ]
    }
    r_prev = client.post('/admin/export/selective/preview', json=prev_payload)
    assert r_prev.status_code == 200
    pdata = r_prev.get_json()
    assert pdata['status'] == 'ok' and len(pdata['previews']) == 1
    assert pdata['previews'][0]['total_matched'] == 1
    assert pdata['previews'][0]['headers'] == ['ID', 'Question_Text']
    assert 'What is 2 + 2?' in pdata['previews'][0]['rows'][0][1]

    # Single-table download returns standalone filtered .csv
    r_csv = client.post('/admin/export/selective/download', json=prev_payload)
    assert r_csv.status_code == 200
    assert 'text/csv' in r_csv.content_type
    assert '.csv' in r_csv.headers.get('Content-Disposition', '')
    csv_text = r_csv.data.decode('utf-8-sig')
    lines = [ln for ln in csv_text.strip().splitlines() if ln.strip()]
    assert lines[0] == '"ID","Question_Text"'
    assert len(lines) == 2
    assert 'What is 2 + 2?' in lines[1]

    # Multi-table download returns filtered .zip containing only chosen CSVs
    multi_payload = {
        'tables': [
            {'key': 'subjects', 'columns': ['ID', 'Name'], 'filters': {}},
            prev_payload['tables'][0],
        ]
    }
    r_zip = client.post('/admin/export/selective/download', json=multi_payload)
    assert r_zip.status_code == 200
    assert 'zip' in r_zip.content_type
    zf = zipfile.ZipFile(io.BytesIO(r_zip.data))
    names = sorted(zf.namelist())
    assert len(names) == 2

    audit = AdminAuditLog.query.filter_by(action_type='selective_csv_exported').order_by(AdminAuditLog.id.desc()).first()
    assert audit is not None


# ---------------------------------------------------------------------------
# 7. Hidden Exam Shuffle Editable at Creation & via Modal Settings
# ---------------------------------------------------------------------------
def test_hidden_exam_shuffle_editable_create_and_modal(app, client, db, teacher_user, sample_subject):
    db.session.add(SubjectTeacher(subject_id=sample_subject.id, teacher_id=teacher_user.id, is_primary=True, show_name=True))
    db.session.commit()
    stu = _create_student(db, teacher_user, email='priv.shuf@test.com', code='PSHF9151')

    _login_staff(client, 'teacher@test.com', 'teacher123')
    builder_html = client.get(f'/teacher/builder/private_exams?subject={sample_subject.id}').get_data(as_text=True)
    assert 'shuffle_questions' in builder_html
    assert 'shuffle_options' in builder_html
    assert 'question_limit' in builder_html

    # Create Hidden Exam with shuffle settings enabled
    r_create = client.post(
        f'/teacher/private_exam/{sample_subject.id}/create',
        data={
            'title': 'Hidden Shuffle V1',
            'title_kurdish': 'تاقیکردنەوەی تێکەڵکراو',
            'student_ids': [str(stu.id)],
            'shuffle_questions': 'on',
            'shuffle_options': 'on',
            'question_limit': '4',
        },
        follow_redirects=True,
    )
    assert r_create.status_code == 200

    pe = PrivateExam.query.filter_by(title='Hidden Shuffle V1').first()
    assert pe is not None
    assert pe.shuffle_questions is True
    assert pe.shuffle_options is True
    assert pe.question_limit == 4

    # Builder renders clean edit modal id="editPrivExamModal<id>"
    builder_html2 = client.get(f'/teacher/builder/private_exams?subject={sample_subject.id}').get_data(as_text=True)
    assert f'id="editPrivExamModal{pe.id}"' in builder_html2

    # Edit settings via modal POST endpoint
    r_upd = client.post(
        f'/teacher/private_exam/{pe.id}/settings',
        data={
            'title': 'Hidden Shuffle V2',
            'title_kurdish': 'تاقیکردنەوەی نوێکراوە',
            'shuffle_options': 'on',
            'question_limit': '2',
            'is_active_present': '1',
            'is_active': 'on',
        },
        follow_redirects=True,
    )
    assert r_upd.status_code == 200
    db.session.refresh(pe)
    assert pe.title == 'Hidden Shuffle V2'
    assert pe.shuffle_questions is False
    assert pe.shuffle_options is True
    assert pe.question_limit == 2
    assert pe.is_active is True


# ---------------------------------------------------------------------------
# 8. One-Time-Only Hidden Exams
# ---------------------------------------------------------------------------
def test_hidden_exam_one_time_only_for_student(app, client, db, teacher_user, sample_subject):
    stu = _create_student(db, teacher_user, email='onetime.stu@test.com', code='ONCE9151')
    pe = PrivateExam(
        subject_id=sample_subject.id,
        title='Once Only Final',
        access_token='ONETIMEHIDDEN915',
        is_active=True,
        created_by_id=teacher_user.id,
    )
    db.session.add(pe)
    db.session.flush()
    db.session.add(PrivateExamStudent(private_exam_id=pe.id, student_id=stu.id))
    pq = PrivateQuestion(
        subject_id=sample_subject.id,
        question_text='Hidden Single Shot Q?',
        option_a='Yes',
        option_b='No',
        option_c='Maybe',
        option_d='Never',
        correct_answer='A',
    )
    db.session.add(pq)
    db.session.flush()
    db.session.add(PrivateExamQuestion(private_exam_id=pe.id, private_question_id=pq.id))
    db.session.commit()

    login_portal_account(client, 'onetime.stu@test.com', 'ONCE9151')

    # First GET renders exam form
    r1 = client.get(f'/exam/link/{pe.access_token}')
    assert r1.status_code == 200
    assert 'Hidden Single Shot Q?' in r1.get_data(as_text=True)

    # First submit succeeds -> creates 1 ExamResult
    r_sub1 = client.post(
        f'/exam/link/{pe.access_token}/submit',
        data={f'q_{pq.id}': 'A'},
        follow_redirects=False,
    )
    assert r_sub1.status_code == 302
    assert ExamResult.query.filter_by(private_exam_id=pe.id, student_record_id=stu.id).count() == 1
    res = ExamResult.query.filter_by(private_exam_id=pe.id, student_record_id=stu.id).first()

    # Second GET shows One-Time Only Completed view & review link (NO exam submission form)
    r2 = client.get(f'/exam/link/{pe.access_token}')
    assert r2.status_code == 200
    r2_html = r2.get_data(as_text=True)
    assert 'One-Time Only Exam' in r2_html
    assert f'/exam/review/{res.id}' in r2_html
    assert f'/exam/link/{pe.access_token}/submit' not in r2_html

    # Second POST blocked -> no duplicate ExamResult
    r_sub2 = client.post(
        f'/exam/link/{pe.access_token}/submit',
        data={f'q_{pq.id}': 'B'},
        follow_redirects=True,
    )
    assert r_sub2.status_code == 200
    assert ExamResult.query.filter_by(private_exam_id=pe.id, student_record_id=stu.id).count() == 1
    assert 'can only be taken once' in r_sub2.get_data(as_text=True)


# ---------------------------------------------------------------------------
# 9. Home Page Bookmark % Bar & Subject Page Direct Bookmark Button
# ---------------------------------------------------------------------------
def test_home_bookmark_percentage_and_subject_direct_bookmark(app, client, db, teacher_user, sample_subject, sample_page):
    page2 = Page(
        subject_id=sample_subject.id,
        title='Lecture 2: Probability',
        content_body='<p>Probability notes.</p>',
    )
    db.session.add(page2)
    db.session.commit()

    _create_student(db, teacher_user, email='bmark.stu@test.com', code='BMRK9151')
    login_portal_account(client, 'bmark.stu@test.com', 'BMRK9151')

    # Subject page has direct bookmark toggle button(s)
    subj_html = client.get(f'/subject/{sample_subject.slug}').get_data(as_text=True)
    assert 'subj-bookmark-btn' in subj_html
    assert f'id="subjBmBtn_{sample_page.id}"' in subj_html
    assert 'toggle-bookmark' in subj_html

    # Bookmark 1 of 2 lectures -> JSON OK & auto-bookmarks parent Subject
    r_tog = client.post(f'/portal/lecture/{sample_page.id}/toggle-bookmark', json={})
    assert r_tog.status_code == 200
    j = r_tog.get_json()
    assert j['status'] == 'ok'
    assert j['is_bookmarked'] is True
    assert j['subject_bookmarked'] is True

    # Complete 1 of 2 lectures -> Home page card displays 50% Completed Lectures & top-right Subject Bookmark btn
    r_comp = client.post(f'/portal/lecture/{sample_page.id}/toggle-complete', json={})
    assert r_comp.status_code == 200
    home_html = client.get('/').get_data(as_text=True)
    assert 'Completed Lectures' in home_html
    assert f'id="homeSubjBmBtn_{sample_subject.id}"' in home_html
    assert '50%' in home_html

    # Toggling completion off clears 50%
    r_comp2 = client.post(f'/portal/lecture/{sample_page.id}/toggle-complete', json={})
    assert r_comp2.status_code == 200
    home_html2 = client.get('/').get_data(as_text=True)
    assert '50%' not in home_html2


# ---------------------------------------------------------------------------
# 10. Staff Exam Preview Mode (Teachers & Admins Never Counted)
# ---------------------------------------------------------------------------
def test_staff_exam_preview_mode_never_counted(app, client, db, admin_user, teacher_user, sample_subject, sample_page, sample_questions):
    db.session.add(SubjectTeacher(subject_id=sample_subject.id, teacher_id=teacher_user.id, is_primary=True, show_name=True))
    sample_questions[0].page_id = sample_page.id
    pe = PrivateExam(
        subject_id=sample_subject.id,
        title='Staff Preview Hidden Exam',
        access_token='STAFFPREV915',
        is_active=True,
        created_by_id=teacher_user.id,
    )
    db.session.add(pe)
    db.session.flush()
    pq = PrivateQuestion(
        subject_id=sample_subject.id,
        question_text='Hidden Staff Preview Q?',
        option_a='Alpha',
        option_b='Beta',
        option_c='Gamma',
        option_d='Delta',
        correct_answer='A',
    )
    db.session.add(pq)
    db.session.flush()
    db.session.add(PrivateExamQuestion(private_exam_id=pe.id, private_question_id=pq.id))
    db.session.commit()

    for staff_email, staff_pw in [('teacher@test.com', 'teacher123'), ('admin@test.com', 'admin123')]:
        _login_staff(client, staff_email, staff_pw)
        app.extensions['outbox'] = []

        # Exam pages show Staff Preview banner
        assert 'Staff Preview Mode' in client.get(f'/subject/{sample_subject.slug}/exam').get_data(as_text=True)
        assert 'Staff Preview Mode' in client.get(f'/exam/link/{pe.access_token}').get_data(as_text=True)

        # Public Exam preview submit (2 right 'A', 1 wrong 'B')
        r_pub = client.post(
            f'/subject/{sample_subject.slug}/exam/submit',
            data={
                f'q_{sample_questions[0].id}': 'A',
                f'q_{sample_questions[1].id}': 'A',
                f'q_{sample_questions[2].id}': 'B',
            },
            follow_redirects=True,
        )
        assert r_pub.status_code == 200
        pub_html = r_pub.get_data(as_text=True)
        assert 'Staff Preview Mode' in pub_html
        assert '2/3' in pub_html

        # Lecture Quiz preview submit
        r_quiz = client.post(
            f'/subject/{sample_subject.slug}/exam/submit',
            data={'page_id': str(sample_page.id), f'q_{sample_questions[0].id}': 'B'},
            follow_redirects=True,
        )
        assert r_quiz.status_code == 200
        assert 'Staff Preview Mode' in r_quiz.get_data(as_text=True)

        # Hidden Exam preview submit
        r_priv = client.post(
            f'/exam/link/{pe.access_token}/submit',
            data={f'q_{pq.id}': 'A'},
            follow_redirects=True,
        )
        assert r_priv.status_code == 200
        assert 'Staff Preview Mode' in r_priv.get_data(as_text=True)

        # Zero DB persistence and zero emails fired
        assert ExamResult.query.count() == 0
        assert ExamAttemptAnswer.query.count() == 0
        assert WeakTopicMastery.query.count() == 0
        assert len(app.extensions['outbox']) == 0
        client.get('/logout')


# ---------------------------------------------------------------------------
# 11. IF-THEN All Email Placeholders Reference Box & Catalog
# ---------------------------------------------------------------------------
def test_if_then_all_placeholders_reference_box_and_catalog(app, client, db, admin_user):
    catalog = build_placeholder_catalog()
    assert len(catalog) >= 15
    for entry in catalog:
        assert entry.get('token', '').startswith('{')
        assert entry.get('key')
        assert entry.get('label_en') and entry.get('label_ku')
        assert entry.get('desc_en') and entry.get('desc_ku')
        assert entry.get('example') is not None
        assert isinstance(entry.get('triggers'), list) and len(entry['triggers']) >= 1
        assert entry.get('why_en') and entry.get('why_ku')

    meta = build_automation_ui_metadata()
    assert 'placeholder_catalog' in meta and len(meta['placeholder_catalog']) == len(catalog)

    _login_staff(client, 'admin@test.com', 'admin123')
    html_en = client.get('/admin/emails?tab=rules').get_data(as_text=True)
    assert 'id="allPlaceholdersRefBox"' in html_en
    assert 'id="allPlaceholdersRefList"' in html_en
    assert 'All Email Placeholders Guide' in html_en
    assert 'placeholder_catalog' in html_en

    client.get('/set-lang/ku')
    html_ku = client.get('/admin/emails?tab=rules').get_data(as_text=True)
    assert 'ڕێبەری هەموو جێگرەوەکانی ئیمەیڵ' in html_ku
    client.get('/set-lang/en')
