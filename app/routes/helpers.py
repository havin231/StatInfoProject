import json
import re
import secrets
from flask import url_for
from flask_login import current_user
from flask_babel import gettext as _
from sqlalchemy import func


def can_edit_subject(subject, user=current_user):
    """
    Check if a user can edit a subject.

    v0.5.0 - Multi-Teacher Support:
    - Admin can edit any subject
    - Primary teacher (original creator) can edit
    - Any co-teacher assigned to the subject can edit

    Args:
        subject: Subject model instance
        user: User model instance (defaults to current_user)

    Returns:
        bool: True if user has edit permission, False otherwise
    """
    if user is None or not getattr(user, 'is_authenticated', False):
        return False

    # Admin can edit anything
    if user.is_admin:
        return True

    # Check if user is in the subject's teacher assignments
    from app.models import SubjectTeacher
    assignment = SubjectTeacher.query.filter_by(
        subject_id=subject.id,
        teacher_id=user.id
    ).first()

    return assignment is not None


def _generate_unique_8char_code(length=8):
    """
    Generate an unambiguous uppercase alphanumeric code guaranteed unique across
    Student, GuestAccount, CommentGuest, and ExamGuest code tables.
    """
    from app.models import Student, GuestAccount, CommentGuest, ExamGuest
    alphabet = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'
    code_len = max(8, length)
    while True:
        code = ''.join(secrets.choice(alphabet) for _ in range(code_len))
        if (
            not Student.query.filter_by(student_code=code).first()
            and not GuestAccount.query.filter_by(guest_code=code).first()
            and not CommentGuest.query.filter_by(guest_code=code).first()
            and not ExamGuest.query.filter_by(guest_code=code).first()
        ):
            return code


def generate_student_code(length=8):
    """Generates a cryptographically secure, unique student code (>= 8 chars)."""
    return _generate_unique_8char_code(length)


def generate_unified_guest_code(length=8):
    """Generates a unified 8-char code for verified Guests (Comments, Feedback, Public Exams)."""
    return _generate_unique_8char_code(length)


def generate_comment_guest_code(length=8):
    """Generates a separate 8-char code for legacy lecture comment guests."""
    return _generate_unique_8char_code(length)


def generate_exam_guest_code(length=8):
    """Generates a separate 8-char code for legacy public exam/quiz guests."""
    return _generate_unique_8char_code(length)


def generate_unique_portal_code():
    """
    Generate a unique 6-digit numeric portal confirmation code guaranteed unique
    across both GuestAccount.portal_code and Student.portal_code.
    """
    from app.models import GuestAccount, Student
    while True:
        code = f"{secrets.randbelow(1000000):06d}"
        if (
            not GuestAccount.query.filter_by(portal_code=code).first()
            and not Student.query.filter_by(portal_code=code).first()
        ):
            return code


def find_account_by_email(raw_email):
    """Return the unified Guest/Student record matching normalized email (case-insensitive), or None."""
    email = (raw_email or '').strip().lower()
    if not email:
        return None
    from app.models import Student
    return Student.query.filter(func.lower(Student.email) == email).first()


def find_account_by_code(raw_code):
    """Return the unified Guest/Student record matching uppercase 8-char access code, or None."""
    code = (raw_code or '').strip().upper()
    if not code:
        return None
    from app.models import Student
    return Student.query.filter(func.upper(Student.student_code) == code).first()


def find_guest_by_email(raw_email):
    """
    Return the first account/guest record matching a normalized email address across
    unified Student, legacy GuestAccount, legacy CommentGuest, or legacy ExamGuest.
    """
    email = (raw_email or '').strip().lower()
    if not email:
        return None
    from app.models import Student, GuestAccount, CommentGuest, ExamGuest
    uni = Student.query.filter(func.lower(Student.email) == email).first()
    if uni:
        return uni
    ga = GuestAccount.query.filter(func.lower(GuestAccount.email) == email).first()
    if ga:
        return ga
    cg = CommentGuest.query.filter(func.lower(CommentGuest.email) == email).first()
    if cg:
        return cg
    return ExamGuest.query.filter(func.lower(ExamGuest.email) == email).first()


def resolve_guest_by_code(raw_code):
    """
    Look up an 8-char code across unified Student, legacy GuestAccount,
    legacy CommentGuest, and legacy ExamGuest. Returns (kind_str, obj) or (None, None).
    """
    code = (raw_code or '').strip().upper()
    if not code:
        return None, None
    from app.models import Student, GuestAccount, CommentGuest, ExamGuest
    uni = Student.query.filter(func.upper(Student.student_code) == code).first()
    if uni:
        return ('student' if uni.is_student else 'unified'), uni
    ga = GuestAccount.query.filter_by(guest_code=code).first()
    if ga:
        return 'unified', ga
    cg = CommentGuest.query.filter_by(guest_code=code).first()
    if cg:
        return 'comment_legacy', cg
    eg = ExamGuest.query.filter_by(guest_code=code).first()
    if eg:
        return 'exam_legacy', eg
    return None, None


def generate_private_exam_token(length=16):
    """Generates a unique URL-safe token for a hidden PrivateExam link."""
    from app.models import PrivateExam
    alphabet = 'ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789'
    tok_len = max(12, length)
    while True:
        token = ''.join(secrets.choice(alphabet) for _ in range(tok_len))
        if not PrivateExam.query.filter_by(access_token=token).first():
            return token


def can_student_access_subject(student, subject):
    """
    Verify that a Student (is_student=True) is authorized to take hidden/restricted exams in `subject`.
    Returns True if `StudentTeacher` links `student.id` to `subject.teacher_id` OR to
    any teacher currently assigned to `subject` via `SubjectTeacher`.
    """
    if not student or not bool(getattr(student, 'is_student', True)) or not subject:
        return False
    from app.models import StudentTeacher, SubjectTeacher
    subject_teacher_ids = {
        st.teacher_id for st in SubjectTeacher.query.filter_by(subject_id=subject.id).all()
    }
    if subject.teacher_id:
        subject_teacher_ids.add(subject.teacher_id)

    if not subject_teacher_ids:
        return False

    link = StudentTeacher.query.filter(
        StudentTeacher.student_id == student.id,
        StudentTeacher.teacher_id.in_(subject_teacher_ids)
    ).first()
    return link is not None


def can_student_access_private_exam(student, private_exam):
    """
    Verify whether a unified account is permitted to open & submit a hidden `PrivateExam`.
    - Guests (is_student=False) are ALWAYS denied.
    - When `restrict_to_assigned_students` is True, only explicitly assigned students
      in `PrivateExamStudent` are permitted.
    - Legacy pre-v0.9.7 exams (restrict_to_assigned_students=False) fall back to
      `can_student_access_subject`.
    """
    if not student or not bool(getattr(student, 'is_student', False)) or not private_exam:
        return False
    if bool(getattr(private_exam, 'restrict_to_assigned_students', False)):
        from app.models import PrivateExamStudent
        return PrivateExamStudent.query.filter_by(
            private_exam_id=private_exam.id,
            student_id=student.id
        ).first() is not None
    return can_student_access_subject(student, private_exam.subject)


CONTACT_TYPE_DEFAULTS = {
    'email': {'label_en': 'Email', 'label_ku': 'ئیمەیڵ', 'icon': 'fas fa-envelope', 'color': 'primary'},
    'phone': {'label_en': 'Phone', 'label_ku': 'ژمارەی مۆبایل', 'icon': 'fas fa-phone', 'color': 'success'},
    'facebook': {'label_en': 'Facebook', 'label_ku': 'فەیسبووک', 'icon': 'fab fa-facebook', 'color': 'primary'},
    'instagram': {'label_en': 'Instagram', 'label_ku': 'ئینستاگرام', 'icon': 'fab fa-instagram', 'color': 'danger'},
    'x': {'label_en': 'X', 'label_ku': 'ئێکس (X)', 'icon': 'fab fa-x-twitter', 'color': 'secondary'},
    'whatsapp': {'label_en': 'WhatsApp', 'label_ku': 'واتساپ', 'icon': 'fab fa-whatsapp', 'color': 'success'},
    'telegram': {'label_en': 'Telegram', 'label_ku': 'تێلیگرام', 'icon': 'fab fa-telegram', 'color': 'info'},
    'youtube': {'label_en': 'YouTube', 'label_ku': 'یوتیوب', 'icon': 'fab fa-youtube', 'color': 'danger'},
    'linkedin': {'label_en': 'LinkedIn', 'label_ku': 'لینکدئین', 'icon': 'fab fa-linkedin', 'color': 'primary'},
    'website': {'label_en': 'Website', 'label_ku': 'ماڵپەڕ', 'icon': 'fas fa-globe', 'color': 'info'},
    'custom': {'label_en': 'Link', 'label_ku': 'بەستەر', 'icon': 'fas fa-link', 'color': 'secondary'},
}


def normalize_contact_url(item_type, value, explicit_url=None):
    """Build a safe clickable href (mailto:, tel:, or https://...) for a FooterContactItem."""
    t = (item_type or 'custom').strip().lower()
    raw_url = (explicit_url or '').strip()
    raw_val = (value or '').strip()
    target = raw_url or raw_val
    if not target:
        return None

    low = target.lower()
    if low.startswith(('javascript:', 'data:', 'vbscript:')):
        return None

    if t == 'email' and not raw_url:
        clean_em = raw_val.replace('mailto:', '', 1).strip()
        return f'mailto:{clean_em}' if '@' in clean_em else None
    if t == 'phone' and not raw_url:
        clean_ph = re.sub(r'[^0-9+\-() ]', '', raw_val.replace('tel:', '', 1)).strip()
        digits = re.sub(r'[^0-9+]', '', clean_ph)
        return f'tel:{digits}' if digits else None

    if low.startswith(('http://', 'https://', 'mailto:', 'tel:')):
        return target

    handle = target.lstrip('@').strip('/')
    if not handle:
        return None
    if t == 'facebook':
        if 'facebook.com' in low or 'fb.com' in low:
            return f'https://{target.lstrip("/")}'
        return f'https://facebook.com/{handle}'
    if t == 'instagram':
        if 'instagram.com' in low:
            return f'https://{target.lstrip("/")}'
        return f'https://instagram.com/{handle}'
    if t == 'x':
        if 'x.com' in low or 'twitter.com' in low:
            return f'https://{target.lstrip("/")}'
        return f'https://x.com/{handle}'
    if t == 'telegram':
        if 't.me' in low or 'telegram.me' in low:
            return f'https://{target.lstrip("/")}'
        return f'https://t.me/{handle}'
    if t == 'whatsapp':
        digits = re.sub(r'[^0-9]', '', handle)
        return f'https://wa.me/{digits}' if digits else f'https://{target}'

    return f'https://{target}'


DEFAULT_FOOTER_CONFIG = {
    'heading_en': 'Connect With Us',
    'heading_ku': 'پەیوەندیمان پێوە بکە',
    'layout': 'pills',
    'button_style': 'outline',
    'show_feedback_btn': True,
    'feedback_label_en': 'Send Feedback',
    'feedback_label_ku': 'ناردنی فیدباک',
}


def get_footer_config():
    """Return global Admin-editable footer appearance settings from SiteInfo('footer_config')."""
    from app.models import SiteInfo
    cfg = dict(DEFAULT_FOOTER_CONFIG)
    try:
        rec = SiteInfo.query.filter_by(key='footer_config').first()
        if rec and (rec.content or '').strip():
            parsed = json.loads(rec.content)
            if isinstance(parsed, dict):
                for k in DEFAULT_FOOTER_CONFIG:
                    if k in parsed and parsed[k] is not None:
                        cfg[k] = parsed[k]
    except Exception:
        pass
    return cfg


def ensure_default_footer_contacts():
    """Seed the 5 starter footer contact items (Email, Phone, Facebook, Instagram, X) when empty."""
    from app import db
    from app.models import EmailSettings, FooterContactItem
    existing = FooterContactItem.query.order_by(
        FooterContactItem.sort_order.asc(), FooterContactItem.id.asc()
    ).all()
    if existing:
        return existing
    try:
        es = EmailSettings.query.order_by(EmailSettings.id.asc()).first()
        site_email = (es.sender_email if es and es.sender_email and not es.sender_email.endswith('.local') else '')
        starter = [
            FooterContactItem(
                item_type='email',
                label_en='Website Email',
                label_ku='ئیمەیڵی ماڵپەڕ',
                value=site_email,
                url='',
                icon_class='fas fa-envelope',
                display_mode='icon_and_value',
                color_style='primary',
                is_visible=bool(site_email),
                sort_order=1,
            ),
            FooterContactItem(
                item_type='phone',
                label_en='Phone',
                label_ku='ژمارەی مۆبایل',
                value='',
                url='',
                icon_class='fas fa-phone',
                display_mode='icon_and_value',
                color_style='success',
                is_visible=False,
                sort_order=2,
            ),
            FooterContactItem(
                item_type='facebook',
                label_en='Facebook',
                label_ku='فەیسبووک',
                value='',
                url='',
                icon_class='fab fa-facebook',
                display_mode='icon_and_label',
                color_style='primary',
                is_visible=False,
                sort_order=3,
            ),
            FooterContactItem(
                item_type='instagram',
                label_en='Instagram',
                label_ku='ئینستاگرام',
                value='',
                url='',
                icon_class='fab fa-instagram',
                display_mode='icon_and_label',
                color_style='danger',
                is_visible=False,
                sort_order=4,
            ),
            FooterContactItem(
                item_type='x',
                label_en='X',
                label_ku='ئێکس (X)',
                value='',
                url='',
                icon_class='fab fa-x-twitter',
                display_mode='icon_and_label',
                color_style='secondary',
                is_visible=False,
                sort_order=5,
            ),
        ]
        db.session.add_all(starter)
        db.session.commit()
        return FooterContactItem.query.order_by(
            FooterContactItem.sort_order.asc(), FooterContactItem.id.asc()
        ).all()
    except Exception:
        db.session.rollback()
        return []


def _should_show_teacher_in_comment(comment, subject):
    """Determine whether a teacher/admin comment/reply reveals the author's name publicly."""
    if not comment or not comment.is_teacher_reply or not comment.author_user:
        return False
    user = comment.author_user
    from app.models import SubjectTeacher
    assign = SubjectTeacher.query.filter_by(
        subject_id=subject.id,
        teacher_id=user.id
    ).first()
    if assign:
        return bool(assign.show_name)
    return bool(user.show_name_on_subject)


def get_reply_display_name(comment, subject, lang='en'):
    """
    Return the public display name for a teacher/admin comment or reply on a lecture.
    If the teacher has chosen to hide their name (`show_name=False`),
    returns localized 'From Teacher' so anonymity is preserved.
    """
    if not comment or not comment.is_teacher_reply:
        return comment.author_name if comment else ''

    user = comment.author_user
    if not user:
        return _('From Teacher')

    if _should_show_teacher_in_comment(comment, subject):
        return user.display_name(lang)

    return _('From Teacher')


def get_comment_author_profile_url(comment, subject):
    """
    Return public profile URL for a visible teacher comment/reply if their profile is public.
    """
    if not _should_show_teacher_in_comment(comment, subject):
        return None
    user = comment.author_user
    if not user or not bool(user.profile_public):
        return None
    return url_for('public.teacher_public_profile', user_id=user.id)
