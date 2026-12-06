from datetime import datetime
from flask import Blueprint, render_template, url_for, flash, redirect, abort, request
from flask_babel import gettext as _
from flask_login import login_required, current_user
from sqlalchemy import or_

import pandas as pd

from app import db
from app.models import (
    SystemCommand, AdminNotification, PageComment, Subject, Page,
    TeacherRequest, User, EmailSettings, EmailTemplate, EmailLog
)
from app.forms import (
    BulkImportForm, CommandForm, CommentReplyForm,
    EmailSettingsForm, EmailTemplateForm
)
from app.email_service import (
    get_email_settings, ensure_default_email_templates,
    validate_real_email, send_email, send_templated_email
)

admin = Blueprint('admin', __name__)


# ==============================================================================
# SECTION 7: SYSTEM COMMAND CENTER & DOCUMENTATION
# ==============================================================================

@admin.route('/admin/system/commands')
@login_required
def admin_command_center():
    """
    SYSTEM DOCUMENTATION HUB (RE-NAMED TO AVOID OVERWRITE ERROR)

    Displays the list of saved maintenance scripts.
    """
    if not current_user.is_admin:
        abort(403)

    # Fetch all documented commands
    saved_commands = SystemCommand.query.all()
    form_entry = CommandForm()

    return render_template(
        'admin/commands.html',
        commands=saved_commands,
        form=form_entry
    )


@admin.route('/admin/system/commands/add', methods=['POST'])
@login_required
def add_command():
    """Logic to add a new command to the documentation."""
    if not current_user.is_admin:
        abort(403)

    form = CommandForm()
    if form.validate_on_submit():
        new_cmd = SystemCommand(
            title=form.title.data,
            title_kurdish=form.title_kurdish.data,
            command_text=form.command_text.data,
            description=form.description.data,
            description_kurdish=form.description_kurdish.data
        )

        try:
            db.session.add(new_cmd)
            db.session.commit()
            flash(_('Maintenance script documented successfully.'), 'success')
        except Exception as e:
            db.session.rollback()
            flash(_('Error: %(error)s', error=str(e)), 'danger')

    return redirect(url_for('admin.admin_command_center'))


@admin.route('/admin/system/commands/delete/<int:cmd_id>')
@login_required
def delete_command(cmd_id):
    """Logic to remove a command from documentation."""
    if not current_user.is_admin:
        abort(403)

    target_cmd = SystemCommand.query.get_or_404(cmd_id)

    try:
        db.session.delete(target_cmd)
        db.session.commit()
        flash(_('Documentation entry removed.'), 'success')
    except Exception as e:
        db.session.rollback()
        flash(_('Error: %(error)s', error=str(e)), 'danger')

    return redirect(url_for('admin.admin_command_center'))


@admin.route('/admin/system/commands/import', methods=['POST'])
@login_required
def import_commands_step1():
    """
    BULK SYSTEM COMMAND IMPORT (STEP 1: PARSING)

    Logic:
    - Reads Excel or CSV into a Pandas DataFrame.
    - Validates presence of 'Title' and 'Command' columns.
    - Generates preview data for admin confirmation.
    """
    if not current_user.is_admin:
        abort(403)

    form = BulkImportForm()

    if form.validate_on_submit():
        uploaded_file = form.file.data
        file_extension = uploaded_file.filename.lower()

        try:
            # Read file using Pandas
            if file_extension.endswith('.csv'):
                data_frame = pd.read_csv(uploaded_file)
            else:
                data_frame = pd.read_excel(uploaded_file)

            # Normalize column names to lowercase for robust matching
            data_frame.columns = [col_name.lower().strip() for col_name in data_frame.columns]

            # Validate required columns
            required_fields = ['title', 'command']
            missing_fields = [f for f in required_fields if f not in data_frame.columns]

            if missing_fields:
                flash(_('Import Error: Missing required columns: %(fields)s', fields=", ".join(missing_fields)), 'danger')
                return redirect(url_for('admin.admin_command_center'))

            # Construct the preview list (safe against NaN)
            def _clean(val):
                return '' if pd.isna(val) else str(val).strip()

            command_preview_list = []
            for index, row in data_frame.iterrows():
                command_preview_list.append({
                    'title': _clean(row['title']),
                    'title_kurdish': _clean(row.get('title_kurdish', '')) if 'title_kurdish' in data_frame.columns else '',
                    'command_text': _clean(row['command']),
                    'description': _clean(row.get('description', '')) if 'description' in data_frame.columns else '',
                    'description_kurdish': _clean(row.get('description_kurdish', '')) if 'description_kurdish' in data_frame.columns else ''
                })

            # Render the intermediate preview page
            return render_template(
                'admin/import_preview.html',
                data=command_preview_list,
                import_type='command',
                title="Verify System Commands Batch"
            )

        except Exception as e:
            flash(_('An error occurred while reading the file: %(error)s', error=str(e)), 'danger')
            return redirect(url_for('admin.admin_command_center'))

    flash(_('File upload failed. Please ensure you selected a valid CSV or Excel file.'), 'danger')
    return redirect(url_for('admin.admin_command_center'))


# ==============================================================================
# ADMIN COMMENTS HUB, PERMANENT NOTIFICATIONS PAGE, & TEACHER REQUESTS (v0.9.0)
# ==============================================================================

@admin.route('/admin/comments')
@login_required
def admin_comments():
    """Dedicated Admin hub for browsing, replying to, and moderating all lecture comments."""
    if not current_user.is_admin:
        abort(403)

    subject_id = request.args.get('subject_id', type=int)
    status = (request.args.get('status') or 'all').strip().lower()
    q_str = (request.args.get('q') or '').strip()

    query = PageComment.query.filter_by(is_teacher_reply=False)
    if subject_id:
        query = query.join(Page).filter(Page.subject_id == subject_id)
    if status == 'unread':
        query = query.filter(PageComment.is_read_by_admin == False)
    if q_str:
        query = query.filter(or_(
            PageComment.author_name.ilike(f'%{q_str}%'),
            PageComment.comment_text.ilike(f'%{q_str}%'),
            PageComment.personality_info.ilike(f'%{q_str}%')
        ))

    comments = query.order_by(PageComment.is_read_by_admin.asc(), PageComment.created_at.desc()).all()
    all_subjects = Subject.query.order_by(Subject.name.asc()).all()
    unread_count = PageComment.query.filter_by(is_teacher_reply=False, is_read_by_admin=False).count()

    return render_template(
        'admin/comments.html',
        comments=comments,
        subjects=all_subjects,
        selected_subject_id=subject_id,
        selected_status=status,
        search_query=q_str,
        unread_count=unread_count,
        reply_form=CommentReplyForm()
    )


@admin.route('/admin/comments/<int:comment_id>/read', methods=['POST'])
@login_required
def mark_comment_read(comment_id):
    if not current_user.is_admin:
        abort(403)
    comment = PageComment.query.get_or_404(comment_id)
    try:
        comment.is_read_by_admin = True
        db.session.commit()
    except Exception:
        db.session.rollback()
    return redirect(request.referrer or url_for('admin.admin_comments'))


@admin.route('/admin/comments/mark_all_read', methods=['POST'])
@login_required
def mark_all_comments_read():
    if not current_user.is_admin:
        abort(403)
    try:
        PageComment.query.filter_by(is_read_by_admin=False).update({'is_read_by_admin': True})
        db.session.commit()
        flash(_('All comments marked as read.'), 'success')
    except Exception:
        db.session.rollback()
    return redirect(request.referrer or url_for('admin.admin_comments'))


@admin.route('/admin/notifications')
@login_required
def admin_notifications_page():
    """Dedicated permanent Admin Notifications page (persists until Admin deletes)."""
    if not current_user.is_admin:
        abort(403)

    notif_type = (request.args.get('type') or 'all').strip()
    query = AdminNotification.query
    if notif_type != 'all':
        query = query.filter_by(notification_type=notif_type)

    notifications = query.order_by(
        AdminNotification.is_checked.asc(),
        AdminNotification.created_at.desc()
    ).all()
    unread_comments_count = PageComment.query.filter_by(
        is_teacher_reply=False,
        is_read_by_admin=False
    ).count()

    return render_template(
        'admin/notifications.html',
        notifications=notifications,
        selected_type=notif_type,
        unread_comments_count=unread_comments_count
    )


@admin.route('/admin/notifications/<int:notif_id>/check', methods=['POST'])
@login_required
def check_admin_notification(notif_id):
    if not current_user.is_admin:
        abort(403)
    notif = AdminNotification.query.get_or_404(notif_id)
    try:
        notif.is_checked = True
        notif.checked_at = datetime.utcnow()
        db.session.commit()
    except Exception:
        db.session.rollback()
    return redirect(request.referrer or url_for('admin.admin_notifications_page'))


@admin.route('/admin/notifications/delete_all', methods=['POST'])
@login_required
def delete_all_admin_notifications():
    if not current_user.is_admin:
        abort(403)
    try:
        count = db.session.query(AdminNotification).delete()
        db.session.commit()
        flash(_('Deleted %(count)s notification(s).', count=count), 'info')
    except Exception as e:
        db.session.rollback()
        flash(_('Error clearing notifications: %(error)s', error=str(e)), 'danger')
    return redirect(request.referrer or url_for('admin.admin_notifications_page'))


@admin.route('/admin/teacher-requests')
@login_required
def admin_teacher_requests():
    """Admin review queue for public Teacher signup applications."""
    if not current_user.is_admin:
        abort(403)

    requests_list = TeacherRequest.query.order_by(
        TeacherRequest.status.asc(),
        TeacherRequest.created_at.desc()
    ).all()
    return render_template('admin/teacher_requests.html', requests=requests_list)


@admin.route('/admin/teacher-requests/<int:req_id>/approve', methods=['POST'])
@login_required
def approve_teacher_request(req_id):
    if not current_user.is_admin:
        abort(403)

    req = TeacherRequest.query.get_or_404(req_id)
    if req.status == 'approved':
        flash(_('This application was already approved.'), 'info')
        return redirect(url_for('admin.admin_teacher_requests'))

    if User.query.filter_by(email=req.email).first():
        flash(_('Error: A user with email "%(email)s" already exists.', email=req.email), 'danger')
        return redirect(url_for('admin.admin_teacher_requests'))
    if User.query.filter_by(username=req.name_en).first():
        flash(_('Error: A user named "%(username)s" already exists.', username=req.name_en), 'danger')
        return redirect(url_for('admin.admin_teacher_requests'))

    new_teacher = User(
        username=req.name_en,
        username_kurdish=req.name_ku,
        email=req.email,
        email_verified=True,
        password_hash=req.password_hash,
        gender=req.gender,
        birth_date=req.birth_date,
        bio=req.bio,
        is_admin=False
    )
    req.status = 'approved'
    req.reviewed_by_id = current_user.id
    req.reviewed_at = datetime.utcnow()
    req.admin_note = (request.form.get('admin_note') or '').strip() or None

    try:
        db.session.add(new_teacher)
        db.session.commit()
        note_line = f"\nNote from Admin: {req.admin_note}" if req.admin_note else ''
        send_templated_email(
            'teacher_request_approved',
            new_teacher.email,
            context={
                'name': new_teacher.username,
                'email': new_teacher.email,
                'login_url': url_for('auth.login', _external=True),
                'admin_note': note_line,
            }
        )
        flash(_('Teacher account approved and created for %(name)s.', name=req.name_en), 'success')
    except Exception as e:
        db.session.rollback()
        flash(_('Error approving request: %(error)s', error=str(e)), 'danger')

    return redirect(url_for('admin.admin_teacher_requests'))


@admin.route('/admin/teacher-requests/<int:req_id>/reject', methods=['POST'])
@login_required
def reject_teacher_request(req_id):
    if not current_user.is_admin:
        abort(403)

    req = TeacherRequest.query.get_or_404(req_id)
    req.status = 'rejected'
    req.reviewed_by_id = current_user.id
    req.reviewed_at = datetime.utcnow()
    req.admin_note = (request.form.get('admin_note') or '').strip() or None
    try:
        db.session.commit()
        note_line = f"\nReason / Note: {req.admin_note}" if req.admin_note else ''
        send_templated_email(
            'teacher_request_rejected',
            req.email,
            context={
                'name': req.name_en,
                'email': req.email,
                'admin_note': note_line,
            }
        )
        flash(_('Application rejected.'), 'warning')
    except Exception as e:
        db.session.rollback()
        flash(_('Error rejecting request: %(error)s', error=str(e)), 'danger')
    return redirect(url_for('admin.admin_teacher_requests'))


@admin.route('/admin/teacher-requests/<int:req_id>/delete', methods=['POST'])
@login_required
def delete_teacher_request(req_id):
    if not current_user.is_admin:
        abort(403)

    req = TeacherRequest.query.get_or_404(req_id)
    try:
        db.session.delete(req)
        db.session.commit()
        flash(_('Application record deleted.'), 'info')
    except Exception as e:
        db.session.rollback()
        flash(_('Error deleting record: %(error)s', error=str(e)), 'danger')
    return redirect(url_for('admin.admin_teacher_requests'))


# ==============================================================================
# AUTOMATED EMAILS & SENDER SETTINGS CENTER (v0.9.3)
# ==============================================================================

@admin.route('/admin/emails')
@login_required
def admin_emails():
    """Dedicated Admin hub for changing sender email, delivery provider, templates, and logs."""
    if not current_user.is_admin:
        abort(403)

    settings = get_email_settings()
    templates_list = ensure_default_email_templates()
    logs = EmailLog.query.order_by(EmailLog.created_at.desc(), EmailLog.id.desc()).limit(50).all()

    settings_form = EmailSettingsForm(obj=settings)
    active_tab = request.args.get('tab', 'settings').strip().lower()
    if active_tab not in ('settings', 'templates', 'logs'):
        active_tab = 'settings'

    return render_template(
        'admin/emails.html',
        settings=settings,
        settings_form=settings_form,
        templates=templates_list,
        logs=logs,
        active_tab=active_tab,
        template_form=EmailTemplateForm()
    )


@admin.route('/admin/emails/settings', methods=['POST'])
@login_required
def update_email_settings():
    """Save Admin sender email, mail provider (Brevo API / SendGrid / SMTP / Console), and verification rules."""
    if not current_user.is_admin:
        abort(403)

    settings = get_email_settings()
    form = EmailSettingsForm()
    if form.validate_on_submit():
        email_ok, clean_sender, email_err = validate_real_email(form.sender_email.data, check_mx=False)
        if not email_ok:
            flash(email_err, 'danger')
            return redirect(url_for('admin.admin_emails', tab='settings'))

        settings.provider = form.provider.data
        settings.sender_email = clean_sender
        settings.sender_name = (form.sender_name.data or '').strip()[:100] or 'StatInfoPRO'
        settings.smtp_host = (form.smtp_host.data or '').strip()[:150] or None
        settings.smtp_port = int(form.smtp_port.data or 587)
        settings.smtp_username = (form.smtp_username.data or '').strip()[:120] or None
        settings.smtp_use_tls = bool(form.smtp_use_tls.data)
        settings.smtp_use_ssl = bool(form.smtp_use_ssl.data)
        settings.check_mx_records = bool(form.check_mx_records.data)
        settings.require_email_verification = bool(form.require_email_verification.data)

        if (form.api_key.data or '').strip():
            settings.api_key = form.api_key.data.strip()[:255]
        if (form.smtp_password.data or '').strip():
            settings.smtp_password = form.smtp_password.data.strip()[:255]

        try:
            db.session.commit()
            flash(_('Email sender and delivery settings saved successfully.'), 'success')
        except Exception as e:
            db.session.rollback()
            flash(_('Error saving email settings: %(error)s', error=str(e)), 'danger')
    else:
        for errs in form.errors.values():
            for err in errs:
                flash(str(err), 'danger')

    return redirect(url_for('admin.admin_emails', tab='settings'))


@admin.route('/admin/emails/template/<template_key>', methods=['POST'])
@login_required
def update_email_template(template_key):
    """Save an individual automated email template (English & Kurdish)."""
    if not current_user.is_admin:
        abort(403)

    ensure_default_email_templates()
    tpl = EmailTemplate.query.filter_by(template_key=template_key).first_or_404()

    subject_en = (request.form.get('subject_en') or '').strip()
    subject_ku = (request.form.get('subject_ku') or '').strip()
    body_en = (request.form.get('body_en') or '').strip()
    body_ku = (request.form.get('body_ku') or '').strip()
    is_enabled = bool(request.form.get('is_enabled'))

    if not subject_en or not body_en:
        flash(_('English subject and body are required for an email template.'), 'danger')
        return redirect(url_for('admin.admin_emails', tab='templates'))

    try:
        tpl.subject_en = subject_en[:200]
        tpl.subject_ku = subject_ku[:200] or None
        tpl.body_en = body_en[:5000]
        tpl.body_ku = body_ku[:5000] or None
        tpl.is_enabled = is_enabled
        db.session.commit()
        flash(_('Email template updated successfully.'), 'success')
    except Exception as e:
        db.session.rollback()
        flash(_('Error updating template: %(error)s', error=str(e)), 'danger')

    return redirect(url_for('admin.admin_emails', tab='templates'))


@admin.route('/admin/emails/test', methods=['POST'])
@login_required
def send_test_email():
    """Send a test email using the active Admin EmailSettings."""
    if not current_user.is_admin:
        abort(403)

    email_ok, recipient, email_err = validate_real_email(request.form.get('test_recipient_email'), check_mx=False)
    if not email_ok:
        flash(email_err, 'danger')
        return redirect(url_for('admin.admin_emails', tab='settings'))

    settings = get_email_settings()
    ok, err = send_email(
        recipient,
        f"{settings.sender_name or 'StatInfoPRO'} — Test Email",
        f"This is a test email sent from {settings.sender_email} via provider '{settings.provider}'.",
        template_key='test_email'
    )
    if ok:
        flash(_('Test email dispatched to %(email)s (provider: %(provider)s).', email=recipient, provider=settings.provider), 'success')
    else:
        flash(_('Test email failed: %(error)s', error=err or 'Unknown error'), 'danger')

    return redirect(url_for('admin.admin_emails', tab='logs'))


@admin.route('/admin/emails/logs/clear', methods=['POST'])
@login_required
def clear_email_logs():
    """Clear stored outbound EmailLog entries."""
    if not current_user.is_admin:
        abort(403)

    try:
        deleted = db.session.query(EmailLog).delete()
        db.session.commit()
        flash(_('Cleared %(count)s email log entry(s).', count=deleted), 'info')
    except Exception as e:
        db.session.rollback()
        flash(_('Error clearing logs: %(error)s', error=str(e)), 'danger')

    return redirect(url_for('admin.admin_emails', tab='logs'))
