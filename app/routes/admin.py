import csv
import io
import json
from datetime import datetime
from flask import Blueprint, render_template, url_for, flash, redirect, abort, request, jsonify, Response
from flask_babel import gettext as _
from flask_login import login_required, current_user
from urllib.parse import urlparse
from sqlalchemy import or_, func

import pandas as pd

from app import db
from app.models import (
    SystemCommand, AdminNotification, PageComment, Subject, Page,
    TeacherRequest, User, EmailSettings, EmailTemplate, EmailLog,
    EmailSenderAccount, ErrorReport, SecurityLog, AutomationRule,
    AdminAuditLog, EmailQueueJob, Department, Student, StudentTeacher, SubjectTeacher
)
from app.forms import (
    BulkImportForm, CommandForm, CommentReplyForm,
    EmailSettingsForm, EmailTemplateForm, EmailSenderAccountForm
)
from app.email_service import (
    get_email_settings, ensure_default_email_templates, ensure_primary_sender_account,
    sync_primary_sender_from_settings, sync_settings_from_primary_sender,
    get_email_pool_status, validate_real_email, send_email, send_templated_email,
    log_security_event, get_email_queue_stats, process_email_queue,
    retry_dead_letter_jobs, DEFAULT_QUEUE_POLICY, EMAIL_QUEUE_TYPE_META,
    get_queue_policy, EMAIL_TEMPLATE_QUEUE_GROUPS, EMAIL_TEMPLATE_QUEUE_META,
    DEFAULT_TEMPLATE_QUEUE_POLICY, get_template_queue_policy
)
from app.automation_engine import (
    TRIGGER_DEFINITIONS, OPERATOR_DEFINITIONS, CHANNEL_LABELS,
    RECIPIENT_LABELS, FIELD_METADATA, build_automation_ui_metadata,
    emit_event, ensure_starter_automation_rules, build_draft_rule_from_data
)
from app.routes.helpers import (
    log_admin_audit, collect_system_health,
    sync_student_to_department_teachers, sync_teacher_to_department_students,
    cascade_department_rename,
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


def _safe_referrer_redirect(fallback_endpoint):
    """Redirect to request.referrer only if it is same-origin; else to fallback."""
    ref = request.referrer
    if ref:
        try:
            if urlparse(ref).netloc == urlparse(request.host_url).netloc:
                return redirect(ref)
        except Exception:
            pass
    return redirect(url_for(fallback_endpoint))


@admin.route('/admin/system/commands/delete/<int:cmd_id>', methods=['POST'])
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

        try:
            file_extension = (getattr(uploaded_file, 'filename', None) or '').lower()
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

    comments = query.order_by(PageComment.is_read_by_admin.asc(), PageComment.created_at.desc()).limit(500).all()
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
    return _safe_referrer_redirect('admin.admin_comments')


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
    return _safe_referrer_redirect('admin.admin_comments')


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
    ).limit(500).all()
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
    return _safe_referrer_redirect('admin.admin_notifications_page')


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
    return _safe_referrer_redirect('admin.admin_notifications_page')


@admin.route('/admin/teacher-requests')
@login_required
def admin_teacher_requests():
    """Admin review queue for public Teacher signup applications."""
    if not current_user.is_admin:
        abort(403)

    requests_list = TeacherRequest.query.order_by(
        TeacherRequest.status.asc(),
        TeacherRequest.created_at.desc()
    ).limit(500).all()
    departments = Department.query.order_by(Department.name_en.asc()).all()
    return render_template('admin/teacher_requests.html', requests=requests_list, departments=departments)


@admin.route('/admin/teacher-requests/<int:req_id>/approve', methods=['POST'])
@login_required
def approve_teacher_request(req_id):
    if not current_user.is_admin:
        abort(403)

    req = TeacherRequest.query.get_or_404(req_id)
    if req.status == 'approved':
        flash(_('This application was already approved.'), 'info')
        return redirect(url_for('admin.admin_teacher_requests'))

    clean_req_email = (req.email or '').strip().lower()
    if User.query.filter(func.lower(func.trim(User.email)) == clean_req_email).first():
        flash(_('Error: A user with email "%(email)s" already exists.', email=req.email), 'danger')
        return redirect(url_for('admin.admin_teacher_requests'))
    if User.query.filter_by(username=req.name_en).first():
        flash(_('Error: A user named "%(username)s" already exists.', username=req.name_en), 'danger')
        return redirect(url_for('admin.admin_teacher_requests'))

    # Resolve Department (existing choice, Admin override, or auto-created custom department)
    resolved_dept_id = None
    raw_override_dept = (request.form.get('department_id') or '').strip()
    auto_create_flag = (request.form.get('auto_create_department') == '1')
    created_dept_obj = None

    if raw_override_dept and raw_override_dept not in ('__auto__', '__none__'):
        try:
            d_id = int(raw_override_dept)
            if db.session.get(Department, d_id):
                resolved_dept_id = d_id
        except ValueError:
            resolved_dept_id = None
    elif (raw_override_dept == '__auto__' or not raw_override_dept) and (req.custom_department or '').strip():
        custom_name = (req.custom_department or '').strip()[:100]
        if auto_create_flag or not raw_override_dept:
            existing_d = Department.query.filter(func.lower(Department.name_en) == custom_name.lower()).first()
            if existing_d:
                resolved_dept_id = existing_d.id
            else:
                created_dept_obj = Department(name_en=custom_name, name_ku=None)
                db.session.add(created_dept_obj)
    elif raw_override_dept != '__none__' and req.department_id:
        if db.session.get(Department, req.department_id):
            resolved_dept_id = req.department_id

    try:
        if created_dept_obj is not None:
            db.session.flush()
            resolved_dept_id = created_dept_obj.id
            req.department_id = resolved_dept_id

        new_teacher = User(
            username=req.name_en,
            username_kurdish=req.name_ku,
            email=clean_req_email,
            email_verified=True,
            password_hash=req.password_hash,
            gender=req.gender,
            birth_date=req.birth_date,
            bio=req.bio,
            bio_ku=req.bio_ku,
            department_id=resolved_dept_id,
            is_admin=False
        )
        req.status = 'approved'
        req.reviewed_by_id = current_user.id
        req.reviewed_at = datetime.utcnow()
        req.admin_note = (request.form.get('admin_note') or '').strip() or None

        db.session.add(new_teacher)
        db.session.flush()
        if resolved_dept_id:
            sync_teacher_to_department_students(new_teacher, resolved_dept_id)
        log_admin_audit(
            'teacher_request_approved',
            target_type='user',
            target_id=new_teacher.id,
            summary=f'Approved teacher request for {new_teacher.username} ({new_teacher.email})',
            details={'request_id': req.id, 'email': new_teacher.email, 'department_id': resolved_dept_id},
        )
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
        log_admin_audit(
            'teacher_request_rejected',
            target_type='teacher_request',
            target_id=req.id,
            summary=f'Rejected teacher request for {req.name_en} ({req.email})',
            details={'note': req.admin_note or ''},
        )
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
    ensure_primary_sender_account(settings)
    templates_list = ensure_default_email_templates()
    rules_list = ensure_starter_automation_rules()
    logs = EmailLog.query.order_by(EmailLog.created_at.desc(), EmailLog.id.desc()).limit(50).all()
    pool_status = get_email_pool_status()

    settings_form = EmailSettingsForm(obj=settings)
    sender_form = EmailSenderAccountForm()
    active_tab = request.args.get('tab', 'settings').strip().lower()
    if active_tab not in ('settings', 'templates', 'rules', 'queue', 'logs'):
        active_tab = 'settings'

    q_filter = (request.args.get('q_status') or 'all').strip().lower()
    if q_filter not in ('all', 'pending', 'retry', 'dead_letter', 'sent'):
        q_filter = 'all'
    q_query = EmailQueueJob.query
    if q_filter != 'all':
        q_query = q_query.filter(EmailQueueJob.status == q_filter)
    queue_jobs = q_query.order_by(EmailQueueJob.id.desc()).limit(50).all()
    queue_stats = get_email_queue_stats()
    queue_policy = get_queue_policy(settings)
    cron_queue_url = url_for('analytics.cron_process_email_queue', token=settings.backup_cron_token, _external=True)

    subjects_list = Subject.query.order_by(Subject.name.asc()).all()
    subjects_by_id = {
        str(s.id): {'en': s.name, 'ku': s.name_kurdish or s.name}
        for s in subjects_list
    }
    automation_meta = build_automation_ui_metadata(subjects_list)

    return render_template(
        'admin/emails.html',
        settings=settings,
        settings_form=settings_form,
        sender_form=sender_form,
        pool_status=pool_status,
        templates=templates_list,
        rules=rules_list,
        trigger_defs=TRIGGER_DEFINITIONS,
        operator_defs=OPERATOR_DEFINITIONS,
        channel_labels=CHANNEL_LABELS,
        recipient_labels=RECIPIENT_LABELS,
        field_meta=FIELD_METADATA,
        subjects_by_id=subjects_by_id,
        automation_meta=automation_meta,
        logs=logs,
        queue_stats=queue_stats,
        queue_jobs=queue_jobs,
        queue_filter=q_filter,
        queue_policy=queue_policy,
        queue_type_meta=EMAIL_QUEUE_TYPE_META,
        template_queue_policy=get_template_queue_policy(settings),
        template_queue_meta=EMAIL_TEMPLATE_QUEUE_META,
        template_queue_groups=EMAIL_TEMPLATE_QUEUE_GROUPS,
        cron_queue_url=cron_queue_url,
        admin_email_address=(current_user.email or ''),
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
        if form.quota_pause_threshold_pct.data is not None:
            settings.quota_pause_threshold_pct = max(10, min(100, int(form.quota_pause_threshold_pct.data)))

        if (form.api_key.data or '').strip():
            settings.api_key = form.api_key.data.strip()[:255]
        if (form.smtp_password.data or '').strip():
            settings.smtp_password = form.smtp_password.data.strip()[:255]

        try:
            db.session.commit()
            sync_primary_sender_from_settings(settings)
            log_admin_audit(
                'email_settings_updated',
                target_type='email_settings',
                target_id=settings.id,
                summary=f'Updated email settings (provider={settings.provider}, sender={settings.sender_email})',
                commit=True,
            )
            flash(_('Email sender and delivery settings saved successfully.'), 'success')
        except Exception as e:
            db.session.rollback()
            flash(_('Error saving email settings: %(error)s', error=str(e)), 'danger')
    else:
        for errs in form.errors.values():
            for err in errs:
                flash(str(err), 'danger')

    return redirect(url_for('admin.admin_emails', tab='settings'))


@admin.route('/admin/emails/senders/add', methods=['POST'])
@login_required
def add_email_sender():
    """Add a secondary or backup sender account to the multi-sender failover pool."""
    if not current_user.is_admin:
        abort(403)

    form = EmailSenderAccountForm()
    if form.validate_on_submit():
        email_ok, clean_sender, email_err = validate_real_email(form.sender_email.data, check_mx=False)
        if not email_ok:
            flash(email_err, 'danger')
            return redirect(url_for('admin.admin_emails', tab='settings'))

        new_sender = EmailSenderAccount(
            label=form.label.data.strip()[:100],
            priority=max(1, int(form.priority.data or 2)),
            provider=form.provider.data,
            sender_email=clean_sender,
            sender_name=(form.sender_name.data or '').strip()[:100] or 'StatInfoPRO',
            api_key=(form.api_key.data or '').strip()[:255] or None,
            smtp_host=(form.smtp_host.data or '').strip()[:150] or None,
            smtp_port=int(form.smtp_port.data or 587),
            smtp_username=(form.smtp_username.data or '').strip()[:120] or None,
            smtp_password=(form.smtp_password.data or '').strip()[:255] or None,
            smtp_use_tls=bool(form.smtp_use_tls.data),
            smtp_use_ssl=bool(form.smtp_use_ssl.data),
            daily_limit=max(1, int(form.daily_limit.data or 300)),
            is_active=bool(form.is_active.data),
        )
        try:
            db.session.add(new_sender)
            db.session.flush()
            log_admin_audit(
                'email_sender_added',
                target_type='email_sender',
                target_id=new_sender.id,
                summary=f'Added email sender "{new_sender.label}" ({new_sender.provider})',
            )
            db.session.commit()
            if new_sender.priority == 1:
                sync_settings_from_primary_sender(new_sender)
            flash(_('Added sender "%(label)s" to failover pool.', label=new_sender.label), 'success')
        except Exception as e:
            db.session.rollback()
            flash(_('Error adding sender account: %(error)s', error=str(e)), 'danger')
    else:
        for errs in form.errors.values():
            for err in errs:
                flash(str(err), 'danger')

    return redirect(url_for('admin.admin_emails', tab='settings'))


@admin.route('/admin/emails/senders/<int:sender_id>/update', methods=['POST'])
@login_required
def update_email_sender(sender_id):
    """Update a sender account in the failover pool (keeping secrets if blank)."""
    if not current_user.is_admin:
        abort(403)

    sender = EmailSenderAccount.query.get_or_404(sender_id)
    email_ok, clean_sender, email_err = validate_real_email(request.form.get('sender_email'), check_mx=False)
    if not email_ok:
        flash(email_err, 'danger')
        return redirect(url_for('admin.admin_emails', tab='settings'))

    sender.label = (request.form.get('label') or sender.label).strip()[:100]
    sender.priority = max(1, request.form.get('priority', type=int) or sender.priority or 1)
    provider = (request.form.get('provider') or sender.provider).strip()
    if provider in ('brevo_api', 'sendgrid_api', 'smtp', 'console'):
        sender.provider = provider
    sender.sender_email = clean_sender
    sender.sender_name = (request.form.get('sender_name') or 'StatInfoPRO').strip()[:100]
    sender.daily_limit = max(1, request.form.get('daily_limit', type=int) or sender.daily_limit or 300)
    sender.is_active = bool(request.form.get('is_active'))
    sender.smtp_host = (request.form.get('smtp_host') or '').strip()[:150] or None
    sender.smtp_port = request.form.get('smtp_port', type=int) or sender.smtp_port or 587
    sender.smtp_username = (request.form.get('smtp_username') or '').strip()[:120] or None
    sender.cooldown_until = None
    sender.last_error = None

    new_api_key = (request.form.get('api_key') or '').strip()
    if new_api_key:
        sender.api_key = new_api_key[:255]
    new_smtp_pw = (request.form.get('smtp_password') or '').strip()
    if new_smtp_pw:
        sender.smtp_password = new_smtp_pw[:255]

    try:
        log_admin_audit(
            'email_sender_updated',
            target_type='email_sender',
            target_id=sender.id,
            summary=f'Updated email sender "{sender.label}" ({sender.provider})',
        )
        db.session.commit()
        first = EmailSenderAccount.query.order_by(EmailSenderAccount.priority.asc(), EmailSenderAccount.id.asc()).first()
        if first and first.id == sender.id:
            sync_settings_from_primary_sender(sender)
        flash(_('Updated sender "%(label)s".', label=sender.label), 'success')
    except Exception as e:
        db.session.rollback()
        flash(_('Error updating sender account: %(error)s', error=str(e)), 'danger')

    return redirect(url_for('admin.admin_emails', tab='settings'))


@admin.route('/admin/emails/senders/<int:sender_id>/test', methods=['POST'])
@login_required
def test_email_sender(sender_id):
    """Send a direct test email forced through one specific sender in the pool."""
    if not current_user.is_admin:
        abort(403)

    sender = EmailSenderAccount.query.get_or_404(sender_id)
    email_ok, recipient, email_err = validate_real_email(
        request.form.get('test_recipient_email') or current_user.email,
        check_mx=False,
    )
    if not email_ok:
        flash(email_err, 'danger')
        return redirect(url_for('admin.admin_emails', tab='settings'))

    ok, err = send_email(
        recipient,
        f"{sender.sender_name or 'StatInfoPRO'} — Sender Test ({sender.label})",
        f"Test email via pool sender #{sender.priority} ({sender.label} <{sender.sender_email}>, provider '{sender.provider}').",
        template_key='test_email',
        force_sender_id=sender.id,
        category='essential',
    )
    if ok:
        flash(_('Sender "%(label)s" test dispatched to %(email)s.', label=sender.label, email=recipient), 'success')
    else:
        flash(_('Sender "%(label)s" failed: %(error)s', label=sender.label, error=err or 'Unknown error'), 'danger')

    return redirect(url_for('admin.admin_emails', tab='settings'))


@admin.route('/admin/emails/senders/<int:sender_id>/delete', methods=['POST'])
@login_required
def delete_email_sender(sender_id):
    """Remove a backup sender from the failover pool (never removes the last sender)."""
    if not current_user.is_admin:
        abort(403)

    if EmailSenderAccount.query.count() <= 1:
        flash(_('You must keep at least one email sender account.'), 'warning')
        return redirect(url_for('admin.admin_emails', tab='settings'))

    sender = EmailSenderAccount.query.get_or_404(sender_id)
    try:
        EmailLog.query.filter_by(sender_account_id=sender.id).update({'sender_account_id': None}, synchronize_session=False)
        s_label = sender.label
        s_id = sender.id
        db.session.delete(sender)
        log_admin_audit(
            'email_sender_deleted',
            target_type='email_sender',
            target_id=s_id,
            summary=f'Removed email sender "{s_label}"',
        )
        db.session.commit()
        flash(_('Removed sender "%(label)s" from pool.', label=s_label), 'info')
    except Exception as e:
        db.session.rollback()
        flash(_('Error removing sender: %(error)s', error=str(e)), 'danger')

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


def _parse_conditions_from_form(form_data):
    """Parse structured IF conditions from dynamic arrays or JSON input safely."""
    valid_ops = {op[0] for op in OPERATOR_DEFINITIONS}
    raw_json = (form_data.get('conditions_json') or '').strip()
    if raw_json:
        try:
            loaded = json.loads(raw_json)
            if isinstance(loaded, list):
                cleaned = []
                for item in loaded:
                    if not isinstance(item, dict):
                        continue
                    f_name = (item.get('field') or '').strip()[:60]
                    op = (item.get('op') or 'eq').strip()
                    if op not in valid_ops:
                        op = 'eq'
                    val = str(item.get('value') if item.get('value') is not None else '')[:200]
                    if f_name:
                        cleaned.append({'field': f_name, 'op': op, 'value': val})
                return cleaned
        except Exception:
            pass

    fields = form_data.getlist('cond_field')
    ops = form_data.getlist('cond_op')
    vals = form_data.getlist('cond_value')
    conditions = []
    for idx, f_raw in enumerate(fields):
        f_name = (f_raw or '').strip()[:60]
        if not f_name:
            continue
        op = (ops[idx] if idx < len(ops) else 'eq').strip()
        if op not in valid_ops:
            op = 'eq'
        val = (vals[idx] if idx < len(vals) else '').strip()[:200]
        conditions.append({'field': f_name, 'op': op, 'value': val})
    return conditions


@admin.route('/admin/emails/rules/create', methods=['POST'])
@login_required
def create_automation_rule():
    """Create a custom Admin IF-This-Then-Notify/Email AutomationRule."""
    if not current_user.is_admin:
        abort(403)

    name = (request.form.get('name') or '').strip()[:150]
    trigger_event = (request.form.get('trigger_event') or '').strip()
    match_mode = (request.form.get('match_mode') or 'all').strip().lower()
    if match_mode not in ('all', 'any'):
        match_mode = 'all'

    action_channels = (request.form.get('action_channels') or 'both').strip().lower()
    if action_channels not in ('email', 'in_app', 'both'):
        action_channels = 'both'

    recipient_target = (request.form.get('recipient_target') or 'all_admins').strip().lower()
    if recipient_target not in ('actor', 'subject_teachers', 'all_admins', 'all_teachers', 'custom_email'):
        recipient_target = 'all_admins'

    subject_en = (request.form.get('subject_en') or '').strip()[:200]
    body_en = (request.form.get('body_en') or '').strip()[:5000]
    subject_ku = (request.form.get('subject_ku') or '').strip()[:200] or None
    body_ku = (request.form.get('body_ku') or '').strip()[:5000] or None

    if not name or trigger_event not in TRIGGER_DEFINITIONS or not subject_en or not body_en:
        flash(_('Rule name, valid trigger, English subject, and English body are required.'), 'danger')
        return redirect(url_for('admin.admin_emails', tab='rules'))

    conditions = _parse_conditions_from_form(request.form)
    cooldown_raw = request.form.get('cooldown_minutes', type=int) or 0

    is_crit_raw = bool(request.form.get('is_critical'))
    deliv_mode = (request.form.get('delivery_mode') or 'queue').strip().lower()
    if deliv_mode not in ('queue', 'immediate'):
        deliv_mode = 'queue'

    rule = AutomationRule(
        name=name,
        description=(request.form.get('description') or '').strip()[:500] or None,
        trigger_event=trigger_event,
        match_mode=match_mode,
        conditions_json=json.dumps(conditions),
        action_channels=action_channels,
        recipient_target=recipient_target,
        custom_recipients=(request.form.get('custom_recipients') or '').strip()[:1000] or None,
        subject_en=subject_en,
        subject_ku=subject_ku,
        body_en=body_en,
        body_ku=body_ku,
        is_critical=is_crit_raw,
        cooldown_minutes=max(0, min(10080, cooldown_raw)),
        is_enabled=bool(request.form.get('is_enabled')),
        delivery_mode=deliv_mode,
        is_preset=False,
        created_by_id=current_user.id,
    )
    try:
        db.session.add(rule)
        db.session.flush()
        log_admin_audit(
            'automation_rule_created',
            target_type='automation_rule',
            target_id=rule.id,
            summary=f'Created automation rule "{rule.name}" ({rule.trigger_event})',
        )
        db.session.commit()
        flash(_('Automation rule "%(name)s" created.', name=rule.name), 'success')
    except Exception as e:
        db.session.rollback()
        flash(_('Error creating rule: %(error)s', error=str(e)), 'danger')

    return redirect(url_for('admin.admin_emails', tab='rules'))


@admin.route('/admin/emails/rules/<int:rule_id>/update', methods=['POST'])
@login_required
def update_automation_rule(rule_id):
    """Edit an existing AutomationRule cleanly."""
    if not current_user.is_admin:
        abort(403)

    rule = AutomationRule.query.get_or_404(rule_id)
    name = (request.form.get('name') or rule.name).strip()[:150]
    trigger_event = (request.form.get('trigger_event') or rule.trigger_event).strip()
    match_mode = (request.form.get('match_mode') or rule.match_mode).strip().lower()
    action_channels = (request.form.get('action_channels') or rule.action_channels).strip().lower()
    recipient_target = (request.form.get('recipient_target') or rule.recipient_target).strip().lower()
    subject_en = (request.form.get('subject_en') or '').strip()[:200]
    body_en = (request.form.get('body_en') or '').strip()[:5000]

    if not name or trigger_event not in TRIGGER_DEFINITIONS or not subject_en or not body_en:
        flash(_('Rule name, valid trigger, English subject, and English body are required.'), 'danger')
        return redirect(url_for('admin.admin_emails', tab='rules'))

    rule.name = name
    rule.description = (request.form.get('description') or '').strip()[:500] or None
    rule.trigger_event = trigger_event
    rule.match_mode = match_mode if match_mode in ('all', 'any') else 'all'
    if 'conditions_present' in request.form or 'cond_field' in request.form or 'conditions_json' in request.form:
        rule.conditions_json = json.dumps(_parse_conditions_from_form(request.form))
    rule.action_channels = action_channels if action_channels in ('email', 'in_app', 'both') else 'both'
    rule.recipient_target = (
        recipient_target if recipient_target in ('actor', 'subject_teachers', 'all_admins', 'all_teachers', 'custom_email')
        else 'all_admins'
    )
    rule.custom_recipients = (request.form.get('custom_recipients') or '').strip()[:1000] or None
    rule.subject_en = subject_en
    rule.subject_ku = (request.form.get('subject_ku') or '').strip()[:200] or None
    rule.body_en = body_en
    rule.body_ku = (request.form.get('body_ku') or '').strip()[:5000] or None
    rule.is_critical = bool(request.form.get('is_critical'))
    rule.cooldown_minutes = max(0, min(10080, request.form.get('cooldown_minutes', type=int) or 0))
    rule.is_enabled = bool(request.form.get('is_enabled'))
    if 'delivery_mode' in request.form:
        d_mode = (request.form.get('delivery_mode') or 'queue').strip().lower()
        if d_mode in ('queue', 'immediate'):
            rule.delivery_mode = d_mode

    try:
        log_admin_audit(
            'automation_rule_updated',
            target_type='automation_rule',
            target_id=rule.id,
            summary=f'Updated automation rule "{rule.name}"',
        )
        db.session.commit()
        flash(_('Updated rule "%(name)s".', name=rule.name), 'success')
    except Exception as e:
        db.session.rollback()
        flash(_('Error updating rule: %(error)s', error=str(e)), 'danger')

    return redirect(url_for('admin.admin_emails', tab='rules'))


@admin.route('/admin/emails/rules/<int:rule_id>/toggle', methods=['POST'])
@login_required
def toggle_automation_rule(rule_id):
    """Enable or disable an AutomationRule in one click."""
    if not current_user.is_admin:
        abort(403)

    rule = AutomationRule.query.get_or_404(rule_id)
    try:
        rule.is_enabled = not bool(rule.is_enabled)
        log_admin_audit(
            'automation_rule_toggled',
            target_type='automation_rule',
            target_id=rule.id,
            summary=f'{"Enabled" if rule.is_enabled else "Paused"} automation rule "{rule.name}"',
        )
        db.session.commit()
    except Exception:
        db.session.rollback()
        flash(_('Could not update the rule. Please try again.'), 'danger')
        return redirect(url_for('admin.admin_emails', tab='rules'))
    flash(
        _('Rule "%(name)s" enabled.', name=rule.name) if rule.is_enabled
        else _('Rule "%(name)s" paused.', name=rule.name),
        'info'
    )
    return redirect(url_for('admin.admin_emails', tab='rules'))


@admin.route('/admin/emails/rules/<int:rule_id>/delete', methods=['POST'])
@login_required
def delete_automation_rule(rule_id):
    """Delete an AutomationRule permanently."""
    if not current_user.is_admin:
        abort(403)

    rule = AutomationRule.query.get_or_404(rule_id)
    r_name = rule.name
    r_id = rule.id
    try:
        db.session.delete(rule)
        log_admin_audit(
            'automation_rule_deleted',
            target_type='automation_rule',
            target_id=r_id,
            summary=f'Deleted automation rule "{r_name}"',
        )
        db.session.commit()
    except Exception:
        db.session.rollback()
        flash(_('Could not delete the rule. Please try again.'), 'danger')
        return redirect(url_for('admin.admin_emails', tab='rules'))
    flash(_('Deleted rule "%(name)s".', name=r_name), 'info')
    return redirect(url_for('admin.admin_emails', tab='rules'))


@admin.route('/admin/emails/rules/<int:rule_id>/simulate', methods=['POST'])
@login_required
def simulate_automation_rule(rule_id):
    """Dry-run simulator: evaluate conditions & preview messages WITHOUT sending or logging."""
    if not current_user.is_admin:
        abort(403)

    rule = AutomationRule.query.get_or_404(rule_id)
    trig_def = TRIGGER_DEFINITIONS.get(rule.trigger_event, {})
    sample_payload = dict(trig_def.get('sample_payload') or {})

    body_data = request.get_json(silent=True) or {}
    if isinstance(body_data, dict):
        override = body_data.get('payload') if isinstance(body_data.get('payload'), dict) else body_data
        sample_payload.update(override)

    result = emit_event(rule.trigger_event, payload=sample_payload, dry_run_rule=rule)
    return jsonify(status='ok', rule_name=rule.name, payload_used=sample_payload, simulation=result)


@admin.route('/admin/emails/rules/simulate-draft', methods=['POST'])
@login_required
def simulate_automation_draft():
    """Dry-run simulator for unsaved draft rules in the Create Builder (zero DB/email side effects)."""
    if not current_user.is_admin:
        abort(403)

    body_data = request.get_json(silent=True) or {}
    rule_data = body_data.get('rule') if isinstance(body_data.get('rule'), dict) else body_data
    draft_rule = build_draft_rule_from_data(rule_data)
    trig_def = TRIGGER_DEFINITIONS.get(draft_rule.trigger_event, {})
    sample_payload = dict(trig_def.get('sample_payload') or {})

    if isinstance(body_data, dict) and isinstance(body_data.get('payload'), dict):
        sample_payload.update(body_data['payload'])

    result = emit_event(draft_rule.trigger_event, payload=sample_payload, dry_run_rule=draft_rule)
    return jsonify(status='ok', rule_name=draft_rule.name, payload_used=sample_payload, simulation=result)


@admin.route('/admin/emails/rules/send-test-email', methods=['POST'])
@login_required
def send_rule_preview_email():
    """Send a single live preview email ONLY to the logged-in admin (never rule recipients)."""
    if not current_user.is_admin:
        abort(403)

    email_ok, clean_admin_email, email_err = validate_real_email(current_user.email or '', check_mx=False)
    if not email_ok or not clean_admin_email:
        return jsonify(
            status='error',
            message=email_err or _('Your admin account has no valid email address configured.'),
        ), 400

    body_data = request.get_json(silent=True) or {}
    rule_id = body_data.get('rule_id')
    if rule_id:
        rule = AutomationRule.query.get_or_404(int(rule_id))
    else:
        rule_data = body_data.get('rule') if isinstance(body_data.get('rule'), dict) else body_data
        rule = build_draft_rule_from_data(rule_data)

    trig_def = TRIGGER_DEFINITIONS.get(rule.trigger_event, {})
    sample_payload = dict(trig_def.get('sample_payload') or {})
    if isinstance(body_data.get('payload'), dict):
        sample_payload.update(body_data['payload'])

    chosen_lang = (body_data.get('lang') or current_user.preferred_lang or 'en').strip().lower()
    if chosen_lang not in ('en', 'ku'):
        chosen_lang = 'en'

    sim = emit_event(rule.trigger_event, payload=sample_payload, dry_run_rule=rule)
    preview_block = sim.get('preview_ku') if chosen_lang == 'ku' else sim.get('preview_en')
    preview_block = preview_block or sim.get('preview_en') or {}
    subj = (preview_block.get('subject') or rule.subject_en or 'Rule Preview').strip()
    body = preview_block.get('body') or rule.body_en or ''

    import html as _html
    direction = 'rtl' if chosen_lang == 'ku' else 'ltr'
    escaped_body = _html.escape(body).replace('\n', '<br>')
    html_body = (
        f'<div dir="{direction}" style="font-family: Arial, sans-serif; line-height: 1.7; '
        f'max-width: 600px; margin: 0 auto; padding: 20px; border: 1px solid #e5e7eb; border-radius: 8px;">'
        f'<div style="font-size: 12px; color: #6b7280; margin-bottom: 10px;">'
        f'Dry-Run Rule Preview &mdash; Sent ONLY to Admin ({_html.escape(clean_admin_email)})'
        f'</div>{escaped_body}</div>'
    )

    sent, err_msg = send_email(
        clean_admin_email,
        f'[PREVIEW] {subj}'[:200],
        body,
        html_body=html_body,
        template_key=f'rule_preview_{rule.id or "draft"}',
        category='essential',
        lang=chosen_lang,
        allow_queue_fallback=False,
    )
    if sent:
        log_admin_audit(
            'automation_rule_preview_emailed',
            target_type='automation_rule',
            target_id=rule.id or None,
            summary=f'Sent dry-run preview of "{rule.name}" ONLY to admin {clean_admin_email} ({chosen_lang})',
        )
        db.session.commit()
        return jsonify(status='ok', recipient=clean_admin_email, lang=chosen_lang), 200
    return jsonify(status='error', message=err_msg or _('Failed to send preview email.')), 500


@admin.route('/admin/emails/queue/process-now', methods=['POST'])
@login_required
def admin_process_email_queue():
    """Manually trigger immediate processing of queued EmailQueueJob rows."""
    if not current_user.is_admin:
        abort(403)

    stats = process_email_queue(batch_size=50)
    log_admin_audit(
        'email_queue_processed',
        target_type='email_queue',
        summary=(
            f"Manually processed queue: processed={stats['processed']}, "
            f"sent={stats['sent']}, retried={stats['retried']}, dead_letter={stats['dead_letter']}"
        ),
    )
    db.session.commit()
    flash(
        _('Queue run complete: %(processed)s checked, %(sent)s sent, %(retried)s retrying, %(dead)s dead-letter.',
          processed=stats['processed'], sent=stats['sent'], retried=stats['retried'], dead=stats['dead_letter']),
        'success' if stats['dead_letter'] == 0 else 'warning'
    )
    next_tab = request.args.get('next_tab', 'logs')
    if next_tab not in ('logs', 'queue'):
        next_tab = 'logs'
    return redirect(url_for('admin.admin_emails', tab=next_tab, q_status=request.args.get('q_status', 'all')))


@admin.route('/admin/emails/queue/retry-failed', methods=['POST'])
@login_required
def admin_retry_dead_letter_queue():
    """Re-queue all dead-letter jobs back to pending and process a fresh batch."""
    if not current_user.is_admin:
        abort(403)

    reset_count = retry_dead_letter_jobs()
    log_admin_audit(
        'email_queue_retried',
        target_type='email_queue',
        summary=f'Re-queued {reset_count} dead-letter email job(s) to pending.',
    )
    db.session.commit()
    flash(_('Re-queued %(count)s dead-letter job(s) to pending.', count=reset_count), 'info')
    next_tab = request.args.get('next_tab', 'logs')
    if next_tab not in ('logs', 'queue'):
        next_tab = 'logs'
    return redirect(url_for('admin.admin_emails', tab=next_tab, q_status='pending'))


@admin.route('/admin/emails/queue/policy', methods=['POST'])
@login_required
def admin_save_email_queue_policy():
    """Save Admin controls for Queue Automation (Auto-Drain vs Manual) & Per-Specific-Email / Per-Rule Routing."""
    if not current_user.is_admin:
        abort(403)

    settings = get_email_settings()
    settings.queue_auto_process = bool(request.form.get('queue_auto_process'))

    # Start from current saved policy so partial/legacy or per-template posts preserve other settings cleanly
    new_policy = get_template_queue_policy(settings)
    for cat_key in DEFAULT_QUEUE_POLICY:
        if f'policy_{cat_key}' in request.form:
            c_val = (request.form.get(f'policy_{cat_key}') or 'queue').strip().lower()
            if c_val in ('queue', 'immediate'):
                new_policy[cat_key] = c_val

    for tpl_key in DEFAULT_TEMPLATE_QUEUE_POLICY:
        if f'policy_tpl_{tpl_key}' in request.form:
            val = (request.form.get(f'policy_tpl_{tpl_key}') or DEFAULT_TEMPLATE_QUEUE_POLICY[tpl_key]).strip().lower()
            new_policy[tpl_key] = val if val in ('queue', 'immediate') else DEFAULT_TEMPLATE_QUEUE_POLICY[tpl_key]
    settings.queue_policy_json = json.dumps(new_policy)

    # Save individual IF-THEN AutomationRule delivery_mode toggles if present
    for r in AutomationRule.query.all():
        r_key = f'rule_mode_{r.id}'
        if r_key in request.form:
            r_val = (request.form.get(r_key) or 'queue').strip().lower()
            if r_val in ('queue', 'immediate'):
                r.delivery_mode = r_val

    try:
        log_admin_audit(
            'email_queue_policy_updated',
            target_type='email_settings',
            target_id=settings.id,
            summary=f'Updated per-email queue control (auto_process={settings.queue_auto_process})',
        )
        db.session.commit()
        flash(_('Email Queue automation & per-email routing policy saved.'), 'success')
    except Exception as e:
        db.session.rollback()
        flash(_('Error saving queue policy: %(error)s', error=str(e)), 'danger')
    return redirect(url_for('admin.admin_emails', tab='queue'))


# ==============================================================================
# SERVER ERROR TRACKER & SECURITY AUDIT LOGS (v0.9.4)
# ==============================================================================

@admin.route('/admin/errors')
@login_required
def admin_errors():
    """Dedicated Admin bug tracker displaying captured 500 server crashes and user explanations."""
    if not current_user.is_admin:
        abort(403)

    status_filter = (request.args.get('status') or '').strip().lower()
    query = ErrorReport.query
    if status_filter in ('open', 'investigating', 'resolved'):
        query = query.filter_by(status=status_filter)

    reports = query.order_by(ErrorReport.created_at.desc(), ErrorReport.id.desc()).limit(100).all()
    open_count = ErrorReport.query.filter(ErrorReport.status.in_(['open', 'investigating'])).count()
    return render_template(
        'admin/errors.html',
        reports=reports,
        status_filter=status_filter,
        open_count=open_count,
    )


@admin.route('/admin/errors/<int:err_id>/status', methods=['POST'])
@login_required
def update_error_status(err_id):
    """Update status/admin note of an ErrorReport and optionally notify the user who reported it."""
    if not current_user.is_admin:
        abort(403)

    report = ErrorReport.query.get_or_404(err_id)
    new_status = (request.form.get('status') or 'open').strip().lower()
    if new_status not in ('open', 'investigating', 'resolved'):
        abort(400)

    admin_note = (request.form.get('admin_note') or '').strip()[:2000] or None
    notify_reporter = bool(request.form.get('notify_reporter'))

    report.status = new_status
    report.admin_note = admin_note
    if new_status == 'resolved':
        report.resolved_by_id = current_user.id
        report.resolved_at = datetime.utcnow()

    try:
        log_admin_audit(
            'error_report_updated',
            target_type='error_report',
            target_id=report.id,
            summary=f'Updated error report {report.ref_code} status to {new_status}',
        )
        db.session.commit()
        if notify_reporter and new_status == 'resolved' and report.reporter_email:
            ok_addr, clean_addr, _err = validate_real_email(report.reporter_email, check_mx=False)
            if ok_addr:
                note_line = f"\nNote from Admin: {admin_note}" if admin_note else ''
                send_templated_email(
                    'error_resolved_notice',
                    clean_addr,
                    context={
                        'ref_code': report.ref_code,
                        'error_type': report.error_type,
                        'admin_note': note_line,
                    },
                    category='notification',
                )
        flash(_('Error report %(code)s updated to %(status)s.', code=report.ref_code, status=new_status), 'success')
    except Exception as e:
        db.session.rollback()
        flash(_('Error updating error report: %(error)s', error=str(e)), 'danger')

    return redirect(url_for('admin.admin_errors'))


@admin.route('/admin/errors/<int:err_id>/delete', methods=['POST'])
@login_required
def delete_error_report(err_id):
    """Delete an ErrorReport entry."""
    if not current_user.is_admin:
        abort(403)

    report = ErrorReport.query.get_or_404(err_id)
    try:
        db.session.delete(report)
        db.session.commit()
        flash(_('Error report deleted.'), 'info')
    except Exception as e:
        db.session.rollback()
        flash(_('Error deleting report: %(error)s', error=str(e)), 'danger')

    return redirect(url_for('admin.admin_errors'))


def _filtered_audit_query():
    """Build filtered AdminAuditLog query from request.args."""
    actor = (request.args.get('actor') or '').strip()
    action = (request.args.get('action') or '').strip()
    date_from = (request.args.get('date_from') or '').strip()
    date_to = (request.args.get('date_to') or '').strip()
    q = (request.args.get('q') or '').strip()

    query = AdminAuditLog.query
    if actor:
        query = query.filter(AdminAuditLog.actor_name == actor)
    if action:
        query = query.filter(AdminAuditLog.action_type == action)
    if date_from:
        try:
            dt_from = datetime.strptime(date_from, '%Y-%m-%d')
            query = query.filter(AdminAuditLog.created_at >= dt_from)
        except ValueError:
            pass
    if date_to:
        try:
            dt_to = datetime.strptime(date_to, '%Y-%m-%d').replace(hour=23, minute=59, second=59)
            query = query.filter(AdminAuditLog.created_at <= dt_to)
        except ValueError:
            pass
    if q:
        like_pat = f'%{q}%'
        query = query.filter(
            or_(
                AdminAuditLog.summary.ilike(like_pat),
                AdminAuditLog.actor_name.ilike(like_pat),
                AdminAuditLog.action_type.ilike(like_pat),
                AdminAuditLog.target_type.ilike(like_pat),
                AdminAuditLog.target_id.ilike(like_pat),
            )
        )
    return query, {
        'actor': actor,
        'action': action,
        'date_from': date_from,
        'date_to': date_to,
        'q': q,
    }


@admin.route('/admin/security')
@login_required
def admin_security():
    """2-Tab Security & Immutable Admin Audit Log Center."""
    if not current_user.is_admin:
        abort(403)

    active_tab = (request.args.get('tab') or 'security').strip().lower()
    if active_tab not in ('security', 'audit'):
        active_tab = 'security'

    event_filter = (request.args.get('event') or '').strip()
    sec_query = SecurityLog.query
    if event_filter:
        sec_query = sec_query.filter_by(event_type=event_filter)
    logs = sec_query.order_by(SecurityLog.created_at.desc(), SecurityLog.id.desc()).limit(200).all()
    event_types = sorted({
        r[0] for r in db.session.query(SecurityLog.event_type).distinct().all() if r[0]
    })

    audit_query, audit_filters = _filtered_audit_query()
    page_num = max(1, request.args.get('page', 1, type=int) or 1)
    audit_pagination = audit_query.order_by(
        AdminAuditLog.created_at.desc(), AdminAuditLog.id.desc()
    ).paginate(page=page_num, per_page=50, error_out=False)

    audit_actors = sorted({
        r[0] for r in db.session.query(AdminAuditLog.actor_name).distinct().all() if r[0]
    })
    audit_actions = sorted({
        r[0] for r in db.session.query(AdminAuditLog.action_type).distinct().all() if r[0]
    })

    return render_template(
        'admin/security.html',
        active_tab=active_tab,
        logs=logs,
        event_filter=event_filter,
        event_types=event_types,
        audit_logs=audit_pagination.items,
        audit_pagination=audit_pagination,
        audit_filters=audit_filters,
        audit_actors=audit_actors,
        audit_actions=audit_actions,
    )


@admin.route('/admin/security/audit/export')
@login_required
def export_admin_audit():
    """Export filtered immutable AdminAuditLog entries as UTF-8-SIG CSV."""
    if not current_user.is_admin:
        abort(403)

    audit_query, _filters = _filtered_audit_query()
    rows = audit_query.order_by(AdminAuditLog.created_at.desc(), AdminAuditLog.id.desc()).all()

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(['ID', 'Timestamp_UTC', 'Actor', 'Actor_Email', 'Action', 'Target_Type', 'Target_ID', 'Summary', 'IP_Address'])
    for r in rows:
        writer.writerow([
            r.id,
            r.created_at.strftime('%Y-%m-%d %H:%M:%S') if r.created_at else '',
            r.actor_name or '',
            r.actor_email or '',
            r.action_type or '',
            r.target_type or '',
            r.target_id or '',
            r.summary or '',
            r.ip_address or '',
        ])

    return Response(
        '\ufeff' + buf.getvalue(),
        mimetype='text/csv; charset=utf-8',
        headers={'Content-Disposition': 'attachment; filename=admin_audit_log.csv'},
    )


@admin.route('/admin/security/clear', methods=['POST'])
@login_required
def clear_security_logs():
    """Clear stored SecurityLog entries and record the purge."""
    if not current_user.is_admin:
        abort(403)

    try:
        deleted = db.session.query(SecurityLog).delete()
        log_admin_audit(
            'security_logs_cleared',
            target_type='security_log',
            summary=f'Cleared {deleted} SecurityLog entries',
        )
        db.session.commit()
        log_security_event('security_log_cleared', current_user.username, current_user.email, f'Cleared {deleted} log(s).')
        flash(_('Cleared %(count)s security log entry(s).', count=deleted), 'info')
    except Exception as e:
        db.session.rollback()
        flash(_('Error clearing security logs: %(error)s', error=str(e)), 'danger')

    return redirect(url_for('admin.admin_security'))


@admin.route('/admin/health')
@login_required
def admin_health():
    """Admin-only In-App Health & Diagnostics Panel."""
    if not current_user.is_admin:
        abort(403)

    health = collect_system_health()
    return render_template('admin/health.html', health=health)


@admin.route('/admin/health/clear-cooldowns', methods=['POST'])
@login_required
def clear_sender_cooldowns():
    """Reset active SMTP/Email sender cooldowns immediately."""
    if not current_user.is_admin:
        abort(403)

    try:
        updated = EmailSenderAccount.query.filter(
            EmailSenderAccount.cooldown_until.isnot(None)
        ).update({'cooldown_until': None, 'last_error': None}, synchronize_session=False)
        log_admin_audit(
            'sender_cooldowns_cleared',
            target_type='email_sender',
            summary=f'Cleared active cooldowns on {updated} email sender(s)',
        )
        db.session.commit()
        flash(_('Cleared cooldowns on %(count)s email sender(s).', count=updated), 'success')
    except Exception as e:
        db.session.rollback()
        flash(_('Error clearing sender cooldowns: %(error)s', error=str(e)), 'danger')

    return redirect(url_for('admin.admin_health'))


# ==============================================================================
# ACADEMIC DEPARTMENTS MANAGEMENT & EDITOR (Admin Only — v1.1.0)
# ==============================================================================

@admin.route('/admin/departments', methods=['GET', 'POST'])
@login_required
def admin_departments():
    """Admin-only Department Directory & Creator."""
    if not current_user.is_admin:
        abort(403)

    if request.method == 'POST':
        name_en = (request.form.get('name_en') or '').strip()[:100]
        name_ku = (request.form.get('name_ku') or '').strip()[:100] or None
        desc_en = (request.form.get('description_en') or '').strip() or None
        desc_ku = (request.form.get('description_ku') or '').strip() or None

        if not name_en:
            flash(_('Department English Name is required.'), 'danger')
            return redirect(url_for('admin.admin_departments'))

        if Department.query.filter(func.lower(Department.name_en) == name_en.lower()).first():
            flash(_('A department named "%(name)s" already exists.', name=name_en), 'danger')
            return redirect(url_for('admin.admin_departments'))

        dept = Department(
            name_en=name_en,
            name_ku=name_ku,
            description_en=desc_en,
            description_ku=desc_ku,
        )
        try:
            db.session.add(dept)
            db.session.flush()
            log_admin_audit(
                'department_created',
                target_type='department',
                target_id=dept.id,
                summary=f'Created department "{dept.name_en}"',
            )
            db.session.commit()
            flash(_('Department "%(name)s" created.', name=dept.name_en), 'success')
        except Exception as e:
            db.session.rollback()
            flash(_('Error creating department: %(error)s', error=str(e)), 'danger')
        return redirect(url_for('admin.admin_departments'))

    departments = Department.query.order_by(Department.name_en.asc()).all()
    dept_cards = []
    for d in departments:
        teachers = User.query.filter_by(department_id=d.id).order_by(User.username.asc()).all()
        t_ids = [t.id for t in teachers]
        students_cnt = Student.query.filter_by(is_student=True, department_id=d.id).count()
        co_sub_ids = {
            r[0] for r in SubjectTeacher.query.with_entities(SubjectTeacher.subject_id)
            .filter(SubjectTeacher.teacher_id.in_(t_ids)).all()
        } if t_ids else set()
        subj_q = Subject.query.filter(
            (Subject.department_id == d.id)
            | (Subject.teacher_id.in_(t_ids) if t_ids else False)
            | (Subject.id.in_(list(co_sub_ids)) if co_sub_ids else False)
        )
        dept_cards.append({
            'dept': d,
            'teachers_count': len(teachers),
            'students_count': students_cnt,
            'subjects_count': subj_q.count(),
        })
    return render_template('admin/departments.html', dept_cards=dept_cards)


@admin.route('/admin/departments/<int:dept_id>', methods=['GET', 'POST'])
@login_required
def admin_department_editor(dept_id):
    """Admin-only Department Editor with cascade update to all Teachers, Students, and Subjects."""
    if not current_user.is_admin:
        abort(403)

    dept = Department.query.get_or_404(dept_id)
    if request.method == 'POST':
        new_en = (request.form.get('name_en') or '').strip()[:100]
        new_ku = (request.form.get('name_ku') or '').strip()[:100] or None
        new_desc_en = (request.form.get('description_en') or '').strip() or None
        new_desc_ku = (request.form.get('description_ku') or '').strip() or None

        if not new_en:
            flash(_('Department English Name is required.'), 'danger')
            return redirect(url_for('admin.admin_department_editor', dept_id=dept.id))

        dup = Department.query.filter(func.lower(Department.name_en) == new_en.lower(), Department.id != dept.id).first()
        if dup:
            flash(_('Another department named "%(name)s" already exists.', name=new_en), 'danger')
            return redirect(url_for('admin.admin_department_editor', dept_id=dept.id))

        old_en = dept.name_en
        dept.name_en = new_en
        dept.name_ku = new_ku
        dept.description_en = new_desc_en
        dept.description_ku = new_desc_ku
        try:
            updated_students = cascade_department_rename(dept)
            log_admin_audit(
                'department_updated',
                target_type='department',
                target_id=dept.id,
                summary=f'Updated department "{old_en}" -> "{dept.name_en}" (cascaded to {updated_students} students)',
            )
            db.session.commit()
            flash(_('Department updated and cascaded to %(count)d student(s).', count=updated_students), 'success')
        except Exception as e:
            db.session.rollback()
            flash(_('Error updating department: %(error)s', error=str(e)), 'danger')
        return redirect(url_for('admin.admin_department_editor', dept_id=dept.id))

    teachers = User.query.filter_by(department_id=dept.id).order_by(User.username.asc()).all()
    other_teachers = User.query.filter(
        or_(User.department_id.is_(None), User.department_id != dept.id)
    ).order_by(User.username.asc()).all()

    students = Student.query.filter_by(is_student=True, department_id=dept.id).order_by(Student.name_en.asc()).all()
    other_students = Student.query.filter(
        Student.is_student.is_(True),
        or_(Student.department_id.is_(None), Student.department_id != dept.id),
    ).order_by(Student.name_en.asc()).all()

    t_ids = [t.id for t in teachers]
    co_sub_ids = {
        r[0] for r in SubjectTeacher.query.with_entities(SubjectTeacher.subject_id)
        .filter(SubjectTeacher.teacher_id.in_(t_ids)).all()
    } if t_ids else set()
    dept_subjects = Subject.query.filter(
        (Subject.department_id == dept.id)
        | (Subject.teacher_id.in_(t_ids) if t_ids else False)
        | (Subject.id.in_(list(co_sub_ids)) if co_sub_ids else False)
    ).order_by(Subject.name.asc()).all()
    dept_sub_ids = {s.id for s in dept_subjects}
    other_subjects = Subject.query.filter(Subject.id.notin_(list(dept_sub_ids)) if dept_sub_ids else True).order_by(Subject.name.asc()).all()

    return render_template(
        'admin/department_editor.html',
        dept=dept,
        teachers=teachers,
        other_teachers=other_teachers,
        students=students,
        other_students=other_students,
        dept_subjects=dept_subjects,
        other_subjects=other_subjects,
    )


@admin.route('/admin/departments/<int:dept_id>/assign-teacher', methods=['POST'])
@login_required
def admin_dept_assign_teacher(dept_id):
    if not current_user.is_admin:
        abort(403)
    dept = Department.query.get_or_404(dept_id)
    uid = request.form.get('user_id', type=int)
    teacher_obj = User.query.get_or_404(uid)
    teacher_obj.department_id = dept.id
    linked_cnt = sync_teacher_to_department_students(teacher_obj, dept.id)
    log_admin_audit(
        'department_member_assigned',
        target_type='department',
        target_id=dept.id,
        summary=f'Assigned teacher {teacher_obj.username} to department "{dept.name_en}" ({linked_cnt} student links synced)',
    )
    db.session.commit()
    flash(_('Assigned %(name)s to %(dept)s.', name=teacher_obj.username, dept=dept.name_en), 'success')
    return redirect(url_for('admin.admin_department_editor', dept_id=dept.id))


@admin.route('/admin/departments/<int:dept_id>/remove-teacher/<int:user_id>', methods=['POST'])
@login_required
def admin_dept_remove_teacher(dept_id, user_id):
    if not current_user.is_admin:
        abort(403)
    dept = Department.query.get_or_404(dept_id)
    u = User.query.get_or_404(user_id)
    if u.department_id == dept.id:
        u.department_id = None
        db.session.commit()
        flash(_('Unlinked %(name)s from %(dept)s.', name=u.username, dept=dept.name_en), 'info')
    return redirect(url_for('admin.admin_department_editor', dept_id=dept.id))


@admin.route('/admin/departments/<int:dept_id>/assign-student', methods=['POST'])
@login_required
def admin_dept_assign_student(dept_id):
    if not current_user.is_admin:
        abort(403)
    dept = Department.query.get_or_404(dept_id)
    sid = request.form.get('student_id', type=int)
    stu = Student.query.get_or_404(sid)
    stu.department_id = dept.id
    stu.department_en = dept.name_en
    stu.department_ku = dept.name_ku or dept.name_en
    added = sync_student_to_department_teachers(stu, dept.id, actor_user=current_user)
    log_admin_audit(
        'department_student_assigned',
        target_type='department',
        target_id=dept.id,
        summary=f'Moved student {stu.name_en} into "{dept.name_en}" (synced {len(added)} teacher(s))',
    )
    db.session.commit()
    flash(_('Assigned student %(name)s to %(dept)s.', name=stu.name_en, dept=dept.name_en), 'success')
    return redirect(url_for('admin.admin_department_editor', dept_id=dept.id))


@admin.route('/admin/departments/<int:dept_id>/remove-student/<int:student_id>', methods=['POST'])
@login_required
def admin_dept_remove_student(dept_id, student_id):
    if not current_user.is_admin:
        abort(403)
    dept = Department.query.get_or_404(dept_id)
    stu = Student.query.get_or_404(student_id)
    if stu.department_id == dept.id:
        stu.department_id = None
        db.session.commit()
        flash(_('Unlinked student %(name)s from %(dept)s.', name=stu.name_en, dept=dept.name_en), 'info')
    return redirect(url_for('admin.admin_department_editor', dept_id=dept.id))


@admin.route('/admin/departments/<int:dept_id>/assign-subject', methods=['POST'])
@login_required
def admin_dept_assign_subject(dept_id):
    if not current_user.is_admin:
        abort(403)
    dept = Department.query.get_or_404(dept_id)
    sub_id = request.form.get('subject_id', type=int)
    sub = Subject.query.get_or_404(sub_id)
    sub.department_id = dept.id
    db.session.commit()
    flash(_('Linked subject "%(sub)s" to %(dept)s.', sub=sub.name, dept=dept.name_en), 'success')
    return redirect(url_for('admin.admin_department_editor', dept_id=dept.id))


@admin.route('/admin/departments/<int:dept_id>/remove-subject/<int:subject_id>', methods=['POST'])
@login_required
def admin_dept_remove_subject(dept_id, subject_id):
    if not current_user.is_admin:
        abort(403)
    dept = Department.query.get_or_404(dept_id)
    sub = Subject.query.get_or_404(subject_id)
    if sub.department_id == dept.id:
        sub.department_id = None
        db.session.commit()
        flash(_('Unlinked subject "%(sub)s" from %(dept)s.', sub=sub.name, dept=dept.name_en), 'info')
    return redirect(url_for('admin.admin_department_editor', dept_id=dept.id))


@admin.route('/admin/departments/<int:dept_id>/delete', methods=['POST'])
@login_required
def delete_department(dept_id):
    if not current_user.is_admin:
        abort(403)
    dept = Department.query.get_or_404(dept_id)
    dname = dept.name_en
    try:
        User.query.filter_by(department_id=dept.id).update({'department_id': None}, synchronize_session=False)
        TeacherRequest.query.filter_by(department_id=dept.id).update({'department_id': None}, synchronize_session=False)
        Student.query.filter_by(department_id=dept.id).update({'department_id': None}, synchronize_session=False)
        Subject.query.filter_by(department_id=dept.id).update({'department_id': None}, synchronize_session=False)
        db.session.delete(dept)
        log_admin_audit(
            'department_deleted',
            target_type='department',
            target_id=dept_id,
            summary=f'Deleted department "{dname}" (members preserved and unlinked)',
        )
        db.session.commit()
        flash(_('Department "%(name)s" deleted cleanly. Teachers, Students, and Subjects were kept.', name=dname), 'success')
    except Exception as e:
        db.session.rollback()
        flash(_('Error deleting department: %(error)s', error=str(e)), 'danger')
    return redirect(url_for('admin.admin_departments'))

