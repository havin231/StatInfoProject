"""
v0.9.6 Feature Tests: Modular IF-This-Then-Notify/Email Automation Rule Engine.
1. Starter Preset Seeding, Admin Visual CRUD, Toggle, and Teacher 403 Protection.
2. Safe Injection-Free Condition Evaluator (AND/OR across numeric, string, boolean, and malformed inputs).
3. End-to-End Live Triggers: High Score Actor Congrats, Low Score Teacher In-App Alert, Critical Mute/Quota Override, and Cooldown Throttling.
4. Dry-Run Simulator (JSON preview without side effects), Kurdish Rule Builder UI & 32-CSV Backup/Wipe/Restore.
"""
import io
import json
import zipfile
from datetime import datetime, timedelta

from tests.conftest import verify_otp_for_email, signup_and_login_guest
from app.automation_engine import emit_event, ensure_starter_automation_rules, evaluate_conditions
from app.models import (
    AdminNotification, AutomationRule, EmailLog, EmailSenderAccount,
    EmailSettings, PortalNotification, Student, StudentTeacher, SubjectTeacher,
    TeacherNotification
)
from app.routes.helpers import generate_student_code, generate_unique_portal_code


def _login(client, email, password):
    return client.post('/login', data={'email': email, 'password': password}, follow_redirects=True)


def test_automation_rules_presets_crud_toggle_and_security(app, client, db, admin_user, teacher_user):
    """Non-admins are blocked from rule routes; Admin sees disabled presets and can create/edit/toggle/delete rules."""
    _login(client, 'teacher@test.com', 'teacher123')
    assert client.post('/admin/emails/rules/create', data={'name': 'Hack'}).status_code == 403
    client.get('/logout')

    _login(client, 'admin@test.com', 'admin123')
    rules_html = client.get('/admin/emails?tab=rules').get_data(as_text=True)
    assert 'Create IF-THEN Automation Rule' in rules_html
    presets = AutomationRule.query.filter_by(is_preset=True).all()
    assert len(presets) == 4
    assert all(p.is_enabled is False for p in presets)

    # Create custom rule using dynamic cond_field / cond_op / cond_value arrays
    r_create = client.post('/admin/emails/rules/create', data={
        'name': 'Quiz Alert Custom',
        'description': 'Notify on specific feedback text',
        'trigger_event': 'feedback_submitted',
        'match_mode': 'all',
        'cond_field': ['feedback_text'],
        'cond_op': ['contains'],
        'cond_value': ['syllabus'],
        'action_channels': 'both',
        'recipient_target': 'custom_email',
        'custom_recipients': 'curator@example.com',
        'cooldown_minutes': '15',
        'is_critical': 'on',
        'is_enabled': 'on',
        'subject_en': 'Syllabus Feedback from {author_name}',
        'body_en': 'Feedback: {feedback_text}',
        'subject_ku': 'فیدباکی پڕۆگرام لە {author_name}',
        'body_ku': 'دەق: {feedback_text}',
    }, follow_redirects=True)
    assert r_create.status_code == 200
    custom = AutomationRule.query.filter_by(name='Quiz Alert Custom').first()
    assert custom is not None and custom.is_critical is True and custom.cooldown_minutes == 15
    assert custom.parsed_conditions() == [{'field': 'feedback_text', 'op': 'contains', 'value': 'syllabus'}]

    # Update, Toggle, Delete
    client.post(f'/admin/emails/rules/{custom.id}/update', data={
        'name': 'Quiz Alert Renamed',
        'trigger_event': 'feedback_submitted',
        'match_mode': 'any',
        'action_channels': 'email',
        'recipient_target': 'all_admins',
        'subject_en': 'Updated Subj',
        'body_en': 'Updated Body',
        'is_enabled': 'on',
    }, follow_redirects=True)
    db.session.refresh(custom)
    assert custom.name == 'Quiz Alert Renamed' and custom.match_mode == 'any'

    client.post(f'/admin/emails/rules/{custom.id}/toggle', follow_redirects=True)
    db.session.refresh(custom)
    assert custom.is_enabled is False

    client.post(f'/admin/emails/rules/{custom.id}/delete', follow_redirects=True)
    assert AutomationRule.query.get(custom.id) is None


def test_automation_condition_evaluator_safe_logic():
    """Evaluate structured AND/OR operators cleanly without ever raising or eval-executing."""
    payload = {'score': 92, 'taker_type': 'student', 'feedback_text': 'URGENT Bug', 'verified': True}

    ok_and, bd_and = evaluate_conditions([
        {'field': 'score', 'op': 'gte', 'value': '90'},
        {'field': 'taker_type', 'op': 'eq', 'value': 'STUDENT'},
        {'field': 'verified', 'op': 'is_true', 'value': ''},
    ], 'all', payload)
    assert ok_and is True and all(row['passed'] for row in bd_and)

    ok_fail, _ = evaluate_conditions([
        {'field': 'score', 'op': 'gte', 'value': '95'},
        {'field': 'taker_type', 'op': 'eq', 'value': 'student'},
    ], 'all', payload)
    assert ok_fail is False

    ok_or, _ = evaluate_conditions([
        {'field': 'score', 'op': 'gte', 'value': '99'},
        {'field': 'feedback_text', 'op': 'contains', 'value': 'urgent'},
    ], 'any', payload)
    assert ok_or is True

    # Non-numeric comparison safely returns False
    ok_bad_num, _ = evaluate_conditions([
        {'field': 'feedback_text', 'op': 'gt', 'value': '50'},
    ], 'all', payload)
    assert ok_bad_num is False

    # Empty conditions always match
    assert evaluate_conditions([], 'all', payload)[0] is True


def test_live_triggers_congrats_teacher_alert_critical_override_and_cooldown(app, client, db, admin_user, teacher_user, sample_subject, sample_questions):
    """Test real event triggers, mute/quota critical override, and cooldown throttling."""
    db.session.add(SubjectTeacher(subject_id=sample_subject.id, teacher_id=teacher_user.id, is_primary=True, show_name=True))
    stu = Student(
        name_en='Zanyar Student',
        name_ku='زانیار',
        email='zanyar@example.com',
        email_verified=True,
        email_notifications_enabled=True,
        portal_code=generate_unique_portal_code(),
        birth_date=datetime(2002, 4, 5).date(),
        gender='male',
        department_en='Statistics',
        department_ku='ئامار',
        student_code=generate_student_code(8),
        created_by_id=teacher_user.id,
    )
    db.session.add(stu)
    db.session.flush()
    db.session.add(StudentTeacher(student_id=stu.id, teacher_id=teacher_user.id))
    db.session.commit()

    ensure_starter_automation_rules()
    high_rule = AutomationRule.query.filter_by(preset_key='preset_high_score_congrats').first()
    low_rule = AutomationRule.query.filter_by(preset_key='preset_low_score_teacher_alert').first()
    urgent_rule = AutomationRule.query.filter_by(preset_key='preset_urgent_feedback_alert').first()
    high_rule.is_enabled = True
    low_rule.is_enabled = True
    urgent_rule.is_enabled = True
    db.session.commit()

    # 1. Student scores 100% -> preset_high_score_congrats fires PortalNotification + Email!
    app.extensions['outbox'] = []
    r_high = client.post(f'/subject/{sample_subject.slug}/exam/submit', data={
        'taker_mode': 'student',
        'student_code': stu.student_code,
        f'q_{sample_questions[0].id}': 'A',
        f'q_{sample_questions[1].id}': 'A',
        f'q_{sample_questions[2].id}': 'A',
    }, follow_redirects=True)
    assert r_high.status_code == 200
    assert PortalNotification.query.filter_by(recipient_type='student', student_record_id=stu.id, notification_type='automation_rule').count() == 1
    assert any(m['to'] == 'zanyar@example.com' and '100%' in m['subject'] for m in app.extensions['outbox'])
    assert TeacherNotification.query.filter_by(teacher_id=teacher_user.id, notification_type='automation_rule').count() == 0

    # 2. Student scores 33% -> preset_low_score_teacher_alert fires In-App TeacherNotification!
    client.post(f'/subject/{sample_subject.slug}/exam/submit', data={
        'taker_mode': 'student',
        'student_code': stu.student_code,
        f'q_{sample_questions[0].id}': 'A',
        f'q_{sample_questions[1].id}': 'B',
        f'q_{sample_questions[2].id}': 'B',
    }, follow_redirects=True)
    assert TeacherNotification.query.filter_by(teacher_id=teacher_user.id, notification_type='automation_rule').count() == 1

    # 3. Critical rule overrides BOTH Admin Mute AND Quota Guard; non-critical rule stays blocked!
    admin_user.email_notifications_enabled = False
    es = EmailSettings.query.order_by(EmailSettings.id.asc()).first()
    es.quota_pause_threshold_pct = 50
    db.session.commit()
    sender = EmailSenderAccount.query.order_by(EmailSenderAccount.id.asc()).first()
    if sender:
        sender.daily_limit = 10
        # Seed 6 sent logs today -> 60% used (>= 50% threshold triggers Quota Guard, while 4 slots remain for essential!)
        for idx in range(6):
            db.session.add(EmailLog(
                recipient_email=f'q{idx}@example.com',
                sender_account_id=sender.id,
                email_category='notification',
                subject='s',
                status='sent',
            ))
    db.session.add(AutomationRule(
        name='Non-Critical Feedback Ping',
        trigger_event='feedback_submitted',
        match_mode='all',
        conditions_json='[]',
        action_channels='email',
        recipient_target='all_admins',
        subject_en='Non-critical feedback',
        body_en='{feedback_text}',
        is_critical=False,
        is_enabled=True,
    ))
    db.session.commit()

    signup_and_login_guest(client, 'urgent.guest@example.com', name_en='Urgent Guest', birth_date='1999-01-01')
    app.extensions['outbox'] = []
    client.post('/feedback', data={
        'source_page': '/about',
        'feedback_text': 'URGENT server equation typo!',
    }, follow_redirects=True)

    # Critical alert delivered to muted Admin despite Quota Guard, while Non-Critical Feedback Ping did not send!
    assert AdminNotification.query.filter_by(notification_type='automation_rule').count() == 1
    admin_emails_sent = [m for m in app.extensions['outbox'] if m['to'] == 'admin@test.com']
    assert any('URGENT User Feedback' in m['subject'] for m in admin_emails_sent)
    assert not any('Non-critical feedback' in m['subject'] for m in admin_emails_sent)

    # 4. Cooldown throttling suppresses rapid second execution within cooldown window
    urgent_rule.cooldown_minutes = 60
    db.session.commit()
    prev_count = urgent_rule.trigger_count
    emit_event('feedback_submitted', {'author_name': 'Second', 'feedback_text': 'Still urgent!'})
    db.session.refresh(urgent_rule)
    assert urgent_rule.trigger_count == prev_count  # Throttled!


def test_dry_run_simulator_kurdish_ui_and_32csv_backup_restore(app, client, db, admin_user):
    """Dry-run simulator previews without sending/counting; KU UI renders cleanly; 32-CSV backup preserves rules."""
    ensure_starter_automation_rules()
    high_rule = AutomationRule.query.filter_by(preset_key='preset_high_score_congrats').first()
    assert high_rule.trigger_count == 0

    _login(client, 'admin@test.com', 'admin123')
    app.extensions['outbox'] = []

    # Simulate passing & failing payloads
    r_sim_pass = client.post(f'/admin/emails/rules/{high_rule.id}/simulate', json={'payload': {'score': 97}})
    sim_pass = r_sim_pass.get_json()['simulation']
    assert sim_pass['will_fire'] is True
    assert '97%' in sim_pass['preview_en']['subject']
    assert '97%' in sim_pass['preview_ku']['subject']

    r_sim_fail = client.post(f'/admin/emails/rules/{high_rule.id}/simulate', json={'payload': {'score': 42}})
    sim_fail = r_sim_fail.get_json()['simulation']
    assert sim_fail['will_fire'] is False

    # Zero emails sent and trigger_count untouched
    assert len(app.extensions['outbox']) == 0
    db.session.refresh(high_rule)
    assert high_rule.trigger_count == 0

    # Kurdish UI rendering
    c_ku = app.test_client()
    _login(c_ku, 'admin@test.com', 'admin123')
    c_ku.get('/set-lang/ku', follow_redirects=True)
    ku_html = c_ku.get('/admin/emails?tab=rules').get_data(as_text=True)
    assert 'دروستکردنی یاسای خۆکاری IF-THEN' in ku_html

    # Create a custom rule, export 32-CSV ZIP, wipe clean, restore, verify roundtrip!
    custom = AutomationRule(
        name='Persisted Custom Rule',
        trigger_event='student_created',
        match_mode='all',
        conditions_json=json.dumps([{'field': 'department_en', 'op': 'eq', 'value': 'Statistics'}]),
        action_channels='both',
        recipient_target='all_admins',
        subject_en='Welcome {name_en}',
        subject_ku='بەخێربێیت {name_ku}',
        body_en='Dept: {department_en}',
        body_ku='بەش: {department_ku}',
        is_critical=True,
        cooldown_minutes=30,
        is_enabled=True,
        created_by_id=admin_user.id,
    )
    db.session.add(custom)
    db.session.commit()

    zip_bytes = client.get('/admin/export/full_backup').data
    with zipfile.ZipFile(io.BytesIO(zip_bytes), 'r') as zf:
        names = set(zf.namelist())
        assert '32_automation_rules.csv' in names
        assert '33_private_exam_students.csv' in names
        assert '34_footer_contacts.csv' in names
        assert len(names) == 39

    client.post('/admin/system/wipe_clean', data={'confirm_wipe': 'y'}, follow_redirects=True)
    assert AutomationRule.query.count() == 0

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
    restored = AutomationRule.query.filter_by(name='Persisted Custom Rule').first()
    assert restored is not None
    assert restored.is_critical is True and restored.cooldown_minutes == 30
    assert restored.body_ku == 'بەش: {department_ku}'


def test_visual_3step_builder_no_json_and_condition_clearing(app, client, db, admin_user, sample_subject):
    """v0.9.10: Rules UI renders 3-step no-JSON visual builder with real DB subjects and clears conditions cleanly."""
    _login(client, 'admin@test.com', 'admin123')
    rules_html = client.get('/admin/emails?tab=rules').get_data(as_text=True)
    assert 'When &amp; If' in rules_html or 'When & If' in rules_html
    assert 'Then &amp; Who' in rules_html or 'Then & Who' in rules_html
    assert 'Message &amp; Preview' in rules_html or 'Message & Preview' in rules_html
    assert 'name="conditions_json"' not in rules_html
    assert sample_subject.name in rules_html

    # Create rule and edit via visual arrays + clear conditions with conditions_present=1
    client.post('/admin/emails/rules/create', data={
        'name': 'Visual Rule Test',
        'trigger_event': 'exam_submitted',
        'match_mode': 'all',
        'cond_field': ['score', 'subject_id'],
        'cond_op': ['gte', 'eq'],
        'cond_value': ['80', str(sample_subject.id)],
        'action_channels': 'email',
        'recipient_target': 'all_admins',
        'subject_en': 'Score {score}%',
        'body_en': 'Subject: {subject_name}',
        'is_enabled': 'on',
    }, follow_redirects=True)
    rule = AutomationRule.query.filter_by(name='Visual Rule Test').first()
    assert rule is not None
    assert len(rule.parsed_conditions()) == 2

    # Update via visual arrays
    client.post(f'/admin/emails/rules/{rule.id}/update', data={
        'name': 'Visual Rule Test',
        'trigger_event': 'exam_submitted',
        'match_mode': 'all',
        'conditions_present': '1',
        'cond_field': ['taker_type'],
        'cond_op': ['eq'],
        'cond_value': ['student'],
        'action_channels': 'both',
        'recipient_target': 'actor',
        'subject_en': 'Updated {score}%',
        'body_en': 'Body',
    }, follow_redirects=True)
    db.session.refresh(rule)
    assert rule.parsed_conditions() == [{'field': 'taker_type', 'op': 'eq', 'value': 'student'}]

    # Remove all visual conditions (conditions_present=1 with zero cond_field)
    client.post(f'/admin/emails/rules/{rule.id}/update', data={
        'name': 'Visual Rule Test',
        'trigger_event': 'exam_submitted',
        'match_mode': 'all',
        'conditions_present': '1',
        'action_channels': 'both',
        'recipient_target': 'actor',
        'subject_en': 'Updated {score}%',
        'body_en': 'Body',
    }, follow_redirects=True)
    db.session.refresh(rule)
    assert rule.parsed_conditions() == []

    # Kurdish UI renders localized 3-step labels
    c_ku = app.test_client()
    _login(c_ku, 'admin@test.com', 'admin123')
    c_ku.get('/set-lang/ku', follow_redirects=True)
    ku_html = c_ku.get('/admin/emails?tab=rules').get_data(as_text=True)
    assert 'کەی و ئەگەر' in ku_html
    assert 'پەیام و پێشبینین' in ku_html
