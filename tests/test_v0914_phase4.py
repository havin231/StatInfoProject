"""
v0.9.14 Phase 4 Tests: Async Email Queue Worker & Visual Automation Rule Tester.
1. #12 Asynchronous Email Queue (DB queue, worker/cron, 2m -> 10m -> 30m -> dead_letter backoff,
   admin Process Now & Retry Failed, OTP +2m fallback, /admin/health alerts, 39-CSV backup/restore).
2. #13 Visual Automation Rule Tester (editable sample payload simulation, condition PASS/FAIL breakdown,
   resolved recipients, EN+KU previews, unsaved draft /simulate-draft, strict admin-only /send-test-email).
"""
import io
import sys
import zipfile
from datetime import datetime, timedelta

from app.email_service import (
    enqueue_email,
    enqueue_templated_email,
    get_email_queue_stats,
    get_email_settings,
    process_email_queue,
    send_email,
)
from app.models import (
    AdminAuditLog,
    AutomationRule,
    EmailQueueJob,
    EmailSenderAccount,
)
from app.routes.helpers import collect_system_health


def _login(client, email, password):
    return client.post('/login', data={'email': email, 'password': password}, follow_redirects=True)


def test_async_email_queue_defer_worker_cron_health_and_backoff(app, client, db, monkeypatch, admin_user):
    """#12: Deferred enqueueing, CLI/Cron processing, 2m->10m->30m->dead_letter backoff, retry-failed & health alerts."""
    es = get_email_settings()
    app.extensions['outbox'] = []
    app.config['EMAIL_QUEUE_DEFER'] = True
    try:
        # 1. Deferred enqueue creates pending job without immediate delivery
        ok, err = enqueue_email(
            'queued.student@example.com',
            'Deferred Queue Subject',
            'Hello queued world',
            template_key='portal_direct_message',
            category='notification',
        )
        assert ok is True and err is None
        assert len(app.extensions['outbox']) == 0
        job = EmailQueueJob.query.filter_by(recipient_email='queued.student@example.com').first()
        assert job is not None and job.status == 'pending'

        # Enqueue templated notification job too
        ok2, err2 = enqueue_templated_email(
            'student_account_welcome',
            'welcomed.student@example.com',
            context={'name': 'Ari', 'code': 'STU88888', 'teacher_name': 'Prof. Zana', 'portal_url': 'http://localhost/my-account'},
            category='essential',
            bypass_quota=True,
        )
        assert ok2 is True and err2 is None
        assert EmailQueueJob.query.filter_by(status='pending').count() == 2

        # 2. run_email_worker CLI single-pass processes pending queue
        import run_email_worker
        monkeypatch.setattr(run_email_worker, 'create_app', lambda: app)
        monkeypatch.setattr(sys, 'argv', ['run_email_worker.py', '--batch', '10'])
        assert run_email_worker.main() == 0

        assert len(app.extensions['outbox']) == 2
        db.session.refresh(job)
        assert job.status == 'sent' and job.sent_at is not None

        # 3. Exponential backoff: 2m -> 10m -> 30m -> dead_letter
        ok_fail_q, _ = enqueue_email(
            'retry.target@example.com',
            'Will Retry Three Times',
            'Transient SMTP body',
            category='notification',
        )
        assert ok_fail_q is True
        fail_job = EmailQueueJob.query.filter_by(recipient_email='retry.target@example.com').first()
        assert fail_job.status == 'pending'

        import app.email_service as email_svc
        orig_send_email = email_svc.send_email

        def fake_send_fail(*args, **kwargs):
            return False, '421 Temporary SMTP failure'

        monkeypatch.setattr(email_svc, 'send_email', fake_send_fail)

        expected_minutes = [2, 10, 30]
        for idx, exp_min in enumerate(expected_minutes, start=1):
            fail_job.next_attempt_at = datetime.utcnow() - timedelta(seconds=2)
            db.session.commit()
            res = process_email_queue(batch_size=10)
            db.session.refresh(fail_job)
            assert res['processed'] == 1 and res['retried'] == 1
            assert fail_job.status == 'retry'
            assert fail_job.attempts == idx
            delta_s = (fail_job.next_attempt_at - datetime.utcnow()).total_seconds()
            assert (exp_min * 60 - 20) <= delta_s <= (exp_min * 60 + 20)

        # 4th failure exhausts max_retries (3) -> dead_letter
        fail_job.next_attempt_at = datetime.utcnow() - timedelta(seconds=2)
        db.session.commit()
        res_dead = process_email_queue(batch_size=10)
        db.session.refresh(fail_job)
        assert res_dead['dead_letter'] == 1
        assert fail_job.status == 'dead_letter'
        assert fail_job.attempts == 4
        assert 'Temporary SMTP failure' in (fail_job.last_error or '')

        # Restore working send_email before admin & health checks
        monkeypatch.setattr(email_svc, 'send_email', orig_send_email)

        # 4. Health dashboard surfaces dead_letter warning alert & live queue counts
        health = collect_system_health()
        assert health['email_queue_dead_letter'] == 1
        assert any('Dead-Letter' in a['title'] for a in health['alerts'])

        _login(client, 'admin@test.com', 'admin123')
        r_health = client.get('/admin/health')
        assert r_health.status_code == 200
        assert 'Dead-Letter' in r_health.get_data(as_text=True)

        # 5. Admin Retry Failed resets dead_letter -> pending & writes audit log
        r_retry = client.post('/admin/emails/queue/retry-failed', follow_redirects=True)
        assert r_retry.status_code == 200
        db.session.refresh(fail_job)
        assert fail_job.status == 'pending'
        assert fail_job.attempts == 0
        assert AdminAuditLog.query.filter_by(action_type='email_queue_retried').count() == 1

        # 6. Admin Process Now drains pending job cleanly
        app.extensions['outbox'] = []
        r_proc = client.post('/admin/emails/queue/process-now', follow_redirects=True)
        assert r_proc.status_code == 200
        db.session.refresh(fail_job)
        assert fail_job.status == 'sent'
        assert any(m['to'] == 'retry.target@example.com' for m in app.extensions['outbox'])
        assert AdminAuditLog.query.filter_by(action_type='email_queue_processed').count() == 1

        # 7. External Cron endpoint enforces token & processes pending batch
        assert client.post('/cron/process-email-queue').status_code == 403
        assert client.get('/cron/process-email-queue?token=wrong').status_code == 403

        enqueue_email('cron.user@example.com', 'Cron Mail', 'Cron Body', category='notification')
        r_cron = client.post(f'/cron/process-email-queue?token={es.backup_cron_token}')
        assert r_cron.status_code == 200
        cron_data = r_cron.get_json()
        assert cron_data['status'] == 'ok' and cron_data['sent'] >= 1
    finally:
        app.config['EMAIL_QUEUE_DEFER'] = False


def test_essential_sync_fallback_on_transient_failure(app, db, monkeypatch):
    """#12: Essential synchronous sends (OTP/reset) enqueue a +2m retry fallback if transient failure occurs."""
    es = get_email_settings()
    es.provider = 'smtp'
    es.smtp_host = 'smtp.example.com'
    es.smtp_port = 587
    sender = EmailSenderAccount.query.order_by(EmailSenderAccount.priority.asc()).first()
    if sender:
        sender.provider = 'smtp'
        sender.smtp_host = 'smtp.example.com'
        sender.smtp_port = 587
    db.session.commit()

    import app.email_service as email_svc
    monkeypatch.setattr(
        email_svc,
        '_send_via_smtp',
        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError('SMTP gateway transient outage')),
    )

    prev_suppress = app.config.get('MAIL_SUPPRESS_SEND', True)
    app.config['MAIL_SUPPRESS_SEND'] = False
    try:
        ok, err = send_email(
            'otp.fallback@example.com',
            'Your OTP Code',
            'Code: 123456',
            template_key='email_verification_otp',
            category='essential',
            allow_queue_fallback=True,
        )
        assert ok is False
        assert 'SMTP gateway transient outage' in (err or '')

        fallback = EmailQueueJob.query.filter_by(recipient_email='otp.fallback@example.com').first()
        assert fallback is not None
        assert fallback.status == 'retry'
        assert fallback.attempts == 1
        assert fallback.bypass_quota is True
        delta_s = (fallback.next_attempt_at - datetime.utcnow()).total_seconds()
        assert 95 <= delta_s <= 135
    finally:
        app.config['MAIL_SUPPRESS_SEND'] = prev_suppress


def test_visual_rule_tester_simulate_draft_and_admin_only_send_test(app, client, db, admin_user, teacher_user):
    """#13: Dry-run rule modal simulation, editable payload, unsaved draft testing, and strict admin-only test send."""
    _login(client, 'admin@test.com', 'admin123')

    rule = AutomationRule(
        name='Strict Threshold Rule',
        description='Fires only when exam score >= 90',
        trigger_event='exam_submitted',
        match_mode='all',
        conditions_json='[{"field": "score", "op": "gte", "value": "90"}]',
        action_channels='both',
        recipient_target='custom_email',
        custom_recipients='realstudent@example.com, otherteacher@example.com',
        subject_en='Congrats {actor_name}: {score}% in {subject_name}',
        subject_ku='پیرۆزە {actor_name}: {score}% لە {subject_name}',
        body_en='Score details: {score}% ({correct_count}/{total_questions})',
        body_ku='وردەکاری نمرە: {score}% ({correct_count}/{total_questions})',
        is_critical=True,
        cooldown_minutes=0,
        is_enabled=True,
        created_by_id=admin_user.id,
    )
    db.session.add(rule)
    db.session.commit()

    # 1. Saved rule simulate with edited payload: PASS & FAIL breakdown without side effects
    app.extensions['outbox'] = []
    r_pass = client.post(
        f'/admin/emails/rules/{rule.id}/simulate',
        json={'payload': {'actor_name': 'Dara Student', 'score': 96, 'subject_name': 'Biostatistics'}},
    )
    assert r_pass.status_code == 200
    sim_pass = r_pass.get_json()['simulation']
    assert sim_pass['will_fire'] is True
    assert sim_pass['matched'] is True
    assert sim_pass['is_critical'] is True
    assert sim_pass['breakdown'][0]['passed'] is True
    assert sim_pass['recipient_count'] == 2
    assert 'Dara Student' in sim_pass['preview_en']['subject']
    assert '96%' in sim_pass['preview_ku']['subject']

    r_fail = client.post(
        f'/admin/emails/rules/{rule.id}/simulate',
        json={'payload': {'score': 55}},
    )
    assert r_fail.status_code == 200
    sim_fail = r_fail.get_json()['simulation']
    assert sim_fail['will_fire'] is False
    assert sim_fail['matched'] is False
    assert sim_fail['breakdown'][0]['passed'] is False
    assert len(app.extensions['outbox']) == 0
    db.session.refresh(rule)
    assert rule.trigger_count == 0

    # 2. Unsaved draft rule simulation (/admin/emails/rules/simulate-draft)
    initial_rule_cnt = AutomationRule.query.count()
    r_draft = client.post(
        '/admin/emails/rules/simulate-draft',
        json={
            'rule': {
                'name': 'Draft Low Score Rule',
                'trigger_event': 'exam_submitted',
                'match_mode': 'all',
                'action_channels': 'email',
                'recipient_target': 'all_admins',
                'subject_en': 'Draft Low Alert: {score}%',
                'subject_ku': 'ئاگاداری ڕەشنووس: {score}%',
                'body_en': 'Alert body for {actor_name}',
                'conditions': [{'field': 'score', 'op': 'lte', 'value': '40'}],
            },
            'payload': {'score': 32, 'actor_name': 'Hero Draft'},
        },
    )
    assert r_draft.status_code == 200
    sim_draft = r_draft.get_json()['simulation']
    assert sim_draft['will_fire'] is True
    assert '32%' in sim_draft['preview_en']['subject']
    assert '32%' in sim_draft['preview_ku']['subject']
    assert AutomationRule.query.count() == initial_rule_cnt

    # 3. Send Preview to My Email dispatches ONLY to current_user.email ('admin@test.com')
    app.extensions['outbox'] = []
    r_preview_ku = client.post(
        '/admin/emails/rules/send-test-email',
        json={'rule_id': rule.id, 'payload': {'score': 98, 'actor_name': 'Sara Test'}, 'lang': 'ku'},
    )
    assert r_preview_ku.status_code == 200
    assert r_preview_ku.get_json()['recipient'] == 'admin@test.com'
    assert len(app.extensions['outbox']) == 1
    sent_msg = app.extensions['outbox'][0]
    assert sent_msg['to'] == 'admin@test.com'
    assert '[PREVIEW]' in sent_msg['subject']
    assert 'Sara Test' in sent_msg['subject']
    # Never leaks to real rule recipients!
    assert all(m['to'] not in ('realstudent@example.com', 'otherteacher@example.com', 'teacher@test.com') for m in app.extensions['outbox'])
    db.session.refresh(rule)
    assert rule.trigger_count == 0
    assert AdminAuditLog.query.filter_by(action_type='automation_rule_preview_emailed').count() == 1

    # 4. Bilingual UI rendering of #ruleTesterModal, Test This Rule, and Queue Panel
    for lang in ('en', 'ku'):
        client.get(f'/set-lang/{lang}')
        rules_html = client.get('/admin/emails?tab=rules').get_data(as_text=True)
        assert 'id="ruleTesterModal"' in rules_html
        assert 'testDraftRuleBtn' in rules_html
        assert 'openRuleTesterForSaved(' in rules_html

        logs_html = client.get('/admin/emails?tab=logs').get_data(as_text=True)
        assert 'id="emailQueuePanel"' in logs_html
        assert '/admin/emails/queue/process-now' in logs_html
        assert '/admin/emails/queue/retry-failed' in logs_html
    client.get('/set-lang/en')


def test_39_csv_backup_inspect_wipe_restore_with_email_queue(app, client, db, admin_user):
    """Verify full 39-CSV backup/inspect/wipe/restore preserves EmailQueueJob losslessly."""
    job = EmailQueueJob(
        recipient_email='backup.queue@example.com',
        subject='Backed Up Queue Job',
        text_body='Body text saved in 39 CSVs',
        html_body='<p>Body text saved in 39 CSVs</p>',
        template_key='welcome_student',
        email_category='essential',
        lang='ku',
        bypass_quota=True,
        status='retry',
        attempts=2,
        max_retries=3,
        last_error='Transient network drop',
    )
    db.session.add(job)
    db.session.commit()

    _login(client, 'admin@test.com', 'admin123')
    zip_bytes = client.get('/admin/export/full_backup').data
    with zipfile.ZipFile(io.BytesIO(zip_bytes), 'r') as zf:
        names = set(zf.namelist())
        assert len(names) == 39
        assert '39_email_queue_jobs.csv' in names

    prev_resp = client.post(
        '/admin/system/restore/preview',
        data={'backup_file': (io.BytesIO(zip_bytes), 'backup39.zip')},
        content_type='multipart/form-data',
    )
    assert prev_resp.status_code == 200
    prev_html = prev_resp.get_data(as_text=True)
    assert '39-CSV (v0.9.14+)' in prev_html
    assert 'Email Queue Jobs' in prev_html

    client.post('/admin/system/wipe_clean', data={'confirm_wipe': 'y'}, follow_redirects=True)
    assert EmailQueueJob.query.count() == 0

    client.post('/setup', data={
        'username': 'TempAdmin', 'email': 'tmp@test.com', 'password': 'tmppassword', 'confirm_password': 'tmppassword',
    })
    _login(client, 'tmp@test.com', 'tmppassword')
    r_res = client.post(
        '/admin/system/restore',
        data={'backup_file': (io.BytesIO(zip_bytes), 'backup39.zip'), 'confirm_wipe': 'y'},
        content_type='multipart/form-data',
        follow_redirects=True,
    )
    assert r_res.status_code == 200

    restored = EmailQueueJob.query.filter_by(recipient_email='backup.queue@example.com').first()
    assert restored is not None
    assert restored.subject == 'Backed Up Queue Job'
    assert restored.status == 'retry'
    assert restored.attempts == 2
    assert restored.bypass_quota is True
    assert restored.lang == 'ku'
    assert restored.last_error == 'Transient network drop'
