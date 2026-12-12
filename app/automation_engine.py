import html
import json
from datetime import datetime, timedelta

from flask import current_app

from app import db
from app.models import (
    AdminNotification, AutomationRule, GuestAccount, PortalNotification,
    Student, Subject, SubjectTeacher, TeacherNotification, User
)

TRIGGER_DEFINITIONS = {
    'exam_submitted': {
        'label_en': 'Exam or Quiz Submitted',
        'label_ku': 'تاقیکردنەوە یان کویز نێردرا',
        'fields': [
            'score', 'correct_count', 'total_questions', 'subject_id',
            'subject_name', 'exam_type', 'taker_type', 'taker_name',
            'taker_email', 'taker_gender',
        ],
        'placeholders': '{actor_name}, {score}, {correct_count}, {total_questions}, {subject_name}, {exam_type}, {taker_type}, {taker_gender}',
        'sample_payload': {
            'score': 94,
            'correct_count': 19,
            'total_questions': 20,
            'subject_id': 1,
            'subject_name': 'Applied Statistics',
            'exam_type': 'final',
            'taker_type': 'student',
            'taker_name': 'Ari Student',
            'actor_name': 'Ari Student',
            'taker_email': 'ari@example.com',
            'actor_email': 'ari@example.com',
            'taker_gender': 'male',
        },
    },
    'comment_posted': {
        'label_en': 'Lecture Comment Posted',
        'label_ku': 'لێدوان لەسەر وانە بڵاوکرایەوە',
        'fields': [
            'author_name', 'author_email', 'author_type',
            'subject_id', 'subject_name', 'lesson_title', 'comment_text',
        ],
        'placeholders': '{author_name}, {author_type}, {subject_name}, {lesson_title}, {comment_text}',
        'sample_payload': {
            'author_name': 'Sara Visitor',
            'actor_name': 'Sara Visitor',
            'author_email': 'sara@example.com',
            'actor_email': 'sara@example.com',
            'author_type': 'guest',
            'subject_id': 1,
            'subject_name': 'Applied Statistics',
            'lesson_title': 'Probability Basics',
            'comment_text': 'Can we review Question 3?',
        },
    },
    'comment_replied': {
        'label_en': 'Comment Replied by Staff',
        'label_ku': 'وەڵامی لێدوان لەلایەن ستافەوە',
        'fields': [
            'replier_name', 'author_name', 'author_email',
            'subject_id', 'subject_name', 'lesson_title', 'reply_text',
        ],
        'placeholders': '{replier_name}, {author_name}, {subject_name}, {lesson_title}, {reply_text}',
        'sample_payload': {
            'replier_name': 'Prof. Hana',
            'author_name': 'Sara Visitor',
            'actor_name': 'Sara Visitor',
            'author_email': 'sara@example.com',
            'actor_email': 'sara@example.com',
            'subject_id': 1,
            'subject_name': 'Applied Statistics',
            'lesson_title': 'Probability Basics',
            'reply_text': 'Yes, check Slide 5!',
        },
    },
    'feedback_submitted': {
        'label_en': 'Footer Feedback Submitted',
        'label_ku': 'فیدباک لە خوارەوەی پەڕە نێردرا',
        'fields': [
            'author_name', 'author_email', 'actor_type',
            'source_page', 'feedback_text',
        ],
        'placeholders': '{author_name}, {actor_type}, {source_page}, {feedback_text}',
        'sample_payload': {
            'author_name': 'Dara Guest',
            'actor_name': 'Dara Guest',
            'author_email': 'dara@example.com',
            'actor_email': 'dara@example.com',
            'actor_type': 'guest',
            'source_page': '/about',
            'feedback_text': 'Urgent: formula spacing issue on mobile.',
        },
    },
    'feedback_replied': {
        'label_en': 'Admin Replied to Feedback',
        'label_ku': 'بەڕێوەبەر وەڵامی فیدباکی دایەوە',
        'fields': ['author_name', 'admin_name', 'feedback_text', 'admin_reply'],
        'placeholders': '{author_name}, {admin_name}, {feedback_text}, {admin_reply}',
        'sample_payload': {
            'author_name': 'Dara Guest',
            'actor_name': 'Dara Guest',
            'author_email': 'dara@example.com',
            'actor_email': 'dara@example.com',
            'admin_name': 'Admin',
            'feedback_text': 'Formula display question',
            'admin_reply': 'Fixed cleanly!',
        },
    },
    'teacher_request_submitted': {
        'label_en': 'Teacher Signup Application Submitted',
        'label_ku': 'داواکاری بوون بە مامۆستا نێردرا',
        'fields': ['name_en', 'name_ku', 'email', 'gender', 'reason', 'reason_ku'],
        'placeholders': '{name_en}, {name_ku}, {email}, {gender}, {reason}, {reason_ku}',
        'sample_payload': {
            'name_en': 'Dr. Azad',
            'name_ku': 'د. ئازاد',
            'actor_name': 'Dr. Azad',
            'email': 'azad@example.com',
            'actor_email': 'azad@example.com',
            'gender': 'male',
            'reason': 'Teaching Biostatistics',
            'reason_ku': 'وانەوتنەوەی ئاماری زیندەیی',
        },
    },
    'student_created': {
        'label_en': 'New Student Created',
        'label_ku': 'قوتابی نوێ دروست کرا',
        'fields': [
            'name_en', 'name_ku', 'email', 'department_en',
            'department_ku', 'student_code', 'creator_name',
        ],
        'placeholders': '{name_en}, {name_ku}, {email}, {department_en}, {student_code}, {creator_name}',
        'sample_payload': {
            'name_en': 'Naza Student',
            'name_ku': 'نازا',
            'actor_name': 'Naza Student',
            'email': 'naza@example.com',
            'actor_email': 'naza@example.com',
            'department_en': 'Statistics',
            'department_ku': 'ئامار',
            'student_code': 'STU90812',
            'creator_name': 'Prof. Hana',
        },
    },
    'guest_registered': {
        'label_en': 'Verified Guest Account Registered',
        'label_ku': 'هەژماری میوانی دڵنیاکراو تۆمار کرا',
        'fields': ['name', 'email', 'guest_code', 'source'],
        'placeholders': '{name}, {email}, {guest_code}, {source}',
        'sample_payload': {
            'name': 'Zana Guest',
            'actor_name': 'Zana Guest',
            'email': 'zana@example.com',
            'actor_email': 'zana@example.com',
            'guest_code': 'GST90123',
            'source': 'portal_signup',
        },
    },
    'portal_message_sent': {
        'label_en': 'Portal Message / Change Request Sent',
        'label_ku': 'پەیامی پۆرتاڵ / داواکاری گۆڕانکاری نێردرا',
        'fields': ['sender_name', 'sender_type', 'request_kind', 'title', 'message', 'teacher_id'],
        'placeholders': '{sender_name}, {sender_type}, {request_kind}, {title}, {message}',
        'sample_payload': {
            'sender_name': 'Ari Student',
            'actor_name': 'Ari Student',
            'sender_type': 'student',
            'request_kind': 'account_change_request',
            'title': 'Update Department',
            'message': 'Please update department to Data Science.',
            'teacher_id': 2,
        },
    },
    'server_error_500': {
        'label_en': 'Server 500 Crash Captured',
        'label_ku': 'هەڵەی سێرڤەر (500) تۆمار کرا',
        'fields': ['ref_code', 'error_type', 'request_path', 'request_method', 'hit_count'],
        'placeholders': '{ref_code}, {error_type}, {request_path}, {request_method}, {hit_count}',
        'sample_payload': {
            'ref_code': 'ERR-20261210-ABCD',
            'error_type': 'ZeroDivisionError',
            'request_path': '/subject/stats',
            'request_method': 'GET',
            'hit_count': 1,
        },
    },
    'guest_promoted': {
        'label_en': 'Guest Promoted to Student',
        'label_ku': 'گۆڕینی میوان بۆ قوتابی',
        'fields': ['name', 'email', 'code', 'teacher_name', 'department_en', 'department_ku'],
        'placeholders': '{name}, {email}, {code}, {teacher_name}, {department_en}, {department_ku}',
        'sample_payload': {
            'name': 'Zana Ali',
            'actor_name': 'Zana Ali',
            'email': 'zana@example.com',
            'actor_email': 'zana@example.com',
            'code': 'STU90812',
            'teacher_name': 'Prof. Hana',
            'department_en': 'Statistics',
            'department_ku': 'ئامار',
        },
    },
    'student_teacher_assigned': {
        'label_en': 'Student Assigned to New Teacher',
        'label_ku': 'زیادکردنی قوتابی بۆ مامۆستای نوێ',
        'fields': ['name', 'email', 'code', 'teacher_name'],
        'placeholders': '{name}, {email}, {code}, {teacher_name}',
        'sample_payload': {
            'name': 'Naza Student',
            'actor_name': 'Naza Student',
            'email': 'naza@example.com',
            'actor_email': 'naza@example.com',
            'code': 'STU90812',
            'teacher_name': 'Prof. Hana',
        },
    },
}

OPERATOR_DEFINITIONS = [
    ('eq', 'equals (=)', 'یەکسانە بە (=)'),
    ('neq', 'does not equal (!=)', 'یەکسان نییە بە (!=)'),
    ('gte', 'greater than or equal (>=)', 'گەورەتر یان یەکسان (>=)'),
    ('lte', 'less than or equal (<=)', 'بچووکتر یان یەکسان (<=)'),
    ('gt', 'greater than (>)', 'گەورەتر لە (>)'),
    ('lt', 'less than (<)', 'بچووکتر لە (<)'),
    ('contains', 'contains', 'تێیدایە'),
    ('not_contains', 'does not contain', 'تێیدا نییە'),
    ('is_true', 'is true', 'ڕاستە (True)'),
    ('is_false', 'is false', 'هەڵەیە (False)'),
]

CHANNEL_LABELS = {
    'both': {'en': 'Email + Dashboard Alert', 'ku': 'ئیمەیڵ + ئاگادارکردنەوەی داشبۆرد'},
    'email': {'en': 'Email Only', 'ku': 'تەنها ئیمەیڵ'},
    'in_app': {'en': 'Dashboard Alert Only', 'ku': 'تەنها ئاگادارکردنەوەی داشبۆرد'},
}

RECIPIENT_LABELS = {
    'all_admins': {'en': 'All Administrators', 'ku': 'هەموو بەڕێوەبەران'},
    'actor': {'en': 'Triggering User (Guest / Student / Staff)', 'ku': 'بەکارهێنەری ئەنجامدەر (میوان / قوتابی / ستاف)'},
    'subject_teachers': {'en': 'Subject Teacher(s)', 'ku': 'مامۆستا(کان)ی بابەت'},
    'all_teachers': {'en': 'All Teachers', 'ku': 'هەموو مامۆستایان'},
    'custom_email': {'en': 'Custom Email Addresses', 'ku': 'ناونیشانی ئیمەیڵی دیاریکراو'},
}

FIELD_METADATA = {
    'score': {
        'label_en': 'Exam Score (%)',
        'label_ku': 'نمرەی تاقیکردنەوە (%)',
        'type': 'number',
        'placeholder_en': 'e.g. 90',
        'placeholder_ku': 'نموونە: 90',
    },
    'correct_count': {
        'label_en': 'Correct Answers',
        'label_ku': 'وەڵامە ڕاستەکان',
        'type': 'number',
        'placeholder_en': 'e.g. 15',
        'placeholder_ku': 'نموونە: 15',
    },
    'total_questions': {
        'label_en': 'Total Questions',
        'label_ku': 'کۆی پرسیارەکان',
        'type': 'number',
        'placeholder_en': 'e.g. 20',
        'placeholder_ku': 'نموونە: 20',
    },
    'subject_id': {
        'label_en': 'Subject',
        'label_ku': 'بابەت',
        'type': 'subject',
    },
    'subject_name': {
        'label_en': 'Subject Name',
        'label_ku': 'ناوی بابەت',
        'type': 'text',
        'placeholder_en': 'e.g. Applied Statistics',
        'placeholder_ku': 'نموونە: ئاماری کارپێکراو',
    },
    'exam_type': {
        'label_en': 'Exam Type',
        'label_ku': 'جۆری تاقیکردنەوە',
        'type': 'select',
        'options': [
            {'value': 'final', 'label_en': 'Final Exam', 'label_ku': 'تاقیکردنەوەی کۆتایی'},
            {'value': 'quiz', 'label_en': 'Lecture Quiz', 'label_ku': 'کویزی وانە'},
            {'value': 'private', 'label_en': 'Hidden Exam', 'label_ku': 'تاقیکردنەوەی شاراوە'},
        ],
    },
    'taker_type': {
        'label_en': 'Participant Role',
        'label_ku': 'ڕۆڵی بەشداربوو',
        'type': 'select',
        'options': [
            {'value': 'student', 'label_en': 'Student', 'label_ku': 'قوتابی'},
            {'value': 'guest', 'label_en': 'Guest', 'label_ku': 'میوان'},
            {'value': 'staff', 'label_en': 'Staff', 'label_ku': 'ستاف'},
        ],
    },
    'taker_name': {
        'label_en': 'Participant Name',
        'label_ku': 'ناوی بەشداربوو',
        'type': 'text',
    },
    'taker_email': {
        'label_en': 'Participant Email',
        'label_ku': 'ئیمەیڵی بەشداربوو',
        'type': 'text',
    },
    'taker_gender': {
        'label_en': 'Participant Gender',
        'label_ku': 'ڕەگەزی بەشداربوو',
        'type': 'select',
        'options': [
            {'value': 'male', 'label_en': 'Male', 'label_ku': 'نێر'},
            {'value': 'female', 'label_en': 'Female', 'label_ku': 'مێ'},
        ],
    },
    'author_name': {
        'label_en': 'Author Name',
        'label_ku': 'ناوی نووسەر',
        'type': 'text',
    },
    'author_email': {
        'label_en': 'Author Email',
        'label_ku': 'ئیمەیڵی نووسەر',
        'type': 'text',
    },
    'author_type': {
        'label_en': 'Author Role',
        'label_ku': 'ڕۆڵی نووسەر',
        'type': 'select',
        'options': [
            {'value': 'student', 'label_en': 'Student', 'label_ku': 'قوتابی'},
            {'value': 'guest', 'label_en': 'Guest', 'label_ku': 'میوان'},
            {'value': 'staff', 'label_en': 'Staff', 'label_ku': 'ستاف'},
        ],
    },
    'lesson_title': {
        'label_en': 'Lesson Title',
        'label_ku': 'ناونیشانی وانە',
        'type': 'text',
    },
    'comment_text': {
        'label_en': 'Comment Text',
        'label_ku': 'دەقی لێدوان',
        'type': 'text',
        'placeholder_en': 'keyword to match...',
        'placeholder_ku': 'وشەی سەرەکی...',
    },
    'replier_name': {
        'label_en': 'Replier Name',
        'label_ku': 'ناوی وەڵامدەرەوە',
        'type': 'text',
    },
    'reply_text': {
        'label_en': 'Reply Text',
        'label_ku': 'دەقی وەڵام',
        'type': 'text',
    },
    'actor_type': {
        'label_en': 'Sender Role',
        'label_ku': 'ڕۆڵی نێرەر',
        'type': 'select',
        'options': [
            {'value': 'student', 'label_en': 'Student', 'label_ku': 'قوتابی'},
            {'value': 'guest', 'label_en': 'Guest', 'label_ku': 'میوان'},
            {'value': 'staff', 'label_en': 'Staff', 'label_ku': 'ستاف'},
        ],
    },
    'source_page': {
        'label_en': 'Source Page URL',
        'label_ku': 'لینکی پەڕەی سەرچاوە',
        'type': 'text',
        'placeholder_en': 'e.g. /about',
        'placeholder_ku': 'نموونە: /about',
    },
    'feedback_text': {
        'label_en': 'Feedback Message',
        'label_ku': 'دەقی فیدباک',
        'type': 'text',
        'placeholder_en': 'e.g. urgent',
        'placeholder_ku': 'نموونە: بەپەلە',
    },
    'admin_name': {
        'label_en': 'Admin Name',
        'label_ku': 'ناوی بەڕێوەبەر',
        'type': 'text',
    },
    'admin_reply': {
        'label_en': 'Admin Reply Text',
        'label_ku': 'وەڵامی بەڕێوەبەر',
        'type': 'text',
    },
    'name_en': {
        'label_en': 'Full Name (English)',
        'label_ku': 'ناوی تەواو (ئینگلیزی)',
        'type': 'text',
    },
    'name_ku': {
        'label_en': 'Full Name (Kurdish)',
        'label_ku': 'ناوی تەواو (کوردی)',
        'type': 'text',
    },
    'email': {
        'label_en': 'Email Address',
        'label_ku': 'ناونیشانی ئیمەیڵ',
        'type': 'text',
    },
    'gender': {
        'label_en': 'Gender',
        'label_ku': 'ڕەگەز',
        'type': 'select',
        'options': [
            {'value': 'male', 'label_en': 'Male', 'label_ku': 'نێر'},
            {'value': 'female', 'label_en': 'Female', 'label_ku': 'مێ'},
        ],
    },
    'reason': {
        'label_en': 'Application Reason',
        'label_ku': 'هۆکاری داواکاری',
        'type': 'text',
    },
    'department_en': {
        'label_en': 'Department (English)',
        'label_ku': 'بەش (ئینگلیزی)',
        'type': 'text',
    },
    'department_ku': {
        'label_en': 'Department (Kurdish)',
        'label_ku': 'بەش (کوردی)',
        'type': 'text',
    },
    'student_code': {
        'label_en': 'Student Code',
        'label_ku': 'کۆدی قوتابی',
        'type': 'text',
    },
    'creator_name': {
        'label_en': 'Created By Staff',
        'label_ku': 'دروستکراو لەلایەن',
        'type': 'text',
    },
    'name': {
        'label_en': 'Full Name',
        'label_ku': 'ناوی تەواو',
        'type': 'text',
    },
    'guest_code': {
        'label_en': 'Guest Code',
        'label_ku': 'کۆدی میوان',
        'type': 'text',
    },
    'source': {
        'label_en': 'Registration Source',
        'label_ku': 'سەرچاوەی تۆمارکردن',
        'type': 'select',
        'options': [
            {'value': 'portal_signup', 'label_en': 'Portal Sign Up', 'label_ku': 'تۆمارکردنی پۆرتاڵ'},
            {'value': 'comment', 'label_en': 'Comment', 'label_ku': 'لێدوان'},
            {'value': 'exam', 'label_en': 'Exam', 'label_ku': 'تاقیکردنەوە'},
            {'value': 'feedback', 'label_en': 'Feedback', 'label_ku': 'فیدباک'},
        ],
    },
    'sender_name': {
        'label_en': 'Sender Name',
        'label_ku': 'ناوی نێرەر',
        'type': 'text',
    },
    'sender_type': {
        'label_en': 'Sender Role',
        'label_ku': 'ڕۆڵی نێرەر',
        'type': 'select',
        'options': [
            {'value': 'student', 'label_en': 'Student', 'label_ku': 'قوتابی'},
            {'value': 'guest', 'label_en': 'Guest', 'label_ku': 'میوان'},
            {'value': 'staff', 'label_en': 'Staff', 'label_ku': 'ستاف'},
        ],
    },
    'request_kind': {
        'label_en': 'Message Type',
        'label_ku': 'جۆری پەیام',
        'type': 'select',
        'options': [
            {'value': 'teacher_question', 'label_en': 'Question for Teacher', 'label_ku': 'پرسیار بۆ مامۆستا'},
            {'value': 'account_change_request', 'label_en': 'Account Change Request', 'label_ku': 'داواکاری گۆڕانکاری هەژمار'},
        ],
    },
    'title': {
        'label_en': 'Message Title',
        'label_ku': 'ناونیشانی پەیام',
        'type': 'text',
    },
    'message': {
        'label_en': 'Message Text',
        'label_ku': 'دەقی پەیام',
        'type': 'text',
    },
    'teacher_id': {
        'label_en': 'Teacher ID',
        'label_ku': 'ئایدی مامۆستا',
        'type': 'number',
    },
    'ref_code': {
        'label_en': 'Error Reference Code',
        'label_ku': 'کۆدی ئاماژەی هەڵە',
        'type': 'text',
    },
    'error_type': {
        'label_en': 'Error Type',
        'label_ku': 'جۆری هەڵە',
        'type': 'text',
        'placeholder_en': 'e.g. ZeroDivisionError',
        'placeholder_ku': 'نموونە: ZeroDivisionError',
    },
    'request_path': {
        'label_en': 'Request URL Path',
        'label_ku': 'ڕێڕەوی داواکاری URL',
        'type': 'text',
        'placeholder_en': 'e.g. /subject/',
        'placeholder_ku': 'نموونە: /subject/',
    },
    'request_method': {
        'label_en': 'HTTP Method',
        'label_ku': 'شێوازی داواکاری HTTP',
        'type': 'select',
        'options': [
            {'value': 'GET', 'label_en': 'GET', 'label_ku': 'GET'},
            {'value': 'POST', 'label_en': 'POST', 'label_ku': 'POST'},
        ],
    },
    'hit_count': {
        'label_en': 'Occurrence Count',
        'label_ku': 'ژمارەی دووبارەبوونەوە',
        'type': 'number',
        'placeholder_en': 'e.g. 5',
        'placeholder_ku': 'نموونە: 5',
    },
    'code': {
        'label_en': 'Account Code',
        'label_ku': 'کۆدی هەژمار',
        'type': 'text',
    },
    'teacher_name': {
        'label_en': 'Teacher Name',
        'label_ku': 'ناوی مامۆستا',
        'type': 'text',
    },
}


def build_automation_ui_metadata(subjects=None):
    """Build JSON-serializable bilingual UI metadata for the IF-THEN automation builder."""
    fields_copy = {}
    for k, v in FIELD_METADATA.items():
        entry = dict(v)
        if 'options' in v:
            entry['options'] = [dict(opt) for opt in v['options']]
        fields_copy[k] = entry

    subject_opts = []
    for s in (subjects or []):
        subject_opts.append({
            'value': str(s.id),
            'label_en': s.name,
            'label_ku': s.name_kurdish or s.name,
        })
    fields_copy['subject_id']['options'] = subject_opts

    return {
        'triggers': TRIGGER_DEFINITIONS,
        'operators': OPERATOR_DEFINITIONS,
        'fields': fields_copy,
        'channels': CHANNEL_LABELS,
        'recipients': RECIPIENT_LABELS,
        'placeholder_catalog': build_placeholder_catalog(),
    }


PLACEHOLDER_DESCRIPTIONS = {
    'actor_name': ('Person Name (Actor)', 'ناوی ئەنجامدەر', 'Full display name of whoever triggered the event.', 'ناوی تەواوی ئەو کەسەی ڕووداوەکەی ئەنجامداوە.', 'Always available when a person triggers an event; missing on system-level 500 crashes.', 'هەمیشە هەیە کاتێک کەسێک ڕووداوێک دەکات؛ لە هەڵەی سێرڤەری 500دا نییە.'),
    'site_name': ('Website Name', 'ناوی ماڵپەڕ', 'Platform sender name configured in Mail Settings (default StatInfoPRO).', 'ناوی ماڵپەڕ لە ڕێکخستنی ئیمەیڵ.', 'Available on ALL events globally.', 'لە هەموو ڕووداوەکاندا هەیە.'),
    'event_name': ('Trigger Label', 'ناوی ڕووداو', 'Human-readable name of the trigger event that fired.', 'ناوی ڕووداوە خۆکارەکە.', 'Available on ALL events globally.', 'لە هەموو ڕووداوەکاندا هەیە.'),
    'score': ('Exam Score (%)', 'نمرەی تاقیکردنەوە', 'Percentage score achieved (0-100) on an exam or quiz.', 'نمرەی سەدی (0-100) لە تاقیکردنەوەدا.', 'Only sent on Exam / Quiz Submitted because non-exam events have no exam score.', 'تەنها لە ناردنی تاقیکردنەوەدا هەیە چونکە ڕووداوەکانی تر نمرەیان نییە.'),
    'correct_count': ('Correct Answers', 'وەڵامە ڕاستەکان', 'Number of questions answered correctly.', 'ژمارەی وەڵامە ڕاستەکان.', 'Only sent on Exam / Quiz Submitted.', 'تەنها لە تاقیکردنەوەدا هەیە.'),
    'total_questions': ('Total Questions', 'کۆی پرسیارەکان', 'Total number of questions on that assessment.', 'کۆی پرسیارەکانی تاقیکردنەوەکە.', 'Only sent on Exam / Quiz Submitted.', 'تەنها لە تاقیکردنەوەدا هەیە.'),
    'subject_name': ('Subject Title', 'ناوی بابەت', 'Name of the Subject/Course related to the exam or comment.', 'ناوی ئەو بابەتەی پەیوەستە بە تاقیکردنەوە یان لێدوانەکە.', 'Only sent on Exam and Comment events tied to a Subject.', 'تەنها لە تاقیکردنەوە و لێدواندا هەیە.'),
    'exam_type': ('Assessment Type', 'جۆری تاقیکردنەوە', 'Identifies final exam, lecture quiz, or hidden private exam.', 'دیاریدەکات تاقیکردنەوەی کۆتایی، کویز، یان شاراوەیە.', 'Only sent on Exam / Quiz Submitted.', 'تەنها لە تاقیکردنەوەدا هەیە.'),
    'taker_type': ('Participant Role', 'جۆری تاقیکەرەوە', 'Whether the exam taker was a Student, Guest, or Staff.', 'ئایا تاقیکەرەوە قوتابی بوو یان میوان.', 'Only sent on Exam / Quiz Submitted.', 'تەنها لە تاقیکردنەوەدا هەیە.'),
    'taker_gender': ('Participant Gender', 'ڕەگەزی تاقیکەرەوە', 'Recorded gender of the exam participant.', 'ڕەگەزی تاقیکەرەوەکە.', 'Only sent on Exam / Quiz Submitted.', 'تەنها لە تاقیکردنەوەدا هەیە.'),
    'author_name': ('Author Name', 'ناوی نووسەر', 'Name of the person who posted the comment or feedback.', 'ناوی ئەو کەسەی لێدوان یان فیدباکی نووسیوە.', 'Only available on Comment and Feedback events.', 'تەنها لە لێدوان و فیدباکدا هەیە.'),
    'author_type': ('Author Account Type', 'جۆری هەژماری نووسەر', 'Whether the commenter is a guest, student, or teacher.', 'ئایا نووسەر میوانە، قوتابییە، یان مامۆستا.', 'Only available on New Lecture Comment Posted.', 'تەنها لە لێدوانی وانەدا هەیە.'),
    'lesson_title': ('Lecture Title', 'ناونیشانی وانە', 'Title of the lecture page where the comment was posted.', 'ناونیشانی ئەو وانەیەی لێدوانەکەی تێدایە.', 'Only available on Comment and Comment Reply events.', 'تەنها لە لێدوان و وەڵامی لێدواندا هەیە.'),
    'comment_text': ('Comment Body', 'دەقی لێدوان', 'Exact text written by the student/guest/teacher.', 'ئەو دەقەی لە لێدوانەکەدا نووسراوە.', 'Only available on New Lecture Comment Posted.', 'تەنها لە لێدوانی وانەدا هەیە.'),
    'replier_name': ('Replier Name', 'ناوی وەڵامدەرەوە', 'Name of the Teacher or Admin who replied to a comment.', 'ناوی ئەو مامۆستا یان بەڕێوەبەرەی وەڵامی داوەتەوە.', 'Only available on Teacher/Admin Replied to Comment.', 'تەنها لە وەڵامی لێدواندا هەیە.'),
    'reply_text': ('Reply Body', 'دەقی وەڵام', 'Reply text written by the Teacher or Admin.', 'دەقی وەڵامدانەوەکە.', 'Only available on Teacher/Admin Replied to Comment.', 'تەنها لە وەڵامی لێدواندا هەیە.'),
    'source_page': ('Source URL', 'پەڕەی سەرچاوە', 'URL path from which user feedback was sent.', 'ئەو پەڕەیەی فیدباکەکەی لێ نێردراوە.', 'Only available on Footer Feedback Submitted.', 'تەنها لە ناردنی فیدباکدا هەیە.'),
    'feedback_text': ('Feedback Message', 'دەقی فیدباک', 'User feedback body sent via the Feedback form.', 'ناوەڕۆکی فیدباکی بەکارهێنەر.', 'Only available on Feedback Submitted & Replied events.', 'تەنها لە فیدباکدا هەیە.'),
    'admin_name': ('Admin Name', 'ناوی بەڕێوەبەر', 'Name of the Administrator who replied to user feedback.', 'ناوی ئەو بەڕێوەبەرەی وەڵامی فیدباکی داوەتەوە.', 'Only available on Admin Replied to Feedback.', 'تەنها لە وەڵامی فیدباکدا هەیە.'),
    'admin_reply': ('Admin Reply Body', 'وەڵامی بەڕێوەبەر', 'Reply text sent by the Administrator.', 'دەقی وەڵامی بەڕێوەبەر.', 'Only available on Admin Replied to Feedback.', 'تەنها لە وەڵامی فیدباکدا هەیە.'),
    'name_en': ('English Name', 'ناوی ئینگلیزی', 'Full English name of applicant or new student.', 'ناوی تەواوی ئینگلیزی.', 'Only provided when creating a Student or applying as a Teacher.', 'تەنها لە دروستکردنی قوتابی یان داواکاری مامۆستادا هەیە.'),
    'name_ku': ('Kurdish Name', 'ناوی کوردی', 'Full Kurdish name of applicant or new student.', 'ناوی تەواوی کوردی.', 'Only provided on Student Created & Teacher Application.', 'تەنها لە دروستکردنی قوتابی یان داواکاری مامۆستادا هەیە.'),
    'email': ('Email Address', 'ناونیشانی ئیمەیڵ', 'Account email address associated with the application/user.', 'ئیمەیڵی هەژمارەکە.', 'Only populated on account onboarding, teacher application, promotion, or assignment.', 'تەنها لە تۆمارکردن و بەرزکردنەوە و داواکاری مامۆستادا هەیە.'),
    'gender': ('Gender', 'ڕەگەز', 'Selected gender on Teacher Application.', 'ڕەگەزی پێشکەشکار.', 'Only populated on Teacher Signup Application Submitted.', 'تەنها لە داواکاری بوون بە مامۆستادا هەیە.'),
    'reason': ('Application Purpose (EN)', 'مەبەستی داواکاری (EN)', 'English explanation for wanting a Teacher account.', 'مەبەستی داواکاری بە ئینگلیزی.', 'Only populated on Teacher Signup Application Submitted.', 'تەنها لە داواکاری بوون بە مامۆستادا هەیە.'),
    'reason_ku': ('Application Purpose (KU)', 'مەبەستی داواکاری (KU)', 'Kurdish explanation submitted on Teacher Application.', 'مەبەستی داواکاری بە کوردی.', 'Only populated on Teacher Signup Application Submitted.', 'تەنها لە داواکاری بوون بە مامۆستادا هەیە.'),
    'department_en': ('Department (EN)', 'بەش (EN)', 'Academic department name in English.', 'ناوی بەش بە ئینگلیزی.', 'Only available on Student Created & Guest Promoted events.', 'تەنها لە دروستکردنی قوتابی و بەرزکردنەوەی میواندا هەیە.'),
    'department_ku': ('Department (KU)', 'بەش (KU)', 'Academic department name in Kurdish.', 'ناوی بەش بە کوردی.', 'Only available on Guest Promoted to Student.', 'تەنها لە بەرزکردنەوەی میوان بۆ قوتابیدا هەیە.'),
    'student_code': ('8-Char Student Code', 'کۆدی ٨ پیتی قوتابی', 'Unique access code generated when creating a new student.', 'کۆدی تایبەتی قوتابی.', 'Only populated on New Student Created (use {code} on promotion/assignment).', 'تەنها لە دروستکردنی قوتابیدا هەیە.'),
    'creator_name': ('Creator Staff Name', 'ناوی دروستکەر', 'Teacher or Admin who created the student record.', 'ئەو مامۆستا یان بەڕێوەبەرەی قوتابییەکەی دروست کردووە.', 'Only populated on New Student Created.', 'تەنها لە دروستکردنی قوتابیدا هەیە.'),
    'name': ('Person Full Name', 'ناوی تەواو', 'Account display name on Guest registration, promotion, or assignment.', 'ناوی هەژمارەکە.', 'Provided on Guest Registered, Guest Promoted, and Student Assigned.', 'تەنها لە تۆمارکردنی میوان و بەرزکردنەوە و زیادکردنی مامۆستادا هەیە.'),
    'guest_code': ('8-Char Guest Code', 'کۆدی ٨ پیتی میوان', 'Unique 8-char code issued to a new Guest account.', 'کۆدی تایبەتی میوان.', 'Only populated on Verified Guest Account Registered.', 'تەنها لە تۆمارکردنی میواندا هەیە.'),
    'source': ('Registration Source', 'سەرچاوەی تۆمارکردن', 'How the guest registered (e.g. portal_signup).', 'شێوازی تۆماربوونی میوان.', 'Only populated on Verified Guest Account Registered.', 'تەنها لە تۆمارکردنی میواندا هەیە.'),
    'sender_name': ('Sender Name', 'ناوی نێرەر', 'Student or Guest sending a portal message.', 'ناوی نێرەری پەیامی پۆرتاڵ.', 'Only populated on Portal Message / Change Request Sent.', 'تەنها لە پەیامی پۆرتاڵدا هەیە.'),
    'sender_type': ('Sender Type', 'جۆری نێرەر', 'Whether the sender is student or guest.', 'ئایا نێرەر قوتابییە یان میوان.', 'Only populated on Portal Message Sent.', 'تەنها لە پەیامی پۆرتاڵدا هەیە.'),
    'request_kind': ('Message / Request Kind', 'جۆری داواکاری', 'portal_message vs account_change_request.', 'جۆری پەیام یان داواکاری گۆڕانکاری.', 'Only populated on Portal Message Sent.', 'تەنها لە پەیامی پۆرتاڵدا هەیە.'),
    'title': ('Message Title', 'ناونیشانی پەیام', 'Subject line written by the portal sender.', 'سەردێڕی پەیامەکە.', 'Only populated on Portal Message Sent.', 'تەنها لە پەیامی پۆرتاڵدا هەیە.'),
    'message': ('Message Body', 'ناوەڕۆکی پەیام', 'Full text of the portal message or request.', 'دەقی پەیامەکە.', 'Only populated on Portal Message Sent.', 'تەنها لە پەیامی پۆرتاڵدا هەیە.'),
    'ref_code': ('Error Reference Code', 'کۆدی هەڵەی سێرڤەر', 'Unique ERR-... tracking code for a 500 server crash.', 'کۆدی تایبەتی هەڵەی سێرڤەر.', 'Only populated on Server 500 Crash Captured.', 'تەنها لە هەڵەی سێرڤەری 500دا هەیە.'),
    'error_type': ('Python Error Class', 'جۆری هەڵەی پایتۆن', 'Exception class name such as ValueError or ZeroDivisionError.', 'ناوی جۆری هەڵەکە.', 'Only populated on Server 500 Crash Captured.', 'تەنها لە هەڵەی سێرڤەری 500دا هەیە.'),
    'request_path': ('Request URL Path', 'بەستەری داواکاری', 'URL path where the 500 error occurred.', 'ئەو بەستەرەی هەڵەکەی تێدا ڕوویدا.', 'Only populated on Server 500 Crash Captured.', 'تەنها لە هەڵەی سێرڤەری 500دا هەیە.'),
    'request_method': ('HTTP Method', 'شێوازی HTTP', 'GET or POST method that crashed.', 'شێوازی داواکاری GET یان POST.', 'Only populated on Server 500 Crash Captured.', 'تەنها لە هەڵەی سێرڤەری 500دا هەیە.'),
    'hit_count': ('Crash Hit Count', 'ژمارەی دووبارەبوونەوە', 'Total deduplicated occurrences of this 500 crash.', 'چەند جار ئەم هەڵەیە ڕوویداوەتەوە.', 'Only populated on Server 500 Crash Captured.', 'تەنها لە هەڵەی سێرڤەری 500دا هەیە.'),
    'code': ('8-Char Access Code', 'کۆدی ٨ پیتی', 'Student 8-character code used on promotion/teacher assignment.', 'کۆدی ٨ پیتی قوتابی.', 'Only populated on Guest Promoted and Student Assigned events.', 'تەنها لە بەرزکردنەوەی میوان و زیادکردنی مامۆستادا هەیە.'),
    'teacher_name': ('Teacher Name', 'ناوی مامۆستا', 'Name of the Teacher promoting or assigned to the Student.', 'ناوی مامۆستا.', 'Only populated on Guest Promoted and Student Assigned events.', 'تەنها لە بەرزکردنەوەی میوان و زیادکردنی مامۆستادا هەیە.'),
}


def build_placeholder_catalog():
    """Return full metadata of every placeholder token, examples, supported triggers, and unavailability reasons."""
    token_triggers = {k: [] for k in PLACEHOLDER_DESCRIPTIONS}
    token_examples = {}
    all_tkeys = list(TRIGGER_DEFINITIONS.keys())

    # Global tokens always injected by _render_rule_message
    for g_tok, g_ex in [('site_name', 'StatInfoPRO'), ('event_name', 'Student/Guest Exam Submitted')]:
        token_triggers[g_tok] = list(all_tkeys)
        token_examples[g_tok] = g_ex

    for tkey, tdef in TRIGGER_DEFINITIONS.items():
        sample = tdef.get('sample_payload') or {}
        raw_ph = tdef.get('placeholders') or ''
        ph_names = [p.strip().strip('{}') for p in raw_ph.split(',') if p.strip()]
        for pname in ph_names:
            token_triggers.setdefault(pname, [])
            if tkey not in token_triggers[pname]:
                token_triggers[pname].append(tkey)
            if pname not in token_examples and pname in sample:
                token_examples[pname] = str(sample[pname])

    catalog = []
    for key, (lbl_en, lbl_ku, desc_en, desc_ku, why_en, why_ku) in PLACEHOLDER_DESCRIPTIONS.items():
        catalog.append({
            'token': f'{{{key}}}',
            'key': key,
            'label_en': lbl_en,
            'label_ku': lbl_ku,
            'desc_en': desc_en,
            'desc_ku': desc_ku,
            'example': token_examples.get(key, '—'),
            'triggers': token_triggers.get(key, []),
            'why_en': why_en,
            'why_ku': why_ku,
        })
    return catalog

STARTER_PRESET_RULES = [
    {
        'preset_key': 'preset_high_score_congrats',
        'name': 'High Score Congratulations (Score >= 90%)',
        'description': 'Automatically congratulates any Student or Guest who scores 90% or higher on an exam or quiz.',
        'trigger_event': 'exam_submitted',
        'match_mode': 'all',
        'conditions': [{'field': 'score', 'op': 'gte', 'value': '90'}],
        'action_channels': 'both',
        'recipient_target': 'actor',
        'subject_en': 'Congratulations on scoring {score}% in {subject_name}!',
        'subject_ku': 'پیرۆزە بەدەستهێنانی {score}% لە {subject_name}!',
        'body_en': (
            'Hello {actor_name},\n\n'
            'Great job on {subject_name}! You achieved {score}% ({correct_count}/{total_questions}).\n'
            'Keep up the excellent work!'
        ),
        'body_ku': (
            'سڵاو {actor_name}،\n\n'
            'ئافەرین لە {subject_name}! نمرەی {score}% ({correct_count}/{total_questions}) بەدەستهێنا.\n'
            'بەردەوام بە لە سەرکەوتن!'
        ),
        'is_critical': False,
        'cooldown_minutes': 0,
        'is_enabled': False,
    },
    {
        'preset_key': 'preset_low_score_teacher_alert',
        'name': 'Low Student Score Teacher Alert (Score < 50%)',
        'description': 'Alerts the subject Teacher inside their dashboard when a registered Student scores below 50%.',
        'trigger_event': 'exam_submitted',
        'match_mode': 'all',
        'conditions': [
            {'field': 'score', 'op': 'lt', 'value': '50'},
            {'field': 'taker_type', 'op': 'eq', 'value': 'student'},
        ],
        'action_channels': 'in_app',
        'recipient_target': 'subject_teachers',
        'subject_en': 'Student Needs Support: {actor_name} scored {score}% in {subject_name}',
        'subject_ku': 'قوتابی پێویستی بە هاوکارییە: {actor_name} نمرەی {score}%ی هێنا لە {subject_name}',
        'body_en': (
            'Student {actor_name} scored {score}% ({correct_count}/{total_questions}) '
            'in {subject_name} ({exam_type}). Consider reaching out with study tips.'
        ),
        'body_ku': (
            'قوتابی {actor_name} نمرەی {score}% ({correct_count}/{total_questions})ی هێنا '
            'لە {subject_name} ({exam_type}). تکایە ڕێنمایی پێبدە.'
        ),
        'is_critical': False,
        'cooldown_minutes': 0,
        'is_enabled': False,
    },
    {
        'preset_key': 'preset_urgent_feedback_alert',
        'name': 'Urgent Feedback Critical Escalation',
        'description': 'Immediately alerts all Admins by email & dashboard (overriding mute) if feedback contains "urgent".',
        'trigger_event': 'feedback_submitted',
        'match_mode': 'all',
        'conditions': [{'field': 'feedback_text', 'op': 'contains', 'value': 'urgent'}],
        'action_channels': 'both',
        'recipient_target': 'all_admins',
        'subject_en': 'URGENT User Feedback from {author_name}',
        'subject_ku': 'فیدباکی بەپەلە لە {author_name}ەوە',
        'body_en': (
            'Urgent feedback received from {author_name} on page {source_page}:\n\n'
            '{feedback_text}'
        ),
        'body_ku': (
            'فیدباکی بەپەلە گەیشت لە {author_name} لە پەڕەی {source_page}:\n\n'
            '{feedback_text}'
        ),
        'is_critical': True,
        'cooldown_minutes': 0,
        'is_enabled': False,
    },
    {
        'preset_key': 'preset_new_student_admin_notice',
        'name': 'New Student Roster Log Notice',
        'description': 'Posts an in-app Administrator notification whenever a new Student record is registered.',
        'trigger_event': 'student_created',
        'match_mode': 'all',
        'conditions': [],
        'action_channels': 'in_app',
        'recipient_target': 'all_admins',
        'subject_en': 'New Student Registered: {name_en} ({department_en})',
        'subject_ku': 'قوتابییەکی نوێ تۆمار کرا: {name_en} ({department_en})',
        'body_en': (
            '{creator_name} created Student {name_en} ({name_ku}) — Department: {department_en}, '
            'Code: {student_code}.'
        ),
        'body_ku': (
            '{creator_name} قوتابی {name_en} ({name_ku})ی دروست کرد — بەش: {department_en}، '
            'کۆد: {student_code}.'
        ),
        'is_critical': False,
        'cooldown_minutes': 0,
        'is_enabled': False,
    },
]


def ensure_starter_automation_rules():
    """Seed starter disabled-by-default preset rules if absent and return all AutomationRules."""
    created_any = False
    existing_keys = {
        r.preset_key for r in AutomationRule.query.filter(AutomationRule.preset_key.isnot(None)).all()
    }
    for preset in STARTER_PRESET_RULES:
        if preset['preset_key'] in existing_keys:
            continue
        db.session.add(AutomationRule(
            name=preset['name'],
            description=preset['description'],
            trigger_event=preset['trigger_event'],
            match_mode=preset['match_mode'],
            conditions_json=json.dumps(preset['conditions']),
            action_channels=preset['action_channels'],
            recipient_target=preset['recipient_target'],
            subject_en=preset['subject_en'],
            subject_ku=preset['subject_ku'],
            body_en=preset['body_en'],
            body_ku=preset['body_ku'],
            is_critical=preset['is_critical'],
            cooldown_minutes=preset['cooldown_minutes'],
            is_enabled=preset['is_enabled'],
            is_preset=True,
            preset_key=preset['preset_key'],
        ))
        created_any = True
    if created_any:
        db.session.commit()
    return AutomationRule.query.order_by(AutomationRule.id.asc()).all()


def _to_float(val):
    if isinstance(val, bool) or val is None:
        return None
    try:
        return float(str(val).strip())
    except (ValueError, TypeError):
        return None


def _to_bool(val):
    if isinstance(val, bool):
        return val
    if val is None:
        return False
    return str(val).strip().lower() in ('1', 'true', 'yes', 'on')


def _eval_single_condition(op, actual, expected):
    """Safely evaluate one structured comparison without eval()."""
    if op == 'is_true':
        return _to_bool(actual)
    if op == 'is_false':
        return not _to_bool(actual)
    if op in ('contains', 'not_contains'):
        needle = str(expected or '').strip().lower()
        haystack = str(actual if actual is not None else '').lower()
        matched = bool(needle and needle in haystack)
        return matched if op == 'contains' else not matched
    if op in ('gt', 'lt', 'gte', 'lte'):
        a_num = _to_float(actual)
        e_num = _to_float(expected)
        if a_num is None or e_num is None:
            return False
        if op == 'gt':
            return a_num > e_num
        if op == 'lt':
            return a_num < e_num
        if op == 'gte':
            return a_num >= e_num
        return a_num <= e_num
    if op in ('eq', 'neq'):
        a_num = _to_float(actual)
        e_num = _to_float(expected)
        if a_num is not None and e_num is not None:
            same = (a_num == e_num)
        else:
            same = str(actual if actual is not None else '').strip().lower() == str(expected or '').strip().lower()
        return same if op == 'eq' else not same
    return False


def evaluate_conditions(conditions, match_mode, payload):
    """
    Evaluate rule condition rows against `payload`.
    Returns `(overall_matched_bool, per_condition_breakdown_list)`.
    """
    payload = payload or {}
    if not conditions:
        return True, []

    breakdown = []
    for cond in conditions:
        field = (cond.get('field') or '').strip()
        op = (cond.get('op') or 'eq').strip()
        expected = cond.get('value', '')
        actual = payload.get(field)
        passed = _eval_single_condition(op, actual, expected) if field else False
        breakdown.append({
            'field': field,
            'op': op,
            'expected': expected,
            'actual': actual,
            'passed': passed,
        })

    if (match_mode or 'all').lower() == 'any':
        overall = any(b['passed'] for b in breakdown)
    else:
        overall = all(b['passed'] for b in breakdown)
    return overall, breakdown


def _rec_from_user(user_obj):
    return {
        'kind': 'user',
        'id': user_obj.id,
        'name': user_obj.display_name(user_obj.preferred_lang or 'en'),
        'email': (user_obj.email or '').strip().lower(),
        'lang': user_obj.preferred_lang or 'en',
        'email_notifications_enabled': bool(user_obj.email_notifications_enabled),
        'is_admin': bool(user_obj.is_admin),
        'obj': user_obj,
    }


def _rec_from_guest(guest_obj):
    return {
        'kind': 'guest',
        'id': guest_obj.id,
        'name': guest_obj.display_name(),
        'email': (guest_obj.email or '').strip().lower(),
        'lang': getattr(guest_obj, 'preferred_lang', 'en') or 'en',
        'email_notifications_enabled': bool(getattr(guest_obj, 'email_notifications_enabled', True)),
        'is_admin': False,
        'obj': guest_obj,
    }


def _rec_from_student(stu_obj):
    lang = getattr(stu_obj, 'preferred_lang', 'en') or 'en'
    return {
        'kind': 'student' if bool(getattr(stu_obj, 'is_student', True)) else 'guest',
        'unified': True,
        'linked_guest_id': getattr(stu_obj, 'linked_guest_account_id', None),
        'id': stu_obj.id,
        'name': stu_obj.display_name(lang),
        'email': (stu_obj.email or '').strip().lower(),
        'lang': lang,
        'email_notifications_enabled': bool(getattr(stu_obj, 'email_notifications_enabled', True)),
        'is_admin': False,
        'obj': stu_obj,
    }


def resolve_rule_recipients(rule, payload):
    """Resolve deduplicated target recipient records for a rule execution or dry-run preview."""
    from app.email_service import validate_real_email

    payload = payload or {}
    target = (rule.recipient_target or 'all_admins').strip()
    recipients = []
    seen_keys = set()

    def _add(rec):
        key = (rec['kind'], rec['id'] or rec['email'])
        if key not in seen_keys:
            seen_keys.add(key)
            recipients.append(rec)

    if target == 'all_admins':
        for adm in User.query.filter_by(is_admin=True).order_by(User.id.asc()).all():
            _add(_rec_from_user(adm))
    elif target == 'all_teachers':
        for t in User.query.filter_by(is_admin=False).order_by(User.id.asc()).all():
            _add(_rec_from_user(t))
    elif target == 'subject_teachers':
        subj_id = payload.get('subject_id')
        teacher_ids = set()
        if subj_id:
            subj = Subject.query.get(subj_id)
            if subj:
                if subj.teacher_id:
                    teacher_ids.add(subj.teacher_id)
                for st in SubjectTeacher.query.filter_by(subject_id=subj.id).all():
                    teacher_ids.add(st.teacher_id)
        if payload.get('teacher_id'):
            try:
                teacher_ids.add(int(payload['teacher_id']))
            except (TypeError, ValueError):
                pass
        for raw_tid in (payload.get('teacher_ids') or []):
            try:
                teacher_ids.add(int(raw_tid))
            except (TypeError, ValueError):
                pass
        if teacher_ids:
            users_by_id = {u.id: u for u in User.query.filter(User.id.in_(teacher_ids)).all()}
            for tid in sorted(teacher_ids):
                u = users_by_id.get(tid)
                if u:
                    _add(_rec_from_user(u))
    elif target == 'custom_email':
        raw = (rule.custom_recipients or '').replace(';', ',')
        for chunk in raw.split(','):
            addr = chunk.strip()
            if not addr:
                continue
            ok, clean_addr, _err = validate_real_email(addr, check_mx=False)
            if ok:
                _add({
                    'kind': 'email',
                    'id': None,
                    'name': clean_addr.split('@')[0],
                    'email': clean_addr,
                    'lang': 'en',
                    'email_notifications_enabled': True,
                    'is_admin': False,
                    'obj': None,
                })
    elif target == 'actor':
        a_type = (payload.get('actor_type') or '').strip().lower()
        a_id = payload.get('actor_id')
        a_email = (payload.get('actor_email') or payload.get('email') or payload.get('taker_email') or payload.get('author_email') or '').strip().lower()
        resolved = False
        if a_type in ('student', 'guest') and a_id:
            st = Student.query.get(a_id)
            if not st and a_type == 'guest':
                st = Student.query.filter_by(linked_guest_account_id=a_id).first()
            if st:
                _add(_rec_from_student(st))
                resolved = True
            elif a_type == 'guest':
                ga = GuestAccount.query.get(a_id)
                if ga:
                    _add(_rec_from_guest(ga))
                    resolved = True
        elif a_type in ('user', 'teacher', 'admin') and a_id:
            u = User.query.get(a_id)
            if u:
                _add(_rec_from_user(u))
                resolved = True

        if not resolved and a_email:
            st = Student.query.filter(db.func.lower(Student.email) == a_email).first()
            if st:
                _add(_rec_from_student(st))
                resolved = True
            else:
                ga = GuestAccount.query.filter(db.func.lower(GuestAccount.email) == a_email).first()
                if ga:
                    _add(_rec_from_guest(ga))
                    resolved = True
                else:
                    u = User.query.filter(db.func.lower(User.email) == a_email).first()
                    if u:
                        _add(_rec_from_user(u))
                        resolved = True
            if not resolved:
                ok, clean_addr, _err = validate_real_email(a_email, check_mx=False)
                if ok:
                    _add({
                        'kind': 'email',
                        'id': None,
                        'name': payload.get('actor_name') or clean_addr.split('@')[0],
                        'email': clean_addr,
                        'lang': payload.get('actor_lang') or 'en',
                        'email_notifications_enabled': True,
                        'is_admin': False,
                        'obj': None,
                    })

    return recipients


def _render_rule_message(rule, payload, site_name, lang='en'):
    from app.email_service import _SafeFormatDict
    ctx = _SafeFormatDict({'site_name': site_name or 'StatInfoPRO'})
    for k, v in (payload or {}).items():
        ctx[k] = '' if v is None else v
    ctx.setdefault('actor_name', payload.get('name') or payload.get('author_name') or payload.get('taker_name') or payload.get('sender_name') or payload.get('name_en') or 'User')

    raw_subj = rule.subject_ku if (lang == 'ku' and (rule.subject_ku or '').strip()) else rule.subject_en
    raw_body = rule.body_ku if (lang == 'ku' and (rule.body_ku or '').strip()) else rule.body_en
    try:
        subj = raw_subj.format_map(ctx).strip()
    except Exception:
        subj = raw_subj
    try:
        body = raw_body.format_map(ctx)
    except Exception:
        body = raw_body
    return subj[:200], body


def _cooldown_active(rule, now):
    if not rule.cooldown_minutes or rule.cooldown_minutes <= 0 or not rule.last_triggered_at:
        return False
    return (now - rule.last_triggered_at) < timedelta(minutes=int(rule.cooldown_minutes))


def emit_event(trigger_event, payload=None, dry_run_rule=None):
    """
    Evaluate matching AutomationRules for `trigger_event` and dispatch Email / In-App notifications.
    When `dry_run_rule` is passed, executes a zero-side-effect simulation returning a preview dict.
    """
    from app.email_service import (
        get_email_settings, make_unsubscribe_token, enqueue_email, validate_real_email
    )

    payload = dict(payload or {})
    now = datetime.utcnow()

    try:
        settings = get_email_settings()
        site_name = settings.sender_name or 'StatInfoPRO'

        if dry_run_rule is not None:
            conds = dry_run_rule.parsed_conditions()
            matched, breakdown = evaluate_conditions(conds, dry_run_rule.match_mode, payload)
            in_cooldown = _cooldown_active(dry_run_rule, now)
            recipients = resolve_rule_recipients(dry_run_rule, payload)
            subj_en, body_en = _render_rule_message(dry_run_rule, payload, site_name, 'en')
            subj_ku, body_ku = _render_rule_message(dry_run_rule, payload, site_name, 'ku')
            return {
                'trigger_event': trigger_event,
                'matched': matched,
                'in_cooldown': in_cooldown,
                'will_fire': bool(matched and not in_cooldown),
                'is_enabled': bool(dry_run_rule.is_enabled),
                'is_critical': bool(dry_run_rule.is_critical),
                'cooldown_minutes': int(dry_run_rule.cooldown_minutes or 0),
                'match_mode': dry_run_rule.match_mode or 'all',
                'action_channels': dry_run_rule.action_channels or 'both',
                'recipient_target': dry_run_rule.recipient_target or 'all_admins',
                'breakdown': breakdown,
                'recipient_count': len(recipients),
                'recipients': [
                    {
                        'kind': r['kind'],
                        'name': r['name'],
                        'email': r['email'],
                        'lang': r.get('lang', 'en'),
                        'muted': not r['email_notifications_enabled'],
                    }
                    for r in recipients
                ],
                'preview_en': {'subject': subj_en, 'body': body_en},
                'preview_ku': {'subject': subj_ku, 'body': body_ku},
            }

        rules = (
            AutomationRule.query
            .filter_by(trigger_event=trigger_event, is_enabled=True)
            .order_by(AutomationRule.id.asc())
            .all()
        )
        if not rules:
            return []

        fired_rule_ids = []
        rel_subj_id = payload.get('subject_id')
        rel_page_id = payload.get('page_id')

        for rule in rules:
            if _cooldown_active(rule, now):
                continue

            matched, _breakdown = evaluate_conditions(rule.parsed_conditions(), rule.match_mode, payload)
            if not matched:
                continue

            recipients = resolve_rule_recipients(rule, payload)
            channels = (rule.action_channels or 'both').lower()
            do_in_app = channels in ('in_app', 'both')
            do_email = channels in ('email', 'both')

            # 1. In-App Notifications
            if do_in_app:
                if rule.recipient_target == 'all_admins':
                    subj_en, body_en = _render_rule_message(rule, payload, site_name, 'en')
                    db.session.add(AdminNotification(
                        notification_type='automation_rule',
                        title=subj_en,
                        message=body_en,
                        actor_type='system',
                        actor_name=rule.name[:100],
                        related_subject_id=rel_subj_id,
                        related_page_id=rel_page_id,
                    ))
                else:
                    for rec in recipients:
                        rec_lang = rec['lang']
                        subj_loc, body_loc = _render_rule_message(rule, payload, site_name, rec_lang)
                        if rec['kind'] == 'user':
                            if rec['is_admin'] and rule.recipient_target != 'actor':
                                db.session.add(AdminNotification(
                                    notification_type='automation_rule',
                                    title=subj_loc,
                                    message=body_loc,
                                    actor_type='system',
                                    actor_name=rule.name[:100],
                                    related_subject_id=rel_subj_id,
                                    related_page_id=rel_page_id,
                                ))
                            else:
                                db.session.add(TeacherNotification(
                                    teacher_id=rec['id'],
                                    notification_type='automation_rule',
                                    title=subj_loc,
                                    message=body_loc,
                                    related_subject_id=rel_subj_id,
                                    related_page_id=rel_page_id,
                                ))
                        elif rec['kind'] in ('guest', 'student') and rec['id']:
                            db.session.add(PortalNotification(
                                recipient_type=rec['kind'],
                                guest_account_id=(
                                    rec.get('linked_guest_id') if rec.get('unified')
                                    else (rec['id'] if rec['kind'] == 'guest' else None)
                                ),
                                student_record_id=(
                                    rec['id'] if (rec.get('unified') or rec['kind'] == 'student')
                                    else None
                                ),
                                notification_type='automation_rule',
                                title=subj_loc,
                                message=body_loc,
                                related_url='/my-account',
                            ))

            rule.trigger_count = int(rule.trigger_count or 0) + 1
            rule.last_triggered_at = now
            db.session.commit()
            fired_rule_ids.append(rule.id)

            # 2. Outbound Emails (after commit so trigger count/state is durable)
            if do_email:
                sent_addrs = set()
                for rec in recipients:
                    addr = rec['email']
                    if not addr or addr in sent_addrs:
                        continue
                    if not rec['email_notifications_enabled'] and not bool(rule.is_critical):
                        continue
                    ok_addr, clean_addr, _err = validate_real_email(addr, check_mx=False)
                    if not ok_addr:
                        continue
                    sent_addrs.add(addr)

                    rec_lang = rec['lang']
                    direction = 'rtl' if rec_lang == 'ku' else 'ltr'
                    subj_loc, body_loc = _render_rule_message(rule, payload, site_name, rec_lang)
                    escaped_body = html.escape(body_loc).replace('\n', '<br>')
                    html_body = (
                        f'<div dir="{direction}" style="font-family: Arial, sans-serif; line-height: 1.7; '
                        f'max-width: 600px; margin: 0 auto; padding: 20px; border: 1px solid #e5e7eb; border-radius: 8px;">'
                        f'{escaped_body}'
                        f'</div>'
                    )
                    unsub_tok = None
                    if rec['id'] and rec['kind'] in ('user', 'guest', 'student'):
                        tok_kind = 'student' if rec.get('unified') else rec['kind']
                        unsub_tok = make_unsubscribe_token(tok_kind, rec['id'])

                    enqueue_email(
                        clean_addr,
                        subj_loc,
                        body_loc,
                        html_body=html_body,
                        template_key=f'rule_{rule.id}',
                        category='essential' if rule.is_critical else 'notification',
                        unsubscribe_token=unsub_tok,
                        lang=rec_lang,
                        bypass_quota=bool(rule.is_critical),
                        email_type='automation_rules',
                        force_immediate=(getattr(rule, 'delivery_mode', 'queue') == 'immediate'),
                    )

        return fired_rule_ids
    except Exception as exc:
        try:
            db.session.rollback()
        except Exception:
            pass
        try:
            current_app.logger.error(f"AutomationEngine error on '{trigger_event}': {exc}")
        except Exception:
            pass
        return []


def build_draft_rule_from_data(data):
    """Construct an unsaved transient AutomationRule instance from JSON/dict builder inputs."""
    data = data or {}
    trigger_event = (data.get('trigger_event') or 'exam_submitted').strip()
    if trigger_event not in TRIGGER_DEFINITIONS:
        trigger_event = 'exam_submitted'

    match_mode = (data.get('match_mode') or 'all').strip().lower()
    if match_mode not in ('all', 'any'):
        match_mode = 'all'

    action_channels = (data.get('action_channels') or 'both').strip().lower()
    if action_channels not in ('email', 'in_app', 'both'):
        action_channels = 'both'

    recipient_target = (data.get('recipient_target') or 'all_admins').strip().lower()
    if recipient_target not in ('actor', 'subject_teachers', 'all_admins', 'all_teachers', 'custom_email'):
        recipient_target = 'all_admins'

    valid_ops = {op[0] for op in OPERATOR_DEFINITIONS}
    raw_conds = data.get('conditions') or []
    cleaned_conds = []
    if isinstance(raw_conds, list):
        for item in raw_conds:
            if not isinstance(item, dict):
                continue
            f_name = (item.get('field') or '').strip()[:60]
            op = (item.get('op') or 'eq').strip()
            if op not in valid_ops:
                op = 'eq'
            val = str(item.get('value') if item.get('value') is not None else '')[:200]
            if f_name:
                cleaned_conds.append({'field': f_name, 'op': op, 'value': val})

    try:
        cooldown_val = max(0, min(10080, int(data.get('cooldown_minutes') or 0)))
    except (ValueError, TypeError):
        cooldown_val = 0

    rule = AutomationRule(
        id=0,
        name=(data.get('name') or 'Unsaved Draft Rule').strip()[:150] or 'Unsaved Draft Rule',
        trigger_event=trigger_event,
        match_mode=match_mode,
        conditions_json=json.dumps(cleaned_conds),
        action_channels=action_channels,
        recipient_target=recipient_target,
        custom_recipients=(data.get('custom_recipients') or '').strip()[:1000] or None,
        subject_en=(data.get('subject_en') or 'Draft Notification Subject').strip()[:200] or 'Draft Notification Subject',
        subject_ku=(data.get('subject_ku') or '').strip()[:200] or None,
        body_en=(data.get('body_en') or 'Draft Notification Body').strip()[:5000] or 'Draft Notification Body',
        body_ku=(data.get('body_ku') or '').strip()[:5000] or None,
        is_critical=bool(data.get('is_critical')),
        cooldown_minutes=cooldown_val,
        is_enabled=True,
        last_triggered_at=None,
    )
    return rule
