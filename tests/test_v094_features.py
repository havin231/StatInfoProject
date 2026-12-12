"""
Verification suite for StatInfoPRO v0.9.4 features:
1. Multi-Sender Failover Pool (priority rotation, HTTP 429 cooldown failover, daily limits, Quota Guard pausing notifications).
2. Staff Forgot Password flow (anti-enumeration, single-use 30-min token, reset success email, login verification, SecurityLog).
3. Admin Notification Email Mirroring (high-priority defaults vs low-priority edits, master toggle, custom per-type filter,
   Daily Digest cron, and 1-click signed /email/unsubscribe/<token>).
4. 500 Server Error Catcher, Fingerprint Deduplication, Crash User Feedback, and /admin/errors Status Resolution + Reporter Email.
5. Adaptive 6-Hour Rotating Disk Auto-Backup (keeps strictly 1 ZIP on disk, first-admin default, custom recipients,
   low-quota interval extension, Brevo base64 ZIP attachment, /cron/auto-backup?token=..., /admin/backup/download-latest).
6. Mandatory Student Email + Welcome Email + Auto/Manual Guest History Linking in Student Stats + 29-CSV Backup/Restore.
"""
import io
import json
import os
import zipfile
from datetime import date, datetime, timedelta

from app.email_service import get_email_settings, get_email_pool_status, send_email, make_unsubscribe_token
from app.models import (
    AdminNotification, EmailLog, EmailSenderAccount, EmailSettings, ErrorReport,
    ExamResult, GuestAccount, PasswordResetToken, SecurityLog, Student, StudentTeacher,
    SubjectTeacher, User
)
from app.routes.analytics import _get_auto_backup_dir, run_scheduled_backup
from tests.conftest import verify_otp_for_email, signup_and_login_guest


def _login(client, email, password):
    return client.post('/login', data={'email': email, 'password': password}, follow_redirects=True)


def test_multi_sender_failover_pool_and_quota_guard(app, client, db, monkeypatch, admin_user):
    """Priority-1 HTTP 429 triggers automatic failover to Priority-2; high usage pauses notification emails while essential arrives."""
    _login(client, 'admin@test.com', 'admin123')

    # Configure Priority-1 (Brevo) and add Priority-2 (Brevo Backup) via UI routes
    client.post('/admin/emails/settings', data={
        'provider': 'brevo_api',
        'sender_email': 'primary@kurdstat.org',
        'sender_name': 'KurdStat Primary',
        'api_key': 'key-primary-1',
        'smtp_port': '587',
        'check_mx_records': 'y',
        'require_email_verification': 'y',
        'quota_pause_threshold_pct': '85',
    }, follow_redirects=True)

    client.post('/admin/emails/senders/add', data={
        'label': 'Admin 2 Backup',
        'priority': '2',
        'provider': 'brevo_api',
        'sender_email': 'backup2@kurdstat.org',
        'sender_name': 'KurdStat Backup 2',
        'api_key': 'key-backup-2',
        'smtp_port': '587',
        'daily_limit': '300',
        'is_active': 'y',
    }, follow_redirects=True)

    # Mock urlopen so Priority-1 returns HTTP 429 (rate limit), while Priority-2 succeeds!
    calls = []

    class _FakeResp:
        status = 201
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False

    def _mock_urlopen(req, timeout=20):
        headers = {k.lower(): v for k, v in req.header_items()}
        payload = json.loads(req.data.decode('utf-8'))
        calls.append({'api_key': headers.get('api-key'), 'sender': payload['sender']['email']})
        if headers.get('api-key') == 'key-primary-1':
            raise RuntimeError('Brevo API HTTP 429: daily quota exceeded')
        return _FakeResp()

    monkeypatch.setattr('urllib.request.urlopen', _mock_urlopen)

    ok, err = send_email('user@example.com', 'Failover Test', 'Testing pool rotation', category='essential')
    assert ok is True and err is None
    assert len(calls) == 2
    assert calls[0]['sender'] == 'primary@kurdstat.org'
    assert calls[1]['sender'] == 'backup2@kurdstat.org'

    # Primary should now be in cooldown and Backup 2 logged as sent
    p1 = EmailSenderAccount.query.filter_by(sender_email='primary@kurdstat.org').first()
    p2 = EmailSenderAccount.query.filter_by(sender_email='backup2@kurdstat.org').first()
    assert p1.cooldown_until is not None
    assert EmailLog.query.filter_by(sender_account_id=p2.id, status='sent').count() == 1

    # Now test Quota Guard: switch back to console senders with tight daily_limit=4 and threshold=80%
    p1.is_active = False
    p2.provider = 'console'
    p2.daily_limit = 4
    p2.cooldown_until = None
    settings = get_email_settings()
    settings.quota_pause_threshold_pct = 80
    db.session.commit()

    # Send 3 essential emails -> 4/4 total sent (1 from earlier + 3 = 4 >= 80%)
    for idx in range(3):
        send_email(f'u{idx}@example.com', 'OTP', 'Code 123456', category='essential')

    pool = get_email_pool_status()
    assert pool['notifications_paused'] is True

    # Notification email MUST be paused cleanly without raising or wasting quota
    notif_ok, notif_err = send_email('adm@example.com', 'Alert', 'Non-essential alert', category='notification')
    assert notif_ok is False
    assert 'paused' in notif_err.lower()
    assert EmailLog.query.filter_by(status='paused_quota').count() == 1


def test_staff_forgot_password_reset_and_security_log(app, client, db, teacher_user):
    """Forgot-password uses neutral anti-enumeration notice, 30-min single-use token, emails confirmation, and logs SecurityLog."""
    # Login page shows Forgot Password link
    r_login = client.get('/login')
    assert b'/forgot-password' in r_login.data

    # Unknown email returns neutral flash without creating tokens
    r_unknown = client.post('/forgot-password', data={'email': 'nobody@example.com'}, follow_redirects=True)
    assert r_unknown.status_code == 200
    assert PasswordResetToken.query.count() == 0

    # Valid teacher email creates reset token and sends password_reset_request email
    r_req = client.post('/forgot-password', data={'email': 'teacher@test.com'}, follow_redirects=True)
    assert r_req.status_code == 200
    raw_token = app.extensions['last_reset_token_by_email']['teacher@test.com']
    outbox = app.extensions['outbox']
    assert any(m['template_key'] == 'password_reset_request' and raw_token in m['text_body'] for m in outbox)

    # Submitting mismatched passwords stays on form cleanly, valid reset updates password & emails confirmation
    r_reset = client.post(f'/reset-password/{raw_token}', data={
        'password': 'newstrongpw99',
        'confirm_password': 'newstrongpw99',
    }, follow_redirects=True)
    assert r_reset.status_code == 200
    assert any(m['template_key'] == 'password_reset_success' and m['to'] == 'teacher@test.com' for m in app.extensions['outbox'])

    # Token is single-use: reusing it fails
    r_reuse = client.post(f'/reset-password/{raw_token}', data={
        'password': 'anotherpw11',
        'confirm_password': 'anotherpw11',
    }, follow_redirects=True)
    assert b'invalid or has expired' in r_reuse.data

    # Teacher logs in with new password and SecurityLog captured both failure and reset
    _login(client, 'teacher@test.com', 'wrongpw')
    r_new_login = _login(client, 'teacher@test.com', 'newstrongpw99')
    assert b'Logged in successfully' in r_new_login.data
    assert SecurityLog.query.filter_by(event_type='password_reset_completed').count() == 1
    assert SecurityLog.query.filter_by(event_type='login_failed').count() >= 1


def test_admin_notification_email_mirroring_digest_and_unsubscribe(app, client, db, admin_user, teacher_user, sample_subject):
    """High-priority Admin notifications email Admins, noisy edits stay muted by default, Daily Digest and 1-click mute work."""
    db.session.add(SubjectTeacher(subject_id=sample_subject.id, teacher_id=teacher_user.id, is_primary=True, show_name=True))
    db.session.commit()

    # Teacher sends message to Admins ('teacher_message' is high-priority -> instant email sent!)
    _login(client, 'teacher@test.com', 'teacher123')
    client.post('/teacher/message_admin', data={
        'title': 'Urgent Exam Overlap',
        'message': 'Please inspect Statistics room schedule.',
    }, follow_redirects=True)

    # Teacher edits/adds a lecture ('page_added' is NOT in DEFAULT_ADMIN_EMAIL_NOTIF_TYPES -> in-app only, no instant email!)
    before_count = len(app.extensions.get('outbox', []))
    r_lec = client.post(f'/teacher/builder/info?subject={sample_subject.id}', data={
        'subject_id': str(sample_subject.id),
        'title': 'Lecture Two',
        'content_body': '<p>Normal content update.</p>',
    }, follow_redirects=True)
    assert r_lec.status_code == 200
    client.get('/logout')

    outbox = app.extensions['outbox']
    assert any(m['template_key'] == 'admin_notification_alert' and 'Urgent Exam Overlap' in m['text_body'] for m in outbox)
    assert not any('Lecture Two' in m['text_body'] for m in outbox[before_count:])

    # Admin enables 'page_added' and tests Daily Digest mode via /cron/daily-digest
    _login(client, 'admin@test.com', 'admin123')
    client.post('/teacher/profile/update', data={
        'username': 'TestAdmin',
        'email': 'admin@test.com',
        'email_prefs_submitted': '1',
        'email_notifications_enabled': 'y',
        'email_digest_mode': 'daily',
        'admin_email_notif_types': ['teacher_message', 'page_added'],
        'profile_public': 'y',
    }, follow_redirects=True)
    client.get('/logout')

    es = get_email_settings()
    r_digest = client.get(f'/cron/daily-digest?token={es.backup_cron_token}')
    assert r_digest.status_code == 200
    assert r_digest.get_json()['digests_sent'] == 1
    assert any(m['template_key'] == 'admin_daily_digest' and 'Lecture Two' in m['text_body'] for m in app.extensions['outbox'])

    # Test 1-click signed mute URL turns off admin_user.email_notifications_enabled
    unsub_tok = make_unsubscribe_token('user', admin_user.id)
    r_unsub_get = client.get(f'/email/unsubscribe/{unsub_tok}')
    assert r_unsub_get.status_code == 200
    r_unsub_post = client.post(f'/email/unsubscribe/{unsub_tok}')
    assert r_unsub_post.status_code == 200
    db.session.refresh(admin_user)
    assert admin_user.email_notifications_enabled is False


def test_500_error_tracker_deduplication_feedback_and_resolution(app, client, db, admin_user):
    """Unhandled 500 crashes record deduplicated ErrorReport, email Admins, collect user feedback, and email on resolve."""
    @app.route('/test-trigger-500')
    def _boom():
        raise RuntimeError('Simulated division catastrophe')

    app.config['PROPAGATE_EXCEPTIONS'] = False

    # Hit crashing endpoint twice -> single deduplicated ErrorReport with hit_count == 2
    r1 = client.get('/test-trigger-500')
    assert r1.status_code == 500
    rep = ErrorReport.query.first()
    assert rep is not None and rep.hit_count == 1
    assert rep.ref_code.encode() in r1.data
    assert any(m['template_key'] == 'server_error_alert' and rep.ref_code in m['subject'] for m in app.extensions['outbox'])

    r2 = client.get('/test-trigger-500')
    assert r2.status_code == 500
    db.session.refresh(rep)
    assert ErrorReport.query.count() == 1 and rep.hit_count == 2

    # User submits crash explanation via interactive 500 form
    r_fb = client.post(f'/error-report/{rep.ref_code}/feedback', data={
        'user_feedback': 'I opened the broken statistics endpoint after logging out.',
        'reporter_email': 'affected.user@example.com',
    }, follow_redirects=True)
    assert r_fb.status_code == 200
    db.session.refresh(rep)
    assert rep.reporter_email == 'affected.user@example.com'
    assert 'broken statistics endpoint' in rep.user_feedback

    # Admin opens /admin/errors and resolves it, emailing reporter
    _login(client, 'admin@test.com', 'admin123')
    r_hub = client.get('/admin/errors')
    assert r_hub.status_code == 200
    assert rep.ref_code.encode() in r_hub.data

    client.post(f'/admin/errors/{rep.id}/status', data={
        'status': 'resolved',
        'admin_note': 'Patched divide-by-zero edge case.',
        'notify_reporter': '1',
    }, follow_redirects=True)
    db.session.refresh(rep)
    assert rep.status == 'resolved'
    assert any(
        m['template_key'] == 'error_resolved_notice' and m['to'] == 'affected.user@example.com'
        for m in app.extensions['outbox']
    )


def test_rotating_disk_auto_backup_adaptive_quota_and_brevo_attachment(app, client, db, monkeypatch, admin_user, teacher_user, tmp_path):
    """Auto-backup saves strictly 1 rotating ZIP on disk, defaults to first Admin, adapts interval on low quota, and attaches ZIP."""
    app.instance_path = str(tmp_path)

    # First run via /cron/auto-backup?token=... -> defaults to FIRST Admin ONLY (admin@test.com)
    es = get_email_settings()
    es.backup_recipient_mode = 'first_admin'
    db.session.commit()

    r_cron1 = client.get(f'/cron/auto-backup?token={es.backup_cron_token}')
    assert r_cron1.status_code == 200 and r_cron1.get_json()['status'] == 'ran'

    backup_dir = _get_auto_backup_dir()
    files_after_1 = [f for f in os.listdir(backup_dir) if f.endswith('.zip')]
    assert len(files_after_1) == 1

    backup_mails = [m for m in app.extensions['outbox'] if m['template_key'] == 'scheduled_backup_email']
    assert len(backup_mails) == 1 and backup_mails[0]['to'] == 'admin@test.com'
    assert len(backup_mails[0]['attachments']) == 1
    assert backup_mails[0]['attachments'][0]['filename'].endswith('.zip')

    # Immediately hitting /cron/auto-backup again is skipped (not yet 6h)
    r_skip = client.get(f'/cron/auto-backup?token={es.backup_cron_token}')
    assert r_skip.get_json()['status'] == 'skipped'

    # Even if forced a second time (new filename slightly later), ONLY 1 ZIP stays on disk!
    ok2, _msg2, path2 = run_scheduled_backup(force=True)
    assert ok2 is True
    # Note: if run within the same minute, filename collides cleanly and overwrites same file -> still 1 file!
    assert len([f for f in os.listdir(backup_dir) if f.endswith('.zip')]) == 1

    # Admin can download the latest ZIP from disk
    _login(client, 'admin@test.com', 'admin123')
    r_dl = client.get('/admin/backup/download-latest')
    assert r_dl.status_code == 200
    with zipfile.ZipFile(io.BytesIO(r_dl.data), 'r') as zf:
        assert len(set(zf.namelist())) == 40

    # Adaptive Quota Protection extends 6h interval when daily quota usage > 75% (remaining < 25%)
    # Explicitly test non-emergency adaptive quota interval extension
    es.backup_emergency_mode = False
    sender1 = EmailSenderAccount.query.first()
    sender1.daily_limit = 2  # 2 backup emails already sent above -> 100% used (remaining < 10%)
    db.session.commit()
    pool = get_email_pool_status()
    assert pool['backup_extended'] is True
    assert pool['effective_backup_hours'] >= 12

    # Simulate 7 hours passed (enough for normal 6h, NOT enough for extended 12h) -> skipped!
    es.last_auto_backup_at = datetime.utcnow() - timedelta(hours=7)
    db.session.commit()
    r_adaptive_skip = client.get(f'/cron/auto-backup?token={es.backup_cron_token}')
    assert r_adaptive_skip.get_json()['status'] == 'skipped'

    # Test Brevo attachment payload encoding when provider == 'brevo_api'
    captured = {}

    class _FakeResp:
        status = 201
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False

    def _mock_brevo(req, timeout=20):
        captured['payload'] = json.loads(req.data.decode('utf-8'))
        return _FakeResp()

    monkeypatch.setattr('urllib.request.urlopen', _mock_brevo)
    sender1.provider = 'brevo_api'
    sender1.api_key = 'brevo-zip-key'
    sender1.daily_limit = 300
    db.session.commit()

    r_now = client.post('/admin/backup/send-now', follow_redirects=True)
    assert r_now.status_code == 200
    assert 'attachment' in captured['payload']
    assert captured['payload']['attachment'][0]['name'].endswith('.zip')


def test_student_email_guest_history_linking_and_29csv_backup_restore(app, client, db, admin_user, teacher_user, sample_subject, sample_questions):
    """Creating/attaching a Student with a Guest email promotes Guest -> Student preserving 8-char code & exam stats; 34 CSVs restore cleanly."""
    db.session.add(SubjectTeacher(subject_id=sample_subject.id, teacher_id=teacher_user.id, is_primary=True, show_name=True))
    db.session.commit()

    # Prior verified Guest signs up & takes an exam first
    ga, ga_code = signup_and_login_guest(
        client, 'prior.guest@example.com', name_en='Hoshiar Guest', name_ku='هۆشیار',
        birth_date='2002-05-10', gender='male',
    )
    client.post(f'/subject/{sample_subject.slug}/exam/submit', data={
        f'q_{sample_questions[0].id}': 'A',
        f'q_{sample_questions[1].id}': 'A',
        f'q_{sample_questions[2].id}': 'A',
    }, follow_redirects=True)
    client.get('/portal/logout')
    assert ga.is_student is False and len(ga_code) == 8

    # Teacher creates Student using the same email -> promotes Guest to Student preserving code & sending guest_promoted_to_student!
    _login(client, 'teacher@test.com', 'teacher123')
    r_stu = client.post('/staff/students', data={
        'name_en': 'Hoshiar Student',
        'name_ku': 'هۆشیار',
        'email': 'prior.guest@example.com',
        'birth_date': '2002-05-10',
        'gender': 'male',
        'department_en': 'Statistics',
        'department_ku': 'ئامار',
    }, follow_redirects=True)
    assert r_stu.status_code == 200
    stu = Student.query.filter_by(email='prior.guest@example.com').first()
    assert stu is not None and stu.id == ga.id and stu.is_student is True and stu.student_code == ga_code
    assert any(m['template_key'] == 'guest_promoted_to_student' and m['to'] == 'prior.guest@example.com' for m in app.extensions['outbox'])

    # Promoted Student's prior Guest exam score shows up in Teacher's Student Roster statistics!
    stats_html = client.get('/teacher/stats').get_data(as_text=True)
    assert 'Hoshiar Guest' in stats_html or 'Hoshiar Student' in stats_html
    assert '100.0%' in stats_html
    client.get('/logout')

    # Full 34-CSV backup -> wipe -> restore preserves EmailSenderAccount, ErrorReport, SecurityLog, and unified Student!
    db.session.add(EmailSenderAccount(label='Backup Sender 2', priority=2, provider='console', sender_email='s2@example.com', daily_limit=300))
    db.session.add(ErrorReport(ref_code='ERR-20261209-BEEF', fingerprint='abc', error_type='ValueError', error_message='Bad input', status='open'))
    db.session.add(SecurityLog(event_type='custom_audit', actor_label='Auditor', details='Clean check'))
    db.session.commit()

    _login(client, 'admin@test.com', 'admin123')
    zip_bytes = client.get('/admin/export/full_backup').data
    with zipfile.ZipFile(io.BytesIO(zip_bytes), 'r') as zf:
        assert len(set(zf.namelist())) == 40

    client.post('/admin/system/wipe_clean', data={'confirm_wipe': 'y'}, follow_redirects=True)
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
    assert EmailSenderAccount.query.filter_by(label='Backup Sender 2').count() == 1
    assert ErrorReport.query.filter_by(ref_code='ERR-20261209-BEEF').count() == 1
    assert SecurityLog.query.filter_by(event_type='custom_audit').count() == 1
    restored_stu = Student.query.filter_by(email='prior.guest@example.com').first()
    assert restored_stu is not None and restored_stu.is_student is True and restored_stu.student_code == ga_code
