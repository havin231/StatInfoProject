from datetime import date
from flask_wtf import FlaskForm
from flask_wtf.file import FileField, FileAllowed
from wtforms import StringField, PasswordField, SubmitField, BooleanField, TextAreaField, SelectField, DateField, IntegerField
from wtforms.validators import DataRequired, Email, Length, Optional, EqualTo, ValidationError
from flask_babel import lazy_gettext as _l


def validate_birth_date(form, field):
    """Ensure a birth date is realistic (not in the future, age between 5 and 120)."""
    if not field.data:
        return
    today = date.today()
    if field.data > today:
        raise ValidationError(_l('Birth date cannot be in the future.'))
    age = today.year - field.data.year - ((today.month, today.day) < (field.data.month, field.data.day))
    if age < 5 or age > 120:
        raise ValidationError(_l('Please enter a valid birth date (age must be between 5 and 120).'))

# ==========================================
# 1. AUTHENTICATION & SETUP
# ==========================================

class LoginForm(FlaskForm):
    """
    Form for staff/admin login.
    """
    email = StringField(_l('Email'), filters=[lambda x: x.strip() if isinstance(x, str) else x], validators=[DataRequired(), Email()])
    password = PasswordField(_l('Password'), validators=[DataRequired()])
    remember = BooleanField(_l('Remember Me'))
    submit = SubmitField(_l('Login'))

class SetupForm(FlaskForm):
    """
    Form for the initial system setup (creating the first Headmaster).
    """
    username = StringField(_l('Headmaster Name'), validators=[DataRequired(), Length(max=100)])
    email = StringField(_l('Email Address'), validators=[DataRequired(), Email(), Length(max=120)])
    password = PasswordField(_l('Password'), validators=[DataRequired(), Length(min=6)])
    confirm_password = PasswordField(_l('Confirm Password'), validators=[DataRequired(), EqualTo('password')])
    submit = SubmitField(_l('Create System Admin'))

# ==========================================
# 2. ADMIN & USER MANAGEMENT
# ==========================================

GENDER_CHOICES_OPTIONAL = [
    ('', _l('Prefer not to say / Optional')),
    ('male', _l('Male')),
    ('female', _l('Female')),
]

GENDER_CHOICES_REQUIRED = [
    ('', _l('Select Gender')),
    ('male', _l('Male')),
    ('female', _l('Female')),
]


class TeacherSignupForm(FlaskForm):
    """
    Form for Admins to create new staff accounts.
    """
    username = StringField(_l('Teacher Name'), validators=[DataRequired(), Length(max=100)])
    username_kurdish = StringField(_l('Teacher Name (Kurdish)'), validators=[Optional(), Length(max=100)])
    email = StringField(_l('Email'), validators=[DataRequired(), Email()])
    password = PasswordField(_l('Password'), validators=[DataRequired(), Length(min=6)])
    gender = SelectField(_l('Gender (Optional)'), choices=GENDER_CHOICES_OPTIONAL, validators=[Optional()])
    birth_date = DateField(_l('Birth Date (Optional)'), format='%Y-%m-%d', validators=[Optional(), validate_birth_date])
    bio = TextAreaField(_l('Bio (Optional)'), validators=[Optional(), Length(max=500)])
    bio_ku = TextAreaField(_l('Bio (Kurdish — Optional)'), validators=[Optional(), Length(max=500)])
    is_admin = BooleanField(_l('Grant Admin Access'))
    submit = SubmitField(_l('Create Account'))

class TeacherEditForm(FlaskForm):
    """
    Form for editing existing staff.
    """
    username = StringField(_l('Teacher Name'), validators=[DataRequired(), Length(max=100)])
    username_kurdish = StringField(_l('Teacher Name (Kurdish)'), validators=[Optional(), Length(max=100)])
    email = StringField(_l('Email'), filters=[lambda x: x.strip() if isinstance(x, str) else x], validators=[DataRequired(), Email()])
    password = PasswordField(_l('Reset Password (Optional)'), validators=[Optional(), Length(min=6)])
    gender = SelectField(_l('Gender (Optional)'), choices=GENDER_CHOICES_OPTIONAL, validators=[Optional()])
    birth_date = DateField(_l('Birth Date (Optional)'), format='%Y-%m-%d', validators=[Optional(), validate_birth_date])
    bio = TextAreaField(_l('Bio (Optional)'), validators=[Optional(), Length(max=500)])
    bio_ku = TextAreaField(_l('Bio (Kurdish — Optional)'), validators=[Optional(), Length(max=500)])
    is_admin = BooleanField(_l('Grant Admin Access'))
    show_name_on_subject = BooleanField(_l('Show my name on subject pages'))
    accept_student_messages = BooleanField(_l('Accept messages from students and guests'), default=True)
    email_notifications_enabled = BooleanField(_l('Receive Email Notifications'), default=True)
    email_digest_mode = SelectField(
        _l('Email Delivery Mode'),
        choices=[('instant', _l('Instant Emails')), ('daily', _l('Daily Digest Summary'))],
        default='instant',
        validators=[Optional()]
    )
    profile_public = BooleanField(_l('Make my teacher profile public'), default=True)
    profile_show_name = BooleanField(_l('Show my name on profile'), default=True)
    profile_show_bio = BooleanField(_l('Show my bio on profile'), default=True)
    profile_show_age = BooleanField(_l('Show my age on profile'), default=True)
    profile_show_gender = BooleanField(_l('Show my gender on profile'), default=True)
    submit = SubmitField(_l('Update Account'))

class TeacherProfileForm(FlaskForm):
    """
    Form for teachers (and admins) to edit their own profile from their dashboard.
    """
    username = StringField(_l('Full Name'), validators=[DataRequired(), Length(min=1, max=100)])
    username_kurdish = StringField(_l('Full Name (Kurdish)'), validators=[Optional(), Length(max=100)])
    email = StringField(_l('Email Address'), validators=[Optional(), Email(), Length(max=120)])
    gender = SelectField(_l('Gender (Optional)'), choices=GENDER_CHOICES_OPTIONAL, validators=[Optional()])
    birth_date = DateField(_l('Birth Date (Optional)'), format='%Y-%m-%d', validators=[Optional(), validate_birth_date])
    bio = TextAreaField(_l('Bio (Optional)'), validators=[Optional(), Length(max=500)])
    bio_ku = TextAreaField(_l('Bio (Kurdish — Optional)'), validators=[Optional(), Length(max=500)])
    accept_student_messages = BooleanField(_l('Accept messages from students and guests'), default=True)
    email_notifications_enabled = BooleanField(_l('Receive Notification Emails'), default=True)
    email_digest_mode = SelectField(
        _l('Email Delivery Mode'),
        choices=[('instant', _l('Instant Emails')), ('daily', _l('Daily Digest Summary'))],
        default='instant',
        validators=[Optional()]
    )
    profile_public = BooleanField(_l('Make my teacher profile public'), default=True)
    profile_show_name = BooleanField(_l('Show my name on profile'), default=True)
    profile_show_bio = BooleanField(_l('Show my bio on profile'), default=True)
    profile_show_age = BooleanField(_l('Show my age on profile'), default=True)
    profile_show_gender = BooleanField(_l('Show my gender on profile'), default=True)
    new_password = PasswordField(_l('New Password (Optional)'), validators=[Optional(), Length(min=6)])
    confirm_password = PasswordField(
        _l('Confirm New Password'),
        validators=[Optional(), EqualTo('new_password', message=_l('Passwords must match.'))]
    )
    submit = SubmitField(_l('Save Profile'))

class AdminMessageForm(FlaskForm):
    """
    Form for Admins to send a visually distinct notification message to teachers.
    """
    recipient_id = SelectField(_l('Send To'), coerce=int)
    title = StringField(_l('Message Subject'), validators=[DataRequired(), Length(min=1, max=200)])
    message = TextAreaField(_l('Message'), validators=[DataRequired(), Length(min=1, max=2000)])
    submit = SubmitField(_l('Send Message'))

# ==========================================
# 3. SITE CONTENT (CMS)
# ==========================================

class InfoPageForm(FlaskForm):
    """
    Form for editing static CMS pages such as 'About Us' and role-based Help guides.
    Uses Optional() on rich-text fields so TinyMCE hidden textareas never trigger
    silent HTML5 validation lockups or block saving partial/cleared guides.
    """
    title = StringField(_l('Page Title (English)'), default="About Us", validators=[DataRequired(), Length(max=200)])
    title_kurdish = StringField(_l('Page Title (Kurdish)'), validators=[Optional(), Length(max=200)])
    content = TextAreaField(_l('Page Content (English)'), validators=[Optional()])
    content_kurdish = TextAreaField(_l('Page Content (Kurdish)'), validators=[Optional()])
    submit = SubmitField(_l('Save Page'))


class FaqForm(FlaskForm):
    """
    Form for creating or editing a bilingual Frequently Asked Question (2 boxes: Question & Answer).
    """
    question = TextAreaField(_l('Question (English)'), validators=[Optional(), Length(max=2000)])
    question_kurdish = TextAreaField(_l('Question (Kurdish)'), validators=[Optional(), Length(max=2000)])
    answer = TextAreaField(_l('Answer (English)'), validators=[Optional(), Length(max=5000)])
    answer_kurdish = TextAreaField(_l('Answer (Kurdish)'), validators=[Optional(), Length(max=5000)])
    sort_order = IntegerField(_l('Display Order'), default=0, validators=[Optional()])
    submit = SubmitField(_l('Save FAQ'))

    def validate(self, extra_validators=None):
        ok = super().validate(extra_validators=extra_validators)
        q_ok = bool((self.question.data or '').strip() or (self.question_kurdish.data or '').strip())
        a_ok = bool((self.answer.data or '').strip() or (self.answer_kurdish.data or '').strip())
        if not q_ok:
            self.question.errors.append(_l('Please enter the question in English or Kurdish.'))
            ok = False
        if not a_ok:
            self.answer.errors.append(_l('Please enter the answer in English or Kurdish.'))
            ok = False
        return ok

# ==========================================
# 4. ACADEMIC CONTENT
# ==========================================

class SubjectForm(FlaskForm):
    """
    Form for creating/editing Subjects.
    """
    name = StringField(_l('Subject Name'), validators=[DataRequired(), Length(max=100)])
    name_kurdish = StringField(_l('Subject Name (Kurdish)'), validators=[Optional(), Length(max=100)])
    slug = StringField(_l('Unique Slug (e.g. math-101)'), validators=[DataRequired(), Length(max=100)])
    description = TextAreaField(_l('Description'), validators=[DataRequired()])
    description_kurdish = TextAreaField(_l('Description (Kurdish)'), validators=[Optional()])
    teacher_id = SelectField(_l('Assign Teacher'), coerce=int)
    submit = SubmitField(_l('Create Subject'))

class PageForm(FlaskForm):
    """
    Form for creating study materials (Lectures/Chapters).
    """
    subject_id = SelectField(_l('Select Subject'), coerce=int, validators=[DataRequired()])
    title = StringField(_l('Page Title'), validators=[DataRequired(), Length(max=200)])
    title_kurdish = StringField(_l('Page Title (Kurdish)'), validators=[Optional(), Length(max=200)])
    content_body = TextAreaField(_l('Content (English)'), validators=[DataRequired()])
    content_body_kurdish = TextAreaField(_l('Content (Kurdish)'), validators=[Optional()])
    submit = SubmitField(_l('Publish Content'))

class QuestionForm(FlaskForm):
    """
    Form for adding/editing a single bilingual question (English and/or Kurdish faces).
    """
    subject_id = SelectField(_l('Subject'), coerce=int, validators=[DataRequired()])
    page_id = SelectField(_l('Link to Specific Lecture (Optional)'), coerce=int)

    question_text = TextAreaField(_l('Question (English)'), validators=[Optional()])
    option_a = StringField(_l('Option A (English)'), validators=[Optional(), Length(max=200)])
    option_b = StringField(_l('Option B (English)'), validators=[Optional(), Length(max=200)])
    option_c = StringField(_l('Option C (English)'), validators=[Optional(), Length(max=200)])
    option_d = StringField(_l('Option D (English)'), validators=[Optional(), Length(max=200)])

    question_text_kurdish = TextAreaField(_l('Question (Kurdish)'), validators=[Optional()])
    option_a_kurdish = StringField(_l('Option A (Kurdish)'), validators=[Optional(), Length(max=200)])
    option_b_kurdish = StringField(_l('Option B (Kurdish)'), validators=[Optional(), Length(max=200)])
    option_c_kurdish = StringField(_l('Option C (Kurdish)'), validators=[Optional(), Length(max=200)])
    option_d_kurdish = StringField(_l('Option D (Kurdish)'), validators=[Optional(), Length(max=200)])

    correct_answer = SelectField(_l('Correct Answer'), choices=[('A', 'A'), ('B', 'B'), ('C', 'C'), ('D', 'D')], validators=[DataRequired()])

    submit = SubmitField(_l('Save Question'))

    def validate(self, extra_validators=None):
        ok = super().validate(extra_validators=extra_validators)
        en_ok = all([
            (self.question_text.data or '').strip(),
            (self.option_a.data or '').strip(),
            (self.option_b.data or '').strip(),
            (self.option_c.data or '').strip(),
            (self.option_d.data or '').strip(),
        ])
        ku_ok = all([
            (self.question_text_kurdish.data or '').strip(),
            (self.option_a_kurdish.data or '').strip(),
            (self.option_b_kurdish.data or '').strip(),
            (self.option_c_kurdish.data or '').strip(),
            (self.option_d_kurdish.data or '').strip(),
        ])
        if not en_ok and not ku_ok:
            self.question_text.errors.append(
                _l('Please fill out at least one complete language version (English or Kurdish) including all 4 options.')
            )
            return False
        return ok

# ==========================================
# 5. BULK IMPORT & RESOURCES
# ==========================================

class BulkImportForm(FlaskForm):
    """
    Form for uploading CSV or Excel files.
    """
    file = FileField(_l('Upload File (CSV or Excel)'), validators=[
        DataRequired(),
        FileAllowed(['csv', 'xlsx', 'xls'], _l('Tables only!'))
    ])
    submit = SubmitField(_l('Preview Data'))

class ResourceForm(FlaskForm):
    """
    Form for adding a single resource link to a page.
    """
    title = StringField(_l('Resource Title (e.g. Watch Video)'), validators=[DataRequired(), Length(max=100)])
    title_kurdish = StringField(_l('Resource Title (Kurdish)'), validators=[Optional(), Length(max=100)])
    link = StringField(_l('URL (Link)'), validators=[DataRequired(), Length(max=500)])
    submit = SubmitField(_l('Add Resource'))

# ==========================================
# 6. SYSTEM MANAGEMENT
# ==========================================

class CommandForm(FlaskForm):
    """
    NEW: Form for adding system commands to the admin cheat-sheet.
    """
    title = StringField(_l('Command Title (e.g. Reset DB)'), validators=[DataRequired(), Length(max=100)])
    title_kurdish = StringField(_l('Command Title (Kurdish)'), validators=[Optional(), Length(max=100)])
    command_text = TextAreaField(_l('Command Code'), validators=[DataRequired()])
    description = TextAreaField(_l('Description / When to use'), validators=[DataRequired()])
    description_kurdish = TextAreaField(_l('Description (Kurdish)'), validators=[Optional()])
    submit = SubmitField(_l('Save Command'))

class RestoreBackupForm(FlaskForm):
    """
    NEW: Form for the Full System Restore feature.
    Accepts only .zip files containing the raw CSV dumps.
    """
    backup_file = FileField(_l('Select Backup File (.zip)'), validators=[
        DataRequired(),
        FileAllowed(['zip'], _l('ZIP Archives Only!'))
    ])
    confirm_wipe = BooleanField(_l('I understand this will DELETE ALL CURRENT DATA'), validators=[DataRequired()])
    submit = SubmitField(_l('PERFORM FULL RESTORE'))

class WipeCleanForm(FlaskForm):
    """
    Form for wiping all data and creating a clean site.
    """
    confirm_wipe = BooleanField(_l('I understand this will DELETE ALL DATA permanently'), validators=[DataRequired()])
    submit = SubmitField(_l('WIPE EVERYTHING & START FRESH'))


class ToolForm(FlaskForm):
    """
    Form for adding external tool links.
    """
    title = StringField(_l('Tool Name'), validators=[DataRequired(), Length(max=100)])
    title_kurdish = StringField(_l('Tool Name (Kurdish)'), validators=[Optional(), Length(max=100)])
    link = StringField(_l('Tool URL (https://...)'), validators=[DataRequired(), Length(max=500)])
    description = TextAreaField(_l('Description'), validators=[Optional()])
    description_kurdish = TextAreaField(_l('Description (Kurdish)'), validators=[Optional()])
    submit = SubmitField(_l('Add Tool'))


class CommentForm(FlaskForm):
    """
    Public form for posting a comment on a lecture page.
    Requires name, email, birth date, and comment; personality info is optional.
    """
    author_name = StringField(_l('Your Name'), validators=[DataRequired(), Length(min=1, max=100)])
    author_email = StringField(_l('Your Email'), validators=[DataRequired(), Email(), Length(max=120)])
    author_birth_date = DateField(_l('Your Birth Date'), format='%Y-%m-%d', validators=[DataRequired(), validate_birth_date])
    personality_info = TextAreaField(_l('About You / Personality (Optional)'), validators=[Optional(), Length(max=500)])
    comment_text = TextAreaField(_l('Your Comment'), validators=[DataRequired(), Length(min=1, max=2000)])
    submit = SubmitField(_l('Post Comment'))


class CommentReplyForm(FlaskForm):
    """
    Form for Teachers & Admins to reply to a visitor's lecture comment.
    """
    comment_text = TextAreaField(_l('Your Reply'), validators=[DataRequired(), Length(min=1, max=2000)])
    submit = SubmitField(_l('Post Reply'))


class TeacherRequestForm(FlaskForm):
    """
    Public signup application form for prospective Teachers.
    """
    name_en = StringField(_l('Full Name (English)'), validators=[DataRequired(), Length(min=2, max=100)])
    name_ku = StringField(_l('Full Name (Kurdish)'), validators=[DataRequired(), Length(min=2, max=100)])
    email = StringField(_l('Email Address'), filters=[lambda x: x.strip() if isinstance(x, str) else x], validators=[DataRequired(), Email(), Length(max=120)])
    password = PasswordField(_l('Password'), validators=[DataRequired(), Length(min=6)])
    confirm_password = PasswordField(
        _l('Confirm Password'),
        validators=[DataRequired(), EqualTo('password', message=_l('Passwords must match.'))]
    )
    gender = SelectField(_l('Gender'), choices=GENDER_CHOICES_REQUIRED, validators=[DataRequired()])
    birth_date = DateField(_l('Birth Date'), format='%Y-%m-%d', validators=[DataRequired(), validate_birth_date])
    bio = TextAreaField(_l('Bio (English — Optional)'), validators=[Optional(), Length(max=500)])
    bio_ku = TextAreaField(_l('Bio (Kurdish — Optional)'), validators=[Optional(), Length(max=500)])
    reason = TextAreaField(_l('Why do you want to sign up as a teacher? (English)'), validators=[DataRequired(), Length(min=10, max=2000)])
    reason_ku = TextAreaField(_l('Why do you want to sign up as a teacher? (Kurdish — Optional)'), validators=[Optional(), Length(max=2000)])
    submit = SubmitField(_l('Submit Application'))


class TeacherToAdminMessageForm(FlaskForm):
    """
    Form allowing Teachers to send a direct message to Administrators.
    """
    title = StringField(_l('Subject'), validators=[DataRequired(), Length(min=1, max=200)])
    message = TextAreaField(_l('Message to Administrators'), validators=[DataRequired(), Length(min=1, max=2000)])
    submit = SubmitField(_l('Send to Admins'))


class StudentManageForm(FlaskForm):
    """
    Form for Teachers & Admins to create or edit a code-based Student/Guest record.
    """
    name_en = StringField(_l('Full Name (English)'), validators=[DataRequired(), Length(min=1, max=100)])
    name_ku = StringField(_l('Full Name (Kurdish)'), validators=[DataRequired(), Length(min=1, max=100)])
    email = StringField(_l('Email Address'), validators=[DataRequired(), Email(), Length(max=120)])
    birth_date = DateField(_l('Birth Date'), format='%Y-%m-%d', validators=[DataRequired(), validate_birth_date])
    gender = SelectField(_l('Gender'), choices=GENDER_CHOICES_REQUIRED, validators=[DataRequired()])
    department_en = StringField(_l('Department (English)'), validators=[Optional(), Length(max=100)])
    department_ku = StringField(_l('Department (Kurdish)'), validators=[Optional(), Length(max=100)])
    bio_en = TextAreaField(_l('Bio (English, Optional)'), validators=[Optional(), Length(max=1000)])
    bio_ku = TextAreaField(_l('Bio (Kurdish, Optional)'), validators=[Optional(), Length(max=1000)])
    submit = SubmitField(_l('Save Account'))


class PrivateExamCreateForm(FlaskForm):
    """Form to create a new auto-generated Hidden Exam / Quiz link."""
    title = StringField(_l('Hidden Exam Title (English)'), validators=[DataRequired(), Length(min=1, max=200)])
    title_kurdish = StringField(_l('Hidden Exam Title (Kurdish)'), validators=[Optional(), Length(max=200)])
    submit = SubmitField(_l('Create Exam & Generate Link'))


class EmailSettingsForm(FlaskForm):
    """Admin form to configure the outbound sender email and delivery provider."""
    provider = SelectField(
        _l('Email Delivery Provider'),
        choices=[
            ('brevo_api', _l('Brevo HTTP API (Recommended — Free & Works on PythonAnywhere Free)')),
            ('sendgrid_api', _l('SendGrid HTTP API (Works on PythonAnywhere Free)')),
            ('smtp', _l('SMTP Server (Gmail App Password / Custom SMTP)')),
            ('console', _l('Console / Simulation Only (Development / Testing)')),
        ],
        validators=[DataRequired()]
    )
    sender_email = StringField(_l('Sender Email Address ("From")'), validators=[DataRequired(), Email(), Length(max=120)])
    sender_name = StringField(_l('Sender Display Name'), validators=[DataRequired(), Length(max=100)])
    api_key = PasswordField(_l('API Key (Brevo / SendGrid — leave blank to keep existing)'), validators=[Optional(), Length(max=255)])
    smtp_host = StringField(_l('SMTP Host'), validators=[Optional(), Length(max=150)])
    smtp_port = IntegerField(_l('SMTP Port'), default=587, validators=[Optional()])
    smtp_username = StringField(_l('SMTP Username'), validators=[Optional(), Length(max=120)])
    smtp_password = PasswordField(_l('SMTP Password / App Password (leave blank to keep existing)'), validators=[Optional(), Length(max=255)])
    smtp_use_tls = BooleanField(_l('Use STARTTLS (Port 587)'), default=True)
    smtp_use_ssl = BooleanField(_l('Use SSL/TLS (Port 465)'), default=False)
    check_mx_records = BooleanField(_l('Verify Real Email Domain (DNS MX Check)'), default=True)
    require_email_verification = BooleanField(_l('Require 6-Digit Email Confirmation Code (OTP)'), default=True)
    quota_pause_threshold_pct = IntegerField(_l('Quota Protection Pause Threshold'), default=85, validators=[Optional()])
    submit = SubmitField(_l('Save Email Settings'))


class EmailTemplateForm(FlaskForm):
    """Admin form for editing an automated bilingual email template."""
    subject_en = StringField(_l('Subject (English)'), validators=[DataRequired(), Length(max=200)])
    subject_ku = StringField(_l('Subject (Kurdish)'), validators=[Optional(), Length(max=200)])
    body_en = TextAreaField(_l('Body (English)'), validators=[DataRequired(), Length(max=5000)])
    body_ku = TextAreaField(_l('Body (Kurdish)'), validators=[Optional(), Length(max=5000)])
    is_enabled = BooleanField(_l('Enable This Automated Email'), default=True)
    submit = SubmitField(_l('Save Template'))


class EmailSenderAccountForm(FlaskForm):
    """Admin form to add or edit a sender account in the failover pool."""
    label = StringField(_l('Account Label'), validators=[DataRequired(), Length(max=100)])
    priority = IntegerField(_l('Priority Order (1 = Primary)'), default=2, validators=[DataRequired()])
    provider = SelectField(
        _l('Email Delivery Provider'),
        choices=[
            ('brevo_api', _l('Brevo HTTP API (300/day Free)')),
            ('sendgrid_api', _l('SendGrid HTTP API')),
            ('smtp', _l('SMTP Server')),
            ('console', _l('Console / Simulation')),
        ],
        validators=[DataRequired()]
    )
    sender_email = StringField(_l('Sender Email Address'), validators=[DataRequired(), Email(), Length(max=120)])
    sender_name = StringField(_l('Sender Display Name'), default='StatInfoPRO', validators=[DataRequired(), Length(max=100)])
    api_key = PasswordField(_l('API Key'), validators=[Optional(), Length(max=255)])
    smtp_host = StringField(_l('SMTP Host'), validators=[Optional(), Length(max=150)])
    smtp_port = IntegerField(_l('SMTP Port'), default=587, validators=[Optional()])
    smtp_username = StringField(_l('SMTP Username'), validators=[Optional(), Length(max=120)])
    smtp_password = PasswordField(_l('SMTP Password'), validators=[Optional(), Length(max=255)])
    smtp_use_tls = BooleanField(_l('Use STARTTLS'), default=True)
    smtp_use_ssl = BooleanField(_l('Use SSL/TLS'), default=False)
    daily_limit = IntegerField(_l('Daily Email Limit'), default=300, validators=[DataRequired()])
    is_active = BooleanField(_l('Active'), default=True)
    submit = SubmitField(_l('Save Sender Account'))


class ForgotPasswordForm(FlaskForm):
    """Request a staff password reset email."""
    email = StringField(_l('Email Address'), validators=[DataRequired(), Email(), Length(max=120)])
    submit = SubmitField(_l('Send Reset Link'))


class ResetPasswordForm(FlaskForm):
    """Choose a new password using a reset token."""
    password = PasswordField(_l('New Password'), validators=[DataRequired(), Length(min=6)])
    confirm_password = PasswordField(
        _l('Confirm New Password'),
        validators=[DataRequired(), EqualTo('password', message=_l('Passwords must match.'))]
    )
    submit = SubmitField(_l('Update Password'))


class AutoBackupSettingsForm(FlaskForm):
    """Configure scheduled automatic ZIP backup emails."""
    auto_backup_enabled = BooleanField(_l('Enable Scheduled Automatic Backups'), default=True)
    backup_interval_hours = SelectField(
        _l('Base Backup Interval'),
        coerce=int,
        choices=[
            (6, _l('Every 6 Hours')),
            (12, _l('Every 12 Hours')),
            (24, _l('Every 24 Hours')),
            (48, _l('Every 48 Hours')),
        ],
        default=6
    )
    backup_recipient_mode = SelectField(
        _l('Backup Email Recipients'),
        choices=[
            ('first_admin', _l('First Admin Only (Default)')),
            ('all_admins', _l('All Admin Accounts')),
            ('custom', _l('Custom Email Address(es)')),
        ],
        default='first_admin'
    )
    backup_custom_emails = StringField(_l('Custom Recipient Emails (comma-separated)'), validators=[Optional(), Length(max=500)])
    backup_emergency_mode = BooleanField(_l('Emergency Delivery Mode (Bypass Quota & Cooldowns — Send At Any Cost)'), default=True)
    submit = SubmitField(_l('Save Backup Schedule'))