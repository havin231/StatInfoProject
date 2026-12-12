"""
v1.0.0 Official Launch Comprehensive Tests covering all features:
1. Removal of under-construction notice on Home + Global Password Hide/Unhide toggle script.
2. Home Completed % bar + Top-Right Subject Bookmark button (Student & Guest, lock guard, confirmation,
   lecture-bookmark auto-bookmarks Subject, Portal split Assigned vs Bookmarked cards with 4/page pagination).
3. Teacher Per-Subject Locked Assignment on create, edit, attach, and bulk import.
4. Soft-delete Student -> Guest (preserving 8-char code & history, unlocking teacher locks) & Admin-only permanent Guest delete.
5. Per-Specific-Email Queue vs Immediate control (all 23 system templates + individual AutomationRule delivery_mode).
6. 40-CSV Full Backup/Restore expansion (40_subject_bookmarks.csv + AutomationRule Delivery_Mode).
7. Admin-Only Selective CSV Import Center (40 tables, Swap-Only enforcement, .csv & .xlsx upload, strict validation,
   mandatory interactive preview even on 0 errors, inline re-validate, Add / Upsert Old->New diff / Full Swap,
   pre-import 40-CSV backup saved & emailed to Admin, plain password auto-bcrypt-hashing, AdminAuditLog).
"""
from datetime import date, datetime
import io
import json
import os
import zipfile

import openpyxl

from app import bcrypt
from app.automation_engine import emit_event
from app.email_service import (
    DEFAULT_EMAIL_TEMPLATES,
    EMAIL_TEMPLATE_QUEUE_META,
    get_template_queue_policy,
    send_templated_email,
)
from app.models import (
    AdminAuditLog,
    AutomationRule,
    EmailQueueJob,
    EmailTemplate,
    FaqItem,
    LectureProgress,
    Page,
    PrivateExam,
    Question,
    Student,
    StudentTeacher,
    Subject,
    SubjectBookmark,
    SubjectTeacher,
    User,
)
from tests.conftest import login_portal_account, signup_and_login_guest


def _login_staff(client, email, password):
    return client.post('/login', data={'email': email, 'password': password}, follow_redirects=True)


def _create_student(db, teacher, name_en='Stu One', email='stu1.v100@test.com', code='STUV1001'):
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


# ---------------------------------------------------------------------------
# 1. Under-Construction Removed & Global Password Eye Toggle
# ---------------------------------------------------------------------------
def test_v100_home_clean_and_global_password_toggle(app, client, db, admin_user):
    home_html = client.get('/').get_data(as_text=True)
    assert 'this website is still under construction.' not in home_html
    assert 'Welcome to' in home_html and 'StatInfoProject' in home_html

    for url in ('/login', '/teacher/apply'):
        html = client.get(url).get_data(as_text=True)
        assert 'enhancePasswordInputs' in html
        assert 'pw-toggle-btn' in html
        assert 'Show password' in html


# ---------------------------------------------------------------------------
# 2. Home Completed %, Top-Right Subject Bookmark, Auto-Bookmark & Split Paginated Portal
# ---------------------------------------------------------------------------
def test_subject_bookmarks_home_completed_pct_and_split_paginated_portal(app, client, db, teacher_user):
    db.session.commit()
    subjs = []
    pages_by_s = {}
    for idx in range(1, 12):  # 11 public subjects
        s = Subject(
            name=f'Stat Course {idx:02d}',
            slug=f'stat-course-{idx:02d}',
            description=f'Course {idx} desc',
            teacher_id=teacher_user.id,
            is_public=True,
        )
        db.session.add(s)
        db.session.flush()
        db.session.add(SubjectTeacher(subject_id=s.id, teacher_id=teacher_user.id, is_primary=True, show_name=True))
        p1 = Page(subject_id=s.id, title=f'Course {idx} Lec 1', content_body='<p>L1</p>')
        p2 = Page(subject_id=s.id, title=f'Course {idx} Lec 2', content_body='<p>L2</p>')
        db.session.add_all([p1, p2])
        db.session.flush()
        subjs.append(s)
        pages_by_s[s.id] = (p1, p2)
    db.session.commit()

    stu = _create_student(db, teacher_user, name_en='Portal Star', email='star@test.com', code='STAR1001')
    # Assign 5 locked subjects (subjs[0..4]) & 5 manual optional bookmarks (subjs[5..9]); leave subjs[10] unbookmarked
    for s in subjs[:5]:
        db.session.add(SubjectBookmark(student_record_id=stu.id, subject_id=s.id, is_locked=True, locked_by_teacher_id=teacher_user.id))
    for s in subjs[5:10]:
        db.session.add(SubjectBookmark(student_record_id=stu.id, subject_id=s.id, is_locked=False))
    db.session.commit()

    login_portal_account(client, 'star@test.com', 'STAR1001')

    # Complete 1/2 lectures in subjs[0] -> Home shows Completed Lectures 50% (never Bookmarked Lectures) & top-right btn
    p1_0, _p2_0 = pages_by_s[subjs[0].id]
    assert client.post(f'/portal/lecture/{p1_0.id}/toggle-complete', json={}).status_code == 200

    home_html = client.get('/').get_data(as_text=True)
    assert 'Completed Lectures' in home_html
    assert 'Bookmarked Lectures' not in home_html
    assert '50% (1/2)' in home_html
    assert f'id="homeSubjBmBtn_{subjs[0].id}"' in home_html
    assert 'data-locked="1"' in home_html
    assert f'id="homeSubjBmBtn_{subjs[10].id}"' in home_html
    assert 'CONFIRM_UNBM_SUBJ' in home_html

    # Locked subject cannot be unbookmarked -> 403 locked
    r_lock = client.post(f'/portal/subject/{subjs[0].id}/toggle-bookmark', json={})
    assert r_lock.status_code == 403 and r_lock.get_json()['status'] == 'locked'

    # Unbookmarked subjs[10]: bookmarking its lecture automatically bookmarks subjs[10]
    p1_10, _ = pages_by_s[subjs[10].id]
    r_lbm = client.post(f'/portal/lecture/{p1_10.id}/toggle-bookmark', json={})
    assert r_lbm.status_code == 200 and r_lbm.get_json()['subject_bookmarked'] is True
    assert SubjectBookmark.query.filter_by(student_record_id=stu.id, subject_id=subjs[10].id).first() is not None

    # Now unbookmark subjs[10] -> lecture bookmark remains preserved while SubjectBookmark removed
    r_unbm = client.post(f'/portal/subject/{subjs[10].id}/toggle-bookmark', json={})
    assert r_unbm.status_code == 200 and r_unbm.get_json()['is_bookmarked'] is False
    assert SubjectBookmark.query.filter_by(student_record_id=stu.id, subject_id=subjs[10].id).first() is None
    assert LectureProgress.query.filter_by(student_record_id=stu.id, page_id=p1_10.id, is_bookmarked=True).first() is not None

    # Portal /my-account splits Assigned Subjects (5) & Bookmarked Subjects (5) with 4/page pagination controls & excludes subjs[10]
    portal_html = client.get('/my-account').get_data(as_text=True)
    assert 'id="lockedSubjectsCard"' in portal_html
    assert 'id="optionalSubjectsCard"' in portal_html
    assert 'data-page-size="4"' in portal_html
    assert 'Stat Course 05' in portal_html  # Not truncated at 4!
    assert 'Stat Course 10' in portal_html
    assert 'Stat Course 11' not in portal_html  # Unbookmarked excluded

    # Guest can also manually bookmark & unbookmark subjects
    client.get('/portal/logout')
    guest, _g_code = signup_and_login_guest(client, 'subjguest@example.com', name_en='Subject Guest')
    r_g_bm = client.post(f'/portal/subject/{subjs[10].id}/toggle-bookmark', json={})
    assert r_g_bm.status_code == 200 and r_g_bm.get_json()['is_bookmarked'] is True
    assert 'Stat Course 11' in client.get('/my-account').get_data(as_text=True)


# ---------------------------------------------------------------------------
# 3. Teacher Per-Subject Locked Assignment & Student Soft-Delete -> Guest
# ---------------------------------------------------------------------------
def test_teacher_per_subject_locking_and_student_soft_delete_to_guest(app, client, db, admin_user, teacher_user):
    subj_a = Subject(name='Calculus A', slug='calc-a', description='A', teacher_id=teacher_user.id, is_public=True)
    subj_b = Subject(name='Algebra B', slug='alg-b', description='B', teacher_id=teacher_user.id, is_public=True)
    db.session.add_all([subj_a, subj_b])
    db.session.commit()

    _login_staff(client, 'teacher@test.com', 'teacher123')

    # Create student selecting ONLY subj_a
    r_cre = client.post(
        '/staff/students',
        data={
            'name_en': 'Narin Omar',
            'name_ku': 'نارین عومەر',
            'email': 'narin@example.com',
            'birth_date': '2003-01-20',
            'gender': 'female',
            'department_en': 'Statistics',
            'department_ku': 'ئامار',
            'locked_subjects_present': '1',
            'locked_subject_ids': [str(subj_a.id)],
        },
        follow_redirects=True,
    )
    assert r_cre.status_code == 200
    narin = Student.query.filter_by(email='narin@example.com').first()
    assert narin is not None and narin.is_student is True
    orig_code = narin.student_code
    assert SubjectBookmark.query.filter_by(student_record_id=narin.id, subject_id=subj_a.id, is_locked=True).first() is not None
    assert SubjectBookmark.query.filter_by(student_record_id=narin.id, subject_id=subj_b.id).first() is None

    # Edit student: unlock subj_a and lock subj_b instead
    r_ed = client.post(
        f'/staff/students/{narin.id}/edit',
        data={
            'name_en': 'Narin Omar',
            'name_ku': 'نارین عومەر',
            'email': 'narin@example.com',
            'birth_date': '2003-01-20',
            'gender': 'female',
            'department_en': 'Statistics',
            'department_ku': 'ئامار',
            'locked_subjects_present': '1',
            'locked_subject_ids': [str(subj_b.id)],
        },
        follow_redirects=True,
    )
    assert r_ed.status_code == 200
    assert SubjectBookmark.query.filter_by(student_record_id=narin.id, subject_id=subj_a.id).first() is None
    assert SubjectBookmark.query.filter_by(student_record_id=narin.id, subject_id=subj_b.id, is_locked=True).first() is not None

    # Teacher deletes/removes student -> converted cleanly to Guest (code kept, lock unlocked!)
    r_del = client.post(f'/staff/students/{narin.id}/delete', follow_redirects=True)
    assert r_del.status_code == 200
    db.session.refresh(narin)
    assert narin.is_student is False
    assert narin.student_code == orig_code
    assert StudentTeacher.query.filter_by(student_id=narin.id).count() == 0
    bm_b = SubjectBookmark.query.filter_by(student_record_id=narin.id, subject_id=subj_b.id).first()
    assert bm_b is not None and bm_b.is_locked is False

    # Teacher CANNOT permanently delete Guest -> 403
    assert client.post(f'/admin/guests/{narin.id}/delete').status_code == 403
    client.get('/logout')

    # Admin CAN permanently delete Guest -> completely purged + audit logged
    _login_staff(client, 'admin@test.com', 'admin123')
    r_adm_del = client.post(f'/admin/guests/{narin.id}/delete', follow_redirects=True)
    assert r_adm_del.status_code == 200
    assert db.session.get(Student, narin.id) is None
    assert AdminAuditLog.query.filter_by(action_type='guest_deleted', target_id=narin.id).first() is not None


# ---------------------------------------------------------------------------
# 4. Per-Specific-Email Queue Control (23 Templates + Individual Rule Delivery Mode)
# ---------------------------------------------------------------------------
def test_per_specific_email_and_rule_queue_control(app, client, db, admin_user):
    assert len(EMAIL_TEMPLATE_QUEUE_META) == 23
    assert {m['key'] for m in EMAIL_TEMPLATE_QUEUE_META} == {t['template_key'] for t in DEFAULT_EMAIL_TEMPLATES}

    rule_imm = AutomationRule(
        name='Immediate Congrats Rule',
        trigger_event='student_created',
        match_mode='all',
        conditions_json='[]',
        action_channels='email',
        recipient_target='actor',
        subject_en='Hi {name_en}',
        body_en='Welcome!',
        is_enabled=True,
        delivery_mode='queue',
    )
    rule_q = AutomationRule(
        name='Queued Admin Notice Rule',
        trigger_event='student_created',
        match_mode='all',
        conditions_json='[]',
        action_channels='email',
        recipient_target='all_admins',
        subject_en='New {name_en}',
        body_en='Created.',
        is_enabled=True,
        delivery_mode='queue',
    )
    db.session.add_all([rule_imm, rule_q])
    db.session.commit()

    _login_staff(client, 'admin@test.com', 'admin123')
    q_html = client.get('/admin/emails?tab=queue').get_data(as_text=True)
    for m in EMAIL_TEMPLATE_QUEUE_META:
        assert m['key'] in q_html
    assert 'Immediate Congrats Rule' in q_html

    # Save per-specific overrides: make student_account_welcome IMMEDIATE and teacher_request_approved QUEUE,
    # plus set rule_imm to 'immediate' and keep rule_q on 'queue'
    post_data = {
        'queue_auto_process': 'on',
        'policy_tpl_student_account_welcome': 'immediate',
        'policy_tpl_teacher_request_approved': 'queue',
        f'rule_mode_{rule_imm.id}': 'immediate',
        f'rule_mode_{rule_q.id}': 'queue',
    }
    r_save = client.post('/admin/emails/queue/policy', data=post_data, follow_redirects=True)
    assert r_save.status_code == 200
    pol = get_template_queue_policy()
    assert pol['student_account_welcome'] == 'immediate'
    assert pol['teacher_request_approved'] == 'queue'
    db.session.refresh(rule_imm)
    db.session.refresh(rule_q)
    assert rule_imm.delivery_mode == 'immediate'
    assert rule_q.delivery_mode == 'queue'

    app.extensions['outbox'] = []
    app.config['EMAIL_QUEUE_DEFER'] = True
    try:
        # 1. student_account_welcome sends IMMEDIATELY even when EMAIL_QUEUE_DEFER=True
        ok1, _ = send_templated_email(
            'student_account_welcome',
            'imm.student@example.com',
            context={'name_en': 'A', 'name_ku': 'A', 'email': 'imm.student@example.com', 'student_code': 'AAAA1111', 'department_en': 'Stat', 'portal_url': 'http://localhost'},
        )
        assert ok1 is True and len(app.extensions['outbox']) == 1
        assert EmailQueueJob.query.count() == 0

        # 2. teacher_request_approved is QUEUED into EmailQueueJob
        ok2, _ = send_templated_email(
            'teacher_request_approved',
            'q.teacher@example.com',
            context={'name': 'T', 'email': 'q.teacher@example.com', 'login_url': 'http://localhost/login', 'admin_note': ''},
        )
        assert ok2 is True and len(app.extensions['outbox']) == 1
        assert EmailQueueJob.query.filter_by(template_key='teacher_request_approved', status='pending').count() == 1

        # 3. Per-rule delivery_mode: rule_imm sends immediately while rule_q enqueues
        emit_event('student_created', {'name_en': 'Zana', 'actor_email': 'zana@example.com', 'email': 'zana@example.com'})
        assert any(m['to'] == 'zana@example.com' for m in app.extensions['outbox'])
        assert EmailQueueJob.query.filter_by(template_key=f'rule_{rule_q.id}', status='pending').count() == 1
    finally:
        app.config['EMAIL_QUEUE_DEFER'] = False


# ---------------------------------------------------------------------------
# 5. 40-CSV Full Backup/Restore Roundtrip (Including 40_subject_bookmarks & Delivery_Mode)
# ---------------------------------------------------------------------------
def test_40csv_backup_and_restore_roundtrip(app, client, db, admin_user, teacher_user, sample_subject):
    stu = _create_student(db, teacher_user, email='bm40@test.com', code='BM401001')
    db.session.add(SubjectBookmark(student_record_id=stu.id, subject_id=sample_subject.id, is_locked=True, locked_by_teacher_id=teacher_user.id))
    rule = AutomationRule(
        name='Rule 40 Mode Check',
        trigger_event='student_created',
        match_mode='all',
        conditions_json='[]',
        action_channels='in_app',
        recipient_target='all_admins',
        subject_en='S',
        body_en='B',
        delivery_mode='immediate',
        is_enabled=True,
    )
    db.session.add(rule)
    db.session.commit()

    _login_staff(client, 'admin@test.com', 'admin123')
    z_resp = client.get('/admin/export/full_backup')
    assert z_resp.status_code == 200
    zf = zipfile.ZipFile(io.BytesIO(z_resp.data))
    names = set(zf.namelist())
    assert len(names) == 40
    assert '40_subject_bookmarks.csv' in names
    assert 'Delivery_Mode' in zf.read('32_automation_rules.csv').decode('utf-8-sig')

    # Preview & Confirm restore
    prev_resp = client.post(
        '/admin/system/restore/preview',
        data={'backup_file': (io.BytesIO(z_resp.data), 'backup40.zip')},
        follow_redirects=True,
    )
    assert prev_resp.status_code == 200
    assert '40-CSV (v1.0.0+)' in prev_resp.get_data(as_text=True)

    stu_id = stu.id
    subj_id = sample_subject.id

    # Wipe SubjectBookmark + Rule, then confirm direct restore
    SubjectBookmark.query.delete()
    AutomationRule.query.delete()
    db.session.commit()

    r_rest = client.post(
        '/admin/system/restore',
        data={'backup_file': (io.BytesIO(z_resp.data), 'backup40.zip'), 'confirm_wipe': 'y'},
        follow_redirects=True,
    )
    assert r_rest.status_code == 200
    restored_bm = SubjectBookmark.query.filter_by(student_record_id=stu_id, subject_id=subj_id).first()
    assert restored_bm is not None and restored_bm.is_locked is True
    restored_rule = AutomationRule.query.filter_by(name='Rule 40 Mode Check').first()
    assert restored_rule is not None and restored_rule.delivery_mode == 'immediate'


# ---------------------------------------------------------------------------
# 6. Admin-Only Selective CSV Import Center
# ---------------------------------------------------------------------------
def test_selective_csv_import_center_full_workflow(app, client, db, admin_user, teacher_user, sample_subject, tmp_path):
    app.instance_path = str(tmp_path)

    # Non-admins blocked with 403 / redirect
    assert client.get('/admin/import/selective').status_code in (302, 403)
    _login_staff(client, 'teacher@test.com', 'teacher123')
    assert client.get('/admin/import/selective').status_code == 403
    assert client.get('/admin/import/selective/template/subjects').status_code == 403
    assert client.post('/admin/import/selective/commit', json={'table_key': 'faqs', 'mode': 'add', 'rows': []}).status_code == 403
    client.get('/logout')

    _login_staff(client, 'admin@test.com', 'admin123')
    imp_html = client.get('/admin/import/selective').get_data(as_text=True)
    assert 'Selective CSV Import Center' in imp_html
    assert '40_subject_bookmarks.csv' in imp_html

    # Download clean blank template CSV
    tpl_resp = client.get('/admin/import/selective/template/questions')
    assert tpl_resp.status_code == 200 and 'Question_Text' in tpl_resp.data.decode('utf-8-sig')

    # 1. Swap-Only table (`email_settings`) rejects 'add' mode
    r_swap_only = client.post(
        '/admin/import/selective/validate',
        json={'table_key': 'email_settings', 'mode': 'add', 'rows': [{}]},
    )
    assert r_swap_only.status_code == 200
    assert r_swap_only.get_json()['ok'] is False
    assert any('Swap-Only' in e for e in r_swap_only.get_json()['global_errors'])

    # 2. Strict validation blocks missing required, wrong enum, and nonexistent FK ID
    bad_csv = (
        "ID,Subject_ID,Page_ID,Question_Text,Question_Text_KU,Option_A,Option_B,Option_C,Option_D,"
        "Option_A_KU,Option_B_KU,Option_C_KU,Option_D_KU,Correct,Is_Kurdish,Lock_Options,Explanation_EN,Explanation_KU\n"
        ",99999,,Bad FK & Empty Opt,,,B,C,D,,,,,Z,False,False,,\n"
    ).encode('utf-8')
    r_bad = client.post(
        '/admin/import/selective/upload',
        data={'table_key': 'questions', 'mode': 'add', 'file': (io.BytesIO(bad_csv), 'bad_q.csv')},
    )
    assert r_bad.status_code == 200
    bdata = r_bad.get_json()
    assert bdata['ok'] is False
    assert '0' in bdata['cell_errors']
    assert 'Subject_ID' in bdata['cell_errors']['0']
    assert 'Option_A' in bdata['cell_errors']['0']
    assert 'Correct' in bdata['cell_errors']['0']

    # Commit MUST refuse when errors remain
    r_refuse = client.post(
        '/admin/import/selective/commit',
        json={'table_key': 'questions', 'mode': 'add', 'rows': bdata['rows']},
    )
    assert r_refuse.status_code == 400

    # Fix inline & Re-validate -> ok=True
    fixed_row = dict(bdata['rows'][0])
    fixed_row['Subject_ID'] = str(sample_subject.id)
    fixed_row['Option_A'] = 'A'
    fixed_row['Correct'] = 'A'
    r_fix = client.post(
        '/admin/import/selective/validate',
        json={'table_key': 'questions', 'mode': 'add', 'rows': [fixed_row]},
    )
    assert r_fix.status_code == 200 and r_fix.get_json()['ok'] is True

    # 3. Upload valid Excel (.xlsx) FAQ file -> still opens preview (ok=True) & commits with pre-import backup emailed!
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(['ID', 'Question', 'Question_KU', 'Answer', 'Answer_KU', 'Sort_Order', 'Created_At'])
    ws.append(['', 'What is StatInfoPRO?', '', 'A bilingual LMS.', '', '1', ''])
    xlsx_buf = io.BytesIO()
    wb.save(xlsx_buf)
    xlsx_buf.seek(0)

    r_xlsx = client.post(
        '/admin/import/selective/upload',
        data={'table_key': 'faqs', 'mode': 'add', 'file': (xlsx_buf, 'faqs.xlsx')},
    )
    assert r_xlsx.status_code == 200
    xdata = r_xlsx.get_json()
    assert xdata['ok'] is True and len(xdata['rows']) == 1

    app.extensions['outbox'] = []
    r_comm_faq = client.post(
        '/admin/import/selective/commit',
        json={'table_key': 'faqs', 'mode': 'add', 'rows': xdata['rows']},
    )
    assert r_comm_faq.status_code == 200
    cdata = r_comm_faq.get_json()
    assert cdata['ok'] is True and cdata['added'] == 1
    assert FaqItem.query.filter_by(question='What is StatInfoPRO?').first() is not None
    # Verify pre-import backup saved to disk & emailed to Admin
    assert len(os.listdir(os.path.join(str(tmp_path), 'auto_backups'))) >= 1
    assert any(
        m['to'] == 'admin@test.com' and m.get('attachments') and m['attachments'][0]['filename'].startswith('pre_selective_import_faqs_')
        for m in app.extensions['outbox']
    )
    assert AdminAuditLog.query.filter_by(action_type='selective_csv_imported').first() is not None

    # 4. Mode 2: Swap Matching Rows (upsert) on `subjects` computes Old -> New diff cleanly
    r_ups_val = client.post(
        '/admin/import/selective/validate',
        json={
            'table_key': 'subjects',
            'mode': 'upsert',
            'rows': [{
                'ID': str(sample_subject.id),
                'Name': sample_subject.name,
                'Name_KU': '',
                'Slug': sample_subject.slug,
                'Description': 'Updated via Selective Swap!',
                'Description_KU': '',
                'Teacher_ID': str(teacher_user.id),
                'Is_Public': 'True',
                'Exam_Student_Only': 'False',
                'Exam_Shuffle_Questions': 'False',
                'Exam_Shuffle_Options': 'False',
                'Exam_Question_Limit': '',
            }],
        },
    )
    udata = r_ups_val.get_json()
    assert udata['ok'] is True and udata['diff']['to_update'] == 1
    assert udata['diff']['swap_diffs']
    assert client.post(
        '/admin/import/selective/commit',
        json={'table_key': 'subjects', 'mode': 'upsert', 'rows': udata['rows']},
    ).status_code == 200
    db.session.refresh(sample_subject)
    assert sample_subject.description == 'Updated via Selective Swap!'

    # 5. Mode 3: Full Table Swap (replace) on `faqs` swaps entire table cleanly
    r_rep = client.post(
        '/admin/import/selective/commit',
        json={
            'table_key': 'faqs',
            'mode': 'replace',
            'rows': [{
                'ID': '',
                'Question': 'Replaced FAQ Q',
                'Question_KU': '',
                'Answer': 'Replaced FAQ A',
                'Answer_KU': '',
                'Sort_Order': '5',
                'Created_At': '',
            }],
        },
    )
    assert r_rep.status_code == 200
    assert FaqItem.query.count() == 1 and FaqItem.query.first().question == 'Replaced FAQ Q'

    # 6. Users Add with plain password hashes cleanly with bcrypt; Users Replace blocks omitting self
    r_user_self_lock = client.post(
        '/admin/import/selective/validate',
        json={
            'table_key': 'users',
            'mode': 'replace',
            'rows': [{
                'ID': '', 'Name': 'Other Admin', 'Name_KU': '', 'Email': 'otheradm@example.com',
                'Email_Verified': 'True', 'Password_Hash': 'Pass12345!', 'Gender': 'male', 'Birth_Date': '',
                'Bio': '', 'Bio_KU': '', 'Is_Admin': 'True', 'Show_Name_On_Subject': 'False',
                'Preferred_Lang': 'en', 'Email_Notifications_Enabled': 'True', 'Admin_Email_Notif_Types': '',
                'Email_Digest_Mode': 'instant', 'Accept_Student_Messages': 'True', 'Profile_Public': 'True',
                'Profile_Show_Name': 'True', 'Profile_Show_Bio': 'True', 'Profile_Show_Age': 'True', 'Profile_Show_Gender': 'True',
            }],
        },
    )
    assert r_user_self_lock.get_json()['ok'] is False

    r_user_add = client.post(
        '/admin/import/selective/commit',
        json={
            'table_key': 'users',
            'mode': 'add',
            'rows': [{
                'ID': '', 'Name': 'Imported Teacher', 'Name_KU': '', 'Email': 'impteach@example.com',
                'Email_Verified': 'True', 'Password_Hash': 'SecretPass99!', 'Gender': 'male', 'Birth_Date': '',
                'Bio': '', 'Bio_KU': '', 'Is_Admin': 'False', 'Show_Name_On_Subject': 'False',
                'Preferred_Lang': 'en', 'Email_Notifications_Enabled': 'True', 'Admin_Email_Notif_Types': '',
                'Email_Digest_Mode': 'instant', 'Accept_Student_Messages': 'True', 'Profile_Public': 'True',
                'Profile_Show_Name': 'True', 'Profile_Show_Bio': 'True', 'Profile_Show_Age': 'True', 'Profile_Show_Gender': 'True',
            }],
        },
    )
    assert r_user_add.status_code == 200
    imp_u = User.query.filter_by(email='impteach@example.com').first()
    assert imp_u is not None and bcrypt.check_password_hash(imp_u.password_hash, 'SecretPass99!')
