import csv
import io
import json
import os
import re
import secrets
from datetime import datetime, date, timedelta

from flask import Blueprint, render_template, url_for, flash, redirect, abort, request, jsonify, Response, current_app
from flask_babel import gettext as _
from flask_login import login_required, current_user
from sqlalchemy import or_, func

from app import db, bcrypt
from app.models import (
    User, Subject, Page, Question, Resource, ExamResult,
    SubjectTeacher, AdminNotification, PageComment, TeacherNotification,
    Student, StudentTeacher, TeacherRequest, GuestAccount, ErrorReport,
    PrivateExam, PrivateQuestion, PrivateExamQuestion, PrivateExamStudent,
    PortalNotification, PortalAccessToken, UserFeedback, AdminAuditLog,
    ExamAttemptAnswer, WeakTopicMastery, LectureProgress, SubjectBookmark, Department
)
from app.forms import (
    SubjectForm, TeacherSignupForm, TeacherEditForm,
    TeacherProfileForm, AdminMessageForm, TeacherToAdminMessageForm,
    StudentManageForm
)
from app.routes.helpers import (
    can_edit_subject, generate_student_code, find_account_by_email,
    log_admin_audit, collect_system_health,
    sync_student_to_department_teachers, sync_teacher_to_department_students
)
from app.email_service import (
    validate_real_email, verify_email_otp, send_templated_email, enqueue_templated_email,
    mirror_admin_notification_emails, dispatch_portal_notification
)

teacher = Blueprint('teacher', __name__)


def _compute_missing_ku_subject_ids(subjects):
    """Return set of subject IDs missing Kurdish fields on the Subject, any Lecture, or any Question."""
    if not subjects:
        return set()
    sids = [s.id for s in subjects]
    missing = {
        s.id for s in subjects
        if not (s.name_kurdish or '').strip() or not (s.description_kurdish or '').strip()
    }
    remaining = [sid for sid in sids if sid not in missing]
    if remaining:
        missing.update(
            pid[0] for pid in db.session.query(Page.subject_id).filter(
                Page.subject_id.in_(remaining),
                or_(
                    Page.title_kurdish == None,
                    Page.title_kurdish == '',
                    Page.content_body_kurdish == None,
                    Page.content_body_kurdish == '',
                ),
            ).distinct().all()
        )
    remaining = [sid for sid in sids if sid not in missing]
    if remaining:
        missing.update(
            qid[0] for qid in db.session.query(Question.subject_id).filter(
                Question.subject_id.in_(remaining),
                or_(
                    Question.question_text_kurdish == None,
                    Question.question_text_kurdish == '',
                    Question.option_a_kurdish == None,
                    Question.option_a_kurdish == '',
                    Question.option_b_kurdish == None,
                    Question.option_b_kurdish == '',
                    Question.option_c_kurdish == None,
                    Question.option_c_kurdish == '',
                    Question.option_d_kurdish == None,
                    Question.option_d_kurdish == '',
                ),
            ).distinct().all()
        )
    return missing


def _build_teacher_dashboard_context(target_user, view_as_admin=False):
    """Build identical Teacher Dashboard context for both the teacher and Admin inspector."""
    assignments = SubjectTeacher.query.filter_by(teacher_id=target_user.id).all()
    assigned_subjects = [a.subject for a in assignments if a.subject]
    assignment_map = {a.subject_id: a for a in assignments}
    missing_ku_subject_ids = _compute_missing_ku_subject_ids(assigned_subjects)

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
        missing_ku_subject_ids=missing_ku_subject_ids,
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

        departments_list = Department.query.order_by(Department.name_en.asc()).all()

        return render_template(
            'admin_dashboard.html',
            subjects=all_global_subjects,
            missing_ku_subject_ids=_compute_missing_ku_subject_ids(all_global_subjects),
            teachers=all_staff_members,
            departments=departments_list,
            department_count=len(departments_list),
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
        if hasattr(form, 'bio_ku'):
            target_user.bio_ku = form.bio_ku.data.strip() if form.bio_ku.data else None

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
            bio_ku=form.bio_ku.data.strip() if (hasattr(form, 'bio_ku') and form.bio_ku.data) else None,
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
    departments = Department.query.order_by(Department.name_en.asc()).all()
    form = TeacherEditForm(obj=target_staff)

    if form.validate_on_submit():
        # Check uniqueness for modified fields
        if target_staff.username != form.username.data:
            if User.query.filter_by(username=form.username.data).first():
                flash(_('Error: The new username is already taken.'), 'danger')
                return redirect(url_for('teacher.edit_teacher', teacher_id=target_staff.id))

        submitted_email = (form.email.data or '').strip().lower()
        if submitted_email != (target_staff.email or '').strip().lower():
            email_ok, clean_email, email_err = validate_real_email(submitted_email)
            if not email_ok:
                flash(email_err, 'danger')
                return redirect(url_for('teacher.edit_teacher', teacher_id=target_staff.id))
            existing_email_owner = User.query.filter(func.lower(func.trim(User.email)) == clean_email).first()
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
        elif (target_staff.email or '') != submitted_email and submitted_email:
            target_staff.email = submitted_email

        # Update Visible Info
        target_staff.username = form.username.data
        target_staff.username_kurdish = form.username_kurdish.data
        target_staff.gender = form.gender.data or None
        target_staff.birth_date = form.birth_date.data
        target_staff.bio = form.bio.data.strip() if form.bio.data else None
        if hasattr(form, 'bio_ku'):
            target_staff.bio_ku = form.bio_ku.data.strip() if form.bio_ku.data else None
        target_staff.show_name_on_subject = form.show_name_on_subject.data
        target_staff.accept_student_messages = bool(form.accept_student_messages.data)
        target_staff.profile_public = bool(form.profile_public.data)
        target_staff.profile_show_name = bool(form.profile_show_name.data)
        target_staff.profile_show_bio = bool(form.profile_show_bio.data)
        target_staff.profile_show_age = bool(form.profile_show_age.data)
        target_staff.profile_show_gender = bool(form.profile_show_gender.data)

        old_dept_id = target_staff.department_id
        if 'department_id' in request.form:
            raw_did = request.form.get('department_id', type=int)
            target_staff.department_id = raw_did if (raw_did and db.session.get(Department, raw_did)) else None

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

        if target_staff.department_id and target_staff.department_id != old_dept_id:
            sync_teacher_to_department_students(target_staff, target_staff.department_id)

        log_admin_audit(
            'staff_updated',
            target_type='user',
            target_id=target_staff.id,
            summary=f'Updated staff account "{target_staff.username}" (is_admin={target_staff.is_admin}, dept_id={target_staff.department_id})',
        )
        db.session.commit()
        flash(_('Staff profile updated.'), 'success')
        return redirect(url_for('teacher.teacher_dashboard'))

    if request.method == 'POST' and form.errors:
        for field_name, errs in form.errors.items():
            for err in errs:
                flash(f"{field_name}: {err}", 'danger')

    return render_template('admin/edit_teacher.html', form=form, teacher=target_staff, departments=departments)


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


def _assignable_subjects_for_staff(staff_user):
    """Return subjects the current teacher or admin can assign/lock onto students."""
    all_subs = Subject.query.order_by(Subject.name.asc()).all()
    if getattr(staff_user, 'is_admin', False):
        return [s for s in all_subs if s.is_public]
    return [s for s in all_subs if s.is_public and (s.teacher_id == staff_user.id or can_edit_subject(s, staff_user))]


def _subjects_taught_by_teachers(teacher_objs):
    """Return list of public Subject objects taught by any user in teacher_objs."""
    tids = {t.id for t in (teacher_objs or []) if t}
    if not tids:
        return []
    st_sids = {st.subject_id for st in SubjectTeacher.query.filter(SubjectTeacher.teacher_id.in_(tids)).all()}
    return (
        Subject.query
        .filter(
            Subject.is_public == True,
            or_(Subject.teacher_id.in_(tids), Subject.id.in_(st_sids)) if st_sids else Subject.teacher_id.in_(tids),
        )
        .order_by(Subject.name.asc())
        .all()
    )


def _sync_locked_subject_bookmarks(student_obj, actor_user, target_teachers=None, raw_subject_ids=None, explicit_form=False, replace_existing=False):
    """
    Create/update/unlock SubjectBookmark rows for a Student assigned to subjects.
    - When explicit_form=True (submitted from UI checkboxes), locks strictly the chosen allowed subjects.
    - When explicit_form=False (legacy/programmatic calls without checkboxes), locks all subjects taught by target_teachers.
    """
    if not student_obj or not student_obj.is_student:
        return
    editable_subjects = _assignable_subjects_for_staff(actor_user)
    editable_by_id = {s.id: s for s in editable_subjects}

    if explicit_form:
        chosen_sids = set()
        for raw in (raw_subject_ids or []):
            try:
                sid = int(raw)
                if sid in editable_by_id:
                    chosen_sids.add(sid)
            except (ValueError, TypeError):
                continue
    else:
        t_subjects = _subjects_taught_by_teachers(target_teachers or [actor_user])
        chosen_sids = {s.id for s in t_subjects}
        editable_by_id.update({s.id: s for s in t_subjects})

    existing_bms = {
        bm.subject_id: bm
        for bm in SubjectBookmark.query.filter_by(student_record_id=student_obj.id).all()
    }
    target_tid_set = {t.id for t in (target_teachers or []) if t}

    for sid in chosen_sids:
        subj = editable_by_id.get(sid)
        if not subj:
            continue
        locker_tid = actor_user.id
        if getattr(actor_user, 'is_admin', False) and subj.teacher_id and subj.teacher_id in target_tid_set:
            locker_tid = subj.teacher_id
        bm = existing_bms.get(sid)
        if bm:
            bm.is_locked = True
            bm.locked_by_teacher_id = bm.locked_by_teacher_id or locker_tid
        else:
            db.session.add(SubjectBookmark(
                student_record_id=student_obj.id,
                subject_id=sid,
                is_locked=True,
                locked_by_teacher_id=locker_tid,
            ))

    if replace_existing:
        for sid, bm in existing_bms.items():
            if bm.is_locked and sid in editable_by_id and sid not in chosen_sids:
                has_lec_bm = LectureProgress.query.filter_by(
                    student_record_id=student_obj.id,
                    subject_id=sid,
                    is_bookmarked=True,
                ).first()
                if has_lec_bm:
                    bm.is_locked = False
                    bm.locked_by_teacher_id = None
                else:
                    db.session.delete(bm)


def _resolve_student_department_for_staff(staff_user, raw_dept_id, fallback_en, fallback_ku, for_student=True, match_by_name=False):
    """
    Determine `(department_id, department_en, department_ku)` for Student creation/update:
    - Non-admin Teachers with an assigned Department ALWAYS lock the Student to their own Department.
    - Admins picking a Department ID resolve & sync its official EN/KU names.
    - Bulk imports (`match_by_name=True`) match Department names case-insensitively.
    """
    clean_en = (fallback_en or '').strip()[:100]
    clean_ku = (fallback_ku or '').strip()[:100]
    if not for_student:
        return None, '', ''

    if not getattr(staff_user, 'is_admin', False) and getattr(staff_user, 'department_id', None):
        dept_obj = db.session.get(Department, staff_user.department_id)
        if dept_obj:
            return dept_obj.id, dept_obj.name_en, (dept_obj.name_ku or dept_obj.name_en)

    if raw_dept_id:
        dept_obj = db.session.get(Department, raw_dept_id)
        if dept_obj:
            return dept_obj.id, dept_obj.name_en, (dept_obj.name_ku or dept_obj.name_en)

    if match_by_name and (clean_en or clean_ku):
        cand = None
        if clean_en:
            cand = Department.query.filter(func.lower(Department.name_en) == clean_en.lower()).first()
        if not cand and clean_ku:
            cand = Department.query.filter(func.lower(Department.name_ku) == clean_ku.lower()).first()
        if cand:
            return cand.id, cand.name_en, (cand.name_ku or cand.name_en)

    return None, clean_en, clean_ku


def _attach_account_to_teachers(account_obj, target_teachers, dept_en='', dept_ku='', bio_en=None, bio_ku=None, send_email=True, dept_id=None):
    """Shared logic: attach an existing Student or promote a Guest to Student for target_teachers."""
    was_guest = not bool(account_obj.is_student)
    account_obj.is_student = True
    if dept_id and not account_obj.department_id:
        account_obj.department_id = dept_id
    if dept_en and (dept_id or not (account_obj.department_en or '').strip()):
        account_obj.department_en = dept_en
    if dept_ku and (dept_id or not (account_obj.department_ku or '').strip()):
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

    if account_obj.department_id:
        extra_dept_teachers = sync_student_to_department_teachers(account_obj, account_obj.department_id, actor_user=current_user)
        for dt in extra_dept_teachers:
            if dt not in added_teachers:
                added_teachers.append(dt)

    db.session.commit()

    if send_email:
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
    - Teachers see only students linked to them in StudentTeacher; if assigned a Department,
      new students automatically lock to their Department and assign all teachers from it.
    - Admins pick any Department (auto-assigning all teachers in that Department) or share manually.
    """
    form = StudentManageForm()
    all_teachers = User.query.order_by(User.username.asc()).all()
    departments = Department.query.order_by(Department.name_en.asc()).all()
    teacher_department = db.session.get(Department, current_user.department_id) if current_user.department_id else None

    if form.validate_on_submit():
        email_ok, clean_email, email_err = validate_real_email(form.email.data)
        if not email_ok:
            flash(email_err, 'danger')
            return redirect(url_for('teacher.manage_students'))

        account_role = (request.form.get('account_role') or request.form.get('account_type') or 'student').strip().lower()
        if not current_user.is_admin:
            account_role = 'student'
        make_is_student = (account_role != 'guest')

        raw_dept_id = request.form.get('department_id', type=int)
        resolved_dept_id, dept_en, dept_ku = _resolve_student_department_for_staff(
            current_user,
            raw_dept_id,
            form.department_en.data,
            form.department_ku.data,
            for_student=make_is_student,
        )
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
            if resolved_dept_id:
                for dt in User.query.filter_by(department_id=resolved_dept_id).all():
                    if dt.id not in target_tids:
                        target_tids.append(dt.id)
            if not target_tids:
                target_tids = [current_user.id]
            target_teachers = User.query.filter(User.id.in_(target_tids)).all() if target_tids else []

            try:
                was_guest, added_teachers = _attach_account_to_teachers(
                    existing, target_teachers,
                    dept_en=dept_en, dept_ku=dept_ku, bio_en=bio_en, bio_ku=bio_ku,
                    dept_id=resolved_dept_id,
                )
                if existing.is_student:
                    _sync_locked_subject_bookmarks(
                        existing,
                        current_user,
                        target_teachers=target_teachers,
                        raw_subject_ids=request.form.getlist('locked_subject_ids'),
                        explicit_form=(request.form.get('locked_subjects_present') == '1'),
                        replace_existing=False,
                    )
                    db.session.commit()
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
            flash(_('Both English and Kurdish departments are required for Students (or select a configured Department).'), 'danger')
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
            department_id=resolved_dept_id,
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
                tids = []
                if current_user.is_admin:
                    for r in request.form.getlist('teacher_ids'):
                        try:
                            tid = int(r)
                            if tid not in tids:
                                tids.append(tid)
                        except ValueError:
                            continue
                else:
                    tids = [current_user.id]

                if resolved_dept_id:
                    for dt in User.query.filter_by(department_id=resolved_dept_id).all():
                        if dt.id not in tids:
                            tids.append(dt.id)

                if not tids:
                    tids = [current_user.id]
                for tid in tids:
                    db.session.add(StudentTeacher(student_id=new_student.id, teacher_id=tid))
                chosen_t_objs = User.query.filter(User.id.in_(tids)).all()

                if resolved_dept_id:
                    sync_student_to_department_teachers(new_student, resolved_dept_id, actor_user=current_user)

                _sync_locked_subject_bookmarks(
                    new_student,
                    current_user,
                    target_teachers=chosen_t_objs,
                    raw_subject_ids=request.form.getlist('locked_subject_ids'),
                    explicit_form=(request.form.get('locked_subjects_present') == '1'),
                    replace_existing=False,
                )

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
    filter_dept_id = request.args.get('department_id', type=int)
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

    if filter_dept_id:
        query = query.filter(Student.department_id == filter_dept_id)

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
    assignable_subjects = _assignable_subjects_for_staff(current_user)
    dept_teachers_map = {
        str(d.id): [t.id for t in all_teachers if t.department_id == d.id]
        for d in departments
    }
    return render_template(
        'teacher/students.html',
        form=form,
        students=students_list,
        all_teachers=all_teachers,
        departments=departments,
        teacher_department=teacher_department,
        dept_teachers_map=dept_teachers_map,
        filter_dept_id=filter_dept_id,
        assignable_subjects=assignable_subjects,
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
    raw_dept_id = request.form.get('department_id', type=int)
    resolved_dept_id, dept_en, dept_ku = _resolve_student_department_for_staff(
        current_user,
        raw_dept_id or acc.department_id,
        request.form.get('department_en') or acc.department_en,
        request.form.get('department_ku') or acc.department_ku,
        for_student=True,
    )

    target_tids = []
    if current_user.is_admin:
        for raw_tid in request.form.getlist('teacher_ids'):
            try:
                tid = int(raw_tid)
                if tid not in target_tids:
                    target_tids.append(tid)
            except ValueError:
                continue
    if resolved_dept_id:
        for dt in User.query.filter_by(department_id=resolved_dept_id).all():
            if dt.id not in target_tids:
                target_tids.append(dt.id)
    if current_user.id not in target_tids and not current_user.is_admin:
        target_tids.insert(0, current_user.id)
    if not target_tids:
        target_tids = [current_user.id]
    target_teachers = User.query.filter(User.id.in_(target_tids)).all() if target_tids else []

    try:
        was_guest, added_teachers = _attach_account_to_teachers(
            acc, target_teachers, dept_en=dept_en, dept_ku=dept_ku, dept_id=resolved_dept_id
        )
        _sync_locked_subject_bookmarks(
            acc,
            current_user,
            target_teachers=target_teachers,
            raw_subject_ids=request.form.getlist('locked_subject_ids'),
            explicit_form=(request.form.get('locked_subjects_present') == '1'),
            replace_existing=False,
        )
        db.session.commit()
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

    assignable_subjects = _assignable_subjects_for_staff(current_user)
    departments = Department.query.order_by(Department.name_en.asc()).all()
    teacher_department = db.session.get(Department, current_user.department_id) if current_user.department_id else None
    locked_subject_ids = {
        sb.subject_id for sb in SubjectBookmark.query.filter_by(student_record_id=student.id, is_locked=True).all()
    }
    form = StudentManageForm(obj=student)
    if form.validate_on_submit():
        email_ok, clean_email, email_err = validate_real_email(form.email.data)
        if not email_ok:
            flash(email_err, 'danger')
            return render_template('teacher/edit_student.html', form=form, student=student, assignable_subjects=assignable_subjects, locked_subject_ids=locked_subject_ids, departments=departments, teacher_department=teacher_department)
        dup_student = find_account_by_email(clean_email)
        if dup_student and dup_student.id != student.id:
            flash(_('An account with email "%(email)s" already exists.', email=clean_email), 'danger')
            return render_template('teacher/edit_student.html', form=form, student=student, assignable_subjects=assignable_subjects, locked_subject_ids=locked_subject_ids, departments=departments, teacher_department=teacher_department)

        student.name_en = form.name_en.data.strip()
        student.name_ku = form.name_ku.data.strip()
        student.email = clean_email
        if not student.linked_guest_account_id:
            matching_guest = GuestAccount.query.filter_by(email=clean_email).first()
            if matching_guest:
                student.linked_guest_account_id = matching_guest.id
        student.birth_date = form.birth_date.data
        student.gender = form.gender.data

        raw_dept_id = request.form.get('department_id', type=int) if 'department_id' in request.form else student.department_id
        resolved_dept_id, resolved_en, resolved_ku = _resolve_student_department_for_staff(
            current_user,
            raw_dept_id,
            form.department_en.data,
            form.department_ku.data,
            for_student=bool(student.is_student),
        )
        student.department_id = resolved_dept_id
        student.department_en = resolved_en
        student.department_ku = resolved_ku
        student.bio_en = (form.bio_en.data or '').strip()[:1000] or None
        student.bio_ku = (form.bio_ku.data or '').strip()[:1000] or None
        if student.is_student and resolved_dept_id:
            sync_student_to_department_teachers(student, resolved_dept_id, actor_user=current_user)
        if student.is_student and request.form.get('locked_subjects_present') == '1':
            _sync_locked_subject_bookmarks(
                student,
                current_user,
                raw_subject_ids=request.form.getlist('locked_subject_ids'),
                explicit_form=True,
                replace_existing=True,
            )
        try:
            db.session.commit()
            flash(_('Account information updated.'), 'success')
            return redirect(url_for('teacher.manage_students'))
        except Exception as e:
            db.session.rollback()
            flash(_('Error updating account: %(error)s', error=str(e)), 'danger')

    return render_template('teacher/edit_student.html', form=form, student=student, assignable_subjects=assignable_subjects, locked_subject_ids=locked_subject_ids, departments=departments, teacher_department=teacher_department)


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
    """
    Soft-delete / remove a Student: converts the Student to a Guest account (preserving their
    8-character code, exam history, Weak Topics, and lecture progress) rather than deleting rows.
    Only Admins may permanently delete Guest accounts via `/admin/guests/<id>/delete`.
    """
    student = Student.query.get_or_404(student_id)
    if not current_user.is_admin:
        has_link = StudentTeacher.query.filter_by(student_id=student.id, teacher_id=current_user.id).first()
        if not has_link:
            abort(403)

    try:
        if current_user.is_admin:
            StudentTeacher.query.filter_by(student_id=student.id).delete(synchronize_session=False)
            PrivateExamStudent.query.filter_by(student_id=student.id).delete(synchronize_session=False)
            SubjectBookmark.query.filter_by(student_record_id=student.id, is_locked=True).update(
                {'is_locked': False, 'locked_by_teacher_id': None},
                synchronize_session=False,
            )
            student.is_student = False
            log_admin_audit(
                'student_converted_to_guest',
                target_type='student',
                target_id=student_id,
                summary=f'Removed student "{student.name_en}" from all rosters and converted to Guest account',
            )
            flash(_('Student removed from roster and converted to a Guest account. Only Admins can permanently delete Guests.'), 'success')
        else:
            StudentTeacher.query.filter_by(student_id=student.id, teacher_id=current_user.id).delete(synchronize_session=False)
            SubjectBookmark.query.filter_by(
                student_record_id=student.id,
                is_locked=True,
                locked_by_teacher_id=current_user.id,
            ).update({'is_locked': False, 'locked_by_teacher_id': None}, synchronize_session=False)

            remaining_tids = [
                st.teacher_id for st in StudentTeacher.query.filter_by(student_id=student.id).all()
            ]
            if not remaining_tids:
                PrivateExamStudent.query.filter_by(student_id=student.id).delete(synchronize_session=False)
                student.is_student = False
            else:
                # Prune hidden exam assignments on subjects no remaining teacher teaches
                allowed_subjs = set(
                    [s.id for s in Subject.query.filter(Subject.teacher_id.in_(remaining_tids)).all()]
                    + [st.subject_id for st in SubjectTeacher.query.filter(SubjectTeacher.teacher_id.in_(remaining_tids)).all()]
                )
                for pes in PrivateExamStudent.query.filter_by(student_id=student.id).all():
                    if pes.private_exam and pes.private_exam.subject_id not in allowed_subjs:
                        db.session.delete(pes)

            log_admin_audit(
                'student_removed_from_roster',
                target_type='student',
                target_id=student_id,
                summary=f'Removed student "{student.name_en}" from teacher roster (remaining_teachers={len(remaining_tids)}, is_student={student.is_student})',
            )
            flash(
                _('Student removed from your roster and converted to a Guest account.')
                if not student.is_student
                else _('Student removed from your roster.'),
                'success',
            )
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        flash(_('Error removing student: %(error)s', error=str(e)), 'danger')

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


# ==============================================================================
# BULK STUDENT IMPORT VIA CSV/EXCEL & PRINTABLE LOGIN SLIPS (v0.9.13)
# ==============================================================================

_PENDING_IMPORTS_SUBDIR = 'pending_imports'


def _get_pending_imports_dir():
    return os.path.join(current_app.instance_path, _PENDING_IMPORTS_SUBDIR)


def _prune_pending_imports(max_age_minutes=30):
    pdir = _get_pending_imports_dir()
    if not os.path.isdir(pdir):
        return
    cutoff = datetime.utcnow() - timedelta(minutes=max_age_minutes)
    for fname in os.listdir(pdir):
        fpath = os.path.join(pdir, fname)
        try:
            if os.path.isfile(fpath):
                mtime = datetime.utcfromtimestamp(os.path.getmtime(fpath))
                if mtime < cutoff:
                    os.remove(fpath)
        except OSError:
            pass


def _norm_import_header(h):
    return re.sub(r'[^a-z0-9]+', '_', str(h or '').strip().lower()).strip('_')


def _parse_import_birth_date(val):
    if val is None:
        return date(2002, 1, 1), True
    if isinstance(val, datetime):
        return val.date(), True
    if isinstance(val, date):
        return val, True
    s = str(val).strip()
    if not s:
        return date(2002, 1, 1), True
    for fmt in ('%Y-%m-%d', '%Y/%m/%d', '%d/%m/%Y', '%m/%d/%Y'):
        try:
            return datetime.strptime(s, fmt).date(), True
        except ValueError:
            continue
    return None, False


def _parse_import_gender(val):
    s = str(val or '').strip().lower()
    if s in ('m', 'male', 'نێر'):
        return 'male'
    if s in ('f', 'female', 'مێ'):
        return 'female'
    return 'other'


def _extract_raw_student_rows(filename, raw_bytes):
    lower = (filename or '').lower()
    rows = []
    if lower.endswith('.csv'):
        text = None
        for enc in ('utf-8-sig', 'utf-8', 'latin-1'):
            try:
                text = raw_bytes.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        if text is None:
            raise ValueError(_('Unable to decode CSV file encoding.'))
        reader = csv.DictReader(io.StringIO(text))
        for raw_row in reader:
            rows.append({_norm_import_header(k): v for k, v in (raw_row or {}).items() if k is not None})
    elif lower.endswith('.xlsx') or lower.endswith('.xls'):
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), read_only=True, data_only=True)
        ws = wb.active
        it = ws.iter_rows(values_only=True)
        try:
            raw_headers = next(it)
        except StopIteration:
            return []
        norm_headers = [_norm_import_header(h) for h in raw_headers]
        for vals in it:
            if not vals or all(v is None or str(v).strip() == '' for v in vals):
                continue
            row_dict = {}
            for idx, hdr in enumerate(norm_headers):
                if hdr and idx < len(vals):
                    row_dict[hdr] = vals[idx]
            rows.append(row_dict)
    else:
        raise ValueError(_('Unsupported file format. Please upload a .csv or .xlsx file.'))
    return rows


def _pick_alias(row_dict, *aliases):
    for a in aliases:
        v = row_dict.get(a)
        if v is not None and str(v).strip() != '':
            return str(v).strip()
    return ''


def _parse_and_classify_student_rows(filename, raw_bytes):
    raw_rows = _extract_raw_student_rows(filename, raw_bytes)
    preview_rows = []
    staged_valid_rows = []
    seen_emails = set()

    for idx, r in enumerate(raw_rows, start=2):
        raw_email = _pick_alias(r, 'email', 'email_address', 'e_mail')
        name_en = _pick_alias(r, 'name_en', 'name', 'full_name', 'full_name_en', 'student_name')[:100]
        name_ku = _pick_alias(r, 'name_ku', 'name_kurdish', 'full_name_ku')[:100]
        dept_en = _pick_alias(r, 'department_en', 'dept_en', 'department', 'dept')[:100]
        dept_ku = _pick_alias(r, 'department_ku', 'dept_ku', 'department_kurdish')[:100]
        bio_en = _pick_alias(r, 'bio_en', 'bio')[:1000]
        bio_ku = _pick_alias(r, 'bio_ku')[:1000]
        gender = _parse_import_gender(_pick_alias(r, 'gender', 'sex'))
        raw_dob = None
        for dk in ('birth_date', 'birthdate', 'dob', 'date_of_birth'):
            if dk in r and r[dk] is not None and str(r[dk]).strip() != '':
                raw_dob = r[dk]
                break
        parsed_dob, dob_ok = _parse_import_birth_date(raw_dob)

        if not name_en and name_ku:
            name_en = name_ku
        if not name_ku and name_en:
            name_ku = name_en
        if not dept_en and dept_ku:
            dept_en = dept_ku
        if not dept_ku and dept_en:
            dept_ku = dept_en

        ok_email, clean_email, email_err = validate_real_email(raw_email, check_mx=False)
        err_msg = None
        if not ok_email:
            err_msg = email_err or _('Invalid email address.')
        elif not name_en:
            err_msg = _('Missing student name.')
        elif not dob_ok:
            err_msg = _('Invalid birth date (expected YYYY-MM-DD).')
        elif clean_email in seen_emails:
            err_msg = _('Duplicate email in uploaded file.')

        existing = find_account_by_email(clean_email) if (ok_email and not err_msg) else None
        if not err_msg and not existing and not dept_en:
            err_msg = _('Missing department for new student.')

        if err_msg:
            preview_rows.append({
                'row_num': idx,
                'name_en': name_en or '—',
                'name_ku': name_ku or '—',
                'email': raw_email or '—',
                'department_en': dept_en or '—',
                'status': 'duplicate_in_file' if clean_email in seen_emails else 'invalid',
                'existing_code': None,
                'reason': err_msg,
            })
            continue

        seen_emails.add(clean_email)
        if existing:
            status = 'attach_student' if existing.is_student else 'promote_guest'
            existing_code = existing.student_code
        else:
            status = 'new'
            existing_code = None

        row_payload = {
            'row_num': idx,
            'name_en': name_en,
            'name_ku': name_ku,
            'email': clean_email,
            'birth_date': parsed_dob.isoformat(),
            'gender': gender,
            'department_en': dept_en,
            'department_ku': dept_ku,
            'bio_en': bio_en,
            'bio_ku': bio_ku,
            'status': status,
            'existing_code': existing_code,
        }
        staged_valid_rows.append(row_payload)
        preview_rows.append({
            **row_payload,
            'reason': '',
        })

    return preview_rows, staged_valid_rows


@teacher.route('/staff/students/import/template', methods=['GET'])
@login_required
def download_student_import_template():
    """Download a UTF-8-SIG sample CSV template for Bulk Student Import."""
    buf = io.StringIO()
    buf.write('\ufeff')
    w = csv.writer(buf, quoting=csv.QUOTE_ALL)
    w.writerow(['Name_EN', 'Name_KU', 'Email', 'Birth_Date', 'Gender', 'Department_EN', 'Department_KU', 'Bio_EN', 'Bio_KU'])
    w.writerow(['Zana Ali', 'زانا عەلی', 'zana.ali@example.com', '2003-04-15', 'male', 'Statistics & Informatics', 'ئامار و زانیاری', '', ''])
    return Response(
        buf.getvalue(),
        mimetype='text/csv',
        headers={'Content-Disposition': 'attachment;filename=StatInfo_Students_Import_Template.csv'}
    )


@teacher.route('/staff/students/import/preview', methods=['POST'])
@login_required
def preview_student_import():
    """Step 1 of Bulk Student Import: Parse CSV/XLSX in memory, classify rows, and stage validated payload."""
    _prune_pending_imports(30)
    uploaded = request.files.get('import_file') or request.files.get('file')
    if not uploaded or not uploaded.filename:
        flash(_('Please choose a .csv or .xlsx student roster file.'), 'danger')
        return redirect(url_for('teacher.manage_students'))

    try:
        raw_bytes = uploaded.read()
        preview_rows, staged_valid_rows = _parse_and_classify_student_rows(uploaded.filename, raw_bytes)
    except Exception as exc:
        flash(_('Could not parse file: %(error)s', error=str(exc)), 'danger')
        return redirect(url_for('teacher.manage_students'))

    if not preview_rows:
        flash(_('The uploaded file contained no data rows.'), 'warning')
        return redirect(url_for('teacher.manage_students'))

    preview_token = secrets.token_hex(16)
    pdir = _get_pending_imports_dir()
    os.makedirs(pdir, exist_ok=True)
    with open(os.path.join(pdir, f'{preview_token}.json'), 'w', encoding='utf-8') as f:
        json.dump({
            'actor_user_id': current_user.id,
            'filename': uploaded.filename,
            'rows': staged_valid_rows,
        }, f, ensure_ascii=False)

    counts = {
        'total': len(preview_rows),
        'valid': len(staged_valid_rows),
        'new': sum(1 for r in staged_valid_rows if r['status'] == 'new'),
        'promote_guest': sum(1 for r in staged_valid_rows if r['status'] == 'promote_guest'),
        'attach_student': sum(1 for r in staged_valid_rows if r['status'] == 'attach_student'),
        'invalid': sum(1 for r in preview_rows if r['status'] in ('invalid', 'duplicate_in_file')),
    }
    all_teachers = User.query.order_by(User.username.asc()).all() if current_user.is_admin else [current_user]
    assignable_subjects = _assignable_subjects_for_staff(current_user)
    default_send_emails = (0 < counts['valid'] <= 50)

    return render_template(
        'teacher/student_import_preview.html',
        preview_token=preview_token,
        filename=uploaded.filename,
        preview_rows=preview_rows,
        counts=counts,
        all_teachers=all_teachers,
        assignable_subjects=assignable_subjects,
        default_send_emails=default_send_emails,
    )


@teacher.route('/staff/students/import/confirm', methods=['POST'])
@login_required
def confirm_student_import():
    """Step 2 of Bulk Student Import: Create/promote/attach students cleanly and show printable login slips."""
    _prune_pending_imports(30)
    token = (request.form.get('preview_token') or '').strip()
    if not re.fullmatch(r'[a-f0-9]{32}', token):
        flash(_('Invalid or expired import preview token. Please upload your file again.'), 'danger')
        return redirect(url_for('teacher.manage_students'))

    staged_path = os.path.join(_get_pending_imports_dir(), f'{token}.json')
    if not os.path.isfile(staged_path):
        flash(_('Import preview expired or not found. Please upload your file again.'), 'danger')
        return redirect(url_for('teacher.manage_students'))

    with open(staged_path, 'r', encoding='utf-8') as f:
        staged_payload = json.load(f)

    if staged_payload.get('actor_user_id') != current_user.id and not current_user.is_admin:
        abort(403)

    rows = staged_payload.get('rows') or []
    if not rows:
        flash(_('No valid student rows to import.'), 'warning')
        return redirect(url_for('teacher.manage_students'))

    if current_user.is_admin:
        target_tids = []
        for raw_tid in request.form.getlist('teacher_ids'):
            try:
                tid = int(raw_tid)
                if tid not in target_tids:
                    target_tids.append(tid)
            except ValueError:
                continue
        if not target_tids:
            target_tids = [current_user.id]
        target_teachers = User.query.filter(User.id.in_(target_tids)).all()
    else:
        target_teachers = [current_user]

    send_welcome_emails = bool(request.form.get('send_welcome_emails'))
    locked_subj_explicit = (request.form.get('locked_subjects_present') == '1')
    locked_subj_raw_ids = request.form.getlist('locked_subject_ids')
    slips = []
    created_cnt = 0
    promoted_cnt = 0
    attached_cnt = 0

    try:
        for r in rows:
            clean_email = r['email'].strip().lower()
            b_dept_id, b_dept_en, b_dept_ku = _resolve_student_department_for_staff(
                current_user,
                None,
                r.get('department_en', ''),
                r.get('department_ku', ''),
                for_student=True,
                match_by_name=True,
            )
            eff_teachers = list(target_teachers)
            if b_dept_id:
                for dt in User.query.filter_by(department_id=b_dept_id).all():
                    if dt not in eff_teachers:
                        eff_teachers.append(dt)
            existing = find_account_by_email(clean_email)
            if existing:
                was_guest, added_teachers = _attach_account_to_teachers(
                    existing,
                    eff_teachers,
                    dept_en=b_dept_en,
                    dept_ku=b_dept_ku,
                    bio_en=r.get('bio_en') or None,
                    bio_ku=r.get('bio_ku') or None,
                    send_email=send_welcome_emails,
                    dept_id=b_dept_id,
                )
                _sync_locked_subject_bookmarks(
                    existing,
                    current_user,
                    target_teachers=eff_teachers,
                    raw_subject_ids=locked_subj_raw_ids,
                    explicit_form=locked_subj_explicit,
                    replace_existing=False,
                )
                db.session.commit()
                if was_guest:
                    promoted_cnt += 1
                    action_lbl = 'Promoted Guest'
                else:
                    attached_cnt += 1
                    action_lbl = 'Linked Student' if added_teachers else 'Already Linked'
                slips.append({
                    'name_en': existing.name_en,
                    'name_ku': existing.name_ku,
                    'email': existing.email or clean_email,
                    'student_code': existing.student_code,
                    'department_en': existing.department_en or b_dept_en,
                    'department_ku': existing.department_ku or b_dept_ku,
                    'action': action_lbl,
                })
            else:
                code = generate_student_code(8)
                matching_guest = GuestAccount.query.filter_by(email=clean_email).first()
                parsed_dob = datetime.strptime(r['birth_date'], '%Y-%m-%d').date()
                new_stu = Student(
                    name_en=r['name_en'],
                    name_ku=r['name_ku'],
                    email=clean_email,
                    email_verified=True,
                    email_notifications_enabled=True,
                    is_student=True,
                    portal_code=None,
                    birth_date=parsed_dob,
                    gender=r.get('gender') or 'other',
                    department_id=b_dept_id,
                    department_en=b_dept_en or 'General',
                    department_ku=b_dept_ku or 'گشتی',
                    bio_en=r.get('bio_en') or None,
                    bio_ku=r.get('bio_ku') or None,
                    student_code=code,
                    linked_guest_account_id=matching_guest.id if matching_guest else None,
                    created_by_id=current_user.id,
                )
                db.session.add(new_stu)
                db.session.flush()
                for t_obj in eff_teachers:
                    db.session.add(StudentTeacher(student_id=new_stu.id, teacher_id=t_obj.id))
                if b_dept_id:
                    sync_student_to_department_teachers(new_stu, b_dept_id, actor_user=current_user)
                _sync_locked_subject_bookmarks(
                    new_stu,
                    current_user,
                    target_teachers=eff_teachers,
                    raw_subject_ids=locked_subj_raw_ids,
                    explicit_form=locked_subj_explicit,
                    replace_existing=False,
                )
                db.session.commit()

                created_cnt += 1
                if send_welcome_emails:
                    enqueue_templated_email(
                        'student_account_welcome',
                        clean_email,
                        context={
                            'name_en': new_stu.name_en,
                            'name_ku': new_stu.name_ku,
                            'email': clean_email,
                            'student_code': code,
                            'department_en': new_stu.department_en or '-',
                            'portal_url': url_for('portal.portal_access', tab='signin', email=clean_email, _external=True),
                        },
                        category='essential',
                        bypass_quota=True,
                        email_type='bulk_welcome',
                    )
                slips.append({
                    'name_en': new_stu.name_en,
                    'name_ku': new_stu.name_ku,
                    'email': clean_email,
                    'student_code': code,
                    'department_en': new_stu.department_en,
                    'department_ku': new_stu.department_ku,
                    'action': 'New Student',
                })

        log_admin_audit(
            'students_bulk_imported',
            target_type='student',
            summary=f'Bulk imported {len(slips)} student(s): {created_cnt} new, {promoted_cnt} promoted, {attached_cnt} existing linked',
            details={'created': created_cnt, 'promoted': promoted_cnt, 'attached': attached_cnt, 'emailed': send_welcome_emails},
            commit=True,
        )
    except Exception as exc:
        db.session.rollback()
        flash(_('Bulk import failed: %(error)s', error=str(exc)), 'danger')
        return redirect(url_for('teacher.manage_students'))

    try:
        os.remove(staged_path)
    except OSError:
        pass

    result_token = secrets.token_hex(16)
    pdir = _get_pending_imports_dir()
    os.makedirs(pdir, exist_ok=True)
    with open(os.path.join(pdir, f'result_{result_token}.json'), 'w', encoding='utf-8') as rf:
        json.dump({
            'actor_user_id': current_user.id,
            'created': created_cnt,
            'promoted': promoted_cnt,
            'attached': attached_cnt,
            'emailed': send_welcome_emails,
            'slips': slips,
        }, rf, ensure_ascii=False)

    flash(
        _('Bulk import finished: %(new)s new, %(prom)s guest(s) promoted, %(att)s existing linked.',
          new=created_cnt, prom=promoted_cnt, att=attached_cnt),
        'success'
    )
    return redirect(url_for('teacher.student_import_slips', token=result_token))


def _load_import_slips_payload(token):
    if not re.fullmatch(r'[a-f0-9]{32}', token or ''):
        abort(404)
    rpath = os.path.join(_get_pending_imports_dir(), f'result_{token}.json')
    if not os.path.isfile(rpath):
        abort(404)
    with open(rpath, 'r', encoding='utf-8') as f:
        data = json.load(f)
    if data.get('actor_user_id') != current_user.id and not current_user.is_admin:
        abort(403)
    return data


@teacher.route('/staff/students/import/slips/<token>', methods=['GET'])
@login_required
def student_import_slips(token):
    """Render printable bilingual Student Login Slips (cuttable A4 cards) for an import batch."""
    data = _load_import_slips_payload(token)
    return render_template(
        'teacher/student_login_slips.html',
        result_token=token,
        slips=data.get('slips') or [],
        summary=data,
    )


@teacher.route('/staff/students/import/slips/<token>/csv', methods=['GET'])
@login_required
def download_student_import_slips_csv(token):
    """Download UTF-8-SIG CSV containing Name, Email, 8-Char Code, and Action for imported students."""
    data = _load_import_slips_payload(token)
    buf = io.StringIO()
    buf.write('\ufeff')
    w = csv.writer(buf, quoting=csv.QUOTE_ALL)
    w.writerow(['Name_EN', 'Name_KU', 'Email', 'Student_Code', 'Department_EN', 'Department_KU', 'Action'])
    for s in (data.get('slips') or []):
        w.writerow([
            s.get('name_en', ''),
            s.get('name_ku', ''),
            s.get('email', ''),
            s.get('student_code', ''),
            s.get('department_en', ''),
            s.get('department_ku', ''),
            s.get('action', ''),
        ])
    return Response(
        buf.getvalue(),
        mimetype='text/csv',
        headers={'Content-Disposition': f'attachment;filename=StatInfo_Student_Codes_{token[:8]}.csv'}
    )

