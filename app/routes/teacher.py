from flask import Blueprint, render_template, url_for, flash, redirect, abort, request, jsonify
from flask_babel import gettext as _
from flask_login import login_required, current_user
from sqlalchemy import or_

from app import db, bcrypt
from app.models import (
    User, Subject, Page, Question, Resource, ExamResult,
    SubjectTeacher, AdminNotification, PageComment, TeacherNotification,
    Student, StudentTeacher, TeacherRequest, GuestAccount, ErrorReport,
    PrivateExam, PrivateQuestion, PrivateExamQuestion, PrivateExamStudent,
    PortalNotification, PortalAccessToken, UserFeedback, AdminAuditLog,
    ExamAttemptAnswer, WeakTopicMastery, LectureProgress
)
from app.forms import (
    SubjectForm, TeacherSignupForm, TeacherEditForm,
    TeacherProfileForm, AdminMessageForm, TeacherToAdminMessageForm,
    StudentManageForm
)
from app.routes.helpers import (
    can_edit_subject, generate_student_code, find_account_by_email,
    log_admin_audit, collect_system_health
)
from app.email_service import (
    validate_real_email, verify_email_otp, send_templated_email,
    mirror_admin_notification_emails, dispatch_portal_notification
)

teacher = Blueprint('teacher', __name__)


def _build_teacher_dashboard_context(target_user, view_as_admin=False):
    """Build identical Teacher Dashboard context for both the teacher and Admin inspector."""
    assignments = SubjectTeacher.query.filter_by(teacher_id=target_user.id).all()
    assigned_subjects = [a.subject for a in assignments if a.subject]
    assignment_map = {a.subject_id: a for a in assignments}

    # Dashboard small notification box shows ONLY unread notifications
    teacher_notifications = TeacherNotification.query.filter_by(
        teacher_id=target_user.id,
        is_read=False
    ).order_by(
        TeacherNotification.created_at.desc()
    ).all()
    total_notifications_count = TeacherNotification.query.filter_by(teacher_id=target_user.id).count()

    profile_form = TeacherProfileForm(obj=target_user)
    admin_msg_form = TeacherToAdminMessageForm()
    my_students_count = StudentTeacher.query.filter_by(teacher_id=target_user.id).count()

    return dict(
        subjects=assigned_subjects,
        assignment_map=assignment_map,
        teacher_notifications=teacher_notifications,
        total_notifications_count=total_notifications_count,
        profile_form=profile_form,
        admin_msg_form=admin_msg_form,
        my_students_count=my_students_count,
        inspected_teacher=target_user,
        teacher_name=target_user.username,
        view_as_admin=view_as_admin
    )

# ==============================================================================
# SECTION 5: STAFF DASHBOARD & TEACHER ADMINISTRATION
# ==============================================================================

@teacher.route('/teacher/dashboard')
@login_required
def teacher_dashboard():
    """
    CENTRAL STAFF CONTROL PANEL

    Logic:
    - Admin Mode: Pulls unread notifications for the sidebar box + all subjects & staff.
    - Teacher Mode: Uses _build_teacher_dashboard_context (only unread in small box).
    """
    # 1. Administrator Context
    if current_user.is_admin:
        # Admin sidebar box displays ONLY unread (is_checked=False) notifications
        notifications = AdminNotification.query.filter_by(
            is_checked=False
        ).order_by(
            AdminNotification.created_at.desc()
        ).all()
        total_notifications_count = AdminNotification.query.count()
        unread_comments_count = PageComment.query.filter_by(
            is_read_by_admin=False,
            is_teacher_reply=False
        ).count()
        pending_requests_count = TeacherRequest.query.filter_by(status='pending').count()
        open_errors_count = ErrorReport.query.filter(ErrorReport.status.in_(['open', 'investigating'])).count()

        # Fetch the complete subject roster
        all_global_subjects = Subject.query.all()
        # Fetch the complete staff roster
        all_staff_members = User.query.all()

        # Initialize the Subject Creation Form for the sidebar
        subject_creation_form = SubjectForm()
        subject_creation_form.teacher_id.choices = [
            (staff.id, staff.username) for staff in all_staff_members
        ]

        # Initialize the Staff Signup Form for the sidebar
        new_teacher_form = TeacherSignupForm()

        # Initialize Admin -> Teacher Message Form
        admin_message_form = AdminMessageForm()
        non_admin_teachers = [s for s in all_staff_members if s.id != current_user.id]
        admin_message_form.recipient_id.choices = [
            (0, _('All Teachers'))
        ] + [(s.id, s.username) for s in non_admin_teachers]

        # Initialize Self-Profile Form for the logged-in admin
        profile_form = TeacherProfileForm(obj=current_user)
        student_count = Student.query.filter_by(is_student=True).count()
        guest_count = Student.query.filter_by(is_student=False).count()
        pending_feedback_count = UserFeedback.query.filter(
            or_(UserFeedback.admin_reply == None, UserFeedback.admin_reply == '')
        ).count()
        try:
            health_alerts = collect_system_health().get('alerts', [])
        except Exception:
            health_alerts = []

        return render_template(
            'admin_dashboard.html',
            subjects=all_global_subjects,
            teachers=all_staff_members,
            subject_form=subject_creation_form,
            teacher_form=new_teacher_form,
            admin_message_form=admin_message_form,
            profile_form=profile_form,
            notifications=notifications,
            total_notifications_count=total_notifications_count,
            unread_comments_count=unread_comments_count,
            pending_requests_count=pending_requests_count,
            open_errors_count=open_errors_count,
            student_count=student_count,
            guest_count=guest_count,
            pending_feedback_count=pending_feedback_count,
            health_alerts=health_alerts,
            admin_notif_types=AdminNotification.NOTIFICATION_TYPES
        )

    # 2. Standard Teacher Context
    ctx = _build_teacher_dashboard_context(current_user, view_as_admin=False)
    return render_template('teacher/dashboard.html', **ctx)


@teacher.route('/teacher/profile/update', methods=['POST'])
@login_required
def update_own_profile():
    """
    SELF-SERVICE PROFILE & PRIVACY UPDATE (TEACHERS & ADMINS)
    """
    form = TeacherProfileForm()
    target_uid = request.form.get('target_user_id', type=int)
    if target_uid and target_uid != current_user.id:
        if not current_user.is_admin:
            abort(403)
        target_user = User.query.get_or_404(target_uid)
        redirect_url = url_for('teacher.view_teacher', teacher_id=target_user.id)
    else:
        target_user = current_user
        redirect_url = url_for('teacher.teacher_dashboard')

    if form.validate_on_submit():
        new_username = form.username.data.strip()

        # Check username uniqueness if modified
        if new_username != target_user.username:
            if User.query.filter_by(username=new_username).first():
                flash(_('Error: The name "%(username)s" is already taken.', username=new_username), 'danger')
                return redirect(redirect_url)

        submitted_email = (form.email.data or '').strip()
        if submitted_email and submitted_email.lower() != (target_user.email or '').lower():
            email_ok, clean_email, email_err = validate_real_email(submitted_email)
            if not email_ok:
                flash(email_err, 'danger')
                return redirect(redirect_url)
            existing_email_owner = User.query.filter_by(email=clean_email).first()
            if existing_email_owner and existing_email_owner.id != target_user.id:
                flash(_('Error: The email address "%(email)s" is already in use.', email=clean_email), 'danger')
                return redirect(redirect_url)
            otp_ok, otp_err = verify_email_otp(clean_email, request.form.get('email_otp'), 'staff_email')
            if not otp_ok:
                flash(otp_err, 'danger')
                return redirect(redirect_url)
            target_user.email = clean_email
            target_user.email_verified = True

        target_user.username = new_username
        target_user.username_kurdish = form.username_kurdish.data.strip() if form.username_kurdish.data else None
        target_user.gender = form.gender.data or None
        target_user.birth_date = form.birth_date.data
        target_user.bio = form.bio.data.strip() if form.bio.data else None

        # Email & Messaging Preferences (guarded so partial POSTs keep defaults)
        if request.form.get('email_prefs_submitted') == '1' or 'accept_student_messages' in request.form:
            target_user.accept_student_messages = bool(form.accept_student_messages.data)
        if request.form.get('email_prefs_submitted') == '1':
            target_user.email_notifications_enabled = bool(form.email_notifications_enabled.data)
            if form.email_digest_mode.data in ('instant', 'daily'):
                target_user.email_digest_mode = form.email_digest_mode.data
            if target_user.is_admin:
                selected_types = [
                    t for t in request.form.getlist('admin_email_notif_types')
                    if t in AdminNotification.NOTIFICATION_TYPES
                ]
                target_user.admin_email_notif_types = ','.join(selected_types)

        # Profile Privacy Flags
        target_user.profile_public = bool(form.profile_public.data)
        target_user.profile_show_name = bool(form.profile_show_name.data)
        target_user.profile_show_bio = bool(form.profile_show_bio.data)
        target_user.profile_show_age = bool(form.profile_show_age.data)
        target_user.profile_show_gender = bool(form.profile_show_gender.data)

        if form.new_password.data:
            target_user.password_hash = bcrypt.generate_password_hash(form.new_password.data).decode('utf-8')

        try:
            db.session.commit()
            flash(_('Your profile has been updated successfully.'), 'success')
        except Exception as e:
            db.session.rollback()
            flash(_('Error updating profile: %(error)s', error=str(e)), 'danger')
    else:
        for field_errors in form.errors.values():
            for err in field_errors:
                flash(str(err), 'danger')

    return redirect(redirect_url)


@teacher.route('/teacher/verify_email', methods=['POST'])
@login_required
def verify_my_email():
    """Confirm a logged-in Teacher or Admin's current email using a 6-digit OTP."""
    target_uid = request.form.get('target_user_id', type=int)
    if target_uid and target_uid != current_user.id:
        if not current_user.is_admin:
            abort(403)
        target_user = User.query.get_or_404(target_uid)
        redirect_url = url_for('teacher.view_teacher', teacher_id=target_user.id)
    else:
        target_user = current_user
        redirect_url = url_for('teacher.teacher_dashboard')

    email_ok, clean_email, email_err = validate_real_email(target_user.email)
    if not email_ok:
        flash(email_err, 'danger')
        return redirect(redirect_url)

    otp_ok, otp_err = verify_email_otp(clean_email, request.form.get('email_otp'), 'staff_email')
    if not otp_ok:
        flash(otp_err, 'danger')
        return redirect(redirect_url)

    try:
        target_user.email_verified = True
        db.session.commit()
        flash(_('Your email address has been verified!'), 'success')
    except Exception as e:
        db.session.rollback()
        flash(_('Error verifying email: %(error)s', error=str(e)), 'danger')

    return redirect(redirect_url)


@teacher.route('/admin/message_teacher', methods=['POST'])
@login_required
def send_teacher_message():
    """
    ADMIN DIRECT MESSAGE TO TEACHERS

    Creates a visually distinct 'admin_message' TeacherNotification for
    either a specific teacher or all non-admin teachers.
    """
    if not current_user.is_admin:
        abort(403)

    all_staff = User.query.all()
    other_staff = [s for s in all_staff if s.id != current_user.id]

    form = AdminMessageForm()
    form.recipient_id.choices = [(0, _('All Teachers'))] + [(s.id, s.username) for s in other_staff]

    if form.validate_on_submit():
        recipient_id = form.recipient_id.data
        msg_title = form.title.data.strip()
        msg_body = form.message.data.strip()

        if recipient_id == 0:
            recipients = [s for s in other_staff if not s.is_admin]
            if not recipients:
                flash(_('No teachers available to message.'), 'warning')
                return redirect(url_for('teacher.teacher_dashboard'))
        else:
            target = User.query.get(recipient_id)
            if not target:
                flash(_('Error: Selected teacher not found.'), 'danger')
                return redirect(url_for('teacher.teacher_dashboard'))
            recipients = [target]

        try:
            for rec in recipients:
                db.session.add(TeacherNotification(
                    teacher_id=rec.id,
                    sender_id=current_user.id,
                    notification_type='admin_message',
                    title=msg_title,
                    message=msg_body
                ))
            db.session.commit()
            if recipient_id == 0:
                flash(_('Announcement sent to %(count)s teacher(s).', count=len(recipients)), 'success')
            else:
                flash(_('Message sent to %(username)s.', username=recipients[0].username), 'success')
        except Exception as e:
            db.session.rollback()
            flash(_('Error sending message: %(error)s', error=str(e)), 'danger')
    else:
        for field_errors in form.errors.values():
            for err in field_errors:
                flash(str(err), 'danger')

    return redirect(url_for('teacher.teacher_dashboard'))


@teacher.route('/teacher/notification/<int:notif_id>/read', methods=['POST'])
@login_required
def mark_teacher_notification_read(notif_id):
    """Marks a teacher notification as read (vanishes from dashboard box; kept in full history)."""
    notif = TeacherNotification.query.get_or_404(notif_id)
    if notif.teacher_id != current_user.id and not current_user.is_admin:
        abort(403)
    try:
        notif.is_read = True
        db.session.commit()
    except Exception:
        db.session.rollback()
    return redirect(request.referrer or url_for('teacher.teacher_dashboard'))


@teacher.route('/teacher/notification/<int:notif_id>/delete', methods=['POST'])
@login_required
def delete_teacher_notification(notif_id):
    """Deletes a teacher notification from their inbox."""
    notif = TeacherNotification.query.get_or_404(notif_id)
    if notif.teacher_id != current_user.id and not current_user.is_admin:
        abort(403)
    try:
        db.session.delete(notif)
        db.session.commit()
        flash(_('Notification dismissed.'), 'info')
    except Exception as e:
        db.session.rollback()
        flash(_('Error dismissing notification: %(error)s', error=str(e)), 'danger')
    return redirect(request.referrer or url_for('teacher.teacher_dashboard'))


@teacher.route('/admin/notification/<int:notif_id>/delete', methods=['POST'])
@login_required
def delete_admin_notification(notif_id):
    """Allows an Admin to dismiss a notification from the Admin panel."""
    if not current_user.is_admin:
        abort(403)
    notif = AdminNotification.query.get_or_404(notif_id)
    try:
        db.session.delete(notif)
        db.session.commit()
        flash(_('Notification dismissed.'), 'info')
    except Exception as e:
        db.session.rollback()
        flash(_('Error dismissing notification: %(error)s', error=str(e)), 'danger')
    return redirect(request.referrer or url_for('teacher.teacher_dashboard'))


@teacher.route('/teacher/toggle_name_visibility', methods=['POST'])
@login_required
def toggle_name_visibility():
    """
    TEACHER NAME VISIBILITY TOGGLE (GLOBAL)
    """
    target_uid = request.form.get('target_user_id', type=int)
    if target_uid and target_uid != current_user.id:
        if not current_user.is_admin:
            abort(403)
        target_user = User.query.get_or_404(target_uid)
    else:
        target_user = current_user

    target_user.show_name_on_subject = not target_user.show_name_on_subject

    try:
        SubjectTeacher.query.filter_by(teacher_id=target_user.id).update(
            {'show_name': target_user.show_name_on_subject}
        )
        db.session.commit()
        status = _('shown') if target_user.show_name_on_subject else _('hidden')
        flash(_('Your name will be %(status)s on all your subject pages.', status=status), 'success')
    except Exception as e:
        db.session.rollback()
        flash(_('Error updating setting: %(error)s', error=str(e)), 'danger')

    return redirect(request.referrer or url_for('teacher.teacher_dashboard'))


@teacher.route('/teacher/toggle_student_messages', methods=['POST'])
@login_required
def toggle_student_messages():
    """Allow a teacher or admin to opt out of (or re-enable) direct student/guest portal messages."""
    target_uid = request.form.get('target_user_id', type=int)
    if target_uid and target_uid != current_user.id:
        if not current_user.is_admin:
            abort(403)
        target_user = User.query.get_or_404(target_uid)
    else:
        target_user = current_user

    target_user.accept_student_messages = not bool(getattr(target_user, 'accept_student_messages', True))
    try:
        db.session.commit()
        status = _('enabled') if target_user.accept_student_messages else _('disabled')
        flash(_('Student & Guest messages are now %(status)s.', status=status), 'success')
    except Exception as e:
        db.session.rollback()
        flash(_('Error updating setting: %(error)s', error=str(e)), 'danger')

    return redirect(request.referrer or url_for('teacher.teacher_dashboard'))


@teacher.route('/subject/<int:subject_id>/toggle_my_name', methods=['POST'])
@login_required
def toggle_subject_name_visibility(subject_id):
    """
    PER-SUBJECT INDIVIDUAL TEACHER NAME VISIBILITY TOGGLE
    """
    target_uid = request.form.get('teacher_id', type=int)
    if target_uid and target_uid != current_user.id:
        if not current_user.is_admin:
            abort(403)
    else:
        target_uid = current_user.id

    assignment = SubjectTeacher.query.filter_by(
        subject_id=subject_id,
        teacher_id=target_uid
    ).first()

    if not assignment:
        abort(403)

    assignment.show_name = not assignment.show_name

    try:
        db.session.commit()
        status = _('shown') if assignment.show_name else _('hidden')
        flash(_('Your name is now %(status)s on "%(subject)s".', status=status, subject=assignment.subject.name), 'success')
    except Exception as e:
        db.session.rollback()
        flash(_('Error updating setting: %(error)s', error=str(e)), 'danger')

    return redirect(request.referrer or url_for('teacher.teacher_dashboard'))


@teacher.route('/subject/<int:subject_id>/toggle_visibility', methods=['POST'])
@login_required
def toggle_visibility(subject_id):
    """
    TOGGLE SUBJECT VISIBILITY

    Allows Teachers and Admins to show/hide a subject on the public homepage.
    Uses a traditional form POST + redirect for maximum reliability.
    """
    subject = Subject.query.get_or_404(subject_id)

    # Permission Check: Must be Admin OR Assigned Teacher (v0.5.0 - Multi-Teacher)
    if not can_edit_subject(subject):
        abort(403)

    try:
        subject.is_public = not subject.is_public
        db.session.commit()
        status = _("visible") if subject.is_public else _("hidden")
        flash(_('Subject "%(name)s" is now %(status)s on the public homepage.', name=subject.name, status=status), 'success')
    except Exception as e:
        db.session.rollback()
        flash(_('Error updating visibility: %(error)s', error=str(e)), 'danger')

    return redirect(url_for('teacher.teacher_dashboard'))


@teacher.route('/admin/add_teacher', methods=['POST'])
@login_required
def add_teacher():
    """
    STAFF REGISTRATION HANDLER

    Security: Admin Only.
    Function: Creates a new Teacher or Administrator account.
    """
    # 1. Permission Gate
    if not current_user.is_admin:
        abort(403)

    form = TeacherSignupForm()

    # 2. Form Processing
    if form.validate_on_submit():
        email_ok, clean_email, email_err = validate_real_email(form.email.data)
        if not email_ok:
            flash(email_err, 'danger')
            return redirect(url_for('teacher.teacher_dashboard'))

        # A. Uniqueness Check (Email)
        existing_email = User.query.filter_by(email=clean_email).first()
        if existing_email:
            flash(_('Error: The email address "%(email)s" is already in use.', email=clean_email), 'danger')
            return redirect(url_for('teacher.teacher_dashboard'))

        # B. Uniqueness Check (Username)
        existing_name = User.query.filter_by(username=form.username.data).first()
        if existing_name:
            flash(_('Error: The name "%(username)s" is already taken.', username=form.username.data), 'danger')
            return redirect(url_for('teacher.teacher_dashboard'))

        raw_staff_otp = (request.form.get('staff_email_otp') or '').strip()
        is_email_confirmed = False
        if raw_staff_otp:
            otp_ok, _otp_err = verify_email_otp(clean_email, raw_staff_otp, 'staff_email')
            is_email_confirmed = bool(otp_ok)

        # C. Security: Hash Password
        password_hash_str = bcrypt.generate_password_hash(form.password.data).decode('utf-8')

        # D. Object Instantiation
        is_admin_user = form.is_admin.data
        new_staff_member = User(
            username=form.username.data,
            username_kurdish=form.username_kurdish.data,
            email=clean_email,
            email_verified=is_email_confirmed,
            password_hash=password_hash_str,
            gender=form.gender.data or None,
            birth_date=form.birth_date.data,
            bio=form.bio.data.strip() if form.bio.data else None,
            is_admin=is_admin_user
        )

        # E. Database Persistence
        try:
            db.session.add(new_staff_member)
            db.session.flush()
            role_label = _("Administrator") if is_admin_user else _("Teacher")
            log_admin_audit(
                'staff_created',
                target_type='user',
                target_id=new_staff_member.id,
                summary=f'Created staff account "{new_staff_member.username}" (admin={is_admin_user})',
            )
            db.session.commit()
            send_templated_email(
                'staff_account_welcome',
                new_staff_member.email,
                context={
                    'name': new_staff_member.username,
                    'email': new_staff_member.email,
                    'role': role_label,
                    'login_url': url_for('auth.login', _external=True),
                }
            )
            flash(_('Success: %(role)s account created for %(username)s.', role=role_label, username=form.username.data), 'success')
        except Exception as db_err:
            db.session.rollback()
            flash(_('Database Error during staff creation: %(error)s', error=str(db_err)), 'danger')

    return redirect(url_for('teacher.teacher_dashboard'))


@teacher.route('/admin/edit/teacher/<int:teacher_id>', methods=['GET', 'POST'])
@login_required
def edit_teacher(teacher_id):
    """
    STAFF MODIFICATION INTERFACE

    Allows changing name, email, permissions, or resetting password.
    """
    if not current_user.is_admin:
        abort(403)

    # Fetch existing data
    target_staff = User.query.get_or_404(teacher_id)
    form = TeacherEditForm(obj=target_staff)

    if form.validate_on_submit():
        # Check uniqueness for modified fields
        if target_staff.username != form.username.data:
            if User.query.filter_by(username=form.username.data).first():
                flash(_('Error: The new username is already taken.'), 'danger')
                return redirect(url_for('teacher.edit_teacher', teacher_id=target_staff.id))

        submitted_email = (form.email.data or '').strip()
        if submitted_email.lower() != (target_staff.email or '').lower():
            email_ok, clean_email, email_err = validate_real_email(submitted_email)
            if not email_ok:
                flash(email_err, 'danger')
                return redirect(url_for('teacher.edit_teacher', teacher_id=target_staff.id))
            existing_email_owner = User.query.filter_by(email=clean_email).first()
            if existing_email_owner and existing_email_owner.id != target_staff.id:
                flash(_('Error: The new email is already in use.'), 'danger')
                return redirect(url_for('teacher.edit_teacher', teacher_id=target_staff.id))
            target_staff.email = clean_email
            raw_staff_otp = (request.form.get('staff_email_otp') or '').strip()
            if raw_staff_otp:
                otp_ok, _otp_err = verify_email_otp(clean_email, raw_staff_otp, 'staff_email')
                target_staff.email_verified = bool(otp_ok)
            else:
                target_staff.email_verified = False

        # Update Visible Info
        target_staff.username = form.username.data
        target_staff.username_kurdish = form.username_kurdish.data
        target_staff.gender = form.gender.data or None
        target_staff.birth_date = form.birth_date.data
        target_staff.bio = form.bio.data.strip() if form.bio.data else None
        target_staff.show_name_on_subject = form.show_name_on_subject.data
        target_staff.accept_student_messages = bool(form.accept_student_messages.data)
        target_staff.profile_public = bool(form.profile_public.data)
        target_staff.profile_show_name = bool(form.profile_show_name.data)
        target_staff.profile_show_bio = bool(form.profile_show_bio.data)
        target_staff.profile_show_age = bool(form.profile_show_age.data)
        target_staff.profile_show_gender = bool(form.profile_show_gender.data)

        # Admin Privileges & Email Preferences
        if target_staff.id == current_user.id:
            target_staff.is_admin = True
        else:
            target_staff.is_admin = form.is_admin.data

        if request.form.get('email_prefs_submitted') == '1':
            target_staff.email_notifications_enabled = bool(form.email_notifications_enabled.data)
            if form.email_digest_mode.data in ('instant', 'daily'):
                target_staff.email_digest_mode = form.email_digest_mode.data

        # Optional Password Reset
        if form.password.data:
            new_pw_hash = bcrypt.generate_password_hash(form.password.data).decode('utf-8')
            target_staff.password_hash = new_pw_hash
            flash(_('Password has been reset.'), 'success')

        log_admin_audit(
            'staff_updated',
            target_type='user',
            target_id=target_staff.id,
            summary=f'Updated staff account "{target_staff.username}" (is_admin={target_staff.is_admin})',
        )
        db.session.commit()
        flash(_('Staff profile updated.'), 'success')
        return redirect(url_for('teacher.teacher_dashboard'))

    return render_template('admin/edit_teacher.html', form=form, teacher=target_staff)


@teacher.route('/admin/delete/teacher/<int:teacher_id>', methods=['POST'])
@login_required
def delete_teacher(teacher_id):
    """
    ROBUST TEACHER REMOVAL (BOTTOM-UP CLEANUP)

    MySQL Constraint Logic:
    We cannot delete a teacher if they own subjects that have exams with answers.
    We delete in this order: Notifications -> Results -> Questions -> Pages -> Subjects -> User.
    """
    if not current_user.is_admin:
        abort(403)

    target_staff = User.query.get_or_404(teacher_id)

    # 1. Logic Check: Cannot delete self
    if target_staff.id == current_user.id:
        flash(_('Security Violation: You cannot delete your own account.'), 'danger')
        return redirect(url_for('teacher.teacher_dashboard'))

    try:
        # 2. Clean up notifications, student ownership/sharing, review links, private exam creators, and comment authorship
        TeacherNotification.query.filter(
            (TeacherNotification.teacher_id == target_staff.id) |
            (TeacherNotification.sender_id == target_staff.id)
        ).delete(synchronize_session=False)
        StudentTeacher.query.filter_by(teacher_id=target_staff.id).delete()
        Student.query.filter_by(created_by_id=target_staff.id).update({'created_by_id': None})
        PrivateExam.query.filter_by(created_by_id=target_staff.id).update({'created_by_id': None})
        TeacherRequest.query.filter_by(reviewed_by_id=target_staff.id).update({'reviewed_by_id': None})
        PageComment.query.filter_by(author_user_id=target_staff.id).update({'author_user_id': None})
        SubjectTeacher.query.filter_by(teacher_id=target_staff.id).delete()
        UserFeedback.query.filter_by(user_id=target_staff.id).update({'user_id': None})
        UserFeedback.query.filter_by(replied_by_id=target_staff.id).update({'replied_by_id': None})
        PortalNotification.query.filter_by(sender_user_id=target_staff.id).update({'sender_user_id': None})
        AdminAuditLog.query.filter_by(actor_user_id=target_staff.id).update({'actor_user_id': None})

        # 3. Iterate through owned Subjects
        subjects_to_clear = Subject.query.filter_by(teacher_id=target_staff.id).all()

        for subj in subjects_to_clear:
            # A. Clean up Notifications referencing this subject
            TeacherNotification.query.filter_by(related_subject_id=subj.id).delete()
            AdminNotification.query.filter_by(related_subject_id=subj.id).delete()

            # B. Clean up Exam Results, Attempt Answers, Weak Topics & Lecture Progress
            er_ids = [er.id for er in ExamResult.query.filter_by(subject_id=subj.id).all()]
            if er_ids:
                ExamAttemptAnswer.query.filter(ExamAttemptAnswer.exam_result_id.in_(er_ids)).delete(synchronize_session=False)
            WeakTopicMastery.query.filter_by(subject_id=subj.id).delete()
            LectureProgress.query.filter_by(subject_id=subj.id).delete()
            ExamResult.query.filter_by(subject_id=subj.id).delete()

            # C. Clean up Public & Private Questions (before Pages due to page_id FK)
            _qids = [q.id for q in Question.query.filter_by(subject_id=subj.id).all()]
            if _qids:
                AdminNotification.query.filter(AdminNotification.related_question_id.in_(_qids)).update({'related_question_id': None}, synchronize_session=False)
            Question.query.filter_by(subject_id=subj.id).delete()
            pe_ids = [pe.id for pe in PrivateExam.query.filter_by(subject_id=subj.id).all()]
            pq_ids = [pq.id for pq in PrivateQuestion.query.filter_by(subject_id=subj.id).all()]
            if pe_ids:
                PrivateExamStudent.query.filter(PrivateExamStudent.private_exam_id.in_(pe_ids)).delete(synchronize_session=False)
                PrivateExamQuestion.query.filter(PrivateExamQuestion.private_exam_id.in_(pe_ids)).delete(synchronize_session=False)
            if pq_ids:
                PrivateExamQuestion.query.filter(PrivateExamQuestion.private_question_id.in_(pq_ids)).delete(synchronize_session=False)
            PrivateQuestion.query.filter_by(subject_id=subj.id).delete()
            PrivateExam.query.filter_by(subject_id=subj.id).delete()

            # D. Clean up Comments (replies first), Resources & Pages
            pages_found = Page.query.filter_by(subject_id=subj.id).all()
            for p in pages_found:
                PageComment.query.filter(PageComment.page_id == p.id, PageComment.parent_id.isnot(None)).delete(synchronize_session=False)
                PageComment.query.filter_by(page_id=p.id).delete()
                Resource.query.filter_by(page_id=p.id).delete()
                db.session.delete(p)

            # E. Clean up remaining SubjectTeacher links
            SubjectTeacher.query.filter_by(subject_id=subj.id).delete()

            # F. Delete the Subject itself
            db.session.delete(subj)

        # 4. Final Step: Remove the Staff Member
        t_uname = target_staff.username
        t_id = target_staff.id
        db.session.delete(target_staff)
        log_admin_audit(
            'staff_deleted',
            target_type='user',
            target_id=t_id,
            summary=f'Deleted staff account "{t_uname}" and purged owned courses',
        )
        db.session.commit()
        flash(_('Account for %(username)s and all associated course data have been purged.', username=t_uname), 'success')

    except Exception as cleanup_err:
        db.session.rollback()
        flash(_('Integrity Error during deletion: %(error)s', error=str(cleanup_err)), 'danger')

    return redirect(url_for('teacher.teacher_dashboard'))


@teacher.route('/admin/subject/<int:subject_id>/teachers', methods=['POST'])
@login_required
def manage_subject_teachers(subject_id):
    """
    MULTI-TEACHER SUBJECT ASSIGNMENT (ADMIN ONLY)

    Assigns one or more teachers to a subject. Removes any teacher who is no
    longer selected so former teachers never appear on the subject page, and
    preserves each continuing teacher's individual show_name setting.
    """
    if not current_user.is_admin:
        abort(403)

    subject = Subject.query.get_or_404(subject_id)
    raw_ids = request.form.getlist('teacher_ids')
    selected_ids = []
    for raw in raw_ids:
        try:
            tid = int(raw)
            if tid not in selected_ids:
                selected_ids.append(tid)
        except ValueError:
            continue

    if not selected_ids:
        flash(_('Error: At least one teacher must be assigned to a subject.'), 'danger')
        return redirect(url_for('teacher.teacher_dashboard'))

    valid_teachers = User.query.filter(User.id.in_(selected_ids)).all()
    valid_map = {t.id: t for t in valid_teachers}
    valid_ids = [tid for tid in selected_ids if tid in valid_map]

    if not valid_ids:
        flash(_('Error: No valid teachers selected.'), 'danger')
        return redirect(url_for('teacher.teacher_dashboard'))

    try:
        # Remove any teachers no longer assigned to this subject
        existing_assignments = SubjectTeacher.query.filter_by(subject_id=subject.id).all()
        existing_by_tid = {a.teacher_id: a for a in existing_assignments}

        for tid, assignment in existing_by_tid.items():
            if tid not in valid_map:
                db.session.delete(assignment)

        # Ensure primary teacher_id is in the new set
        if subject.teacher_id not in valid_map:
            subject.teacher_id = valid_ids[0]

        # Add newly assigned teachers and sync is_primary
        for tid in valid_ids:
            is_prim = (tid == subject.teacher_id)
            if tid in existing_by_tid:
                existing_by_tid[tid].is_primary = is_prim
            else:
                teacher_obj = valid_map[tid]
                db.session.add(SubjectTeacher(
                    subject_id=subject.id,
                    teacher_id=tid,
                    is_primary=is_prim,
                    show_name=bool(teacher_obj.show_name_on_subject)
                ))

        db.session.commit()
        flash(_('Assigned teachers for "%(subject)s" updated successfully.', subject=subject.name), 'success')
    except Exception as e:
        db.session.rollback()
        flash(_('Error updating subject teachers: %(error)s', error=str(e)), 'danger')

    return redirect(url_for('teacher.teacher_dashboard'))


@teacher.route('/admin/transfer/subject/<int:subject_id>', methods=['POST'])
@login_required
def transfer_subject(subject_id):
    """
    TRANSFER SUBJECT TO ANOTHER TEACHER

    Replaces the previous primary teacher with the new teacher and removes
    the old teacher's SubjectTeacher assignment so former teachers no longer
    appear on the subject page.
    """
    if not current_user.is_admin:
        abort(403)

    subject = Subject.query.get_or_404(subject_id)
    new_teacher_id = request.form.get('new_teacher_id', type=int)

    if not new_teacher_id:
        flash(_('Error: Please select a new teacher.'), 'danger')
        return redirect(url_for('teacher.teacher_dashboard'))

    new_teacher = User.query.get(new_teacher_id)
    if not new_teacher:
        flash(_('Error: Selected teacher not found.'), 'danger')
        return redirect(url_for('teacher.teacher_dashboard'))

    old_teacher_id = subject.teacher_id
    old_teacher_name = subject.teacher.username if subject.teacher else ''
    subject.teacher_id = new_teacher_id

    # Remove old primary teacher's assignment so former teachers don't linger
    if old_teacher_id != new_teacher_id:
        SubjectTeacher.query.filter_by(subject_id=subject.id, teacher_id=old_teacher_id).delete()

    SubjectTeacher.query.filter_by(subject_id=subject.id, is_primary=True).update({'is_primary': False})
    existing_assignment = SubjectTeacher.query.filter_by(subject_id=subject.id, teacher_id=new_teacher_id).first()
    if existing_assignment:
        existing_assignment.is_primary = True
    else:
        db.session.add(SubjectTeacher(
            subject_id=subject.id,
            teacher_id=new_teacher_id,
            is_primary=True,
            show_name=bool(new_teacher.show_name_on_subject)
        ))

    try:
        log_admin_audit(
            'subject_transferred',
            target_type='subject',
            target_id=subject.id,
            summary=f'Transferred subject "{subject.name}" from {old_teacher_name} to {new_teacher.username}',
        )
        db.session.commit()
        flash(_('Subject "%(subject)s" transferred from %(old)s to %(new)s.', 
               subject=subject.name, old=old_teacher_name, new=new_teacher.username), 'success')
    except Exception as e:
        db.session.rollback()
        flash(_('Error transferring subject: %(error)s', error=str(e)), 'danger')

    return redirect(url_for('teacher.teacher_dashboard'))


@teacher.route('/admin/view_teacher/<int:teacher_id>')
@login_required
def view_teacher(teacher_id):
    """
    FULL ADMIN INSPECTOR VIEW OF A TEACHER'S DASHBOARD

    Renders the exact same dashboard context seen by `teacher_record` so
    Admins can inspect everything (notifications, profile, stats, students, subjects).
    """
    if not current_user.is_admin:
        abort(403)

    teacher_record = User.query.get_or_404(teacher_id)
    ctx = _build_teacher_dashboard_context(teacher_record, view_as_admin=True)
    return render_template('teacher/dashboard.html', **ctx)


# ==============================================================================
# TEACHER -> ADMIN MESSAGING & TEACHER NOTIFICATIONS PAGE (v0.9.0)
# ==============================================================================

@teacher.route('/teacher/message_admin', methods=['POST'])
@login_required
def send_admin_message():
    """Allows any logged-in Teacher to send a visually distinct message to Admins."""
    form = TeacherToAdminMessageForm()
    if form.validate_on_submit():
        notif = AdminNotification(
            notification_type='teacher_message',
            title=form.title.data.strip(),
            message=form.message.data.strip(),
            actor_type='teacher',
            actor_id=current_user.id,
            actor_name=current_user.username
        )
        try:
            db.session.add(notif)
            db.session.commit()
            from app.email_service import mirror_admin_notification_emails
            mirror_admin_notification_emails(notif, action_url=url_for('admin.admin_notifications_page', _external=True))
            flash(_('Your message has been sent to the administrators.'), 'success')
        except Exception as e:
            db.session.rollback()
            flash(_('Error sending message: %(error)s', error=str(e)), 'danger')
    else:
        for errs in form.errors.values():
            for err in errs:
                flash(str(err), 'danger')
    return redirect(url_for('teacher.teacher_dashboard'))


@teacher.route('/teacher/notifications')
@login_required
def teacher_notifications_page():
    """Dedicated full-page notifications view (all read & unread until deleted)."""
    req_tid = request.args.get('teacher_id', type=int)
    if req_tid and current_user.is_admin:
        target_teacher = User.query.get_or_404(req_tid)
    else:
        target_teacher = current_user

    notifs = TeacherNotification.query.filter_by(
        teacher_id=target_teacher.id
    ).order_by(
        TeacherNotification.is_read.asc(),
        TeacherNotification.created_at.desc()
    ).all()
    return render_template(
        'teacher/notifications.html',
        notifications=notifs,
        inspected_teacher=target_teacher if target_teacher.id != current_user.id else None
    )


@teacher.route('/teacher/notifications/mark_all_read', methods=['POST'])
@login_required
def mark_all_teacher_notifications_read():
    target_uid = request.form.get('teacher_id', type=int)
    if target_uid and target_uid != current_user.id:
        if not current_user.is_admin:
            abort(403)
    else:
        target_uid = current_user.id

    try:
        TeacherNotification.query.filter_by(teacher_id=target_uid, is_read=False).update({'is_read': True})
        db.session.commit()
        flash(_('All notifications marked as read.'), 'success')
    except Exception:
        db.session.rollback()
    return redirect(request.referrer or url_for('teacher.teacher_notifications_page'))


# ==============================================================================
# HIDDEN / STUDENT-CODE-ONLY EXAM & QUIZ TOGGLES (v0.9.0)
# ==============================================================================

@teacher.route('/subject/<int:subject_id>/toggle_exam_restriction', methods=['POST'])
@login_required
def toggle_subject_exam_restriction(subject_id):
    subj = Subject.query.get_or_404(subject_id)
    if not can_edit_subject(subj):
        abort(403)
    try:
        subj.exam_student_only = not bool(subj.exam_student_only)
        db.session.commit()
        msg = _('Final exam is now hidden and restricted to Student Codes.') if subj.exam_student_only else _('Final exam is now public.')
        flash(msg, 'success')
    except Exception as e:
        db.session.rollback()
        flash(_('Error updating restriction: %(error)s', error=str(e)), 'danger')
    return redirect(request.referrer or url_for('public.subject_detail', slug=subj.slug))


@teacher.route('/page/<int:page_id>/toggle_quiz_restriction', methods=['POST'])
@login_required
def toggle_page_quiz_restriction(page_id):
    page = Page.query.get_or_404(page_id)
    if not can_edit_subject(page.subject):
        abort(403)
    try:
        page.quiz_student_only = not bool(page.quiz_student_only)
        db.session.commit()
        msg = _('Lecture quiz is now hidden and restricted to Student Codes.') if page.quiz_student_only else _('Lecture quiz is now public.')
        flash(msg, 'success')
    except Exception as e:
        db.session.rollback()
        flash(_('Error updating restriction: %(error)s', error=str(e)), 'danger')
    return redirect(request.referrer or url_for('public.subject_detail', slug=page.subject.slug))


# ==============================================================================
# STUDENT RECORD MANAGEMENT & ADMIN CROSS-TEACHER SHARING (v0.9.0)
# ==============================================================================

def _notify_guest_promoted(student_obj, teacher_users, actor_user):
    """Send portal + email notice when a Guest is promoted to Student (keeping 8-char code)."""
    acc_lang = student_obj.preferred_lang if student_obj.preferred_lang in ('en', 'ku') else 'en'
    teacher_names = ', '.join([t.display_name(acc_lang) for t in teacher_users]) or actor_user.display_name(acc_lang)
    dispatch_portal_notification(
        recipient_type='student',
        account_obj=student_obj,
        notification_type='guest_promoted',
        title=_('Your Account Has Been Upgraded to Student'),
        message=_(
            'Teacher %(teacher)s upgraded your account to Student while keeping your 8-character code %(code)s.',
            teacher=teacher_names, code=student_obj.student_code
        ),
        sender_user_id=actor_user.id,
        related_url=url_for('portal.my_account'),
        email_template_key='guest_promoted_to_student' if student_obj.email else None,
        email_context={
            'name': student_obj.display_name(acc_lang),
            'teacher_name': teacher_names,
            'code': student_obj.student_code,
            'portal_url': url_for('portal.portal_access', tab='signin', email=student_obj.email or '', _external=True),
        },
        force_email=True,
    )
    from app.automation_engine import emit_event
    emit_event('guest_promoted', {
        'student_name': student_obj.display_name('en'),
        'actor_name': student_obj.display_name('en'),
        'actor_type': 'student',
        'actor_id': student_obj.id,
        'actor_email': student_obj.email,
        'student_code': student_obj.student_code,
        'teacher_names': teacher_names,
    })


def _notify_student_new_teachers(student_obj, added_teachers, actor_user):
    """Notify an existing Student when added to a new teacher (email respects notification pref)."""
    if not added_teachers:
        return
    acc_lang = student_obj.preferred_lang if student_obj.preferred_lang in ('en', 'ku') else 'en'
    teacher_names = ', '.join([t.display_name(acc_lang) for t in added_teachers])
    dispatch_portal_notification(
        recipient_type='student',
        account_obj=student_obj,
        notification_type='teacher_assigned',
        title=_('New Teacher Assigned: %(teachers)s', teachers=teacher_names),
        message=_(
            'You have been added to %(teachers)s\'s student roster using your existing code %(code)s.',
            teachers=teacher_names, code=student_obj.student_code
        ),
        sender_user_id=actor_user.id,
        related_url=url_for('portal.my_account'),
        email_template_key='student_new_teacher_assigned' if student_obj.email else None,
        email_context={
            'name': student_obj.display_name(acc_lang),
            'teacher_name': teacher_names,
            'code': student_obj.student_code,
            'portal_url': url_for('portal.portal_access', tab='signin', email=student_obj.email or '', _external=True),
        },
        force_email=False,
    )
    from app.automation_engine import emit_event
    emit_event('student_teacher_assigned', {
        'student_name': student_obj.display_name('en'),
        'actor_name': student_obj.display_name('en'),
        'actor_type': 'student',
        'actor_id': student_obj.id,
        'actor_email': student_obj.email,
        'student_code': student_obj.student_code,
        'teacher_names': teacher_names,
    })


def _attach_account_to_teachers(account_obj, target_teachers, dept_en='', dept_ku='', bio_en=None, bio_ku=None):
    """Shared logic: attach an existing Student or promote a Guest to Student for target_teachers."""
    was_guest = not bool(account_obj.is_student)
    account_obj.is_student = True
    if dept_en and not (account_obj.department_en or '').strip():
        account_obj.department_en = dept_en
    if dept_ku and not (account_obj.department_ku or '').strip():
        account_obj.department_ku = dept_ku
    if bio_en and not (account_obj.bio_en or '').strip():
        account_obj.bio_en = bio_en
    if bio_ku and not (account_obj.bio_ku or '').strip():
        account_obj.bio_ku = bio_ku

    added_teachers = []
    for t_obj in target_teachers:
        if t_obj and not StudentTeacher.query.filter_by(student_id=account_obj.id, teacher_id=t_obj.id).first():
            db.session.add(StudentTeacher(student_id=account_obj.id, teacher_id=t_obj.id))
            added_teachers.append(t_obj)

    db.session.commit()

    if was_guest:
        _notify_guest_promoted(account_obj, target_teachers, current_user)
    elif added_teachers:
        _notify_student_new_teachers(account_obj, added_teachers, current_user)

    return was_guest, added_teachers


@teacher.route('/staff/students', methods=['GET', 'POST'])
@login_required
def manage_students():
    """
    Create, search, attach, promote, and manage unified code-based Students & Guests.
    - Teachers see only students linked to them in StudentTeacher and can search/attach
      existing Students or Guests by email/name without duplicating accounts.
    - Admins see all accounts, can filter by role, create either Student or Guest, and share across teachers.
    """
    form = StudentManageForm()
    all_teachers = User.query.order_by(User.username.asc()).all()

    if form.validate_on_submit():
        email_ok, clean_email, email_err = validate_real_email(form.email.data)
        if not email_ok:
            flash(email_err, 'danger')
            return redirect(url_for('teacher.manage_students'))

        account_role = (request.form.get('account_role') or request.form.get('account_type') or 'student').strip().lower()
        if not current_user.is_admin:
            account_role = 'student'
        make_is_student = (account_role != 'guest')

        dept_en = (form.department_en.data or '').strip()[:100]
        dept_ku = (form.department_ku.data or '').strip()[:100]
        bio_en = (form.bio_en.data or '').strip()[:1000] or None
        bio_ku = (form.bio_ku.data or '').strip()[:1000] or None

        existing = find_account_by_email(clean_email)
        if existing:
            target_tids = []
            if current_user.is_admin:
                for r in request.form.getlist('teacher_ids'):
                    try:
                        tid = int(r)
                        if tid not in target_tids:
                            target_tids.append(tid)
                    except ValueError:
                        continue
            if not target_tids:
                target_tids = [current_user.id]
            target_teachers = User.query.filter(User.id.in_(target_tids)).all() if target_tids else []

            try:
                was_guest, added_teachers = _attach_account_to_teachers(
                    existing, target_teachers,
                    dept_en=dept_en, dept_ku=dept_ku, bio_en=bio_en, bio_ku=bio_ku,
                )
                if was_guest:
                    flash(
                        _('Promoted existing Guest "%(name)s" to Student (code preserved: %(code)s) and notified by email.',
                          name=existing.name_en, code=existing.student_code),
                        'success'
                    )
                elif added_teachers:
                    flash(
                        _('Existing Student "%(name)s" added to selected teacher roster (code: %(code)s).',
                          name=existing.name_en, code=existing.student_code),
                        'success'
                    )
                else:
                    flash(
                        _('Account "%(name)s" (%(code)s) is already linked to the selected teacher(s).',
                          name=existing.name_en, code=existing.student_code),
                        'info'
                    )
                return redirect(url_for('teacher.manage_students'))
            except Exception as e:
                db.session.rollback()
                flash(_('Error linking existing account: %(error)s', error=str(e)), 'danger')
                return redirect(url_for('teacher.manage_students'))

        if make_is_student and (not dept_en or not dept_ku):
            flash(_('Both English and Kurdish departments are required for Students.'), 'danger')
            return redirect(url_for('teacher.manage_students'))

        code = generate_student_code(8)
        matching_guest = GuestAccount.query.filter_by(email=clean_email).first()
        new_student = Student(
            name_en=form.name_en.data.strip(),
            name_ku=form.name_ku.data.strip(),
            email=clean_email,
            email_verified=True,
            email_notifications_enabled=True,
            is_student=make_is_student,
            portal_code=None,
            birth_date=form.birth_date.data,
            gender=form.gender.data,
            department_en=dept_en,
            department_ku=dept_ku,
            bio_en=bio_en,
            bio_ku=bio_ku,
            student_code=code,
            linked_guest_account_id=matching_guest.id if matching_guest else None,
            created_by_id=current_user.id
        )
        try:
            db.session.add(new_student)
            db.session.flush()

            if make_is_student:
                if current_user.is_admin:
                    raw_tids = request.form.getlist('teacher_ids')
                    tids = []
                    for r in raw_tids:
                        try:
                            tid = int(r)
                            if tid not in tids:
                                tids.append(tid)
                        except ValueError:
                            continue
                    if not tids:
                        tids = [current_user.id]
                    for tid in tids:
                        db.session.add(StudentTeacher(student_id=new_student.id, teacher_id=tid))
                else:
                    db.session.add(StudentTeacher(student_id=new_student.id, teacher_id=current_user.id))

            db.session.commit()
            if make_is_student:
                send_templated_email(
                    'student_account_welcome',
                    clean_email,
                    context={
                        'name_en': new_student.name_en,
                        'name_ku': new_student.name_ku,
                        'email': clean_email,
                        'student_code': code,
                        'department_en': new_student.department_en or '-',
                        'portal_url': url_for('portal.portal_access', tab='signin', email=clean_email, _external=True),
                    },
                    category='essential',
                )
                flash(_('Student "%(name)s" created with 8-char code %(code)s.', name=new_student.name_en, code=code), 'success')
                from app.automation_engine import emit_event
                emit_event('student_created', {
                    'name_en': new_student.name_en,
                    'name_ku': new_student.name_ku,
                    'actor_type': 'student',
                    'actor_id': new_student.id,
                    'actor_name': new_student.name_en,
                    'email': clean_email,
                    'actor_email': clean_email,
                    'department_en': new_student.department_en,
                    'department_ku': new_student.department_ku,
                    'student_code': code,
                    'creator_name': current_user.username,
                })
            else:
                send_templated_email(
                    'guest_unified_code',
                    clean_email,
                    context={
                        'name': new_student.display_name('en'),
                        'code': code,
                        'email': clean_email,
                        'portal_url': url_for('portal.portal_access', tab='signin', email=clean_email, _external=True),
                    },
                    category='essential',
                )
                flash(_('Guest "%(name)s" created with 8-char code %(code)s.', name=new_student.name_en, code=code), 'success')
                from app.automation_engine import emit_event
                emit_event('guest_registered', {
                    'name': new_student.name_en,
                    'actor_type': 'guest',
                    'actor_id': new_student.id,
                    'actor_name': new_student.name_en,
                    'email': clean_email,
                    'actor_email': clean_email,
                    'guest_code': code,
                    'source': 'admin_created',
                })
            return redirect(url_for('teacher.manage_students'))
        except Exception as e:
            db.session.rollback()
            flash(_('Error creating account: %(error)s', error=str(e)), 'danger')
    elif request.method == 'POST':
        for errs in form.errors.values():
            for err in errs:
                flash(str(err), 'danger')

    q_str = (request.args.get('q') or '').strip()
    filter_tid = request.args.get('teacher_id', type=int)
    role_filter = (request.args.get('role') or 'students').strip().lower()
    if role_filter not in ('students', 'guests', 'all'):
        role_filter = 'students'
    inspected_teacher = None
    if current_user.is_admin:
        if filter_tid:
            inspected_teacher = User.query.get_or_404(filter_tid)
            query = Student.query.join(StudentTeacher).filter(StudentTeacher.teacher_id == inspected_teacher.id)
        else:
            query = Student.query
            if role_filter == 'students':
                query = query.filter_by(is_student=True)
            elif role_filter == 'guests':
                query = query.filter_by(is_student=False)
    else:
        role_filter = 'students'
        query = Student.query.join(StudentTeacher).filter(
            StudentTeacher.teacher_id == current_user.id,
            Student.is_student == True,
        )

    if q_str:
        query = query.filter(or_(
            Student.name_en.ilike(f'%{q_str}%'),
            Student.name_ku.ilike(f'%{q_str}%'),
            Student.email.ilike(f'%{q_str}%'),
            Student.student_code.ilike(f'%{q_str}%'),
            Student.department_en.ilike(f'%{q_str}%'),
            Student.department_ku.ilike(f'%{q_str}%'),
        ))

    students_list = query.order_by(Student.created_at.desc()).all()
    return render_template(
        'teacher/students.html',
        form=form,
        students=students_list,
        all_teachers=all_teachers,
        search_query=q_str,
        role_filter=role_filter,
        inspected_teacher=inspected_teacher
    )


@teacher.route('/staff/students/lookup')
@login_required
def lookup_accounts():
    """AJAX search across all Students and Guests by email, bilingual name, or 8-char code."""
    q_str = (request.args.get('q') or '').strip()
    if len(q_str) < 2:
        return jsonify({'results': []})

    matches = (
        Student.query
        .filter(or_(
            Student.email.ilike(f'%{q_str}%'),
            Student.name_en.ilike(f'%{q_str}%'),
            Student.name_ku.ilike(f'%{q_str}%'),
            Student.student_code.ilike(f'%{q_str}%'),
        ))
        .order_by(Student.is_student.desc(), Student.name_en.asc())
        .limit(15)
        .all()
    )
    my_assigned_ids = {
        lk.student_id for lk in StudentTeacher.query.filter_by(teacher_id=current_user.id).all()
    }
    return jsonify({
        'results': [
            {
                'id': acc.id,
                'name_en': acc.name_en,
                'name_ku': acc.name_ku,
                'email': acc.email or '',
                'code': (acc.student_code if (current_user.is_admin or acc.id in my_assigned_ids) else ''),
                'role': 'student' if acc.is_student else 'guest',
                'department_en': acc.department_en or '',
                'department_ku': acc.department_ku or '',
                'already_assigned': (acc.id in my_assigned_ids),
            }
            for acc in matches
        ]
    })


@teacher.route('/staff/students/attach', methods=['POST'])
@login_required
def attach_existing_student():
    """Attach an existing Student to teacher(s) or promote a Guest to Student with email alert."""
    account_id = request.form.get('account_id', type=int)
    if not account_id:
        flash(_('Select a valid account to add.'), 'danger')
        return redirect(url_for('teacher.manage_students'))

    acc = Student.query.get_or_404(account_id)
    dept_en = (request.form.get('department_en') or '').strip()[:100]
    dept_ku = (request.form.get('department_ku') or '').strip()[:100]

    target_tids = []
    if current_user.is_admin:
        for raw_tid in request.form.getlist('teacher_ids'):
            try:
                tid = int(raw_tid)
                if tid not in target_tids:
                    target_tids.append(tid)
            except ValueError:
                continue
    if not target_tids:
        target_tids = [current_user.id]
    target_teachers = User.query.filter(User.id.in_(target_tids)).all() if target_tids else []

    try:
        was_guest, added_teachers = _attach_account_to_teachers(
            acc, target_teachers, dept_en=dept_en, dept_ku=dept_ku
        )
        if was_guest:
            flash(
                _('Promoted Guest "%(name)s" to Student (code preserved: %(code)s) and notified them.',
                  name=acc.name_en, code=acc.student_code),
                'success'
            )
        elif added_teachers:
            flash(
                _('Added Student "%(name)s" to teacher roster and sent notification email (if enabled).',
                  name=acc.name_en),
                'success'
            )
        else:
            flash(_('"%s" is already linked to the selected teacher(s).' % acc.name_en), 'info')
    except Exception as e:
        db.session.rollback()
        flash(_('Error attaching account: %(error)s', error=str(e)), 'danger')

    return redirect(request.referrer or url_for('teacher.manage_students'))


@teacher.route('/staff/students/<int:student_id>/edit', methods=['GET', 'POST'])
@login_required
def edit_student(student_id):
    student = Student.query.get_or_404(student_id)
    if not current_user.is_admin:
        has_link = StudentTeacher.query.filter_by(student_id=student.id, teacher_id=current_user.id).first()
        if not has_link:
            abort(403)

    form = StudentManageForm(obj=student)
    if form.validate_on_submit():
        email_ok, clean_email, email_err = validate_real_email(form.email.data)
        if not email_ok:
            flash(email_err, 'danger')
            return render_template('teacher/edit_student.html', form=form, student=student)
        dup_student = find_account_by_email(clean_email)
        if dup_student and dup_student.id != student.id:
            flash(_('An account with email "%(email)s" already exists.', email=clean_email), 'danger')
            return render_template('teacher/edit_student.html', form=form, student=student)

        student.name_en = form.name_en.data.strip()
        student.name_ku = form.name_ku.data.strip()
        student.email = clean_email
        if not student.linked_guest_account_id:
            matching_guest = GuestAccount.query.filter_by(email=clean_email).first()
            if matching_guest:
                student.linked_guest_account_id = matching_guest.id
        student.birth_date = form.birth_date.data
        student.gender = form.gender.data
        student.department_en = (form.department_en.data or '').strip()[:100]
        student.department_ku = (form.department_ku.data or '').strip()[:100]
        student.bio_en = (form.bio_en.data or '').strip()[:1000] or None
        student.bio_ku = (form.bio_ku.data or '').strip()[:1000] or None
        try:
            db.session.commit()
            flash(_('Account information updated.'), 'success')
            return redirect(url_for('teacher.manage_students'))
        except Exception as e:
            db.session.rollback()
            flash(_('Error updating account: %(error)s', error=str(e)), 'danger')

    return render_template('teacher/edit_student.html', form=form, student=student)


@teacher.route('/staff/students/<int:student_id>/regenerate_code', methods=['POST'])
@login_required
def regenerate_student_code(student_id):
    student = Student.query.get_or_404(student_id)
    if not current_user.is_admin:
        has_link = StudentTeacher.query.filter_by(student_id=student.id, teacher_id=current_user.id).first()
        if not has_link:
            abort(403)

    student.student_code = generate_student_code(8)
    try:
        log_admin_audit(
            'student_code_regenerated',
            target_type='student',
            target_id=student.id,
            summary=f'Regenerated access code for "{student.name_en}" ({student.email or ""})',
        )
        db.session.commit()
        s_lang = student.preferred_lang if student.preferred_lang in ('en', 'ku') else 'en'
        if student.email:
            dispatch_portal_notification(
                recipient_type=student.account_role,
                account_obj=student,
                notification_type='code_regenerated',
                title=_('New 8-Character Access Code Issued'),
                message=_('Your new 8-character code is: %(code)s', code=student.student_code),
                sender_user_id=current_user.id,
                related_url=url_for('portal.my_account'),
                email_template_key='student_code_regenerated',
                email_context={
                    'name': student.display_name(s_lang),
                    'code': student.student_code,
                    'portal_url': url_for('portal.portal_access', tab='signin', email=student.email, _external=True),
                },
                force_email=True,
            )
        flash(_('New 8-character code generated: %(code)s', code=student.student_code), 'success')
    except Exception as e:
        db.session.rollback()
        flash(_('Error regenerating code: %(error)s', error=str(e)), 'danger')
    return redirect(url_for('teacher.manage_students'))


@teacher.route('/staff/students/<int:student_id>/delete', methods=['POST'])
@login_required
def delete_student(student_id):
    student = Student.query.get_or_404(student_id)
    if not current_user.is_admin:
        has_link = StudentTeacher.query.filter_by(student_id=student.id, teacher_id=current_user.id).first()
        if not has_link:
            abort(403)

    def _purge_student_record(s):
        PortalNotification.query.filter_by(student_record_id=s.id).delete(synchronize_session=False)
        PrivateExamStudent.query.filter_by(student_id=s.id).delete(synchronize_session=False)
        StudentTeacher.query.filter_by(student_id=s.id).delete(synchronize_session=False)
        WeakTopicMastery.query.filter_by(student_record_id=s.id).delete(synchronize_session=False)
        LectureProgress.query.filter_by(student_record_id=s.id).delete(synchronize_session=False)
        ExamResult.query.filter_by(student_record_id=s.id).update({'student_record_id': None}, synchronize_session=False)
        PageComment.query.filter_by(student_record_id=s.id).update({'student_record_id': None}, synchronize_session=False)
        UserFeedback.query.filter_by(student_record_id=s.id).update({'student_record_id': None}, synchronize_session=False)
        PortalAccessToken.query.filter_by(account_id=s.id).delete(synchronize_session=False)
        db.session.delete(s)

    try:
        if current_user.is_admin:
            _purge_student_record(student)
            log_admin_audit(
                'student_deleted',
                target_type='student',
                target_id=student_id,
                summary=f'Permanently deleted student/guest account "{student.name_en}"',
            )
            flash(_('Account deleted permanently.'), 'success')
        else:
            StudentTeacher.query.filter_by(student_id=student.id, teacher_id=current_user.id).delete()
            remaining = StudentTeacher.query.filter_by(student_id=student.id).count()
            if remaining == 0 and student.created_by_id == current_user.id:
                _purge_student_record(student)
            log_admin_audit(
                'student_removed_from_roster',
                target_type='student',
                target_id=student_id,
                summary=f'Removed student "{student.name_en}" from roster',
            )
            flash(_('Student removed from your roster.'), 'success')
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        flash(_('Error deleting student: %(error)s', error=str(e)), 'danger')

    return redirect(url_for('teacher.manage_students'))


@teacher.route('/admin/students/<int:student_id>/teachers', methods=['POST'])
@login_required
def assign_student_teachers(student_id):
    """Admin-only: Assign/share an existing student across one or more teachers (notifies student)."""
    if not current_user.is_admin:
        abort(403)

    student = Student.query.get_or_404(student_id)
    raw_tids = request.form.getlist('teacher_ids')
    selected_tids = set()
    for r in raw_tids:
        try:
            selected_tids.add(int(r))
        except ValueError:
            continue

    if not selected_tids:
        flash(_('Please select at least one teacher.'), 'danger')
        return redirect(url_for('teacher.manage_students'))

    try:
        existing_links = StudentTeacher.query.filter_by(student_id=student.id).all()
        existing_tids = {link.teacher_id for link in existing_links}
        for link in existing_links:
            if link.teacher_id not in selected_tids:
                db.session.delete(link)
        added_teachers = []
        for tid in selected_tids:
            if tid not in existing_tids:
                t_obj = User.query.get(tid)
                if t_obj:
                    db.session.add(StudentTeacher(student_id=student.id, teacher_id=tid))
                    added_teachers.append(t_obj)
        student.is_student = True
        db.session.commit()
        if added_teachers:
            _notify_student_new_teachers(student, added_teachers, current_user)
        flash(_('Teacher assignments updated for "%(name)s".', name=student.name_en), 'success')
    except Exception as e:
        db.session.rollback()
        flash(_('Error updating student teachers: %(error)s', error=str(e)), 'danger')

    return redirect(url_for('teacher.manage_students'))


@teacher.route('/admin/students/bulk_share', methods=['POST'])
@login_required
def bulk_share_students():
    """Admin-only: Share all selected students with a target teacher (notifies students)."""
    if not current_user.is_admin:
        abort(403)

    target_tid = request.form.get('target_teacher_id', type=int)
    raw_sids = request.form.getlist('student_ids')
    if not target_tid or not raw_sids:
        flash(_('Select at least one student and a target teacher.'), 'warning')
        return redirect(url_for('teacher.manage_students'))

    target_teacher = User.query.get_or_404(target_tid)
    added_students = []
    try:
        _sids = []
        for raw_sid in raw_sids:
            try:
                _sids.append(int(raw_sid))
            except ValueError:
                continue
        _stu_map = {st.id: st for st in Student.query.filter(Student.id.in_(_sids)).all()} if _sids else {}
        _linked = {lk.student_id for lk in StudentTeacher.query.filter(
            StudentTeacher.teacher_id == target_teacher.id, StudentTeacher.student_id.in_(_sids)).all()} if _sids else set()
        for sid in dict.fromkeys(_sids):
            stu = _stu_map.get(sid)
            if stu and sid not in _linked:
                stu.is_student = True
                db.session.add(StudentTeacher(student_id=sid, teacher_id=target_teacher.id))
                added_students.append(stu)
        log_admin_audit(
            'students_bulk_shared',
            target_type='user',
            target_id=target_teacher.id,
            summary=f'Shared {len(added_students)} student(s) with teacher "{target_teacher.username}"',
        )
        db.session.commit()
        for stu in added_students:
            _notify_student_new_teachers(stu, [target_teacher], current_user)
        flash(_('Shared %(count)s student(s) with %(teacher)s.', count=len(added_students), teacher=target_teacher.username), 'success')
    except Exception as e:
        db.session.rollback()
        flash(_('Error sharing students: %(error)s', error=str(e)), 'danger')

    return redirect(url_for('teacher.manage_students'))


@teacher.route('/admin/students/<int:student_id>/link_guest', methods=['POST'])
@login_required
def assign_student_guest_link(student_id):
    """Admin-only: Link or unlink a GuestAccount so a Student inherits prior Guest exam history."""
    if not current_user.is_admin:
        abort(403)

    student = Student.query.get_or_404(student_id)
    raw_ident = (request.form.get('guest_identifier') or '').strip()
    if not raw_ident:
        student.linked_guest_account_id = None
        db.session.commit()
        flash(_('Guest account unlinked from student "%(name)s".', name=student.name_en), 'info')
        return redirect(url_for('teacher.manage_students'))

    guest = GuestAccount.query.filter_by(email=raw_ident.lower()).first() or GuestAccount.query.filter_by(guest_code=raw_ident.upper()).first()
    if not guest:
        flash(_('No GuestAccount found matching "%(ident)s".', ident=raw_ident), 'warning')
        return redirect(url_for('teacher.manage_students'))

    student.linked_guest_account_id = guest.id
    db.session.commit()
    flash(_('Linked Guest history (%(email)s) to student "%(name)s".', email=guest.email, name=student.name_en), 'success')
    return redirect(url_for('teacher.manage_students'))

