"""
v0.9.11 Phase 1 Tests: Foundation & Admin Operations.
1. #8 Alembic / Flask-Migrate schema baseline & render_as_batch=True.
2. #10 Immutable AdminAuditLog hooks, filters, CSV export & 35-CSV backup roundtrip.
3. #9 Dry-Run Restore Diff Preview -> Pre-Restore Safety Backup -> Atomic Confirm.
4. #11 In-App Health & Diagnostics Panel (/admin/health), cooldown clear & Admin HQ banner.
"""
import io
import os
import re
import zipfile
from datetime import datetime, timedelta

from app import migrate
from app.models import AdminAuditLog, EmailSenderAccount, ErrorReport, Subject
from app.routes.analytics import _get_auto_backup_dir


def _login(client, email, password):
    return client.post('/login', data={'email': email, 'password': password}, follow_redirects=True)


def test_alembic_flask_migrate_initialized_and_baseline_exists(app):
    """#8: Flask-Migrate is attached with render_as_batch=True and initial migration exists."""
    assert 'migrate' in app.extensions
    assert app.extensions['migrate'].configure_args.get('render_as_batch') is True
    mig_dir = os.path.join(app.root_path, '..', 'migrations', 'versions')
    assert os.path.isdir(mig_dir)
    py_files = [f for f in os.listdir(mig_dir) if f.endswith('.py')]
    assert len(py_files) >= 1


def test_admin_audit_log_hooks_filters_export_and_35csv_roundtrip(app, client, db, admin_user, teacher_user, sample_subject):
    """#10: Sensitive actions create immutable audit logs; filters, CSV export, and 35-CSV backup work."""
    # Trigger a sensitive admin action (transfer subject)
    _login(client, 'admin@test.com', 'admin123')
    client.post(f'/admin/transfer/subject/{sample_subject.id}', data={'new_teacher_id': teacher_user.id}, follow_redirects=True)

    # Trigger another audit entry (create automation rule)
    client.post('/admin/emails/rules/create', data={
        'name': 'Audit Logged Rule',
        'trigger_event': 'feedback_submitted',
        'match_mode': 'all',
        'action_channels': 'email',
        'recipient_target': 'all_admins',
        'subject_en': 'Subj',
        'body_en': 'Body',
    }, follow_redirects=True)

    assert AdminAuditLog.query.filter_by(action_type='subject_transferred').count() == 1
    assert AdminAuditLog.query.filter_by(action_type='automation_rule_created').count() == 1

    # Teacher blocked from /admin/security
    client.get('/logout')
    _login(client, 'teacher@test.com', 'teacher123')
    assert client.get('/admin/security?tab=audit').status_code == 403
    assert client.get('/admin/security/audit/export').status_code == 403
    client.get('/logout')

    # Admin inspects audit tab (immutable: no clear form on audit tab) + filter + CSV export
    _login(client, 'admin@test.com', 'admin123')
    audit_html = client.get('/admin/security?tab=audit&action=subject_transferred').get_data(as_text=True)
    assert 'Admin Audit Log (Immutable)' in audit_html
    assert 'subject_transferred' in audit_html
    assert 'clear_security_logs' not in audit_html

    csv_resp = client.get('/admin/security/audit/export?action=subject_transferred')
    assert csv_resp.status_code == 200
    csv_text = csv_resp.data.decode('utf-8-sig')
    assert 'subject_transferred' in csv_text
    assert 'automation_rule_created' not in csv_text

    # 35-CSV backup includes 35_admin_audit_logs.csv and roundtrips cleanly
    zip_bytes = client.get('/admin/export/full_backup').data
    with zipfile.ZipFile(io.BytesIO(zip_bytes), 'r') as zf:
        names = set(zf.namelist())
        assert '35_admin_audit_logs.csv' in names
        assert len(names) == 39

    client.post('/admin/system/wipe_clean', data={'confirm_wipe': 'y'}, follow_redirects=True)
    assert AdminAuditLog.query.count() == 0

    client.post('/setup', data={
        'username': 'TempAdmin', 'email': 'temp@test.com', 'password': 'temppassword', 'confirm_password': 'temppassword',
    })
    _login(client, 'temp@test.com', 'temppassword')
    r_restore = client.post(
        '/admin/system/restore',
        data={'backup_file': (io.BytesIO(zip_bytes), 'backup35.zip'), 'confirm_wipe': 'y'},
        content_type='multipart/form-data',
        follow_redirects=True,
    )
    assert r_restore.status_code == 200
    assert AdminAuditLog.query.filter_by(action_type='subject_transferred').count() == 1
    assert AdminAuditLog.query.filter_by(action_type='system_restore').count() >= 1


def test_dry_run_restore_diff_preview_and_confirm_safety_backup(app, client, db, admin_user, sample_subject):
    """#9: Step-1 Preview inspects ZIP without modifying DB; Step-2 Confirm auto-saves pre_restore backup and restores."""
    _login(client, 'admin@test.com', 'admin123')
    zip_bytes = client.get('/admin/export/full_backup').data

    # 1. Invalid ZIP blocks restore cleanly without touching DB
    bad_resp = client.post(
        '/admin/system/restore/preview',
        data={'backup_file': (io.BytesIO(b'not-a-zip'), 'bad.zip')},
        content_type='multipart/form-data',
    )
    assert bad_resp.status_code == 200
    bad_html = bad_resp.get_data(as_text=True)
    assert 'Validation Failed' in bad_html
    assert Subject.query.count() == 1

    # Add an extra subject AFTER backup so current DB != backup ZIP
    db.session.add(Subject(name='Extra Ephemeral Subject', slug='ephemeral-subj', teacher_id=admin_user.id))
    db.session.commit()
    assert Subject.query.count() == 2

    # 2. Preview valid backup ZIP -> shows delta -1 for Subjects WITHOUT modifying DB
    prev_resp = client.post(
        '/admin/system/restore/preview',
        data={'backup_file': (io.BytesIO(zip_bytes), 'valid35.zip')},
        content_type='multipart/form-data',
    )
    assert prev_resp.status_code == 200
    prev_html = prev_resp.get_data(as_text=True)
    assert 'Step 2: Dry-Run Restore Diff Preview' in prev_html
    assert '39-CSV' in prev_html
    assert Subject.query.count() == 2  # Untouched during preview!

    m = re.search(r'name="preview_token"\s+value="([a-f0-9]{32})"', prev_html)
    assert m is not None
    token = m.group(1)

    # 3. Confirm restore -> auto-saves pre_restore_*.zip and restores DB back to 1 subject
    with app.app_context():
        safety_dir = _get_auto_backup_dir()
        before_files = set(os.listdir(safety_dir)) if os.path.isdir(safety_dir) else set()

    conf_resp = client.post(
        '/admin/system/restore/confirm',
        data={'preview_token': token, 'confirm_wipe': 'y'},
        follow_redirects=True,
    )
    assert conf_resp.status_code == 200
    assert Subject.query.count() == 1

    with app.app_context():
        after_files = set(os.listdir(_get_auto_backup_dir()))
        new_pre_backups = [f for f in (after_files - before_files) if f.startswith('pre_restore_') and f.endswith('.zip')]
        assert len(new_pre_backups) == 1
        for fname in new_pre_backups:
            try:
                os.remove(os.path.join(_get_auto_backup_dir(), fname))
            except OSError:
                pass


def test_admin_health_diagnostics_panel_cooldown_clear_and_hq_banner(app, client, db, admin_user, teacher_user):
    """#11: /admin/health (403 for teacher) shows DB/runtime/pool status, clears cooldowns, and HQ displays alert banner."""
    _login(client, 'teacher@test.com', 'teacher123')
    assert client.get('/admin/health').status_code == 403
    assert client.post('/admin/health/clear-cooldowns').status_code == 403
    client.get('/logout')

    # Seed open 500 error & active sender cooldown
    sender = EmailSenderAccount(
        label='Primary Test',
        priority=1,
        provider='console',
        sender_email='sender@example.com',
        is_active=True,
        cooldown_until=datetime.utcnow() + timedelta(minutes=10),
    )
    err = ErrorReport(
        ref_code='ERR-TEST-001',
        fingerprint='fp-test-001',
        error_type='RuntimeError',
        error_message='Boom',
        status='open',
    )
    db.session.add_all([sender, err])
    db.session.commit()

    _login(client, 'admin@test.com', 'admin123')
    hq_html = client.get('/teacher/dashboard').get_data(as_text=True)
    assert 'System Health Alert:' in hq_html
    assert '/admin/health' in hq_html

    health_resp = client.get('/admin/health')
    assert health_resp.status_code == 200
    health_html = health_resp.get_data(as_text=True)
    assert 'System Health &amp; Diagnostics' in health_html or 'System Health & Diagnostics' in health_html
    assert 'Database Engine' in health_html
    assert 'Alembic Current Revision' in health_html

    # Clear cooldowns button resets cooldown_until
    clr_resp = client.post('/admin/health/clear-cooldowns', follow_redirects=True)
    assert clr_resp.status_code == 200
    db.session.refresh(sender)
    assert sender.cooldown_until is None
    assert AdminAuditLog.query.filter_by(action_type='sender_cooldowns_cleared').count() == 1
