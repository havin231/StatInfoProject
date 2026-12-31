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


def get_teacher_subjects(teacher_id):
    """Return deduplicated Subject rows taught by a teacher (via SubjectTeacher or primary teacher_id)."""
    from app.models import Subject, SubjectTeacher
    by_id = {}
    for link in SubjectTeacher.query.filter_by(teacher_id=teacher_id).all():
        if link.subject:
            by_id[link.subject.id] = link.subject
    for subj in Subject.query.filter_by(teacher_id=teacher_id).all():
        if subj:
            by_id[subj.id] = subj
    return list(by_id.values())


def is_teacher_name_public(teacher, subjects=None, subject_links=None):
    """
    True when a teacher allows showing their name publicly in the student/guest portal:
    - False if `profile_public` or `profile_show_name` is disabled.
    - If they teach at least one subject, also False when `show_name_on_subject` is False
      AND none of their SubjectTeacher links has `show_name=True`.
    """
    if not teacher:
        return False
    if not (getattr(teacher, 'profile_public', False) and getattr(teacher, 'profile_show_name', False)):
        return False
    if subjects is None:
        subjects = get_teacher_subjects(teacher.id)
    if subjects:
        if getattr(teacher, 'show_name_on_subject', False):
            return True
        if subject_links is None:
            from app.models import SubjectTeacher
            subject_links = SubjectTeacher.query.filter_by(teacher_id=teacher.id).all()
        return any(bool(getattr(lk, 'show_name', False)) for lk in subject_links)
    return True


def format_teacher_portal_label(teacher, lang='en', subjects=None, subject_links=None):
    """
    Format a teacher's display label in the student/guest portal messaging UI:
    - Private name: "<Subject Names> (Teacher)" (or "Teacher" / "Administrator" if 0 subjects)
    - Public name with exactly 1 subject: "<Teacher Name> (<Subject Name>)"
    - Public name with 0 or 2+ subjects: "<Teacher Name>"
    """
    if subjects is None:
        subjects = get_teacher_subjects(teacher.id)
    subj_names = sorted({(s.display_name(lang) or '').strip() for s in subjects if s and (s.display_name(lang) or '').strip()})
    if is_teacher_name_public(teacher, subjects=subjects, subject_links=subject_links):
        name = teacher.display_name(lang)
        if len(subj_names) == 1:
            return f"{name} ({subj_names[0]})"
        return name
    if subj_names:
        return f"{', '.join(subj_names)} ({_('Teacher')})"
    return _('Administrator') if getattr(teacher, 'is_admin', False) else _('Teacher')


def log_admin_audit(action_type, target_type='', target_id='', summary='', details=None, commit=False):
    """Safely record an immutable AdminAuditLog entry for sensitive staff/admin actions."""
    try:
        from flask import current_app, has_request_context, request
        from app import db
        from app.models import AdminAuditLog

        actor_id = None
        actor_name = 'System'
        actor_email = None
        ip_addr = None

        if current_user and getattr(current_user, 'is_authenticated', False):
            actor_id = getattr(current_user, 'id', None)
            actor_name = getattr(current_user, 'username', None) or 'Staff'
            actor_email = getattr(current_user, 'email', None)

        if has_request_context():
            ip_addr = (request.headers.get('X-Forwarded-For') or request.remote_addr or '')[:64]

        details_str = None
        if details is not None:
            details_str = details if isinstance(details, str) else json.dumps(details, default=str)

        entry = AdminAuditLog(
            actor_user_id=actor_id,
            actor_name=str(actor_name)[:120],
            actor_email=(str(actor_email)[:120] if actor_email else None),
            action_type=str(action_type)[:80],
            target_type=(str(target_type)[:60] if target_type else None),
            target_id=(str(target_id)[:60] if target_id not in (None, '') else None),
            summary=(str(summary) or str(action_type))[:2000],
            details_json=details_str,
            ip_address=ip_addr or None,
        )
        db.session.add(entry)
        if commit:
            db.session.commit()
    except Exception:
        try:
            from app import db
            db.session.rollback()
        except Exception:
            pass


def collect_system_health():
    """Gather comprehensive system health & diagnostics for Admin HQ and /admin/health."""
    import importlib.metadata
    import os
    import sys
    import time
    from datetime import datetime, timedelta
    import sqlalchemy
    from flask import current_app
    from sqlalchemy import text
    from app import db
    from app.models import EmailSenderAccount, ErrorReport
    from app.email_service import get_email_settings, get_email_pool_status

    try:
        flask_ver = importlib.metadata.version('flask')
    except Exception:
        flask_ver = '?'

    # 1. DB ping & dialect
    db_dialect = db.engine.dialect.name
    db_ok = False
    db_latency_ms = None
    db_error = None
    t0 = time.perf_counter()
    try:
        db.session.execute(text('SELECT 1'))
        db_latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        db_ok = True
    except Exception as exc:
        db_error = str(exc)

    # 2. SMTP / Email pool & cooldowns
    pool_status = get_email_pool_status()
    now = datetime.utcnow()
    active_cooldown_count = EmailSenderAccount.query.filter(
        EmailSenderAccount.is_active == True,
        EmailSenderAccount.cooldown_until.isnot(None),
        EmailSenderAccount.cooldown_until > now,
    ).count()

    # 3. Auto-backup status & age
    es = get_email_settings()
    last_backup_at = es.last_auto_backup_at
    last_backup_filename = es.last_backup_filename
    last_backup_size_kb = es.last_backup_size_kb
    last_backup_status = es.last_backup_status
    effective_hours = int(pool_status.get('effective_backup_hours') or es.backup_interval_hours or 6)
    backup_overdue = False
    if es.auto_backup_enabled:
        if not last_backup_at:
            backup_overdue = True
        else:
            backup_overdue = (now - last_backup_at) > timedelta(hours=max(12, effective_hours * 2))

    # 4. Open 500 error reports & queue depth
    open_errors_count = ErrorReport.query.filter_by(status='open').count()
    email_queue_pending = 0
    email_queue_dead_letter = 0
    try:
        from app.email_service import get_email_queue_stats
        q_stats = get_email_queue_stats()
        email_queue_pending = q_stats.get('active', 0)
        email_queue_dead_letter = q_stats.get('dead_letter', 0)
    except Exception:
        pass

    # 5. Instance folder disk usage
    instance_bytes = 0
    inst_path = current_app.instance_path
    if inst_path and os.path.isdir(inst_path):
        for root, _dirs, files in os.walk(inst_path):
            for fname in files:
                fpath = os.path.join(root, fname)
                try:
                    instance_bytes += os.path.getsize(fpath)
                except OSError:
                    pass
    instance_disk_mb = round(instance_bytes / (1024 * 1024), 2)

    # 6. Runtime & Alembic head status
    alembic_current = 'Unstamped'
    alembic_head = 'Unknown'
    alembic_up_to_date = False
    try:
        from alembic.config import Config as AlembicConfig
        from alembic.runtime.migration import MigrationContext
        from alembic.script import ScriptDirectory

        mig_dir = os.path.join(current_app.root_path, '..', 'migrations')
        ini_path = os.path.join(mig_dir, 'alembic.ini')
        if os.path.isfile(ini_path):
            acfg = AlembicConfig(ini_path)
            acfg.set_main_option('script_location', mig_dir)
            script_dir = ScriptDirectory.from_config(acfg)
            heads = script_dir.get_heads()
            alembic_head = heads[0] if heads else 'None'
            with db.engine.connect() as conn:
                mctx = MigrationContext.configure(conn)
                rev = mctx.get_current_revision()
                alembic_current = rev or 'Unstamped (dev/test)'
                alembic_up_to_date = bool(rev and rev in heads)
    except Exception:
        pass

    # 7. Actionable HQ alerts
    alerts = []
    if not db_ok:
        alerts.append({
            'level': 'danger',
            'title': _('Database connection error'),
            'detail': db_error or _('Ping failed'),
        })
    if open_errors_count > 0:
        alerts.append({
            'level': 'danger',
            'title': _('Open 500 Server Errors'),
            'detail': _('%(count)s unresolved server crash report(s) need triage.', count=open_errors_count),
        })
    if email_queue_dead_letter > 0:
        alerts.append({
            'level': 'warning',
            'title': _('Email Queue Dead-Letter Jobs'),
            'detail': _('%(count)s queued email(s) exhausted retries and need admin retry.', count=email_queue_dead_letter),
        })
    if pool_status.get('notifications_paused'):
        alerts.append({
            'level': 'warning',
            'title': _('Email Quota Protection Active'),
            'detail': _('Remaining daily email quota is low; notification emails are paused.'),
        })
    if active_cooldown_count > 0:
        alerts.append({
            'level': 'warning',
            'title': _('SMTP Sender Cooldown Active'),
            'detail': _('%(count)s email sender account(s) are currently in cooldown.', count=active_cooldown_count),
        })
    if backup_overdue:
        alerts.append({
            'level': 'warning',
            'title': _('Auto-Backup Overdue'),
            'detail': _('Scheduled automatic backup has not run recently.'),
        })

    return {
        'db_dialect': db_dialect,
        'db_ok': db_ok,
        'db_latency_ms': db_latency_ms,
        'db_error': db_error,
        'pool_status': pool_status,
        'active_cooldown_count': active_cooldown_count,
        'auto_backup_enabled': bool(es.auto_backup_enabled),
        'last_backup_at': last_backup_at,
        'last_backup_filename': last_backup_filename,
        'last_backup_size_kb': last_backup_size_kb,
        'last_backup_status': last_backup_status,
        'backup_overdue': backup_overdue,
        'open_errors_count': open_errors_count,
        'email_queue_pending': email_queue_pending,
        'email_queue_dead_letter': email_queue_dead_letter,
        'instance_disk_mb': instance_disk_mb,
        'python_version': sys.version.split()[0],
        'flask_version': flask_ver,
        'sqlalchemy_version': getattr(sqlalchemy, '__version__', '?'),
        'alembic_current': alembic_current,
        'alembic_head': alembic_head,
        'alembic_up_to_date': alembic_up_to_date,
        'alerts': alerts,
        'overall_ok': db_ok and not alerts,
    }


def _public_subjects_for_teachers(teacher_ids):
    """Return all public Subject objects owned or co-taught by any teacher in `teacher_ids`."""
    if not teacher_ids:
        return []
    from app.models import Subject, SubjectTeacher
    tset = set(teacher_ids)
    co_sids = {
        r[0] for r in SubjectTeacher.query.with_entities(SubjectTeacher.subject_id)
        .filter(SubjectTeacher.teacher_id.in_(list(tset))).all()
    }
    return Subject.query.filter(
        Subject.is_public.is_(True),
        (Subject.teacher_id.in_(list(tset))) | (Subject.id.in_(list(co_sids)) if co_sids else False),
    ).all()


def sync_student_to_department_teachers(student_obj, dept_id, actor_user=None):
    """
    Link a Student (`is_student=True`) to all Teachers in `dept_id` via StudentTeacher
    (idempotent — keeps manually added cross-department links) and lock those teachers'
    public subjects onto the Student's SubjectBookmarks.
    """
    if not student_obj or not getattr(student_obj, 'is_student', False) or not dept_id:
        return []
    from app import db
    from app.models import User, StudentTeacher, SubjectBookmark

    dept_teachers = User.query.filter_by(department_id=int(dept_id)).all()
    if not dept_teachers:
        return []

    existing_tids = {
        lk.teacher_id for lk in StudentTeacher.query.filter_by(student_id=student_obj.id).all()
    }
    added_teachers = []
    for t in dept_teachers:
        if t.id not in existing_tids:
            db.session.add(StudentTeacher(student_id=student_obj.id, teacher_id=t.id))
            existing_tids.add(t.id)
            added_teachers.append(t)

    dept_tids = [t.id for t in dept_teachers]
    pub_subjects = _public_subjects_for_teachers(dept_tids)
    if pub_subjects:
        locker_id = actor_user.id if actor_user else dept_tids[0]
        existing_bms = {
            bm.subject_id: bm
            for bm in SubjectBookmark.query.filter_by(student_record_id=student_obj.id).all()
        }
        for subj in pub_subjects:
            bm = existing_bms.get(subj.id)
            if bm:
                bm.is_locked = True
                if not bm.locked_by_teacher_id:
                    bm.locked_by_teacher_id = subj.teacher_id or locker_id
            else:
                db.session.add(SubjectBookmark(
                    student_record_id=student_obj.id,
                    subject_id=subj.id,
                    is_locked=True,
                    locked_by_teacher_id=subj.teacher_id or locker_id,
                ))
    return added_teachers


def sync_teacher_to_department_students(teacher_obj, dept_id):
    """
    Link a Teacher to all active Students currently in `dept_id` and lock that
    teacher's public subjects onto those students.
    """
    if not teacher_obj or not dept_id:
        return 0
    from app import db
    from app.models import Student, StudentTeacher, SubjectBookmark

    dept_students = Student.query.filter_by(is_student=True, department_id=int(dept_id)).all()
    if not dept_students:
        return 0

    existing_sids = {
        lk.student_id for lk in StudentTeacher.query.filter_by(teacher_id=teacher_obj.id).all()
    }
    pub_subjects = _public_subjects_for_teachers([teacher_obj.id])
    linked_count = 0

    for stu in dept_students:
        if stu.id not in existing_sids:
            db.session.add(StudentTeacher(student_id=stu.id, teacher_id=teacher_obj.id))
            existing_sids.add(stu.id)
            linked_count += 1
        if pub_subjects:
            existing_bms = {
                bm.subject_id: bm
                for bm in SubjectBookmark.query.filter_by(student_record_id=stu.id).all()
            }
            for subj in pub_subjects:
                bm = existing_bms.get(subj.id)
                if bm:
                    bm.is_locked = True
                    if not bm.locked_by_teacher_id:
                        bm.locked_by_teacher_id = teacher_obj.id
                else:
                    db.session.add(SubjectBookmark(
                        student_record_id=stu.id,
                        subject_id=subj.id,
                        is_locked=True,
                        locked_by_teacher_id=teacher_obj.id,
                    ))
    return linked_count


def cascade_department_rename(dept_obj):
    """Keep denormalized Student.department_en / department_ku synced whenever a Department is updated."""
    if not dept_obj:
        return 0
    from app.models import Student
    return Student.query.filter_by(department_id=dept_obj.id).update(
        {
            'department_en': dept_obj.name_en,
            'department_ku': (dept_obj.name_ku or dept_obj.name_en),
        },
        synchronize_session=False,
    )
