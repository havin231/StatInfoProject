"""
Admin-Only Selective CSV / Excel Import Center (v1.1.0).
Supports all 41 canonical tables with:
  - Enforced Swap-Only vs Add/Swap policies per table
  - Strict schema, data-type, enum, unique-key, and live Foreign-Key validation
  - Per-column human-readable EN/KU requirements & examples
  - Row-level Old -> New diff computation (Add, Swap Matching/Upsert, Full Table Swap)
  - Mandatory interactive preview & inline spreadsheet editing even when 0 errors occur
  - Pre-import full 41-CSV backup saved to disk & emailed to Admin (emergency=True) before commit
"""
import csv
import io
import json
import os
import re
from datetime import date, datetime

import openpyxl
import sqlalchemy as sa
from flask import current_app
from flask_babel import get_locale
from sqlalchemy.exc import IntegrityError

from app import bcrypt, db
from app.models import (
    AutomationRule,
    CommentGuest,
    Department,
    EmailSettings,
    EmailTemplate,
    ExamGuest,
    ExamResult,
    GuestAccount,
    Page,
    PageComment,
    PrivateExam,
    PrivateQuestion,
    Question,
    Student,
    Subject,
    SubjectBookmark,
    TeacherRequest,
    User,
)
from app.routes.helpers import (
    cascade_department_rename,
    generate_student_code,
    log_admin_audit,
    sync_student_to_department_teachers,
    sync_teacher_to_department_students,
)
from app.selective_export import (
    EXPORT_CATEGORIES,
    SELECTIVE_EXPORT_TABLES,
    TABLES_BY_KEY,
    render_filtered_csv_text,
)

EMAIL_RE = re.compile(r'^[^@\s]+@[^@\s]+\.[^@\s]+$')

SWAP_ONLY_TABLES = {'email_settings', 'siteinfo', 'email_templates'}
ADVANCED_LOG_TABLES = {'email_logs', 'security_logs', 'admin_audit_logs', 'email_queue_jobs'}

# Explicit CSV header -> SQLAlchemy model attribute where header differs from header.lower()
_ATTR_OVERRIDES = {
    ('users', 'Name'): 'username',
    ('users', 'Name_KU'): 'username_kurdish',
    ('subjects', 'Name_KU'): 'name_kurdish',
    ('subjects', 'Description_KU'): 'description_kurdish',
    ('pages', 'Title_KU'): 'title_kurdish',
    ('pages', 'Content_EN'): 'content_body',
    ('pages', 'Content_KU'): 'content_body_kurdish',
    ('resources', 'Title_KU'): 'title_kurdish',
    ('questions', 'Question_Text_KU'): 'question_text_kurdish',
    ('questions', 'Option_A_KU'): 'option_a_kurdish',
    ('questions', 'Option_B_KU'): 'option_b_kurdish',
    ('questions', 'Option_C_KU'): 'option_c_kurdish',
    ('questions', 'Option_D_KU'): 'option_d_kurdish',
    ('questions', 'Correct'): 'correct_answer',
    ('commands', 'Title_KU'): 'title_kurdish',
    ('commands', 'Description_KU'): 'description_kurdish',
    ('commands', 'Command'): 'command_text',
    ('siteinfo', 'Title_KU'): 'title_kurdish',
    ('siteinfo', 'Content_KU'): 'content_kurdish',
    ('tools', 'Title_KU'): 'title_kurdish',
    ('tools', 'Description_KU'): 'description_kurdish',
    ('private_exams', 'Title_KU'): 'title_kurdish',
    ('private_questions', 'Question_Text_KU'): 'question_text_kurdish',
    ('private_questions', 'Option_A_KU'): 'option_a_kurdish',
    ('private_questions', 'Option_B_KU'): 'option_b_kurdish',
    ('private_questions', 'Option_C_KU'): 'option_c_kurdish',
    ('private_questions', 'Option_D_KU'): 'option_d_kurdish',
    ('private_questions', 'Correct'): 'correct_answer',
    ('faqs', 'Question_KU'): 'question_kurdish',
    ('faqs', 'Answer_KU'): 'answer_kurdish',
    ('email_logs', 'Sender_Account_ID'): 'sender_account_id',
}

# Unique-key groups per table (single columns or composite tuples)
_UNIQUE_KEYS = {
    'users': [('Email',), ('Name',)],
    'subjects': [('Slug',)],
    'subject_teachers': [('Subject_ID', 'Teacher_ID')],
    'students': [('Email',), ('Student_Code',)],
    'siteinfo': [('Key',)],
    'student_teachers': [('Student_ID', 'Teacher_ID')],
    'private_exams': [('Access_Token',)],
    'private_exam_questions': [('Private_Exam_ID', 'Private_Question_ID')],
    'private_exam_students': [('Private_Exam_ID', 'Student_ID')],
    'comment_guests': [('Guest_Code',)],
    'exam_guests': [('Guest_Code',)],
    'guest_accounts': [('Guest_Code',), ('Email',)],
    'email_templates': [('Template_Key',)],
    'error_reports': [('Ref_Code',), ('Fingerprint',)],
    'weak_topic_mastery': [('Student_Record_ID', 'Question_ID')],
    'lecture_progress': [('Student_Record_ID', 'Page_ID')],
    'subject_bookmarks': [('Student_Record_ID', 'Subject_ID')],
    'departments': [('Name_EN',)],
}

# Foreign key header -> dynamic option key + model class
_FK_HEADER_MAP = {
    'Teacher_ID': ('users', User),
    'Created_By_ID': ('users', User),
    'Reviewed_By_ID': ('users', User),
    'Resolved_By_ID': ('users', User),
    'Replied_By_ID': ('users', User),
    'Sender_User_ID': ('users', User),
    'Actor_User_ID': ('users', User),
    'Author_User_ID': ('users', User),
    'Locked_By_Teacher_ID': ('users', User),
    'Subject_ID': ('subjects', Subject),
    'Related_Subject_ID': ('subjects', Subject),
    'Page_ID': ('pages', Page),
    'Related_Page_ID': ('pages', Page),
    'Question_ID': ('questions', Question),
    'Related_Question_ID': ('questions', Question),
    'Private_Exam_ID': ('private_exams', PrivateExam),
    'Private_Question_ID': ('private_questions', PrivateQuestion),
    'Exam_Result_ID': ('exam_results', ExamResult),
    'Student_ID': ('students', Student),
    'Student_Record_ID': ('students', Student),
    'Guest_Account_ID': ('guest_accounts', GuestAccount),
    'Linked_Guest_Account_ID': ('guest_accounts', GuestAccount),
    'Exam_Guest_ID': ('exam_guests', ExamGuest),
    'Comment_Guest_ID': ('comment_guests', CommentGuest),
    'Parent_ID': ('comments', PageComment),
    'Department_ID': ('departments', Department),
}

_ENUM_OPTIONS = {
    ('*', 'Gender'): ['male', 'female', 'other'],
    ('*', 'Taker_Gender'): ['male', 'female', 'other'],
    ('*', 'Correct'): ['A', 'B', 'C', 'D'],
    ('*', 'Correct_Option'): ['A', 'B', 'C', 'D'],
    ('*', 'Selected_Option'): ['A', 'B', 'C', 'D'],
    ('*', 'Preferred_Lang'): ['en', 'ku'],
    ('*', 'Lang'): ['en', 'ku'],
    ('users', 'Email_Digest_Mode'): ['instant', 'daily', 'off'],
    ('teacher_requests', 'Status'): ['pending', 'approved', 'rejected'],
    ('error_reports', 'Status'): ['open', 'investigating', 'resolved'],
    ('email_queue_jobs', 'Status'): ['pending', 'retry', 'processing', 'sent', 'dead_letter'],
    ('email_logs', 'Status'): ['sent', 'failed'],
    ('email_settings', 'Provider'): ['console', 'gmail', 'outlook', 'custom_smtp', 'sendgrid', 'brevo_api'],
    ('email_senders', 'Provider'): ['console', 'gmail', 'outlook', 'custom_smtp', 'sendgrid', 'brevo_api'],
    ('email_settings', 'Backup_Recipient_Mode'): ['first_admin', 'all_admins', 'custom'],
    ('automation_rules', 'Match_Mode'): ['all', 'any'],
    ('automation_rules', 'Action_Channels'): ['email', 'in_app', 'both'],
    ('automation_rules', 'Recipient_Target'): ['actor', 'subject_teachers', 'all_admins', 'all_teachers', 'custom_email'],
    ('automation_rules', 'Delivery_Mode'): ['queue', 'immediate'],
    ('email_logs', 'Email_Category'): ['essential', 'notification'],
    ('email_queue_jobs', 'Email_Category'): ['essential', 'notification'],
    ('portal_notifications', 'Recipient_Type'): ['guest', 'student'],
    ('footer_contacts', 'Item_Type'): ['email', 'phone', 'whatsapp', 'telegram', 'instagram', 'facebook', 'youtube', 'website', 'location', 'custom'],
    ('footer_contacts', 'Display_Mode'): ['icon_and_label', 'icon_only', 'icon_and_value'],
    ('footer_contacts', 'Color_Style'): ['primary', 'success', 'info', 'warning', 'danger', 'secondary', 'dark', 'custom'],
}

_TIMESTAMP_HEADERS = {
    'Created_At', 'Updated_At', 'Added_At', 'Assigned_At', 'Last_Updated',
    'Date_Submitted', 'Checked_At', 'Next_Attempt_At', 'Last_Triggered_At',
    'Reviewed_At', 'Resolved_At', 'Last_Emailed_At', 'Last_Missed_At',
    'Last_Practiced_At', 'Completed_At', 'Delete_Scheduled_At', 'Replied_At', 'Sent_At',
}

# Columns that can legitimately stay empty on insert/update unless explicitly filled
_OPTIONAL_HEADERS = {
    'ID', 'Password_Hash', 'Student_Code', 'Name_KU', 'Title_KU', 'Description',
    'Description_KU', 'Content_KU', 'Question_Text_KU', 'Option_A_KU', 'Option_B_KU',
    'Option_C_KU', 'Option_D_KU', 'Question_KU', 'Answer_KU', 'Bio', 'Bio_EN', 'Bio_KU',
    'Reason_KU', 'Explanation_EN', 'Explanation_KU', 'Question_Limit', 'Exam_Question_Limit',
    'Quiz_Question_Limit', 'Page_ID', 'Teacher_ID', 'Private_Exam_ID', 'Student_Record_ID',
    'Guest_Account_ID', 'Exam_Guest_ID', 'Comment_Guest_ID', 'Parent_ID', 'Author_User_ID',
    'Author_Email', 'Taker_Email', 'Personality_Info', 'Department_EN', 'Department_KU',
    'Portal_Code', 'Linked_Guest_Account_ID', 'Admin_Note', 'Reviewed_By_ID',
    'API_Key', 'SMTP_Host', 'SMTP_Username', 'SMTP_Password', 'Backup_Custom_Emails',
    'Queue_Policy_JSON', 'Placeholders_Hint', 'Error_Message', 'Last_Error', 'Template_Key',
    'Unsubscribe_Token', 'HTML_Body', 'Custom_Recipients', 'Subject_KU', 'Body_KU',
    'Preset_Key', 'Created_By_ID', 'Sender_User_ID', 'Related_URL', 'Custom_Color', 'URL',
    'Details_JSON', 'IP_Address', 'Target_Type', 'Target_ID', 'Private_Question_ID',
    'Selected_Option', 'Locked_By_Teacher_ID', 'Resolved_By_ID', 'Replied_By_ID',
    'Sender_Account_ID', 'Sender_Email', 'Actor_User_ID', 'Actor_Email', 'Source_Page',
    'Admin_Reply', 'User_Feedback', 'Request_Path', 'Request_Method', 'User_Role',
    'User_ID', 'Error_Message', 'Traceback_Text', 'Admin_Email_Notif_Types', 'Birth_Date',
    'Taker_Birth_Date', 'Author_Birth_Date', 'Taker_Gender', 'Author_Age', 'Gender',
    'Related_Subject_ID', 'Related_Page_ID', 'Related_Question_ID', 'Actor_Type', 'Actor_ID',
    'Actor_Name', 'Sender_ID', 'Student_ID', 'Department_ID', 'Custom_Department',
    'Last_Edited_By_Admin', 'Description_EN',
}

# Re-tighten non-nullable or strictly required business fields per table
_REQUIRED_OVERRIDES = {
    'users': {'Name', 'Email', 'Preferred_Lang'},
    'subjects': {'Name', 'Slug'},
    'subject_teachers': {'Subject_ID', 'Teacher_ID'},
    'pages': {'Subject_ID', 'Title', 'Content_EN'},
    'resources': {'Page_ID', 'Title', 'Link'},
    'questions': {'Subject_ID', 'Question_Text', 'Option_A', 'Option_B', 'Option_C', 'Option_D', 'Correct'},
    'exam_results': {'Subject_ID', 'Score', 'Correct_Count', 'Total_Questions', 'Taker_Name'},
    'students': {'Name_EN', 'Name_KU', 'Email', 'Gender', 'Birth_Date'},
    'commands': {'Title', 'Command', 'Description'},
    'siteinfo': {'Key', 'Title', 'Content'},
    'tools': {'Title', 'Link', 'Description'},
    'comments': {'Page_ID', 'Author_Name', 'Comment_Text'},
    'student_teachers': {'Student_ID', 'Teacher_ID'},
    'teacher_requests': {'Name_EN', 'Name_KU', 'Email', 'Gender', 'Birth_Date', 'Reason'},
    'admin_notifications': {'Notification_Type', 'Title', 'Message'},
    'teacher_notifications': {'Teacher_ID', 'Notification_Type', 'Title', 'Message'},
    'private_exams': {'Subject_ID', 'Title', 'Access_Token'},
    'private_questions': {'Subject_ID', 'Question_Text', 'Option_A', 'Option_B', 'Option_C', 'Option_D', 'Correct'},
    'private_exam_questions': {'Private_Exam_ID', 'Private_Question_ID'},
    'private_exam_students': {'Private_Exam_ID', 'Student_ID'},
    'faqs': {'Question', 'Answer'},
    'email_settings': {'Provider', 'Sender_Email', 'Sender_Name', 'SMTP_Port'},
    'email_templates': {'Template_Key', 'Name_EN', 'Subject_EN', 'Body_EN'},
    'email_senders': {'Label', 'Provider', 'Sender_Email', 'Daily_Limit'},
    'automation_rules': {'Name', 'Trigger_Event', 'Action_Channels', 'Recipient_Target', 'Subject_EN', 'Body_EN'},
    'footer_contacts': {'Item_Type', 'Label_EN', 'Value'},
    'exam_attempt_answers': {'Exam_Result_ID', 'Correct_Option'},
    'weak_topic_mastery': {'Student_Record_ID', 'Question_ID', 'Subject_ID'},
    'lecture_progress': {'Student_Record_ID', 'Page_ID', 'Subject_ID'},
    'email_queue_jobs': {'Recipient_Email', 'Subject', 'Text_Body'},
    'subject_bookmarks': {'Student_Record_ID', 'Subject_ID'},
    'departments': {'Name_EN'},
}


def header_to_attr(table_key, header):
    return _ATTR_OVERRIDES.get((table_key, header)) or header.lower()


def _column_spec_for(table_key, model, header):
    attr = header_to_attr(table_key, header)
    col = model.__table__.columns.get(attr)
    fk_info = _FK_HEADER_MAP.get(header)
    enum_vals = _ENUM_OPTIONS.get((table_key, header)) or _ENUM_OPTIONS.get(('*', header))
    is_ts = header in _TIMESTAMP_HEADERS

    col_type = 'str'
    if header == 'ID':
        col_type = 'id'
    elif fk_info:
        col_type = 'fk'
    elif table_key == 'users' and header == 'Password_Hash':
        col_type = 'password'
    elif enum_vals:
        col_type = 'enum'
    elif col is not None and isinstance(col.type, sa.Boolean):
        col_type = 'bool'
    elif col is not None and isinstance(col.type, sa.Integer):
        col_type = 'int'
    elif col is not None and isinstance(col.type, sa.Float):
        col_type = 'float'
    elif col is not None and isinstance(col.type, sa.DateTime):
        col_type = 'datetime'
    elif col is not None and isinstance(col.type, sa.Date):
        col_type = 'date'
    elif header in ('Email', 'Sender_Email', 'Recipient_Email', 'Author_Email', 'Taker_Email', 'Reporter_Email', 'Actor_Email'):
        col_type = 'email'
    elif 'JSON' in header:
        col_type = 'json'

    req_set = _REQUIRED_OVERRIDES.get(table_key, set())
    if header in req_set:
        required = True
    elif header in _OPTIONAL_HEADERS or is_ts:
        required = False
    elif col is not None:
        required = (not col.nullable) and (col.default is None) and (col.server_default is None)
    else:
        required = False

    # Friendly description & concrete example per type
    desc_en, desc_ku, example = _describe_col(table_key, header, col_type, enum_vals, fk_info, required)

    return {
        'name': header,
        'attr': attr,
        'col_type': col_type,
        'required': required,
        'enum_values': enum_vals or [],
        'fk_key': fk_info[0] if fk_info else None,
        'example': example,
        'desc_en': desc_en,
        'desc_ku': desc_ku,
    }


def _describe_col(table_key, header, col_type, enum_vals, fk_info, required):
    if header == 'ID':
        return (
            'Row ID (optional in Add mode; matches existing record in Swap mode).',
            'ناسنامەی ڕیز (لە دۆخی زیادکردندا ئارەزوومەندانەیە؛ لە گۆڕیندا ڕیز دەناسێتەوە).',
            '1',
        )
    if col_type == 'password':
        return (
            'Bcrypt hash ($2b$...) OR plain password (min 6 chars, auto-hashed cleanly on save).',
            'هاشی وشەی نهێنی ($2b$...) یان وشەی نهێنی سادە (لانی کەم ٦ پیت، خۆکار هاش دەکرێت).',
            'StrongPass123!',
        )
    if header == 'Student_Code':
        return (
            'Unique uppercase code (e.g. 8 chars). Required for Students (use Auto-Generate Codes helper in Add mode).',
            'کۆدی بێهاوتا (وەک ٨ پیت). دەتوانیت دوگمەی دروستکردنی خۆکار بەکاربهێنیت.',
            'STU9102A',
        )
    if col_type == 'fk' and fk_info:
        fk_t = TABLES_BY_KEY.get(fk_info[0], {})
        return (
            f"Valid numeric ID from {fk_t.get('filename', fk_info[0])} ({fk_t.get('label_en', fk_info[0])}).",
            f"ژمارەی ID ی دروست لە {fk_t.get('label_ku', fk_info[0])}.",
            '1',
        )
    if col_type == 'enum' and enum_vals:
        return (
            'Must be exactly one of: ' + ', '.join(enum_vals),
            'دەبێت یەکێک بێت لە: ' + '، '.join(enum_vals),
            enum_vals[0],
        )
    if col_type == 'bool':
        return (
            'Boolean: True or False.',
            'دۆخی بەڵێ/نەخێر: True یان False.',
            'True',
        )
    if col_type == 'int':
        return (
            'Whole integer number.',
            'ژمارەیەکی تەواو (Integer).',
            '10',
        )
    if col_type == 'float':
        return (
            'Decimal number (e.g. 87.5).',
            'ژمارەی دەیی (نموونە 87.5).',
            '87.5',
        )
    if col_type == 'date':
        return (
            'Date formatted strictly as YYYY-MM-DD.',
            'بەروار بە شێوەی YYYY-MM-DD.',
            '2002-05-15',
        )
    if col_type == 'datetime':
        return (
            'UTC DateTime formatted as YYYY-MM-DD HH:MM:SS (leave blank to auto-fill current time if optional).',
            'کات و بەروار بە شێوەی YYYY-MM-DD HH:MM:SS.',
            '2026-12-12 10:00:00',
        )
    if col_type == 'email':
        return (
            'Valid email address (name@domain.com).',
            'ناونیشانی ئیمەیڵی دروست (name@domain.com).',
            'user@example.com',
        )
    if col_type == 'json':
        return (
            'Valid JSON string (e.g. [] or {}).',
            'دەقی دروستی JSON (نموونە [] یان {}).',
            '[]',
        )
    req_note_en = 'Required text value.' if required else 'Optional text value.'
    req_note_ku = 'دەقی پێویست.' if required else 'دەقی ئارەزوومەندانە.'
    ex = 'Sample text'
    if header == 'Slug':
        ex = 'probability-101'
    elif header == 'Access_Token':
        ex = 'TOKEN1234567890'
    elif header == 'Template_Key':
        ex = 'student_account_welcome'
    elif header == 'Key':
        ex = 'about_page'
    elif header == 'URL' or header == 'Link':
        ex = 'https://example.com'
    return req_note_en, req_note_ku, ex


def get_import_table_specs():
    """Return ordered list of all 41 table import specifications."""
    specs = []
    for t in SELECTIVE_EXPORT_TABLES:
        tkey = t['key']
        model = t['model']
        cols = [_column_spec_for(tkey, model, h) for h, _fn in t['columns']]
        swap_only = tkey in SWAP_ONLY_TABLES
        specs.append({
            'key': tkey,
            'filename': t['filename'],
            'category': 'advanced_logs' if tkey in ADVANCED_LOG_TABLES else t['category'],
            'label_en': t['label_en'],
            'label_ku': t['label_ku'],
            'swap_only': swap_only,
            'is_advanced_log': tkey in ADVANCED_LOG_TABLES,
            'allowed_modes': ['upsert', 'replace'] if swap_only else ['add', 'upsert', 'replace'],
            'unique_keys': [list(uk) for uk in _UNIQUE_KEYS.get(tkey, [])],
            'columns': cols,
        })
    return specs


IMPORT_SPECS_BY_KEY = {s['key']: s for s in get_import_table_specs()}


def build_selective_import_metadata(lang='en'):
    """Build UI JSON payload containing all 41 tables, groups, column specs, and live FK dropdown options."""
    try:
        lang = get_locale().language
    except Exception:
        pass

    cats = list(EXPORT_CATEGORIES) + [
        {'key': 'advanced_logs', 'label_en': 'Advanced / System Logs', 'label_ku': 'تۆمارە پێشکەوتووەکانی سیستەم'}
    ]

    fk_options = {
        'users': [{'value': str(u.id), 'label': f"{u.id}: {u.display_name(lang)} ({u.email})"} for u in User.query.order_by(User.id.asc()).all()],
        'subjects': [{'value': str(s.id), 'label': f"{s.id}: {s.display_name(lang)}"} for s in Subject.query.order_by(Subject.id.asc()).all()],
        'pages': [{'value': str(p.id), 'label': f"{p.id}: {p.display_title(lang)}"} for p in Page.query.order_by(Page.id.asc()).all()],
        'questions': [{'value': str(q.id), 'label': f"{q.id}: {(q.question_text or '')[:55]}"} for q in Question.query.order_by(Question.id.asc()).limit(250).all()],
        'private_exams': [{'value': str(pe.id), 'label': f"{pe.id}: {pe.display_title(lang)}"} for pe in PrivateExam.query.order_by(PrivateExam.id.asc()).all()],
        'private_questions': [{'value': str(pq.id), 'label': f"{pq.id}: {(pq.question_text or '')[:55]}"} for pq in PrivateQuestion.query.order_by(PrivateQuestion.id.asc()).limit(250).all()],
        'exam_results': [{'value': str(er.id), 'label': f"{er.id}: {er.taker_name} ({er.score}%)"} for er in ExamResult.query.order_by(ExamResult.id.desc()).limit(150).all()],
        'students': [{'value': str(s.id), 'label': f"{s.id}: {s.display_name(lang)} [{s.student_code}]"} for s in Student.query.order_by(Student.id.asc()).all()],
        'guest_accounts': [{'value': str(g.id), 'label': f"{g.id}: {g.name} ({g.email})"} for g in GuestAccount.query.order_by(GuestAccount.id.asc()).all()],
        'exam_guests': [{'value': str(eg.id), 'label': f"{eg.id}: {eg.taker_name}"} for eg in ExamGuest.query.order_by(ExamGuest.id.asc()).all()],
        'comment_guests': [{'value': str(cg.id), 'label': f"{cg.id}: {cg.author_name}"} for cg in CommentGuest.query.order_by(CommentGuest.id.asc()).all()],
        'comments': [{'value': str(c.id), 'label': f"{c.id}: {c.author_name}"} for c in PageComment.query.order_by(PageComment.id.desc()).limit(100).all()],
        'departments': [{'value': str(d.id), 'label': f"{d.id}: {d.display_name(lang)}"} for d in Department.query.order_by(Department.name_en.asc()).all()],
    }

    return {
        'categories': cats,
        'tables': get_import_table_specs(),
        'fk_options': fk_options,
    }


def generate_blank_template_csv(table_key):
    """Return UTF-8-SIG blank template CSV with exact canonical headers + 1 sample row."""
    spec = IMPORT_SPECS_BY_KEY.get(table_key)
    if not spec:
        return None, None
    headers = [c['name'] for c in spec['columns']]
    sample_row = [c['example'] if c['required'] or c['name'] != 'ID' else '' for c in spec['columns']]
    if table_key == 'users':
        idx_map = {h: i for i, h in enumerate(headers)}
        if 'Name' in idx_map:
            sample_row[idx_map['Name']] = 'New Teacher'
        if 'Email' in idx_map:
            sample_row[idx_map['Email']] = 'new.teacher@example.com'
        if 'Password_Hash' in idx_map:
            sample_row[idx_map['Password_Hash']] = 'TeacherPass123!'
    csv_text = render_filtered_csv_text(headers, [sample_row])
    base = spec['filename'].replace('.csv', '')
    return csv_text.encode('utf-8'), f"{base}_template.csv"


def parse_uploaded_spreadsheet(file_storage):
    """Parse an uploaded .csv or .xlsx into `(headers, rows_of_dicts)` cleanly."""
    if not file_storage or not getattr(file_storage, 'filename', ''):
        return None, None, 'Please choose a .csv or .xlsx file.'
    fname = file_storage.filename.lower()
    raw_bytes = file_storage.read()
    if not raw_bytes:
        return None, None, 'Uploaded file is empty.'

    if fname.endswith('.xlsx'):
        try:
            wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), data_only=True)
            ws = wb.active
            all_vals = list(ws.iter_rows(values_only=True))
            if not all_vals:
                return None, None, 'Excel workbook has no rows.'
            headers = [str(c if c is not None else '').strip() for c in all_vals[0]]
            headers = [h for h in headers if h]
            if not headers:
                return None, None, 'Header row is empty.'
            rows_out = []
            for tup in all_vals[1:]:
                if not any(v is not None and str(v).strip() != '' for v in tup):
                    continue
                rmap = {}
                for idx, h in enumerate(headers):
                    val = tup[idx] if idx < len(tup) else None
                    if isinstance(val, datetime):
                        rmap[h] = val.isoformat(sep=' ')
                    elif isinstance(val, date):
                        rmap[h] = val.isoformat()
                    elif val is None:
                        rmap[h] = ''
                    else:
                        rmap[h] = str(val).strip()
                rows_out.append(rmap)
            return headers, rows_out, None
        except Exception as e:
            return None, None, f'Could not read Excel (.xlsx) file: {e}'

    if not fname.endswith('.csv'):
        return None, None, 'Unsupported file type. Upload a .csv or .xlsx file.'

    text = None
    for enc in ('utf-8-sig', 'utf-8', 'latin-1'):
        try:
            text = raw_bytes.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        return None, None, 'Unable to decode CSV text as UTF-8.'

    reader = csv.reader(io.StringIO(text))
    raw_rows = list(reader)
    if not raw_rows:
        return None, None, 'CSV file has no header row.'
    headers = [h.lstrip('\ufeff').strip() for h in raw_rows[0] if h is not None]
    headers = [h for h in headers if h]
    if not headers:
        return None, None, 'CSV header row is empty.'

    rows_out = []
    for raw_r in raw_rows[1:]:
        if not any((c or '').strip() for c in raw_r):
            continue
        rmap = {}
        for idx, h in enumerate(headers):
            rmap[h] = (raw_r[idx] if idx < len(raw_r) else '').strip()
        rows_out.append(rmap)
    return headers, rows_out, None


def _coerce_value(raw_str, col_spec, mode='add', existing_row_present=False, table_key=''):
    """Validate & coerce one cell string according to col_spec; returns `(typed_val, error_msg)`."""
    val = '' if raw_str is None else str(raw_str).strip()
    ctype = col_spec['col_type']
    header = col_spec['name']
    required = col_spec['required']

    if header == 'ID':
        if not val:
            return None, None
        try:
            ival = int(val)
            if ival <= 0:
                return None, 'ID must be a positive integer.'
            return ival, None
        except ValueError:
            return None, 'ID must be a positive whole integer.'

    if header == 'Password_Hash' and table_key == 'users':
        if not val:
            if mode == 'upsert' and existing_row_present:
                return '__KEEP__', None
            return None, 'Password or Password_Hash is required for new users (min 6 chars).'
        if val.startswith(('$2b$', '$2a$', '$2y$')) and len(val) >= 20:
            return val, None
        if len(val) < 6:
            return None, 'Plain password must be at least 6 characters.'
        return val, None

    if not val:
        if required:
            return None, f'"{header}" is required and cannot be blank.'
        return None, None

    if ctype == 'bool':
        low = val.lower()
        if low in ('true', '1', 'yes'):
            return True, None
        if low in ('false', '0', 'no'):
            return False, None
        return None, 'Must be True or False.'

    if ctype in ('int', 'fk'):
        try:
            return int(val), None
        except ValueError:
            return None, 'Must be a valid integer.'

    if ctype == 'float':
        try:
            return float(val), None
        except ValueError:
            return None, 'Must be a valid number.'

    if ctype == 'date':
        try:
            return datetime.strptime(val[:10], '%Y-%m-%d').date(), None
        except ValueError:
            return None, 'Must be a valid YYYY-MM-DD date.'

    if ctype == 'datetime':
        try:
            norm = val.replace('T', ' ')[:19]
            if len(norm) == 10:
                return datetime.strptime(norm, '%Y-%m-%d'), None
            return datetime.fromisoformat(norm), None
        except ValueError:
            return None, 'Must be YYYY-MM-DD HH:MM:SS datetime.'

    if ctype == 'email':
        if not EMAIL_RE.match(val):
            return None, 'Invalid email format (expected user@domain.com).'
        return val.lower(), None

    if ctype == 'json':
        try:
            json.loads(val)
            return val, None
        except Exception:
            return None, 'Must be valid JSON.'

    if ctype == 'enum':
        allowed = col_spec.get('enum_values') or []
        if allowed and val not in allowed:
            # Case-insensitive normalization check for convenience
            low_map = {a.lower(): a for a in allowed}
            if val.lower() in low_map:
                return low_map[val.lower()], None
            return None, 'Must be one of: ' + ', '.join(allowed)
        return val, None

    return val, None


def _normalize_row_dicts(spec, rows_list):
    """Ensure every row dict contains all canonical headers of `spec` cleanly as strings."""
    canonical_headers = [c['name'] for c in spec['columns']]
    normalized = []
    for r in (rows_list or []):
        if not isinstance(r, dict):
            continue
        out = {}
        for h in canonical_headers:
            v = r.get(h, '')
            out[h] = '' if v is None else str(v).strip()
        normalized.append(out)
    return normalized


def _find_existing_for_upsert(spec, row_dict):
    """Locate matching DB record by ID first, then by any unique key tuple."""
    tkey = spec['key']
    model = TABLES_BY_KEY[tkey]['model']
    raw_id = (row_dict.get('ID') or '').strip()
    if raw_id:
        try:
            found = db.session.get(model, int(raw_id))
            if found:
                return found
        except (ValueError, TypeError):
            pass

    for uk_tuple in _UNIQUE_KEYS.get(tkey, []):
        clauses = []
        ok_all = True
        for h in uk_tuple:
            val = (row_dict.get(h) or '').strip()
            if not val:
                ok_all = False
                break
            attr = header_to_attr(tkey, h)
            col = getattr(model, attr)
            if h in ('Email', 'Slug', 'Template_Key', 'Student_Code', 'Guest_Code'):
                clauses.append(sa.func.lower(col) == val.lower())
            elif attr.endswith('_id'):
                try:
                    clauses.append(col == int(val))
                except ValueError:
                    ok_all = False
                    break
            else:
                clauses.append(col == val)
        if ok_all and clauses:
            found = model.query.filter(*clauses).first()
            if found:
                return found

    if tkey == 'email_settings':
        return EmailSettings.query.first()
    return None


def validate_and_diff_import(table_key, mode, uploaded_headers, rows_list, current_admin_id=None):
    """
    Strictly validate uploaded/edited rows and build detailed per-cell errors & Change Diff Summary.
    """
    spec = IMPORT_SPECS_BY_KEY.get(table_key)
    if not spec:
        return {'ok': False, 'global_errors': ['Unknown CSV table selected.'], 'rows': [], 'cell_errors': {}, 'diff': {}}

    mode = (mode or 'upsert').strip().lower()
    global_errors = []
    global_warnings = []

    if mode not in spec['allowed_modes']:
        if spec['swap_only'] and mode == 'add':
            global_errors.append(f"'{spec['filename']}' is Swap-Only and cannot have duplicate rows added. Choose Swap Matching or Full Table Swap.")
        else:
            global_errors.append(f"Invalid import mode '{mode}' for {spec['filename']}.")

    canonical_headers = [c['name'] for c in spec['columns']]
    if uploaded_headers is not None:
        missing_cols = [h for h in canonical_headers if h not in uploaded_headers]
        extra_cols = [h for h in uploaded_headers if h not in canonical_headers]
        if missing_cols:
            global_warnings.append(
                'Missing column(s) in file (added empty in preview so you can fill them): ' + ', '.join(missing_cols)
            )
        if extra_cols:
            global_warnings.append(
                'Unknown column(s) ignored cleanly: ' + ', '.join(extra_cols)
            )

    norm_rows = _normalize_row_dicts(spec, rows_list)
    if not norm_rows:
        global_warnings.append('No data rows loaded yet. Use "+ Add Row" or upload a populated file.')

    # Preload live FK valid ID sets
    fk_id_sets = {}
    for col_spec in spec['columns']:
        if col_spec['col_type'] == 'fk':
            fk_model = _FK_HEADER_MAP[col_spec['name']][1]
            if fk_model not in fk_id_sets:
                fk_id_sets[fk_model] = {r[0] for r in db.session.query(fk_model.id).all()}

    # Track unique collisions within file & DB ID collisions
    existing_ids = {r[0] for r in db.session.query(TABLES_BY_KEY[table_key]['model'].id).all()}
    seen_ids_in_file = {}
    seen_uk_in_file = {tuple(uk): {} for uk in _UNIQUE_KEYS.get(table_key, [])}

    export_spec = TABLES_BY_KEY[table_key]
    export_col_fns = dict(export_spec['columns'])

    cell_errors = {}
    add_count = 0
    update_count = 0
    unchanged_count = 0
    swap_diffs = []
    coerced_rows = []

    batch_ids = set()
    for r in norm_rows:
        try:
            if (r.get('ID') or '').strip():
                batch_ids.add(int(r['ID'].strip()))
        except ValueError:
            pass

    for r_idx, rdict in enumerate(norm_rows):
        row_errs = {}
        matched_obj = _find_existing_for_upsert(spec, rdict) if mode == 'upsert' else None

        parsed_row = {}
        for cspec in spec['columns']:
            h = cspec['name']
            tval, err = _coerce_value(
                rdict.get(h, ''),
                cspec,
                mode=mode,
                existing_row_present=(matched_obj is not None),
                table_key=table_key,
            )
            if err:
                row_errs[h] = err
            else:
                parsed_row[h] = tval
                if h == 'ID' and tval is not None:
                    if tval in seen_ids_in_file:
                        row_errs['ID'] = f'Duplicate ID {tval} (also on row {seen_ids_in_file[tval] + 1}).'
                    else:
                        seen_ids_in_file[tval] = r_idx
                        if mode == 'add' and tval in existing_ids:
                            row_errs['ID'] = f'ID {tval} already exists in DB (clear ID in Add mode or use Swap Matching).'
                elif cspec['col_type'] == 'fk' and tval is not None:
                    fk_model = _FK_HEADER_MAP[h][1]
                    if h == 'Parent_ID' and table_key == 'comments':
                        if tval not in fk_id_sets[fk_model] and tval not in batch_ids:
                            row_errs[h] = f'Parent comment ID {tval} does not exist.'
                    elif tval not in fk_id_sets.get(fk_model, set()):
                        row_errs[h] = f'Referenced record ID {tval} does not exist in {cspec["fk_key"]}.'

        # Student-specific business rule: Students require Departments
        if table_key == 'students':
            is_stu = parsed_row.get('Is_Student')
            if is_stu is None:
                is_stu = True
            if is_stu:
                if not (rdict.get('Department_EN') or '').strip():
                    row_errs.setdefault('Department_EN', 'Department_EN is required when Is_Student is True.')
                if not (rdict.get('Department_KU') or '').strip():
                    row_errs.setdefault('Department_KU', 'Department_KU is required when Is_Student is True.')

        # Check within-file and existing-DB unique key collisions
        for uk_tuple in _UNIQUE_KEYS.get(table_key, []):
            vals_key = []
            missing_uk = False
            for h in uk_tuple:
                v = (rdict.get(h) or '').strip()
                if not v:
                    missing_uk = True
                    break
                vals_key.append(v.lower() if h in ('Email', 'Slug', 'Template_Key', 'Student_Code', 'Guest_Code') else v)
            if not missing_uk:
                k_sig = tuple(vals_key)
                seen_map = seen_uk_in_file[tuple(uk_tuple)]
                if k_sig in seen_map:
                    row_errs.setdefault(uk_tuple[0], f"Duplicate {'+'.join(uk_tuple)} in file (row {seen_map[k_sig] + 1}).")
                else:
                    seen_map[k_sig] = r_idx

                if mode == 'add':
                    model = TABLES_BY_KEY[table_key]['model']
                    clauses = []
                    valid_clause = True
                    for h, kv in zip(uk_tuple, k_sig):
                        attr = header_to_attr(table_key, h)
                        col = getattr(model, attr)
                        if h in ('Email', 'Slug', 'Template_Key', 'Student_Code', 'Guest_Code'):
                            clauses.append(sa.func.lower(col) == kv)
                        elif attr.endswith('_id'):
                            try:
                                clauses.append(col == int(kv))
                            except ValueError:
                                valid_clause = False
                                break
                        else:
                            clauses.append(col == kv)
                    if valid_clause and clauses and model.query.filter(*clauses).first():
                        row_errs.setdefault(uk_tuple[0], f"Already exists in DB ({'+'.join(uk_tuple)}). Use Swap mode to update.")

        # Admin self-protection in Users Upsert/Replace
        if table_key == 'users' and matched_obj and current_admin_id and matched_obj.id == current_admin_id:
            if parsed_row.get('Is_Admin') is False:
                row_errs['Is_Admin'] = 'Cannot remove Admin privileges from the currently signed-in Administrator.'

        if row_errs:
            cell_errors[str(r_idx)] = row_errs

        coerced_rows.append(parsed_row)

        if mode == 'add':
            add_count += 1
        elif mode == 'upsert':
            if matched_obj:
                changed_fields = []
                for cspec in spec['columns']:
                    h = cspec['name']
                    if h == 'ID':
                        continue
                    old_raw = export_col_fns[h](matched_obj)
                    old_str = '' if old_raw is None else str(old_raw)
                    new_str = rdict.get(h, '')
                    if table_key == 'users' and h == 'Password_Hash' and parsed_row.get(h) == '__KEEP__':
                        continue
                    if old_str != new_str:
                        changed_fields.append({'column': h, 'old': old_str[:90], 'new': new_str[:90]})
                if changed_fields:
                    update_count += 1
                    swap_diffs.append({'row_index': r_idx, 'record_id': matched_obj.id, 'changes': changed_fields[:12]})
                else:
                    unchanged_count += 1
            else:
                add_count += 1
        else:
            add_count += 1

    # Self-admin check for Full Table Swap on `users`
    if table_key == 'users' and mode == 'replace' and current_admin_id and norm_rows:
        me = db.session.get(User, current_admin_id)
        if me:
            kept_me = any(
                (r.get('ID') == str(me.id)) or ((r.get('Email') or '').lower() == (me.email or '').lower())
                for r in norm_rows
            )
            if not kept_me:
                global_errors.append(
                    f'Full Table Swap on Users must include your active Admin account ({me.email}) so you are not locked out.'
                )

    replace_delete_count = len(existing_ids) if mode == 'replace' else 0
    if mode == 'replace' and len(existing_ids) > 0:
        global_warnings.append(
            f'Full Table Swap will replace all {len(existing_ids)} existing row(s) in {spec["filename"]} (blocked automatically if child tables link to them).'
        )

    total_cell_errs = sum(len(v) for v in cell_errors.values())
    ok = (len(global_errors) == 0 and total_cell_errs == 0 and len(norm_rows) > 0)
    if not norm_rows and not global_errors:
        global_errors.append('At least 1 valid data row is required to import.')

    return {
        'ok': ok,
        'table_key': table_key,
        'mode': mode,
        'global_errors': global_errors,
        'global_warnings': global_warnings,
        'rows': norm_rows,
        'cell_errors': cell_errors,
        'diff': {
            'total_rows': len(norm_rows),
            'to_add': add_count,
            'to_update': update_count,
            'unchanged': unchanged_count,
            'to_delete': replace_delete_count,
            'error_rows': len(cell_errors),
            'error_count': total_cell_errs,
            'swap_diffs': swap_diffs[:40],
        },
        '_parsed_rows': coerced_rows,
    }


def _apply_parsed_fields(model_obj, table_key, spec, parsed_row, raw_row, is_insert=True):
    """Apply validated coerced fields cleanly onto a SQLAlchemy model instance."""
    for cspec in spec['columns']:
        h = cspec['name']
        attr = cspec['attr']
        if h == 'ID':
            if is_insert and parsed_row.get('ID'):
                setattr(model_obj, attr, parsed_row['ID'])
            continue

        val = parsed_row.get(h)
        if table_key == 'users' and h == 'Password_Hash':
            if val == '__KEEP__':
                continue
            if val and not str(val).startswith(('$2b$', '$2a$', '$2y$')):
                val = bcrypt.generate_password_hash(str(val)).decode('utf-8')
            setattr(model_obj, attr, val)
            continue

        if h in _TIMESTAMP_HEADERS and val is None:
            if is_insert:
                col = TABLES_BY_KEY[table_key]['model'].__table__.columns.get(attr)
                if col is not None and not col.nullable and getattr(model_obj, attr, None) is None:
                    setattr(model_obj, attr, datetime.utcnow())
            else:
                setattr(model_obj, attr, None)
            continue

        if table_key == 'students' and h in ('Department_EN', 'Department_KU') and val is None:
            val = ''
        if table_key == 'students' and h == 'Student_Code' and val:
            val = str(val).strip().upper()
        if table_key == 'users' and h == 'Admin_Email_Notif_Types' and val is None:
            val = '__DEFAULT__'

        col = TABLES_BY_KEY[table_key]['model'].__table__.columns.get(attr)
        if is_insert and val is None and col is not None:
            if col.default is not None or col.server_default is not None:
                continue
            if not col.nullable and isinstance(col.type, (sa.String, sa.Text)):
                val = ''
        elif val is None and col is not None and not col.nullable and isinstance(col.type, (sa.String, sa.Text)):
            val = ''
        setattr(model_obj, attr, val)

    # Ensure sensible defaults on insert for columns omitted from CSV (e.g., EmailSettings backup meta)
    if is_insert and table_key == 'students' and not getattr(model_obj, 'student_code', None):
        model_obj.student_code = generate_student_code(8)


def _send_pre_import_backup_email(admin_user, table_key, zip_name, zip_bytes):
    """Save pre-import 41-CSV ZIP on disk and email it to the Admin via emergency dispatch."""
    backup_dir = os.path.join(current_app.instance_path, 'auto_backups')
    os.makedirs(backup_dir, exist_ok=True)
    ts = datetime.utcnow().strftime('%Y%m%d_%H%M%S')
    pre_name = f"pre_selective_import_{table_key}_{ts}.zip"
    pre_path = os.path.join(backup_dir, pre_name)
    with open(pre_path, 'wb') as f:
        f.write(zip_bytes)

    from app.email_service import get_email_settings, send_templated_email, validate_real_email
    es = get_email_settings()
    recipients = []
    if admin_user and getattr(admin_user, 'email', None):
        ok_a, clean_a, _ = validate_real_email(admin_user.email, check_mx=False)
        if ok_a:
            recipients.append(clean_a)
    if es and getattr(es, 'auto_backup_email', None):
        ok_b, clean_b, _ = validate_real_email(es.auto_backup_email, check_mx=False)
        if ok_b and clean_b not in recipients:
            recipients.append(clean_b)

    emailed_to = []
    size_kb = max(1, round(len(zip_bytes) / 1024))
    backup_time_str = datetime.utcnow().strftime('%Y-%m-%d %H:%M UTC')
    for addr in recipients:
        ok_send, _err = send_templated_email(
            'scheduled_backup_email',
            addr,
            context={
                'backup_time': backup_time_str,
                'filename': f"{pre_name} (Pre-Selective Import Safety Backup for {table_key})",
                'size_kb': size_kb,
                'rows_summary': f"Pre-Import Safety Backup before modifying '{table_key}' ({pre_name})",
            },
            attachments=[{'filename': pre_name, 'content_bytes': zip_bytes, 'mime_type': 'application/zip'}],
            category='essential',
            emergency=True,
            respect_queue_policy=False,
        )
        if ok_send:
            emailed_to.append(addr)

    return pre_path, pre_name, emailed_to


def commit_selective_import(table_key, mode, rows_list, current_admin_user):
    """
    Re-validate strictly, save + email full 41-CSV backup to Admin BEFORE mutating,
    execute Add / Swap Matching / Full Table Swap atomically, and write AdminAuditLog.
    """
    check = validate_and_diff_import(
        table_key,
        mode,
        uploaded_headers=None,
        rows_list=rows_list,
        current_admin_id=getattr(current_admin_user, 'id', None),
    )
    if not check['ok']:
        return {'ok': False, 'validation': check, 'message': 'Fix all highlighted validation errors before committing.'}, 400

    spec = IMPORT_SPECS_BY_KEY[table_key]
    model = TABLES_BY_KEY[table_key]['model']
    norm_rows = check['rows']
    parsed_rows = check['_parsed_rows']

    # 1. Pre-import full 40-CSV snapshot saved & emailed BEFORE mutating DB
    from app.routes.analytics import build_full_backup_zip_bytes
    zip_bytes, orig_zip_name = build_full_backup_zip_bytes()
    pre_path, pre_name, emailed_to = _send_pre_import_backup_email(
        current_admin_user, table_key, orig_zip_name, zip_bytes
    )

    added = 0
    updated = 0
    deleted = 0
    try:
        affected_objs = []
        if mode == 'replace':
            if table_key == 'comments':
                db.session.query(PageComment).update({PageComment.parent_id: None}, synchronize_session=False)
            elif table_key == 'departments':
                db.session.query(User).update({User.department_id: None}, synchronize_session=False)
                db.session.query(Subject).update({Subject.department_id: None}, synchronize_session=False)
                db.session.query(Student).update({Student.department_id: None}, synchronize_session=False)
                db.session.query(TeacherRequest).update({TeacherRequest.department_id: None}, synchronize_session=False)
            deleted = db.session.query(model).delete(synchronize_session=False)
            db.session.flush()
            for parsed, raw in zip(parsed_rows, norm_rows):
                obj = model()
                _apply_parsed_fields(obj, table_key, spec, parsed, raw, is_insert=True)
                db.session.add(obj)
                affected_objs.append(obj)
                added += 1
        elif mode == 'upsert':
            for parsed, raw in zip(parsed_rows, norm_rows):
                existing = _find_existing_for_upsert(spec, raw)
                if existing:
                    _apply_parsed_fields(existing, table_key, spec, parsed, raw, is_insert=False)
                    affected_objs.append(existing)
                    updated += 1
                else:
                    obj = model()
                    _apply_parsed_fields(obj, table_key, spec, parsed, raw, is_insert=True)
                    db.session.add(obj)
                    affected_objs.append(obj)
                    added += 1
        else:  # 'add'
            for parsed, raw in zip(parsed_rows, norm_rows):
                obj = model()
                _apply_parsed_fields(obj, table_key, spec, parsed, raw, is_insert=True)
                db.session.add(obj)
                affected_objs.append(obj)
                added += 1

        db.session.flush()

        if table_key == 'departments':
            for dept_obj in affected_objs:
                cascade_department_rename(dept_obj)
        elif table_key == 'students':
            for st_obj in affected_objs:
                if getattr(st_obj, 'department_id', None):
                    dept_obj = Department.query.get(st_obj.department_id)
                    if dept_obj:
                        st_obj.department_en = dept_obj.name_en
                        st_obj.department_ku = dept_obj.name_ku or ''
                        sync_student_to_department_teachers(st_obj, dept_obj.id, actor_user=current_admin_user)
        elif table_key == 'users':
            for usr_obj in affected_objs:
                if not getattr(usr_obj, 'is_admin', False) and getattr(usr_obj, 'department_id', None):
                    sync_teacher_to_department_students(usr_obj, usr_obj.department_id)

        db.session.flush()
        log_admin_audit(
            'selective_csv_imported',
            target_type='import',
            summary=(
                f"Selective CSV import [{spec['filename']}] mode={mode}: "
                f"+{added} added, ~{updated} swapped, -{deleted} replaced; "
                f"safety_backup={pre_name}; emailed={','.join(emailed_to) or 'none'}"
            ),
            details={
                'table_key': table_key,
                'mode': mode,
                'added': added,
                'updated': updated,
                'deleted': deleted,
                'pre_backup': pre_name,
                'emailed_to': emailed_to,
            },
        )
        db.session.commit()
    except IntegrityError as ie:
        db.session.rollback()
        return {
            'ok': False,
            'message': f'Database foreign-key/uniqueness conflict (no rows changed; pre-import backup saved as {pre_name}): {ie.orig}',
        }, 400
    except Exception as exc:
        db.session.rollback()
        return {
            'ok': False,
            'message': f'Import failed (rolled back cleanly; pre-import backup saved as {pre_name}): {exc}',
        }, 400

    return {
        'ok': True,
        'table_key': table_key,
        'filename': spec['filename'],
        'mode': mode,
        'added': added,
        'updated': updated,
        'deleted': deleted,
        'pre_backup_file': pre_name,
        'emailed_to': emailed_to,
        'message': f'Imported {spec["filename"]} cleanly (+{added} added, ~{updated} updated, -{deleted} replaced). Pre-import backup emailed to {", ".join(emailed_to) or "disk"}.',
    }, 200
