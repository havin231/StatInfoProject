from datetime import datetime, date
from app import db, login_manager
from flask_login import UserMixin


def calculate_age(birth_date):
    """Return integer age in years for a given date, or None."""
    if not birth_date:
        return None
    today = date.today()
    return today.year - birth_date.year - ((today.month, today.day) < (birth_date.month, birth_date.day))


DEFAULT_ADMIN_EMAIL_NOTIF_TYPES = (
    'teacher_request',
    'teacher_message',
    'user_feedback',
    'error_report',
    'comment_added',
    'account_change_request',
)

@login_manager.user_loader
def load_user(user_id):
    """
    Flask-Login helper to retrieve a user object from the database
    using the user_id stored in the session.
    """
    try:
        uid = int(user_id)
    except (TypeError, ValueError):
        return None
    return db.session.get(User, uid)

# ==========================================
# 1. USER MODEL (Teachers & Admins)
# ==========================================
class User(db.Model, UserMixin):
    """
    Represents the staff members of the system.
    Can be a regular Teacher or a System Administrator.
    """
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(100), unique=True, nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=False)
    password_hash = db.Column(db.String(60), nullable=False)

    # Permission Flag: If True, user can manage other users and global settings
    is_admin = db.Column(db.Boolean, default=False)
    email_verified = db.Column(db.Boolean, default=True)

    # NEW: Display name on subject pages (with teacher's consent)
    show_name_on_subject = db.Column(db.Boolean, default=False)

    # NEW: Kurdish name for bilingual display
    username_kurdish = db.Column(db.String(100), nullable=True)

    # Preferred Language for UI (e.g., 'en', 'ku')
    preferred_lang = db.Column(db.String(10), default='en')

    # Email notification & digest preferences (v0.9.4)
    email_notifications_enabled = db.Column(db.Boolean, default=True)
    admin_email_notif_types = db.Column(db.Text, nullable=True)
    email_digest_mode = db.Column(db.String(20), nullable=False, default='instant')
    accept_student_messages = db.Column(db.Boolean, nullable=False, default=True)

    # Profile Info (v0.8.0 / v0.9.0 / v0.9.1): Optional Gender, Birth Date, Bio & Privacy
    gender = db.Column(db.String(20), nullable=True)
    birth_date = db.Column(db.Date, nullable=True)
    bio = db.Column(db.Text, nullable=True)
    bio_ku = db.Column(db.Text, nullable=True)

    profile_public = db.Column(db.Boolean, default=True)
    profile_show_name = db.Column(db.Boolean, default=True)
    profile_show_bio = db.Column(db.Boolean, default=True)
    profile_show_age = db.Column(db.Boolean, default=True)
    profile_show_gender = db.Column(db.Boolean, default=True)

    # Department link (v1.1.0)
    department_id = db.Column(
        db.Integer,
        db.ForeignKey('department.id', name='fk_user_department_id', ondelete='SET NULL'),
        nullable=True,
        index=True,
    )
    department = db.relationship('Department', foreign_keys=[department_id], backref='teachers')

    # Relationship: A teacher teaches many Subjects
    subjects = db.relationship('Subject', backref='teacher', lazy=True)

    def display_name(self, lang='en'):
        return self.username_kurdish if (lang == 'ku' and self.username_kurdish) else self.username

    def display_bio(self, lang='en'):
        return self.bio_ku if (lang == 'ku' and self.bio_ku) else self.bio

    def get_admin_email_notif_types(self):
        """Return set of Admin notification types configured for instant/digest email alerts."""
        if self.admin_email_notif_types is None:
            return set(DEFAULT_ADMIN_EMAIL_NOTIF_TYPES)
        cleaned = [t.strip() for t in self.admin_email_notif_types.split(',') if t.strip()]
        return set(cleaned)

    def wants_admin_email_for(self, notif_type):
        if not self.is_admin or not bool(self.email_notifications_enabled):
            return False
        return notif_type in self.get_admin_email_notif_types()

    @property
    def age(self):
        return calculate_age(self.birth_date)

    def __repr__(self):
        return f"User('{self.username}', Admin: {self.is_admin})"

# ==========================================
# 2. SUBJECT MODEL
# ==========================================
class Subject(db.Model):
    """
    Represents a specific course (e.g., 'Physics 101').
    Acts as a container for Pages and Questions.
    """
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)

    # URL-friendly identifier (e.g., 'physics-101')
    slug = db.Column(db.String(100), unique=True, nullable=False)
    description = db.Column(db.Text, nullable=True)
    
    # Visibility Flag: If False, subject is hidden from public home page
    is_public = db.Column(db.Boolean, default=True)

    # Restriction Flag (v0.9.0): If True, Final Exam is hidden & requires an authorized Student Code
    exam_student_only = db.Column(db.Boolean, default=False)

    # Randomization & Shuffling Settings (v0.9.12)
    exam_shuffle_questions = db.Column(db.Boolean, default=False)
    exam_shuffle_options = db.Column(db.Boolean, default=False)
    exam_question_limit = db.Column(db.Integer, nullable=True)

    # Foreign Key: Link to the Teacher who owns this subject & optional Department
    teacher_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    department_id = db.Column(
        db.Integer,
        db.ForeignKey('department.id', name='fk_subject_department_id', ondelete='SET NULL'),
        nullable=True,
        index=True,
    )
    department = db.relationship('Department', foreign_keys=[department_id], backref='subjects')

    # Relationships: Children of this Subject
    pages = db.relationship('Page', backref='subject', lazy=True)
    questions = db.relationship('Question', backref='subject', lazy=True)
    results = db.relationship('ExamResult', backref='subject', lazy=True)

    # Bilingual Support: Kurdish translations
    name_kurdish = db.Column(db.String(100), nullable=True)
    description_kurdish = db.Column(db.Text, nullable=True)

    def display_name(self, lang='en'):
        return self.name_kurdish if (lang == 'ku' and self.name_kurdish) else self.name

    def display_description(self, lang='en'):
        return self.description_kurdish if (lang == 'ku' and self.description_kurdish) else self.description

    def __repr__(self):
        return f"Subject('{self.name}', Slug: {self.slug})"

# ==========================================
# 4. PAGE MODEL (Study Material / Lectures)
# ==========================================
class Page(db.Model):
    """
    Represents a single lesson or study page within a Subject.
    Supports bilingual content (English & Kurdish).
    """
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(200), nullable=False)
    title_kurdish = db.Column(db.String(200), nullable=True)

    # Content Body: Stores HTML content from the Rich Text Editor
    content_body = db.Column(db.Text, nullable=False)
    content_body_kurdish = db.Column(db.Text, nullable=True)

    # Restriction Flag (v0.9.0): If True, Lecture Quiz is hidden & requires an authorized Student Code
    quiz_student_only = db.Column(db.Boolean, default=False)

    # Randomization & Shuffling Settings (v0.9.12)
    quiz_shuffle_questions = db.Column(db.Boolean, default=False)
    quiz_shuffle_options = db.Column(db.Boolean, default=False)
    quiz_question_limit = db.Column(db.Integer, nullable=True)

    # Whether an Admin was the last editor (controls CMS live placeholder permissions v1.1.0)
    last_edited_by_admin = db.Column(db.Boolean, nullable=False, default=False)

    subject_id = db.Column(db.Integer, db.ForeignKey('subject.id'), nullable=False)

    # TASK 4 Relationship: Links questions specifically to this lecture/chapter
    questions = db.relationship('Question', backref='page', lazy=True)

    # Resources: Multiple links per page
    resources = db.relationship('Resource', backref='page', lazy=True, cascade="all, delete-orphan")

    # Comments: Public visitor comments on this lecture
    comments = db.relationship('PageComment', backref='page', lazy=True, cascade="all, delete-orphan")

    def display_title(self, lang='en'):
        return self.title_kurdish if (lang == 'ku' and self.title_kurdish) else self.title

    def __repr__(self):
        return f"Page('{self.title}', Subject ID: {self.subject_id})"

# ==========================================
# 5. RESOURCE MODEL (Multiple Links)
# ==========================================
class Resource(db.Model):
    """
    Stores multiple external links for a single Page.
    Added in Phase 4 Update.
    Supports bilingual titles (English & Kurdish).
    """
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(100), nullable=False) # e.g. "Watch Video"
    title_kurdish = db.Column(db.String(100), nullable=True)  # Kurdish translation
    link = db.Column(db.String(500), nullable=False)  # The URL
    page_id = db.Column(db.Integer, db.ForeignKey('page.id'), nullable=False)

    def __repr__(self):
        return f"Resource('{self.title}', Page ID: {self.page_id})"

# ==========================================
# 6. QUESTION MODEL (Bank)
# ==========================================
class Question(db.Model):
    """
    Represents a multiple-choice question in the Question Bank.
    Supports dual English & Kurdish faces (v0.9.0).
    """
    id = db.Column(db.Integer, primary_key=True)
    question_text = db.Column(db.Text, nullable=False)
    question_text_kurdish = db.Column(db.Text, nullable=True)

    # The 4 multiple-choice options (English)
    option_a = db.Column(db.String(200), nullable=False)
    option_b = db.Column(db.String(200), nullable=False)
    option_c = db.Column(db.String(200), nullable=False)
    option_d = db.Column(db.String(200), nullable=False)

    # The 4 multiple-choice options (Kurdish face)
    option_a_kurdish = db.Column(db.String(200), nullable=True)
    option_b_kurdish = db.Column(db.String(200), nullable=True)
    option_c_kurdish = db.Column(db.String(200), nullable=True)
    option_d_kurdish = db.Column(db.String(200), nullable=True)

    # The correct answer key: 'A', 'B', 'C', or 'D'
    correct_answer = db.Column(db.String(1), nullable=False)

    subject_id = db.Column(db.Integer, db.ForeignKey('subject.id'), nullable=False)

    # Optional link to a specific Page/Lecture.
    page_id = db.Column(db.Integer, db.ForeignKey('page.id', ondelete='SET NULL'), nullable=True)

    # Legacy fallback flag for Kurdish Language
    is_kurdish = db.Column(db.Boolean, default=False)

    # Option lock & bilingual explanations (v0.9.12)
    lock_options = db.Column(db.Boolean, default=False)
    explanation_en = db.Column(db.Text, nullable=True)
    explanation_ku = db.Column(db.Text, nullable=True)

    def get_explanation(self, lang='en'):
        if lang == 'ku':
            return self.explanation_ku or self.explanation_en or ''
        return self.explanation_en or self.explanation_ku or ''

    def get_text(self, lang='en'):
        if lang == 'ku':
            return self.question_text_kurdish or self.question_text
        return self.question_text or self.question_text_kurdish

    def get_option(self, letter, lang='en'):
        letter = (letter or 'A').upper()
        en_map = {'A': self.option_a, 'B': self.option_b, 'C': self.option_c, 'D': self.option_d}
        ku_map = {'A': self.option_a_kurdish, 'B': self.option_b_kurdish, 'C': self.option_c_kurdish, 'D': self.option_d_kurdish}
        if lang == 'ku':
            return ku_map.get(letter) or en_map.get(letter, '')
        return en_map.get(letter) or ku_map.get(letter, '')

    def use_rtl(self, lang='en'):
        return (lang == 'ku' and bool(self.question_text_kurdish)) or bool(self.question_text_kurdish and not self.question_text)

    def __repr__(self):
        return f"Question('{self.question_text[:20]}...', Correct: {self.correct_answer})"

# ==========================================
# 6. EXAM RESULT MODEL (Live Stats & Attempt Log)
# ==========================================
class ExamResult(db.Model):
    """
    Represents the final score of a visitor or student's exam/quiz attempt.
    """
    id = db.Column(db.Integer, primary_key=True)
    score = db.Column(db.Integer, nullable=False) # Percentage (0-100)
    correct_count = db.Column(db.Integer, nullable=True)
    total_questions = db.Column(db.Integer, nullable=True)
    date_submitted = db.Column(db.DateTime, nullable=False, default=datetime.utcnow, index=True)

    subject_id = db.Column(db.Integer, db.ForeignKey('subject.id'), nullable=False, index=True)
    page_id = db.Column(db.Integer, db.ForeignKey('page.id', ondelete='SET NULL'), nullable=True)  # NULL = Final Exam, set = Lecture Quiz
    private_exam_id = db.Column(db.Integer, db.ForeignKey('private_exam.id', ondelete='SET NULL'), nullable=True)
    student_record_id = db.Column(db.Integer, db.ForeignKey('student_record.id', ondelete='SET NULL'), nullable=True, index=True)
    guest_account_id = db.Column(db.Integer, db.ForeignKey('guest_account.id', ondelete='SET NULL'), nullable=True, index=True)
    exam_guest_id = db.Column(db.Integer, db.ForeignKey('exam_guest.id', ondelete='SET NULL'), nullable=True, index=True)

    # Guest taker info (when not using a Student Code)
    taker_name = db.Column(db.String(100), nullable=True)
    taker_email = db.Column(db.String(120), nullable=True)
    taker_birth_date = db.Column(db.Date, nullable=True)
    taker_gender = db.Column(db.String(20), nullable=True)

    # Relationships
    page = db.relationship('Page', foreign_keys=[page_id])
    private_exam = db.relationship('PrivateExam', foreign_keys=[private_exam_id], backref='results')
    student_record = db.relationship('Student', foreign_keys=[student_record_id], backref='exam_results')
    guest_account = db.relationship('GuestAccount', foreign_keys=[guest_account_id], backref='exam_results')
    exam_guest = db.relationship('ExamGuest', foreign_keys=[exam_guest_id], backref='exam_results')

    @property
    def taker_age(self):
        if self.student_record:
            return self.student_record.age
        if self.guest_account:
            return self.guest_account.age
        if self.exam_guest:
            return self.exam_guest.age
        return calculate_age(self.taker_birth_date)

    @property
    def resolved_gender(self):
        if self.student_record:
            return self.student_record.gender
        if self.guest_account and self.guest_account.gender:
            return self.guest_account.gender
        if self.exam_guest:
            return self.exam_guest.taker_gender
        return self.taker_gender

    def __repr__(self):
        return f"Result(Subject: {self.subject_id}, Score: {self.score})"

# ==========================================
# 7. SITE INFO MODEL (CMS)
# ==========================================
class SiteInfo(db.Model):
    """
    Stores static site content managed by the Admin.
    Supported keys: 'about', 'help_guest', 'help_teacher', 'help_admin'.
    """
    id = db.Column(db.Integer, primary_key=True)
    key = db.Column(db.String(50), unique=True, nullable=False) # Unique identifier
    title = db.Column(db.String(200), default="About Us")
    title_kurdish = db.Column(db.String(200), nullable=True)
    content = db.Column(db.Text, nullable=True) # HTML content
    content_kurdish = db.Column(db.Text, nullable=True)  # Kurdish translation
    last_updated = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    def display_title(self, lang='en'):
        return self.title_kurdish if (lang == 'ku' and self.title_kurdish) else self.title

    def display_content(self, lang='en'):
        en_val = (self.content or '').strip()
        ku_val = (self.content_kurdish or '').strip()
        if lang == 'ku':
            return ku_val or en_val
        return en_val or ku_val

# ==========================================
# 10. SYSTEM COMMANDS (Documentation)
# ==========================================
class SystemCommand(db.Model):
    """
    Stores server maintenance commands for the Admin Command Center.
    Allows dynamic adding/editing of help commands.
    Supports bilingual content (English & Kurdish).
    """
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(100), nullable=False) # e.g. "Restart Server"
    title_kurdish = db.Column(db.String(100), nullable=True)  # Kurdish translation
    command_text = db.Column(db.Text, nullable=False) # e.g. "touch /var/www/..."
    description = db.Column(db.Text, nullable=True)   # Instructions on when to use
    description_kurdish = db.Column(db.Text, nullable=True)  # Kurdish translation

    def __repr__(self):
        return f"Command('{self.title}')"

# ==========================================
# 11. TOOL MODEL (ToolBase)
# ==========================================
class Tool(db.Model):
    """
    Represents an external toollink/page added by the Admin.
    Supports bilingual content (English & Kurdish).
    """
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(100), nullable=False)
    title_kurdish = db.Column(db.String(100), nullable=True)  # Kurdish translation
    link = db.Column(db.String(500), nullable=False)
    description = db.Column(db.Text, nullable=True)
    description_kurdish = db.Column(db.Text, nullable=True)  # Kurdish translation
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    def __repr__(self):
        return f"Tool('{self.title}')"


# ==========================================
# 10. ADMIN NOTIFICATION MODEL (v0.5.0)
# ==========================================
class AdminNotification(db.Model):
    """
    Stores notifications for admin about system activity.
    Added in v0.5.0 - Feature 3: Admin Notifications.
    """
    NOTIFICATION_TYPES = [
        'question_added', 'question_edited',
        'page_added', 'page_edited',
        'teacher_message', 'teacher_request',
        'comment_added', 'user_feedback',
        'error_report', 'account_change_request',
        'portal_message', 'backup_alert', 'automation_rule',
    ]

    id = db.Column(db.Integer, primary_key=True)

    # Notification content
    notification_type = db.Column(db.String(50), nullable=False)
    title = db.Column(db.String(200), nullable=False)
    message = db.Column(db.Text, nullable=False)

    # Actor information (who triggered the notification)
    actor_type = db.Column(db.String(20))  # 'teacher', 'visitor', 'system'
    actor_id = db.Column(db.Integer)
    actor_name = db.Column(db.String(100))

    # Related objects (for linking)
    related_subject_id = db.Column(db.Integer, db.ForeignKey('subject.id', ondelete='SET NULL'), nullable=True)
    related_page_id = db.Column(db.Integer, db.ForeignKey('page.id', ondelete='SET NULL'), nullable=True)
    related_question_id = db.Column(db.Integer, db.ForeignKey('question.id', ondelete='SET NULL'), nullable=True)

    # Status and deletion timer
    is_checked = db.Column(db.Boolean, default=False)
    checked_at = db.Column(db.DateTime, nullable=True)
    delete_scheduled_at = db.Column(db.DateTime, nullable=True)
    is_deleted = db.Column(db.Boolean, default=False)

    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    # Relationships
    related_subject = db.relationship('Subject', foreign_keys=[related_subject_id])
    related_page = db.relationship('Page', foreign_keys=[related_page_id])
    related_question = db.relationship('Question', foreign_keys=[related_question_id])

    def __repr__(self):
        return f"AdminNotification({self.notification_type}: {self.title})"


# ==========================================
# 15. SUBJECT TEACHER MODEL (v0.5.0)
# ==========================================
class SubjectTeacher(db.Model):
    """
    Association table linking subjects to multiple teachers.
    Added in v0.5.0 - Feature 6: Multi-Teacher Subjects.
    Replaces the single teacher_id foreign key on Subject.
    """
    id = db.Column(db.Integer, primary_key=True)
    subject_id = db.Column(db.Integer, db.ForeignKey('subject.id', ondelete='CASCADE'), nullable=False)
    teacher_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'), nullable=False)
    is_primary = db.Column(db.Boolean, default=False)  # Original creator
    show_name = db.Column(db.Boolean, default=True)    # Per-subject visibility
    added_at = db.Column(db.DateTime, default=datetime.utcnow)

    # Relationships
    subject = db.relationship('Subject', backref='teacher_assignments')
    teacher = db.relationship('User', backref='subject_assignments')

    # Unique constraint - one assignment per teacher per subject
    __table_args__ = (db.UniqueConstraint('subject_id', 'teacher_id'),)

    def __repr__(self):
        return f"SubjectTeacher(Subject: {self.subject_id}, Teacher: {self.teacher_id}, Primary: {self.is_primary})"


# ==========================================
# 12. PAGE COMMENT MODEL (v0.7.0 / v0.8.0 / v0.9.0)
# ==========================================
class PageComment(db.Model):
    """
    Represents a public comment or teacher/admin reply on a Lecture (Page).
    Requires author name, birth date, and comment text; personality_info is optional.
    """
    id = db.Column(db.Integer, primary_key=True)
    page_id = db.Column(db.Integer, db.ForeignKey('page.id', ondelete='CASCADE'), nullable=False, index=True)
    parent_id = db.Column(db.Integer, db.ForeignKey('page_comment.id', ondelete='SET NULL'), nullable=True, index=True)
    author_user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='SET NULL'), nullable=True)
    student_record_id = db.Column(db.Integer, db.ForeignKey('student_record.id', ondelete='SET NULL'), nullable=True, index=True)
    guest_account_id = db.Column(db.Integer, db.ForeignKey('guest_account.id', ondelete='SET NULL'), nullable=True, index=True)
    comment_guest_id = db.Column(db.Integer, db.ForeignKey('comment_guest.id', ondelete='SET NULL'), nullable=True)
    is_teacher_reply = db.Column(db.Boolean, default=False)
    is_read_by_admin = db.Column(db.Boolean, default=False, index=True)

    author_name = db.Column(db.String(100), nullable=False)
    author_email = db.Column(db.String(120), nullable=True)
    author_birth_date = db.Column(db.Date, nullable=True)
    author_age = db.Column(db.Integer, nullable=True)
    personality_info = db.Column(db.Text, nullable=True)
    comment_text = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    # Relationships
    replies = db.relationship(
        'PageComment',
        backref=db.backref('parent', remote_side=[id]),
        lazy=True,
        cascade='all, delete-orphan',
        order_by='PageComment.created_at.asc()'
    )
    author_user = db.relationship('User', foreign_keys=[author_user_id])
    student_record = db.relationship('Student', foreign_keys=[student_record_id], backref='comments')
    guest_account = db.relationship('GuestAccount', foreign_keys=[guest_account_id], backref='comments')
    comment_guest = db.relationship('CommentGuest', foreign_keys=[comment_guest_id], backref='comments')

    @property
    def display_age(self):
        if self.author_birth_date:
            return calculate_age(self.author_birth_date)
        return self.author_age

    def __repr__(self):
        return f"PageComment('{self.author_name}', Born: {self.author_birth_date}, Page ID: {self.page_id})"


# ==========================================
# 13. TEACHER NOTIFICATION MODEL (v0.8.0)
# ==========================================
class TeacherNotification(db.Model):
    """
    Stores notifications for individual teachers:
    - 'comment': New visitor comment posted on one of their lectures.
    - 'admin_message': Direct announcement/message written by an Admin (visually distinct).
    """
    id = db.Column(db.Integer, primary_key=True)
    teacher_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'), nullable=False, index=True)
    sender_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='SET NULL'), nullable=True)

    notification_type = db.Column(db.String(30), nullable=False, default='comment')
    title = db.Column(db.String(200), nullable=False)
    message = db.Column(db.Text, nullable=False)

    related_subject_id = db.Column(db.Integer, db.ForeignKey('subject.id', ondelete='SET NULL'), nullable=True)
    related_page_id = db.Column(db.Integer, db.ForeignKey('page.id', ondelete='SET NULL'), nullable=True)

    is_read = db.Column(db.Boolean, default=False, index=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    # Relationships
    teacher = db.relationship('User', foreign_keys=[teacher_id], backref='notifications')
    sender = db.relationship('User', foreign_keys=[sender_id])
    related_subject = db.relationship('Subject', foreign_keys=[related_subject_id])
    related_page = db.relationship('Page', foreign_keys=[related_page_id])

    def __repr__(self):
        return f"TeacherNotification({self.notification_type} -> Teacher {self.teacher_id}: {self.title})"


# ==========================================
# 14. TEACHER SIGNUP REQUEST MODEL (v0.9.0)
# ==========================================
class TeacherRequest(db.Model):
    """
    Public teacher registration requests awaiting Admin approval.
    """
    __tablename__ = 'teacher_request'

    id = db.Column(db.Integer, primary_key=True)
    name_en = db.Column(db.String(100), nullable=False)
    name_ku = db.Column(db.String(100), nullable=False)
    email = db.Column(db.String(120), nullable=False, index=True)
    password_hash = db.Column(db.String(60), nullable=False)
    gender = db.Column(db.String(20), nullable=False)
    birth_date = db.Column(db.Date, nullable=False)
    bio = db.Column(db.Text, nullable=True)
    bio_ku = db.Column(db.Text, nullable=True)
    reason = db.Column(db.Text, nullable=False)
    reason_ku = db.Column(db.Text, nullable=True)
    department_id = db.Column(
        db.Integer,
        db.ForeignKey('department.id', name='fk_teacher_req_department_id', ondelete='SET NULL'),
        nullable=True,
        index=True,
    )
    custom_department = db.Column(db.String(100), nullable=True)

    status = db.Column(db.String(20), nullable=False, default='pending', index=True)
    reviewed_by_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='SET NULL'), nullable=True)
    reviewed_at = db.Column(db.DateTime, nullable=True)
    admin_note = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    reviewed_by = db.relationship('User', foreign_keys=[reviewed_by_id])
    department = db.relationship('Department', foreign_keys=[department_id])

    @property
    def age(self):
        return calculate_age(self.birth_date)

    def __repr__(self):
        return f"TeacherRequest('{self.name_en}', Status: {self.status})"


# ==========================================
# 15. UNIFIED GUEST & STUDENT ACCOUNT MODEL (v0.9.0 / v0.9.7)
# ==========================================
class Student(db.Model):
    """
    Unified 8-character code-based learner account for both Guests (is_student=False)
    and Students (is_student=True, created/promoted by a Teacher or Admin).
    Named 'student_record' to avoid colliding with any legacy pre-v0.6.1 MySQL 'student' table.
    """
    __tablename__ = 'student_record'

    id = db.Column(db.Integer, primary_key=True)
    is_student = db.Column(db.Boolean, nullable=False, default=True, index=True)
    name_en = db.Column(db.String(100), nullable=False)
    name_ku = db.Column(db.String(100), nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=True, index=True)
    email_verified = db.Column(db.Boolean, default=True)
    email_notifications_enabled = db.Column(db.Boolean, default=True)
    preferred_lang = db.Column(db.String(10), default='en')
    portal_code = db.Column(db.String(16), unique=True, nullable=True, index=True)
    birth_date = db.Column(db.Date, nullable=False)
    gender = db.Column(db.String(20), nullable=False)
    department_id = db.Column(
        db.Integer,
        db.ForeignKey('department.id', name='fk_student_department_id', ondelete='SET NULL'),
        nullable=True,
        index=True,
    )
    department_en = db.Column(db.String(100), nullable=False, default='')
    department_ku = db.Column(db.String(100), nullable=False, default='')
    bio_en = db.Column(db.Text, nullable=True)
    bio_ku = db.Column(db.Text, nullable=True)
    student_code = db.Column(db.String(16), unique=True, nullable=False, index=True)
    linked_guest_account_id = db.Column(db.Integer, db.ForeignKey('guest_account.id', ondelete='SET NULL'), nullable=True)
    created_by_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='SET NULL'), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    department = db.relationship('Department', foreign_keys=[department_id], backref='students')
    created_by = db.relationship('User', foreign_keys=[created_by_id])
    linked_guest_account = db.relationship('GuestAccount', foreign_keys=[linked_guest_account_id])

    @property
    def age(self):
        return calculate_age(self.birth_date)

    @property
    def account_role(self):
        return 'student' if bool(self.is_student) else 'guest'

    @property
    def access_code(self):
        return self.student_code

    def display_name(self, lang='en'):
        if lang == 'ku' and (self.name_ku or '').strip():
            return self.name_ku.strip()
        return (self.name_en or '').strip() or (self.name_ku or '').strip() or (
            self.email.split('@')[0] if self.email else 'User'
        )

    def display_bio(self, lang='en'):
        en_bio = (self.bio_en or '').strip()
        ku_bio = (self.bio_ku or '').strip()
        if lang == 'ku':
            return ku_bio or en_bio
        return en_bio or ku_bio

    def display_department(self, lang='en'):
        dept_obj = self.department
        en_dept = ((dept_obj.name_en if dept_obj else '') or self.department_en or '').strip()
        ku_dept = ((dept_obj.name_ku if dept_obj else '') or self.department_ku or '').strip()
        if lang == 'ku':
            return ku_dept or en_dept
        return en_dept or ku_dept

    def __repr__(self):
        role = 'Student' if self.is_student else 'Guest'
        return f"Student({role}: '{self.name_en}', Code: {self.student_code})"


# ==========================================
# 16. STUDENT-TEACHER ASSIGNMENT MODEL (v0.9.0)
# ==========================================
class StudentTeacher(db.Model):
    """
    Links code-based Students to authorized Teachers.
    Admins can share students across multiple teachers so one code unlocks
    multiple teachers' hidden exams and appears in their stats.
    """
    __tablename__ = 'student_teacher'

    id = db.Column(db.Integer, primary_key=True)
    student_id = db.Column(db.Integer, db.ForeignKey('student_record.id', ondelete='CASCADE'), nullable=False)
    teacher_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'), nullable=False, index=True)
    assigned_at = db.Column(db.DateTime, default=datetime.utcnow)

    student = db.relationship('Student', backref=db.backref('teacher_links', lazy=True))
    teacher = db.relationship('User', backref=db.backref('student_links', lazy=True))

    __table_args__ = (db.UniqueConstraint('student_id', 'teacher_id'),)

    def __repr__(self):
        return f"StudentTeacher(Student: {self.student_id}, Teacher: {self.teacher_id})"


# ==========================================
# 17. PRIVATE / HIDDEN EXAMS & QUESTION BANK (v0.9.1)
# ==========================================
class PrivateExam(db.Model):
    """
    Auto-generated link for hidden student-only exams & quizzes.
    Multiple PrivateQuestions can be assigned to one or more PrivateExams.
    """
    __tablename__ = 'private_exam'

    id = db.Column(db.Integer, primary_key=True)
    subject_id = db.Column(db.Integer, db.ForeignKey('subject.id'), nullable=False, index=True)
    title = db.Column(db.String(200), nullable=False)
    title_kurdish = db.Column(db.String(200), nullable=True)
    access_token = db.Column(db.String(32), unique=True, nullable=False, index=True)
    is_active = db.Column(db.Boolean, default=True)
    restrict_to_assigned_students = db.Column(db.Boolean, nullable=False, default=False)
    shuffle_questions = db.Column(db.Boolean, default=False)
    shuffle_options = db.Column(db.Boolean, default=False)
    question_limit = db.Column(db.Integer, nullable=True)
    created_by_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='SET NULL'), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    subject = db.relationship('Subject', backref=db.backref('private_exams', lazy=True))
    created_by = db.relationship('User', foreign_keys=[created_by_id])

    def display_title(self, lang='en'):
        return self.title_kurdish if (lang == 'ku' and self.title_kurdish) else self.title

    @property
    def assigned_questions(self):
        return [
            link.private_question
            for link in sorted(self.question_links, key=lambda l: l.id)
            if link.private_question is not None
        ]

    @property
    def assigned_students(self):
        return [
            link.student
            for link in sorted(self.student_links, key=lambda l: l.id)
            if link.student is not None
        ]

    def __repr__(self):
        return f"PrivateExam('{self.title}', Token: {self.access_token})"


class PrivateExamStudent(db.Model):
    """Per-student authorization link for a hidden PrivateExam."""
    __tablename__ = 'private_exam_student'

    id = db.Column(db.Integer, primary_key=True)
    private_exam_id = db.Column(db.Integer, db.ForeignKey('private_exam.id', ondelete='CASCADE'), nullable=False, index=True)
    student_id = db.Column(db.Integer, db.ForeignKey('student_record.id', ondelete='CASCADE'), nullable=False, index=True)
    assigned_at = db.Column(db.DateTime, default=datetime.utcnow)

    private_exam = db.relationship('PrivateExam', backref=db.backref('student_links', lazy=True))
    student = db.relationship('Student', backref=db.backref('private_exam_links', lazy=True))

    __table_args__ = (db.UniqueConstraint('private_exam_id', 'student_id'),)

    def __repr__(self):
        return f"PrivateExamStudent(Exam: {self.private_exam_id}, Student: {self.student_id})"


class PrivateQuestion(db.Model):
    """
    Dedicated question bank sheet for hidden/private exam links.
    Separate from the public Question table.
    """
    __tablename__ = 'private_question'

    id = db.Column(db.Integer, primary_key=True)
    subject_id = db.Column(db.Integer, db.ForeignKey('subject.id'), nullable=False, index=True)
    question_text = db.Column(db.Text, nullable=False)
    question_text_kurdish = db.Column(db.Text, nullable=True)

    option_a = db.Column(db.String(200), nullable=False)
    option_b = db.Column(db.String(200), nullable=False)
    option_c = db.Column(db.String(200), nullable=False)
    option_d = db.Column(db.String(200), nullable=False)

    option_a_kurdish = db.Column(db.String(200), nullable=True)
    option_b_kurdish = db.Column(db.String(200), nullable=True)
    option_c_kurdish = db.Column(db.String(200), nullable=True)
    option_d_kurdish = db.Column(db.String(200), nullable=True)

    correct_answer = db.Column(db.String(1), nullable=False)
    lock_options = db.Column(db.Boolean, default=False)
    explanation_en = db.Column(db.Text, nullable=True)
    explanation_ku = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    subject = db.relationship('Subject', backref=db.backref('private_questions', lazy=True))

    def get_explanation(self, lang='en'):
        return Question.get_explanation(self, lang)

    def get_text(self, lang='en'):
        return Question.get_text(self, lang)

    def get_option(self, letter, lang='en'):
        return Question.get_option(self, letter, lang)

    def use_rtl(self, lang='en'):
        return (lang == 'ku' and bool(self.question_text_kurdish)) or bool(self.question_text_kurdish and not self.question_text)

    def __repr__(self):
        return f"PrivateQuestion('{self.question_text[:20]}...', Correct: {self.correct_answer})"


class PrivateExamQuestion(db.Model):
    """Many-to-many link assigning PrivateQuestions to one or more PrivateExam links."""
    __tablename__ = 'private_exam_question'

    id = db.Column(db.Integer, primary_key=True)
    private_exam_id = db.Column(db.Integer, db.ForeignKey('private_exam.id', ondelete='CASCADE'), nullable=False, index=True)
    private_question_id = db.Column(db.Integer, db.ForeignKey('private_question.id', ondelete='CASCADE'), nullable=False, index=True)

    private_exam = db.relationship('PrivateExam', backref=db.backref('question_links', lazy=True))
    private_question = db.relationship('PrivateQuestion', backref=db.backref('exam_links', lazy=True))

    __table_args__ = (db.UniqueConstraint('private_exam_id', 'private_question_id'),)


# ==========================================
# 18. GUEST COMMENT & GUEST EXAM CODE MODELS (v0.9.1)
# ==========================================
class CommentGuest(db.Model):
    """
    Separate optional 8-char identity codes for lecture comment guests so they do not
    need to re-enter their details every time they comment.
    """
    __tablename__ = 'comment_guest'

    id = db.Column(db.Integer, primary_key=True)
    guest_code = db.Column(db.String(16), unique=True, nullable=False, index=True)
    email = db.Column(db.String(120), nullable=True, index=True)
    author_name = db.Column(db.String(100), nullable=False)
    author_birth_date = db.Column(db.Date, nullable=False)
    personality_info = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    def __repr__(self):
        return f"CommentGuest('{self.author_name}', Code: {self.guest_code})"


class ExamGuest(db.Model):
    """
    Separate optional 8-char identity codes for public exam/quiz guests
    (strictly separate from registered Student codes and CommentGuest codes).
    """
    __tablename__ = 'exam_guest'

    id = db.Column(db.Integer, primary_key=True)
    guest_code = db.Column(db.String(16), unique=True, nullable=False, index=True)
    email = db.Column(db.String(120), nullable=True, index=True)
    taker_name = db.Column(db.String(100), nullable=True)
    taker_birth_date = db.Column(db.Date, nullable=False)
    taker_gender = db.Column(db.String(20), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    @property
    def age(self):
        return calculate_age(self.taker_birth_date)

    def __repr__(self):
        return f"ExamGuest('{self.taker_name or 'Guest'}', Code: {self.guest_code})"


# ==========================================
# 19. FAQ MODEL (v0.9.2)
# ==========================================
class FaqItem(db.Model):
    """
    Shared bilingual Frequently Asked Questions displayed in the Help tab of /about.
    """
    __tablename__ = 'faq_item'

    id = db.Column(db.Integer, primary_key=True)
    question = db.Column(db.Text, nullable=False)
    question_kurdish = db.Column(db.Text, nullable=True)
    answer = db.Column(db.Text, nullable=False)
    answer_kurdish = db.Column(db.Text, nullable=True)
    sort_order = db.Column(db.Integer, nullable=False, default=0)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    def display_question(self, lang='en'):
        en_q = (self.question or '').strip()
        ku_q = (self.question_kurdish or '').strip()
        return (ku_q or en_q) if lang == 'ku' else (en_q or ku_q)

    def display_answer(self, lang='en'):
        en_a = (self.answer or '').strip()
        ku_a = (self.answer_kurdish or '').strip()
        return (ku_a or en_a) if lang == 'ku' else (en_a or ku_a)

    def __repr__(self):
        return f"FaqItem({self.id}: {(self.question or '')[:30]})"


# ==========================================
# 20. UNIFIED GUEST ACCOUNT & EMAIL SYSTEM (v0.9.3)
# ==========================================
class GuestAccount(db.Model):
    """
    Unified verified Guest identity across Comments, Footer Feedback, and Public Exams/Quizzes.
    Automatically assigns one 8-character guest_code per verified email address.
    Strictly separate from Student records (never unlocks hidden Student-Code exams).
    """
    __tablename__ = 'guest_account'

    id = db.Column(db.Integer, primary_key=True)
    guest_code = db.Column(db.String(16), unique=True, nullable=False, index=True)
    portal_code = db.Column(db.String(16), unique=True, nullable=True, index=True)
    email = db.Column(db.String(120), unique=True, nullable=False, index=True)
    email_verified = db.Column(db.Boolean, default=True)
    email_notifications_enabled = db.Column(db.Boolean, default=True)
    preferred_lang = db.Column(db.String(10), default='en')
    name = db.Column(db.String(100), nullable=True)
    birth_date = db.Column(db.Date, nullable=False)
    gender = db.Column(db.String(20), nullable=True)
    personality_info = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    @property
    def age(self):
        return calculate_age(self.birth_date)

    def display_name(self):
        return (self.name or '').strip() or (self.email.split('@')[0] if self.email else 'Guest')

    def __repr__(self):
        return f"GuestAccount('{self.email}', Code: {self.guest_code})"


class EmailSettings(db.Model):
    """
    Global Admin-configurable email sender & provider configuration.
    Supports Brevo HTTP API (PythonAnywhere Free/Paid), SendGrid HTTP API, SMTP, and Console mode.
    """
    __tablename__ = 'email_settings'

    id = db.Column(db.Integer, primary_key=True)
    provider = db.Column(db.String(30), nullable=False, default='console')
    sender_email = db.Column(db.String(120), nullable=False, default='noreply@statinfopro.local')
    sender_name = db.Column(db.String(100), nullable=False, default='StatInfoPRO')
    api_key = db.Column(db.String(255), nullable=True)
    smtp_host = db.Column(db.String(150), nullable=True, default='smtp.gmail.com')
    smtp_port = db.Column(db.Integer, nullable=False, default=587)
    smtp_username = db.Column(db.String(120), nullable=True)
    smtp_password = db.Column(db.String(255), nullable=True)
    smtp_use_tls = db.Column(db.Boolean, default=True)
    smtp_use_ssl = db.Column(db.Boolean, default=False)
    check_mx_records = db.Column(db.Boolean, default=True)
    require_email_verification = db.Column(db.Boolean, default=True)
    # Scheduled Auto-Backup & Quota Protection (v0.9.4)
    auto_backup_enabled = db.Column(db.Boolean, default=True)
    backup_interval_hours = db.Column(db.Integer, nullable=False, default=6)
    backup_recipient_mode = db.Column(db.String(20), nullable=False, default='first_admin')
    backup_custom_emails = db.Column(db.Text, nullable=True)
    backup_cron_token = db.Column(db.String(64), nullable=True)
    last_auto_backup_at = db.Column(db.DateTime, nullable=True)
    last_backup_filename = db.Column(db.String(200), nullable=True)
    last_backup_size_kb = db.Column(db.Integer, nullable=True)
    last_backup_status = db.Column(db.String(120), nullable=True)
    quota_pause_threshold_pct = db.Column(db.Integer, nullable=False, default=85)
    last_digest_sent_at = db.Column(db.DateTime, nullable=True)
    # Async Email Queue & Emergency Backup Controls (v0.9.15)
    queue_auto_process = db.Column(db.Boolean, nullable=False, default=True)
    queue_policy_json = db.Column(db.Text, nullable=True)
    backup_emergency_mode = db.Column(db.Boolean, nullable=False, default=True)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    def __repr__(self):
        return f"EmailSettings(Provider: {self.provider}, Sender: {self.sender_email})"


class EmailTemplate(db.Model):
    """
    Editable bilingual automated email templates managed by Admins in /admin/emails.
    """
    __tablename__ = 'email_template'

    id = db.Column(db.Integer, primary_key=True)
    template_key = db.Column(db.String(50), unique=True, nullable=False, index=True)
    name_en = db.Column(db.String(120), nullable=False)
    name_ku = db.Column(db.String(120), nullable=True)
    description_en = db.Column(db.Text, nullable=True)
    description_ku = db.Column(db.Text, nullable=True)
    subject_en = db.Column(db.String(200), nullable=False)
    subject_ku = db.Column(db.String(200), nullable=True)
    body_en = db.Column(db.Text, nullable=False)
    body_ku = db.Column(db.Text, nullable=True)
    placeholders_hint = db.Column(db.String(300), nullable=True)
    is_enabled = db.Column(db.Boolean, default=True)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    def __repr__(self):
        return f"EmailTemplate('{self.template_key}', Enabled: {self.is_enabled})"


class EmailVerification(db.Model):
    """
    Hashed 6-digit OTP verification tokens confirming real email ownership.
    """
    __tablename__ = 'email_verification'

    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(120), nullable=False, index=True)
    purpose = db.Column(db.String(40), nullable=False, index=True)
    code_hash = db.Column(db.String(128), nullable=False)
    is_used = db.Column(db.Boolean, default=False)
    attempts = db.Column(db.Integer, nullable=False, default=0)
    expires_at = db.Column(db.DateTime, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    def __repr__(self):
        return f"EmailVerification('{self.email}', Purpose: {self.purpose}, Used: {self.is_used})"


class EmailSenderAccount(db.Model):
    """
    Multi-sender failover pool (Priority 1 = Primary, 2+ = Secondary/Backup senders).
    Automatically rotates when a sender reaches daily_limit or returns HTTP 429/error.
    """
    __tablename__ = 'email_sender_account'

    id = db.Column(db.Integer, primary_key=True)
    label = db.Column(db.String(100), nullable=False)
    priority = db.Column(db.Integer, nullable=False, default=1, index=True)
    provider = db.Column(db.String(30), nullable=False, default='console')
    sender_email = db.Column(db.String(120), nullable=False)
    sender_name = db.Column(db.String(100), nullable=False, default='StatInfoPRO')
    api_key = db.Column(db.String(255), nullable=True)
    smtp_host = db.Column(db.String(150), nullable=True, default='smtp.gmail.com')
    smtp_port = db.Column(db.Integer, nullable=False, default=587)
    smtp_username = db.Column(db.String(120), nullable=True)
    smtp_password = db.Column(db.String(255), nullable=True)
    smtp_use_tls = db.Column(db.Boolean, default=True)
    smtp_use_ssl = db.Column(db.Boolean, default=False)
    daily_limit = db.Column(db.Integer, nullable=False, default=300)
    is_active = db.Column(db.Boolean, default=True)
    cooldown_until = db.Column(db.DateTime, nullable=True)
    last_error = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    def __repr__(self):
        return f"EmailSenderAccount(#{self.priority} {self.label}: {self.sender_email})"


class EmailLog(db.Model):
    """
    Audit log of outbound automated emails and test messages.
    """
    __tablename__ = 'email_log'

    id = db.Column(db.Integer, primary_key=True)
    recipient_email = db.Column(db.String(120), nullable=False, index=True)
    sender_email = db.Column(db.String(120), nullable=True)
    sender_account_id = db.Column(db.Integer, db.ForeignKey('email_sender_account.id', ondelete='SET NULL'), nullable=True)
    template_key = db.Column(db.String(50), nullable=True)
    email_category = db.Column(db.String(20), nullable=False, default='essential')
    subject = db.Column(db.String(250), nullable=False)
    body_preview = db.Column(db.Text, nullable=True)
    provider = db.Column(db.String(30), nullable=True)
    status = db.Column(db.String(20), nullable=False, default='sent')
    error_message = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    sender_account = db.relationship('EmailSenderAccount', foreign_keys=[sender_account_id])

    def __repr__(self):
        return f"EmailLog('{self.recipient_email}', Status: {self.status})"


class PasswordResetToken(db.Model):
    """
    Single-use, 30-minute hashed password reset token for Teachers & Admins.
    """
    __tablename__ = 'password_reset_token'

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'), nullable=False, index=True)
    token_hash = db.Column(db.String(128), unique=True, nullable=False, index=True)
    is_used = db.Column(db.Boolean, default=False)
    expires_at = db.Column(db.DateTime, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    user = db.relationship('User', foreign_keys=[user_id])

    def __repr__(self):
        return f"PasswordResetToken(User: {self.user_id}, Used: {self.is_used})"


class ErrorReport(db.Model):
    """
    Captured 500 server crash report with fingerprint deduplication and user feedback attachment.
    """
    __tablename__ = 'error_report'

    id = db.Column(db.Integer, primary_key=True)
    ref_code = db.Column(db.String(32), unique=True, nullable=False, index=True)
    fingerprint = db.Column(db.String(64), nullable=False, index=True)
    status_code = db.Column(db.Integer, nullable=False, default=500)
    request_path = db.Column(db.String(300), nullable=True)
    request_method = db.Column(db.String(10), nullable=True)
    error_type = db.Column(db.String(120), nullable=False)
    error_message = db.Column(db.Text, nullable=True)
    traceback_text = db.Column(db.Text, nullable=True)
    user_role = db.Column(db.String(20), nullable=True)
    user_id = db.Column(db.Integer, nullable=True)
    guest_account_id = db.Column(db.Integer, nullable=True)
    student_record_id = db.Column(db.Integer, nullable=True)
    reporter_email = db.Column(db.String(120), nullable=True)
    user_feedback = db.Column(db.Text, nullable=True)
    hit_count = db.Column(db.Integer, nullable=False, default=1)
    status = db.Column(db.String(20), nullable=False, default='open', index=True)
    admin_note = db.Column(db.Text, nullable=True)
    resolved_by_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='SET NULL'), nullable=True)
    resolved_at = db.Column(db.DateTime, nullable=True)
    last_emailed_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    resolved_by = db.relationship('User', foreign_keys=[resolved_by_id])

    def __repr__(self):
        return f"ErrorReport('{self.ref_code}', {self.error_type}, Status: {self.status})"


class SecurityLog(db.Model):
    """
    Security & audit trail for logins, password resets, portal challenges, backups, and restores.
    """
    __tablename__ = 'security_log'

    id = db.Column(db.Integer, primary_key=True)
    event_type = db.Column(db.String(50), nullable=False, index=True)
    actor_label = db.Column(db.String(120), nullable=True)
    actor_email = db.Column(db.String(120), nullable=True)
    ip_address = db.Column(db.String(64), nullable=True)
    details = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    def __repr__(self):
        return f"SecurityLog('{self.event_type}', Actor: {self.actor_label})"


# ==========================================
# 21. GUEST & STUDENT PORTAL SYSTEM (v0.9.5)
# ==========================================
class PortalAccessToken(db.Model):
    """
    1-hour signed & device-bound personal access link token for Guests & Students.
    When opened from a different browser/device (mismatching device_hash), prompts
    for their 8-character access code before granting dashboard access.
    """
    __tablename__ = 'portal_access_token'

    id = db.Column(db.Integer, primary_key=True)
    account_type = db.Column(db.String(20), nullable=False)  # 'guest' or 'student'
    account_id = db.Column(db.Integer, nullable=False, index=True)
    token_hash = db.Column(db.String(128), unique=True, nullable=False, index=True)
    device_hash = db.Column(db.String(128), nullable=False)
    expires_at = db.Column(db.DateTime, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    def __repr__(self):
        return f"PortalAccessToken({self.account_type}:{self.account_id})"


class UserFeedback(db.Model):
    """
    Persisted user feedback submissions from footer / portal, supporting Admin-only replies.
    """
    __tablename__ = 'user_feedback'

    id = db.Column(db.Integer, primary_key=True)
    guest_account_id = db.Column(db.Integer, db.ForeignKey('guest_account.id', ondelete='SET NULL'), nullable=True, index=True)
    student_record_id = db.Column(db.Integer, db.ForeignKey('student_record.id', ondelete='SET NULL'), nullable=True, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='SET NULL'), nullable=True)
    author_name = db.Column(db.String(100), nullable=False)
    author_email = db.Column(db.String(120), nullable=True)
    source_page = db.Column(db.String(200), nullable=True)
    feedback_text = db.Column(db.Text, nullable=False)
    admin_reply = db.Column(db.Text, nullable=True)
    replied_by_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='SET NULL'), nullable=True)
    replied_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    guest_account = db.relationship('GuestAccount', foreign_keys=[guest_account_id], backref=db.backref('feedbacks', lazy=True))
    student_record = db.relationship('Student', foreign_keys=[student_record_id], backref=db.backref('feedbacks', lazy=True))
    user = db.relationship('User', foreign_keys=[user_id])
    replied_by = db.relationship('User', foreign_keys=[replied_by_id])

    def __repr__(self):
        return f"UserFeedback({self.id}, Author: '{self.author_name}')"


class PortalNotification(db.Model):
    """
    Personal inbox notifications for Guests and Students:
    - 'comment_reply': Teacher or Admin replied to their comment.
    - 'feedback_reply': Admin replied to their submitted feedback.
    - 'staff_message': Direct message sent by an Admin or authorized Teacher.
    """
    __tablename__ = 'portal_notification'

    id = db.Column(db.Integer, primary_key=True)
    recipient_type = db.Column(db.String(20), nullable=False, index=True)  # 'guest' or 'student'
    guest_account_id = db.Column(db.Integer, db.ForeignKey('guest_account.id', ondelete='SET NULL'), nullable=True, index=True)
    student_record_id = db.Column(db.Integer, db.ForeignKey('student_record.id', ondelete='SET NULL'), nullable=True, index=True)
    notification_type = db.Column(db.String(30), nullable=False, default='staff_message')
    title = db.Column(db.String(200), nullable=False)
    message = db.Column(db.Text, nullable=False)
    sender_user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='SET NULL'), nullable=True)
    related_url = db.Column(db.String(300), nullable=True)
    is_read = db.Column(db.Boolean, default=False, index=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    guest_account = db.relationship('GuestAccount', foreign_keys=[guest_account_id], backref=db.backref('portal_notifications', lazy=True))
    student_record = db.relationship('Student', foreign_keys=[student_record_id], backref=db.backref('portal_notifications', lazy=True))
    sender_user = db.relationship('User', foreign_keys=[sender_user_id])

    def __repr__(self):
        return f"PortalNotification({self.notification_type} -> {self.recipient_type}:{self.guest_account_id or self.student_record_id})"


# ==========================================
# 22. MODULAR IF-THEN AUTOMATION RULE ENGINE (v0.9.6)
# ==========================================
class AutomationRule(db.Model):
    """
    Admin-configured visual IF-This-Then-Notify/Email rule.
    Evaluates safe structured conditions (no eval) on application events and dispatches
    localized Email and/or In-App Dashboard notifications.
    """
    __tablename__ = 'automation_rule'

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(150), nullable=False)
    description = db.Column(db.Text, nullable=True)
    trigger_event = db.Column(db.String(60), nullable=False, index=True)
    match_mode = db.Column(db.String(10), nullable=False, default='all')  # 'all' (AND) | 'any' (OR)
    conditions_json = db.Column(db.Text, nullable=False, default='[]')

    action_channels = db.Column(db.String(40), nullable=False, default='both')  # 'email' | 'in_app' | 'both'
    recipient_target = db.Column(db.String(40), nullable=False, default='all_admins')  # 'actor' | 'subject_teachers' | 'all_admins' | 'all_teachers' | 'custom_email'
    custom_recipients = db.Column(db.Text, nullable=True)

    subject_en = db.Column(db.String(200), nullable=False)
    subject_ku = db.Column(db.String(200), nullable=True)
    body_en = db.Column(db.Text, nullable=False)
    body_ku = db.Column(db.Text, nullable=True)

    is_critical = db.Column(db.Boolean, default=False)  # Overrides recipient email mute & quota guard
    cooldown_minutes = db.Column(db.Integer, nullable=False, default=0)
    is_enabled = db.Column(db.Boolean, default=True, index=True)
    delivery_mode = db.Column(db.String(16), nullable=False, default='queue')  # 'queue' | 'immediate'
    is_preset = db.Column(db.Boolean, default=False)
    preset_key = db.Column(db.String(50), unique=True, nullable=True)

    trigger_count = db.Column(db.Integer, nullable=False, default=0)
    last_triggered_at = db.Column(db.DateTime, nullable=True)
    created_by_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='SET NULL'), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    created_by = db.relationship('User', foreign_keys=[created_by_id])

    def parsed_conditions(self):
        import json
        try:
            data = json.loads(self.conditions_json or '[]')
            return data if isinstance(data, list) else []
        except Exception:
            return []

    def __repr__(self):
        return f"AutomationRule('{self.name}', Trigger: {self.trigger_event}, Enabled: {self.is_enabled})"


# ==========================================
# 23. FOOTER CONTACT ITEMS MODEL (v0.9.7)
# ==========================================
class FooterContactItem(db.Model):
    """
    Admin-managed contact & social links rendered in the global footer.
    Supports customizable ordering, visibility, labels, icons, display modes, and colors.
    """
    __tablename__ = 'footer_contact_item'

    id = db.Column(db.Integer, primary_key=True)
    item_type = db.Column(db.String(30), nullable=False, default='custom')
    label_en = db.Column(db.String(100), nullable=False)
    label_ku = db.Column(db.String(100), nullable=True)
    value = db.Column(db.String(300), nullable=False, default='')
    url = db.Column(db.String(500), nullable=True)
    icon_class = db.Column(db.String(80), nullable=False, default='fas fa-link')
    display_mode = db.Column(db.String(30), nullable=False, default='icon_and_label')
    color_style = db.Column(db.String(30), nullable=False, default='primary')
    custom_color = db.Column(db.String(20), nullable=True)
    is_visible = db.Column(db.Boolean, nullable=False, default=True)
    sort_order = db.Column(db.Integer, nullable=False, default=0)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    def display_label(self, lang='en'):
        en_lbl = (self.label_en or '').strip()
        ku_lbl = (self.label_ku or '').strip()
        return (ku_lbl or en_lbl) if lang == 'ku' else (en_lbl or ku_lbl)

    def resolved_href(self):
        from app.routes.helpers import normalize_contact_url
        return normalize_contact_url(self.item_type, self.value, self.url) or '#'

    def __repr__(self):
        return f"FooterContactItem({self.item_type}: '{self.label_en}', Order: {self.sort_order})"


# ==========================================
# 24. ADMIN AUDIT LOG MODEL (v0.9.11)
# ==========================================
class AdminAuditLog(db.Model):
    """
    Immutable audit log capturing sensitive administrative and staff actions
    (approvals, deletions, role changes, code resets, subject transfers, restores, rules).
    """
    __tablename__ = 'admin_audit_log'

    id = db.Column(db.Integer, primary_key=True)
    actor_user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='SET NULL'), nullable=True, index=True)
    actor_name = db.Column(db.String(120), nullable=False, default='System')
    actor_email = db.Column(db.String(120), nullable=True)
    action_type = db.Column(db.String(80), nullable=False, index=True)
    target_type = db.Column(db.String(60), nullable=True)
    target_id = db.Column(db.String(60), nullable=True)
    summary = db.Column(db.Text, nullable=False)
    details_json = db.Column(db.Text, nullable=True)
    ip_address = db.Column(db.String(64), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)

    actor_user = db.relationship('User', foreign_keys=[actor_user_id])

    def __repr__(self):
        return f"AdminAuditLog({self.action_type} by {self.actor_name} -> {self.target_type}:{self.target_id})"


# ==========================================
# 25. EXAM ATTEMPT ANSWERS (v0.9.12)
# ==========================================
class ExamAttemptAnswer(db.Model):
    """Per-question answer snapshot for Mistake Review, Weak Topics, and Distractor Analytics."""
    __tablename__ = 'exam_attempt_answer'

    id = db.Column(db.Integer, primary_key=True)
    exam_result_id = db.Column(db.Integer, db.ForeignKey('exam_result.id', ondelete='CASCADE'), nullable=False, index=True)
    question_id = db.Column(db.Integer, db.ForeignKey('question.id', ondelete='SET NULL'), nullable=True, index=True)
    private_question_id = db.Column(db.Integer, db.ForeignKey('private_question.id', ondelete='SET NULL'), nullable=True, index=True)
    selected_option = db.Column(db.String(5), nullable=True)
    correct_option = db.Column(db.String(5), nullable=False)
    is_correct = db.Column(db.Boolean, default=False, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    exam_result = db.relationship('ExamResult', backref=db.backref('attempt_answers', lazy=True, cascade='all, delete-orphan'))
    question = db.relationship('Question', foreign_keys=[question_id])
    private_question = db.relationship('PrivateQuestion', foreign_keys=[private_question_id])

    def __repr__(self):
        return f"ExamAttemptAnswer(Result:{self.exam_result_id}, Q:{self.question_id or self.private_question_id}, Correct:{self.is_correct})"


# ==========================================
# 26. WEAK TOPIC MASTERY (v0.9.12)
# ==========================================
class WeakTopicMastery(db.Model):
    """Spaced-repetition tracker for missed public questions; cleared after 2 correct answers in a row."""
    __tablename__ = 'weak_topic_mastery'

    id = db.Column(db.Integer, primary_key=True)
    student_record_id = db.Column(db.Integer, db.ForeignKey('student_record.id', ondelete='CASCADE'), nullable=False, index=True)
    question_id = db.Column(db.Integer, db.ForeignKey('question.id', ondelete='CASCADE'), nullable=False, index=True)
    subject_id = db.Column(db.Integer, db.ForeignKey('subject.id', ondelete='CASCADE'), nullable=False, index=True)
    miss_count = db.Column(db.Integer, nullable=False, default=1)
    practice_correct_streak = db.Column(db.Integer, nullable=False, default=0)
    is_mastered = db.Column(db.Boolean, nullable=False, default=False, index=True)
    last_missed_at = db.Column(db.DateTime, default=datetime.utcnow)
    last_practiced_at = db.Column(db.DateTime, nullable=True)

    student_record = db.relationship('Student', backref=db.backref('weak_topics', lazy=True, cascade='all, delete-orphan'))
    question = db.relationship('Question', backref=db.backref('weak_topic_entries', lazy=True, cascade='all, delete-orphan'))
    subject = db.relationship('Subject', backref=db.backref('weak_topic_entries', lazy=True, cascade='all, delete-orphan'))

    __table_args__ = (
        db.UniqueConstraint('student_record_id', 'question_id', name='uq_weak_topic_student_question'),
    )

    def __repr__(self):
        return f"WeakTopicMastery(Stu:{self.student_record_id}, Q:{self.question_id}, Mastered:{self.is_mastered})"


# ==========================================
# 27. LECTURE READING PROGRESS & BOOKMARKS (v0.9.12)
# ==========================================
class LectureProgress(db.Model):
    """Tracks manual completion and bookmarks per portal Student/Guest and Lecture."""
    __tablename__ = 'lecture_progress'

    id = db.Column(db.Integer, primary_key=True)
    student_record_id = db.Column(db.Integer, db.ForeignKey('student_record.id', ondelete='CASCADE'), nullable=False, index=True)
    page_id = db.Column(db.Integer, db.ForeignKey('page.id', ondelete='CASCADE'), nullable=False, index=True)
    subject_id = db.Column(db.Integer, db.ForeignKey('subject.id', ondelete='CASCADE'), nullable=False, index=True)
    is_completed = db.Column(db.Boolean, nullable=False, default=False, index=True)
    is_bookmarked = db.Column(db.Boolean, nullable=False, default=False, index=True)
    completed_at = db.Column(db.DateTime, nullable=True)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    student_record = db.relationship('Student', backref=db.backref('lecture_progress_entries', lazy=True, cascade='all, delete-orphan'))
    page = db.relationship('Page', backref=db.backref('lecture_progress_entries', lazy=True, cascade='all, delete-orphan'))
    subject = db.relationship('Subject', backref=db.backref('lecture_progress_entries', lazy=True, cascade='all, delete-orphan'))

    __table_args__ = (
        db.UniqueConstraint('student_record_id', 'page_id', name='uq_lecture_progress_student_page'),
    )

    def __repr__(self):
        return f"LectureProgress(Stu:{self.student_record_id}, Page:{self.page_id}, Done:{self.is_completed}, Star:{self.is_bookmarked})"


# ==========================================
# 28. ASYNC EMAIL QUEUE JOBS (v0.9.14)
# ==========================================
class EmailQueueJob(db.Model):
    """Persistent DB queue for asynchronous background email delivery and exponential retries."""
    __tablename__ = 'email_queue_job'

    id = db.Column(db.Integer, primary_key=True)
    recipient_email = db.Column(db.String(255), nullable=False, index=True)
    subject = db.Column(db.String(255), nullable=False)
    text_body = db.Column(db.Text, nullable=False)
    html_body = db.Column(db.Text, nullable=True)
    template_key = db.Column(db.String(80), nullable=True, index=True)
    email_category = db.Column(db.String(20), nullable=False, default='notification')
    unsubscribe_token = db.Column(db.String(255), nullable=True)
    lang = db.Column(db.String(10), nullable=False, default='en')
    bypass_quota = db.Column(db.Boolean, nullable=False, default=False)
    status = db.Column(db.String(20), nullable=False, default='pending', index=True)
    attempts = db.Column(db.Integer, nullable=False, default=0)
    max_retries = db.Column(db.Integer, nullable=False, default=3)
    next_attempt_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)
    last_error = db.Column(db.Text, nullable=True)
    sent_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    def __repr__(self):
        return f"EmailQueueJob({self.id}, To:{self.recipient_email}, Status:{self.status}, Att:{self.attempts})"


# ==========================================
# 29. SUBJECT BOOKMARKS (v1.0.0)
# ==========================================
class SubjectBookmark(db.Model):
    """Per-portal Student/Guest Subject bookmark; teacher-assigned ones are locked against removal."""
    __tablename__ = 'subject_bookmark'

    id = db.Column(db.Integer, primary_key=True)
    student_record_id = db.Column(db.Integer, db.ForeignKey('student_record.id', ondelete='CASCADE'), nullable=False, index=True)
    subject_id = db.Column(db.Integer, db.ForeignKey('subject.id', ondelete='CASCADE'), nullable=False, index=True)
    is_locked = db.Column(db.Boolean, nullable=False, default=False, index=True)
    locked_by_teacher_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='SET NULL'), nullable=True, index=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    student_record = db.relationship('Student', backref=db.backref('subject_bookmarks', lazy=True, cascade='all, delete-orphan'))
    subject = db.relationship('Subject', backref=db.backref('student_bookmarks', lazy=True, cascade='all, delete-orphan'))
    locked_by_teacher = db.relationship('User', foreign_keys=[locked_by_teacher_id])

    __table_args__ = (
        db.UniqueConstraint('student_record_id', 'subject_id', name='uq_subject_bookmark_student_subject'),
    )

    def __repr__(self):
        return f"SubjectBookmark(Stu:{self.student_record_id}, Subj:{self.subject_id}, Locked:{self.is_locked})"



# ==========================================
# 30. ACADEMIC DEPARTMENT MODEL (v1.1.0)
# ==========================================
class Department(db.Model):
    """Academic Department managed by Admins for grouping Teachers, Students, and Subjects."""
    __tablename__ = 'department'

    id = db.Column(db.Integer, primary_key=True)
    name_en = db.Column(db.String(100), unique=True, nullable=False, index=True)
    name_ku = db.Column(db.String(100), nullable=True)
    description_en = db.Column(db.Text, nullable=True)
    description_ku = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    def display_name(self, lang='en'):
        ku = (self.name_ku or '').strip()
        en = (self.name_en or '').strip()
        if lang == 'ku':
            return ku or en
        return en or ku

    def display_description(self, lang='en'):
        ku = (self.description_ku or '').strip()
        en = (self.description_en or '').strip()
        if lang == 'ku':
            return ku or en
        return en or ku

    def __repr__(self):
        return f"Department({self.id}: '{self.name_en}')"
