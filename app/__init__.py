import os
import threading
import time
from datetime import timedelta
from flask import Flask, render_template, session, request
from werkzeug.middleware.proxy_fix import ProxyFix
from flask_sqlalchemy import SQLAlchemy
from flask_migrate import Migrate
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

def get_real_client_ip():
    """Extract each visitor's real client IP behind reverse proxies (e.g., PythonAnywhere)."""
    xff = (request.headers.get('X-Forwarded-For') or '').strip()
    if xff:
        first_ip = xff.split(',')[0].strip()
        if first_ip:
            return first_ip
    xri = (request.headers.get('X-Real-IP') or '').strip()
    if xri:
        return xri
    return request.remote_addr or get_remote_address() or '127.0.0.1'


_QUEUE_THREAD_LOCK = threading.Lock()
_BACKUP_THREAD_LOCK = threading.Lock()
_LAST_QUEUE_TICK = 0.0
_LAST_BACKUP_TICK = 0.0


def _launch_background_queue_check(app):
    """Drain due EmailQueueJob rows in a daemon thread when queue_auto_process is enabled."""
    if not _QUEUE_THREAD_LOCK.acquire(blocking=False):
        return

    def _run():
        try:
            with app.app_context():
                from app.email_service import get_email_settings, process_email_queue
                es = get_email_settings()
                if getattr(es, 'queue_auto_process', True):
                    process_email_queue(batch_size=15)
        except Exception as exc:
            try:
                app.logger.warning(f"Auto queue worker error: {exc}")
            except Exception:
                pass
        finally:
            try:
                db.session.remove()
            except Exception:
                pass
            _QUEUE_THREAD_LOCK.release()

    threading.Thread(target=_run, daemon=True).start()


def _launch_background_backup_check(app):
    """Run scheduled auto-backup check in a daemon thread without blocking page loads."""
    if not _BACKUP_THREAD_LOCK.acquire(blocking=False):
        return

    def _run():
        try:
            with app.app_context():
                from app.routes.analytics import run_scheduled_backup
                run_scheduled_backup(force=False)
        except Exception as exc:
            try:
                app.logger.warning(f"Auto-backup background check error: {exc}")
            except Exception:
                pass
        finally:
            try:
                db.session.remove()
            except Exception:
                pass
            _BACKUP_THREAD_LOCK.release()

    threading.Thread(target=_run, daemon=True).start()


db = SQLAlchemy()
migrate = Migrate()
bcrypt = Bcrypt()
csrf = CSRFProtect()
babel = Babel()
limiter = Limiter(key_func=get_real_client_ip, default_limits=[])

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
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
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
    migrate.init_app(app, db, render_as_batch=True)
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
    # Schema changes are managed via Alembic / Flask-Migrate (migrations/).
    # db.create_all() ensures fresh SQLite test/dev DBs have tables automatically.
    if not os.environ.get('FLASK_SKIP_CREATE_ALL'):
        with app.app_context():
            db.create_all()

            migrate_legacy_guests_to_unified_records()

            try:
                from app.routes.helpers import ensure_default_footer_contacts
                ensure_default_footer_contacts()
            except Exception:
                db.session.rollback()

    @app.after_request
    def run_opportunistic_schedulers(response):
        global _LAST_QUEUE_TICK, _LAST_BACKUP_TICK
        if app.config.get('TESTING') or request.path.startswith('/static/'):
            return response
        now_mono = time.monotonic()
        if (now_mono - _LAST_QUEUE_TICK) >= 30.0:
            _LAST_QUEUE_TICK = now_mono
            _launch_background_queue_check(app)
        if (now_mono - _LAST_BACKUP_TICK) >= 300.0:
            _LAST_BACKUP_TICK = now_mono
            _launch_background_backup_check(app)
        return response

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
