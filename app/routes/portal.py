import hashlib
import secrets
from datetime import date, datetime, timedelta
from urllib.parse import urlparse

from flask import (
    Blueprint, abort, current_app, flash, jsonify, make_response, redirect,
    render_template, request, session, url_for
)
from flask_babel import get_locale, gettext as _
from flask_login import current_user, login_required
from sqlalchemy import func, or_

from app import db, limiter
from app.email_service import (
    dispatch_portal_notification, log_security_event,
    mirror_admin_notification_emails, send_templated_email,
    validate_real_email
)
from app.models import (
    AdminNotification, ExamResult, GuestAccount, LectureProgress, Page, PageComment,
    PortalAccessToken, PortalNotification, PrivateExam, PrivateExamStudent,
    Question, Student, StudentTeacher, Subject, SubjectBookmark, SubjectTeacher,
    TeacherNotification, User, UserFeedback, WeakTopicMastery, calculate_age
)
from app.routes.helpers import (
    find_account_by_code, find_account_by_email, format_teacher_portal_label,
    generate_unified_guest_code, log_admin_audit
)

portal = Blueprint('portal', __name__)


def _safe_next_url(raw_next):
    """Validate an internal relative redirect target to prevent open redirects."""
    cand = (raw_next or '').strip()
    if not cand or len(cand) > 500:
        return None
    if not cand.startswith('/') or cand.startswith('//'):
        return None
    parsed = urlparse(cand)
    if parsed.scheme or parsed.netloc:
        return None
    return cand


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
    """Bind a 7-day permanent portal session and device cookie for a unified Student/Guest."""
    session.permanent = True
    session['portal_account_type'] = account_obj.account_role if hasattr(account_obj, 'account_role') else account_type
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
        secure=bool(current_app.config.get('SESSION_COOKIE_SECURE', False)),
    )
    return resp


def clear_portal_session():
    """Remove Guest/Student portal session keys cleanly."""
    for key in (
        'portal_account_type',
        'portal_account_id',
        'portal_device_hash',
        'portal_link_token',
        'allowed_exam_review_ids',
        'exam_attempt_state',
    ):
        session.pop(key, None)


def get_active_portal_account():
    """
    Return `(account_role, student_obj)` for the currently authenticated Guest or Student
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

    obj = Student.query.get(acc_id)
    if not obj and acc_type == 'guest':
        legacy = GuestAccount.query.get(acc_id)
        if legacy and legacy.email:
            obj = find_account_by_email(legacy.email)

    if not obj:
        clear_portal_session()
        return None, None
    return obj.account_role, obj


def _account_display_name(account_type, account_obj, lang='en'):
    if not account_obj:
        return _('User')
    try:
        return account_obj.display_name(lang)
    except TypeError:
        return account_obj.display_name()


def _create_portal_access_token(account_type, account_obj, device_id):
    """Issue a 1-hour device-bound PortalAccessToken and return `(raw_token, token_record)`."""
    raw_token = secrets.token_urlsafe(24)
    role = account_obj.account_role if hasattr(account_obj, 'account_role') else account_type
    token_rec = PortalAccessToken(
        account_type=role,
        account_id=account_obj.id,
        token_hash=_hash_portal_secret(raw_token),
        device_hash=_hash_portal_secret(device_id),
        expires_at=datetime.utcnow() + timedelta(hours=1),
    )
    db.session.add(token_rec)
    return raw_token, token_rec


# ==============================================================================
# 1. PORTAL SIGN IN (EMAIL + 8-CHAR CODE) & GUEST SIGN UP (NO OTP)
# ==============================================================================

@portal.route('/portal/access', methods=['GET', 'POST'])
@limiter.limit("20/minute", methods=["POST"])
def portal_access():
    """
    Unified Guest & Student Sign In / Guest Sign Up Gate.
    - Signs in strictly with Email + 8-character Access Code (no 6-digit OTP).
    - If a valid unregistered email is entered, prompts the user to confirm whether it is
      their real email and redirects directly to Sign Up with that email auto-filled.
    - Preserves `next` URL across login/signup so gated actions resume seamlessly.
    """
    next_url = _safe_next_url(request.values.get('next'))
    reason = (request.values.get('reason') or '').strip()[:60]
    acc_type, acc_obj = get_active_portal_account()

    if request.method == 'GET' and acc_obj:
        if next_url:
            return redirect(next_url)
        return redirect(url_for('portal.my_account'))

    if request.method == 'POST':
        raw_email = (request.form.get('email') or request.form.get('identifier') or '').strip()
        submitted_code = (request.form.get('access_code') or request.form.get('code') or request.form.get('portal_code') or '').strip().upper()

        if not raw_email:
            flash(_('Please enter your email address.'), 'danger')
            return redirect(url_for('portal.portal_access', tab='signin', next=next_url, reason=reason))

        email_ok, clean_email, email_err = validate_real_email(raw_email)
        if not email_ok:
            flash(email_err, 'danger')
            return redirect(url_for('portal.portal_access', tab='signin', next=next_url, reason=reason))

        acc = find_account_by_email(clean_email)
        if not acc:
            log_security_event(
                'portal_unregistered_email_prompt',
                clean_email,
                clean_email,
                "Unregistered email entered on /portal/access; prompted user to confirm for auto-signup."
            )
            return render_template(
                'portal/access.html',
                active_tab='signin',
                unregistered_email=clean_email,
                prefill_email=clean_email,
                next_url=next_url,
                reason=reason,
                signup_sent=False,
            )

        expected_code = (acc.student_code or '').strip().upper()
        if not submitted_code or submitted_code != expected_code:
            log_security_event(
                'portal_login_failed',
                acc.display_name('en'),
                acc.email,
                f"Invalid 8-character code entered for unified account id={acc.id}"
            )
            flash(
                _('Incorrect 8-character code. Double-check your code or click "Forgot Code" to have it emailed to you.'),
                'danger'
            )
            return redirect(url_for(
                'portal.portal_access',
                tab='signin',
                email=acc.email,
                next=next_url,
                reason=reason,
            ))

        # Valid Email + 8-Character Code -> Verify inbox ownership & create session
        if not acc.email_verified:
            acc.email_verified = True
        device_id = _get_or_make_device_id()
        raw_token, _rec = _create_portal_access_token(acc.account_role, acc, device_id)
        db.session.commit()

        cur_lang = get_locale().language if get_locale().language in ('en', 'ku') else 'en'
        log_security_event(
            'portal_login_success',
            acc.display_name(cur_lang),
            acc.email,
            f"Signed into {acc.account_role} portal with Email + 8-char code"
        )
        flash(_('Welcome back, %(name)s!', name=acc.display_name(cur_lang)), 'success')
        dest = next_url or url_for('portal.portal_link', token=raw_token)
        resp = make_response(redirect(dest))
        return _set_portal_session_and_cookie(
            resp, acc.account_role, acc, device_id, raw_link_token=raw_token
        )

    active_tab = (request.args.get('tab') or 'signin').strip().lower()
    if active_tab not in ('signin', 'signup'):
        active_tab = 'signin'
    prefill_email = (request.args.get('email') or '').strip().lower()
    signup_sent = request.args.get('signup_sent') == '1'
    return render_template(
        'portal/access.html',
        active_tab=active_tab,
        prefill_email=prefill_email,
        unregistered_email=None,
        next_url=next_url,
        reason=reason,
        signup_sent=signup_sent,
    )


@portal.route('/portal/forgot-code', methods=['POST'])
@limiter.limit("6/minute")
def portal_forgot_code():
    """Send an account's 8-character access code back to its registered email address."""
    next_url = _safe_next_url(request.form.get('next'))
    reason = (request.form.get('reason') or '').strip()[:60]
    raw_email = (request.form.get('email') or '').strip()

    if not raw_email:
        flash(_('Please enter your email address so we can send your 8-character code.'), 'warning')
        return redirect(url_for('portal.portal_access', tab='signin', next=next_url, reason=reason))

    email_ok, clean_email, email_err = validate_real_email(raw_email)
    if not email_ok:
        flash(email_err, 'danger')
        return redirect(url_for('portal.portal_access', tab='signin', next=next_url, reason=reason))

    acc = find_account_by_email(clean_email)
    if not acc:
        return render_template(
            'portal/access.html',
            active_tab='signin',
            unregistered_email=clean_email,
            prefill_email=clean_email,
            next_url=next_url,
            reason=reason,
            signup_sent=False,
        )

    if not acc.student_code:
        acc.student_code = generate_unified_guest_code(8)
        db.session.commit()

    cur_lang = acc.preferred_lang if acc.preferred_lang in ('en', 'ku') else (
        get_locale().language if get_locale().language in ('en', 'ku') else 'en'
    )
    ok, _err = send_templated_email(
        'guest_code_resend',
        acc.email,
        context={
            'name': acc.display_name(cur_lang),
            'code': acc.student_code,
            'portal_url': url_for('portal.portal_access', tab='signin', email=acc.email, next=next_url, _external=True),
        },
        lang=cur_lang,
        category='essential',
    )
    log_security_event(
        'portal_forgot_code_sent',
        acc.display_name('en'),
        acc.email,
        f"Resent 8-char code to {acc.email} (sent={ok})"
    )
    if ok:
        flash(_('Your 8-character access code has been sent to %(email)s.', email=acc.email), 'success')
    else:
        flash(_('Could not dispatch email right now. Please try again later or contact an administrator.'), 'danger')

    return redirect(url_for(
        'portal.portal_access',
        tab='signin',
        email=acc.email,
        next=next_url,
        reason=reason,
    ))


@portal.route('/portal/signup', methods=['POST'])
@limiter.limit("10/minute")
def portal_signup():
    """
    Create a unified Guest record (Student.is_student=False) with bilingual EN/KU names & bios,
    NO 6-digit OTP, email their unique 8-character access code, and redirect to Sign In so
    entering that 8-char code proves inbox ownership.
    """
    next_url = _safe_next_url(request.form.get('next'))
    reason = (request.form.get('reason') or '').strip()[:60]
    raw_email = (request.form.get('email') or '').strip()
    retry_url = url_for('portal.portal_access', tab='signup', email=raw_email, next=next_url, reason=reason)

    name_en = (request.form.get('name_en') or request.form.get('name') or '').strip()[:100]
    name_ku = (request.form.get('name_ku') or '').strip()[:100]
    if not name_en or not name_ku:
        flash(_('Both English and Kurdish names are required.'), 'danger')
        return redirect(retry_url)

    email_ok, clean_email, email_err = validate_real_email(raw_email)
    if not email_ok:
        flash(email_err, 'danger')
        return redirect(url_for('portal.portal_access', tab='signup', next=next_url, reason=reason))

    existing = find_account_by_email(clean_email)
    if existing:
        flash(_('An account with this email already exists. Enter your 8-character code below or click Forgot Code.'), 'warning')
        return redirect(url_for('portal.portal_access', tab='signin', email=clean_email, next=next_url, reason=reason))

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

    bio_en = (request.form.get('bio_en') or request.form.get('personality_info') or '').strip()[:1000] or None
    bio_ku = (request.form.get('bio_ku') or '').strip()[:1000] or None
    dept_en = (request.form.get('department_en') or '').strip()[:100]
    dept_ku = (request.form.get('department_ku') or '').strip()[:100]
    cur_lang = get_locale().language if get_locale().language in ('en', 'ku') else 'en'

    access_code = generate_unified_guest_code(8)
    new_guest = Student(
        student_code=access_code,
        portal_code=None,
        is_student=False,
        email=clean_email,
        email_verified=False,
        email_notifications_enabled=True,
        preferred_lang=cur_lang,
        name_en=name_en,
        name_ku=name_ku,
        bio_en=bio_en,
        bio_ku=bio_ku,
        department_en=dept_en,
        department_ku=dept_ku,
        birth_date=parsed_dob,
        gender=gender,
    )

    try:
        db.session.add(new_guest)
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        flash(_('Could not create account: %(error)s', error=str(e)), 'danger')
        return redirect(retry_url)

    send_templated_email(
        'guest_unified_code',
        clean_email,
        context={
            'name': new_guest.display_name(cur_lang),
            'code': access_code,
            'email': clean_email,
            'portal_url': url_for('portal.portal_access', tab='signin', email=clean_email, next=next_url, _external=True),
        },
        lang=cur_lang,
        category='essential',
    )
    log_security_event(
        'portal_guest_signup',
        new_guest.display_name('en'),
        clean_email,
        f"Registered unified Guest {access_code} via /portal/signup"
    )
    from app.automation_engine import emit_event
    emit_event('guest_registered', {
        'name': new_guest.display_name('en'),
        'actor_name': new_guest.display_name('en'),
        'actor_type': 'guest',
        'actor_id': new_guest.id,
        'actor_email': clean_email,
        'email': clean_email,
        'guest_code': access_code,
        'source': 'portal_signup',
    })
    flash(
        _('Account created! We sent your 8-character access code to %(email)s. Check your inbox and sign in below.',
          email=clean_email),
        'success'
    )
    return redirect(url_for(
        'portal.portal_access',
        tab='signin',
        email=clean_email,
        next=next_url,
        reason=reason,
        signup_sent=1,
    ))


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

    acc = Student.query.get(rec.account_id)
    if not acc and rec.account_type == 'guest':
        legacy = GuestAccount.query.get(rec.account_id)
        if legacy and legacy.email:
            acc = find_account_by_email(legacy.email)
    if not acc:
        return rec, None, None, 'missing'
    return rec, acc.account_role, acc, 'valid'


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
    expected_code = (acc_obj.student_code or '').strip().upper()
    if not submitted_code or submitted_code != expected_code:
        log_security_event(
            'portal_cross_device_failed',
            acc_obj.display_name(get_locale().language),
            acc_obj.email,
            f"Invalid 8-char code attempted on 1-hour cross-device link for {acc_type}:{acc_obj.id}"
        )
        flash(_('Invalid 8-character access code. Access denied.'), 'danger')
        return render_template('portal/device_gate.html', expired=False, token=token), 403

    device_id = _get_or_make_device_id()
    log_security_event(
        'portal_cross_device_unlocked',
        acc_obj.display_name(get_locale().language),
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
    role = account_obj.account_role if hasattr(account_obj, 'account_role') else account_type
    access_code = account_obj.student_code

    res_clauses = [ExamResult.student_record_id == account_obj.id]
    fb_clauses = [UserFeedback.student_record_id == account_obj.id]
    comm_clauses = [PageComment.student_record_id == account_obj.id]
    notif_clauses = [PortalNotification.student_record_id == account_obj.id]

    if account_obj.linked_guest_account_id:
        res_clauses.append(ExamResult.guest_account_id == account_obj.linked_guest_account_id)
        fb_clauses.append(UserFeedback.guest_account_id == account_obj.linked_guest_account_id)
        comm_clauses.append(PageComment.guest_account_id == account_obj.linked_guest_account_id)
        notif_clauses.append(PortalNotification.guest_account_id == account_obj.linked_guest_account_id)

    if account_obj.email:
        res_clauses.append(func.lower(ExamResult.taker_email) == account_obj.email.lower())
        comm_clauses.append(func.lower(PageComment.author_email) == account_obj.email.lower())

    results = (
        ExamResult.query
        .filter(or_(*res_clauses))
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
        .filter(PageComment.parent_id == None, or_(*comm_clauses))
        .order_by(PageComment.created_at.desc())
        .all()
    )
    my_feedbacks = (
        UserFeedback.query
        .filter(or_(*fb_clauses))
        .order_by(UserFeedback.created_at.desc())
        .all()
    )
    my_notifications = (
        PortalNotification.query
        .filter(or_(*notif_clauses))
        .order_by(PortalNotification.is_read.asc(), PortalNotification.created_at.desc())
        .all()
    )
    unread_notif_count = sum(1 for n in my_notifications if not n.is_read)

    # Feature 4: Only list Teachers/Staff who have NOT disabled student messages
    all_staff = (
        User.query
        .filter(User.accept_student_messages == True)
        .order_by(User.is_admin.asc(), User.username.asc())
        .all()
    )
    assigned_tids = {
        lk.teacher_id for lk in StudentTeacher.query.filter_by(student_id=account_obj.id).all()
    }
    assigned_teachers = [
        lk.teacher for lk in StudentTeacher.query.filter_by(student_id=account_obj.id).all() if lk.teacher
    ]
    staff_union = list({u.id: u for u in (all_staff + assigned_teachers)}.values())
    staff_ids = [u.id for u in staff_union]
    teacher_subjects_map = {tid: {} for tid in staff_ids}
    teacher_links_map = {tid: [] for tid in staff_ids}
    if staff_ids:
        for st_link in SubjectTeacher.query.filter(SubjectTeacher.teacher_id.in_(staff_ids)).all():
            teacher_links_map.setdefault(st_link.teacher_id, []).append(st_link)
            if st_link.subject:
                teacher_subjects_map.setdefault(st_link.teacher_id, {})[st_link.subject.id] = st_link.subject
        for direct_subj in Subject.query.filter(Subject.teacher_id.in_(staff_ids)).all():
            if direct_subj:
                teacher_subjects_map.setdefault(direct_subj.teacher_id, {})[direct_subj.id] = direct_subj

    teacher_label_map = {
        u.id: format_teacher_portal_label(
            u,
            cur_lang,
            list(teacher_subjects_map.get(u.id, {}).values()),
            subject_links=teacher_links_map.get(u.id, []),
        )
        for u in staff_union
    }
    teachers_list = sorted(
        all_staff,
        key=lambda u: (0 if u.id in assigned_tids else 1, 1 if u.is_admin else 0, teacher_label_map.get(u.id, '').lower())
    )

    assigned_private_exams = []
    if account_obj.is_student:
        ex_links = PrivateExamStudent.query.filter_by(student_id=account_obj.id).all()
        for ex_lk in ex_links:
            if ex_lk.private_exam:
                assigned_private_exams.append(ex_lk.private_exam)

    portal_share_url = None
    raw_link_tok = session.get('portal_link_token')
    if raw_link_tok and not view_as_admin:
        portal_share_url = url_for('portal.portal_link', token=raw_link_tok, _external=True)

    # Weak Topics count + Lecture Progress & Bookmarks (v0.9.12)
    weak_topics_count = WeakTopicMastery.query.filter_by(
        student_record_id=account_obj.id,
        is_mastered=False,
    ).count()

    lp_rows = (
        LectureProgress.query
        .filter_by(student_record_id=account_obj.id)
        .order_by(LectureProgress.updated_at.desc())
        .all()
    )
    bookmarked_lectures = [
        lp for lp in lp_rows
        if lp.is_bookmarked and lp.page and lp.subject and lp.subject.is_public
    ]

    completed_by_subj = {}
    bookmarked_lec_by_subj = {}
    for lp in lp_rows:
        if lp.is_completed:
            completed_by_subj[lp.subject_id] = completed_by_subj.get(lp.subject_id, 0) + 1
        if lp.is_bookmarked and lp.page and lp.subject and lp.subject.is_public:
            bookmarked_lec_by_subj.setdefault(lp.subject_id, []).append(lp)

    sb_rows = (
        SubjectBookmark.query
        .filter_by(student_record_id=account_obj.id)
        .order_by(SubjectBookmark.id.asc())
        .all()
    )
    pub_subjects_map = {
        s.id: s for s in Subject.query.filter_by(is_public=True).order_by(Subject.id.asc()).all()
    }
    page_counts = dict(
        db.session.query(Page.subject_id, func.count(Page.id))
        .group_by(Page.subject_id)
        .all()
    )

    locked_subjects = []
    optional_bookmarked_subjects = []
    for sb in sb_rows:
        subj = pub_subjects_map.get(sb.subject_id)
        if not subj:
            continue
        tot_p = int(page_counts.get(subj.id, 0) or 0)
        done_p = int(completed_by_subj.get(subj.id, 0) or 0)
        pct = min(100, round((done_p * 100.0) / tot_p)) if tot_p > 0 else 0
        entry = {
            'bookmark_id': sb.id,
            'subject': subj,
            'completed': done_p,
            'total': tot_p,
            'pct': pct,
            'is_locked': bool(sb.is_locked),
            'locked_by_teacher': sb.locked_by_teacher,
            'bookmarked_lectures': bookmarked_lec_by_subj.get(subj.id, []),
        }
        if sb.is_locked:
            locked_subjects.append(entry)
        else:
            optional_bookmarked_subjects.append(entry)

    subject_progress = locked_subjects + optional_bookmarked_subjects

    return {
        'account_type': role,
        'account': account_obj,
        'view_as_admin': view_as_admin,
        'display_name': account_obj.display_name(cur_lang),
        'access_code': access_code,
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
        'teacher_label_map': teacher_label_map,
        'assigned_tids': assigned_tids,
        'assigned_teachers': assigned_teachers,
        'assigned_private_exams': assigned_private_exams,
        'weak_topics_count': weak_topics_count,
        'bookmarked_lectures': bookmarked_lectures,
        'subject_progress': subject_progress,
        'locked_subjects': locked_subjects,
        'optional_bookmarked_subjects': optional_bookmarked_subjects,
    }


@portal.route('/my-account')
def my_account():
    """Personal authenticated Guest or Student dashboard."""
    acc_type, acc_obj = get_active_portal_account()
    if not acc_obj:
        flash(_('Please sign in to access your personal dashboard.'), 'info')
        return redirect(url_for('portal.portal_access', next=url_for('portal.my_account')))

    ctx = _build_portal_dashboard_context(acc_type, acc_obj, view_as_admin=False)
    return render_template('portal/dashboard.html', **ctx)


def _resolve_unified_account_for_admin(account_id):
    acc = Student.query.get(account_id)
    if acc:
        return acc
    legacy = GuestAccount.query.get(account_id)
    if legacy and legacy.email:
        acc = find_account_by_email(legacy.email)
        if acc:
            return acc
    abort(404)


@portal.route('/admin/view_guest/<int:guest_id>')
@login_required
def admin_view_guest(guest_id):
    """Admin-only inspector displaying a Guest's full personal portal."""
    if not current_user.is_admin:
        abort(403)
    guest = _resolve_unified_account_for_admin(guest_id)
    ctx = _build_portal_dashboard_context(guest.account_role, guest, view_as_admin=True)
    return render_template('portal/dashboard.html', **ctx)


@portal.route('/admin/view_student/<int:student_id>')
@login_required
def admin_view_student(student_id):
    """Admin-only inspector displaying a Student's full personal portal."""
    if not current_user.is_admin:
        abort(403)
    student = Student.query.get_or_404(student_id)
    ctx = _build_portal_dashboard_context(student.account_role, student, view_as_admin=True)
    return render_template('portal/dashboard.html', **ctx)


@portal.route('/my-account/profile', methods=['POST'])
def update_my_profile():
    """Allow Guest or Student to self-edit bilingual names, bios, birth date, gender & email preferences."""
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
    elif not acc_obj.is_student and raw_gender == '':
        acc_obj.gender = None

    pref_lang = (request.form.get('preferred_lang') or '').strip().lower()
    if pref_lang in ('en', 'ku'):
        acc_obj.preferred_lang = pref_lang
        session['lang'] = pref_lang

    acc_obj.email_notifications_enabled = (request.form.get('email_notifications_enabled') == 'on')

    name_en = (request.form.get('name_en') or request.form.get('name') or '').strip()[:100]
    name_ku = (request.form.get('name_ku') or '').strip()[:100]
    if not name_en or not name_ku:
        flash(_('Both English and Kurdish names are required.'), 'danger')
        return redirect(url_for('portal.my_account'))
    acc_obj.name_en = name_en
    acc_obj.name_ku = name_ku

    if 'bio_en' in request.form:
        acc_obj.bio_en = (request.form.get('bio_en') or '').strip()[:1000] or None
    elif 'personality_info' in request.form:
        acc_obj.bio_en = (request.form.get('personality_info') or '').strip()[:1000] or None
    if 'bio_ku' in request.form:
        acc_obj.bio_ku = (request.form.get('bio_ku') or '').strip()[:1000] or None

    if 'department_en' in request.form:
        acc_obj.department_en = (request.form.get('department_en') or '').strip()[:100]
    if 'department_ku' in request.form:
        acc_obj.department_ku = (request.form.get('department_ku') or '').strip()[:100]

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
    if notif.student_record_id and notif.student_record_id == acc_obj.id:
        return True
    if acc_obj.linked_guest_account_id and notif.guest_account_id == acc_obj.linked_guest_account_id:
        return True
    return False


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
    clauses = [PortalNotification.student_record_id == acc_obj.id]
    if acc_obj.linked_guest_account_id:
        clauses.append(PortalNotification.guest_account_id == acc_obj.linked_guest_account_id)
    PortalNotification.query.filter(or_(*clauses), PortalNotification.is_read == False).update(
        {'is_read': True}, synchronize_session=False
    )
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
    Respects User.accept_student_messages: opted-out teachers cannot receive direct student messages.
    Always notifies the Administrators (and any selected enabled teacher).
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

    role = acc_obj.account_role
    sender_name = acc_obj.display_name('en')
    access_code = acc_obj.student_code
    kind_label = 'Account Change Request' if req_kind == 'account_change_request' else 'Message'

    target_teacher_ids = []
    if teacher_id:
        chosen_teacher = User.query.get(teacher_id)
        if not chosen_teacher or not getattr(chosen_teacher, 'accept_student_messages', True):
            flash(_('The selected teacher is not currently accepting direct messages from students or guests.'), 'danger')
            return redirect(url_for('portal.my_account') + '#portal-message-card')
        target_teacher_ids.append(chosen_teacher.id)
    elif acc_obj.is_student:
        for lk in StudentTeacher.query.filter_by(student_id=acc_obj.id).all():
            if lk.teacher and getattr(lk.teacher, 'accept_student_messages', True):
                target_teacher_ids.append(lk.teacher_id)

    teacher_names = []
    _t_map = {u.id: u for u in User.query.filter(User.id.in_(target_teacher_ids)).all()} if target_teacher_ids else {}
    for tid in target_teacher_ids:
        t_obj = _t_map.get(tid)
        if t_obj:
            teacher_names.append(t_obj.username)
            db.session.add(TeacherNotification(
                teacher_id=tid,
                sender_id=None,
                notification_type='portal_message',
                title=f"[{role.title()} {kind_label}] {title}"[:200],
                message=(
                    f"From: {sender_name} ({role.title()} Code: {access_code})\n"
                    f"Email: {acc_obj.email or 'N/A'}\n"
                    f"Type: {kind_label}\n\n"
                    f"{body}"
                ),
            ))

    admin_notif = AdminNotification(
        notification_type=req_kind,
        title=f"[{role.title()} {kind_label}] {title}"[:200],
        message=(
            f"From: {sender_name} ({role.title()} Code: {access_code})\n"
            f"Email: {acc_obj.email or 'N/A'}\n"
            f"Copied to Teacher(s): {', '.join(teacher_names) if teacher_names else 'None / Opted Out'}\n\n"
            f"{body}"
        ),
        actor_type=role,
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
            'sender_type': role,
            'actor_type': role,
            'actor_id': acc_obj.id,
            'actor_email': acc_obj.email,
            'request_kind': req_kind,
            'title': title,
            'message': body,
            'teacher_id': teacher_id,
            'teacher_ids': target_teacher_ids,
        })
        if target_teacher_ids:
            flash(_('Your message was delivered to both the selected Teacher(s) and the Administrators.'), 'success')
        else:
            flash(_('Your message was delivered to the Administrators.'), 'success')
    except Exception as e:
        db.session.rollback()
        flash(_('Error sending message: %(error)s', error=str(e)), 'danger')

    return redirect(url_for('portal.my_account') + '#portal-message-card')


# ==============================================================================
# 5. STAFF MESSAGING, UNIFIED GUEST DIRECTORY & ADMIN FEEDBACK HUB
# ==============================================================================

def _can_teacher_message_recipient(teacher_user, target_obj):
    if teacher_user.is_admin:
        return True
    if StudentTeacher.query.filter_by(student_id=target_obj.id, teacher_id=teacher_user.id).first():
        return True

    teacher_subject_ids = {s.id for s in teacher_user.subjects} | {
        st.subject_id for st in SubjectTeacher.query.filter_by(teacher_id=teacher_user.id).all()
    }
    if not teacher_subject_ids:
        return False

    ex_clauses = [ExamResult.student_record_id == target_obj.id]
    cm_clauses = [PageComment.student_record_id == target_obj.id]
    if target_obj.linked_guest_account_id:
        ex_clauses.append(ExamResult.guest_account_id == target_obj.linked_guest_account_id)
        cm_clauses.append(PageComment.guest_account_id == target_obj.linked_guest_account_id)

    has_exam = ExamResult.query.filter(
        or_(*ex_clauses),
        ExamResult.subject_id.in_(teacher_subject_ids)
    ).first() is not None
    if has_exam:
        return True
    has_comment = PageComment.query.join(Page).filter(
        or_(*cm_clauses),
        Page.subject_id.in_(teacher_subject_ids)
    ).first() is not None
    return has_comment


@portal.route('/staff/portal/message', methods=['POST'])
@login_required
def staff_send_portal_message():
    """Allow Admins (to anyone) or authorized Teachers (to their Students/subject Guests) to message a unified account."""
    recipient_type = (request.form.get('recipient_type') or 'student').strip().lower()
    recipient_id = request.form.get('recipient_id', type=int)
    title = (request.form.get('title') or '').strip()[:180]
    message_text = (request.form.get('message') or '').strip()[:2000]

    if recipient_type not in ('guest', 'student') or not recipient_id:
        abort(400)

    target_obj = Student.query.get(recipient_id)
    if not target_obj and recipient_type == 'guest':
        legacy = GuestAccount.query.get(recipient_id)
        if legacy and legacy.email:
            target_obj = find_account_by_email(legacy.email)
    if not target_obj:
        abort(404)

    if not _can_teacher_message_recipient(current_user, target_obj):
        abort(403)

    if not title or not message_text:
        flash(_('Both a subject title and message body are required.'), 'danger')
        return redirect(request.referrer or url_for('teacher.teacher_dashboard'))

    actual_role = target_obj.account_role
    sender_role = _('Administrator') if current_user.is_admin else _('Teacher')
    target_lang = getattr(target_obj, 'preferred_lang', 'en') or 'en'
    target_name = target_obj.display_name(target_lang)

    dispatch_portal_notification(
        recipient_type=actual_role,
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
        if actual_role == 'guest'
        else url_for('teacher.manage_students')
    ))


@portal.route('/admin/guests')
@login_required
def admin_guests():
    """Admin-only directory of unified Guest accounts (Student.is_student=False) with create/promote/inspect."""
    if not current_user.is_admin:
        abort(403)

    q_str = (request.args.get('q') or '').strip()
    query = Student.query.filter_by(is_student=False)
    if q_str:
        query = query.filter(or_(
            Student.name_en.ilike(f'%{q_str}%'),
            Student.name_ku.ilike(f'%{q_str}%'),
            Student.email.ilike(f'%{q_str}%'),
            Student.student_code.ilike(f'%{q_str}%'),
            Student.bio_en.ilike(f'%{q_str}%'),
            Student.bio_ku.ilike(f'%{q_str}%'),
        ))
    guests = query.order_by(Student.created_at.desc()).all()

    stats_by_guest = {g.id: {'exams': 0, 'comments': 0, 'feedbacks': 0} for g in guests}
    if guests:
        sid_map = {g.id: g.id for g in guests}
        lid_map = {g.linked_guest_account_id: g.id for g in guests if g.linked_guest_account_id}

        def _tally(key, rows):
            seen = {}
            for rid, sr, ga in rows:
                owners = set()
                if sr in sid_map:
                    owners.add(sid_map[sr])
                if ga in lid_map:
                    owners.add(lid_map[ga])
                for o in owners:
                    seen.setdefault(o, set()).add(rid)
            for o, ids in seen.items():
                stats_by_guest[o][key] = len(ids)

        def _cond(sr_col, ga_col):
            c = [sr_col.in_(list(sid_map))]
            if lid_map:
                c.append(ga_col.in_(list(lid_map)))
            return or_(*c)

        _tally('exams', db.session.query(ExamResult.id, ExamResult.student_record_id, ExamResult.guest_account_id)
               .filter(_cond(ExamResult.student_record_id, ExamResult.guest_account_id)).all())
        _tally('comments', db.session.query(PageComment.id, PageComment.student_record_id, PageComment.guest_account_id)
               .filter(PageComment.parent_id == None, _cond(PageComment.student_record_id, PageComment.guest_account_id)).all())
        _tally('feedbacks', db.session.query(UserFeedback.id, UserFeedback.student_record_id, UserFeedback.guest_account_id)
               .filter(_cond(UserFeedback.student_record_id, UserFeedback.guest_account_id)).all())

    teachers_list = User.query.order_by(User.is_admin.asc(), User.username.asc()).all()
    return render_template(
        'admin/guests.html',
        guests=guests,
        stats_by_guest=stats_by_guest,
        search_query=q_str,
        teachers_list=teachers_list,
    )


@portal.route('/admin/guests/create', methods=['POST'])
@login_required
def admin_create_guest():
    """Allow Administrators to create a bilingual Guest account directly."""
    if not current_user.is_admin:
        abort(403)

    name_en = (request.form.get('name_en') or '').strip()[:100]
    name_ku = (request.form.get('name_ku') or '').strip()[:100]
    bio_en = (request.form.get('bio_en') or '').strip()[:1000] or None
    bio_ku = (request.form.get('bio_ku') or '').strip()[:1000] or None
    dept_en = (request.form.get('department_en') or '').strip()[:100]
    dept_ku = (request.form.get('department_ku') or '').strip()[:100]
    pref_lang = (request.form.get('preferred_lang') or 'en').strip().lower()
    if pref_lang not in ('en', 'ku'):
        pref_lang = 'en'

    if not name_en or not name_ku:
        flash(_('Both English and Kurdish names are required.'), 'danger')
        return redirect(url_for('portal.admin_guests'))

    email_ok, clean_email, email_err = validate_real_email(request.form.get('email'))
    if not email_ok:
        flash(email_err, 'danger')
        return redirect(url_for('portal.admin_guests'))

    existing = find_account_by_email(clean_email)
    if existing:
        flash(
            _('An account with email %(email)s already exists (Code: %(code)s).',
              email=clean_email, code=existing.student_code),
            'warning'
        )
        return redirect(url_for('portal.admin_guests'))

    parsed_dob = None
    raw_dob = (request.form.get('birth_date') or '').strip()
    if raw_dob:
        try:
            parsed_dob = datetime.strptime(raw_dob, '%Y-%m-%d').date()
        except ValueError:
            flash(_('Invalid birth date format.'), 'danger')
            return redirect(url_for('portal.admin_guests'))
    gender = (request.form.get('gender') or '').strip().lower()
    if gender not in ('male', 'female'):
        gender = None

    code = generate_unified_guest_code(8)
    new_guest = Student(
        student_code=code,
        portal_code=None,
        is_student=False,
        email=clean_email,
        email_verified=True,
        email_notifications_enabled=True,
        preferred_lang=pref_lang,
        name_en=name_en,
        name_ku=name_ku,
        bio_en=bio_en,
        bio_ku=bio_ku,
        department_en=dept_en,
        department_ku=dept_ku,
        birth_date=parsed_dob,
        gender=gender,
    )
    try:
        db.session.add(new_guest)
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        flash(_('Error creating guest: %(error)s', error=str(e)), 'danger')
        return redirect(url_for('portal.admin_guests'))

    send_templated_email(
        'guest_unified_code',
        clean_email,
        context={
            'name': new_guest.display_name(pref_lang),
            'code': code,
            'email': clean_email,
            'portal_url': url_for('portal.portal_access', tab='signin', email=clean_email, _external=True),
        },
        lang=pref_lang,
        category='essential',
    )
    log_security_event('admin_guest_created', new_guest.display_name('en'), clean_email, f"Admin {current_user.username} created Guest {code}")
    flash(_('Guest account created! 8-Char Access Code: %(code)s', code=code), 'success')
    return redirect(url_for('portal.admin_guests'))


@portal.route('/admin/guests/<int:guest_id>/promote', methods=['POST'])
@login_required
def admin_promote_guest(guest_id):
    """Promote a Guest (is_student=False) to Student (is_student=True) while keeping code & history."""
    if not current_user.is_admin:
        abort(403)

    acc = Student.query.get_or_404(guest_id)
    teacher_ids = request.form.getlist('teacher_ids', type=int)

    was_guest = not bool(acc.is_student)
    acc.is_student = True
    if request.form.get('department_en'):
        acc.department_en = (request.form.get('department_en') or '').strip()[:100]
    if request.form.get('department_ku'):
        acc.department_ku = (request.form.get('department_ku') or '').strip()[:100]

    assigned_names = []
    for tid in teacher_ids:
        t_obj = User.query.get(tid)
        if t_obj:
            assigned_names.append(t_obj.username)
            if not StudentTeacher.query.filter_by(student_id=acc.id, teacher_id=t_obj.id).first():
                db.session.add(StudentTeacher(student_id=acc.id, teacher_id=t_obj.id))

    db.session.commit()

    acc_lang = acc.preferred_lang if acc.preferred_lang in ('en', 'ku') else 'en'
    teacher_str = ', '.join(assigned_names) if assigned_names else _('Administration')
    if was_guest:
        dispatch_portal_notification(
            recipient_type='student',
            account_obj=acc,
            notification_type='guest_promoted',
            title=_('Your Account Has Been Upgraded to Student'),
            message=_('You now have Student access while keeping your 8-character code %(code)s. Assigned teacher(s): %(teachers)s.',
                      code=acc.student_code, teachers=teacher_str),
            sender_user_id=current_user.id,
            related_url=url_for('portal.my_account'),
            email_template_key='guest_promoted_to_student',
            email_context={
                'name': acc.display_name(acc_lang),
                'teacher_name': teacher_str,
                'code': acc.student_code,
                'portal_url': url_for('portal.portal_access', tab='signin', email=acc.email or '', _external=True),
            },
            force_email=True,
        )
        from app.automation_engine import emit_event
        emit_event('guest_promoted', {
            'student_name': acc.display_name('en'),
            'actor_name': acc.display_name('en'),
            'actor_type': 'student',
            'actor_id': acc.id,
            'actor_email': acc.email,
            'student_code': acc.student_code,
            'teacher_names': teacher_str,
        })

    flash(_('%(name)s promoted to Student (code preserved: %(code)s).',
            name=acc.display_name('en'), code=acc.student_code), 'success')
    return redirect(request.referrer or url_for('portal.admin_guests'))


@portal.route('/admin/guests/<int:guest_id>/regenerate_code', methods=['POST'])
@login_required
def admin_regenerate_guest_code(guest_id):
    """Regenerate a Guest's 8-character code and email the new code."""
    if not current_user.is_admin:
        abort(403)
    acc = Student.query.get_or_404(guest_id)
    acc.student_code = generate_unified_guest_code(8)
    db.session.commit()

    acc_lang = acc.preferred_lang if acc.preferred_lang in ('en', 'ku') else 'en'
    if acc.email:
        dispatch_portal_notification(
            recipient_type=acc.account_role,
            account_obj=acc,
            notification_type='code_regenerated',
            title=_('New 8-Character Access Code Issued'),
            message=_('An administrator issued your new 8-character code: %(code)s', code=acc.student_code),
            sender_user_id=current_user.id,
            related_url=url_for('portal.portal_access', tab='signin', email=acc.email, _external=True),
            email_template_key='student_code_regenerated',
            email_context={
                'name': acc.display_name(acc_lang),
                'code': acc.student_code,
                'portal_url': url_for('portal.portal_access', tab='signin', email=acc.email, _external=True),
            },
            force_email=True,
        )
    flash(_('New 8-character code generated: %(code)s', code=acc.student_code), 'success')
    return redirect(request.referrer or url_for('portal.admin_guests'))


@portal.route('/admin/guests/<int:guest_id>/delete', methods=['POST'])
@login_required
def admin_delete_guest(guest_id):
    """Delete a Guest record using strict bottom-up InnoDB FK teardown."""
    if not current_user.is_admin:
        abort(403)
    acc = Student.query.get_or_404(guest_id)
    try:
        PortalNotification.query.filter_by(student_record_id=acc.id).delete(synchronize_session=False)
        PrivateExamStudent.query.filter_by(student_id=acc.id).delete(synchronize_session=False)
        StudentTeacher.query.filter_by(student_id=acc.id).delete(synchronize_session=False)
        WeakTopicMastery.query.filter_by(student_record_id=acc.id).delete(synchronize_session=False)
        LectureProgress.query.filter_by(student_record_id=acc.id).delete(synchronize_session=False)
        SubjectBookmark.query.filter_by(student_record_id=acc.id).delete(synchronize_session=False)
        ExamResult.query.filter_by(student_record_id=acc.id).update({'student_record_id': None}, synchronize_session=False)
        PageComment.query.filter_by(student_record_id=acc.id).update({'student_record_id': None}, synchronize_session=False)
        UserFeedback.query.filter_by(student_record_id=acc.id).update({'student_record_id': None}, synchronize_session=False)
        PortalAccessToken.query.filter_by(account_id=acc.id).delete(synchronize_session=False)
        name_snap = acc.display_name('en')
        db.session.delete(acc)
        log_admin_audit(
            'guest_deleted',
            target_type='guest',
            target_id=guest_id,
            summary=f'Permanently deleted Guest account "{name_snap}"',
        )
        db.session.commit()
        flash(_('Guest account permanently deleted.'), 'success')
    except Exception as e:
        db.session.rollback()
        flash(_('Could not delete guest: %(error)s', error=str(e)), 'danger')
    return redirect(url_for('portal.admin_guests'))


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

    recipient_obj = None
    if fb.student_record_id:
        recipient_obj = Student.query.get(fb.student_record_id)
    elif fb.guest_account_id:
        legacy = GuestAccount.query.get(fb.guest_account_id)
        if legacy and legacy.email:
            recipient_obj = find_account_by_email(legacy.email)
    elif fb.author_email:
        recipient_obj = find_account_by_email(fb.author_email)

    recipient_type = recipient_obj.account_role if recipient_obj else None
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
                'name': recipient_obj.display_name(r_lang),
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


# ==============================================================================
# SPACED-REPETITION WEAK TOPICS PRACTICE & MANUAL LECTURE PROGRESS (v0.9.12)
# ==============================================================================

@portal.route('/my-account/practice', methods=['GET', 'POST'])
def weak_topics_practice():
    """
    Spaced-Repetition Weak Topics Practice Mode (Portal Students & Guests).
    Targets previously missed public Subject/Lecture questions ONLY.
    Never creates ExamResult rows; answering right 2 times in a row marks the question mastered.
    """
    _acc_type, acc_obj = get_active_portal_account()
    if not acc_obj:
        flash(_('Please sign in to access Weak Topics Practice.'), 'info')
        return redirect(url_for('portal.portal_access', next=url_for('portal.weak_topics_practice')))

    subject_id = request.values.get('subject_id', type=int)
    limit = request.values.get('limit', type=int) or 10
    if limit not in (5, 10, 20):
        limit = 10

    available_subjects = (
        db.session.query(Subject)
        .join(WeakTopicMastery, WeakTopicMastery.subject_id == Subject.id)
        .filter(
            WeakTopicMastery.student_record_id == acc_obj.id,
            WeakTopicMastery.is_mastered == False,
            Subject.is_public == True,
        )
        .distinct()
        .order_by(Subject.name.asc())
        .all()
    )

    practice_results = None
    if request.method == 'POST':
        raw_wt_ids = request.form.getlist('wt_id')
        wt_ids = []
        for r in raw_wt_ids:
            try:
                wt_ids.append(int(r))
            except (ValueError, TypeError):
                continue

        items = (
            WeakTopicMastery.query
            .filter(
                WeakTopicMastery.student_record_id == acc_obj.id,
                WeakTopicMastery.id.in_(wt_ids) if wt_ids else False,
            )
            .all()
        )
        items_by_id = {it.id: it for it in items}
        ordered_items = [items_by_id[i] for i in wt_ids if i in items_by_id]

        now_utc = datetime.utcnow()
        correct_cnt = 0
        mastered_now = 0
        breakdown = []

        for wt in ordered_items:
            q_obj = wt.question
            if not q_obj:
                continue
            chosen = (request.form.get(f'q_{q_obj.id}') or '').strip().upper()[:5]
            is_ok = bool(chosen and chosen == q_obj.correct_answer)
            wt.last_practiced_at = now_utc
            if is_ok:
                correct_cnt += 1
                wt.practice_correct_streak = int(wt.practice_correct_streak or 0) + 1
                if wt.practice_correct_streak >= 2:
                    wt.is_mastered = True
                    mastered_now += 1
            else:
                wt.miss_count = int(wt.miss_count or 0) + 1
                wt.practice_correct_streak = 0
                wt.is_mastered = False
                wt.last_missed_at = now_utc

            breakdown.append({
                'wt': wt,
                'question': q_obj,
                'selected': chosen or None,
                'correct': q_obj.correct_answer,
                'is_correct': is_ok,
                'streak': wt.practice_correct_streak,
                'mastered': wt.is_mastered,
            })

        db.session.commit()
        practice_results = {
            'total': len(breakdown),
            'correct_count': correct_cnt,
            'mastered_now': mastered_now,
            'breakdown': breakdown,
        }
        flash(
            _('Practice complete: %(c)s/%(t)s correct (%(m)s question(s) mastered!).',
              c=correct_cnt, t=len(breakdown), m=mastered_now),
            'success' if correct_cnt == len(breakdown) else 'info'
        )

    deck_query = (
        WeakTopicMastery.query
        .join(Subject, WeakTopicMastery.subject_id == Subject.id)
        .filter(
            WeakTopicMastery.student_record_id == acc_obj.id,
            WeakTopicMastery.is_mastered == False,
            Subject.is_public == True,
        )
    )
    if subject_id:
        deck_query = deck_query.filter(WeakTopicMastery.subject_id == subject_id)

    deck_items = (
        deck_query
        .order_by(WeakTopicMastery.last_missed_at.desc(), WeakTopicMastery.miss_count.desc())
        .limit(limit)
        .all()
    )

    total_unmastered = WeakTopicMastery.query.filter_by(
        student_record_id=acc_obj.id, is_mastered=False
    ).count()
    total_mastered = WeakTopicMastery.query.filter_by(
        student_record_id=acc_obj.id, is_mastered=True
    ).count()

    return render_template(
        'portal/weak_practice.html',
        account=acc_obj,
        deck_items=deck_items,
        available_subjects=available_subjects,
        selected_subject_id=subject_id,
        selected_limit=limit,
        total_unmastered=total_unmastered,
        total_mastered=total_mastered,
        practice_results=practice_results,
    )


def _toggle_lecture_progress_field(page_id, field_name):
    """Toggle manual `is_completed` or `is_bookmarked` for the active portal Student or Guest."""
    _acc_type, acc_obj = get_active_portal_account()
    if not acc_obj:
        if request.is_json or request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return jsonify(status='unauthorized', message='Sign in required'), 401
        flash(_('Please sign in to save your lecture progress.'), 'info')
        return redirect(url_for('portal.portal_access'))

    lecture = Page.query.get_or_404(page_id)
    if not lecture.subject or not lecture.subject.is_public:
        abort(403)

    lp = LectureProgress.query.filter_by(
        student_record_id=acc_obj.id,
        page_id=lecture.id,
    ).first()
    if not lp:
        lp = LectureProgress(
            student_record_id=acc_obj.id,
            page_id=lecture.id,
            subject_id=lecture.subject_id,
            is_completed=False,
            is_bookmarked=False,
        )
        db.session.add(lp)

    new_val = not bool(getattr(lp, field_name))
    setattr(lp, field_name, new_val)
    if field_name == 'is_completed':
        lp.completed_at = datetime.utcnow() if new_val else None
    subject_bookmarked = False
    if field_name == 'is_bookmarked' and new_val:
        # Bookmarking a lecture automatically bookmarks its parent Subject so it appears in the Portal
        sb = SubjectBookmark.query.filter_by(
            student_record_id=acc_obj.id,
            subject_id=lecture.subject_id,
        ).first()
        if not sb:
            db.session.add(SubjectBookmark(
                student_record_id=acc_obj.id,
                subject_id=lecture.subject_id,
                is_locked=False,
            ))
        subject_bookmarked = True
    lp.updated_at = datetime.utcnow()
    db.session.commit()

    if request.is_json or request.headers.get('Accept', '').startswith('application/json'):
        return jsonify(
            status='ok',
            page_id=lecture.id,
            subject_id=lecture.subject_id,
            is_completed=bool(lp.is_completed),
            is_bookmarked=bool(lp.is_bookmarked),
            subject_bookmarked=subject_bookmarked or bool(
                SubjectBookmark.query.filter_by(
                    student_record_id=acc_obj.id,
                    subject_id=lecture.subject_id,
                ).first()
            ),
        )

    if field_name == 'is_completed':
        flash(_('Marked lecture as completed.') if new_val else _('Marked lecture as not completed.'), 'success')
    else:
        flash(_('Lecture added to bookmarks.') if new_val else _('Lecture removed from bookmarks.'), 'info')
    return redirect(_safe_next_url(request.form.get('next_url')) or url_for('public.view_page', slug=lecture.subject.slug, page_id=lecture.id))


@portal.route('/portal/subject/<int:subject_id>/toggle-bookmark', methods=['POST'])
def toggle_subject_bookmark(subject_id):
    """Toggle manual Subject bookmark for a Student or Guest (teacher-locked bookmarks cannot be removed)."""
    _acc_type, acc_obj = get_active_portal_account()
    wants_json = request.is_json or request.headers.get('Accept', '').startswith('application/json') or request.headers.get('X-Requested-With') == 'XMLHttpRequest'
    if not acc_obj:
        if wants_json:
            return jsonify(status='unauthorized', message='Sign in required'), 401
        flash(_('Please sign in to bookmark subjects.'), 'info')
        return redirect(url_for('portal.portal_access'))

    subj = Subject.query.get_or_404(subject_id)
    if not subj.is_public:
        abort(403)

    sb = SubjectBookmark.query.filter_by(
        student_record_id=acc_obj.id,
        subject_id=subj.id,
    ).first()

    if sb:
        if sb.is_locked:
            msg = _('This subject was assigned by your teacher and cannot be removed from bookmarks.')
            if wants_json:
                return jsonify(status='locked', is_bookmarked=True, is_locked=True, subject_id=subj.id, message=msg), 403
            flash(msg, 'warning')
            return redirect(_safe_next_url(request.form.get('next_url')) or url_for('portal.my_account'))

        # Delete ONLY the SubjectBookmark row; keep LectureProgress (completed & bookmarked lectures) intact
        db.session.delete(sb)
        db.session.commit()
        if wants_json:
            return jsonify(
                status='ok',
                subject_id=subj.id,
                is_bookmarked=False,
                is_locked=False,
                message=_('Subject removed from bookmarks. Your lecture progress remains saved.'),
            )
        flash(_('Subject removed from bookmarks. Your lecture progress remains saved.'), 'info')
        return redirect(_safe_next_url(request.form.get('next_url')) or url_for('portal.my_account'))

    new_sb = SubjectBookmark(
        student_record_id=acc_obj.id,
        subject_id=subj.id,
        is_locked=False,
    )
    db.session.add(new_sb)
    db.session.commit()
    if wants_json:
        return jsonify(
            status='ok',
            subject_id=subj.id,
            is_bookmarked=True,
            is_locked=False,
            message=_('Subject added to your Portal bookmarks.'),
        )
    flash(_('Subject added to your Portal bookmarks.'), 'success')
    return redirect(_safe_next_url(request.form.get('next_url')) or url_for('public.index'))


@portal.route('/portal/lecture/<int:page_id>/toggle-complete', methods=['POST'])
def toggle_lecture_complete(page_id):
    return _toggle_lecture_progress_field(page_id, 'is_completed')


@portal.route('/portal/lecture/<int:page_id>/toggle-bookmark', methods=['POST'])
def toggle_lecture_bookmark(page_id):
    return _toggle_lecture_progress_field(page_id, 'is_bookmarked')
