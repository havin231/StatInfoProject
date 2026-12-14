import hashlib
import secrets
from datetime import datetime, timedelta
from flask import Blueprint, render_template, url_for, flash, redirect, request, session, current_app
from flask_babel import gettext as _
from flask_login import login_user, current_user, logout_user

from sqlalchemy import func
from app import db, bcrypt, limiter
from app.models import User, TeacherRequest, AdminNotification, PasswordResetToken, Department
from app.forms import LoginForm, TeacherRequestForm, ForgotPasswordForm, ResetPasswordForm
from app.email_service import (
    validate_real_email, verify_email_otp, mirror_admin_notification_emails,
    send_templated_email, log_security_event
)

auth = Blueprint('auth', __name__)

# ==============================================================================
# SECTION 3: AUTHENTICATION (STAFF)
# ==============================================================================

@auth.route('/login', methods=['GET', 'POST'])
@limiter.limit("10 per 15 minutes", methods=["POST"])
def login():
    """
    STAFF PORTAL LOGIN

    Handles authentication for both Teachers and Administrators.
    Includes 'remember me' cookie support.
    """
    if current_user.is_authenticated:
        return redirect(url_for('teacher.teacher_dashboard'))

    form = LoginForm()

    if form.validate_on_submit():
        clean_email = (form.email.data or '').strip().lower()
        user_record = User.query.filter(func.lower(func.trim(User.email)) == clean_email).first()

        pw_matches = False
        if user_record and user_record.password_hash:
            try:
                pw_matches = bcrypt.check_password_hash(user_record.password_hash, form.password.data)
            except (ValueError, TypeError):
                pw_matches = False

        if user_record and pw_matches:
            login_user(user_record, remember=form.remember.data)
            log_security_event('login_success', user_record.username, user_record.email, 'Staff portal login')
            flash(_('Logged in successfully.'), 'success')
            return redirect(url_for('teacher.teacher_dashboard'))
        else:
            log_security_event('login_failed', clean_email or form.email.data, clean_email, 'Invalid staff login credentials')
            flash(_('Authentication failed. Check credentials.'), 'danger')

    return render_template('login.html', title='Staff Access', form=form)


@auth.route('/forgot-password', methods=['GET', 'POST'])
@limiter.limit("10 per 15 minutes", methods=["POST"])
def forgot_password():
    """Send a personal single-use 30-minute password reset link to a Teacher or Admin."""
    if current_user.is_authenticated:
        return redirect(url_for('teacher.teacher_dashboard'))

    form = ForgotPasswordForm()
    if form.validate_on_submit():
        email_ok, clean_email, email_err = validate_real_email(form.email.data, check_mx=False)
        if not email_ok:
            flash(email_err, 'danger')
            return render_template('forgot_password.html', form=form)

        user_record = User.query.filter(func.lower(User.email) == (clean_email or '').lower()).first()
        if user_record:
            PasswordResetToken.query.filter_by(user_id=user_record.id, is_used=False).update(
                {'is_used': True}, synchronize_session=False
            )
            raw_token = secrets.token_urlsafe(32)
            token_hash = hashlib.sha256(raw_token.encode('utf-8')).hexdigest()
            db.session.add(PasswordResetToken(
                user_id=user_record.id,
                token_hash=token_hash,
                is_used=False,
                expires_at=datetime.utcnow() + timedelta(minutes=30),
            ))
            db.session.commit()

            if current_app.config.get('TESTING'):
                current_app.extensions.setdefault('last_reset_token_by_email', {})[user_record.email] = raw_token

            reset_url = url_for('auth.reset_password', token=raw_token, _external=True)
            send_templated_email(
                'password_reset_request',
                user_record.email,
                context={
                    'name': user_record.display_name(user_record.preferred_lang or 'en'),
                    'email': user_record.email,
                    'reset_url': reset_url,
                    'expires_minutes': 30,
                },
                lang=user_record.preferred_lang or 'en',
                category='essential',
            )
            log_security_event('password_reset_requested', user_record.username, user_record.email)
        else:
            log_security_event('password_reset_unknown_email', clean_email, clean_email)

        flash(_('If an account exists for that email address, a password reset link has been sent.'), 'info')
        return redirect(url_for('auth.login'))

    return render_template('forgot_password.html', form=form)


@auth.route('/reset-password/<token>', methods=['GET', 'POST'])
@limiter.limit("10 per 15 minutes", methods=["POST"])
def reset_password(token):
    """Validate single-use reset token, save new password, and email confirmation."""
    if current_user.is_authenticated:
        return redirect(url_for('teacher.teacher_dashboard'))

    token_hash = hashlib.sha256((token or '').encode('utf-8')).hexdigest()
    record = PasswordResetToken.query.filter_by(token_hash=token_hash, is_used=False).first()
    if not record or record.expires_at < datetime.utcnow():
        if record and record.expires_at < datetime.utcnow():
            record.is_used = True
            db.session.commit()
        flash(_('This password reset link is invalid or has expired. Please request a new one.'), 'danger')
        return redirect(url_for('auth.forgot_password'))

    form = ResetPasswordForm()
    if form.validate_on_submit():
        user_record = User.query.get_or_404(record.user_id)
        user_record.password_hash = bcrypt.generate_password_hash(form.password.data).decode('utf-8')
        record.is_used = True
        db.session.commit()

        send_templated_email(
            'password_reset_success',
            user_record.email,
            context={
                'name': user_record.display_name(user_record.preferred_lang or 'en'),
                'email': user_record.email,
                'login_url': url_for('auth.login', _external=True),
                'reset_time': datetime.utcnow().strftime('%Y-%m-%d %H:%M UTC'),
            },
            lang=user_record.preferred_lang or 'en',
            category='essential',
        )
        log_security_event('password_reset_completed', user_record.username, user_record.email)
        flash(_('Your password has been updated! Please sign in with your new password.'), 'success')
        return redirect(url_for('auth.login'))

    return render_template('reset_password.html', form=form)


@auth.route('/logout')
def logout():
    """
    GLOBAL SESSION TERMINATION

    Clears active staff sessions.
    """
    logout_user()
    session.clear()
    flash(_('Session ended.'), 'info')
    return redirect(url_for('public.index'))


@auth.route('/teacher/apply', methods=['GET', 'POST'])
@limiter.limit("10 per 15 minutes", methods=["POST"])
def teacher_apply():
    """
    PUBLIC TEACHER SIGNUP REQUEST APPLICATION (v0.9.0)

    Collects EN/KU name, email, chosen password (hashed), gender, birth date,
    optional bio, and why they want to sign up. Notifies Admins immediately.
    """
    if current_user.is_authenticated:
        return redirect(url_for('teacher.teacher_dashboard'))

    form = TeacherRequestForm()
    departments = Department.query.order_by(Department.name_en.asc()).all()
    if form.validate_on_submit():
        name_en = form.name_en.data.strip()
        name_ku = form.name_ku.data.strip()

        email_ok, email, email_err = validate_real_email(form.email.data)
        if not email_ok:
            flash(email_err, 'danger')
            return render_template('teacher_apply.html', form=form, departments=departments)

        if User.query.filter(func.lower(User.email) == email.lower()).first() or TeacherRequest.query.filter(func.lower(TeacherRequest.email) == email.lower(), TeacherRequest.status == 'pending').first():
            flash(_('An account or pending application with this email already exists.'), 'danger')
            return render_template('teacher_apply.html', form=form, departments=departments)

        if User.query.filter_by(username=name_en).first() or TeacherRequest.query.filter_by(name_en=name_en, status='pending').first():
            flash(_('An account or pending application with this English name already exists.'), 'danger')
            return render_template('teacher_apply.html', form=form, departments=departments)

        dept_choice = (request.form.get('department_choice') or '').strip()
        custom_dept = (request.form.get('custom_department') or '').strip()[:100]
        chosen_dept_id = None
        chosen_custom_dept = None
        if 'department_choice' in request.form:
            if dept_choice == '__other__':
                if not custom_dept:
                    flash(_('Please type your department name when selecting Other.'), 'danger')
                    return render_template('teacher_apply.html', form=form, departments=departments)
                chosen_custom_dept = custom_dept
            elif dept_choice:
                try:
                    d_id = int(dept_choice)
                except ValueError:
                    d_id = 0
                d_obj = db.session.get(Department, d_id) if d_id else None
                if not d_obj:
                    flash(_('Please select a valid department or choose Other.'), 'danger')
                    return render_template('teacher_apply.html', form=form, departments=departments)
                chosen_dept_id = d_obj.id
            else:
                flash(_('Please select a department or choose Other.'), 'danger')
                return render_template('teacher_apply.html', form=form, departments=departments)

        otp_ok, otp_err = verify_email_otp(email, request.form.get('email_otp'), 'teacher_apply')
        if not otp_ok:
            flash(otp_err, 'danger')
            return render_template('teacher_apply.html', form=form, departments=departments)

        pw_hash = bcrypt.generate_password_hash(form.password.data).decode('utf-8')
        req = TeacherRequest(
            name_en=name_en,
            name_ku=name_ku,
            email=email,
            password_hash=pw_hash,
            gender=form.gender.data,
            birth_date=form.birth_date.data,
            bio=form.bio.data.strip() if form.bio.data else None,
            bio_ku=form.bio_ku.data.strip() if form.bio_ku.data else None,
            reason=form.reason.data.strip(),
            reason_ku=form.reason_ku.data.strip() if form.reason_ku.data else None,
            department_id=chosen_dept_id,
            custom_department=chosen_custom_dept,
            status='pending'
        )
        try:
            db.session.add(req)
            db.session.flush()
            ku_reason_line = f"\nPurpose (KU): {req.reason_ku}" if req.reason_ku else ''
            dept_label = req.department.name_en if req.department else (f"Other: {req.custom_department}" if req.custom_department else '-')
            notif = AdminNotification(
                notification_type='teacher_request',
                title=f"New Teacher Signup Request: {name_en} ({name_ku})",
                message=(
                    f"Name: {name_en} / {name_ku} | Email: {email}\n"
                    f"Department: {dept_label} | Gender: {form.gender.data} | Born: {form.birth_date.data.strftime('%Y-%m-%d')}\n"
                    f"Reason: {req.reason}{ku_reason_line}"
                ),
                actor_type='applicant',
                actor_id=req.id,
                actor_name=name_en
            )
            db.session.add(notif)
            db.session.commit()
            mirror_admin_notification_emails(notif, action_url=url_for('admin.admin_teacher_requests', _external=True))
            from app.automation_engine import emit_event
            emit_event('teacher_request_submitted', {
                'name_en': name_en,
                'name_ku': name_ku,
                'actor_name': name_en,
                'email': email,
                'actor_email': email,
                'gender': form.gender.data,
                'reason': req.reason,
                'reason_ku': req.reason_ku or '',
            })
            flash(_('Your teacher application has been submitted! An administrator will review it soon.'), 'success')
            return redirect(url_for('auth.login'))
        except Exception:
            db.session.rollback()
            current_app.logger.exception('Teacher application submission failed')
            flash(_('Error submitting application. Please try again later.'), 'danger')

    return render_template('teacher_apply.html', form=form, departments=departments)
