"""
Dynamic Live DB Placeholders for TinyMCE CMS & Lecture Pages (StatInfoPRO v1.1.0).

Features:
- Resolves registered `{key}` placeholders from live SQLAlchemy/MySQL statistics safely
  without touching LaTeX/MathJax `{...}` expressions.
- Supports granular Admin-managed toggle permissions controlling which placeholders
  Teachers can see and resolve in their Lecture Builder.
- Builds bilingual (EN/KU) metadata, explanations, live values, and live examples
  for the 2-tab [Live Placeholders | Teacher Help Guide] helper card.
"""

import json
import re
from datetime import datetime
from sqlalchemy import func
from flask_babel import gettext as _

from app import db
from app.models import (
    Department,
    ExamResult,
    FaqItem,
    LectureProgress,
    Page,
    PageComment,
    PrivateExam,
    Question,
    Resource,
    SiteInfo,
    Student,
    StudentTeacher,
    Subject,
    SubjectTeacher,
    Tool,
    User,
)

CMS_PERMISSIONS_SITEINFO_KEY = 'cms_placeholder_permissions'

# Catalog of all live DB placeholders (each entry defines canonical key + aliases + bilingual docs)
CMS_PLACEHOLDER_CATALOG = [
    # --- PLATFORM CONTENT ---
    {
        'key': 'subjects_count',
        'aliases': ['subject_count'],
        'category': 'content',
        'label_en': 'Total Subjects',
        'label_ku': 'کۆی بابەتەکان',
        'desc_en': 'Total number of subjects currently in the database (both public and hidden).',
        'desc_ku': 'کۆی ژمارەی بابەتەکان لە بنکەدراوەدا (ئاشکرا و شاراوە).',
        'example_en': 'We currently offer {subjects_count} subjects.',
        'example_ku': 'لە ئێستادا {subjects_count} بابەتمان هەیە.',
        'context_only': False,
        'default_teacher_allowed': True,
    },
    {
        'key': 'public_subjects_count',
        'aliases': [],
        'category': 'content',
        'label_en': 'Public Subjects',
        'label_ku': 'بابەتە گشتییەکان',
        'desc_en': 'Number of subjects currently published and visible on the Home page.',
        'desc_ku': 'ژمارەی بابەتە بڵاوکراوەکان کە لە پەڕەی سەرەکی دەردەکەون.',
        'example_en': 'Explore {public_subjects_count} public courses available right now.',
        'example_ku': '{public_subjects_count} بابەتی گشتی ئێستا بەردەستن.',
        'context_only': False,
        'default_teacher_allowed': True,
    },
    {
        'key': 'lectures_count',
        'aliases': ['lecture_count'],
        'category': 'content',
        'label_en': 'Total Lectures',
        'label_ku': 'کۆی وانەکان',
        'desc_en': 'Total number of lecture/chapter pages published across all subjects.',
        'desc_ku': 'کۆی ژمارەی وانەکان لە هەموو بابەتەکاندا.',
        'example_en': 'Study from {lectures_count} interactive lectures.',
        'example_ku': 'بخوێنە لە {lectures_count} وانەی کارلێکی.',
        'context_only': False,
        'default_teacher_allowed': True,
    },
    {
        'key': 'questions_count',
        'aliases': ['question_count'],
        'category': 'content',
        'label_en': 'Question Bank Count',
        'label_ku': 'ژمارەی پرسیارەکان',
        'desc_en': 'Total multiple-choice questions across all public exams and lecture quizzes.',
        'desc_ku': 'کۆی پرسیارە هەڵبژاردەکان لە تاقیکردنەوە و کویزەکاندا.',
        'example_en': 'Practice with {questions_count} exam questions.',
        'example_ku': 'ڕاهێنان بکە لەگەڵ {questions_count} پرسیاری تاقیکردنەوە.',
        'context_only': False,
        'default_teacher_allowed': True,
    },
    {
        'key': 'resources_count',
        'aliases': ['resource_count'],
        'category': 'content',
        'label_en': 'Learning Resources',
        'label_ku': 'سەرچاوە فێرکارییەکان',
        'desc_en': 'Total external links, videos, and downloadable material links attached to lectures.',
        'desc_ku': 'کۆی لینک و ڤیدیۆ و سەرچاوە پەیوەستکراوەکان بە وانەکانەوە.',
        'example_en': 'Includes {resources_count} videos and reading resources.',
        'example_ku': '{resources_count} ڤیدیۆ و سەرچاوەی خوێندنەوە لەخۆدەگرێت.',
        'context_only': False,
        'default_teacher_allowed': True,
    },
    {
        'key': 'tools_count',
        'aliases': ['tool_count'],
        'category': 'content',
        'label_en': 'Toolbase Tools',
        'label_ku': 'ئامرازەکان',
        'desc_en': 'Total external academic and statistical tools listed in Toolbase.',
        'desc_ku': 'کۆی ئامرازە ئەکادیمی و ئامارییەکان لە بەشی ئامرازەکاندا.',
        'example_en': 'Browse {tools_count} curated tools in Toolbase.',
        'example_ku': '{tools_count} ئامرازی هەڵبژێردراو ببینە.',
        'context_only': False,
        'default_teacher_allowed': True,
    },
    {
        'key': 'faqs_count',
        'aliases': ['faq_count'],
        'category': 'content',
        'label_en': 'FAQ Entries',
        'label_ku': 'پرسیارە باوەکان',
        'desc_en': 'Number of frequently asked questions published on the Help tab.',
        'desc_ku': 'ژمارەی پرسیارە باوە بڵاوکراوەکان لە بەشی یارمەتی.',
        'example_en': 'Find answers in our {faqs_count} FAQs.',
        'example_ku': 'وەڵامەکان لە {faqs_count} پرسیاری باودا بدۆزەرەوە.',
        'context_only': False,
        'default_teacher_allowed': False,
    },
    {
        'key': 'departments_count',
        'aliases': ['department_count'],
        'category': 'content',
        'label_en': 'Total Departments',
        'label_ku': 'کۆی بەشەکان',
        'desc_en': 'Total academic departments configured by system administrators.',
        'desc_ku': 'کۆی بەشە ئەکادیمییە ڕێکخراوەکان لەلایەن بەڕێوەبەرەوە.',
        'example_en': 'Serving {departments_count} academic departments.',
        'example_ku': 'خزمەتکردنی {departments_count} بەشی ئەکادیمی.',
        'context_only': False,
        'default_teacher_allowed': True,
    },

    # --- PEOPLE & COMMUNITY ---
    {
        'key': 'teachers_count',
        'aliases': ['teacher_count'],
        'category': 'people',
        'label_en': 'Total Teachers',
        'label_ku': 'کۆی مامۆستایان',
        'desc_en': 'Total approved non-admin Teacher accounts on the platform.',
        'desc_ku': 'کۆی ژمارەی مامۆستا پەسەندکراوەکان لە پلاتفۆرمەکەدا.',
        'example_en': 'Guided by {teacher_count} dedicated teachers.',
        'example_ku': 'بە سەرپەرشتی {teacher_count} مامۆستا.',
        'context_only': False,
        'default_teacher_allowed': False,
    },
    {
        'key': 'admins_count',
        'aliases': ['admin_count'],
        'category': 'people',
        'label_en': 'Total Admins',
        'label_ku': 'کۆی بەڕێوەبەرەکان',
        'desc_en': 'Total system administrator accounts.',
        'desc_ku': 'کۆی هەژماری بەڕێوەبەرانی سیستەم.',
        'example_en': 'Maintained by {admins_count} administrators.',
        'example_ku': 'لەلایەن {admins_count} بەڕێوەبەرەوە بەڕێوەدەبرێت.',
        'context_only': False,
        'default_teacher_allowed': False,
    },
    {
        'key': 'staff_count',
        'aliases': [],
        'category': 'people',
        'label_en': 'Total Staff',
        'label_ku': 'کۆی ستاف',
        'desc_en': 'Combined count of all Teachers and Administrators.',
        'desc_ku': 'کۆی گشتی مامۆستایان و بەڕێوەبەرەکان.',
        'example_en': 'Meet our {staff_count} academic staff members.',
        'example_ku': 'لەگەڵ {staff_count} ئەندامی ستاف.',
        'context_only': False,
        'default_teacher_allowed': False,
    },
    {
        'key': 'students_count',
        'aliases': ['student_count'],
        'category': 'people',
        'label_en': 'Registered Students',
        'label_ku': 'خوێندکارە تۆمارکراوەکان',
        'desc_en': 'Total active registered Student accounts (`is_student = True`).',
        'desc_ku': 'کۆی ژمارەی خوێندکارە فەرمییە تۆمارکراوەکان.',
        'example_en': 'Join {student_count} enrolled students.',
        'example_ku': 'بەشداربە لەگەڵ {student_count} خوێندکاری تۆمارکراو.',
        'context_only': False,
        'default_teacher_allowed': False,
    },
    {
        'key': 'guests_count',
        'aliases': ['guest_count'],
        'category': 'people',
        'label_en': 'Registered Guests',
        'label_ku': 'میوانە تۆمارکراوەکان',
        'desc_en': 'Total registered Portal Guest accounts (`is_student = False`).',
        'desc_ku': 'کۆی هەژماری میوانە تۆمارکراوەکانی پۆرتاڵ.',
        'example_en': 'You can join as a guest alongside {guest_count} guests!',
        'example_ku': 'دەتوانیت وەک میوان بەشداربیت لەگەڵ {guest_count} میوانی تر!',
        'context_only': False,
        'default_teacher_allowed': False,
    },
    {
        'key': 'portal_accounts_count',
        'aliases': [],
        'category': 'people',
        'label_en': 'Total Portal Accounts',
        'label_ku': 'کۆی هەژمارەکانی پۆرتاڵ',
        'desc_en': 'Combined total of all Portal Students and Guests.',
        'desc_ku': 'کۆی گشتی خوێندکاران و میوانەکان لە پۆرتاڵدا.',
        'example_en': '{portal_accounts_count} active learners use the Portal.',
        'example_ku': '{portal_accounts_count} فێرخواز پۆرتاڵ بەکاردەهێنن.',
        'context_only': False,
        'default_teacher_allowed': False,
    },

    # --- EXAMS & ACTIVITY ---
    {
        'key': 'exam_results_count',
        'aliases': ['attempts_count'],
        'category': 'activity',
        'label_en': 'Total Exam Attempts',
        'label_ku': 'کۆی هەوڵەکانی تاقیکردنەوە',
        'desc_en': 'Total exam and quiz submissions recorded across the platform.',
        'desc_ku': 'کۆی گشتی تاقیکردنەوە و کویزە ئەنجامدراوەکان.',
        'example_en': 'Over {exam_results_count} exam attempts submitted.',
        'example_ku': 'زیاتر لە {exam_results_count} تاقیکردنەوە ئەنجامدراوە.',
        'context_only': False,
        'default_teacher_allowed': False,
    },
    {
        'key': 'private_exams_count',
        'aliases': [],
        'category': 'activity',
        'label_en': 'Hidden Exams Count',
        'label_ku': 'ژمارەی تاقیکردنەوە شاراوەکان',
        'desc_en': 'Total hidden/restricted exams created across all subjects.',
        'desc_ku': 'کۆی تاقیکردنەوە شاراوە دروستکراوەکان.',
        'example_en': '{private_exams_count} private exams hosted.',
        'example_ku': '{private_exams_count} تاقیکردنەوەی تایبەت دروستکراوە.',
        'context_only': False,
        'default_teacher_allowed': False,
    },
    {
        'key': 'comments_count',
        'aliases': [],
        'category': 'activity',
        'label_en': 'Lecture Comments',
        'label_ku': 'کۆمێنتەکانی وانەکان',
        'desc_en': 'Total discussions and replies posted on lecture pages.',
        'desc_ku': 'کۆی سەرنج و وەڵامەکان لە پەڕەی وانەکاندا.',
        'example_en': '{comments_count} community discussions posted.',
        'example_ku': '{comments_count} گفتوگۆ لە وانەکاندا هەیە.',
        'context_only': False,
        'default_teacher_allowed': False,
    },
    {
        'key': 'average_score_pct',
        'aliases': [],
        'category': 'activity',
        'label_en': 'Overall Average Score',
        'label_ku': 'تێکڕای نمرەی گشتی',
        'desc_en': 'Platform-wide average exam percentage score (0–100%).',
        'desc_ku': 'تێکڕای نمرەی هەموو تاقیکردنەوەکان بە سەدی.',
        'example_en': 'Platform average score is {average_score_pct}%.',
        'example_ku': 'تێکڕای نمرەی گشتی {average_score_pct}% ـە.',
        'context_only': False,
        'default_teacher_allowed': False,
    },
    {
        'key': 'pass_rate_pct',
        'aliases': [],
        'category': 'activity',
        'label_en': 'Overall Pass Rate',
        'label_ku': 'ڕێژەی دەرچوون',
        'desc_en': 'Percentage of submitted exams scoring 50% or above.',
        'desc_ku': 'ڕێژەی ئەو تاقیکردنەوانەی نمرەیان ٥٠٪ یان زیاترە.',
        'example_en': 'Overall pass rate stands at {pass_rate_pct}%.',
        'example_ku': 'ڕێژەی دەرچوون {pass_rate_pct}% ـە.',
        'context_only': False,
        'default_teacher_allowed': False,
    },
    {
        'key': 'completed_lectures_count',
        'aliases': [],
        'category': 'activity',
        'label_en': 'Completed Lectures',
        'label_ku': 'وانە تەواوکراوەکان',
        'desc_en': 'Total lecture completion checkmarks saved by portal learners.',
        'desc_ku': 'کۆی تۆمارەکانی تەواوکردنی وانە لەلایەن فێرخوازانەوە.',
        'example_en': 'Students marked {completed_lectures_count} lectures completed.',
        'example_ku': 'فێرخوازان {completed_lectures_count} وانەیان تەواو کردووە.',
        'context_only': False,
        'default_teacher_allowed': False,
    },
    {
        'key': 'bookmarked_lectures_count',
        'aliases': [],
        'category': 'activity',
        'label_en': 'Bookmarked Lectures',
        'label_ku': 'وانە پەڕەگرکراوەکان',
        'desc_en': 'Total lecture bookmarks saved across student & guest portals.',
        'desc_ku': 'کۆی پەڕەگرەکانی وانە لە پۆرتاڵی خوێندکار و میواندا.',
        'example_en': '{bookmarked_lectures_count} lectures bookmarked by learners.',
        'example_ku': '{bookmarked_lectures_count} وانە پەڕەگر کراون.',
        'context_only': False,
        'default_teacher_allowed': False,
    },

    # --- SUBJECT / LECTURE CONTEXT (For Lectures) ---
    {
        'key': 'subject_name',
        'aliases': [],
        'category': 'context',
        'label_en': 'Current Subject Name',
        'label_ku': 'ناوی بابەتی ئێستا',
        'desc_en': 'Bilingual name of the Subject containing this lecture (falls back to example in global CMS).',
        'desc_ku': 'ناوی دوو-زمانەی ئەو بابەتەی ئەم وانەیەی تێدایە.',
        'example_en': 'Welcome to {subject_name}!',
        'example_ku': 'بەخێربێن بۆ بابەتی {subject_name}!',
        'context_only': True,
        'default_teacher_allowed': True,
    },
    {
        'key': 'subject_lectures_count',
        'aliases': [],
        'category': 'context',
        'label_en': 'Subject Lectures Count',
        'label_ku': 'ژمارەی وانەکانی ئەم بابەتە',
        'desc_en': 'Total number of lectures inside the current Subject.',
        'desc_ku': 'ژمارەی وانەکان لە ناو ئەم بابەتەدا.',
        'example_en': 'This subject includes {subject_lectures_count} lectures.',
        'example_ku': 'ئەم بابەتە {subject_lectures_count} وانەی تێدایە.',
        'context_only': True,
        'default_teacher_allowed': True,
    },
    {
        'key': 'subject_questions_count',
        'aliases': [],
        'category': 'context',
        'label_en': 'Subject Questions Count',
        'label_ku': 'ژمارەی پرسیارەکانی ئەم بابەتە',
        'desc_en': 'Total exam & quiz questions inside the current Subject.',
        'desc_ku': 'کۆی پرسیارەکانی تاقیکردنەوە و کویز لەم بابەتەدا.',
        'example_en': 'Test yourself with {subject_questions_count} subject questions.',
        'example_ku': 'خۆت تاقی بکەرەوە بە {subject_questions_count} پرسیار.',
        'context_only': True,
        'default_teacher_allowed': True,
    },
    {
        'key': 'subject_teachers_names',
        'aliases': [],
        'category': 'context',
        'label_en': 'Subject Teachers',
        'label_ku': 'مامۆستایانی ئەم بابەتە',
        'desc_en': 'Comma-separated names of visible teachers assigned to the current Subject.',
        'desc_ku': 'ناوی مامۆستا دیارەکانی ئەم بابەتە.',
        'example_en': 'Instructors: {subject_teachers_names}',
        'example_ku': 'مامۆستایان: {subject_teachers_names}',
        'context_only': True,
        'default_teacher_allowed': True,
    },
    {
        'key': 'subject_students_count',
        'aliases': [],
        'category': 'context',
        'label_en': 'Subject Enrolled Students',
        'label_ku': 'خوێندکارانی ئەم بابەتە',
        'desc_en': 'Number of unique students linked to teachers of the current Subject.',
        'desc_ku': 'ژمارەی خوێندکارانی پەیوەست بە مامۆستایانی ئەم بابەتەوە.',
        'example_en': '{subject_students_count} students follow this course.',
        'example_ku': '{subject_students_count} خوێندکار لەم بابەتەدان.',
        'context_only': True,
        'default_teacher_allowed': True,
    },
    {
        'key': 'subject_department_name',
        'aliases': [],
        'category': 'context',
        'label_en': 'Subject Department',
        'label_ku': 'بەشی ئەم بابەتە',
        'desc_en': 'Department name linked to the current Subject.',
        'desc_ku': 'ناوی بەشە پەیوەندیدارەکەی ئەم بابەتە.',
        'example_en': 'Department: {subject_department_name}',
        'example_ku': 'بەش: {subject_department_name}',
        'context_only': True,
        'default_teacher_allowed': True,
    },
    {
        'key': 'lecture_title',
        'aliases': [],
        'category': 'context',
        'label_en': 'Current Lecture Title',
        'label_ku': 'ناونیشانی ئەم وانەیە',
        'desc_en': 'Bilingual title of the current lecture page.',
        'desc_ku': 'ناونیشانی دوو-زمانەی پەڕەی وانەی ئێستا.',
        'example_en': 'Now reading: {lecture_title}',
        'example_ku': 'ئێستا دەخوێنیتەوە: {lecture_title}',
        'context_only': True,
        'default_teacher_allowed': True,
    },
    {
        'key': 'lecture_resources_count',
        'aliases': [],
        'category': 'context',
        'label_en': 'Lecture Resources Count',
        'label_ku': 'ژمارەی سەرچاوەکانی وانە',
        'desc_en': 'Number of links and videos attached to the current lecture.',
        'desc_ku': 'ژمارەی لینک و ڤیدیۆکانی ئەم وانەیە.',
        'example_en': 'This lecture has {lecture_resources_count} attached resources.',
        'example_ku': 'ئەم وانەیە {lecture_resources_count} سەرچاوەی هەیە.',
        'context_only': True,
        'default_teacher_allowed': True,
    },
    {
        'key': 'lecture_quiz_questions_count',
        'aliases': [],
        'category': 'context',
        'label_en': 'Lecture Quiz Questions',
        'label_ku': 'پرسیارەکانی کویزی وانە',
        'desc_en': 'Number of quiz questions linked directly to the current lecture.',
        'desc_ku': 'ژمارەی پرسیارەکان بۆ کویزی ئەم وانەیە.',
        'example_en': 'Complete the {lecture_quiz_questions_count}-question quiz below.',
        'example_ku': 'کویزە {lecture_quiz_questions_count} پرسیارییەکە تەواو بکە.',
        'context_only': True,
        'default_teacher_allowed': True,
    },

    # --- SYSTEM / DATE ---
    {
        'key': 'current_year',
        'aliases': [],
        'category': 'system',
        'label_en': 'Current Year',
        'label_ku': 'ساڵی ئێستا',
        'desc_en': 'Current 4-digit UTC calendar year.',
        'desc_ku': 'ساڵی ئێستا بە چوار ژمارە.',
        'example_en': 'Academic Year {current_year}',
        'example_ku': 'ساڵی خوێندنی {current_year}',
        'context_only': False,
        'default_teacher_allowed': True,
    },
    {
        'key': 'current_date',
        'aliases': [],
        'category': 'system',
        'label_en': 'Current Date',
        'label_ku': 'بەرواری ئێستا',
        'desc_en': 'Today’s date in YYYY-MM-DD format.',
        'desc_ku': 'بەرواری ئەمڕۆ بە شێوەی ساڵ-مانگ-ڕۆژ.',
        'example_en': 'Updated as of {current_date}.',
        'example_ku': 'نوێکراوەتەوە تا {current_date}.',
        'context_only': False,
        'default_teacher_allowed': True,
    },
]

CATEGORY_LABELS = {
    'content': ('Platform Content', 'ناوەڕۆکی پلاتفۆرم'),
    'people': ('People & Community', 'کەسەکان و کۆمەڵگا'),
    'activity': ('Exams & Activity', 'تاقیکردنەوە و چالاکی'),
    'context': ('Current Subject / Lecture', 'بابەت و وانەی ئێستا'),
    'system': ('Date & System', 'بەروار و سیستەم'),
}

CANONICAL_SET = {item['key'] for item in CMS_PLACEHOLDER_CATALOG}
ALIAS_TO_CANONICAL = {}
for _entry in CMS_PLACEHOLDER_CATALOG:
    ALIAS_TO_CANONICAL[_entry['key']] = _entry['key']
    for _al in _entry.get('aliases', []):
        ALIAS_TO_CANONICAL[_al] = _entry['key']

DEFAULT_TEACHER_ALLOWED_PLACEHOLDERS = {
    item['key'] for item in CMS_PLACEHOLDER_CATALOG if item.get('default_teacher_allowed')
}

_PLACEHOLDER_RE = re.compile(r'\{([a-z][a-z0-9_]*)\}')


def get_teacher_allowed_placeholders():
    """Return set of canonical placeholder keys currently enabled for Teachers by Admin."""
    rec = SiteInfo.query.filter_by(key=CMS_PERMISSIONS_SITEINFO_KEY).first()
    if not rec or not (rec.content or '').strip():
        return set(DEFAULT_TEACHER_ALLOWED_PLACEHOLDERS)
    try:
        data = json.loads(rec.content)
        allowed = data.get('teacher_allowed', [])
        if isinstance(allowed, list):
            return {k for k in allowed if k in CANONICAL_SET}
    except (ValueError, TypeError):
        pass
    return set(DEFAULT_TEACHER_ALLOWED_PLACEHOLDERS)


def save_teacher_allowed_placeholders(allowed_keys):
    """Persist Admin's teacher-allowed placeholder keys inside SiteInfo."""
    clean_sorted = sorted({k for k in (allowed_keys or []) if k in CANONICAL_SET})
    payload = json.dumps({'teacher_allowed': clean_sorted}, ensure_ascii=False)
    rec = SiteInfo.query.filter_by(key=CMS_PERMISSIONS_SITEINFO_KEY).first()
    if not rec:
        rec = SiteInfo(
            key=CMS_PERMISSIONS_SITEINFO_KEY,
            title='CMS Placeholder Teacher Permissions',
            title_kurdish='دەسەڵاتی نیشانە زیندووەکان بۆ مامۆستایان',
            content=payload,
            content_kurdish='',
        )
        db.session.add(rec)
    else:
        rec.content = payload
    return clean_sorted


def compute_live_placeholder_values(subject=None, page=None, lang='en'):
    """Query live SQLAlchemy database metrics and return string map for all keys & aliases."""
    subj_count = db.session.query(func.count(Subject.id)).scalar() or 0
    pub_subj_count = db.session.query(func.count(Subject.id)).filter(Subject.is_public.is_(True)).scalar() or 0
    lec_count = db.session.query(func.count(Page.id)).scalar() or 0
    q_count = db.session.query(func.count(Question.id)).scalar() or 0
    res_count = db.session.query(func.count(Resource.id)).scalar() or 0
    tool_count = db.session.query(func.count(Tool.id)).scalar() or 0
    faq_count = db.session.query(func.count(FaqItem.id)).scalar() or 0
    dept_count = db.session.query(func.count(Department.id)).scalar() or 0

    teacher_count = db.session.query(func.count(User.id)).filter(User.is_admin.is_(False)).scalar() or 0
    admin_count = db.session.query(func.count(User.id)).filter(User.is_admin.is_(True)).scalar() or 0
    staff_count = teacher_count + admin_count

    student_count = db.session.query(func.count(Student.id)).filter(Student.is_student.is_(True)).scalar() or 0
    guest_count = db.session.query(func.count(Student.id)).filter(Student.is_student.is_(False)).scalar() or 0
    portal_count = student_count + guest_count

    results_count = db.session.query(func.count(ExamResult.id)).scalar() or 0
    priv_exams_count = db.session.query(func.count(PrivateExam.id)).scalar() or 0
    comments_count = db.session.query(func.count(PageComment.id)).scalar() or 0
    avg_raw = db.session.query(func.avg(ExamResult.score)).scalar()
    avg_score_pct = round(float(avg_raw), 1) if avg_raw is not None else 0
    if isinstance(avg_score_pct, float) and avg_score_pct.is_integer():
        avg_score_pct = int(avg_score_pct)
    pass_cnt = db.session.query(func.count(ExamResult.id)).filter(ExamResult.score >= 50).scalar() or 0
    pass_rate = round((pass_cnt / results_count) * 100) if results_count else 0

    done_lecs = db.session.query(func.count(LectureProgress.id)).filter(LectureProgress.is_completed.is_(True)).scalar() or 0
    bm_lecs = db.session.query(func.count(LectureProgress.id)).filter(LectureProgress.is_bookmarked.is_(True)).scalar() or 0

    now = datetime.utcnow()

    # Context values (current subject / lecture if provided)
    if subject is None and page is not None:
        subject = getattr(page, 'subject', None)

    if subject is not None:
        s_name = subject.display_name(lang)
        s_lecs = db.session.query(func.count(Page.id)).filter(Page.subject_id == subject.id).scalar() or 0
        s_qs = db.session.query(func.count(Question.id)).filter(Question.subject_id == subject.id).scalar() or 0
        links = SubjectTeacher.query.filter_by(subject_id=subject.id).all()
        t_ids = {subject.teacher_id} | {l.teacher_id for l in links if l.teacher_id}
        vis_names = []
        for l in links:
            if l.show_name and l.teacher:
                vis_names.append(l.teacher.display_name(lang))
        if not vis_names and subject.teacher:
            vis_names.append(subject.teacher.display_name(lang))
        s_teachers_str = ', '.join(vis_names) if vis_names else '—'
        s_stu_ids = {
            row[0] for row in db.session.query(StudentTeacher.student_id)
            .filter(StudentTeacher.teacher_id.in_(list(t_ids)))
            .all()
        } if t_ids else set()
        s_students = len(s_stu_ids)
        s_dept = subject.department.display_name(lang) if getattr(subject, 'department', None) else '—'
    else:
        s_name = _('Selected Subject')
        s_lecs = lec_count
        s_qs = q_count
        s_teachers_str = _('Assigned Teacher(s)')
        s_students = student_count
        s_dept = _('General')

    if page is not None:
        l_title = page.display_title(lang)
        l_res = db.session.query(func.count(Resource.id)).filter(Resource.page_id == page.id).scalar() or 0
        l_quiz_q = db.session.query(func.count(Question.id)).filter(Question.page_id == page.id).scalar() or 0
    else:
        l_title = _('Selected Lecture')
        l_res = res_count
        l_quiz_q = 0

    canonical_values = {
        'subjects_count': str(subj_count),
        'public_subjects_count': str(pub_subj_count),
        'lectures_count': str(lec_count),
        'questions_count': str(q_count),
        'resources_count': str(res_count),
        'tools_count': str(tool_count),
        'faqs_count': str(faq_count),
        'departments_count': str(dept_count),
        'teachers_count': str(teacher_count),
        'admins_count': str(admin_count),
        'staff_count': str(staff_count),
        'students_count': str(student_count),
        'guests_count': str(guest_count),
        'portal_accounts_count': str(portal_count),
        'exam_results_count': str(results_count),
        'private_exams_count': str(priv_exams_count),
        'comments_count': str(comments_count),
        'average_score_pct': str(avg_score_pct),
        'pass_rate_pct': str(pass_rate),
        'completed_lectures_count': str(done_lecs),
        'bookmarked_lectures_count': str(bm_lecs),
        'subject_name': str(s_name),
        'subject_lectures_count': str(s_lecs),
        'subject_questions_count': str(s_qs),
        'subject_teachers_names': str(s_teachers_str),
        'subject_students_count': str(s_students),
        'subject_department_name': str(s_dept),
        'lecture_title': str(l_title),
        'lecture_resources_count': str(l_res),
        'lecture_quiz_questions_count': str(l_quiz_q),
        'current_year': str(now.year),
        'current_date': now.strftime('%Y-%m-%d'),
    }

    # Populate aliases identically
    full_values = dict(canonical_values)
    for alias, canonical in ALIAS_TO_CANONICAL.items():
        if canonical in canonical_values:
            full_values[alias] = canonical_values[canonical]
    return full_values


def render_cms_placeholders(html_text, *, subject=None, page=None, allow_all=True, lang='en', values_cache=None):
    """
    Safely substitute registered `{key}` CMS placeholders from live DB metrics.
    - Unregistered keys and LaTeX `{...}` commands (e.g. prefixed with `\\`) are preserved untouched.
    - When `allow_all=False` (Teacher-authored content), only Admin-permitted placeholders resolve.
    """
    if not html_text or '{' not in html_text:
        return html_text

    values = values_cache if values_cache is not None else compute_live_placeholder_values(
        subject=subject, page=page, lang=lang
    )
    allowed_set = CANONICAL_SET if allow_all else get_teacher_allowed_placeholders()

    def _replace(match):
        # Never touch LaTeX constructs like \frac{...}, \text{...}, or x^{...}
        if match.start() > 0 and html_text[match.start() - 1] in ('\\', '^', '_'):
            return match.group(0)
        token = match.group(1)
        canonical = ALIAS_TO_CANONICAL.get(token)
        if not canonical or canonical not in allowed_set:
            return match.group(0)
        return values.get(token, match.group(0))

    return _PLACEHOLDER_RE.sub(_replace, html_text)


def build_tinymce_helper_context(is_admin=True, subject=None, page=None, lang='en'):
    """
    Prepare all data for the 2-tab [Live Placeholders | Teacher Help Guide] reference card
    displayed alongside TinyMCE editors.
    """
    teacher_allowed = get_teacher_allowed_placeholders()
    values = compute_live_placeholder_values(subject=subject, page=page, lang=lang)

    items = []
    for entry in CMS_PLACEHOLDER_CATALOG:
        canonical = entry['key']
        is_allowed_for_teacher = canonical in teacher_allowed
        if not is_admin and not is_allowed_for_teacher:
            continue
        cat_en, cat_ku = CATEGORY_LABELS.get(entry['category'], ('General', 'گشتی'))
        raw_example = entry['example_ku'] if lang == 'ku' else entry['example_en']
        live_example = render_cms_placeholders(
            raw_example, subject=subject, page=page, allow_all=True, lang=lang, values_cache=values
        )
        items.append({
            'key': canonical,
            'token': '{' + canonical + '}',
            'aliases': ['{' + a + '}' for a in entry.get('aliases', [])],
            'category': entry['category'],
            'category_label': cat_ku if lang == 'ku' else cat_en,
            'label': entry['label_ku'] if lang == 'ku' else entry['label_en'],
            'description': entry['desc_ku'] if lang == 'ku' else entry['desc_en'],
            'example_raw': raw_example,
            'example_live': live_example,
            'live_value': values.get(canonical, '0'),
            'teacher_enabled': is_allowed_for_teacher,
            'context_only': bool(entry.get('context_only')),
        })

    help_rec = SiteInfo.query.filter_by(key='help_teacher').first()
    help_title = help_rec.display_title(lang) if (help_rec and help_rec.display_title(lang)) else _('How to Use (Teacher)')
    raw_help = help_rec.display_content(lang) if help_rec else ''
    teacher_help_html = render_cms_placeholders(
        raw_help, subject=subject, page=page, allow_all=True, lang=lang, values_cache=values
    ) if raw_help else ''

    return {
        'is_admin_view': bool(is_admin),
        'placeholder_items': items,
        'teacher_allowed_set': teacher_allowed,
        'category_labels': CATEGORY_LABELS,
        'teacher_help_title': help_title,
        'teacher_help_html': teacher_help_html,
    }
