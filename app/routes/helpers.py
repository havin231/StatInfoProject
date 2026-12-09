import secrets
from flask import url_for
from flask_login import current_user
from flask_babel import gettext as _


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


def find_guest_by_email(raw_email):
    """
    Return the first Guest record matching a normalized email address across
    GuestAccount, legacy CommentGuest, or legacy ExamGuest.
    """
    email = (raw_email or '').strip().lower()
    if not email:
        return None
    from app.models import GuestAccount, CommentGuest, ExamGuest
    ga = GuestAccount.query.filter_by(email=email).first()
    if ga:
        return ga
    cg = CommentGuest.query.filter_by(email=email).first()
    if cg:
        return cg
    return ExamGuest.query.filter_by(email=email).first()


def resolve_guest_by_code(raw_code):
    """
    Look up an 8-char Guest Code across GuestAccount ('unified'),
    legacy CommentGuest ('comment_legacy'), and legacy ExamGuest ('exam_legacy').
    Returns (kind_str, obj) or (None, None).
    """
    code = (raw_code or '').strip().upper()
    if not code:
        return None, None
    from app.models import GuestAccount, CommentGuest, ExamGuest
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
    Verify that a Student is authorized to take hidden/restricted exams in `subject`.
    Returns True if `StudentTeacher` links `student.id` to `subject.teacher_id` OR to
    any teacher currently assigned to `subject` via `SubjectTeacher`.
    """
    if not student or not subject:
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
