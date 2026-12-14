"""
Admin-Only Ultra-Detailed Selective CSV Export Engine (v0.9.15).
Supports all 39 canonical backup tables, deep typed filters, arbitrary per-column
condition builders, column selection, custom sorting, live preview, and CSV/ZIP export.
"""
import csv
import io
import zipfile
from datetime import datetime, timedelta

from flask_babel import get_locale

from app.models import (
    AdminAuditLog,
    AdminNotification,
    AutomationRule,
    CommentGuest,
    Department,
    EmailLog,
    EmailQueueJob,
    EmailSenderAccount,
    EmailSettings,
    EmailTemplate,
    ErrorReport,
    ExamAttemptAnswer,
    ExamGuest,
    ExamResult,
    FaqItem,
    FooterContactItem,
    GuestAccount,
    LectureProgress,
    Page,
    PageComment,
    PortalNotification,
    PrivateExam,
    PrivateExamQuestion,
    PrivateExamStudent,
    PrivateQuestion,
    Question,
    Resource,
    SecurityLog,
    SiteInfo,
    Student,
    StudentTeacher,
    Subject,
    SubjectBookmark,
    SubjectTeacher,
    SystemCommand,
    TeacherNotification,
    TeacherRequest,
    Tool,
    User,
    UserFeedback,
    WeakTopicMastery,
)


def _dt_str(val):
    return val.isoformat(sep=' ') if val else ''


def _d_str(val):
    return val.isoformat() if val else ''


def _g(attr, default=''):
    return lambda o: getattr(o, attr, default) if getattr(o, attr, None) is not None else default


def _b(attr, default=False):
    return lambda o: bool(getattr(o, attr, default))


def _id_or_empty(attr):
    return lambda o: getattr(o, attr) if getattr(o, attr, None) else ''


def _dt_col(attr):
    return lambda o: _dt_str(getattr(o, attr, None))


def _d_col(attr):
    return lambda o: _d_str(getattr(o, attr, None))


EXPORT_CATEGORIES = [
    {'key': 'people', 'label_en': 'Users & Applications', 'label_ku': 'بەکارهێنەر و داواکارییەکان'},
    {'key': 'students', 'label_en': 'Students & Guests', 'label_ku': 'قوتابیان و میوانان'},
    {'key': 'curriculum', 'label_en': 'Subjects, Lectures & Questions', 'label_ku': 'بابەت، وانە و پرسیارەکان'},
    {'key': 'assessments', 'label_en': 'Exam Results & Learning Progress', 'label_ku': 'ئەنجامی تاقیکردنەوە و پێشکەوتن'},
    {'key': 'community', 'label_en': 'Comments, Feedback & Notifications', 'label_ku': 'لێدوان، فیدباک و ئاگادارکردنەوەکان'},
    {'key': 'emails', 'label_en': 'Emails, Queue & Automation', 'label_ku': 'ئیمەیڵ، ڕیز و یاسا خۆکارەکان'},
    {'key': 'system', 'label_en': 'Security, Audit, Errors & CMS', 'label_ku': 'ئاسایش، وردبینی، هەڵە و CMS'},
]


def _flt_bool_attr(attr, val):
    want = str(val).strip().lower() in ('true', '1', 'yes')
    return lambda obj: bool(getattr(obj, attr, False)) is want


def _flt_eq_attr(attr, val, lower=True):
    target = str(val).strip().lower() if lower else str(val).strip()
    return lambda obj: (
        (str(getattr(obj, attr, '') or '').strip().lower() == target)
        if lower else (str(getattr(obj, attr, '') or '').strip() == target)
    )


def _flt_id_attr(attr, val):
    try:
        tid = int(val)
    except (ValueError, TypeError):
        return lambda obj: True
    return lambda obj: getattr(obj, attr, None) == tid


def _flt_contains_attr(attr, val):
    needle = str(val or '').strip().lower()
    return lambda obj: needle in str(getattr(obj, attr, '') or '').lower()


def _flt_num_min(attr, val):
    try:
        thr = float(val)
    except (ValueError, TypeError):
        return lambda obj: True
    def _fn(obj):
        raw = getattr(obj, attr, None)
        if raw is None:
            return False
        try:
            return float(raw) >= thr
        except (ValueError, TypeError):
            return False
    return _fn


def _flt_num_max(attr, val):
    try:
        thr = float(val)
    except (ValueError, TypeError):
        return lambda obj: True
    def _fn(obj):
        raw = getattr(obj, attr, None)
        if raw is None:
            return False
        try:
            return float(raw) <= thr
        except (ValueError, TypeError):
            return False
    return _fn


SELECTIVE_EXPORT_TABLES = [
    # 1. Users
    {
        'key': 'users',
        'filename': '1_users.csv',
        'category': 'people',
        'label_en': 'Users (Admins & Teachers)',
        'label_ku': 'بەکارهێنەران (بەڕێوەبەر و مامۆستا)',
        'model': User,
        'date_attr': 'birth_date',
        'search_attrs': ('username', 'username_kurdish', 'email', 'bio', 'bio_ku'),
        'columns': [
            ('ID', _g('id')),
            ('Name', _g('username')),
            ('Name_KU', _g('username_kurdish')),
            ('Email', _g('email')),
            ('Email_Verified', _b('email_verified')),
            ('Password_Hash', _g('password_hash')),
            ('Gender', _g('gender')),
            ('Birth_Date', _d_col('birth_date')),
            ('Bio', _g('bio')),
            ('Bio_KU', _g('bio_ku')),
            ('Is_Admin', _b('is_admin')),
            ('Show_Name_On_Subject', _b('show_name_on_subject')),
            ('Preferred_Lang', lambda u: u.preferred_lang or 'en'),
            ('Email_Notifications_Enabled', _b('email_notifications_enabled')),
            ('Admin_Email_Notif_Types', lambda u: '__DEFAULT__' if u.admin_email_notif_types is None else ('__EMPTY__' if u.admin_email_notif_types == '' else u.admin_email_notif_types)),
            ('Email_Digest_Mode', lambda u: u.email_digest_mode or 'instant'),
            ('Accept_Student_Messages', _b('accept_student_messages', True)),
            ('Profile_Public', _b('profile_public', True)),
            ('Profile_Show_Name', _b('profile_show_name', True)),
            ('Profile_Show_Bio', _b('profile_show_bio', True)),
            ('Profile_Show_Age', _b('profile_show_age', True)),
            ('Profile_Show_Gender', _b('profile_show_gender', True)),
            ('Department_ID', _id_or_empty('department_id')),
        ],
        'filter_specs': [
            {'key': 'department_id', 'label_en': 'Department', 'label_ku': 'بەش', 'type': 'select_dynamic',
             'dynamic_key': 'department', 'predicate': lambda val: _flt_id_attr('department_id', val)},
            {'key': 'role', 'label_en': 'Role', 'label_ku': 'ڕۆڵ', 'type': 'select',
             'options': [('admin', 'Admins Only / تەنها بەڕێوەبەر'), ('teacher', 'Teachers Only / تەنها مامۆستا')],
             'predicate': lambda val: (lambda u: bool(u.is_admin) is (val == 'admin'))},
            {'key': 'gender', 'label_en': 'Gender', 'label_ku': 'ڕەگەز', 'type': 'select',
             'options': [('male', 'Male'), ('female', 'Female')],
             'predicate': lambda val: _flt_eq_attr('gender', val)},
            {'key': 'preferred_lang', 'label_en': 'Language', 'label_ku': 'زمان', 'type': 'select',
             'options': [('en', 'English (en)'), ('ku', 'Kurdish (ku)')],
             'predicate': lambda val: _flt_eq_attr('preferred_lang', val)},
            {'key': 'email_verified', 'label_en': 'Email Verified', 'label_ku': 'ئیمەیڵ دڵنیاکراو', 'type': 'bool',
             'predicate': lambda val: _flt_bool_attr('email_verified', val)},
            {'key': 'email_notifications_enabled', 'label_en': 'Email Notifications On', 'label_ku': 'ئاگادارکردنەوەی ئیمەیڵ', 'type': 'bool',
             'predicate': lambda val: _flt_bool_attr('email_notifications_enabled', val)},
            {'key': 'profile_public', 'label_en': 'Public Profile', 'label_ku': 'پرۆفایلی گشتی', 'type': 'bool',
             'predicate': lambda val: _flt_bool_attr('profile_public', val)},
            {'key': 'missing_ku', 'label_en': 'Missing Kurdish Name or Bio', 'label_ku': 'بێ ناو یان بایۆی کوردی', 'type': 'select',
             'options': [('yes', 'Missing KU Only'), ('no', 'Has KU Only')],
             'predicate': lambda val: (lambda u: (not (u.username_kurdish or '').strip() or not (u.bio_ku or '').strip()) if val == 'yes' else bool((u.username_kurdish or '').strip() and (u.bio_ku or '').strip()))},
        ],
    },
    # 2. Subjects
    {
        'key': 'subjects',
        'filename': '2_subjects.csv',
        'category': 'curriculum',
        'label_en': 'Subjects (Courses)',
        'label_ku': 'بابەتەکان',
        'model': Subject,
        'date_attr': None,
        'search_attrs': ('name', 'name_kurdish', 'slug', 'description', 'description_kurdish'),
        'columns': [
            ('ID', _g('id')),
            ('Name', _g('name')),
            ('Name_KU', _g('name_kurdish')),
            ('Slug', _g('slug')),
            ('Description', _g('description')),
            ('Description_KU', _g('description_kurdish')),
            ('Teacher_ID', _g('teacher_id')),
            ('Department_ID', _id_or_empty('department_id')),
            ('Is_Public', _b('is_public')),
            ('Exam_Student_Only', _b('exam_student_only')),
            ('Exam_Shuffle_Questions', _b('exam_shuffle_questions')),
            ('Exam_Shuffle_Options', _b('exam_shuffle_options')),
            ('Exam_Question_Limit', _id_or_empty('exam_question_limit')),
        ],
        'filter_specs': [
            {'key': 'teacher_id', 'label_en': 'Owner Teacher', 'label_ku': 'مامۆستای خاوەن', 'type': 'teacher',
             'predicate': lambda val: _flt_id_attr('teacher_id', val)},
            {'key': 'department_id', 'label_en': 'Department', 'label_ku': 'بەش', 'type': 'select_dynamic',
             'dynamic_key': 'department', 'predicate': lambda val: _flt_id_attr('department_id', val)},
            {'key': 'is_public', 'label_en': 'Public Visibility', 'label_ku': 'بینینی گشتی', 'type': 'bool',
             'predicate': lambda val: _flt_bool_attr('is_public', val)},
            {'key': 'exam_student_only', 'label_en': 'Student-Only Exam', 'label_ku': 'تاقیکردنەوەی تایبەت بە قوتابی', 'type': 'bool',
             'predicate': lambda val: _flt_bool_attr('exam_student_only', val)},
            {'key': 'missing_ku', 'label_en': 'Translation Status', 'label_ku': 'دۆخی وەرگێڕانی کوردی', 'type': 'select',
             'options': [('yes', 'Missing KU Only'), ('no', 'Has Full KU')],
             'predicate': lambda val: (lambda s: (not (s.name_kurdish or '').strip() or not (s.description_kurdish or '').strip()) if val == 'yes' else bool((s.name_kurdish or '').strip() and (s.description_kurdish or '').strip()))},
        ],
    },
    # 3. SubjectTeachers
    {
        'key': 'subject_teachers',
        'filename': '3_subject_teachers.csv',
        'category': 'curriculum',
        'label_en': 'Subject Co-Teachers',
        'label_ku': 'مامۆستایانی بابەت',
        'model': SubjectTeacher,
        'date_attr': 'added_at',
        'search_attrs': (),
        'columns': [
            ('ID', _g('id')),
            ('Subject_ID', _g('subject_id')),
            ('Teacher_ID', _g('teacher_id')),
            ('Is_Primary', _b('is_primary')),
            ('Show_Name', _b('show_name')),
            ('Added_At', _dt_col('added_at')),
        ],
        'filter_specs': [
            {'key': 'subject_id', 'label_en': 'Subject', 'label_ku': 'بابەت', 'type': 'subject',
             'predicate': lambda val: _flt_id_attr('subject_id', val)},
            {'key': 'teacher_id', 'label_en': 'Teacher', 'label_ku': 'مامۆستا', 'type': 'teacher',
             'predicate': lambda val: _flt_id_attr('teacher_id', val)},
            {'key': 'is_primary', 'label_en': 'Primary Owner', 'label_ku': 'خاوەنی سەرەکی', 'type': 'bool',
             'predicate': lambda val: _flt_bool_attr('is_primary', val)},
        ],
    },
    # 4. Pages (Lectures)
    {
        'key': 'pages',
        'filename': '4_pages.csv',
        'category': 'curriculum',
        'label_en': 'Lectures (Pages)',
        'label_ku': 'وانەکان (پەڕەکان)',
        'model': Page,
        'date_attr': None,
        'search_attrs': ('title', 'title_kurdish', 'content_body', 'content_body_kurdish'),
        'columns': [
            ('ID', _g('id')),
            ('Subject_ID', _g('subject_id')),
            ('Title', _g('title')),
            ('Title_KU', _g('title_kurdish')),
            ('Content_EN', _g('content_body')),
            ('Content_KU', _g('content_body_kurdish')),
            ('Quiz_Student_Only', _b('quiz_student_only')),
            ('Quiz_Shuffle_Questions', _b('quiz_shuffle_questions')),
            ('Quiz_Shuffle_Options', _b('quiz_shuffle_options')),
            ('Quiz_Question_Limit', _id_or_empty('quiz_question_limit')),
            ('Last_Edited_By_Admin', _b('last_edited_by_admin')),
        ],
        'filter_specs': [
            {'key': 'subject_id', 'label_en': 'Subject', 'label_ku': 'بابەت', 'type': 'subject',
             'predicate': lambda val: _flt_id_attr('subject_id', val)},
            {'key': 'quiz_student_only', 'label_en': 'Student-Only Quiz', 'label_ku': 'کویزی تایبەت بە قوتابی', 'type': 'bool',
             'predicate': lambda val: _flt_bool_attr('quiz_student_only', val)},
            {'key': 'missing_ku', 'label_en': 'Translation Status', 'label_ku': 'دۆخی وەرگێڕان', 'type': 'select',
             'options': [('yes', 'Missing KU Title/Content'), ('no', 'Has Full KU')],
             'predicate': lambda val: (lambda p: (not (p.title_kurdish or '').strip() or not (p.content_body_kurdish or '').strip()) if val == 'yes' else bool((p.title_kurdish or '').strip() and (p.content_body_kurdish or '').strip()))},
        ],
    },
    # 5. Resources
    {
        'key': 'resources',
        'filename': '5_resources.csv',
        'category': 'curriculum',
        'label_en': 'Lecture Resources',
        'label_ku': 'سەرچاوەکانی وانە',
        'model': Resource,
        'date_attr': None,
        'search_attrs': ('title', 'title_kurdish', 'link'),
        'columns': [
            ('ID', _g('id')),
            ('Page_ID', _g('page_id')),
            ('Title', _g('title')),
            ('Title_KU', _g('title_kurdish')),
            ('Link', _g('link')),
        ],
        'filter_specs': [
            {'key': 'page_id', 'label_en': 'Lecture', 'label_ku': 'وانە', 'type': 'page',
             'predicate': lambda val: _flt_id_attr('page_id', val)},
        ],
    },
    # 6. Questions
    {
        'key': 'questions',
        'filename': '6_questions.csv',
        'category': 'curriculum',
        'label_en': 'Public Question Bank',
        'label_ku': 'بانکی پرسیارە گشتییەکان',
        'model': Question,
        'date_attr': None,
        'search_attrs': ('question_text', 'question_text_kurdish', 'option_a', 'option_b', 'option_c', 'option_d', 'explanation_en', 'explanation_ku'),
        'columns': [
            ('ID', _g('id')),
            ('Subject_ID', _g('subject_id')),
            ('Page_ID', _id_or_empty('page_id')),
            ('Question_Text', _g('question_text')),
            ('Question_Text_KU', _g('question_text_kurdish')),
            ('Option_A', _g('option_a')),
            ('Option_B', _g('option_b')),
            ('Option_C', _g('option_c')),
            ('Option_D', _g('option_d')),
            ('Option_A_KU', _g('option_a_kurdish')),
            ('Option_B_KU', _g('option_b_kurdish')),
            ('Option_C_KU', _g('option_c_kurdish')),
            ('Option_D_KU', _g('option_d_kurdish')),
            ('Correct', _g('correct_answer')),
            ('Is_Kurdish', _b('is_kurdish')),
            ('Lock_Options', _b('lock_options')),
            ('Explanation_EN', _g('explanation_en')),
            ('Explanation_KU', _g('explanation_ku')),
        ],
        'filter_specs': [
            {'key': 'subject_id', 'label_en': 'Subject', 'label_ku': 'بابەت', 'type': 'subject',
             'predicate': lambda val: _flt_id_attr('subject_id', val)},
            {'key': 'page_id', 'label_en': 'Lecture (Optional)', 'label_ku': 'وانە', 'type': 'page',
             'predicate': lambda val: _flt_id_attr('page_id', val)},
            {'key': 'correct_answer', 'label_en': 'Correct Option', 'label_ku': 'وەڵامی ڕاست', 'type': 'select',
             'options': [('A', 'A'), ('B', 'B'), ('C', 'C'), ('D', 'D')],
             'predicate': lambda val: _flt_eq_attr('correct_answer', val)},
            {'key': 'lock_options', 'label_en': 'Lock Option Order', 'label_ku': 'قفلکردنی ڕیزبەندی بژاردەکان', 'type': 'bool',
             'predicate': lambda val: _flt_bool_attr('lock_options', val)},
            {'key': 'missing_ku', 'label_en': 'Missing Kurdish Text', 'label_ku': 'پێویستی بە وەرگێڕانی کوردی', 'type': 'bool',
             'predicate': lambda val: (lambda q: (not (q.question_text_kurdish or '').strip()) if str(val).lower() == 'true' else bool((q.question_text_kurdish or '').strip()))},
            {'key': 'has_explanation', 'label_en': 'Has Study Explanation', 'label_ku': 'ڕوونکردنەوەی تێدایە', 'type': 'bool',
             'predicate': lambda val: (lambda q: bool((q.explanation_en or '').strip() or (q.explanation_ku or '').strip()) if str(val).lower() == 'true' else (not (q.explanation_en or '').strip() and not (q.explanation_ku or '').strip()))},
        ],
    },
    # 7. ExamResults
    {
        'key': 'exam_results',
        'filename': '7_results.csv',
        'category': 'assessments',
        'label_en': 'Exam & Quiz Results',
        'label_ku': 'ئەنجامی تاقیکردنەوە و کویزەکان',
        'model': ExamResult,
        'date_attr': 'date_submitted',
        'search_attrs': ('taker_name', 'taker_email', 'taker_gender'),
        'columns': [
            ('ID', _g('id')),
            ('Subject_ID', _g('subject_id')),
            ('Page_ID', _id_or_empty('page_id')),
            ('Private_Exam_ID', _id_or_empty('private_exam_id')),
            ('Student_Record_ID', _id_or_empty('student_record_id')),
            ('Guest_Account_ID', _id_or_empty('guest_account_id')),
            ('Exam_Guest_ID', _id_or_empty('exam_guest_id')),
            ('Score', _g('score')),
            ('Correct_Count', lambda r: r.correct_count if r.correct_count is not None else ''),
            ('Total_Questions', lambda r: r.total_questions if r.total_questions is not None else ''),
            ('Taker_Name', _g('taker_name')),
            ('Taker_Email', _g('taker_email')),
            ('Taker_Birth_Date', _d_col('taker_birth_date')),
            ('Taker_Gender', _g('taker_gender')),
            ('Date_Submitted', _dt_col('date_submitted')),
        ],
        'filter_specs': [
            {'key': 'subject_id', 'label_en': 'Subject', 'label_ku': 'بابەت', 'type': 'subject',
             'predicate': lambda val: _flt_id_attr('subject_id', val)},
            {'key': 'page_id', 'label_en': 'Lecture Quiz', 'label_ku': 'کویزی وانە', 'type': 'page',
             'predicate': lambda val: _flt_id_attr('page_id', val)},
            {'key': 'private_exam_id', 'label_en': 'Hidden Exam', 'label_ku': 'تاقیکردنەوەی شاراوە', 'type': 'private_exam',
             'predicate': lambda val: _flt_id_attr('private_exam_id', val)},
            {'key': 'exam_type', 'label_en': 'Assessment Type', 'label_ku': 'جۆری هەڵسەنگاندن', 'type': 'select',
             'options': [('subject', 'Subject Exam'), ('quiz', 'Lecture Quiz'), ('private', 'Hidden/Private Exam')],
             'predicate': lambda val: (lambda r: (
                 (r.private_exam_id is not None) if val == 'private'
                 else (r.page_id is not None and r.private_exam_id is None) if val == 'quiz'
                 else (r.page_id is None and r.private_exam_id is None)
             ))},
            {'key': 'student_record_id', 'label_en': 'Student / Guest Account', 'label_ku': 'هەژماری قوتابی / میوان', 'type': 'student',
             'predicate': lambda val: _flt_id_attr('student_record_id', val)},
            {'key': 'taker_type', 'label_en': 'Taker Role', 'label_ku': 'جۆری تاقیکەرەوە', 'type': 'select',
             'options': [('student', 'Official Students'), ('guest', 'Guests Only')],
             'predicate': lambda val: (lambda r: (
                 bool(r.student_record and r.student_record.is_student) if val == 'student'
                 else (not (r.student_record and r.student_record.is_student))
             ))},
            {'key': 'min_score', 'label_en': 'Min Score (%)', 'label_ku': 'کەمترین نمرە', 'type': 'number',
             'predicate': lambda val: _flt_num_min('score', val)},
            {'key': 'max_score', 'label_en': 'Max Score (%)', 'label_ku': 'بەرزترین نمرە', 'type': 'number',
             'predicate': lambda val: _flt_num_max('score', val)},
            {'key': 'pass_fail', 'label_en': 'Pass / Fail Status', 'label_ku': 'دەرچوون / کەوتن', 'type': 'select',
             'options': [('pass', 'Passed (>= 50%)'), ('fail', 'Failed (< 50%)')],
             'predicate': lambda val: (lambda r: (r.score or 0) >= 50 if val == 'pass' else (r.score or 0) < 50)},
            {'key': 'taker_gender', 'label_en': 'Gender', 'label_ku': 'ڕەگەز', 'type': 'select',
             'options': [('male', 'Male'), ('female', 'Female')],
             'predicate': lambda val: _flt_eq_attr('taker_gender', val)},
        ],
    },
    # 8. Students & Unified Guests
    {
        'key': 'students',
        'filename': '8_students.csv',
        'category': 'students',
        'label_en': 'Students & Unified Guests',
        'label_ku': 'قوتابیان و میوانە تۆمارکراوەکان',
        'model': Student,
        'date_attr': 'created_at',
        'search_attrs': ('name_en', 'name_ku', 'email', 'department_en', 'department_ku', 'student_code', 'portal_code', 'bio_en', 'bio_ku'),
        'columns': [
            ('ID', _g('id')),
            ('Name_EN', _g('name_en')),
            ('Name_KU', _g('name_ku')),
            ('Email', _g('email')),
            ('Email_Verified', _b('email_verified')),
            ('Email_Notifications_Enabled', _b('email_notifications_enabled')),
            ('Preferred_Lang', lambda s: s.preferred_lang or 'en'),
            ('Portal_Code', _g('portal_code')),
            ('Birth_Date', _d_col('birth_date')),
            ('Gender', _g('gender')),
            ('Department_ID', _id_or_empty('department_id')),
            ('Department_EN', _g('department_en')),
            ('Department_KU', _g('department_ku')),
            ('Is_Student', _b('is_student', True)),
            ('Bio_EN', _g('bio_en')),
            ('Bio_KU', _g('bio_ku')),
            ('Student_Code', _g('student_code')),
            ('Linked_Guest_Account_ID', _id_or_empty('linked_guest_account_id')),
            ('Created_By_ID', _id_or_empty('created_by_id')),
            ('Created_At', _dt_col('created_at')),
        ],
        'filter_specs': [
            {'key': 'department_id', 'label_en': 'Official Department', 'label_ku': 'بەشی فەرمی', 'type': 'select_dynamic',
             'dynamic_key': 'department', 'predicate': lambda val: _flt_id_attr('department_id', val)},
            {'key': 'account_kind', 'label_en': 'Account Type', 'label_ku': 'جۆری هەژمار', 'type': 'select',
             'options': [('student', 'Official Students Only'), ('guest', 'Guests Only')],
             'predicate': lambda val: (lambda s: bool(s.is_student) is (val == 'student'))},
            {'key': 'teacher_id', 'label_en': 'Assigned Teacher', 'label_ku': 'مامۆستای پەیوەست', 'type': 'teacher',
             'predicate': lambda val: (lambda s: any(st.teacher_id == int(val) for st in s.teacher_links) or s.created_by_id == int(val))},
            {'key': 'department', 'label_en': 'Department Contains', 'label_ku': 'بەش', 'type': 'text',
             'predicate': lambda val: (lambda s: str(val).strip().lower() in ((s.department_en or '') + ' ' + (s.department_ku or '')).lower())},
            {'key': 'gender', 'label_en': 'Gender', 'label_ku': 'ڕەگەز', 'type': 'select',
             'options': [('male', 'Male'), ('female', 'Female')],
             'predicate': lambda val: _flt_eq_attr('gender', val)},
            {'key': 'preferred_lang', 'label_en': 'Language', 'label_ku': 'زمان', 'type': 'select',
             'options': [('en', 'English (en)'), ('ku', 'Kurdish (ku)')],
             'predicate': lambda val: _flt_eq_attr('preferred_lang', val)},
            {'key': 'email_verified', 'label_en': 'Email Verified', 'label_ku': 'ئیمەیڵ دڵنیاکراو', 'type': 'bool',
             'predicate': lambda val: _flt_bool_attr('email_verified', val)},
            {'key': 'has_email', 'label_en': 'Has Email Address', 'label_ku': 'ئیمەیڵی هەیە', 'type': 'bool',
             'predicate': lambda val: (lambda s: bool((s.email or '').strip()) is (str(val).lower() == 'true'))},
        ],
    },
    # 9. SystemCommands
    {
        'key': 'commands',
        'filename': '9_commands.csv',
        'category': 'system',
        'label_en': 'System Commands',
        'label_ku': 'فەرمانەکانی سیستەم',
        'model': SystemCommand,
        'date_attr': None,
        'search_attrs': ('title', 'title_kurdish', 'command_text', 'description', 'description_kurdish'),
        'columns': [
            ('ID', _g('id')),
            ('Title', _g('title')),
            ('Title_KU', _g('title_kurdish')),
            ('Command', _g('command_text')),
            ('Description', _g('description')),
            ('Description_KU', _g('description_kurdish')),
        ],
        'filter_specs': [
            {'key': 'missing_ku', 'label_en': 'Missing KU', 'label_ku': 'بێ کوردی', 'type': 'bool',
             'predicate': lambda val: (lambda c: (not (c.title_kurdish or '').strip()) if str(val).lower() == 'true' else bool((c.title_kurdish or '').strip()))},
        ],
    },
    # 10. SiteInfo
    {
        'key': 'siteinfo',
        'filename': '10_siteinfo.csv',
        'category': 'system',
        'label_en': 'CMS Pages (About & Guides)',
        'label_ku': 'پەڕەکانی دەربارە و ڕێنمایی',
        'model': SiteInfo,
        'date_attr': 'last_updated',
        'search_attrs': ('key', 'title', 'title_kurdish', 'content', 'content_kurdish'),
        'columns': [
            ('ID', _g('id')),
            ('Key', _g('key')),
            ('Title', _g('title')),
            ('Title_KU', _g('title_kurdish')),
            ('Content', _g('content')),
            ('Content_KU', _g('content_kurdish')),
            ('Last_Updated', _dt_col('last_updated')),
        ],
        'filter_specs': [],
    },
    # 11. Tools
    {
        'key': 'tools',
        'filename': '11_tools.csv',
        'category': 'system',
        'label_en': 'ToolBase Links',
        'label_ku': 'بەستەرەکانی ئامرازەکان',
        'model': Tool,
        'date_attr': 'created_at',
        'search_attrs': ('title', 'title_kurdish', 'link', 'description', 'description_kurdish'),
        'columns': [
            ('ID', _g('id')),
            ('Title', _g('title')),
            ('Title_KU', _g('title_kurdish')),
            ('Link', _g('link')),
            ('Description', _g('description')),
            ('Description_KU', _g('description_kurdish')),
            ('Created_At', _dt_col('created_at')),
        ],
        'filter_specs': [],
    },
    # 12. PageComments
    {
        'key': 'comments',
        'filename': '12_comments.csv',
        'category': 'community',
        'label_en': 'Lecture Comments & Replies',
        'label_ku': 'لێدوان و وەڵامەکانی وانە',
        'model': PageComment,
        'date_attr': 'created_at',
        'search_attrs': ('author_name', 'author_email', 'comment_text', 'personality_info'),
        'columns': [
            ('ID', _g('id')),
            ('Page_ID', _g('page_id')),
            ('Parent_ID', _id_or_empty('parent_id')),
            ('Author_User_ID', _id_or_empty('author_user_id')),
            ('Student_Record_ID', _id_or_empty('student_record_id')),
            ('Guest_Account_ID', _id_or_empty('guest_account_id')),
            ('Comment_Guest_ID', _id_or_empty('comment_guest_id')),
            ('Is_Teacher_Reply', _b('is_teacher_reply')),
            ('Is_Read_By_Admin', _b('is_read_by_admin')),
            ('Author_Name', _g('author_name')),
            ('Author_Email', _g('author_email')),
            ('Author_Birth_Date', _d_col('author_birth_date')),
            ('Author_Age', lambda c: c.author_age if c.author_age is not None else ''),
            ('Personality_Info', _g('personality_info')),
            ('Comment_Text', _g('comment_text')),
            ('Created_At', _dt_col('created_at')),
        ],
        'filter_specs': [
            {'key': 'page_id', 'label_en': 'Lecture', 'label_ku': 'وانە', 'type': 'page',
             'predicate': lambda val: _flt_id_attr('page_id', val)},
            {'key': 'is_teacher_reply', 'label_en': 'Staff Reply Only', 'label_ku': 'تەنها وەڵامی ستاف', 'type': 'bool',
             'predicate': lambda val: _flt_bool_attr('is_teacher_reply', val)},
            {'key': 'is_read_by_admin', 'label_en': 'Read by Admin', 'label_ku': 'خوێنراوەتەوە', 'type': 'bool',
             'predicate': lambda val: _flt_bool_attr('is_read_by_admin', val)},
        ],
    },
    # 13. StudentTeachers
    {
        'key': 'student_teachers',
        'filename': '13_student_teachers.csv',
        'category': 'students',
        'label_en': 'Student-Teacher Enrollments',
        'label_ku': 'پەیوەندی قوتابی و مامۆستا',
        'model': StudentTeacher,
        'date_attr': 'assigned_at',
        'search_attrs': (),
        'columns': [
            ('ID', _g('id')),
            ('Student_ID', _g('student_id')),
            ('Teacher_ID', _g('teacher_id')),
            ('Assigned_At', _dt_col('assigned_at')),
        ],
        'filter_specs': [
            {'key': 'student_id', 'label_en': 'Student', 'label_ku': 'قوتابی', 'type': 'student',
             'predicate': lambda val: _flt_id_attr('student_id', val)},
            {'key': 'teacher_id', 'label_en': 'Teacher', 'label_ku': 'مامۆستا', 'type': 'teacher',
             'predicate': lambda val: _flt_id_attr('teacher_id', val)},
        ],
    },
    # 14. TeacherRequests
    {
        'key': 'teacher_requests',
        'filename': '14_teacher_requests.csv',
        'category': 'people',
        'label_en': 'Teacher Applications',
        'label_ku': 'داواکاری بوون بە مامۆستا',
        'model': TeacherRequest,
        'date_attr': 'created_at',
        'search_attrs': ('name_en', 'name_ku', 'email', 'bio', 'bio_ku', 'reason', 'reason_ku', 'admin_note'),
        'columns': [
            ('ID', _g('id')),
            ('Name_EN', _g('name_en')),
            ('Name_KU', _g('name_ku')),
            ('Email', _g('email')),
            ('Password_Hash', _g('password_hash')),
            ('Gender', _g('gender')),
            ('Birth_Date', _d_col('birth_date')),
            ('Bio', _g('bio')),
            ('Bio_KU', _g('bio_ku')),
            ('Reason', _g('reason')),
            ('Reason_KU', _g('reason_ku')),
            ('Department_ID', _id_or_empty('department_id')),
            ('Custom_Department', _g('custom_department')),
            ('Status', _g('status')),
            ('Reviewed_By_ID', _id_or_empty('reviewed_by_id')),
            ('Reviewed_At', _dt_col('reviewed_at')),
            ('Admin_Note', _g('admin_note')),
            ('Created_At', _dt_col('created_at')),
        ],
        'filter_specs': [
            {'key': 'status', 'label_en': 'Application Status', 'label_ku': 'دۆخ', 'type': 'select',
             'options': [('pending', 'Pending'), ('approved', 'Approved'), ('rejected', 'Rejected')],
             'predicate': lambda val: _flt_eq_attr('status', val)},
            {'key': 'gender', 'label_en': 'Gender', 'label_ku': 'ڕەگەز', 'type': 'select',
             'options': [('male', 'Male'), ('female', 'Female')],
             'predicate': lambda val: _flt_eq_attr('gender', val)},
        ],
    },
    # 15. AdminNotifications
    {
        'key': 'admin_notifications',
        'filename': '15_admin_notifications.csv',
        'category': 'community',
        'label_en': 'Admin Notifications',
        'label_ku': 'ئاگادارکردنەوەکانی بەڕێوەبەر',
        'model': AdminNotification,
        'date_attr': 'created_at',
        'search_attrs': ('notification_type', 'title', 'message', 'actor_name'),
        'columns': [
            ('ID', _g('id')),
            ('Notification_Type', _g('notification_type')),
            ('Title', _g('title')),
            ('Message', _g('message')),
            ('Actor_Type', _g('actor_type')),
            ('Actor_ID', lambda a: a.actor_id if a.actor_id is not None else ''),
            ('Actor_Name', _g('actor_name')),
            ('Related_Subject_ID', _id_or_empty('related_subject_id')),
            ('Related_Page_ID', _id_or_empty('related_page_id')),
            ('Related_Question_ID', _id_or_empty('related_question_id')),
            ('Is_Checked', _b('is_checked')),
            ('Checked_At', _dt_col('checked_at')),
            ('Created_At', _dt_col('created_at')),
            ('Is_Deleted', _b('is_deleted')),
            ('Delete_Scheduled_At', _dt_col('delete_scheduled_at')),
        ],
        'filter_specs': [
            {'key': 'notification_type', 'label_en': 'Notification Type', 'label_ku': 'جۆر', 'type': 'text',
             'predicate': lambda val: _flt_contains_attr('notification_type', val)},
            {'key': 'is_checked', 'label_en': 'Read / Checked', 'label_ku': 'پشکنراوە', 'type': 'bool',
             'predicate': lambda val: _flt_bool_attr('is_checked', val)},
            {'key': 'is_deleted', 'label_en': 'Soft Deleted', 'label_ku': 'سڕاوەتەوە', 'type': 'bool',
             'predicate': lambda val: _flt_bool_attr('is_deleted', val)},
        ],
    },
    # 16. TeacherNotifications
    {
        'key': 'teacher_notifications',
        'filename': '16_teacher_notifications.csv',
        'category': 'community',
        'label_en': 'Teacher Notifications',
        'label_ku': 'ئاگادارکردنەوەکانی مامۆستا',
        'model': TeacherNotification,
        'date_attr': 'created_at',
        'search_attrs': ('notification_type', 'title', 'message'),
        'columns': [
            ('ID', _g('id')),
            ('Teacher_ID', _g('teacher_id')),
            ('Sender_ID', _id_or_empty('sender_id')),
            ('Notification_Type', _g('notification_type')),
            ('Title', _g('title')),
            ('Message', _g('message')),
            ('Related_Subject_ID', _id_or_empty('related_subject_id')),
            ('Related_Page_ID', _id_or_empty('related_page_id')),
            ('Is_Read', _b('is_read')),
            ('Created_At', _dt_col('created_at')),
        ],
        'filter_specs': [
            {'key': 'teacher_id', 'label_en': 'Teacher', 'label_ku': 'مامۆستا', 'type': 'teacher',
             'predicate': lambda val: _flt_id_attr('teacher_id', val)},
            {'key': 'is_read', 'label_en': 'Is Read', 'label_ku': 'خوێنراوەتەوە', 'type': 'bool',
             'predicate': lambda val: _flt_bool_attr('is_read', val)},
        ],
    },
    # 17. PrivateExams
    {
        'key': 'private_exams',
        'filename': '17_private_exams.csv',
        'category': 'curriculum',
        'label_en': 'Hidden / Private Exams',
        'label_ku': 'تاقیکردنەوە شاراوەکان',
        'model': PrivateExam,
        'date_attr': 'created_at',
        'search_attrs': ('title', 'title_kurdish', 'access_token'),
        'columns': [
            ('ID', _g('id')),
            ('Subject_ID', _g('subject_id')),
            ('Title', _g('title')),
            ('Title_KU', _g('title_kurdish')),
            ('Access_Token', _g('access_token')),
            ('Is_Active', _b('is_active')),
            ('Restrict_To_Assigned_Students', _b('restrict_to_assigned_students')),
            ('Shuffle_Questions', _b('shuffle_questions')),
            ('Shuffle_Options', _b('shuffle_options')),
            ('Question_Limit', _id_or_empty('question_limit')),
            ('Created_By_ID', _id_or_empty('created_by_id')),
            ('Created_At', _dt_col('created_at')),
        ],
        'filter_specs': [
            {'key': 'subject_id', 'label_en': 'Subject', 'label_ku': 'بابەت', 'type': 'subject',
             'predicate': lambda val: _flt_id_attr('subject_id', val)},
            {'key': 'is_active', 'label_en': 'Active Only', 'label_ku': 'چالاکەکان', 'type': 'bool',
             'predicate': lambda val: _flt_bool_attr('is_active', val)},
            {'key': 'shuffle_questions', 'label_en': 'Shuffle Questions', 'label_ku': 'تێکەڵکردنی پرسیار', 'type': 'bool',
             'predicate': lambda val: _flt_bool_attr('shuffle_questions', val)},
        ],
    },
    # 18. PrivateQuestions
    {
        'key': 'private_questions',
        'filename': '18_private_questions.csv',
        'category': 'curriculum',
        'label_en': 'Private Question Bank',
        'label_ku': 'بانکی پرسیارە شاراوەکان',
        'model': PrivateQuestion,
        'date_attr': 'created_at',
        'search_attrs': ('question_text', 'question_text_kurdish', 'option_a', 'option_b', 'option_c', 'option_d', 'explanation_en', 'explanation_ku'),
        'columns': [
            ('ID', _g('id')),
            ('Subject_ID', _g('subject_id')),
            ('Question_Text', _g('question_text')),
            ('Question_Text_KU', _g('question_text_kurdish')),
            ('Option_A', _g('option_a')),
            ('Option_B', _g('option_b')),
            ('Option_C', _g('option_c')),
            ('Option_D', _g('option_d')),
            ('Option_A_KU', _g('option_a_kurdish')),
            ('Option_B_KU', _g('option_b_kurdish')),
            ('Option_C_KU', _g('option_c_kurdish')),
            ('Option_D_KU', _g('option_d_kurdish')),
            ('Correct', _g('correct_answer')),
            ('Lock_Options', _b('lock_options')),
            ('Explanation_EN', _g('explanation_en')),
            ('Explanation_KU', _g('explanation_ku')),
            ('Created_At', _dt_col('created_at')),
        ],
        'filter_specs': [
            {'key': 'subject_id', 'label_en': 'Subject', 'label_ku': 'بابەت', 'type': 'subject',
             'predicate': lambda val: _flt_id_attr('subject_id', val)},
            {'key': 'correct_answer', 'label_en': 'Correct Option', 'label_ku': 'وەڵامی ڕاست', 'type': 'select',
             'options': [('A', 'A'), ('B', 'B'), ('C', 'C'), ('D', 'D')],
             'predicate': lambda val: _flt_eq_attr('correct_answer', val)},
            {'key': 'lock_options', 'label_en': 'Lock Option Order', 'label_ku': 'قفلکردنی بژاردەکان', 'type': 'bool',
             'predicate': lambda val: _flt_bool_attr('lock_options', val)},
        ],
    },
    # 19. PrivateExamQuestions
    {
        'key': 'private_exam_questions',
        'filename': '19_private_exam_questions.csv',
        'category': 'curriculum',
        'label_en': 'Hidden Exam Question Links',
        'label_ku': 'پرسیارە بەستراوەکانی تاقیکردنەوەی شاراوە',
        'model': PrivateExamQuestion,
        'date_attr': None,
        'search_attrs': (),
        'columns': [
            ('ID', _g('id')),
            ('Private_Exam_ID', _g('private_exam_id')),
            ('Private_Question_ID', _g('private_question_id')),
        ],
        'filter_specs': [
            {'key': 'private_exam_id', 'label_en': 'Hidden Exam', 'label_ku': 'تاقیکردنەوەی شاراوە', 'type': 'private_exam',
             'predicate': lambda val: _flt_id_attr('private_exam_id', val)},
        ],
    },
    # 20. CommentGuests
    {
        'key': 'comment_guests',
        'filename': '20_comment_guests.csv',
        'category': 'students',
        'label_en': 'Legacy Comment Guests',
        'label_ku': 'میوانە کۆنەکانی لێدوان',
        'model': CommentGuest,
        'date_attr': 'created_at',
        'search_attrs': ('guest_code', 'email', 'author_name', 'personality_info'),
        'columns': [
            ('ID', _g('id')),
            ('Guest_Code', _g('guest_code')),
            ('Email', _g('email')),
            ('Author_Name', _g('author_name')),
            ('Author_Birth_Date', _d_col('author_birth_date')),
            ('Personality_Info', _g('personality_info')),
            ('Created_At', _dt_col('created_at')),
        ],
        'filter_specs': [],
    },
    # 21. ExamGuests
    {
        'key': 'exam_guests',
        'filename': '21_exam_guests.csv',
        'category': 'students',
        'label_en': 'Legacy Exam Guests',
        'label_ku': 'میوانە کۆنەکانی تاقیکردنەوە',
        'model': ExamGuest,
        'date_attr': 'created_at',
        'search_attrs': ('guest_code', 'email', 'taker_name', 'taker_gender'),
        'columns': [
            ('ID', _g('id')),
            ('Guest_Code', _g('guest_code')),
            ('Email', _g('email')),
            ('Taker_Name', _g('taker_name')),
            ('Taker_Birth_Date', _d_col('taker_birth_date')),
            ('Taker_Gender', _g('taker_gender')),
            ('Created_At', _dt_col('created_at')),
        ],
        'filter_specs': [],
    },
    # 22. Faqs
    {
        'key': 'faqs',
        'filename': '22_faqs.csv',
        'category': 'system',
        'label_en': 'FAQ Items',
        'label_ku': 'پرسیارە باوەکان (FAQ)',
        'model': FaqItem,
        'date_attr': 'created_at',
        'search_attrs': ('question', 'question_kurdish', 'answer', 'answer_kurdish'),
        'columns': [
            ('ID', _g('id')),
            ('Question', _g('question')),
            ('Question_KU', _g('question_kurdish')),
            ('Answer', _g('answer')),
            ('Answer_KU', _g('answer_kurdish')),
            ('Sort_Order', lambda f: f.sort_order or 0),
            ('Created_At', _dt_col('created_at')),
        ],
        'filter_specs': [],
    },
    # 23. GuestAccounts (Legacy)
    {
        'key': 'guest_accounts',
        'filename': '23_guest_accounts.csv',
        'category': 'students',
        'label_en': 'Legacy Guest Accounts',
        'label_ku': 'هەژمارە کۆنەکانی میوان',
        'model': GuestAccount,
        'date_attr': 'created_at',
        'search_attrs': ('guest_code', 'portal_code', 'email', 'name', 'personality_info'),
        'columns': [
            ('ID', _g('id')),
            ('Guest_Code', _g('guest_code')),
            ('Portal_Code', _g('portal_code')),
            ('Email', _g('email')),
            ('Email_Verified', _b('email_verified')),
            ('Email_Notifications_Enabled', _b('email_notifications_enabled')),
            ('Preferred_Lang', lambda g: g.preferred_lang or 'en'),
            ('Name', _g('name')),
            ('Birth_Date', _d_col('birth_date')),
            ('Gender', _g('gender')),
            ('Personality_Info', _g('personality_info')),
            ('Created_At', _dt_col('created_at')),
        ],
        'filter_specs': [],
    },
    # 24. EmailSettings
    {
        'key': 'email_settings',
        'filename': '24_email_settings.csv',
        'category': 'emails',
        'label_en': 'Global Email Settings',
        'label_ku': 'ڕێکخستنی گشتی ئیمەیڵ',
        'model': EmailSettings,
        'date_attr': 'updated_at',
        'search_attrs': ('provider', 'sender_email', 'sender_name', 'smtp_host'),
        'columns': [
            ('ID', _g('id')),
            ('Provider', _g('provider')),
            ('Sender_Email', _g('sender_email')),
            ('Sender_Name', _g('sender_name')),
            ('API_Key', _g('api_key')),
            ('SMTP_Host', _g('smtp_host')),
            ('SMTP_Port', _g('smtp_port')),
            ('SMTP_Username', _g('smtp_username')),
            ('SMTP_Password', _g('smtp_password')),
            ('SMTP_Use_TLS', _b('smtp_use_tls')),
            ('SMTP_Use_SSL', _b('smtp_use_ssl')),
            ('Check_MX_Records', _b('check_mx_records')),
            ('Require_Email_Verification', _b('require_email_verification')),
            ('Auto_Backup_Enabled', _b('auto_backup_enabled')),
            ('Backup_Interval_Hours', lambda s: int(s.backup_interval_hours or 6)),
            ('Backup_Recipient_Mode', lambda s: s.backup_recipient_mode or 'first_admin'),
            ('Backup_Custom_Emails', _g('backup_custom_emails')),
            ('Backup_Cron_Token', _g('backup_cron_token')),
            ('Quota_Pause_Threshold_Pct', lambda s: int(s.quota_pause_threshold_pct or 85)),
            ('Queue_Auto_Process', _b('queue_auto_process', True)),
            ('Queue_Policy_JSON', _g('queue_policy_json')),
            ('Backup_Emergency_Mode', _b('backup_emergency_mode', True)),
        ],
        'filter_specs': [],
    },
    # 25. EmailTemplates
    {
        'key': 'email_templates',
        'filename': '25_email_templates.csv',
        'category': 'emails',
        'label_en': 'Email Templates',
        'label_ku': 'قاڵبەکانی ئیمەیڵ',
        'model': EmailTemplate,
        'date_attr': 'updated_at',
        'search_attrs': ('template_key', 'name_en', 'name_ku', 'subject_en', 'subject_ku', 'body_en', 'body_ku'),
        'columns': [
            ('ID', _g('id')),
            ('Template_Key', _g('template_key')),
            ('Name_EN', _g('name_en')),
            ('Name_KU', _g('name_ku')),
            ('Description_EN', _g('description_en')),
            ('Description_KU', _g('description_ku')),
            ('Subject_EN', _g('subject_en')),
            ('Subject_KU', _g('subject_ku')),
            ('Body_EN', _g('body_en')),
            ('Body_KU', _g('body_ku')),
            ('Placeholders_Hint', _g('placeholders_hint')),
            ('Is_Enabled', _b('is_enabled')),
        ],
        'filter_specs': [
            {'key': 'is_enabled', 'label_en': 'Enabled', 'label_ku': 'چالاک', 'type': 'bool',
             'predicate': lambda val: _flt_bool_attr('is_enabled', val)},
        ],
    },
    # 26. EmailLogs
    {
        'key': 'email_logs',
        'filename': '26_email_logs.csv',
        'category': 'emails',
        'label_en': 'Email Delivery Logs',
        'label_ku': 'تۆماری ناردنی ئیمەیڵ',
        'model': EmailLog,
        'date_attr': 'created_at',
        'search_attrs': ('recipient_email', 'sender_email', 'template_key', 'subject', 'body_preview', 'error_message'),
        'columns': [
            ('ID', _g('id')),
            ('Recipient_Email', _g('recipient_email')),
            ('Sender_Email', _g('sender_email')),
            ('Sender_Account_ID', _id_or_empty('sender_account_id')),
            ('Template_Key', _g('template_key')),
            ('Email_Category', lambda el: el.email_category or 'essential'),
            ('Subject', _g('subject')),
            ('Body_Preview', _g('body_preview')),
            ('Provider', _g('provider')),
            ('Status', _g('status')),
            ('Error_Message', _g('error_message')),
            ('Created_At', _dt_col('created_at')),
        ],
        'filter_specs': [
            {'key': 'status', 'label_en': 'Status', 'label_ku': 'دۆخ', 'type': 'select',
             'options': [('sent', 'Sent'), ('simulated', 'Simulated'), ('paused_quota', 'Paused (Quota)'), ('failed', 'Failed')],
             'predicate': lambda val: _flt_eq_attr('status', val)},
            {'key': 'email_category', 'label_en': 'Category', 'label_ku': 'جۆر', 'type': 'select',
             'options': [('essential', 'Essential'), ('notification', 'Notification')],
             'predicate': lambda val: _flt_eq_attr('email_category', val)},
            {'key': 'provider', 'label_en': 'Provider', 'label_ku': 'دابینکەر', 'type': 'select',
             'options': [('brevo_api', 'Brevo API'), ('sendgrid_api', 'SendGrid API'), ('smtp', 'SMTP'), ('console', 'Console')],
             'predicate': lambda val: _flt_eq_attr('provider', val)},
            {'key': 'recipient_email', 'label_en': 'Recipient Contains', 'label_ku': 'وەرگر', 'type': 'text',
             'predicate': lambda val: _flt_contains_attr('recipient_email', val)},
            {'key': 'template_key', 'label_en': 'Template Key Contains', 'label_ku': 'کلیلی قاڵب', 'type': 'text',
             'predicate': lambda val: _flt_contains_attr('template_key', val)},
        ],
    },
    # 27. EmailSenderAccounts
    {
        'key': 'email_senders',
        'filename': '27_email_senders.csv',
        'category': 'emails',
        'label_en': 'Sender Failover Pool',
        'label_ku': 'نێرەرەکانی ئیمەیڵ',
        'model': EmailSenderAccount,
        'date_attr': 'created_at',
        'search_attrs': ('label', 'provider', 'sender_email', 'sender_name', 'last_error'),
        'columns': [
            ('ID', _g('id')),
            ('Label', _g('label')),
            ('Priority', _g('priority')),
            ('Provider', _g('provider')),
            ('Sender_Email', _g('sender_email')),
            ('Sender_Name', _g('sender_name')),
            ('API_Key', _g('api_key')),
            ('SMTP_Host', _g('smtp_host')),
            ('SMTP_Port', _g('smtp_port')),
            ('SMTP_Username', _g('smtp_username')),
            ('SMTP_Password', _g('smtp_password')),
            ('SMTP_Use_TLS', _b('smtp_use_tls')),
            ('SMTP_Use_SSL', _b('smtp_use_ssl')),
            ('Daily_Limit', _g('daily_limit')),
            ('Is_Active', _b('is_active')),
            ('Last_Error', _g('last_error')),
            ('Created_At', _dt_col('created_at')),
        ],
        'filter_specs': [
            {'key': 'provider', 'label_en': 'Provider', 'label_ku': 'دابینکەر', 'type': 'select',
             'options': [('brevo_api', 'Brevo API'), ('sendgrid_api', 'SendGrid API'), ('smtp', 'SMTP'), ('console', 'Console')],
             'predicate': lambda val: _flt_eq_attr('provider', val)},
            {'key': 'is_active', 'label_en': 'Active Only', 'label_ku': 'چالاک', 'type': 'bool',
             'predicate': lambda val: _flt_bool_attr('is_active', val)},
        ],
    },
    # 28. ErrorReports
    {
        'key': 'error_reports',
        'filename': '28_error_reports.csv',
        'category': 'system',
        'label_en': 'Server 500 Error Reports',
        'label_ku': 'ڕاپۆرتی هەڵەی سێرڤەر 500',
        'model': ErrorReport,
        'date_attr': 'created_at',
        'search_attrs': ('ref_code', 'request_path', 'error_type', 'error_message', 'reporter_email', 'user_feedback', 'admin_note'),
        'columns': [
            ('ID', _g('id')),
            ('Ref_Code', _g('ref_code')),
            ('Fingerprint', _g('fingerprint')),
            ('Status_Code', _g('status_code')),
            ('Request_Path', _g('request_path')),
            ('Request_Method', _g('request_method')),
            ('Error_Type', _g('error_type')),
            ('Error_Message', _g('error_message')),
            ('Traceback_Text', _g('traceback_text')),
            ('User_Role', _g('user_role')),
            ('User_ID', _id_or_empty('user_id')),
            ('Reporter_Email', _g('reporter_email')),
            ('User_Feedback', _g('user_feedback')),
            ('Hit_Count', _g('hit_count')),
            ('Status', _g('status')),
            ('Admin_Note', _g('admin_note')),
            ('Resolved_By_ID', _id_or_empty('resolved_by_id')),
            ('Resolved_At', _dt_col('resolved_at')),
            ('Created_At', _dt_col('created_at')),
            ('Guest_Account_ID', _id_or_empty('guest_account_id')),
            ('Student_Record_ID', _id_or_empty('student_record_id')),
            ('Last_Emailed_At', _dt_col('last_emailed_at')),
        ],
        'filter_specs': [
            {'key': 'status', 'label_en': 'Triage Status', 'label_ku': 'دۆخی چارەسەر', 'type': 'select',
             'options': [('open', 'Open'), ('investigating', 'Investigating'), ('resolved', 'Resolved')],
             'predicate': lambda val: _flt_eq_attr('status', val)},
            {'key': 'error_type', 'label_en': 'Error Class Contains', 'label_ku': 'جۆری هەڵە', 'type': 'text',
             'predicate': lambda val: _flt_contains_attr('error_type', val)},
            {'key': 'min_hits', 'label_en': 'Min Hit Count', 'label_ku': 'کەمترین ژمارەی ڕوودان', 'type': 'number',
             'predicate': lambda val: _flt_num_min('hit_count', val)},
        ],
    },
    # 29. SecurityLogs
    {
        'key': 'security_logs',
        'filename': '29_security_logs.csv',
        'category': 'system',
        'label_en': 'Auth & Security Logs',
        'label_ku': 'تۆماری ئاسایش و چوونەژوورەوە',
        'model': SecurityLog,
        'date_attr': 'created_at',
        'search_attrs': ('event_type', 'actor_label', 'actor_email', 'ip_address', 'details'),
        'columns': [
            ('ID', _g('id')),
            ('Event_Type', _g('event_type')),
            ('Actor_Label', _g('actor_label')),
            ('Actor_Email', _g('actor_email')),
            ('IP_Address', _g('ip_address')),
            ('Details', _g('details')),
            ('Created_At', _dt_col('created_at')),
        ],
        'filter_specs': [
            {'key': 'event_type', 'label_en': 'Event Type Contains', 'label_ku': 'جۆری ڕووداو', 'type': 'text',
             'predicate': lambda val: _flt_contains_attr('event_type', val)},
            {'key': 'actor_email', 'label_en': 'Actor Email Contains', 'label_ku': 'ئیمەیڵ', 'type': 'text',
             'predicate': lambda val: _flt_contains_attr('actor_email', val)},
            {'key': 'ip_address', 'label_en': 'IP Address Contains', 'label_ku': 'ناونیشانی IP', 'type': 'text',
             'predicate': lambda val: _flt_contains_attr('ip_address', val)},
        ],
    },
    # 30. UserFeedback
    {
        'key': 'user_feedback',
        'filename': '30_user_feedback.csv',
        'category': 'community',
        'label_en': 'User Feedback & Replies',
        'label_ku': 'فیدباک و وەڵامەکانی بەکارهێنەر',
        'model': UserFeedback,
        'date_attr': 'created_at',
        'search_attrs': ('author_name', 'author_email', 'source_page', 'feedback_text', 'admin_reply'),
        'columns': [
            ('ID', _g('id')),
            ('Guest_Account_ID', _id_or_empty('guest_account_id')),
            ('Student_Record_ID', _id_or_empty('student_record_id')),
            ('User_ID', _id_or_empty('user_id')),
            ('Author_Name', _g('author_name')),
            ('Author_Email', _g('author_email')),
            ('Source_Page', _g('source_page')),
            ('Feedback_Text', _g('feedback_text')),
            ('Admin_Reply', _g('admin_reply')),
            ('Replied_By_ID', _id_or_empty('replied_by_id')),
            ('Replied_At', _dt_col('replied_at')),
            ('Created_At', _dt_col('created_at')),
        ],
        'filter_specs': [
            {'key': 'replied_state', 'label_en': 'Reply Status', 'label_ku': 'دۆخی وەڵام', 'type': 'select',
             'options': [('replied', 'Replied Only'), ('unreplied', 'Awaiting Reply Only')],
             'predicate': lambda val: (lambda fb: bool((fb.admin_reply or '').strip()) if val == 'replied' else not (fb.admin_reply or '').strip())},
            {'key': 'source_page', 'label_en': 'Source Page Contains', 'label_ku': 'پەڕەی سەرچاوە', 'type': 'text',
             'predicate': lambda val: _flt_contains_attr('source_page', val)},
        ],
    },
    # 31. PortalNotifications
    {
        'key': 'portal_notifications',
        'filename': '31_portal_notifications.csv',
        'category': 'community',
        'label_en': 'Portal Notifications',
        'label_ku': 'ئاگادارکردنەوەکانی پۆرتاڵ',
        'model': PortalNotification,
        'date_attr': 'created_at',
        'search_attrs': ('recipient_type', 'notification_type', 'title', 'message', 'related_url'),
        'columns': [
            ('ID', _g('id')),
            ('Recipient_Type', _g('recipient_type')),
            ('Guest_Account_ID', _id_or_empty('guest_account_id')),
            ('Student_Record_ID', _id_or_empty('student_record_id')),
            ('Notification_Type', _g('notification_type')),
            ('Title', _g('title')),
            ('Message', _g('message')),
            ('Sender_User_ID', _id_or_empty('sender_user_id')),
            ('Related_URL', _g('related_url')),
            ('Is_Read', _b('is_read')),
            ('Created_At', _dt_col('created_at')),
        ],
        'filter_specs': [
            {'key': 'recipient_type', 'label_en': 'Recipient Type', 'label_ku': 'جۆری وەرگر', 'type': 'select',
             'options': [('student', 'Student'), ('guest', 'Guest')],
             'predicate': lambda val: _flt_eq_attr('recipient_type', val)},
            {'key': 'notification_type', 'label_en': 'Type Contains', 'label_ku': 'جۆر', 'type': 'text',
             'predicate': lambda val: _flt_contains_attr('notification_type', val)},
            {'key': 'is_read', 'label_en': 'Is Read', 'label_ku': 'خوێنراوەتەوە', 'type': 'bool',
             'predicate': lambda val: _flt_bool_attr('is_read', val)},
        ],
    },
    # 32. AutomationRules
    {
        'key': 'automation_rules',
        'filename': '32_automation_rules.csv',
        'category': 'emails',
        'label_en': 'IF-THEN Automation Rules',
        'label_ku': 'یاسا خۆکارەکانی IF-THEN',
        'model': AutomationRule,
        'date_attr': 'created_at',
        'search_attrs': ('name', 'description', 'trigger_event', 'subject_en', 'subject_ku', 'body_en', 'body_ku', 'custom_recipients'),
        'columns': [
            ('ID', _g('id')),
            ('Name', _g('name')),
            ('Description', _g('description')),
            ('Trigger_Event', _g('trigger_event')),
            ('Match_Mode', _g('match_mode')),
            ('Conditions_JSON', _g('conditions_json')),
            ('Action_Channels', _g('action_channels')),
            ('Recipient_Target', _g('recipient_target')),
            ('Custom_Recipients', _g('custom_recipients')),
            ('Subject_EN', _g('subject_en')),
            ('Subject_KU', _g('subject_ku')),
            ('Body_EN', _g('body_en')),
            ('Body_KU', _g('body_ku')),
            ('Is_Critical', _b('is_critical')),
            ('Cooldown_Minutes', _g('cooldown_minutes')),
            ('Is_Enabled', _b('is_enabled')),
            ('Delivery_Mode', lambda r: r.delivery_mode or 'queue'),
            ('Is_Preset', _b('is_preset')),
            ('Preset_Key', _g('preset_key')),
            ('Trigger_Count', lambda r: r.trigger_count or 0),
            ('Last_Triggered_At', _dt_col('last_triggered_at')),
            ('Created_By_ID', _id_or_empty('created_by_id')),
            ('Created_At', _dt_col('created_at')),
        ],
        'filter_specs': [
            {'key': 'trigger_event', 'label_en': 'Trigger Event Contains', 'label_ku': 'ڕووداو', 'type': 'text',
             'predicate': lambda val: _flt_contains_attr('trigger_event', val)},
            {'key': 'action_channels', 'label_en': 'Channel', 'label_ku': 'کەناڵ', 'type': 'select',
             'options': [('email', 'Email Only'), ('in_app', 'In-App Only'), ('both', 'Both')],
             'predicate': lambda val: _flt_eq_attr('action_channels', val)},
            {'key': 'is_enabled', 'label_en': 'Enabled', 'label_ku': 'چالاک', 'type': 'bool',
             'predicate': lambda val: _flt_bool_attr('is_enabled', val)},
            {'key': 'is_critical', 'label_en': 'Critical Override', 'label_ku': 'فریاگوزاری (Critical)', 'type': 'bool',
             'predicate': lambda val: _flt_bool_attr('is_critical', val)},
        ],
    },
    # 33. PrivateExamStudents
    {
        'key': 'private_exam_students',
        'filename': '33_private_exam_students.csv',
        'category': 'curriculum',
        'label_en': 'Hidden Exam Authorized Students',
        'label_ku': 'قوتابیانی ڕێپێدراو بۆ تاقیکردنەوەی شاراوە',
        'model': PrivateExamStudent,
        'date_attr': 'assigned_at',
        'search_attrs': (),
        'columns': [
            ('ID', _g('id')),
            ('Private_Exam_ID', _g('private_exam_id')),
            ('Student_ID', _g('student_id')),
            ('Assigned_At', _dt_col('assigned_at')),
        ],
        'filter_specs': [
            {'key': 'private_exam_id', 'label_en': 'Hidden Exam', 'label_ku': 'تاقیکردنەوەی شاراوە', 'type': 'private_exam',
             'predicate': lambda val: _flt_id_attr('private_exam_id', val)},
            {'key': 'student_id', 'label_en': 'Student', 'label_ku': 'قوتابی', 'type': 'student',
             'predicate': lambda val: _flt_id_attr('student_id', val)},
        ],
    },
    # 34. FooterContactItems
    {
        'key': 'footer_contacts',
        'filename': '34_footer_contacts.csv',
        'category': 'system',
        'label_en': 'Footer Contact Links',
        'label_ku': 'بەستەرەکانی پەیوەندی فۆتەر',
        'model': FooterContactItem,
        'date_attr': 'created_at',
        'search_attrs': ('item_type', 'label_en', 'label_ku', 'value', 'url'),
        'columns': [
            ('ID', _g('id')),
            ('Item_Type', _g('item_type')),
            ('Label_EN', _g('label_en')),
            ('Label_KU', _g('label_ku')),
            ('Value', _g('value')),
            ('URL', _g('url')),
            ('Icon_Class', _g('icon_class')),
            ('Display_Mode', _g('display_mode')),
            ('Color_Style', _g('color_style')),
            ('Custom_Color', _g('custom_color')),
            ('Is_Visible', _b('is_visible')),
            ('Sort_Order', lambda fc: fc.sort_order or 0),
            ('Created_At', _dt_col('created_at')),
        ],
        'filter_specs': [
            {'key': 'is_visible', 'label_en': 'Visible Only', 'label_ku': 'پیشاندراو', 'type': 'bool',
             'predicate': lambda val: _flt_bool_attr('is_visible', val)},
        ],
    },
    # 35. AdminAuditLogs
    {
        'key': 'admin_audit_logs',
        'filename': '35_admin_audit_logs.csv',
        'category': 'system',
        'label_en': 'Immutable Admin Audit Log',
        'label_ku': 'تۆماری وردبینی نەگۆڕی بەڕێوەبەر',
        'model': AdminAuditLog,
        'date_attr': 'created_at',
        'search_attrs': ('actor_name', 'actor_email', 'action_type', 'target_type', 'summary', 'details_json', 'ip_address'),
        'columns': [
            ('ID', _g('id')),
            ('Actor_User_ID', _id_or_empty('actor_user_id')),
            ('Actor_Name', lambda al: al.actor_name or 'System'),
            ('Actor_Email', _g('actor_email')),
            ('Action_Type', _g('action_type')),
            ('Target_Type', _g('target_type')),
            ('Target_ID', _g('target_id')),
            ('Summary', _g('summary')),
            ('Details_JSON', _g('details_json')),
            ('IP_Address', _g('ip_address')),
            ('Created_At', _dt_col('created_at')),
        ],
        'filter_specs': [
            {'key': 'action_type', 'label_en': 'Action Type Contains', 'label_ku': 'جۆری کردار', 'type': 'text',
             'predicate': lambda val: _flt_contains_attr('action_type', val)},
            {'key': 'target_type', 'label_en': 'Target Type Contains', 'label_ku': 'جۆری ئامانج', 'type': 'text',
             'predicate': lambda val: _flt_contains_attr('target_type', val)},
            {'key': 'actor_email', 'label_en': 'Actor Email Contains', 'label_ku': 'ئیمەیڵی ئەنجامدەر', 'type': 'text',
             'predicate': lambda val: _flt_contains_attr('actor_email', val)},
            {'key': 'ip_address', 'label_en': 'IP Address Contains', 'label_ku': 'ناونیشانی IP', 'type': 'text',
             'predicate': lambda val: _flt_contains_attr('ip_address', val)},
        ],
    },
    # 36. ExamAttemptAnswers
    {
        'key': 'exam_attempt_answers',
        'filename': '36_exam_attempt_answers.csv',
        'category': 'assessments',
        'label_en': 'Per-Question Attempt Answers',
        'label_ku': 'وەڵامی تاقیکردنەوەکان بە پێی پرسیار',
        'model': ExamAttemptAnswer,
        'date_attr': 'created_at',
        'search_attrs': ('selected_option', 'correct_option'),
        'columns': [
            ('ID', _g('id')),
            ('Exam_Result_ID', _g('exam_result_id')),
            ('Question_ID', _id_or_empty('question_id')),
            ('Private_Question_ID', _id_or_empty('private_question_id')),
            ('Selected_Option', _g('selected_option')),
            ('Correct_Option', _g('correct_option')),
            ('Is_Correct', _b('is_correct')),
            ('Created_At', _dt_col('created_at')),
        ],
        'filter_specs': [
            {'key': 'exam_result_id', 'label_en': 'Exam Result ID', 'label_ku': 'ژمارەی ئەنجام', 'type': 'number',
             'predicate': lambda val: _flt_id_attr('exam_result_id', val)},
            {'key': 'is_correct', 'label_en': 'Correctness', 'label_ku': 'دروستی', 'type': 'bool',
             'predicate': lambda val: _flt_bool_attr('is_correct', val)},
            {'key': 'selected_option', 'label_en': 'Selected Option', 'label_ku': 'وەڵامی هەڵبژێردراو', 'type': 'select',
             'options': [('A', 'A'), ('B', 'B'), ('C', 'C'), ('D', 'D')],
             'predicate': lambda val: _flt_eq_attr('selected_option', val)},
            {'key': 'correct_option', 'label_en': 'Correct Option', 'label_ku': 'وەڵامی ڕاست', 'type': 'select',
             'options': [('A', 'A'), ('B', 'B'), ('C', 'C'), ('D', 'D')],
             'predicate': lambda val: _flt_eq_attr('correct_option', val)},
        ],
    },
    # 37. WeakTopicMastery
    {
        'key': 'weak_topic_mastery',
        'filename': '37_weak_topic_mastery.csv',
        'category': 'assessments',
        'label_en': 'Weak Topics Mastery',
        'label_ku': 'تۆماری بابەتە لاوازەکان',
        'model': WeakTopicMastery,
        'date_attr': 'last_missed_at',
        'search_attrs': (),
        'columns': [
            ('ID', _g('id')),
            ('Student_Record_ID', _g('student_record_id')),
            ('Question_ID', _g('question_id')),
            ('Subject_ID', _g('subject_id')),
            ('Miss_Count', lambda wm: int(wm.miss_count or 0)),
            ('Practice_Correct_Streak', lambda wm: int(wm.practice_correct_streak or 0)),
            ('Is_Mastered', _b('is_mastered')),
            ('Last_Missed_At', _dt_col('last_missed_at')),
            ('Last_Practiced_At', _dt_col('last_practiced_at')),
        ],
        'filter_specs': [
            {'key': 'subject_id', 'label_en': 'Subject', 'label_ku': 'بابەت', 'type': 'subject',
             'predicate': lambda val: _flt_id_attr('subject_id', val)},
            {'key': 'student_record_id', 'label_en': 'Student / Guest', 'label_ku': 'قوتابی / میوان', 'type': 'student',
             'predicate': lambda val: _flt_id_attr('student_record_id', val)},
            {'key': 'is_mastered', 'label_en': 'Mastered', 'label_ku': 'شارەزابووە', 'type': 'bool',
             'predicate': lambda val: _flt_bool_attr('is_mastered', val)},
            {'key': 'min_miss_count', 'label_en': 'Min Miss Count', 'label_ku': 'کەمترین ژمارەی هەڵە', 'type': 'number',
             'predicate': lambda val: _flt_num_min('miss_count', val)},
        ],
    },
    # 38. LectureProgress
    {
        'key': 'lecture_progress',
        'filename': '38_lecture_progress.csv',
        'category': 'assessments',
        'label_en': 'Lecture Reading Progress & Bookmarks',
        'label_ku': 'پێشکەوتنی خوێندنەوە و نیشانەکراوەکان',
        'model': LectureProgress,
        'date_attr': 'updated_at',
        'search_attrs': (),
        'columns': [
            ('ID', _g('id')),
            ('Student_Record_ID', _g('student_record_id')),
            ('Page_ID', _g('page_id')),
            ('Subject_ID', _g('subject_id')),
            ('Is_Completed', _b('is_completed')),
            ('Is_Bookmarked', _b('is_bookmarked')),
            ('Completed_At', _dt_col('completed_at')),
            ('Updated_At', _dt_col('updated_at')),
        ],
        'filter_specs': [
            {'key': 'subject_id', 'label_en': 'Subject', 'label_ku': 'بابەت', 'type': 'subject',
             'predicate': lambda val: _flt_id_attr('subject_id', val)},
            {'key': 'page_id', 'label_en': 'Lecture', 'label_ku': 'وانە', 'type': 'page',
             'predicate': lambda val: _flt_id_attr('page_id', val)},
            {'key': 'student_record_id', 'label_en': 'Student / Guest', 'label_ku': 'قوتابی / میوان', 'type': 'student',
             'predicate': lambda val: _flt_id_attr('student_record_id', val)},
            {'key': 'is_completed', 'label_en': 'Completed Only', 'label_ku': 'تەواوکراوەکان', 'type': 'bool',
             'predicate': lambda val: _flt_bool_attr('is_completed', val)},
            {'key': 'is_bookmarked', 'label_en': 'Bookmarked Only', 'label_ku': 'نیشانەکراوەکان', 'type': 'bool',
             'predicate': lambda val: _flt_bool_attr('is_bookmarked', val)},
        ],
    },
    # 39. EmailQueueJobs
    {
        'key': 'email_queue_jobs',
        'filename': '39_email_queue_jobs.csv',
        'category': 'emails',
        'label_en': 'Async Email Queue Jobs',
        'label_ku': 'کارەکانی ڕیزی ئیمەیڵ',
        'model': EmailQueueJob,
        'date_attr': 'created_at',
        'search_attrs': ('recipient_email', 'subject', 'template_key', 'last_error'),
        'columns': [
            ('ID', _g('id')),
            ('Recipient_Email', _g('recipient_email')),
            ('Subject', _g('subject')),
            ('Text_Body', _g('text_body')),
            ('HTML_Body', _g('html_body')),
            ('Template_Key', _g('template_key')),
            ('Email_Category', lambda j: j.email_category or 'notification'),
            ('Unsubscribe_Token', _g('unsubscribe_token')),
            ('Lang', lambda j: j.lang or 'en'),
            ('Bypass_Quota', _b('bypass_quota')),
            ('Status', lambda j: j.status or 'pending'),
            ('Attempts', lambda j: int(j.attempts or 0)),
            ('Max_Retries', lambda j: int(j.max_retries or 3)),
            ('Next_Attempt_At', _dt_col('next_attempt_at')),
            ('Last_Error', _g('last_error')),
            ('Sent_At', _dt_col('sent_at')),
            ('Created_At', _dt_col('created_at')),
        ],
        'filter_specs': [
            {'key': 'status', 'label_en': 'Queue Status', 'label_ku': 'دۆخی ڕیز', 'type': 'select',
             'options': [('pending', 'Pending'), ('retry', 'Retrying'), ('dead_letter', 'Dead Letter'), ('sent', 'Sent'), ('processing', 'Processing')],
             'predicate': lambda val: _flt_eq_attr('status', val)},
            {'key': 'email_category', 'label_en': 'Category', 'label_ku': 'جۆر', 'type': 'select',
             'options': [('essential', 'Essential'), ('notification', 'Notification')],
             'predicate': lambda val: _flt_eq_attr('email_category', val)},
            {'key': 'bypass_quota', 'label_en': 'Critical / Bypass Quota', 'label_ku': 'تێپەڕاندنی پشک', 'type': 'bool',
             'predicate': lambda val: _flt_bool_attr('bypass_quota', val)},
            {'key': 'min_attempts', 'label_en': 'Min Retry Attempts', 'label_ku': 'کەمترین هەوڵدانەوە', 'type': 'number',
             'predicate': lambda val: _flt_num_min('attempts', val)},
            {'key': 'recipient_email', 'label_en': 'Recipient Contains', 'label_ku': 'وەرگر', 'type': 'text',
             'predicate': lambda val: _flt_contains_attr('recipient_email', val)},
        ],
    },
    # 40. SubjectBookmarks
    {
        'key': 'subject_bookmarks',
        'filename': '40_subject_bookmarks.csv',
        'category': 'assessments',
        'label_en': 'Portal Subject Bookmarks',
        'label_ku': 'نیشانەکردنی بابەتەکان لە پۆرتاڵ',
        'model': SubjectBookmark,
        'date_attr': 'created_at',
        'search_attrs': (),
        'columns': [
            ('ID', _g('id')),
            ('Student_Record_ID', _g('student_record_id')),
            ('Subject_ID', _g('subject_id')),
            ('Is_Locked', _b('is_locked')),
            ('Locked_By_Teacher_ID', _id_or_empty('locked_by_teacher_id')),
            ('Created_At', _dt_col('created_at')),
        ],
        'filter_specs': [
            {'key': 'student_record_id', 'label_en': 'Student / Guest', 'label_ku': 'قوتابی / میوان', 'type': 'select_dynamic',
             'dynamic_key': 'students', 'predicate': lambda val: _flt_id_attr('student_record_id', val)},
            {'key': 'subject_id', 'label_en': 'Subject', 'label_ku': 'بابەت', 'type': 'select_dynamic',
             'dynamic_key': 'subjects', 'predicate': lambda val: _flt_id_attr('subject_id', val)},
            {'key': 'is_locked', 'label_en': 'Teacher Locked', 'label_ku': 'قفڵکراو لەلایەن مامۆستا', 'type': 'bool',
             'predicate': lambda val: _flt_bool_attr('is_locked', val)},
            {'key': 'locked_by_teacher_id', 'label_en': 'Locked By Teacher', 'label_ku': 'قفڵکراو لەلایەن', 'type': 'select_dynamic',
             'dynamic_key': 'teachers', 'predicate': lambda val: _flt_id_attr('locked_by_teacher_id', val)},
        ],
    },
    # 41. Departments
    {
        'key': 'departments',
        'filename': '41_departments.csv',
        'category': 'people',
        'label_en': 'Academic Departments',
        'label_ku': 'بەشە ئەکادیمییەکان',
        'model': Department,
        'date_attr': 'created_at',
        'search_attrs': ('name_en', 'name_ku', 'description_en', 'description_ku'),
        'columns': [
            ('ID', _g('id')),
            ('Name_EN', _g('name_en')),
            ('Name_KU', _g('name_ku')),
            ('Description_EN', _g('description_en')),
            ('Description_KU', _g('description_ku')),
            ('Created_At', _dt_col('created_at')),
        ],
        'filter_specs': [
            {'key': 'missing_ku', 'label_en': 'Missing Kurdish Name', 'label_ku': 'بێ ناوی کوردی', 'type': 'bool',
             'predicate': lambda val: (lambda d: (not (d.name_ku or '').strip()) if str(val).lower() == 'true' else bool((d.name_ku or '').strip()))},
        ],
    },
]

TABLES_BY_KEY = {spec['key']: spec for spec in SELECTIVE_EXPORT_TABLES}


def _parse_iso_dt(raw, end_of_day=False):
    val = (raw or '').strip()
    if not val:
        return None
    try:
        dt = datetime.fromisoformat(val[:19])
        if end_of_day and len(val) <= 10:
            return dt + timedelta(hours=23, minutes=59, seconds=59)
        return dt
    except Exception:
        return None


def _match_column_rule(row_map, rule):
    col = (rule.get('column') or '').strip()
    op = (rule.get('op') or 'contains').strip().lower()
    expected = str(rule.get('value') if rule.get('value') is not None else '')
    if not col or col not in row_map:
        return True
    actual = row_map[col]
    actual_str = '' if actual is None else str(actual)

    if op == 'is_empty':
        return actual_str.strip() == ''
    if op == 'not_empty':
        return actual_str.strip() != ''
    if op == 'equals':
        return actual_str.strip().lower() == expected.strip().lower()
    if op == 'not_equals':
        return actual_str.strip().lower() != expected.strip().lower()
    if op == 'contains':
        return expected.strip().lower() in actual_str.lower()
    if op == 'not_contains':
        return expected.strip().lower() not in actual_str.lower()
    if op == 'starts_with':
        return actual_str.lower().startswith(expected.strip().lower())
    if op in ('gte', 'lte'):
        try:
            a_num = float(actual_str.strip())
            e_num = float(expected.strip())
            return a_num >= e_num if op == 'gte' else a_num <= e_num
        except (ValueError, TypeError):
            return False
    return True


def query_filtered_rows(table_key, filter_cfg=None, selected_columns=None):
    """
    Query and ultra-filter any of the 39 backup tables with global filters,
    table-specific deep filters, arbitrary per-column rule rows, sorting, limit,
    and column subset selection.
    Returns `(headers, rows_list, total_matched_before_limit)`.
    """
    spec = TABLES_BY_KEY.get(table_key)
    if not spec:
        return [], [], 0

    cfg = filter_cfg if isinstance(filter_cfg, dict) else {}
    all_headers = [h for h, _fn in spec['columns']]
    if selected_columns:
        chosen = [h for h in all_headers if h in set(selected_columns)]
        headers = chosen or all_headers
    else:
        headers = all_headers

    model = spec['model']
    records = model.query.order_by(model.id.asc()).all()

    # 1. Global date range filter
    date_attr = spec.get('date_attr')
    dt_from = _parse_iso_dt(cfg.get('date_from'), end_of_day=False)
    dt_to = _parse_iso_dt(cfg.get('date_to'), end_of_day=True)
    if date_attr and (dt_from or dt_to):
        filtered = []
        for obj in records:
            raw_d = getattr(obj, date_attr, None)
            if raw_d is None:
                continue
            if not isinstance(raw_d, datetime):
                raw_d = datetime(raw_d.year, raw_d.month, raw_d.day)
            if dt_from and raw_d < dt_from:
                continue
            if dt_to and raw_d > dt_to:
                continue
            filtered.append(obj)
        records = filtered

    # 2. Global keyword search
    search_q = (cfg.get('search') or '').strip().lower()
    if search_q:
        search_attrs = spec.get('search_attrs') or ()
        matched_search = []
        for obj in records:
            if search_attrs:
                blob = ' '.join(str(getattr(obj, a, '') or '') for a in search_attrs).lower()
            else:
                blob = ' '.join(str(fn(obj)) for _h, fn in spec['columns']).lower()
            if search_q in blob:
                matched_search.append(obj)
        records = matched_search

    # 3. Table-specific deep predicates
    spec_filters = cfg.get('specific') if isinstance(cfg.get('specific'), dict) else cfg
    for fdef in spec.get('filter_specs') or []:
        raw_val = spec_filters.get(fdef['key'])
        if raw_val is None or str(raw_val).strip() == '':
            continue
        pred = fdef['predicate'](str(raw_val).strip())
        records = [obj for obj in records if pred(obj)]

    # 4. Build full column dict rows + arbitrary per-column rule rows
    col_rules = [r for r in (cfg.get('column_rules') or []) if isinstance(r, dict) and r.get('column')]
    full_rows = []
    for obj in records:
        row_dict = {h: fn(obj) for h, fn in spec['columns']}
        if col_rules:
            mode = (cfg.get('column_rule_mode') or 'all').strip().lower()
            checks = [_match_column_rule(row_dict, r) for r in col_rules]
            if (any(checks) if mode == 'any' else all(checks)) is False:
                continue
        full_rows.append(row_dict)

    # 5. Sorting
    sort_by = (cfg.get('sort_by') or '').strip()
    sort_dir = (cfg.get('sort_dir') or 'asc').strip().lower()
    if sort_by in all_headers:
        def _sort_key(rmap):
            v = rmap.get(sort_by)
            if v is None or v == '':
                return (1, 0, '')
            if isinstance(v, bool):
                return (0, int(v), '')
            if isinstance(v, (int, float)):
                return (0, float(v), '')
            try:
                return (0, float(str(v)), '')
            except (ValueError, TypeError):
                return (0, 0, str(v).lower())
        full_rows.sort(key=_sort_key, reverse=(sort_dir == 'desc'))
    elif sort_dir == 'desc':
        full_rows.reverse()

    total_matched = len(full_rows)

    # 6. Limit
    raw_limit = cfg.get('limit')
    if raw_limit is not None and str(raw_limit).strip() != '':
        try:
            lim = int(raw_limit)
            if lim > 0:
                full_rows = full_rows[:lim]
        except (ValueError, TypeError):
            pass

    final_rows = [[rmap[h] for h in headers] for rmap in full_rows]
    return headers, final_rows, total_matched


def render_filtered_csv_text(headers, rows):
    """Serialize headers & rows into UTF-8-SIG CSV matching StatInfoPRO export format."""
    buf = io.StringIO()
    buf.write('\ufeff')
    writer = csv.writer(buf, quoting=csv.QUOTE_ALL)
    writer.writerow(headers)
    for r in rows:
        writer.writerow(r)
    return buf.getvalue()


def build_selective_export_bundle(tables_payload):
    """
    Build export bytes for 1 table (raw CSV) or multiple tables (ZIP).
    `tables_payload`: list of dicts `{key, columns, filters}`
    Returns `(file_bytes, filename, mimetype, stats_summary)`.
    """
    entries = []
    for item in (tables_payload or []):
        if not isinstance(item, dict):
            continue
        tkey = (item.get('key') or '').strip()
        spec = TABLES_BY_KEY.get(tkey)
        if not spec:
            continue
        headers, rows, total_matched = query_filtered_rows(
            tkey,
            filter_cfg=item.get('filters') or {},
            selected_columns=item.get('columns') or None,
        )
        csv_text = render_filtered_csv_text(headers, rows)
        entries.append({
            'key': tkey,
            'filename': spec['filename'],
            'row_count': len(rows),
            'total_matched': total_matched,
            'column_count': len(headers),
            'csv_text': csv_text,
        })

    if not entries:
        return None, None, None, []

    ts = datetime.utcnow().strftime('%Y%m%d_%H%M%S')
    if len(entries) == 1:
        one = entries[0]
        base = one['filename'].replace('.csv', '')
        out_name = f"{base}_filtered_{ts}.csv"
        return one['csv_text'].encode('utf-8'), out_name, 'text/csv; charset=utf-8', entries

    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, 'w', zipfile.ZIP_DEFLATED) as zf:
        for e in entries:
            zf.writestr(e['filename'], e['csv_text'])
    out_name = f"statinfopro_selective_export_{ts}.zip"
    return zbuf.getvalue(), out_name, 'application/zip', entries


def build_selective_export_metadata(lang='en'):
    """Build JSON-serializable schema & live DB reference dropdowns for Selective Export UI."""
    try:
        lang = get_locale().language
    except Exception:
        pass

    subjects_opts = [
        {'value': str(s.id), 'label': s.display_name(lang)}
        for s in Subject.query.order_by(Subject.name.asc()).all()
    ]
    teachers_opts = [
        {'value': str(u.id), 'label': f"{u.display_name(lang)} ({u.email})"}
        for u in User.query.order_by(User.username.asc()).all()
    ]
    students_opts = [
        {'value': str(s.id), 'label': f"{s.display_name(lang)} [{s.student_code}]"}
        for s in Student.query.order_by(Student.name_en.asc()).all()
    ]
    pages_opts = [
        {'value': str(p.id), 'label': p.display_title(lang)}
        for p in Page.query.order_by(Page.id.asc()).all()
    ]
    priv_opts = [
        {'value': str(pe.id), 'label': pe.display_title(lang)}
        for pe in PrivateExam.query.order_by(PrivateExam.id.desc()).all()
    ]
    dept_opts = [
        {'value': str(d.id), 'label': d.display_name(lang)}
        for d in Department.query.order_by(Department.name_en.asc()).all()
    ]

    dynamic_options = {
        'subject': subjects_opts,
        'teacher': teachers_opts,
        'student': students_opts,
        'page': pages_opts,
        'private_exam': priv_opts,
        'department': dept_opts,
    }

    tables_meta = []
    for spec in SELECTIVE_EXPORT_TABLES:
        flt_list = []
        for f in (spec.get('filter_specs') or []):
            ftype = f['type']
            opts = []
            if ftype == 'select':
                opts = [{'value': v, 'label': lbl} for v, lbl in f['options']]
            elif ftype == 'bool':
                opts = [
                    {'value': 'true', 'label': 'Yes / True'},
                    {'value': 'false', 'label': 'No / False'},
                ]
            elif ftype in dynamic_options:
                opts = dynamic_options[ftype]
            flt_list.append({
                'key': f['key'],
                'label_en': f['label_en'],
                'label_ku': f['label_ku'],
                'type': 'select' if (ftype in ('select', 'bool') or ftype in dynamic_options) else ftype,
                'options': opts,
            })

        tables_meta.append({
            'key': spec['key'],
            'filename': spec['filename'],
            'category': spec['category'],
            'label_en': spec['label_en'],
            'label_ku': spec['label_ku'],
            'has_date': bool(spec.get('date_attr')),
            'columns': [h for h, _fn in spec['columns']],
            'filters': flt_list,
        })

    return {
        'categories': EXPORT_CATEGORIES,
        'tables': tables_meta,
    }
