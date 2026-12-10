from datetime import timedelta
from flask import Flask, render_template, session
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import text, func, or_
from flask_login import LoginManager
from flask_bcrypt import Bcrypt
from flask_wtf.csrf import CSRFProtect
from flask_babel import Babel, get_locale as babel_get_locale
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from config import Config

def select_locale():
    """
    Locale selector for Flask-Babel.
    Priority: 1. Session  2. DB (Teacher/Admin)  3. Default 'en'

    IMPORTANT: Session ALWAYS takes priority so the language toggle works immediately.
    The DB value is only used as a fallback for users who haven't toggled yet
    (e.g., fresh login from a new browser).
    """
    from flask import current_app, has_request_context
    from flask_login import current_user

    VALID_LOCALES = {'en', 'ku'}

    current_app.logger.debug(f"select_locale() called, has_request_context: {has_request_context()}")

    # Check if we're in request context before accessing session
    if has_request_context():
        # 1. SESSION FIRST — single source of truth for the toggle
        lang = session.get('lang')
        current_app.logger.debug(f"select_locale() session.get('lang'): {lang}")
        if lang and lang in VALID_LOCALES:
            current_app.logger.debug(f"select_locale() returning from session: {lang}")
            return lang
        else:
            current_app.logger.debug(f"select_locale() session lang invalid or missing: {lang}")
    else:
        current_app.logger.debug("select_locale() no request context, skipping session checks")

    # 2. DB SECOND — Teacher/Admin or active Guest/Student preferred_lang (fallback only)
    try:
        if current_user and current_user.is_authenticated and hasattr(current_user, 'preferred_lang'):
            db_lang = current_user.preferred_lang
            if db_lang and db_lang in VALID_LOCALES:
                current_app.logger.debug(f"select_locale() returning from user DB: {db_lang}")
                return db_lang
    except Exception:
        pass

    try:
        if has_request_context():
            from app.routes.portal import get_active_portal_account
            _p_type, p_acc = get_active_portal_account()
            if p_acc and getattr(p_acc, 'preferred_lang', None) in VALID_LOCALES:
                return p_acc.preferred_lang
    except Exception:
        pass

    # 3. DEFAULT
    current_app.logger.debug("select_locale() returning default: en")
    return 'en'

# --- EXTENSION INITIALIZATION ---
# We create the extension instances here, but they are not attached to the app yet.
# They will be initialized inside the create_app function.

db = SQLAlchemy()
bcrypt = Bcrypt()
csrf = CSRFProtect()
babel = Babel()
limiter = Limiter(key_func=get_remote_address, default_limits=[])

login_manager = LoginManager()
# The login_view tells Flask-Login where to redirect users if they try to access a protected page.
# 'auth.login' refers to the login route in the 'auth' blueprint.
login_manager.login_view = 'auth.login'
login_manager.login_message_category = 'info' # Bootstrap class for flash message

def migrate_legacy_guests_to_unified_records():
    """
    Idempotently migrate any legacy `GuestAccount` rows into unified `Student` (`student_record`)
    rows (`is_student=False`) and backfill `student_record_id` links on ExamResult, PageComment,
    UserFeedback, and PortalNotification with zero data loss.
    """
    try:
        from app.models import (
            ExamResult, GuestAccount, PageComment, PortalNotification, Student, UserFeedback
        )
        from app.routes.helpers import generate_student_code

        legacy_guests = GuestAccount.query.order_by(GuestAccount.id.asc()).all()
        if not legacy_guests:
            return

        for ga in legacy_guests:
            clean_email = (ga.email or '').strip().lower()
            stu = Student.query.filter_by(linked_guest_account_id=ga.id).first()
            if not stu and clean_email:
                stu = Student.query.filter(func.lower(Student.email) == clean_email).first()

            if not stu:
                raw_code = (ga.guest_code or '').strip().upper()
                if raw_code and not Student.query.filter_by(student_code=raw_code).first():
                    code = raw_code
                else:
                    code = generate_student_code(8)
                fallback_name = (ga.name or '').strip() or (clean_email.split('@')[0] if clean_email else 'Guest')
                stu = Student(
                    is_student=False,
                    name_en=fallback_name[:100],
                    name_ku=fallback_name[:100],
                    email=clean_email or None,
                    email_verified=bool(ga.email_verified),
                    email_notifications_enabled=bool(ga.email_notifications_enabled),
                    preferred_lang=ga.preferred_lang or 'en',
                    portal_code=None,
                    birth_date=ga.birth_date,
                    gender=(ga.gender or 'male'),
                    department_en='',
                    department_ku='',
                    bio_en=ga.personality_info,
                    bio_ku=None,
                    student_code=code,
                    linked_guest_account_id=ga.id,
                    created_at=ga.created_at,
                )
                db.session.add(stu)
                db.session.flush()
            else:
                if not stu.linked_guest_account_id:
                    stu.linked_guest_account_id = ga.id
                if not (stu.bio_en or '').strip() and (ga.personality_info or '').strip():
                    stu.bio_en = ga.personality_info

            ExamResult.query.filter_by(
                guest_account_id=ga.id, student_record_id=None
            ).update({'student_record_id': stu.id}, synchronize_session=False)
            PageComment.query.filter_by(
                guest_account_id=ga.id, student_record_id=None
            ).update({'student_record_id': stu.id}, synchronize_session=False)
            UserFeedback.query.filter_by(
                guest_account_id=ga.id, student_record_id=None
            ).update({'student_record_id': stu.id}, synchronize_session=False)
            PortalNotification.query.filter_by(
                guest_account_id=ga.id, student_record_id=None
            ).update({'student_record_id': stu.id}, synchronize_session=False)

        db.session.commit()
    except Exception:
        db.session.rollback()


def create_app(config_class=Config):
    """
    Application Factory function.
    Creates and configures an instance of the Flask application.
    """
    app = Flask(__name__)
    app.config.from_object(config_class)
    app.config.setdefault('PERMANENT_SESSION_LIFETIME', timedelta(days=7))

    @app.context_processor
    def inject_locale():
        req_verif = True
        portal_ctx = None
        footer_contacts = []
        footer_cfg = {}
        try:
            from app.models import EmailSettings, FooterContactItem, PortalNotification
            from app.routes.helpers import get_footer_config

            es = EmailSettings.query.order_by(EmailSettings.id.asc()).first()
            if es is not None:
                req_verif = bool(es.require_email_verification)

            footer_contacts = (
                FooterContactItem.query
                .filter_by(is_visible=True)
                .order_by(FooterContactItem.sort_order.asc(), FooterContactItem.id.asc())
                .all()
            )
            footer_cfg = get_footer_config()

            from flask_login import current_user as _cu
            if not _cu.is_authenticated:
                from app.routes.portal import get_active_portal_account
                p_type, p_acc = get_active_portal_account()
                if p_acc:
                    cur_lang = babel_get_locale().language
                    p_name = p_acc.display_name(cur_lang)
                    notif_cond = (PortalNotification.student_record_id == p_acc.id)
                    if getattr(p_acc, 'linked_guest_account_id', None):
                        notif_cond = or_(
                            notif_cond,
                            PortalNotification.guest_account_id == p_acc.linked_guest_account_id
                        )
                    unread_cnt = PortalNotification.query.filter(
                        PortalNotification.is_read == False,
                        notif_cond
                    ).count()
                    portal_ctx = {
                        'type': p_type,
                        'is_student': bool(getattr(p_acc, 'is_student', p_type == 'student')),
                        'id': p_acc.id,
                        'name': p_name,
                        'email': p_acc.email,
                        'code': getattr(p_acc, 'student_code', ''),
                        'unread_count': unread_cnt,
                    }
        except Exception:
            pass
        return dict(
            get_locale=babel_get_locale,
            email_verification_required=req_verif,
            current_portal_account=portal_ctx,
            footer_contacts=footer_contacts,
            footer_config=footer_cfg,
        )

    # --- INITIALIZE EXTENSIONS ---
    db.init_app(app)
    bcrypt.init_app(app)
    login_manager.init_app(app)
    csrf.init_app(app) # Enables global CSRF protection for forms
    babel.init_app(app, locale_selector=select_locale)
    limiter.init_app(app)

    # --- REGISTER BLUEPRINTS ---
    # Imports are placed here to avoid circular import errors.
    from app.routes import all_blueprints
    for bp in all_blueprints:
        app.register_blueprint(bp)

    # --- DATABASE SETUP ---
    # Automatically create database tables if they don't exist.
    with app.app_context():
        db.create_all()

        # --- AUTO-MIGRATION ---
        # db.create_all() only creates NEW tables, it does NOT add new columns
        # to existing tables. This block handles that safely.
        try:
            with db.engine.connect() as conn:
                conn.execute(text("ALTER TABLE subject ADD COLUMN is_public BOOLEAN DEFAULT 1"))
                conn.commit()
            app.logger.info("Migration: 'is_public' column added to subject table.")
        except Exception:
            pass

        try:
            with db.engine.connect() as conn:
                conn.execute(text("ALTER TABLE user ADD COLUMN preferred_lang VARCHAR(10) DEFAULT 'en'"))
                conn.commit()
            app.logger.info("Migration: 'preferred_lang' column added to user table.")
        except Exception:
            pass

        # v0.8.0 & v0.9.0 safe auto-migrations (SQLite + MySQL compatible)
        for stmt in [
            "ALTER TABLE user ADD COLUMN birth_date DATE",
            "ALTER TABLE user ADD COLUMN bio TEXT",
            "ALTER TABLE user ADD COLUMN gender VARCHAR(20)",
            "ALTER TABLE subject ADD COLUMN exam_student_only BOOLEAN DEFAULT 0",
            "ALTER TABLE page ADD COLUMN title_kurdish VARCHAR(200)",
            "ALTER TABLE page ADD COLUMN quiz_student_only BOOLEAN DEFAULT 0",
            "ALTER TABLE site_info ADD COLUMN title_kurdish VARCHAR(200)",
            "ALTER TABLE question ADD COLUMN question_text_kurdish TEXT",
            "ALTER TABLE question ADD COLUMN option_a_kurdish VARCHAR(200)",
            "ALTER TABLE question ADD COLUMN option_b_kurdish VARCHAR(200)",
            "ALTER TABLE question ADD COLUMN option_c_kurdish VARCHAR(200)",
            "ALTER TABLE question ADD COLUMN option_d_kurdish VARCHAR(200)",
            "ALTER TABLE exam_result ADD COLUMN correct_count INTEGER",
            "ALTER TABLE exam_result ADD COLUMN total_questions INTEGER",
            "ALTER TABLE exam_result ADD COLUMN page_id INTEGER",
            "ALTER TABLE exam_result ADD COLUMN student_record_id INTEGER",
            "ALTER TABLE exam_result ADD COLUMN taker_name VARCHAR(100)",
            "ALTER TABLE exam_result ADD COLUMN taker_birth_date DATE",
            "ALTER TABLE exam_result ADD COLUMN taker_gender VARCHAR(20)",
            "ALTER TABLE page_comment ADD COLUMN author_birth_date DATE",
            "ALTER TABLE page_comment ADD COLUMN parent_id INTEGER",
            "ALTER TABLE page_comment ADD COLUMN author_user_id INTEGER",
            "ALTER TABLE page_comment ADD COLUMN is_teacher_reply BOOLEAN DEFAULT 0",
            "ALTER TABLE page_comment ADD COLUMN is_read_by_admin BOOLEAN DEFAULT 0",
            "ALTER TABLE user ADD COLUMN profile_public BOOLEAN DEFAULT 1",
            "ALTER TABLE user ADD COLUMN profile_show_name BOOLEAN DEFAULT 1",
            "ALTER TABLE user ADD COLUMN profile_show_bio BOOLEAN DEFAULT 1",
            "ALTER TABLE user ADD COLUMN profile_show_age BOOLEAN DEFAULT 1",
            "ALTER TABLE user ADD COLUMN profile_show_gender BOOLEAN DEFAULT 1",
            "ALTER TABLE page_comment ADD COLUMN comment_guest_id INTEGER",
            "ALTER TABLE exam_result ADD COLUMN private_exam_id INTEGER",
            "ALTER TABLE exam_result ADD COLUMN exam_guest_id INTEGER",
            "ALTER TABLE user ADD COLUMN username_kurdish VARCHAR(100)",
            "ALTER TABLE subject ADD COLUMN name_kurdish VARCHAR(100)",
            "ALTER TABLE subject ADD COLUMN description_kurdish TEXT",
            "ALTER TABLE resource ADD COLUMN title_kurdish VARCHAR(100)",
            "ALTER TABLE system_command ADD COLUMN title_kurdish VARCHAR(100)",
            "ALTER TABLE system_command ADD COLUMN description_kurdish TEXT",
            "ALTER TABLE tool ADD COLUMN title_kurdish VARCHAR(100)",
            "ALTER TABLE tool ADD COLUMN description_kurdish TEXT",
            "ALTER TABLE site_info ADD COLUMN content_kurdish TEXT",
            "ALTER TABLE user ADD COLUMN email_verified BOOLEAN DEFAULT 1",
            "ALTER TABLE user ADD COLUMN email_notifications_enabled BOOLEAN DEFAULT 1",
            "ALTER TABLE user ADD COLUMN admin_email_notif_types TEXT",
            "ALTER TABLE user ADD COLUMN email_digest_mode VARCHAR(20) DEFAULT 'instant'",
            "ALTER TABLE student_record ADD COLUMN email VARCHAR(120)",
            "ALTER TABLE student_record ADD COLUMN email_verified BOOLEAN DEFAULT 1",
            "ALTER TABLE student_record ADD COLUMN email_notifications_enabled BOOLEAN DEFAULT 1",
            "ALTER TABLE student_record ADD COLUMN preferred_lang VARCHAR(10) DEFAULT 'en'",
            "ALTER TABLE student_record ADD COLUMN portal_code VARCHAR(16)",
            "ALTER TABLE student_record ADD COLUMN linked_guest_account_id INTEGER",
            "ALTER TABLE guest_account ADD COLUMN email_notifications_enabled BOOLEAN DEFAULT 1",
            "ALTER TABLE guest_account ADD COLUMN preferred_lang VARCHAR(10) DEFAULT 'en'",
            "ALTER TABLE guest_account ADD COLUMN portal_code VARCHAR(16)",
            "ALTER TABLE email_settings ADD COLUMN auto_backup_enabled BOOLEAN DEFAULT 1",
            "ALTER TABLE email_settings ADD COLUMN backup_interval_hours INTEGER DEFAULT 6",
            "ALTER TABLE email_settings ADD COLUMN backup_recipient_mode VARCHAR(20) DEFAULT 'first_admin'",
            "ALTER TABLE email_settings ADD COLUMN backup_custom_emails TEXT",
            "ALTER TABLE email_settings ADD COLUMN backup_cron_token VARCHAR(64)",
            "ALTER TABLE email_settings ADD COLUMN last_auto_backup_at DATETIME",
            "ALTER TABLE email_settings ADD COLUMN last_backup_filename VARCHAR(200)",
            "ALTER TABLE email_settings ADD COLUMN last_backup_size_kb INTEGER",
            "ALTER TABLE email_settings ADD COLUMN last_backup_status VARCHAR(120)",
            "ALTER TABLE email_settings ADD COLUMN quota_pause_threshold_pct INTEGER DEFAULT 85",
            "ALTER TABLE email_settings ADD COLUMN last_digest_sent_at DATETIME",
            "ALTER TABLE email_log ADD COLUMN sender_account_id INTEGER",
            "ALTER TABLE email_log ADD COLUMN email_category VARCHAR(20) DEFAULT 'essential'",
            "ALTER TABLE exam_result ADD COLUMN guest_account_id INTEGER",
            "ALTER TABLE exam_result ADD COLUMN taker_email VARCHAR(120)",
            "ALTER TABLE page_comment ADD COLUMN guest_account_id INTEGER",
            "ALTER TABLE page_comment ADD COLUMN author_email VARCHAR(120)",
            "ALTER TABLE comment_guest ADD COLUMN email VARCHAR(120)",
            "ALTER TABLE exam_guest ADD COLUMN email VARCHAR(120)",
            "ALTER TABLE user ADD COLUMN accept_student_messages BOOLEAN DEFAULT 1",
            "ALTER TABLE student_record ADD COLUMN is_student BOOLEAN DEFAULT 1",
            "ALTER TABLE student_record ADD COLUMN bio_en TEXT",
            "ALTER TABLE student_record ADD COLUMN bio_ku TEXT",
            "ALTER TABLE page_comment ADD COLUMN student_record_id INTEGER",
            "ALTER TABLE private_exam ADD COLUMN restrict_to_assigned_students BOOLEAN DEFAULT 0",
        ]:
            try:
                with db.engine.connect() as conn:
                    conn.execute(text(stmt))
                    conn.commit()
            except Exception:
                pass

        if db.engine.dialect.name != 'sqlite':
            for stmt in [
                "ALTER TABLE user MODIFY COLUMN username VARCHAR(100) NOT NULL",
                "ALTER TABLE user MODIFY COLUMN username_kurdish VARCHAR(100) NULL",
                "ALTER TABLE student_record MODIFY COLUMN department_en VARCHAR(100) NOT NULL DEFAULT ''",
                "ALTER TABLE student_record MODIFY COLUMN department_ku VARCHAR(100) NOT NULL DEFAULT ''",
            ]:
                try:
                    with db.engine.connect() as conn:
                        conn.execute(text(stmt))
                        conn.commit()
                except Exception:
                    pass

        migrate_legacy_guests_to_unified_records()

        try:
            from app.routes.helpers import ensure_default_footer_contacts
            ensure_default_footer_contacts()
        except Exception:
            db.session.rollback()

    @app.errorhandler(500)
    def handle_internal_error(err):
        try:
            db.session.rollback()
        except Exception:
            pass
        report = None
        try:
            from app.email_service import record_server_error
            report = record_server_error(err, status_code=500)
        except Exception as log_exc:
            app.logger.error(f"Failed to record 500 error report: {log_exc}")
        return render_template('errors/500.html', error_report=report), 500

    return app
