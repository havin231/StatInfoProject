import hashlib
import secrets
from datetime import date, datetime, timedelta

from flask import (
    Blueprint, abort, current_app, flash, make_response, redirect,
    render_template, request, session, url_for
)
from flask_babel import get_locale, gettext as _
from flask_login import current_user, login_required
from sqlalchemy import func, or_

from app import db, limiter
from app.email_service import (
    dispatch_portal_notification, log_security_event,
    mirror_admin_notification_emails, send_templated_email,
    validate_real_email, verify_email_otp
)
from app.models import (
    AdminNotification, ExamResult, GuestAccount, Page, PageComment,
    PortalAccessToken, PortalNotification, Student, StudentTeacher,
    Subject, SubjectTeacher, TeacherNotification, User, UserFeedback,
    calculate_age
)
from app.routes.helpers import (
    find_guest_by_email, generate_unified_guest_code, generate_unique_portal_code
)

portal = Blueprint('portal', __name__)


def _hash_portal_secret(raw_value):
    """Return a SHA-256 salted digest for portal link tokens and device cookies."""
    secret = str(current_app.config.get('SECRET_KEY') or 'statinfopro-portal')
    return hashlib.sha256(f"{secret}:{raw_value}".encode('utf-8')).hexdigest()


def _get_or_make_device_id():
    """Return existing portal_device_id cookie or generate a fresh high-entropy device ID."""
    existing = (request.cookies.get('portal_device_id') or '').strip()
    if len(existing) >= 16:
        return existing
    return secrets.token_urlsafe(24)


def _set_portal_session_and_cookie(resp, account_type, account_obj, device_id, raw_link_token=None):
    """Bind a 7-day permanent portal session and device cookie for a Guest or Student."""
    session.permanent = True
    session['portal_account_type'] = account_type
    session['portal_account_id'] = account_obj.id
    session['portal_device_hash'] = _hash_portal_secret(device_id)
    if raw_link_token:
        session['portal_link_token'] = raw_link_token
    if getattr(account_obj, 'preferred_lang', None) in ('en', 'ku'):
        session['lang'] = account_obj.preferred_lang
    resp.set_cookie(
        'portal_device_id',
        device_id,
        max_age=7 * 86400,
        httponly=True,
        samesite='Lax',
    )
    return resp


def clear_portal_session():
    """Remove Guest/Student portal session keys cleanly."""
    for key in ('portal_account_type', 'portal_account_id', 'portal_device_hash', 'portal_link_token'):
        session.pop(key, None)


def get_active_portal_account():
    """
    Return `(account_type, account_obj)` for the currently authenticated Guest or Student
    if both the session keys and bound `portal_device_id` cookie are valid; else `(None, None)`.
    """
    acc_type = session.get('portal_account_type')
    acc_id = session.get('portal_account_id')
    if acc_type not in ('guest', 'student') or not acc_id:
        return None, None

    sess_dev_hash = session.get('portal_device_hash')
    cookie_dev = (request.cookies.get('portal_device_id') or '').strip()
    if sess_dev_hash and (not cookie_dev or _hash_portal_secret(cookie_dev) != sess_dev_hash):
        return None, None

    if acc_type == 'guest':
        obj = GuestAccount.query.get(acc_id)
    else:
        obj = Student.query.get(acc_id)

    if not obj:
        clear_portal_session()
        return None, None
    return acc_type, obj


def _find_accounts_by_identifier(raw_ident):
    """
    Match Student or GuestAccount records by normalized email or username/name.
    Email matches are ordered before display-name matches.
    """
    ident = (raw_ident or '').strip().lower()
    if not ident:
        return []

    matches = []
    seen = set()

    def _add(acc_type, obj):
        if obj and (acc_type, obj.id) not in seen:
            seen.add((acc_type, obj.id))
            matches.append((acc_type, obj))

    # 1. Exact email matches first (most specific)
    for st in Student.query.filter(func.lower(Student.email) == ident).all():
        _add('student', st)
    for ga in GuestAccount.query.filter(func.lower(GuestAccount.email) == ident).all():
        _add('guest', ga)

    # 2. Exact display-name / username matches
    for st in Student.query.filter(
        or_(func.lower(Student.name_en) == ident, func.lower(Student.name_ku) == ident)
    ).all():
        _add('student', st)
    for ga in GuestAccount.query.filter(func.lower(GuestAccount.name) == ident).all():
        _add('guest', ga)

    return matches


def _find_account_by_portal_otp(raw_otp):
    """Return `('student'|'guest', obj)` whose 6-digit `portal_code` matches exactly, or None."""
    otp = (raw_otp or '').strip()
    if not otp:
        return None
    st = Student.query.filter_by(portal_code=otp).first()
    if st:
        return ('student', st)
    ga = GuestAccount.query.filter_by(portal_code=otp).first()
    if ga:
        return ('guest', ga)
    return None


def _account_display_name(account_type, account_obj, lang='en'):
    if not account_obj:
        return _('User')
    if account_type == 'student':
        return account_obj.display_name(lang)
    return account_obj.display_name()


def _create_portal_access_token(account_type, account_obj, device_id):
    """Issue a 1-hour device-bound PortalAccessToken and return `(raw_token, token_record)`."""
    raw_token = secrets.token_urlsafe(24)
    token_rec = PortalAccessToken(
        account_type=account_type,
        account_id=account_obj.id,
        token_hash=_hash_portal_secret(raw_token),
        device_hash=_hash_portal_secret(device_id),
        expires_at=datetime.utcnow() + timedelta(hours=1),
    )
    db.session.add(token_rec)
    return raw_token, token_rec


# ==============================================================================
# 1. PORTAL SIGN IN (ANTI-HIJACK 4-CASE MATRIX) & GUEST SIGN UP
# ==============================================================================

@portal.route('/portal/access', methods=['GET', 'POST'])
@limiter.limit("15/minute")
def portal_access():
    """
    Guest & Student Personal Portal Login / Sign Up Gate.
    Login asks for Email OR Username alongside the 6-digit Portal OTP in one form:
    - Real identifier + valid 6-digit OTP -> immediate redirect into 1-hr device-bound link (NO email sent).
    - Real identifier + wrong 6-digit OTP -> sends 6-digit OTP reminder to real account email & denies login.
    - Fake identifier + another user's real 6-digit OTP -> rotates real owner's OTP immediately,
      emails security alert to owner, and returns generic invalid message (anti-enumeration).
    - Both invalid -> returns generic invalid message.
    """
    acc_type, acc_obj = get_active_portal_account()
    if request.method == 'GET' and acc_obj:
        return redirect(url_for('portal.my_account'))

    if request.method == 'POST':
        identifier = (request.form.get('identifier') or '').strip()
        submitted_otp = (request.form.get('portal_code') or '').strip()

        matched_accounts = _find_accounts_by_identifier(identifier)
        otp_owner = _find_account_by_portal_otp(submitted_otp)

        # Case 1: Real identifier AND matching 6-digit OTP
        matched_target = None
        if matched_accounts and submitted_otp:
            for cand_type, cand_obj in matched_accounts:
                if (cand_obj.portal_code or '').strip() == submitted_otp:
                    matched_target = (cand_type, cand_obj)
                    break

        if matched_target:
            target_type, target_obj = matched_target
            device_id = _get_or_make_device_id()
            raw_token, _rec = _create_portal_access_token(target_type, target_obj, device_id)
            db.session.commit()
            log_security_event(
                'portal_login_success',
                _account_display_name(target_type, target_obj, get_locale().language),
                target_obj.email,
                f"Signed into {target_type} portal via /portal/access"
            )
            resp = make_response(redirect(url_for('portal.portal_link', token=raw_token)))
            return _set_portal_session_and_cookie(
                resp, target_type, target_obj, device_id, raw_link_token=raw_token
            )

        # Case 2: Real identifier BUT wrong 6-digit OTP
        if matched_accounts:
            primary_type, primary_obj = matched_accounts[0]
            if not primary_obj.portal_code:
                primary_obj.portal_code = generate_unique_portal_code()
                db.session.commit()

            # Cross-check: did they submit a DIFFERENT real user's valid 6-digit OTP?
            matched_keys = {(t, o.id) for t, o in matched_accounts}
            if otp_owner and (otp_owner[0], otp_owner[1].id) not in matched_keys:
                owner_type, owner_obj = otp_owner
                owner_obj.portal_code = generate_unique_portal_code()
                db.session.commit()
                if owner_obj.email:
                    send_templated_email(
                        'portal_otp_hijack_warning',
                        owner_obj.email,
                        context={
                            'name': _account_display_name(owner_type, owner_obj, owner_obj.preferred_lang or 'en'),
                            'new_portal_code': owner_obj.portal_code,
                            'portal_url': url_for('portal.portal_access', _external=True),
                        },
                        lang=owner_obj.preferred_lang or 'en',
                        category='essential',
                    )
                log_security_event(
                    'portal_hijack_attempt',
                    _account_display_name(owner_type, owner_obj, 'en'),
                    owner_obj.email,
                    f"Submitted another account's identifier ('{identifier}') with {owner_type}:{owner_obj.id}'s 6-digit OTP; owner OTP rotated."
                )

            if primary_obj.email:
                send_templated_email(
                    'portal_otp_reminder',
                    primary_obj.email,
                    context={
                        'name': _account_display_name(primary_type, primary_obj, primary_obj.preferred_lang or 'en'),
                        'portal_code': primary_obj.portal_code,
                        'portal_url': url_for('portal.portal_access', _external=True),
                    },
                    lang=primary_obj.preferred_lang or 'en',
                    category='essential',
                )
            log_security_event(
                'portal_login_wrong_otp_emailed',
                _account_display_name(primary_type, primary_obj, 'en'),
                primary_obj.email,
                f"Wrong 6-digit OTP entered for {primary_type}:{primary_obj.id}; reminder sent."
            )
            flash(_('Incorrect 6-digit OTP. Your 6-digit OTP has been sent to your registered email address.'), 'warning')
            return redirect(url_for('portal.portal_access'))

        # Case 3: Unrecognized identifier + real account's 6-digit OTP -> rotate owner's OTP & warn owner
        if otp_owner:
            owner_type, owner_obj = otp_owner
            owner_obj.portal_code = generate_unique_portal_code()
            db.session.commit()
            if owner_obj.email:
                send_templated_email(
                    'portal_otp_hijack_warning',
                    owner_obj.email,
                    context={
                        'name': _account_display_name(owner_type, owner_obj, owner_obj.preferred_lang or 'en'),
                        'new_portal_code': owner_obj.portal_code,
                        'portal_url': url_for('portal.portal_access', _external=True),
                    },
                    lang=owner_obj.preferred_lang or 'en',
                    category='essential',
                )
            log_security_event(
                'portal_hijack_attempt',
                _account_display_name(owner_type, owner_obj, 'en'),
                owner_obj.email,
                f"Unrecognized identifier '{identifier}' matched real {owner_type}:{owner_obj.id} OTP; OTP immediately rotated."
            )
        else:
            # Case 4: Both invalid
            log_security_event(
                'portal_login_failed',
                identifier or 'Unknown',
                None,
                "Invalid portal identifier and 6-digit OTP."
            )

        flash(_('Invalid username/email or 6-digit OTP.'), 'danger')
        return redirect(url_for('portal.portal_access'))

    active_tab = (request.args.get('tab') or 'signin').strip().lower()
    return render_template('portal/access.html', active_tab=active_tab)


@portal.route('/portal/signup', methods=['POST'])
@limiter.limit("10/minute")
def portal_signup():
    """
    Create a verified GuestAccount from the Sign Up tab on /portal/access,
    email their 8-char Guest Code + 6-digit Portal OTP, and sign them into /my-account.
    """
    retry_url = url_for('portal.portal_access', tab='signup')

    name = (request.form.get('name') or '').strip()[:100]
    if not name:
        flash(_('Your name is required.'), 'danger')
        return redirect(retry_url)

    email_ok, clean_email, email_err = validate_real_email(request.form.get('email'))
    if not email_ok:
        flash(email_err, 'danger')
        return redirect(retry_url)

    if find_guest_by_email(clean_email) or Student.query.filter(func.lower(Student.email) == clean_email).first():
        flash(_('An account with this email already exists. Sign in above or use Resend Code.'), 'warning')
        return redirect(url_for('portal.portal_access', tab='signin'))

    otp_ok, otp_err = verify_email_otp(clean_email, request.form.get('email_otp'), 'guest')
    if not otp_ok:
        flash(otp_err, 'danger')
        return redirect(retry_url)

    raw_dob = (request.form.get('birth_date') or '').strip()
    gender = (request.form.get('gender') or '').strip().lower()
    if not raw_dob or gender not in ('male', 'female'):
        flash(_('Please enter your birth date and gender.'), 'danger')
        return redirect(retry_url)

    try:
        parsed_dob = datetime.strptime(raw_dob, '%Y-%m-%d').date()
    except ValueError:
        flash(_('Invalid birth date format.'), 'danger')
        return redirect(retry_url)

    today = date.today()
    age_years = calculate_age(parsed_dob)
    if parsed_dob > today or age_years is None or age_years < 5 or age_years > 120:
        flash(_('Please enter a valid birth date (age must be between 5 and 120).'), 'danger')
        return redirect(retry_url)

    personality_info = (request.form.get('personality_info') or '').strip()[:500] or None
    cur_lang = get_locale().language if get_locale().language in ('en', 'ku') else 'en'

    guest_code = generate_unified_guest_code(8)
    portal_code = generate_unique_portal_code()
    new_guest = GuestAccount(
        guest_code=guest_code,
        portal_code=portal_code,
        email=clean_email,
        email_verified=True,
        email_notifications_enabled=True,
        preferred_lang=cur_lang,
        name=name,
        birth_date=parsed_dob,
        gender=gender,
        personality_info=personality_info,
    )

    try:
        db.session.add(new_guest)
        db.session.flush()
        device_id = _get_or_make_device_id()
        raw_token, _rec = _create_portal_access_token('guest', new_guest, device_id)
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        flash(_('Could not create Guest account: %(error)s', error=str(e)), 'danger')
        return redirect(retry_url)

    send_templated_email(
        'guest_unified_code',
        clean_email,
        context={
            'name': new_guest.display_name(),
            'code': guest_code,
            'portal_code': portal_code,
            'email': clean_email,
        },
        lang=cur_lang,
        category='essential',
    )
    log_security_event(
        'portal_guest_signup',
        new_guest.display_name(),
        clean_email,
        f"Registered GuestAccount {guest_code} via /portal/signup"
    )
    from app.automation_engine import emit_event
    emit_event('guest_registered', {
        'name': new_guest.display_name(),
        'actor_name': new_guest.display_name(),
        'actor_type': 'guest',
        'actor_id': new_guest.id,
        'actor_email': clean_email,
        'email': clean_email,
        'guest_code': guest_code,
        'source': 'portal_signup',
    })
    flash(
        _('Account created! Your 8-char code is %(code)s and your 6-digit Portal OTP has been emailed to %(email)s.',
          code=guest_code, email=clean_email),
        'success'
    )
    resp = make_response(redirect(url_for('portal.portal_link', token=raw_token)))
    return _set_portal_session_and_cookie(resp, 'guest', new_guest, device_id, raw_link_token=raw_token)


# ==============================================================================
# 2. 1-HOUR DEVICE-BOUND LINK & CROSS-DEVICE 8-CHAR CODE GATE
# ==============================================================================

def _resolve_portal_token(token):
    token_hash = _hash_portal_secret(token)
    rec = PortalAccessToken.query.filter_by(token_hash=token_hash).first()
    if not rec:
        return None, None, None, 'missing'
    if rec.expires_at < datetime.utcnow():
        return rec, None, None, 'expired'
    if rec.account_type == 'guest':
        acc = GuestAccount.query.get(rec.account_id)
    elif rec.account_type == 'student':
        acc = Student.query.get(rec.account_id)
    else:
        acc = None
    if not acc:
        return rec, None, None, 'missing'
    return rec, rec.account_type, acc, 'valid'


@portal.route('/portal/link/<token>', methods=['GET'])
def portal_link(token):
    """
    1-hour personal portal link:
    - Admins redirect straight to Admin Inspector.
    - Same device (matching cookie hash) redirects straight to /my-account.
    - Different device/browser renders 8-character Code verification prompt.
    """
    rec, acc_type, acc_obj, state = _resolve_portal_token(token)
    if state != 'valid':
        return render_template('portal/device_gate.html', expired=True, token=token), 410

    if current_user.is_authenticated and current_user.is_admin:
        if acc_type == 'guest':
            return redirect(url_for('portal.admin_view_guest', guest_id=acc_obj.id))
        return redirect(url_for('portal.admin_view_student', student_id=acc_obj.id))

    cookie_dev = (request.cookies.get('portal_device_id') or '').strip()
    if cookie_dev and _hash_portal_secret(cookie_dev) == rec.device_hash:
        resp = make_response(redirect(url_for('portal.my_account')))
        return _set_portal_session_and_cookie(resp, acc_type, acc_obj, cookie_dev, raw_link_token=token)

    return render_template('portal/device_gate.html', expired=False, token=token)


@portal.route('/portal/link/<token>/verify', methods=['POST'])
@limiter.limit("12/minute")
def portal_link_verify(token):
    """Verify the 8-character Guest/Student code when opening a 1-hour link on another device."""
    rec, acc_type, acc_obj, state = _resolve_portal_token(token)
    if state != 'valid':
        return render_template('portal/device_gate.html', expired=True, token=token), 410

    submitted_code = (request.form.get('access_code') or '').strip().upper()
    expected_code = (acc_obj.guest_code if acc_type == 'guest' else acc_obj.student_code).strip().upper()
    if not submitted_code or submitted_code != expected_code:
        log_security_event(
            'portal_cross_device_failed',
            _account_display_name(acc_type, acc_obj, get_locale().language),
            acc_obj.email,
            f"Invalid 8-char code attempted on 1-hour cross-device link for {acc_type}:{acc_obj.id}"
        )
        flash(_('Invalid 8-character access code. Access denied.'), 'danger')
        return render_template('portal/device_gate.html', expired=False, token=token), 403

    device_id = _get_or_make_device_id()
    log_security_event(
        'portal_cross_device_unlocked',
        _account_display_name(acc_type, acc_obj, get_locale().language),
        acc_obj.email,
        f"Unlocked 1-hour personal link on new device using 8-char code ({acc_type}:{acc_obj.id})"
    )
    resp = make_response(redirect(url_for('portal.my_account')))
    return _set_portal_session_and_cookie(resp, acc_type, acc_obj, device_id, raw_link_token=token)


@portal.route('/portal/logout', methods=['GET', 'POST'])
def portal_logout():
    clear_portal_session()
    flash(_('You have signed out of your personal portal.'), 'info')
    return redirect(url_for('public.index'))


# ==============================================================================
# 3. PERSONAL DASHBOARD (/my-account) & ADMIN INSPECTORS
# ==============================================================================

def _build_portal_dashboard_context(account_type, account_obj, view_as_admin=False):
    cur_lang = get_locale().language
    if account_type == 'guest':
        access_code = account_obj.guest_code
        result_filter = or_(
            ExamResult.guest_account_id == account_obj.id,
            func.lower(ExamResult.taker_email) == (account_obj.email or '').lower(),
        )
        comment_filter = or_(
            PageComment.guest_account_id == account_obj.id,
            func.lower(PageComment.author_email) == (account_obj.email or '').lower(),
        )
        feedback_filter = (UserFeedback.guest_account_id == account_obj.id)
        notif_filter = (
            (PortalNotification.recipient_type == 'guest')
            & (PortalNotification.guest_account_id == account_obj.id)
        )
    else:
        access_code = account_obj.student_code
        res_clauses = [ExamResult.student_record_id == account_obj.id]
        fb_clauses = [UserFeedback.student_record_id == account_obj.id]
        comm_clauses = []
        if account_obj.linked_guest_account_id:
            res_clauses.append(ExamResult.guest_account_id == account_obj.linked_guest_account_id)
            fb_clauses.append(UserFeedback.guest_account_id == account_obj.linked_guest_account_id)
            comm_clauses.append(PageComment.guest_account_id == account_obj.linked_guest_account_id)
        if account_obj.email:
            comm_clauses.append(func.lower(PageComment.author_email) == account_obj.email.lower())
        result_filter = or_(*res_clauses)
        feedback_filter = or_(*fb_clauses)
        comment_filter = or_(*comm_clauses) if comm_clauses else (PageComment.id == -1)
        notif_filter = (
            (PortalNotification.recipient_type == 'student')
            & (PortalNotification.student_record_id == account_obj.id)
        )

    results = (
        ExamResult.query
        .filter(result_filter)
        .order_by(ExamResult.date_submitted.desc())
        .all()
    )
    total_attempts = len(results)
    if total_attempts > 0:
        scores = [r.score for r in results]
        avg_score = round(sum(scores) / total_attempts, 1)
        best_score = max(scores)
        pass_count = sum(1 for s in scores if s >= 50)
        pass_rate = round((pass_count / total_attempts) * 100, 1)
    else:
        avg_score = 0
        best_score = 0
        pass_rate = 0

    chart_results = list(reversed(results[:15]))
    chart_labels = [
        (r.subject.display_name(cur_lang) if r.subject else _('Exam')) + f" ({r.date_submitted.strftime('%m/%d')})"
        for r in chart_results
    ]
    chart_scores = [r.score for r in chart_results]

    my_comments = (
        PageComment.query
        .filter(PageComment.parent_id == None, comment_filter)
        .order_by(PageComment.created_at.desc())
        .all()
    )
    my_feedbacks = (
        UserFeedback.query
        .filter(feedback_filter)
        .order_by(UserFeedback.created_at.desc())
        .all()
    )
    my_notifications = (
        PortalNotification.query
        .filter(notif_filter)
        .order_by(PortalNotification.is_read.asc(), PortalNotification.created_at.desc())
        .all()
    )
    unread_notif_count = sum(1 for n in my_notifications if not n.is_read)

    # Order assigned teachers first for Students, then other teachers
    all_staff = User.query.order_by(User.is_admin.asc(), User.username.asc()).all()
    assigned_tids = set()
    if account_type == 'student':
        assigned_tids = {
            lk.teacher_id for lk in StudentTeacher.query.filter_by(student_id=account_obj.id).all()
        }
    teachers_list = sorted(
        all_staff,
        key=lambda u: (0 if u.id in assigned_tids else 1, 1 if u.is_admin else 0, (u.username or '').lower())
    )

    portal_share_url = None
    raw_link_tok = session.get('portal_link_token')
    if raw_link_tok and not view_as_admin:
        portal_share_url = url_for('portal.portal_link', token=raw_link_tok, _external=True)

    return {
        'account_type': account_type,
        'account': account_obj,
        'view_as_admin': view_as_admin,
        'display_name': _account_display_name(account_type, account_obj, cur_lang),
        'access_code': access_code,
        'portal_code': account_obj.portal_code or '',
        'portal_share_url': portal_share_url,
        'results': results,
        'total_attempts': total_attempts,
        'avg_score': avg_score,
        'best_score': best_score,
        'pass_rate': pass_rate,
        'chart_labels': chart_labels,
        'chart_scores': chart_scores,
        'my_comments': my_comments,
        'my_feedbacks': my_feedbacks,
        'my_notifications': my_notifications,
        'unread_notif_count': unread_notif_count,
        'teachers_list': teachers_list,
        'assigned_tids': assigned_tids,
    }


@portal.route('/my-account')
def my_account():
    """Personal authenticated Guest or Student dashboard."""
    acc_type, acc_obj = get_active_portal_account()
    if not acc_obj:
        flash(_('Please sign in to access your personal dashboard.'), 'info')
        return redirect(url_for('portal.portal_access'))

    ctx = _build_portal_dashboard_context(acc_type, acc_obj, view_as_admin=False)
    return render_template('portal/dashboard.html', **ctx)


@portal.route('/admin/view_guest/<int:guest_id>')
@login_required
def admin_view_guest(guest_id):
    """Admin-only inspector displaying a GuestAccount's full personal portal."""
    if not current_user.is_admin:
        abort(403)
    guest = GuestAccount.query.get_or_404(guest_id)
    ctx = _build_portal_dashboard_context('guest', guest, view_as_admin=True)
    return render_template('portal/dashboard.html', **ctx)


@portal.route('/admin/view_student/<int:student_id>')
@login_required
def admin_view_student(student_id):
    """Admin-only inspector displaying a Student's full personal portal."""
    if not current_user.is_admin:
        abort(403)
    student = Student.query.get_or_404(student_id)
    ctx = _build_portal_dashboard_context('student', student, view_as_admin=True)
    return render_template('portal/dashboard.html', **ctx)


@portal.route('/my-account/profile', methods=['POST'])
def update_my_profile():
    """Allow Guest/Student to self-edit allowed identity & notification fields only."""
    acc_type, acc_obj = get_active_portal_account()
    if not acc_obj:
        flash(_('Please sign in first.'), 'danger')
        return redirect(url_for('portal.portal_access'))

    raw_dob = (request.form.get('birth_date') or '').strip()
    if raw_dob:
        try:
            parsed_dob = datetime.strptime(raw_dob, '%Y-%m-%d').date()
        except ValueError:
            flash(_('Invalid birth date format.'), 'danger')
            return redirect(url_for('portal.my_account'))
        age_years = calculate_age(parsed_dob)
        if parsed_dob > date.today() or age_years is None or age_years < 5 or age_years > 120:
            flash(_('Please enter a valid birth date (age must be between 5 and 120).'), 'danger')
            return redirect(url_for('portal.my_account'))
        acc_obj.birth_date = parsed_dob

    raw_gender = (request.form.get('gender') or '').strip().lower()
    if raw_gender in ('male', 'female'):
        acc_obj.gender = raw_gender
    elif acc_type == 'guest' and raw_gender == '':
        acc_obj.gender = None

    pref_lang = (request.form.get('preferred_lang') or '').strip().lower()
    if pref_lang in ('en', 'ku'):
        acc_obj.preferred_lang = pref_lang
        session['lang'] = pref_lang

    acc_obj.email_notifications_enabled = (request.form.get('email_notifications_enabled') == 'on')

    if acc_type == 'guest':
        name_val = (request.form.get('name') or '').strip()[:100]
        if name_val:
            acc_obj.name = name_val
        if 'personality_info' in request.form:
            acc_obj.personality_info = (request.form.get('personality_info') or '').strip()[:500] or None
    else:
        name_en = (request.form.get('name_en') or '').strip()[:100]
        name_ku = (request.form.get('name_ku') or '').strip()[:100]
        if not name_en or not name_ku:
            flash(_('Both English and Kurdish names are required for students.'), 'danger')
            return redirect(url_for('portal.my_account'))
        acc_obj.name_en = name_en
        acc_obj.name_ku = name_ku

    try:
        db.session.commit()
        flash(_('Your personal settings have been updated.'), 'success')
    except Exception as e:
        db.session.rollback()
        flash(_('Error updating profile: %(error)s', error=str(e)), 'danger')

    return redirect(url_for('portal.my_account'))


# ==============================================================================
# 4. PERSONAL NOTIFICATIONS & DUAL TEACHER+ADMIN CHANGE REQUESTS
# ==============================================================================

def _verify_portal_notif_owner(notif, acc_type, acc_obj):
    if notif.recipient_type != acc_type:
        return False
    if acc_type == 'guest':
        return notif.guest_account_id == acc_obj.id
    return notif.student_record_id == acc_obj.id


@portal.route('/my-account/notifications/<int:notif_id>/read', methods=['POST'])
def mark_portal_notification_read(notif_id):
    acc_type, acc_obj = get_active_portal_account()
    if not acc_obj:
        return redirect(url_for('portal.portal_access'))
    notif = PortalNotification.query.get_or_404(notif_id)
    if not _verify_portal_notif_owner(notif, acc_type, acc_obj):
        abort(403)
    notif.is_read = True
    db.session.commit()
    return redirect(url_for('portal.my_account') + '#portal-notifications')


@portal.route('/my-account/notifications/read-all', methods=['POST'])
def mark_all_portal_notifications_read():
    acc_type, acc_obj = get_active_portal_account()
    if not acc_obj:
        return redirect(url_for('portal.portal_access'))
    if acc_type == 'guest':
        PortalNotification.query.filter_by(recipient_type='guest', guest_account_id=acc_obj.id, is_read=False).update({'is_read': True})
    else:
        PortalNotification.query.filter_by(recipient_type='student', student_record_id=acc_obj.id, is_read=False).update({'is_read': True})
    db.session.commit()
    flash(_('All notifications marked as read.'), 'success')
    return redirect(url_for('portal.my_account') + '#portal-notifications')


@portal.route('/my-account/notifications/<int:notif_id>/delete', methods=['POST'])
def delete_portal_notification(notif_id):
    acc_type, acc_obj = get_active_portal_account()
    if not acc_obj:
        return redirect(url_for('portal.portal_access'))
    notif = PortalNotification.query.get_or_404(notif_id)
    if not _verify_portal_notif_owner(notif, acc_type, acc_obj):
        abort(403)
    db.session.delete(notif)
    db.session.commit()
    return redirect(url_for('portal.my_account') + '#portal-notifications')


@portal.route('/my-account/message', methods=['POST'])
@limiter.limit("10/minute")
def send_portal_message():
    """
    Send a question or account change request from a Guest/Student.
    Always notifies BOTH the selected/assigned Teacher(s) AND the Administrators
    simultaneously in one submission.
    """
    acc_type, acc_obj = get_active_portal_account()
    if not acc_obj:
        flash(_('Please sign in first.'), 'danger')
        return redirect(url_for('portal.portal_access'))

    req_kind = (request.form.get('request_kind') or 'portal_message').strip()
    if req_kind not in ('account_change_request', 'portal_message'):
        req_kind = 'portal_message'

    title = (request.form.get('title') or '').strip()[:180]
    body = (request.form.get('message') or '').strip()[:2000]
    teacher_id = request.form.get('teacher_id', type=int)

    if not title or not body:
        flash(_('Please enter both a subject and message.'), 'danger')
        return redirect(url_for('portal.my_account') + '#portal-message-card')

    sender_name = _account_display_name(acc_type, acc_obj, 'en')
    access_code = acc_obj.guest_code if acc_type == 'guest' else acc_obj.student_code
    kind_label = 'Account Change Request' if req_kind == 'account_change_request' else 'Message'

    target_teacher_ids = []
    chosen_teacher = User.query.get(teacher_id) if teacher_id else None
    if chosen_teacher:
        target_teacher_ids.append(chosen_teacher.id)
    elif acc_type == 'student':
        target_teacher_ids = [
            lk.teacher_id for lk in StudentTeacher.query.filter_by(student_id=acc_obj.id).all()
        ]

    teacher_names = []
    for tid in target_teacher_ids:
        t_obj = User.query.get(tid)
        if t_obj:
            teacher_names.append(t_obj.username)
            db.session.add(TeacherNotification(
                teacher_id=tid,
                sender_id=None,
                notification_type='portal_message',
                title=f"[{acc_type.title()} {kind_label}] {title}"[:200],
                message=(
                    f"From: {sender_name} ({acc_type.title()} Code: {access_code})\n"
                    f"Email: {acc_obj.email or 'N/A'}\n"
                    f"Type: {kind_label}\n\n"
                    f"{body}"
                ),
            ))

    admin_notif = AdminNotification(
        notification_type=req_kind,
        title=f"[{acc_type.title()} {kind_label}] {title}"[:200],
        message=(
            f"From: {sender_name} ({acc_type.title()} Code: {access_code})\n"
            f"Email: {acc_obj.email or 'N/A'}\n"
            f"Copied to Teacher(s): {', '.join(teacher_names) if teacher_names else 'None selected'}\n\n"
            f"{body}"
        ),
        actor_type=acc_type,
        actor_id=acc_obj.id,
        actor_name=sender_name[:100],
    )
    try:
        db.session.add(admin_notif)
        db.session.commit()
        mirror_admin_notification_emails(
            admin_notif,
            action_url=url_for('admin.admin_notifications_page', type=req_kind, _external=True),
        )
        from app.automation_engine import emit_event
        emit_event('portal_message_sent', {
            'sender_name': sender_name,
            'actor_name': sender_name,
            'sender_type': acc_type,
            'actor_type': acc_type,
            'actor_id': acc_obj.id,
            'actor_email': acc_obj.email,
            'request_kind': req_kind,
            'title': title,
            'message': body,
            'teacher_id': teacher_id,
            'teacher_ids': target_teacher_ids,
        })
        flash(_('Your message was delivered to both the selected Teacher and the Administrators.'), 'success')
    except Exception as e:
        db.session.rollback()
        flash(_('Error sending message: %(error)s', error=str(e)), 'danger')

    return redirect(url_for('portal.my_account') + '#portal-message-card')


# ==============================================================================
# 5. STAFF MESSAGING TO GUESTS/STUDENTS & ADMIN PORTAL MANAGEMENT
# ==============================================================================

def _can_teacher_message_recipient(teacher_user, recipient_type, target_obj):
    if teacher_user.is_admin:
        return True
    if recipient_type == 'student':
        return StudentTeacher.query.filter_by(student_id=target_obj.id, teacher_id=teacher_user.id).first() is not None

    teacher_subject_ids = {s.id for s in teacher_user.subjects} | {
        st.subject_id for st in SubjectTeacher.query.filter_by(teacher_id=teacher_user.id).all()
    }
    if not teacher_subject_ids:
        return False
    has_exam = ExamResult.query.filter(
        ExamResult.guest_account_id == target_obj.id,
        ExamResult.subject_id.in_(teacher_subject_ids)
    ).first() is not None
    if has_exam:
        return True
    has_comment = PageComment.query.join(Page).filter(
        PageComment.guest_account_id == target_obj.id,
        Page.subject_id.in_(teacher_subject_ids)
    ).first() is not None
    return has_comment


@portal.route('/staff/portal/message', methods=['POST'])
@login_required
def staff_send_portal_message():
    """Allow Admins (to anyone) or authorized Teachers (to their Students/subject Guests) to message a portal account."""
    recipient_type = (request.form.get('recipient_type') or '').strip().lower()
    recipient_id = request.form.get('recipient_id', type=int)
    title = (request.form.get('title') or '').strip()[:180]
    message_text = (request.form.get('message') or '').strip()[:2000]

    if recipient_type not in ('guest', 'student') or not recipient_id:
        abort(400)

    target_obj = (
        GuestAccount.query.get_or_404(recipient_id)
        if recipient_type == 'guest'
        else Student.query.get_or_404(recipient_id)
    )

    if not _can_teacher_message_recipient(current_user, recipient_type, target_obj):
        abort(403)

    if not title or not message_text:
        flash(_('Both a subject title and message body are required.'), 'danger')
        return redirect(request.referrer or url_for('teacher.teacher_dashboard'))

    sender_role = _('Administrator') if current_user.is_admin else _('Teacher')
    target_lang = getattr(target_obj, 'preferred_lang', 'en') or 'en'
    target_name = _account_display_name(recipient_type, target_obj, target_lang)

    dispatch_portal_notification(
        recipient_type=recipient_type,
        account_obj=target_obj,
        notification_type='staff_message',
        title=title,
        message=message_text,
        sender_user_id=current_user.id,
        related_url=url_for('portal.my_account'),
        email_template_key='portal_staff_message',
        email_context={
            'name': target_name,
            'sender_name': current_user.display_name(target_lang),
            'sender_role': str(sender_role),
            'title': title,
            'message': message_text,
        },
    )
    flash(_('Message sent to %(name)s.', name=target_name), 'success')
    return redirect(request.referrer or (
        url_for('portal.admin_view_guest', guest_id=target_obj.id)
        if recipient_type == 'guest'
        else url_for('teacher.manage_students')
    ))


@portal.route('/admin/guests')
@login_required
def admin_guests():
    """Admin-only directory of all GuestAccounts with inspection & direct messaging."""
    if not current_user.is_admin:
        abort(403)

    q_str = (request.args.get('q') or '').strip()
    query = GuestAccount.query
    if q_str:
        query = query.filter(or_(
            GuestAccount.name.ilike(f'%{q_str}%'),
            GuestAccount.email.ilike(f'%{q_str}%'),
            GuestAccount.guest_code.ilike(f'%{q_str}%'),
        ))
    guests = query.order_by(GuestAccount.created_at.desc()).all()

    stats_by_guest = {}
    for g in guests:
        stats_by_guest[g.id] = {
            'exams': ExamResult.query.filter_by(guest_account_id=g.id).count(),
            'comments': PageComment.query.filter_by(guest_account_id=g.id, parent_id=None).count(),
            'feedbacks': UserFeedback.query.filter_by(guest_account_id=g.id).count(),
        }

    return render_template(
        'admin/guests.html',
        guests=guests,
        stats_by_guest=stats_by_guest,
        search_query=q_str,
    )


@portal.route('/admin/feedback')
@login_required
def admin_feedback():
    """Admin-only hub for reading all UserFeedback and dispatching personal Admin replies."""
    if not current_user.is_admin:
        abort(403)

    status_filter = (request.args.get('status') or 'all').strip().lower()
    query = UserFeedback.query
    if status_filter == 'pending':
        query = query.filter(or_(UserFeedback.admin_reply == None, UserFeedback.admin_reply == ''))
    elif status_filter == 'replied':
        query = query.filter(UserFeedback.admin_reply != None, UserFeedback.admin_reply != '')

    feedbacks = query.order_by(UserFeedback.created_at.desc()).all()
    pending_count = UserFeedback.query.filter(
        or_(UserFeedback.admin_reply == None, UserFeedback.admin_reply == '')
    ).count()

    return render_template(
        'admin/feedback.html',
        feedbacks=feedbacks,
        status_filter=status_filter,
        pending_count=pending_count,
    )


@portal.route('/admin/feedback/<int:feedback_id>/reply', methods=['POST'])
@login_required
def admin_reply_feedback(feedback_id):
    """Strictly Admin-only route to reply to a UserFeedback and notify its Guest/Student author."""
    if not current_user.is_admin:
        abort(403)

    fb = UserFeedback.query.get_or_404(feedback_id)
    reply_text = (request.form.get('admin_reply') or '').strip()[:2000]
    if not reply_text:
        flash(_('Reply text cannot be empty.'), 'danger')
        return redirect(url_for('portal.admin_feedback'))

    fb.admin_reply = reply_text
    fb.replied_by_id = current_user.id
    fb.replied_at = datetime.utcnow()
    db.session.commit()

    recipient_type = None
    recipient_obj = None
    if fb.student_record_id:
        recipient_type = 'student'
        recipient_obj = Student.query.get(fb.student_record_id)
    elif fb.guest_account_id:
        recipient_type = 'guest'
        recipient_obj = GuestAccount.query.get(fb.guest_account_id)

    if recipient_obj and recipient_type:
        r_lang = getattr(recipient_obj, 'preferred_lang', 'en') or 'en'
        dispatch_portal_notification(
            recipient_type=recipient_type,
            account_obj=recipient_obj,
            notification_type='feedback_reply',
            title=_('Admin Reply to Your Feedback'),
            message=f"{reply_text}\n\n— {current_user.display_name(r_lang)}",
            sender_user_id=current_user.id,
            related_url=url_for('portal.my_account') + '#portal-feedback',
            email_template_key='portal_feedback_reply',
            email_context={
                'name': _account_display_name(recipient_type, recipient_obj, r_lang),
                'admin_name': current_user.display_name(r_lang),
                'feedback_text': (fb.feedback_text or '')[:300],
                'reply_text': reply_text,
            },
        )

    flash(_('Feedback reply sent successfully.'), 'success')
    from app.automation_engine import emit_event
    emit_event('feedback_replied', {
        'author_name': fb.author_name,
        'actor_name': fb.author_name,
        'actor_type': recipient_type or '',
        'actor_id': recipient_obj.id if recipient_obj else None,
        'actor_email': fb.author_email,
        'admin_name': current_user.username,
        'feedback_text': fb.feedback_text,
        'admin_reply': reply_text,
    })
    return redirect(request.referrer or url_for('portal.admin_feedback'))
