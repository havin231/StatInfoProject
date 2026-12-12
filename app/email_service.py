import base64
import hashlib
import hmac
import html
import json
import re
import secrets
import smtplib
import traceback
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from email.message import EmailMessage

import email_validator
from flask import current_app, has_request_context, request, session, url_for
from flask_babel import get_locale, gettext as _
from flask_login import current_user
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from app import db
from app.models import (
    AdminNotification, EmailLog, EmailQueueJob, EmailSenderAccount, EmailSettings,
    EmailTemplate, EmailVerification, ErrorReport, GuestAccount,
    PortalNotification, SecurityLog, Student, User
)

RETRY_BACKOFF_MINUTES = (2, 10, 30)

DEFAULT_QUEUE_POLICY = {
    'portal_notifications': 'queue',
    'admin_mirrors': 'queue',
    'daily_digests': 'queue',
    'automation_rules': 'queue',
    'bulk_welcome': 'queue',
    'essential_fallback': 'queue',
}

EMAIL_QUEUE_TYPE_META = [
    {
        'key': 'portal_notifications',
        'label_en': 'Portal Replies & Direct Messages',
        'label_ku': 'وەڵام و پەیامە ڕاستەوخۆکانی پۆرتاڵ',
        'desc_en': 'Comment replies, feedback replies, and teacher/admin messages sent to Students & Guests.',
        'desc_ku': 'وەڵامی لێدوان، وەڵامی فیدباک، و پەیامەکانی مامۆستا/بەڕێوەبەر بۆ قوتابیان و میوانان.',
    },
    {
        'key': 'admin_mirrors',
        'label_en': 'Admin Notification Email Mirrors',
        'label_ku': 'ئیمەیڵی ئاگادارکردنەوە خێراکانی بەڕێوەبەر',
        'desc_en': 'Instant alert emails mirroring dashboard notifications (comments, feedback, requests, 500 errors).',
        'desc_ku': 'ناردنی کۆپی ئیمەیڵی ئاگادارکردنەوەکانی داشبۆرد (لێدوان، فیدباک، داواکاری، هەڵەی 500).',
    },
    {
        'key': 'daily_digests',
        'label_en': 'Admin Daily Summary Digests',
        'label_ku': 'پوختەی ڕۆژانەی بەڕێوەبەر',
        'desc_en': 'Daily summary batches compiled for Admins configured on Daily Digest mode.',
        'desc_ku': 'کۆکردنەوەی پوختەی ئاگادارکردنەوەکانی ڕۆژانە بۆ بەڕێوەبەرەکان.',
    },
    {
        'key': 'automation_rules',
        'label_en': 'IF-THEN Automation Rule Emails',
        'label_ku': 'ئیمەیڵی یاسا خۆکارەکانی IF-THEN',
        'desc_en': 'Dynamic trigger-based emails dispatched by custom or preset Automation Rules.',
        'desc_ku': 'ئەو ئیمەیڵانەی بە شێوەی خۆکار لەلایەن یاساکانی IF-THEN دەنێردرێن.',
    },
    {
        'key': 'bulk_welcome',
        'label_en': 'Bulk Student Import Welcome Emails',
        'label_ku': 'ئیمەیڵی بەخێرهاتنی هاوردەکردنی بەکۆمەڵی قوتابیان',
        'desc_en': 'Credential emails sent to newly imported/promoted students during CSV/Excel batch imports.',
        'desc_ku': 'ئیمەیڵی کۆد و بەخێرهاتن کاتێک قوتابیان بە کۆمەڵ لە CSV/Excel هاوردە دەکرێن.',
    },
    {
        'key': 'essential_fallback',
        'label_en': 'OTP & Reset Failure Auto-Retry',
        'label_ku': 'دووبارە هەوڵدانەوەی خۆکار بۆ OTP و گەڕاندنەوەی وشەی نهێنی',
        'desc_en': 'OTPs & password resets always attempt immediate send; if queued here, transient outages retry automatically in 2m.',
        'desc_ku': 'کۆدی OTP و وشەی نهێنی هەمیشە دەستبەجێ دەنێردرێن؛ ئەگەر چالاک بێت لە کاتی کێشەدا دوای ٢ خولەک هەوڵ دەدرێتەوە.',
    },
]

# v1.0.0: Granular Per-Specific-Email Routing Controls (All 23 System Templates)
EMAIL_TEMPLATE_QUEUE_GROUPS = [
    {'key': 'security', 'label_en': 'Security & Authentication', 'label_ku': 'ئاسایش و سەلماندن'},
    {'key': 'portal', 'label_en': 'Portal, Students & Guests', 'label_ku': 'پۆرتاڵ، قوتابیان و میوانان'},
    {'key': 'staff', 'label_en': 'Staff & Teacher Applications', 'label_ku': 'ستاف و داواکاری مامۆستایان'},
    {'key': 'notifications', 'label_en': 'Notifications, Replies & Digests', 'label_ku': 'ئاگادارکردنەوە، وەڵام و پوختەکان'},
    {'key': 'system', 'label_en': 'System, Errors & Backups', 'label_ku': 'سیستەم، هەڵەکان و پاشەکەوت'},
]

EMAIL_TEMPLATE_QUEUE_META = [
    # 1. Security & Authentication
    {
        'key': 'email_verification_otp', 'group': 'security', 'default_mode': 'immediate', 'time_sensitive': True,
        'title_en': 'Email Verification OTP (6-Digit)', 'title_ku': 'کۆدی سەلماندنی ئیمەیڵ (OTP)',
        'desc_en': '6-digit verification code sent during Teacher Apply or staff email verification.',
        'desc_ku': 'کۆدی ٦ ژمارەیی سەلماندن لە کاتی داواکاری مامۆستا یان سەلماندنی ئیمەیڵی ستاف.',
    },
    {
        'key': 'password_reset_request', 'group': 'security', 'default_mode': 'immediate', 'time_sensitive': True,
        'title_en': 'Staff Password Reset Link', 'title_ku': 'بەستەری گۆڕینی وشەی نهێنی ستاف',
        'desc_en': '30-minute single-use password recovery link requested on Forgot Password.',
        'desc_ku': 'بەستەری ٣٠ خولەکی گەڕاندنەوەی وشەی نهێنی بۆ مامۆستا و بەڕێوەبەرەکان.',
    },
    {
        'key': 'password_reset_success', 'group': 'security', 'default_mode': 'immediate', 'time_sensitive': False,
        'title_en': 'Password Reset Confirmation', 'title_ku': 'دڵنیاکردنەوەی گۆڕینی وشەی نهێنی',
        'desc_en': 'Security confirmation emailed after a staff password is changed.',
        'desc_ku': 'ئاگادارکردنەوەی ئەمنی دوای گۆڕینی وشەی نهێنی ستاف.',
    },
    {
        'key': 'portal_otp_reminder', 'group': 'security', 'default_mode': 'immediate', 'time_sensitive': False,
        'title_en': 'Portal Anti-Hijack Security Notice', 'title_ku': 'ئاگادارکردنەوەی ئەمنی دژە-دزینی پۆرتاڵ',
        'desc_en': 'Legacy/security reminder notice for portal access link verification.',
        'desc_ku': 'ئاگادارکردنەوەی ئەمنی بۆ پاراستنی دەستگەیشتن بە پۆرتاڵ.',
    },
    {
        'key': 'portal_otp_hijack_warning', 'group': 'security', 'default_mode': 'immediate', 'time_sensitive': True,
        'title_en': 'Portal Suspicious Device Challenge Alert', 'title_ku': 'ئاگاداری هەوڵدانی ئامێری نامۆ لە پۆرتاڵ',
        'desc_en': 'Alert emailed when someone opens a shared portal link from a different browser.',
        'desc_ku': 'ئاگادارکردنەوە کاتێک بەستەری پۆرتاڵ لە ئامێرێکی جیاوازەوە دەکرێتەوە.',
    },
    # 2. Portal, Students & Guests
    {
        'key': 'guest_unified_code', 'group': 'portal', 'default_mode': 'immediate', 'time_sensitive': False,
        'title_en': 'Guest Registration 8-Char Access Code', 'title_ku': 'کۆدی ٨ پیتی تۆماربوونی میوان',
        'desc_en': '8-character personal access code sent right after Guest sign-up or Admin guest creation.',
        'desc_ku': 'کۆدی ٨ پیتی دەستگەیشتن دوای خۆتۆمارکردنی میوان یان دروستکردنی لەلایەن بەڕێوەبەرەوە.',
    },
    {
        'key': 'guest_code_resend', 'group': 'portal', 'default_mode': 'immediate', 'time_sensitive': True,
        'title_en': 'Forgot Code / Access Code Resend', 'title_ku': 'دووبارە ناردنەوەی کۆدی لەبیرچوو',
        'desc_en': 'Resends the existing 8-character code when requested via "Forgot Code?".',
        'desc_ku': 'دووبارە ناردنی کۆدی ٨ پیتی کاتێک بەکارهێنەر کرتە لە "کۆدم لەبیرچووە" دەکات.',
    },
    {
        'key': 'student_account_welcome', 'group': 'portal', 'default_mode': 'queue', 'time_sensitive': False,
        'title_en': 'New Student Welcome & 8-Char Code', 'title_ku': 'بەخێرهاتنی قوتابی نوێ و کۆدی ٨ پیتی',
        'desc_en': 'Sent when a Teacher/Admin creates a Student account or imports students in bulk.',
        'desc_ku': 'دەنێردرێت کاتێک مامۆستا/بەڕێوەبەر قوتابی دروست دەکات یان بە کۆمەڵ هاوردەی دەکات.',
    },
    {
        'key': 'guest_promoted_to_student', 'group': 'portal', 'default_mode': 'queue', 'time_sensitive': False,
        'title_en': 'Guest Promoted to Student Notice', 'title_ku': 'ئاگاداری بەرزکردنەوەی میوان بۆ قوتابی',
        'desc_en': 'Notifies a Guest when attached/promoted to a Student roster (keeping their code).',
        'desc_ku': 'ئاگاداری میوان دەکاتەوە کاتێک دەبێتە قوتابی فەرمی و هەمان کۆدی دەمێنێتەوە.',
    },
    {
        'key': 'student_new_teacher_assigned', 'group': 'portal', 'default_mode': 'queue', 'time_sensitive': False,
        'title_en': 'Additional Teacher Assigned to Student', 'title_ku': 'دیاریکردنی مامۆستای نوێ بۆ قوتابی',
        'desc_en': 'Notifies an existing Student when shared/linked to another Teacher.',
        'desc_ku': 'ئاگاداری قوتابی دەکاتەوە کاتێک بە مامۆستایەکی ترەوە دەبەسترێتەوە.',
    },
    {
        'key': 'student_code_regenerated', 'group': 'portal', 'default_mode': 'queue', 'time_sensitive': False,
        'title_en': 'Regenerated 8-Char Access Code', 'title_ku': 'کۆدی نوێکراوەی ٨ پیتی',
        'desc_en': 'Emailed when Staff or Admin regenerates a Student/Guest 8-character code.',
        'desc_ku': 'دەنێردرێت کاتێک ستاف یان بەڕێوەبەر کۆدێکی نوێ بۆ قوتابی/میوان دروست دەکات.',
    },
    {
        'key': 'hidden_exam_assigned', 'group': 'portal', 'default_mode': 'queue', 'time_sensitive': False,
        'title_en': 'Hidden / Private Exam Link Invitation', 'title_ku': 'بانگهێشتی تاقیکردنەوەی شاردراوە',
        'desc_en': 'Direct Hidden Exam URL and student code emailed when assigned by a Teacher.',
        'desc_ku': 'بەستەری تاقیکردنەوەی شاردراوە و کۆدی تایبەت کاتێک مامۆستا خوێندکار هەڵدەبژێرێت.',
    },
    # 3. Staff & Teacher Applications
    {
        'key': 'teacher_request_approved', 'group': 'staff', 'default_mode': 'immediate', 'time_sensitive': False,
        'title_en': 'Teacher Application Approved', 'title_ku': 'پەسەندکردنی داواکاری مامۆستا',
        'desc_en': 'Approval welcome email sent to a teacher applicant when Admin approves their request.',
        'desc_ku': 'ئیمەیڵی پیرۆزبایی و پەسەندکردن بۆ داواکاری مامۆستا دوای بڕیاری بەڕێوەبەر.',
    },
    {
        'key': 'teacher_request_rejected', 'group': 'staff', 'default_mode': 'immediate', 'time_sensitive': False,
        'title_en': 'Teacher Application Rejected', 'title_ku': 'ڕەتکردنەوەی داواکاری مامۆستا',
        'desc_en': 'Notification emailed to an applicant with Admin note when declined.',
        'desc_ku': 'ئاگادارکردنەوە و تێبینی بەڕێوەبەر کاتێک داواکاری مامۆستا ڕەت دەکرێتەوە.',
    },
    {
        'key': 'staff_account_welcome', 'group': 'staff', 'default_mode': 'immediate', 'time_sensitive': False,
        'title_en': 'Admin-Created Staff Account Welcome', 'title_ku': 'بەخێرهاتنی هەژماری ستافی نوێ',
        'desc_en': 'Login credentials emailed when an Admin directly adds a Teacher or Admin user.',
        'desc_ku': 'زانیاری چوونەژوورەوە کاتێک بەڕێوەبەر ڕاستەوخۆ مامۆستا یان بەڕێوەبەر زیاد دەکات.',
    },
    # 4. Notifications, Replies & Digests
    {
        'key': 'portal_comment_reply', 'group': 'notifications', 'default_mode': 'queue', 'time_sensitive': False,
        'title_en': 'Lecture Comment Reply Alert', 'title_ku': 'ئاگاداری وەڵامدانەوەی لێدوانی وانە',
        'desc_en': 'Notifies a Student/Guest when staff replies to their lecture comment.',
        'desc_ku': 'ئاگاداری قوتابی/میوان دەکاتەوە کاتێک ستاف وەڵامی لێدوانەکەی دەداتەوە.',
    },
    {
        'key': 'portal_feedback_reply', 'group': 'notifications', 'default_mode': 'queue', 'time_sensitive': False,
        'title_en': 'Admin Feedback Reply Alert', 'title_ku': 'ئاگاداری وەڵامی فیدباک لەلایەن بەڕێوەبەرەوە',
        'desc_en': 'Sent when an Admin replies to a user feedback submission.',
        'desc_ku': 'دەنێردرێت کاتێک بەڕێوەبەر وەڵامی فیدباکی بەکارهێنەر دەداتەوە.',
    },
    {
        'key': 'portal_staff_message', 'group': 'notifications', 'default_mode': 'queue', 'time_sensitive': False,
        'title_en': 'Direct Staff-to-Student/Guest Message', 'title_ku': 'پەیامی ڕاستەوخۆی ستاف بۆ قوتابی/میوان',
        'desc_en': 'Email copy of direct portal messages sent from Teachers or Admins.',
        'desc_ku': 'کۆپی ئیمەیڵی پەیامە ڕاستەوخۆکان لە مامۆستا یان بەڕێوەبەرەوە.',
    },
    {
        'key': 'admin_notification_alert', 'group': 'notifications', 'default_mode': 'queue', 'time_sensitive': False,
        'title_en': 'Admin Dashboard Notification Mirror', 'title_ku': 'کۆپی ئاگادارکردنەوەی داشبۆردی بەڕێوەبەر',
        'desc_en': 'Instant mirror email sent to Admins configured in instant mirror mode.',
        'desc_ku': 'کۆپی خێرای ئاگادارکردنەوەکان بۆ بەڕێوەبەرەکان.',
    },
    {
        'key': 'admin_daily_digest', 'group': 'notifications', 'default_mode': 'queue', 'time_sensitive': False,
        'title_en': 'Admin Daily Summary Digest', 'title_ku': 'پوختەی ڕۆژانەی بەڕێوەبەر',
        'desc_en': 'Daily batched digest summarizing unread dashboard alerts.',
        'desc_ku': 'کۆکردنەوەی پوختەی ئاگادارکردنەوە نەخوێندراوەکانی ڕۆژانە.',
    },
    # 5. System, Errors & Backups
    {
        'key': 'server_error_alert', 'group': 'system', 'default_mode': 'immediate', 'time_sensitive': False,
        'title_en': '500 Server Error Crash Alert', 'title_ku': 'ئاگاداری تێکچوونی سێرڤەر (500 Error)',
        'desc_en': 'Notifies Admins immediately when an unhandled 500 server exception occurs.',
        'desc_ku': 'بەڕێوەبەران ئاگادار دەکاتەوە کاتێک هەڵەی سێرڤەری 500 ڕوودەدات.',
    },
    {
        'key': 'error_resolved_notice', 'group': 'system', 'default_mode': 'queue', 'time_sensitive': False,
        'title_en': 'Reported Crash Resolved Notice', 'title_ku': 'ئاگاداری چارەسەرکردنی کێشەی ڕاپۆرتکراو',
        'desc_en': 'Emails the affected user when Admin marks a 500 bug report resolved.',
        'desc_ku': 'ئاگاداری بەکارهێنەر دەکاتەوە کاتێک بەڕێوەبەر کێشە تۆمارکراوەکە چارەسەر دەکات.',
    },
    {
        'key': 'scheduled_backup_email', 'group': 'system', 'default_mode': 'immediate', 'time_sensitive': True,
        'title_en': 'Automated Backup & Pre-Import Safety ZIP', 'title_ku': 'پاشەکەوتی خۆکار و فایلی ZIP ی پێش هاوردەکردن',
        'desc_en': 'Sends scheduled full CSV backup ZIPs (always forced immediate if Emergency Mode is ON).',
        'desc_ku': 'فایلی ZIP ی پاشەکەوتی خۆکار دەنێرێت (لە دۆخی بەپەلەدا هەمیشە دەستبەجێ دەنێردرێت).',
    },
]

DEFAULT_TEMPLATE_QUEUE_POLICY = {
    item['key']: item['default_mode'] for item in EMAIL_TEMPLATE_QUEUE_META
}

_LEGACY_CATEGORY_TO_TEMPLATE_MAP = {
    'email_verification_otp': 'essential_fallback',
    'password_reset_request': 'essential_fallback',
    'portal_comment_reply': 'portal_notifications',
    'portal_feedback_reply': 'portal_notifications',
    'portal_staff_message': 'portal_notifications',
    'admin_notification_alert': 'admin_mirrors',
    'admin_daily_digest': 'daily_digests',
    'student_account_welcome': 'bulk_welcome',
}


def get_template_queue_policy(settings=None):
    """Return normalized dict mapping each of the 23 system `template_key`s to 'queue' or 'immediate'."""
    settings = settings or get_email_settings()
    policy = dict(DEFAULT_TEMPLATE_QUEUE_POLICY)
    raw = getattr(settings, 'queue_policy_json', None)
    if raw:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                for tpl_key in DEFAULT_TEMPLATE_QUEUE_POLICY:
                    val = (parsed.get(tpl_key) or '').strip().lower()
                    if val in ('queue', 'immediate'):
                        policy[tpl_key] = val
                    else:
                        leg_cat = _LEGACY_CATEGORY_TO_TEMPLATE_MAP.get(tpl_key)
                        if leg_cat:
                            leg_val = (parsed.get(leg_cat) or '').strip().lower()
                            if leg_val in ('queue', 'immediate'):
                                policy[tpl_key] = leg_val
        except Exception:
            pass
    return policy


def should_queue_template(template_key, settings=None, emergency=False):
    """Return True if specific `template_key` should go into EmailQueueJob, False for immediate send."""
    if emergency:
        return False
    if not template_key or template_key not in DEFAULT_TEMPLATE_QUEUE_POLICY:
        return True
    return get_template_queue_policy(settings).get(template_key, DEFAULT_TEMPLATE_QUEUE_POLICY[template_key]) == 'queue'


def get_queue_policy(settings=None):
    """Return normalized dict mapping legacy category keys AND specific template keys cleanly."""
    settings = settings or get_email_settings()
    policy = dict(DEFAULT_QUEUE_POLICY)
    raw = getattr(settings, 'queue_policy_json', None)
    if raw:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                for k in DEFAULT_QUEUE_POLICY:
                    val = (parsed.get(k) or '').strip().lower()
                    if val in ('queue', 'immediate'):
                        policy[k] = val
                for k in DEFAULT_TEMPLATE_QUEUE_POLICY:
                    val = (parsed.get(k) or '').strip().lower()
                    if val in ('queue', 'immediate'):
                        policy[k] = val
        except Exception:
            pass
    return policy


def should_queue_email_type(email_type, settings=None):
    """Return True if `email_type` should be placed in EmailQueueJob, False for immediate send."""
    if not email_type:
        return True
    if email_type in DEFAULT_TEMPLATE_QUEUE_POLICY:
        return should_queue_template(email_type, settings=settings)
    if email_type not in DEFAULT_QUEUE_POLICY:
        return True
    return get_queue_policy(settings).get(email_type, 'queue') == 'queue'

DISPOSABLE_EMAIL_DOMAINS = {
    '10minutemail.com', '10minutemail.net', 'burnermail.io', 'dispostable.com',
    'fakeinbox.com', 'getnada.com', 'guerrillamail.biz', 'guerrillamail.com',
    'guerrillamail.de', 'guerrillamail.info', 'guerrillamail.net', 'guerrillamail.org',
    'maildrop.cc', 'mailinator.com', 'mailinator.net', 'mailness.com', 'mohmal.com',
    'sharklasers.com', 'temp-mail.io', 'temp-mail.org', 'tempmail.com',
    'tempmail.net', 'tempmailaddress.com', 'throwawaymail.com', 'trashmail.com',
    'trashmail.net', 'yopmail.com', 'yopmail.fr', 'yopmail.net',
}

NOTIFICATION_CATEGORY_TEMPLATES = {
    'admin_notification_alert',
    'admin_daily_digest',
    'error_resolved_notice',
    'portal_comment_reply',
    'portal_feedback_reply',
    'portal_staff_message',
    'student_new_teacher_assigned',
}

DEFAULT_EMAIL_TEMPLATES = [
    {
        'template_key': 'email_verification_otp',
        'name_en': 'Email Verification Code (Staff)',
        'name_ku': 'کۆدی دڵنیاکردنەوەی ئیمەیڵ (ستاف)',
        'description_en': 'Sent to confirm a real email address for Teacher signups and Staff email changes.',
        'description_ku': 'دەنێردرێت بۆ دڵنیابوونەوە لە ئیمەیڵی ڕاستەقینەی داواکاری مامۆستا و گۆڕینی ئیمەیڵی ستاف.',
        'subject_en': '{site_name} — Your Email Verification Code: {code}',
        'subject_ku': '{site_name} — کۆدی دڵنیاکردنەوەی ئیمەیڵەکەت: {code}',
        'body_en': (
            'Hello,\n\n'
            'Please use this 6-digit verification code to confirm your email ({email}) on {site_name}:\n\n'
            'Verification Code: {code}\n\n'
            'This code expires in {expires_minutes} minutes.\n'
            'If you did not request this code, you can ignore this email.'
        ),
        'body_ku': (
            'سڵاو،\n\n'
            'تکایە ئەم کۆدە ٦ ژمارەییە بەکاربهێنە بۆ دڵنیاکردنەوەی ئیمەیڵەکەت ({email}) لە {site_name}:\n\n'
            'کۆدی دڵنیاکردنەوە: {code}\n\n'
            'ئەم کۆدە لە ماوەی {expires_minutes} خولەکدا بەسەردەچێت.\n'
            'ئەگەر تۆ داوای ئەم کۆدەت نەکردووە، دەتوانیت ئەم ئیمەیڵە پشتگوێ بخەیت.'
        ),
        'placeholders_hint': '{code}, {expires_minutes}, {site_name}, {email}',
        'is_enabled': True,
    },
    {
        'template_key': 'guest_unified_code',
        'name_en': 'Welcome Guest — Personal 8-Char Access Code',
        'name_ku': 'بەخێربێیت میوان — کۆدی ٨ پیتی چوونەژوورەوە',
        'description_en': 'Sent automatically when a Guest signs up with their 8-character access code to sign in.',
        'description_ku': 'خۆکارانە دەنێردرێت کاتێک میوان هەژمار دروست دەکات لەگەڵ کۆدە ٨ پیتییەکەی بۆ چوونەژوورەوە.',
        'subject_en': '{site_name} — Your Personal 8-Character Access Code: {code}',
        'subject_ku': '{site_name} — کۆدە ٨ پیتییە تایبەتەکەت: {code}',
        'body_en': (
            'Hello {name},\n\n'
            'Welcome to {site_name}! Your Guest account ({email}) has been created.\n\n'
            'Your personal 8-character Access Code is: {code}\n\n'
            'Sign in using your email and this 8-character code here: {portal_url}\n'
            'Keep this code safe — you will use it to take exams/quizzes, comment, submit feedback, and open your personal dashboard.'
        ),
        'body_ku': (
            'سڵاو {name}،\n\n'
            'بەخێربێیت بۆ {site_name}! هەژماری میوانەکەت ({email}) دروست کرا.\n\n'
            'کۆدە ٨ پیتییە تایبەتەکەت بریتییە لە: {code}\n\n'
            'بە ئیمەیڵ و ئەم کۆدە ٨ پیتییە لێرەوە بچۆ ژوورەوە: {portal_url}\n'
            'ئەم کۆدە بپارێزە — بەکاردێت بۆ تاقیکردنەوەکان، لێدوان، فیدباک و داشبۆردی کەسیت.'
        ),
        'placeholders_hint': '{name}, {code}, {email}, {portal_url}, {site_name}',
        'is_enabled': True,
    },
    {
        'template_key': 'guest_code_resend',
        'name_en': 'Forgot Code — Resend 8-Char Access Code',
        'name_ku': 'ناردنەوەی کۆدی ٨ پیتی چوونەژوورەوە',
        'description_en': 'Sent when a Guest or Student clicks Forgot Code to recover their 8-character access code via email.',
        'description_ku': 'دەنێردرێت کاتێک میوان یان قوتابی داوای ناردنەوەی کۆدە ٨ پیتییەکەی دەکات بۆ ئیمەیڵەکەی.',
        'subject_en': '{site_name} — Your 8-Character Access Code',
        'subject_ku': '{site_name} — کۆدە ٨ پیتییەکەت',
        'body_en': (
            'Hello {name},\n\n'
            'You requested your 8-character Access Code for {email} on {site_name}.\n\n'
            'Your 8-character Access Code is: {code}\n\n'
            'Sign in with your email and this code here: {portal_url}'
        ),
        'body_ku': (
            'سڵاو {name}،\n\n'
            'تۆ داوای کۆدە ٨ پیتییەکەت کرد بۆ ئیمەیڵی {email} لە {site_name}.\n\n'
            'کۆدە ٨ پیتییەکەت بریتییە لە: {code}\n\n'
            'بە ئیمەیڵ و ئەم کۆدە لێرەوە بچۆ ژوورەوە: {portal_url}'
        ),
        'placeholders_hint': '{name}, {code}, {email}, {portal_url}, {site_name}',
        'is_enabled': True,
    },
    {
        'template_key': 'teacher_request_approved',
        'name_en': 'Teacher Signup Request Approved',
        'name_ku': 'پەسەندکردنی داواکاری مامۆستا',
        'description_en': 'Sent automatically when an Admin approves a teacher signup application.',
        'description_ku': 'خۆکارانە دەنێردرێت کاتێک بەڕێوەبەر داواکاری هەژماری مامۆستا پەسەند دەکات.',
        'subject_en': '{site_name} — Your Teacher Account Has Been Approved',
        'subject_ku': '{site_name} — هەژماری مامۆستاییت پەسەند کرا',
        'body_en': (
            'Hello {name},\n\n'
            'Good news! Your teacher account application for {email} on {site_name} has been approved.\n\n'
            'You can now log in here: {login_url}\n'
            '{admin_note}'
        ),
        'body_ku': (
            'سڵاو {name}،\n\n'
            'هەواڵێکی خۆش! داواکاری هەژماری مامۆستاییت بۆ ئیمەیڵی {email} لە {site_name} پەسەند کرا.\n\n'
            'ئێستا دەتوانیت لێرەوە بچیتە ژوورەوە: {login_url}\n'
            '{admin_note}'
        ),
        'placeholders_hint': '{name}, {email}, {login_url}, {site_name}, {admin_note}',
        'is_enabled': True,
    },
    {
        'template_key': 'teacher_request_rejected',
        'name_en': 'Teacher Signup Request Declined',
        'name_ku': 'ڕەتکردنەوەی داواکاری مامۆستا',
        'description_en': 'Sent automatically when an Admin rejects a teacher signup application.',
        'description_ku': 'خۆکارانە دەنێردرێت کاتێک بەڕێوەبەر داواکاری هەژماری مامۆستا ڕەتدەکاتەوە.',
        'subject_en': '{site_name} — Update Regarding Your Teacher Application',
        'subject_ku': '{site_name} — زانیاری دەربارەی داواکاری مامۆستاییت',
        'body_en': (
            'Hello {name},\n\n'
            'Thank you for applying to teach on {site_name} ({email}).\n'
            'Unfortunately, your application was not approved at this time.\n'
            '{admin_note}'
        ),
        'body_ku': (
            'سڵاو {name}،\n\n'
            'سوپاس بۆ پێشکەشکردنی داواکاری مامۆستایی لە {site_name} ({email}).\n'
            'بەداخەوە لەم کاتەدا داواکارییەکەت پەسەند نەکرا.\n'
            '{admin_note}'
        ),
        'placeholders_hint': '{name}, {email}, {site_name}, {admin_note}',
        'is_enabled': True,
    },
    {
        'template_key': 'staff_account_welcome',
        'name_en': 'New Staff Account Created (Welcome)',
        'name_ku': 'بەخێرهێنانی هەژماری ستافی نوێ',
        'description_en': 'Sent automatically when an Admin directly creates a new Teacher or Admin account.',
        'description_ku': 'خۆکارانە دەنێردرێت کاتێک بەڕێوەبەر هەژمارێکی نوێی مامۆستا یان بەڕێوەبەر دروست دەکات.',
        'subject_en': '{site_name} — Your {role} Account Is Ready',
        'subject_ku': '{site_name} — هەژمارەکەت وەک {role} ئامادەیە',
        'body_en': (
            'Hello {name},\n\n'
            'An administrator created a {role} account for you on {site_name} with email {email}.\n\n'
            'Log in here: {login_url}\n'
            'You can verify or update your email and password anytime inside your dashboard.'
        ),
        'body_ku': (
            'سڵاو {name}،\n\n'
            'بەڕێوەبەر هەژمارێکی ({role})ی بۆ دروست کردیت لە {site_name} بە ئیمەیڵی {email}.\n\n'
            'لێرەوە بچۆ ژوورەوە: {login_url}\n'
            'دەتوانیت لە هەر کاتێکدا لە داشبۆردەکەت ئیمەیڵ و وشەی نهێنیت نوێ بکەیتەوە یان دڵنیای بکەیتەوە.'
        ),
        'placeholders_hint': '{name}, {email}, {role}, {login_url}, {site_name}',
        'is_enabled': True,
    },
    {
        'template_key': 'password_reset_request',
        'name_en': 'Staff Password Reset Link',
        'name_ku': 'لینکی گۆڕینی وشەی نهێنی ستاف',
        'description_en': 'Sent when a Teacher or Admin requests a password reset from the login page.',
        'description_ku': 'دەنێردرێت کاتێک مامۆستا یان بەڕێوەبەر داوای گۆڕینی وشەی نهێنی دەکات لە پەڕەی چوونەژوورەوە.',
        'subject_en': '{site_name} — Reset Your Password',
        'subject_ku': '{site_name} — گۆڕینی وشەی نهێنییەکەت',
        'body_en': (
            'Hello {name},\n\n'
            'We received a request to reset the password for your {site_name} account ({email}).\n\n'
            'Click the personal link below to choose a new password (valid for {expires_minutes} minutes):\n'
            '{reset_url}\n\n'
            'If you did not request a password reset, you can safely ignore this email.'
        ),
        'body_ku': (
            'سڵاو {name}،\n\n'
            'داواکاری گۆڕینی وشەی نهێنیمان بۆ هەژمارەکەت ({email}) لە {site_name} پێگەیشت.\n\n'
            'ئەم لینکە تایبەتە بکەرەوە بۆ دانانی وشەی نهێنی نوێ (بۆ ماوەی {expires_minutes} خولەک کاردەکات):\n'
            '{reset_url}\n\n'
            'ئەگەر تۆ ئەم داواکارییەت نەکردووە، دەتوانیت ئەم ئیمەیڵە پشتگوێ بخەیت.'
        ),
        'placeholders_hint': '{name}, {email}, {reset_url}, {expires_minutes}, {site_name}',
        'is_enabled': True,
    },
    {
        'template_key': 'password_reset_success',
        'name_en': 'Password Changed Confirmation',
        'name_ku': 'دڵنیاکردنەوەی گۆڕینی وشەی نهێنی',
        'description_en': 'Sent automatically after a Teacher or Admin resets their password via reset link.',
        'description_ku': 'خۆکارانە دەنێردرێت دوای ئەوەی مامۆستا یان بەڕێوەبەر وشەی نهێنی دەگۆڕێت.',
        'subject_en': '{site_name} — Your Password Was Successfully Changed',
        'subject_ku': '{site_name} — وشەی نهێنییەکەت بە سەرکەوتوویی گۆڕدرا',
        'body_en': (
            'Hello {name},\n\n'
            'Your password for {site_name} ({email}) was changed successfully on {reset_time}.\n\n'
            'You can sign in here: {login_url}\n\n'
            'If you did not perform this change, contact a system administrator immediately.'
        ),
        'body_ku': (
            'سڵاو {name}،\n\n'
            'وشەی نهێنی هەژمارەکەت لە {site_name} ({email}) بە سەرکەوتوویی لە کاتی {reset_time} گۆڕدرا.\n\n'
            'دەتوانیت لێرەوە بچیتە ژوورەوە: {login_url}\n\n'
            'ئەگەر تۆ ئەم گۆڕانکارییەت نەکردووە، دەستبەجێ پەیوەندی بە بەڕێوەبەری سیستەمەوە بکە.'
        ),
        'placeholders_hint': '{name}, {email}, {login_url}, {reset_time}, {site_name}',
        'is_enabled': True,
    },
    {
        'template_key': 'admin_notification_alert',
        'name_en': 'Admin Instant Notification Email',
        'name_ku': 'ئاگادارکردنەوەی دەستبەجێی بەڕێوەبەر',
        'description_en': 'Sent to subscribed Admins when important Admin notifications occur.',
        'description_ku': 'دەنێردرێت بۆ بەڕێوەبەرە بەشداربووەکان کاتێک ئاگادارکردنەوەی گرنگ دروست دەبێت.',
        'subject_en': '{site_name} [{notification_type}] — {title}',
        'subject_ku': '{site_name} [{notification_type}] — {title}',
        'body_en': (
            'Hello {admin_name},\n\n'
            'New Admin Notification ({notification_type}):\n'
            'Title: {title}\n'
            'Actor: {actor_name}\n\n'
            '{message}\n\n'
            'Open in Admin Portal: {action_url}'
        ),
        'body_ku': (
            'سڵاو {admin_name}،\n\n'
            'ئاگادارکردنەوەی نوێی بەڕێوەبەر ({notification_type}):\n'
            'ناونیشان: {title}\n'
            'بەکارهێنەر: {actor_name}\n\n'
            '{message}\n\n'
            'کردنەوە لە پەنێڵی بەڕێوەبەر: {action_url}'
        ),
        'placeholders_hint': '{admin_name}, {notification_type}, {title}, {message}, {actor_name}, {action_url}, {site_name}',
        'is_enabled': True,
    },
    {
        'template_key': 'admin_daily_digest',
        'name_en': 'Admin Daily Notification Digest',
        'name_ku': 'پوختەی ڕۆژانەی ئاگادارکردنەوەکانی بەڕێوەبەر',
        'description_en': 'Daily summary email sent to Admins configured for Daily Digest mode.',
        'description_ku': 'ئیمەیڵی پوختەی ڕۆژانە دەنێردرێت بۆ ئەو بەڕێوەبەرانەی دۆخی ڕۆژانەیان هەڵبژاردووە.',
        'subject_en': '{site_name} — Daily Admin Summary ({total_count} item(s))',
        'subject_ku': '{site_name} — پوختەی ڕۆژانەی بەڕێوەبەر ({total_count} بابەت)',
        'body_en': (
            'Hello {admin_name},\n\n'
            'Here is your summary of Admin notifications for {summary_date} ({total_count} item(s)):\n\n'
            '{digest_body}\n\n'
            'Open Admin Notifications: {dashboard_url}'
        ),
        'body_ku': (
            'سڵاو {admin_name}،\n\n'
            'ئەمە پوختەی ئاگادارکردنەوەکانی بەڕێوەبەرە بۆ {summary_date} ({total_count} بابەت):\n\n'
            '{digest_body}\n\n'
            'کردنەوەی ئاگادارکردنەوەکان: {dashboard_url}'
        ),
        'placeholders_hint': '{admin_name}, {summary_date}, {total_count}, {digest_body}, {dashboard_url}, {site_name}',
        'is_enabled': True,
    },
    {
        'template_key': 'server_error_alert',
        'name_en': 'Server Error (500) Crash Alert',
        'name_ku': 'ئاگادارکردنەوەی هەڵەی سێرڤەر (500)',
        'description_en': 'Sent to Admins automatically when a visitor or user encounters an unexpected 500 error.',
        'description_ku': 'خۆکارانە دەنێردرێت بۆ بەڕێوەبەران کاتێک بەکارهێنەر تووشی هەڵەی سێرڤەر (500) دەبێت.',
        'subject_en': '[ERROR {ref_code}] {site_name} — {error_type} on {request_path}',
        'subject_ku': '[هەڵە {ref_code}] {site_name} — {error_type} لە {request_path}',
        'body_en': (
            'Server Error Report ({ref_code})\n\n'
            'Path: {request_method} {request_path}\n'
            'User: {user_info}\n'
            'Exception: {error_type}: {error_message}\n\n'
            'Traceback:\n{traceback_excerpt}\n\n'
            'Review & Resolve in Admin Error Tracker: {admin_errors_url}'
        ),
        'body_ku': (
            'ڕاپۆرتی هەڵەی سێرڤەر ({ref_code})\n\n'
            'ڕێڕەو: {request_method} {request_path}\n'
            'بەکارهێنەر: {user_info}\n'
            'هەڵە: {error_type}: {error_message}\n\n'
            'وردەکاری:\n{traceback_excerpt}\n\n'
            'پشکنین لە پەڕەی هەڵەکان: {admin_errors_url}'
        ),
        'placeholders_hint': '{ref_code}, {error_type}, {error_message}, {request_path}, {request_method}, {user_info}, {traceback_excerpt}, {admin_errors_url}, {site_name}',
        'is_enabled': True,
    },
    {
        'template_key': 'error_resolved_notice',
        'name_en': 'Reported Error Fixed Notification',
        'name_ku': 'ئاگادارکردنەوەی چارەسەرکردنی هەڵە',
        'description_en': 'Optional thank-you email sent when an Admin resolves an error submitted with a user email.',
        'description_ku': 'ئیمەیڵی سوپاس دەنێردرێت کاتێک بەڕێوەبەر هەڵەیەکی تۆمارکراو چارەسەر دەکات.',
        'subject_en': '{site_name} — Issue {ref_code} Has Been Fixed',
        'subject_ku': '{site_name} — کێشەی {ref_code} چارەسەر کرا',
        'body_en': (
            'Hello,\n\n'
            'Thank you for reporting issue {ref_code} ({error_type}) on {site_name}.\n'
            'Our team has resolved this issue.\n\n'
            '{admin_note}'
        ),
        'body_ku': (
            'سڵاو،\n\n'
            'سوپاس بۆ ناردنی فیدباک لەسەر کێشەی {ref_code} ({error_type}) لە {site_name}.\n'
            'تیمەکەمان ئەم کێشەیەی چارەسەر کرد.\n\n'
            '{admin_note}'
        ),
        'placeholders_hint': '{ref_code}, {error_type}, {admin_note}, {site_name}',
        'is_enabled': True,
    },
    {
        'template_key': 'student_account_welcome',
        'name_en': 'New Student Account Created (Welcome)',
        'name_ku': 'بەخێرهێنانی هەژماری قوتابی نوێ',
        'description_en': 'Sent when a Teacher or Admin registers a new code-based Student with their email address.',
        'description_ku': 'دەنێردرێت کاتێک مامۆستا یان بەڕێوەبەر قوتابییەکی نوێ تۆمار دەکات بە ئیمەیڵەوە.',
        'subject_en': '{site_name} — Your Student Access Code Is Ready',
        'subject_ku': '{site_name} — کۆدی قوتابی تایبەتت ئامادەیە',
        'body_en': (
            'Hello {name_en},\n\n'
            'A Student account has been created for you ({email}) on {site_name} ({department_en}) by {teacher_names}.\n\n'
            'Your 8-Character Access Code is: {student_code}\n\n'
            'Sign in with your email and this 8-character code anytime here: {portal_url}'
        ),
        'body_ku': (
            'سڵاو {name_ku}،\n\n'
            'هەژمارێکی قوتابیت بۆ دروست کرا ({email}) لە {site_name} ({department_en}) لەلایەن {teacher_names}.\n\n'
            'کۆدی ٨ پیتی تایبەتت: {student_code}\n\n'
            'بە ئیمەیڵ و ئەم کۆدە ٨ پیتییە هەر کاتێک بچۆ ژوورەوە: {portal_url}'
        ),
        'placeholders_hint': '{name_en}, {name_ku}, {email}, {student_code}, {department_en}, {teacher_names}, {portal_url}, {site_name}',
        'is_enabled': True,
    },
    {
        'template_key': 'guest_promoted_to_student',
        'name_en': 'Guest Promoted to Student Notification',
        'name_ku': 'ئاگادارکردنەوەی گۆڕانی میوان بۆ قوتابی',
        'description_en': 'Sent automatically when a Teacher or Admin upgrades an existing Guest account to a registered Student.',
        'description_ku': 'خۆکارانە دەنێردرێت کاتێک مامۆستا یان بەڕێوەبەر میوانێک دەکات بە قوتابی.',
        'subject_en': '{site_name} — Your Account Is Now a Registered Student',
        'subject_ku': '{site_name} — هەژمارەکەت بوو بە قوتابی تۆمارکراو',
        'body_en': (
            'Hello {name},\n\n'
            'Good news! {teacher_name} has added you as a registered Student on {site_name} ({department_en}).\n\n'
            'Your existing 8-Character Access Code remains the same: {code}\n'
            'Your past scores, comments, and feedback remain saved in your account.\n\n'
            'Sign in anytime here: {portal_url}'
        ),
        'body_ku': (
            'سڵاو {name}،\n\n'
            'هەواڵێکی خۆش! {teacher_name} تۆی وەک قوتابی لە {site_name} ({department_ku}) زیاد کرد.\n\n'
            'کۆدە ٨ پیتییەکەت وەک خۆی دەمێنێتەوە: {code}\n'
            'هەموو نمرە و لێدوان و فیدباکەکانی پێشووت پارێزراون.\n\n'
            'لێرەوە بچۆ ژوورەوە: {portal_url}'
        ),
        'placeholders_hint': '{name}, {email}, {code}, {teacher_name}, {department_en}, {department_ku}, {portal_url}, {site_name}',
        'is_enabled': True,
    },
    {
        'template_key': 'student_new_teacher_assigned',
        'name_en': 'Student Assigned to New Teacher',
        'name_ku': 'زیادکردنی قوتابی بۆ مامۆستای نوێ',
        'description_en': 'Sent when a Student is added to another teacher roster (if notifications are enabled).',
        'description_ku': 'دەنێردرێت کاتێک قوتابی زیاد دەکرێت بۆ مامۆستایەکی نوێ (ئەگەر ئاگادارکردنەوە چالاک بێت).',
        'subject_en': '{site_name} — You Were Added to {teacher_name}',
        'subject_ku': '{site_name} — تۆ زیاد کرایت بۆ مامۆستا {teacher_name}',
        'body_en': (
            'Hello {name},\n\n'
            'You have been added to {teacher_name}\'s student list on {site_name}.\n\n'
            'Use your 8-Character Access Code ({code}) to access your dashboard and assigned exams: {portal_url}'
        ),
        'body_ku': (
            'سڵاو {name}،\n\n'
            'تۆ زیاد کرایت بۆ لیستی قوتابییەکانی مامۆستا {teacher_name} لە {site_name}.\n\n'
            'کۆدە ٨ پیتییەکەت ({code}) بەکاربهێنە بۆ چوونەژوورەوە و بینینی تاقیکردنەوەکانت: {portal_url}'
        ),
        'placeholders_hint': '{name}, {email}, {teacher_name}, {code}, {portal_url}, {site_name}',
        'is_enabled': True,
    },
    {
        'template_key': 'student_code_regenerated',
        'name_en': 'Access Code Regenerated Notice',
        'name_ku': 'نوێکردنەوەی کۆدی ٨ پیتی چوونەژوورەوە',
        'description_en': 'Sent automatically when an Admin or Teacher generates a new 8-character access code for a Student or Guest.',
        'description_ku': 'دەنێردرێت کاتێک بەڕێوەبەر یان مامۆستا کۆدە ٨ پیتییەکەی قوتابی یان میوان دەگۆڕێت.',
        'subject_en': '{site_name} — Your New 8-Character Access Code',
        'subject_ku': '{site_name} — کۆدە ٨ پیتییە نوێیەکەت',
        'body_en': (
            'Hello {name},\n\n'
            'A new 8-character Access Code has been generated for your account ({email}) on {site_name}.\n\n'
            'Your NEW 8-Character Access Code is: {code}\n\n'
            'Sign in here: {portal_url}'
        ),
        'body_ku': (
            'سڵاو {name}،\n\n'
            'کۆدێکی ٨ پیتی نوێ بۆ هەژمارەکەت ({email}) دروست کرا لە {site_name}.\n\n'
            'کۆدە نوێیەکەت بریتییە لە: {code}\n\n'
            'لێرەوە بچۆ ژوورەوە: {portal_url}'
        ),
        'placeholders_hint': '{name}, {email}, {code}, {portal_url}, {site_name}',
        'is_enabled': True,
    },
    {
        'template_key': 'hidden_exam_assigned',
        'name_en': 'Hidden Exam Link & Code Invitation',
        'name_ku': 'بانگهێشتی تاقیکردنەوەی شاراوە و کۆد',
        'description_en': 'Sent automatically to every Student assigned to a hidden exam with the direct link and their 8-char code.',
        'description_ku': 'خۆکارانە دەنێردرێت بۆ هەموو ئەو قوتابییانەی بۆ تاقیکردنەوەیەکی شاراوە هەڵبژێردراون لەگەڵ لینک و کۆدەکەیان.',
        'subject_en': '{site_name} — Hidden Exam Invitation: {exam_title}',
        'subject_ku': '{site_name} — بانگهێشتی تاقیکردنەوەی شاراوە: {exam_title}',
        'body_en': (
            'Hello {name},\n\n'
            'You have been assigned to a hidden exam on {site_name}:\n'
            'Subject: {subject_name}\n'
            'Exam: {exam_title}\n'
            'Teacher: {teacher_name}\n\n'
            'Open the hidden exam link here:\n{exam_url}\n\n'
            'Sign in with your email and your 8-Character Access Code: {code}'
        ),
        'body_ku': (
            'سڵاو {name}،\n\n'
            'تۆ هەڵبژێردراویت بۆ تاقیکردنەوەیەکی شاراوە لە {site_name}:\n'
            'بابەت: {subject_name}\n'
            'تاقیکردنەوە: {exam_title}\n'
            'مامۆستا: {teacher_name}\n\n'
            'لینکی تاقیکردنەوە شاراوەکە بکەرەوە:\n{exam_url}\n\n'
            'بە ئیمەیڵ و کۆدە ٨ پیتییەکەت بچۆ ژوورەوە: {code}'
        ),
        'placeholders_hint': '{name}, {exam_title}, {subject_name}, {teacher_name}, {exam_url}, {code}, {site_name}',
        'is_enabled': True,
    },
    {
        'template_key': 'scheduled_backup_email',
        'name_en': 'Scheduled Full System Backup ZIP',
        'name_ku': 'پاشەکەوتی خۆکاری تەواوی سیستەم (ZIP)',
        'description_en': 'Sent every configured interval with the latest full CSV backup ZIP attached.',
        'description_ku': 'بە شێوەی خۆکار دەنێردرێت لەگەڵ فایلی ZIPی هەموو داتاکانی سیستەم.',
        'subject_en': '{site_name} — Automated Full Backup ({backup_time})',
        'subject_ku': '{site_name} — پاشەکەوتی تەواوی خۆکار ({backup_time})',
        'body_en': (
            'Automated System Backup Completed\n\n'
            'Timestamp (UTC): {backup_time}\n'
            'Archive: {filename} ({size_kb} KB)\n'
            'Effective Interval: Every {interval_hours} hour(s)\n\n'
            'Only the latest backup file is retained on server disk to save storage.\n'
            'Restore Center: {restore_url}'
        ),
        'body_ku': (
            'پاشەکەوتی خۆکاری تەواوی سیستەم ئەنجامدرا\n\n'
            'کات (UTC): {backup_time}\n'
            'فایل: {filename} ({size_kb} KB)\n'
            'ماوەی نێوان پاشەکەوتەکان: هەر {interval_hours} کاتژمێر جارێک\n\n'
            'تەنها نوێترین فایلی پاشەکەوت لەسەر سێرڤەر هەڵدەگیرێت بۆ پاراستنی بۆشایی.\n'
            'ناوەندی گەڕاندنەوە: {restore_url}'
        ),
        'placeholders_hint': '{backup_time}, {filename}, {size_kb}, {recipient_email}, {interval_hours}, {restore_url}, {site_name}',
        'is_enabled': True,
    },
    {
        'template_key': 'portal_otp_reminder',
        'name_en': 'Portal Access — 6-Digit OTP Reminder',
        'name_ku': 'بیرخەرەوەی کۆدی ٦ ژمارەیی پۆرتاڵ',
        'description_en': 'Sent when a real Guest or Student enters their valid email/username with a wrong 6-digit OTP on /portal/access.',
        'description_ku': 'دەنێردرێت کاتێک میوان یان قوتابییەکی ڕاستەقینە ئیمەیڵ یان ناوەکەی دەنووسێت بەڵام کۆدە ٦ ژمارەییەکە هەڵە بێت.',
        'subject_en': '{site_name} — Your 6-Digit Personal Portal Code',
        'subject_ku': '{site_name} — کۆدە ٦ ژمارەییەکەی پۆرتاڵە کەسییەکەت',
        'body_en': (
            'Hello {name},\n\n'
            'Someone entered your email or username on the {site_name} Personal Portal sign-in page with an incorrect 6-digit code.\n\n'
            'Your current 6-digit Personal Portal OTP is: {portal_code}\n\n'
            'Sign in here: {portal_url}\n\n'
            'If this was not you, you may ignore this message.'
        ),
        'body_ku': (
            'سڵاو {name}،\n\n'
            'کەسێک ئیمەیڵ یان ناوی تۆی لە پەڕەی چوونەژوورەوەی پۆرتاڵی کەسی {site_name} نووسی بە کۆدێکی ٦ ژمارەیی هەڵە.\n\n'
            'کۆدە ٦ ژمارەییەکەی پۆرتاڵی کەسی تۆ بریتییە لە: {portal_code}\n\n'
            'لێرەوە بچۆ ژوورەوە: {portal_url}\n\n'
            'ئەگەر تۆ نەبوویت، دەتوانیت ئەم ئیمەیڵە پشتگوێ بخەیت.'
        ),
        'placeholders_hint': '{name}, {portal_code}, {portal_url}, {site_name}',
        'is_enabled': True,
    },
    {
        'template_key': 'portal_otp_hijack_warning',
        'name_en': 'Portal Security Alert — 6-Digit OTP Rotated',
        'name_ku': 'ئاگادارکردنەوەی ئاسایشی پۆرتاڵ — گۆڕینی کۆدی ٦ ژمارەیی',
        'description_en': 'Security alert sent immediately when an unrecognized email/username submits a real account 6-digit OTP; notifies owner that their OTP was auto-rotated.',
        'description_ku': 'ئاگاداری ئاسایش دەنێردرێت کاتێک ناو یان ئیمەیڵێکی نەناسراو کۆدی ٦ ژمارەیی تۆ بەکاردەهێنێت؛ خۆکار کۆدەکە دەگۆڕدرێت.',
        'subject_en': '{site_name} Security Alert — Your 6-Digit Portal Code Was Reset',
        'subject_ku': 'ئاگاداری ئاسایشی {site_name} — کۆدە ٦ ژمارەییەکەت خۆکارانە گۆڕدرا',
        'body_en': (
            'Hello {name},\n\n'
            'SECURITY NOTICE: Someone submitted your 6-digit Portal OTP alongside an unrecognized email or username on {site_name}.\n\n'
            'To protect your account, we rejected the attempt and IMMEDIATELY generated a new 6-digit Portal OTP for you.\n\n'
            'Your NEW 6-digit Personal Portal OTP is: {new_portal_code}\n\n'
            'Portal sign-in page: {portal_url}'
        ),
        'body_ku': (
            'سڵاو {name}،\n\n'
            'ئاگاداری ئاسایش: کەسێک کۆدە ٦ ژمارەییەکەی پۆرتاڵی تۆی لەگەڵ ئیمەیڵ یان ناوێکی نەناسراو لە {site_name} بەکارهێنا.\n\n'
            'بۆ پاراستنی هەژمارەکەت، داواکارییەکە ڕەتکرایەوە و خۆکارانە کۆدێکی نوێی ٦ ژمارەیی بۆ تۆ دروست کرا.\n\n'
            'کۆدە نوێیەکەت بریتییە لە: {new_portal_code}\n\n'
            'پەڕەی پۆرتاڵ: {portal_url}'
        ),
        'placeholders_hint': '{name}, {new_portal_code}, {portal_url}, {site_name}',
        'is_enabled': True,
    },
    {
        'template_key': 'portal_comment_reply',
        'name_en': 'Portal Notification — Teacher/Admin Replied to Your Comment',
        'name_ku': 'ئاگادارکردنەوەی پۆرتاڵ — وەڵامی لێدوانەکەت',
        'description_en': 'Sent to a Guest or Student when a Teacher or Admin replies to their lecture comment.',
        'description_ku': 'دەنێردرێت بۆ میوان یان قوتابی کاتێک مامۆستا یان ئەدمین وەڵامی لێدوانەکەیان دەداتەوە.',
        'subject_en': '{site_name} — {replier} replied to your comment on {lesson}',
        'subject_ku': '{site_name} — {replier} وەڵامی لێدوانەکەتی دایەوە لە وانەی {lesson}',
        'body_en': (
            'Hello {name},\n\n'
            '{replier} replied to your comment on {subject} — {lesson}:\n\n'
            '"{reply_text}"\n\n'
            'View your account & comments: {portal_url}'
        ),
        'body_ku': (
            'سڵاو {name}،\n\n'
            '{replier} وەڵامی لێدوانەکەتی دایەوە لە بابەتی {subject} — {lesson}:\n\n'
            '"{reply_text}"\n\n'
            'بینینی هەژمار و لێدوانەکانت: {portal_url}'
        ),
        'placeholders_hint': '{name}, {replier}, {subject}, {lesson}, {reply_text}, {portal_url}, {site_name}',
        'is_enabled': True,
    },
    {
        'template_key': 'portal_feedback_reply',
        'name_en': 'Portal Notification — Admin Replied to Your Feedback',
        'name_ku': 'ئاگادارکردنەوەی پۆرتاڵ — وەڵامی ئەدمین بۆ فیدباکەکەت',
        'description_en': 'Sent to a Guest or Student when an Admin replies to their feedback.',
        'description_ku': 'دەنێردرێت بۆ میوان یان قوتابی کاتێک ئەدمین وەڵامی فیدباکەکەیان دەداتەوە.',
        'subject_en': '{site_name} — Reply to Your Feedback',
        'subject_ku': '{site_name} — وەڵام بۆ فیدباکەکەت',
        'body_en': (
            'Hello {name},\n\n'
            'Administrator {admin_name} replied to your feedback:\n\n'
            'Your feedback: "{feedback_text}"\n'
            'Admin reply: "{reply_text}"\n\n'
            'Open your personal dashboard: {portal_url}'
        ),
        'body_ku': (
            'سڵاو {name}،\n\n'
            'ئەدمین {admin_name} وەڵامی فیدباکەکەتی دایەوە:\n\n'
            'فیدباکەکەت: "{feedback_text}"\n'
            'وەڵامی ئەدمین: "{reply_text}"\n\n'
            'کردنەوەی داشبۆردی کەسیت: {portal_url}'
        ),
        'placeholders_hint': '{name}, {admin_name}, {feedback_text}, {reply_text}, {portal_url}, {site_name}',
        'is_enabled': True,
    },
    {
        'template_key': 'portal_staff_message',
        'name_en': 'Portal Notification — Direct Message from Staff',
        'name_ku': 'ئاگادارکردنەوەی پۆرتاڵ — نامەی ڕاستەوخۆ لە ستافەوە',
        'description_en': 'Sent when an Admin or Teacher sends a direct message to a Guest or Student portal inbox.',
        'description_ku': 'دەنێردرێت کاتێک ئەدمین یان مامۆستا نامەیەکی ڕاستەوخۆ دەنێرێت بۆ میوان یان قوتابی.',
        'subject_en': '{site_name} — Message from {sender_name}: {title}',
        'subject_ku': '{site_name} — نامە لە {sender_name}: {title}',
        'body_en': (
            'Hello {name},\n\n'
            'You received a message from {sender_name} ({sender_role}):\n'
            'Subject: {title}\n\n'
            '{message}\n\n'
            'View your inbox: {portal_url}'
        ),
        'body_ku': (
            'سڵاو {name}،\n\n'
            'نامەیەکت پێگەیشت لە {sender_name} ({sender_role}):\n'
            'سەردێڕ: {title}\n\n'
            '{message}\n\n'
            'بینینی نامەکان لە هەژمارەکەت: {portal_url}'
        ),
        'placeholders_hint': '{name}, {sender_name}, {sender_role}, {title}, {message}, {portal_url}, {site_name}',
        'is_enabled': True,
    },
]


class _SafeFormatDict(dict):
    def __missing__(self, key):
        return '{' + key + '}'


def get_email_settings():
    """Return the singleton EmailSettings row, creating sensible defaults and cron token if absent."""
    settings = EmailSettings.query.order_by(EmailSettings.id.asc()).first()
    if not settings:
        settings = EmailSettings(
            provider='console',
            sender_email='noreply@statinfopro.local',
            sender_name='StatInfoPRO',
            smtp_host='smtp.gmail.com',
            smtp_port=587,
            smtp_use_tls=True,
            smtp_use_ssl=False,
            check_mx_records=True,
            require_email_verification=True,
            auto_backup_enabled=True,
            backup_interval_hours=6,
            backup_recipient_mode='first_admin',
            backup_cron_token=secrets.token_urlsafe(24),
            quota_pause_threshold_pct=85,
        )
        db.session.add(settings)
        db.session.commit()
    elif not (settings.backup_cron_token or '').strip():
        settings.backup_cron_token = secrets.token_urlsafe(24)
        db.session.commit()
    return settings


def ensure_primary_sender_account(settings=None):
    """Ensure at least one EmailSenderAccount exists in the multi-sender failover pool."""
    if settings is None:
        settings = get_email_settings()
    first = EmailSenderAccount.query.order_by(EmailSenderAccount.priority.asc(), EmailSenderAccount.id.asc()).first()
    if not first:
        first = EmailSenderAccount(
            label='Primary Sender',
            priority=1,
            provider=settings.provider or 'console',
            sender_email=settings.sender_email or 'noreply@statinfopro.local',
            sender_name=settings.sender_name or 'StatInfoPRO',
            api_key=settings.api_key,
            smtp_host=settings.smtp_host,
            smtp_port=int(settings.smtp_port or 587),
            smtp_username=settings.smtp_username,
            smtp_password=settings.smtp_password,
            smtp_use_tls=bool(settings.smtp_use_tls),
            smtp_use_ssl=bool(settings.smtp_use_ssl),
            daily_limit=300,
            is_active=True,
        )
        db.session.add(first)
        db.session.commit()
    return first


def sync_primary_sender_from_settings(settings):
    """Keep the Priority-1 EmailSenderAccount aligned when primary EmailSettings are saved."""
    primary = ensure_primary_sender_account(settings)
    primary.provider = settings.provider or 'console'
    primary.sender_email = settings.sender_email
    primary.sender_name = settings.sender_name or 'StatInfoPRO'
    if settings.api_key:
        primary.api_key = settings.api_key
    primary.smtp_host = settings.smtp_host
    primary.smtp_port = int(settings.smtp_port or 587)
    primary.smtp_username = settings.smtp_username
    if settings.smtp_password:
        primary.smtp_password = settings.smtp_password
    primary.smtp_use_tls = bool(settings.smtp_use_tls)
    primary.smtp_use_ssl = bool(settings.smtp_use_ssl)
    primary.cooldown_until = None
    db.session.commit()
    return primary


def sync_settings_from_primary_sender(primary, settings=None):
    """Keep singleton EmailSettings aligned with the Priority-1 sender account."""
    if settings is None:
        settings = get_email_settings()
    settings.provider = primary.provider
    settings.sender_email = primary.sender_email
    settings.sender_name = primary.sender_name
    if primary.api_key:
        settings.api_key = primary.api_key
    settings.smtp_host = primary.smtp_host
    settings.smtp_port = int(primary.smtp_port or 587)
    settings.smtp_username = primary.smtp_username
    if primary.smtp_password:
        settings.smtp_password = primary.smtp_password
    settings.smtp_use_tls = bool(primary.smtp_use_tls)
    settings.smtp_use_ssl = bool(primary.smtp_use_ssl)
    db.session.commit()
    return settings


def ensure_default_email_templates():
    """Ensure all 14 default automated email templates exist in the DB and return them in order."""
    existing = {t.template_key: t for t in EmailTemplate.query.all()}
    added = False
    for spec in DEFAULT_EMAIL_TEMPLATES:
        if spec['template_key'] not in existing:
            tpl = EmailTemplate(**spec)
            db.session.add(tpl)
            existing[spec['template_key']] = tpl
            added = True
    if added:
        db.session.commit()

    ordered_keys = [spec['template_key'] for spec in DEFAULT_EMAIL_TEMPLATES]
    extras = [t for k, t in existing.items() if k not in ordered_keys]
    return [existing[k] for k in ordered_keys if k in existing] + extras


def get_email_pool_status():
    """Compute today's per-sender and combined daily email quota usage and adaptive status."""
    settings = get_email_settings()
    ensure_primary_sender_account(settings)
    senders = EmailSenderAccount.query.order_by(EmailSenderAccount.priority.asc(), EmailSenderAccount.id.asc()).all()
    utc_day_start = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)

    per_sender = {}
    total_sent = 0
    total_limit = 0
    now = datetime.utcnow()

    usage_rows = db.session.query(
        EmailLog.sender_account_id, EmailLog.sender_email, db.func.count(EmailLog.id)
    ).filter(
        EmailLog.created_at >= utc_day_start,
        EmailLog.status.in_(['sent', 'simulated'])
    ).group_by(EmailLog.sender_account_id, EmailLog.sender_email).all()
    by_account = {}
    legacy_by_email = {}
    for acc_id, em, cnt in usage_rows:
        if acc_id is not None:
            by_account[acc_id] = by_account.get(acc_id, 0) + cnt
        else:
            legacy_by_email[em] = legacy_by_email.get(em, 0) + cnt

    for s in senders:
        count = by_account.get(s.id, 0)
        # Legacy logs created before sender_account_id was populated count against sender 1 if email matches
        if s.priority == 1:
            count += legacy_by_email.get(s.sender_email, 0)

        limit_val = max(1, int(s.daily_limit or 300))
        in_cooldown = bool(s.cooldown_until and s.cooldown_until > now)
        per_sender[s.id] = {
            'sent_today': count,
            'daily_limit': limit_val,
            'remaining': max(0, limit_val - count),
            'in_cooldown': in_cooldown,
        }
        if s.is_active:
            total_sent += count
            total_limit += limit_val

    remaining = max(0, total_limit - total_sent)
    used_pct = round((total_sent / total_limit) * 100, 1) if total_limit > 0 else 100.0
    threshold = max(10, min(100, int(settings.quota_pause_threshold_pct or 85)))
    notifications_paused = total_limit > 0 and used_pct >= threshold
    remaining_pct = max(0.0, 100.0 - used_pct)

    base_interval = max(1, int(settings.backup_interval_hours or 6))
    if remaining_pct < 10.0:
        effective_backup_hours = max(24, base_interval * 4)
        backup_extended = True
    elif remaining_pct < 25.0:
        effective_backup_hours = max(12, base_interval * 2)
        backup_extended = True
    else:
        effective_backup_hours = base_interval
        backup_extended = False

    return {
        'senders': senders,
        'per_sender': per_sender,
        'total_sent': total_sent,
        'total_limit': total_limit,
        'remaining': remaining,
        'used_pct': used_pct,
        'remaining_pct': remaining_pct,
        'threshold_pct': threshold,
        'notifications_paused': notifications_paused,
        'effective_backup_hours': effective_backup_hours,
        'backup_extended': backup_extended,
    }


def validate_real_email(raw_email, check_mx=None):
    """
    Validate email syntax, reject known disposable domains, and optionally confirm domain MX deliverability.
    Returns (is_valid, normalized_email, error_message).
    """
    cleaned = (raw_email or '').strip()
    if not cleaned:
        return False, None, _('Email address is required.')

    try:
        info = email_validator.validate_email(cleaned, check_deliverability=False)
        normalized = (info.normalized or cleaned).lower()
    except email_validator.EmailNotValidError:
        return False, None, _('Please enter a valid email address.')

    domain = normalized.rsplit('@', 1)[-1].lower()
    if domain in DISPOSABLE_EMAIL_DOMAINS:
        return False, None, _('Temporary or disposable email addresses are not allowed. Please use a real email address.')

    if check_mx is None:
        settings = get_email_settings()
        is_testing = bool(current_app and current_app.config.get('TESTING'))
        check_mx = bool(settings.check_mx_records) and not is_testing

    if check_mx:
        try:
            email_validator.validate_email(normalized, check_deliverability=True)
        except email_validator.EmailNotValidError as exc:
            msg = str(exc).lower()
            transient_markers = ('timed out', 'timeout', 'nameserver', 'temporary failure', 'connection')
            if not any(m in msg for m in transient_markers):
                return False, None, _('This email domain cannot receive emails. Please check the address and try again.')

    return True, normalized, None


def _log_email_attempt(
    recipient_email, sender_email, template_key, subject, body_preview,
    provider, status, error_message=None, sender_account_id=None, email_category='essential'
):
    try:
        with db.session.begin_nested():
            db.session.add(EmailLog(
                recipient_email=(recipient_email or '')[:120],
                sender_email=(sender_email or '')[:120] or None,
                sender_account_id=sender_account_id,
                template_key=(template_key or '')[:50] or None,
                email_category=(email_category or 'essential')[:20],
                subject=(subject or '')[:250],
                body_preview=(body_preview or '')[:1000] or None,
                provider=(provider or '')[:30] or None,
                status=status[:20],
                error_message=str(error_message)[:1000] if error_message else None,
            ))
    except Exception:
        # Savepoint rolled back only the failed log insert; caller's pending work is preserved.
        return
    try:
        db.session.commit()
    except Exception:
        db.session.rollback()


def _send_via_brevo(sender, recipient_email, subject, text_body, html_body, attachments=None):
    if not (sender.api_key or '').strip():
        raise RuntimeError('Brevo API key is missing in sender settings.')
    payload = {
        'sender': {
            'name': sender.sender_name or 'StatInfoPRO',
            'email': sender.sender_email,
        },
        'to': [{'email': recipient_email}],
        'subject': subject,
        'textContent': text_body,
        'htmlContent': html_body,
    }
    if attachments:
        payload['attachment'] = [
            {
                'name': a['filename'],
                'content': base64.b64encode(a['content_bytes']).decode('ascii'),
            }
            for a in attachments
        ]
    req = urllib.request.Request(
        'https://api.brevo.com/v3/smtp/email',
        data=json.dumps(payload).encode('utf-8'),
        headers={
            'accept': 'application/json',
            'api-key': sender.api_key.strip(),
            'content-type': 'application/json',
            'User-Agent': 'StatInfoPRO/0.9.4',
        },
        method='POST',
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            if resp.status >= 400:
                raise RuntimeError(f'Brevo API returned HTTP {resp.status}')
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode('utf-8', errors='replace')[:300]
        raise RuntimeError(f'Brevo API HTTP {exc.code}: {detail}') from exc


def _send_via_sendgrid(sender, recipient_email, subject, text_body, html_body, attachments=None):
    if not (sender.api_key or '').strip():
        raise RuntimeError('SendGrid API key is missing in sender settings.')
    payload = {
        'personalizations': [{'to': [{'email': recipient_email}]}],
        'from': {
            'email': sender.sender_email,
            'name': sender.sender_name or 'StatInfoPRO',
        },
        'subject': subject,
        'content': [
            {'type': 'text/plain', 'value': text_body},
            {'type': 'text/html', 'value': html_body},
        ],
    }
    if attachments:
        payload['attachments'] = [
            {
                'content': base64.b64encode(a['content_bytes']).decode('ascii'),
                'filename': a['filename'],
                'type': a.get('mime_type', 'application/octet-stream'),
                'disposition': 'attachment',
            }
            for a in attachments
        ]
    req = urllib.request.Request(
        'https://api.sendgrid.com/v3/mail/send',
        data=json.dumps(payload).encode('utf-8'),
        headers={
            'Authorization': f'Bearer {sender.api_key.strip()}',
            'Content-Type': 'application/json',
            'User-Agent': 'StatInfoPRO/0.9.4',
        },
        method='POST',
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            if resp.status >= 400:
                raise RuntimeError(f'SendGrid API returned HTTP {resp.status}')
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode('utf-8', errors='replace')[:300]
        raise RuntimeError(f'SendGrid API HTTP {exc.code}: {detail}') from exc


def _send_via_smtp(sender, recipient_email, subject, text_body, html_body, attachments=None):
    host = (sender.smtp_host or '').strip()
    if not host:
        raise RuntimeError('SMTP host is missing in sender settings.')
    port = int(sender.smtp_port or 587)

    msg = EmailMessage()
    sender_display = f'{sender.sender_name} <{sender.sender_email}>' if sender.sender_name else sender.sender_email
    msg['From'] = sender_display
    msg['To'] = recipient_email
    msg['Subject'] = subject
    msg.set_content(text_body)
    msg.add_alternative(html_body, subtype='html')

    if attachments:
        for a in attachments:
            mime = a.get('mime_type', 'application/octet-stream')
            maintype, _, subtype = mime.partition('/')
            msg.add_attachment(
                a['content_bytes'],
                maintype=maintype or 'application',
                subtype=subtype or 'octet-stream',
                filename=a['filename']
            )

    if sender.smtp_use_ssl:
        with smtplib.SMTP_SSL(host, port, timeout=20) as server:
            if sender.smtp_username and sender.smtp_password:
                server.login(sender.smtp_username.strip(), sender.smtp_password)
            server.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=20) as server:
            if sender.smtp_use_tls:
                server.starttls()
            if sender.smtp_username and sender.smtp_password:
                server.login(sender.smtp_username.strip(), sender.smtp_password)
            server.send_message(msg)


def make_unsubscribe_token(entity_type, entity_id):
    """Create a URL-safe timed token allowing 1-click muting of non-essential notification emails."""
    s = URLSafeTimedSerializer(current_app.config['SECRET_KEY'], salt='email-unsub-v1')
    return s.dumps({'t': entity_type, 'id': int(entity_id)})


def parse_unsubscribe_token(token, max_age=60 * 60 * 24 * 90):
    """Decode and verify a 1-click mute token -> (entity_type, entity_id) or None."""
    if not token:
        return None
    s = URLSafeTimedSerializer(current_app.config['SECRET_KEY'], salt='email-unsub-v1')
    try:
        data = s.loads(token, max_age=max_age)
        return data.get('t'), int(data.get('id'))
    except (BadSignature, SignatureExpired, TypeError, ValueError):
        return None


def _enqueue_essential_fallback_job(recipient_email, subject, text_body, html_body, template_key, category, unsubscribe_token, lang, err_msg):
    """Queue a transient-failed essential email (e.g. OTP / Password Reset) for +2m automatic retry."""
    try:
        ok_addr, clean_addr, _e = validate_real_email(recipient_email, check_mx=False)
        if not ok_addr:
            return
        now = datetime.utcnow()
        job = EmailQueueJob(
            recipient_email=clean_addr,
            subject=re.sub(r'[\r\n]+', ' ', str(subject or '')).strip()[:255] or 'Notice',
            text_body=text_body or '',
            html_body=html_body,
            template_key=template_key,
            email_category=category or 'essential',
            unsubscribe_token=unsubscribe_token,
            lang=lang or 'en',
            bypass_quota=True,
            status='retry',
            attempts=1,
            max_retries=3,
            next_attempt_at=now + timedelta(minutes=RETRY_BACKOFF_MINUTES[0]),
            last_error=(str(err_msg or '')[:1000] or None),
        )
        db.session.add(job)
        db.session.commit()
    except Exception:
        try:
            db.session.rollback()
        except Exception:
            pass


def send_email(
    recipient_email,
    subject,
    text_body,
    html_body=None,
    template_key=None,
    attachments=None,
    category=None,
    unsubscribe_token=None,
    force_sender_id=None,
    lang='en',
    allow_queue_fallback=True,
    emergency=False
):
    """
    Send an email using the Multi-Sender Failover Pool with daily Quota Guard & optional attachments.
    When `emergency=True`, forces `essential` category, bypasses cooldown/quota limits, and retries across all senders.
    Returns (success_bool, error_message_or_none).
    """
    subject = re.sub(r'[\r\n]+', ' ', str(subject or '')).strip()
    settings = get_email_settings()
    if emergency:
        category = 'essential'
    elif category is None:
        category = 'notification' if template_key in NOTIFICATION_CATEGORY_TEMPLATES else 'essential'

    raw_text_body = text_body or ''
    raw_html_body = html_body

    if unsubscribe_token:
        try:
            unsub_url = url_for('public.unsubscribe_email_notifications', token=unsubscribe_token, _external=True)
            if lang == 'ku':
                footer_txt = f"\n\n---\nوەستاندنی ئیمەیڵی ئاگادارکردنەوە ناپێویستەکان (کۆد و ئاسایش بەردەوام دەبن): {unsub_url}"
                footer_html = (
                    f'<hr style="margin-top:20px;border:none;border-top:1px solid #e5e7eb;">'
                    f'<p style="font-size:12px;color:#6b7280;">'
                    f'تەنها ئیمەیڵی ئاگادارکردنەوەکان ناپێویستەکان بووەستێنە: '
                    f'<a href="{html.escape(unsub_url)}">کلیک لێرە بکە</a></p>'
                )
            else:
                footer_txt = f"\n\n---\nMute non-essential notification emails (codes & security alerts still arrive): {unsub_url}"
                footer_html = (
                    f'<hr style="margin-top:20px;border:none;border-top:1px solid #e5e7eb;">'
                    f'<p style="font-size:12px;color:#6b7280;">'
                    f'Turn off non-essential notification emails (important codes still arrive): '
                    f'<a href="{html.escape(unsub_url)}">Mute notifications</a></p>'
                )
            text_body = (text_body or '') + footer_txt
            if html_body:
                html_body = html_body + footer_html
        except Exception:
            pass

    if not html_body:
        escaped = html.escape(text_body or '').replace('\n', '<br>')
        html_body = f'<div style="font-family: sans-serif; line-height: 1.6;">{escaped}</div>'

    pool = get_email_pool_status()
    if category == 'notification' and not force_sender_id and pool['notifications_paused']:
        _log_email_attempt(
            recipient_email, settings.sender_email, template_key, subject, text_body,
            settings.provider, 'paused_quota',
            error_message=f"Pool quota at {pool['used_pct']}% (threshold {pool['threshold_pct']}%).",
            email_category=category,
        )
        return False, 'Notification emails are temporarily paused to protect daily sending quota.'

    if force_sender_id:
        candidate = EmailSenderAccount.query.get(force_sender_id)
        candidates = [candidate] if candidate else []
    elif emergency:
        candidates = EmailSenderAccount.query.filter_by(is_active=True).order_by(EmailSenderAccount.priority.asc(), EmailSenderAccount.id.asc()).all()
        if not candidates:
            candidates = EmailSenderAccount.query.order_by(EmailSenderAccount.priority.asc(), EmailSenderAccount.id.asc()).all()
        if not candidates:
            from types import SimpleNamespace
            candidates = [SimpleNamespace(
                id=None,
                priority=0,
                provider=settings.provider or 'console',
                sender_email=settings.sender_email or 'noreply@statinfopro.local',
                sender_name=settings.sender_name or 'StatInfoPRO',
                api_key=settings.api_key,
                smtp_host=settings.smtp_host,
                smtp_port=settings.smtp_port,
                smtp_username=settings.smtp_username,
                smtp_password=settings.smtp_password,
                smtp_use_tls=settings.smtp_use_tls,
                smtp_use_ssl=settings.smtp_use_ssl,
                daily_limit=9999,
            )]
    else:
        candidates = [s for s in pool['senders'] if s.is_active]

    if not candidates:
        err_msg = 'No active email sender accounts are configured.'
        if allow_queue_fallback and category == 'essential' and (emergency or should_queue_email_type('essential_fallback', settings)):
            _enqueue_essential_fallback_job(
                recipient_email, subject, raw_text_body, raw_html_body,
                template_key, category, unsubscribe_token, lang, err_msg
            )
        return False, err_msg

    suppress = bool(current_app and current_app.config.get('MAIL_SUPPRESS_SEND'))
    now = datetime.utcnow()
    last_err = None

    for sender in candidates:
        stats = pool['per_sender'].get(getattr(sender, 'id', None), {})
        if not force_sender_id and not emergency:
            if stats.get('in_cooldown'):
                last_err = f"Sender {sender.sender_email} is in cooldown."
                continue
            if stats.get('remaining', 1) <= 0:
                last_err = f"Sender {sender.sender_email} reached daily limit ({sender.daily_limit})."
                continue

        provider = (sender.provider or 'console').strip().lower()
        sender_email = (sender.sender_email or '').strip() or 'noreply@statinfopro.local'
        sender_name = (sender.sender_name or '').strip() or 'StatInfoPRO'
        sender_id_val = getattr(sender, 'id', None)

        if suppress or provider == 'console':
            if current_app:
                current_app.extensions.setdefault('outbox', []).append({
                    'to': recipient_email,
                    'from_email': sender_email,
                    'from_name': sender_name,
                    'sender_account_id': sender_id_val,
                    'template_key': template_key,
                    'email_category': category,
                    'subject': subject,
                    'text_body': text_body,
                    'html_body': html_body,
                    'attachments': [
                        {
                            'filename': a['filename'],
                            'size': len(a['content_bytes']),
                            'content_bytes': a['content_bytes'],
                        }
                        for a in (attachments or [])
                    ],
                })
                current_app.logger.info(f"[Email:{provider}#P{sender.priority}] To={recipient_email} From={sender_email} Subject={subject}")
            _log_email_attempt(
                recipient_email, sender_email, template_key, subject, text_body,
                provider, 'simulated', sender_account_id=sender_id_val, email_category=category
            )
            return True, None

        try:
            if provider == 'brevo_api':
                _send_via_brevo(sender, recipient_email, subject, text_body, html_body, attachments=attachments)
            elif provider == 'sendgrid_api':
                _send_via_sendgrid(sender, recipient_email, subject, text_body, html_body, attachments=attachments)
            elif provider == 'smtp':
                _send_via_smtp(sender, recipient_email, subject, text_body, html_body, attachments=attachments)
            else:
                raise RuntimeError(f'Unsupported email provider: {provider}')

            if sender_id_val:
                sender.last_error = None
                sender.cooldown_until = None
                db.session.commit()
            _log_email_attempt(
                recipient_email, sender_email, template_key, subject, text_body,
                provider, 'sent', sender_account_id=sender_id_val, email_category=category
            )
            return True, None
        except Exception as exc:
            err = str(exc)
            last_err = err
            if isinstance(exc, ValueError):
                # Bad input (recipient/header/body): not a sender health problem -> no cooldown.
                if current_app:
                    current_app.logger.error(f"Email send rejected input ({provider} #{sender.priority}) to {recipient_email}: {err}")
                _log_email_attempt(
                    recipient_email, sender_email, template_key, subject, text_body,
                    provider, 'failed', error_message=err, sender_account_id=sender_id_val, email_category=category
                )
                return False, err
            if sender_id_val and not emergency:
                if any(marker in err.lower() for marker in ('429', 'quota', 'limit', 'credit', 'exhausted')):
                    next_midnight = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
                    sender.cooldown_until = next_midnight
                else:
                    sender.cooldown_until = now + timedelta(minutes=15)
                sender.last_error = err[:1000]
                try:
                    db.session.commit()
                except Exception:
                    db.session.rollback()
            if current_app:
                current_app.logger.error(f"Email send failure ({provider} #{sender.priority}) to {recipient_email}: {err}")
            _log_email_attempt(
                recipient_email, sender_email, template_key, subject, text_body,
                provider, 'failed', error_message=err, sender_account_id=sender_id_val, email_category=category
            )
            continue

    final_err = last_err or 'All email sender accounts failed or exhausted their daily quota.'
    if allow_queue_fallback and category == 'essential' and (emergency or should_queue_email_type('essential_fallback', settings)):
        _enqueue_essential_fallback_job(
            recipient_email, subject, raw_text_body, raw_html_body,
            template_key, category, unsubscribe_token, lang, final_err
        )
    return False, final_err


def _render_template_payload(template_key, recipient_email, context=None, lang=None):
    """Shared template renderer returning (disabled_ok, err_or_payload_dict)."""
    settings = get_email_settings()
    ensure_default_email_templates()
    tpl = EmailTemplate.query.filter_by(template_key=template_key).first()
    if not tpl:
        return False, f'Unknown email template: {template_key}'

    if not tpl.is_enabled and not (template_key == 'email_verification_otp' and settings.require_email_verification):
        return True, None

    if not lang:
        try:
            lang = get_locale().language if has_request_context() else 'en'
        except Exception:
            lang = 'en'

    ctx = _SafeFormatDict({
        'site_name': settings.sender_name or 'StatInfoPRO',
        'email': recipient_email,
    })
    if context:
        ctx.update(context)

    if lang == 'ku' and (tpl.subject_ku or '').strip():
        raw_subject = tpl.subject_ku
    else:
        raw_subject = tpl.subject_en

    if lang == 'ku' and (tpl.body_ku or '').strip():
        raw_body = tpl.body_ku
        direction = 'rtl'
    else:
        raw_body = tpl.body_en
        direction = 'ltr'

    try:
        subject = raw_subject.format_map(ctx).strip()
    except Exception:
        subject = raw_subject
    try:
        text_body = raw_body.format_map(ctx)
    except Exception:
        text_body = raw_body

    escaped_html_body = html.escape(text_body).replace('\n', '<br>')
    html_body = (
        f'<div dir="{direction}" style="font-family: Arial, sans-serif; line-height: 1.7; '
        f'max-width: 600px; margin: 0 auto; padding: 20px; border: 1px solid #e5e7eb; border-radius: 8px;">'
        f'{escaped_html_body}'
        f'</div>'
    )
    return None, {
        'subject': subject,
        'text_body': text_body,
        'html_body': html_body,
        'lang': lang,
    }


def send_templated_email(
    template_key,
    recipient_email,
    context=None,
    lang=None,
    attachments=None,
    category=None,
    unsubscribe_token=None,
    emergency=False,
    respect_queue_policy=True
):
    """
    Render an Admin-editable bilingual EmailTemplate with safe placeholder substitution and send it
    (or enqueue it when Admin configured that specific template for Async Queue and not emergency).
    Returns (success_bool, error_message_or_none).
    """
    short_circuit, data = _render_template_payload(template_key, recipient_email, context=context, lang=lang)
    if short_circuit is not None:
        return short_circuit, data

    if (
        respect_queue_policy
        and not emergency
        and not attachments
        and template_key in DEFAULT_TEMPLATE_QUEUE_POLICY
        and should_queue_template(template_key)
    ):
        return enqueue_email(
            recipient_email,
            data['subject'],
            data['text_body'],
            html_body=data['html_body'],
            template_key=template_key,
            category=category,
            unsubscribe_token=unsubscribe_token,
            lang=data['lang'],
            bypass_quota=(category == 'essential'),
        )

    return send_email(
        recipient_email,
        data['subject'],
        data['text_body'],
        html_body=data['html_body'],
        template_key=template_key,
        attachments=attachments,
        category='essential' if emergency else category,
        unsubscribe_token=unsubscribe_token,
        lang=data['lang'],
        emergency=emergency,
    )


def _deliver_queue_job(job, now=None):
    """Attempt single-job delivery and apply exponential backoff (2m -> 10m -> 30m -> dead_letter)."""
    now = now or datetime.utcnow()
    job.status = 'processing'
    ok, err = send_email(
        job.recipient_email,
        job.subject,
        job.text_body,
        html_body=job.html_body,
        template_key=job.template_key,
        category='essential' if job.bypass_quota else (job.email_category or 'notification'),
        unsubscribe_token=job.unsubscribe_token,
        lang=job.lang or 'en',
        allow_queue_fallback=False,
    )
    if ok:
        job.status = 'sent'
        job.sent_at = now
        job.last_error = None
    else:
        job.attempts = int(job.attempts or 0) + 1
        job.last_error = (str(err or 'Delivery failed')[:1000])
        if job.attempts <= int(job.max_retries or 3):
            backoff_min = RETRY_BACKOFF_MINUTES[min(job.attempts - 1, len(RETRY_BACKOFF_MINUTES) - 1)]
            job.status = 'retry'
            job.next_attempt_at = now + timedelta(minutes=backoff_min)
        else:
            job.status = 'dead_letter'
    try:
        db.session.commit()
    except Exception:
        db.session.rollback()
    return ok, err


def enqueue_email(
    recipient_email,
    subject,
    text_body,
    html_body=None,
    template_key=None,
    category=None,
    unsubscribe_token=None,
    lang='en',
    bypass_quota=False,
    commit=True,
    email_type=None,
    force_immediate=False
):
    """
    Persist an email job in EmailQueueJob — or dispatch synchronously if Admin's per-email
    or per-rule policy selects 'immediate'.
    In pytest (`TESTING=True` without `EMAIL_QUEUE_DEFER=True`), delivers inline so existing tests see immediate outbox/logs.
    """
    ok_addr, clean_addr, email_err = validate_real_email(recipient_email, check_mx=False)
    if not ok_addr:
        return False, email_err

    clean_subj = re.sub(r'[\r\n]+', ' ', str(subject or '')).strip()[:255] or 'Notification'
    if category is None:
        category = 'notification' if template_key in NOTIFICATION_CATEGORY_TEMPLATES else 'essential'

    send_direct = bool(force_immediate)
    if not send_direct and template_key and template_key in DEFAULT_TEMPLATE_QUEUE_POLICY:
        send_direct = not should_queue_template(template_key)
    elif not send_direct and email_type:
        send_direct = not should_queue_email_type(email_type)

    if send_direct:
        return send_email(
            clean_addr,
            clean_subj,
            text_body or '',
            html_body=html_body,
            template_key=template_key,
            category='essential' if bypass_quota else category,
            unsubscribe_token=unsubscribe_token,
            lang=lang or 'en',
        )

    job = EmailQueueJob(
        recipient_email=clean_addr,
        subject=clean_subj,
        text_body=text_body or '',
        html_body=html_body,
        template_key=template_key,
        email_category=category,
        unsubscribe_token=unsubscribe_token,
        lang=lang or 'en',
        bypass_quota=bool(bypass_quota),
        status='pending',
        attempts=0,
        max_retries=3,
        next_attempt_at=datetime.utcnow(),
    )
    db.session.add(job)
    if commit:
        db.session.commit()
    else:
        db.session.flush()

    if current_app and current_app.config.get('TESTING') and not current_app.config.get('EMAIL_QUEUE_DEFER', False):
        return _deliver_queue_job(job)

    return True, None


def enqueue_templated_email(
    template_key,
    recipient_email,
    context=None,
    lang=None,
    category=None,
    unsubscribe_token=None,
    bypass_quota=False,
    email_type=None
):
    """Render an EmailTemplate and enqueue it cleanly into EmailQueueJob (respecting Admin Queue Policy)."""
    short_circuit, data = _render_template_payload(template_key, recipient_email, context=context, lang=lang)
    if short_circuit is not None:
        return short_circuit, data
    return enqueue_email(
        recipient_email,
        data['subject'],
        data['text_body'],
        html_body=data['html_body'],
        template_key=template_key,
        category=category,
        unsubscribe_token=unsubscribe_token,
        lang=data['lang'],
        bypass_quota=bypass_quota,
        email_type=email_type,
    )


def process_email_queue(batch_size=25):
    """Process due EmailQueueJob rows in FIFO `next_attempt_at` order."""
    now = datetime.utcnow()
    due_jobs = (
        EmailQueueJob.query
        .filter(
            EmailQueueJob.status.in_(['pending', 'retry']),
            EmailQueueJob.next_attempt_at <= now,
        )
        .order_by(EmailQueueJob.next_attempt_at.asc(), EmailQueueJob.id.asc())
        .limit(max(1, int(batch_size or 25)))
        .all()
    )
    summary = {'processed': len(due_jobs), 'sent': 0, 'retried': 0, 'dead_letter': 0}
    for job in due_jobs:
        ok, _err = _deliver_queue_job(job)
        if ok:
            summary['sent'] += 1
        elif job.status == 'dead_letter':
            summary['dead_letter'] += 1
        else:
            summary['retried'] += 1
    return summary


def get_email_queue_stats():
    """Return status counts across EmailQueueJob."""
    counts = {'pending': 0, 'retry': 0, 'dead_letter': 0, 'sent': 0, 'processing': 0}
    rows = db.session.query(EmailQueueJob.status, db.func.count(EmailQueueJob.id)).group_by(EmailQueueJob.status).all()
    for st, cnt in rows:
        if st in counts:
            counts[st] = int(cnt or 0)
    counts['active'] = counts['pending'] + counts['retry'] + counts['processing']
    return counts


def retry_dead_letter_jobs():
    """Re-queue all dead_letter email jobs back to pending with reset attempt counter."""
    now = datetime.utcnow()
    jobs = EmailQueueJob.query.filter_by(status='dead_letter').all()
    for job in jobs:
        job.status = 'pending'
        job.attempts = 0
        job.next_attempt_at = now
        job.last_error = None
    db.session.commit()
    return len(jobs)


def _hash_otp(email, purpose, otp_code):
    raw = f"{email.strip().lower()}:{purpose.strip().lower()}:{otp_code.strip()}".encode('utf-8')
    return hashlib.sha256(raw).hexdigest()


def create_and_send_otp(email, purpose, lang=None):
    """
    Generate a 6-digit verification code for (email, purpose), store its SHA-256 hash,
    and dispatch it via the 'email_verification_otp' template.
    """
    normalized = (email or '').strip().lower()
    purpose_key = (purpose or 'guest').strip().lower()

    EmailVerification.query.filter_by(
        email=normalized,
        purpose=purpose_key,
        is_used=False
    ).update({'is_used': True}, synchronize_session=False)

    otp_code = f"{secrets.randbelow(1000000):06d}"
    record = EmailVerification(
        email=normalized,
        purpose=purpose_key,
        code_hash=_hash_otp(normalized, purpose_key, otp_code),
        is_used=False,
        attempts=0,
        expires_at=datetime.utcnow() + timedelta(minutes=15),
    )
    db.session.add(record)
    db.session.commit()

    if current_app:
        current_app.extensions.setdefault('last_otp_by_email', {})[f'{purpose_key}:{normalized}'] = otp_code

    ok, err = send_templated_email(
        'email_verification_otp',
        normalized,
        context={'code': otp_code, 'expires_minutes': 15, 'email': normalized},
        lang=lang,
        category='essential',
    )
    return ok, err


def verify_email_otp(email, otp_code, purpose):
    """
    Confirm a 6-digit OTP (or previously verified session entry within 30 minutes) for (email, purpose).
    Returns (is_verified, error_message_or_none).
    """
    settings = get_email_settings()
    if not settings.require_email_verification:
        return True, None

    normalized = (email or '').strip().lower()
    purpose_key = (purpose or 'guest').strip().lower()
    cache_key = f'{purpose_key}:{normalized}'

    if has_request_context():
        verified_map = session.get('verified_emails') or {}
        ts = verified_map.get(cache_key)
        if ts and (datetime.utcnow().timestamp() - float(ts)) <= 1800:
            return True, None

    cleaned_otp = (otp_code or '').strip()
    if not cleaned_otp:
        return False, _('Please click "Send 6-Digit Code" and enter the verification code sent to your email.')

    record = EmailVerification.query.filter_by(
        email=normalized,
        purpose=purpose_key,
        is_used=False
    ).order_by(EmailVerification.id.desc()).first()

    if not record:
        return False, _('No active verification code found for this email. Please request a new 6-digit code.')

    if record.expires_at < datetime.utcnow():
        record.is_used = True
        db.session.commit()
        return False, _('Your verification code has expired. Please request a new 6-digit code.')

    if record.attempts >= 5:
        record.is_used = True
        db.session.commit()
        return False, _('Too many incorrect verification attempts. Please request a new 6-digit code.')

    expected_hash = _hash_otp(normalized, purpose_key, cleaned_otp)
    if not hmac.compare_digest(record.code_hash, expected_hash):
        record.attempts += 1
        if record.attempts >= 5:
            record.is_used = True
        db.session.commit()
        return False, _('Invalid verification code. Please check your email and try again.')

    record.is_used = True
    db.session.commit()

    if has_request_context():
        verified_map = dict(session.get('verified_emails') or {})
        verified_map[cache_key] = datetime.utcnow().timestamp()
        session['verified_emails'] = verified_map
        session.modified = True

    return True, None


def log_security_event(event_type, actor_label, actor_email=None, details=None, commit=True):
    """Record a security/audit event in SecurityLog without disrupting the primary flow."""
    try:
        ip = None
        if has_request_context():
            ip = (request.headers.get('X-Forwarded-For') or request.remote_addr or '')[:64] or None
        row = SecurityLog(
            event_type=(event_type or 'event')[:50],
            actor_label=(actor_label or '')[:120] or None,
            actor_email=(actor_email or '')[:120] or None,
            ip_address=ip,
            details=(str(details) if details else None),
        )
        db.session.add(row)
        if commit:
            db.session.commit()
        return row
    except Exception:
        db.session.rollback()
        return None


def mirror_admin_notification_emails(notif, action_url=None, email_category='notification'):
    """Mirror an already-saved AdminNotification by email to subscribed instant-mode Admins."""
    try:
        if not action_url:
            if has_request_context():
                try:
                    action_url = url_for('admin.admin_notifications_page', _external=True)
                except Exception:
                    action_url = '/admin/notifications'
            else:
                action_url = '/admin/notifications'

        admins = User.query.filter_by(is_admin=True).order_by(User.id.asc()).all()
        for adm in admins:
            if not adm.wants_admin_email_for(notif.notification_type):
                continue
            if (adm.email_digest_mode or 'instant') != 'instant':
                continue
            ok_addr, clean_addr, _err = validate_real_email(adm.email, check_mx=False)
            if not ok_addr:
                continue
            token = None
            try:
                token = make_unsubscribe_token('user', adm.id)
            except Exception:
                pass
            enqueue_templated_email(
                'admin_notification_alert',
                clean_addr,
                context={
                    'admin_name': adm.display_name(adm.preferred_lang or 'en'),
                    'notification_type': notif.notification_type,
                    'title': notif.title,
                    'message': notif.message,
                    'actor_name': notif.actor_name or _('System'),
                    'action_url': action_url,
                },
                lang=adm.preferred_lang or 'en',
                category=email_category,
                unsubscribe_token=token,
                email_type='admin_mirrors',
            )
    except Exception as exc:
        if current_app:
            current_app.logger.warning(f"Admin email mirroring skipped/partial error: {exc}")


def dispatch_admin_notification(
    notification_type,
    title,
    message,
    actor_type=None,
    actor_id=None,
    actor_name=None,
    related_subject_id=None,
    related_page_id=None,
    related_question_id=None,
    action_url=None,
    commit=True,
    email_category='notification',
):
    """
    Create an AdminNotification and mirror it by email to every Admin whose preferences enable
    this notification type and who uses 'instant' delivery mode.
    """
    notif = AdminNotification(
        notification_type=notification_type,
        title=(title or '')[:200],
        message=message or '',
        actor_type=actor_type,
        actor_id=actor_id,
        actor_name=(actor_name or '')[:100] if actor_name else None,
        related_subject_id=related_subject_id,
        related_page_id=related_page_id,
        related_question_id=related_question_id,
    )
    db.session.add(notif)
    if commit:
        db.session.commit()
    else:
        db.session.flush()

    mirror_admin_notification_emails(notif, action_url=action_url, email_category=email_category)
    return notif


def mirror_comment_email_to_admins(comment, subject, lecture):
    """Notify Admins subscribed to 'comment_added' when a lecture comment is posted."""
    try:
        action_url = url_for('admin.admin_comments_hub', _external=True) if has_request_context() else '/admin/comments'
    except Exception:
        action_url = '/admin/comments'

    msg = (
        f"Subject: {subject.name} | Lesson: {lecture.title}\n"
        f"By: {comment.author_name}" + (f" ({comment.author_email})" if comment.author_email else "") + "\n"
        f"Comment: {comment.comment_text}"
    )
    dummy = AdminNotification(
        notification_type='comment_added',
        title=f"{subject.name} — {lecture.title}",
        message=msg,
        actor_name=comment.author_name,
    )
    mirror_admin_notification_emails(dummy, action_url=action_url, email_category='notification')


def send_daily_digests():
    """Send daily digest emails to Admins whose email_digest_mode == 'daily'."""
    settings = get_email_settings()
    cutoff = datetime.utcnow() - timedelta(hours=24)
    recent = AdminNotification.query.filter(
        AdminNotification.is_deleted.is_(False),
        AdminNotification.created_at >= cutoff,
    ).order_by(AdminNotification.created_at.desc()).all()

    if not recent:
        return 0

    admins = User.query.filter_by(is_admin=True).order_by(User.id.asc()).all()
    sent_count = 0
    for adm in admins:
        if not bool(adm.email_notifications_enabled):
            continue
        if (adm.email_digest_mode or 'instant') != 'daily':
            continue
        matching = [n for n in recent if adm.wants_admin_email_for(n.notification_type)]
        if not matching:
            continue
        ok_addr, clean_addr, _err = validate_real_email(adm.email, check_mx=False)
        if not ok_addr:
            continue

        lines = [
            f"- [{n.notification_type}] {n.title} ({n.created_at.strftime('%Y-%m-%d %H:%M') if n.created_at else ''})"
            for n in matching[:40]
        ]
        try:
            dash_url = url_for('admin.admin_notifications_page', _external=True) if has_request_context() else '/admin/notifications'
        except Exception:
            dash_url = '/admin/notifications'
        try:
            unsub_tok = make_unsubscribe_token('user', adm.id)
        except Exception:
            unsub_tok = None

        ok, _err = enqueue_templated_email(
            'admin_daily_digest',
            clean_addr,
            context={
                'admin_name': adm.display_name(adm.preferred_lang or 'en'),
                'summary_date': datetime.utcnow().strftime('%Y-%m-%d'),
                'total_count': len(matching),
                'digest_body': "\n".join(lines),
                'dashboard_url': dash_url,
            },
            lang=adm.preferred_lang or 'en',
            category='notification',
            unsubscribe_token=unsub_tok,
            email_type='daily_digests',
        )
        if ok:
            sent_count += 1

    if sent_count > 0:
        settings.last_digest_sent_at = datetime.utcnow()
        db.session.commit()
    return sent_count


def record_server_error(exc, status_code=500):
    """Failure-proof wrapper: never raises, starts from a clean session."""
    try:
        tb_text = traceback.format_exc()
    except Exception:
        tb_text = ''
    try:
        db.session.rollback()
    except Exception:
        pass
    try:
        return _record_server_error_impl(exc, status_code, tb_text)
    except Exception:
        try:
            db.session.rollback()
        except Exception:
            pass
        try:
            if current_app:
                current_app.logger.exception('record_server_error failed')
        except Exception:
            pass
        return None


def _record_server_error_impl(exc, status_code=500, tb_text=None):
    """
    Record an unhandled 500 server crash with fingerprint deduplication & cooldown,
    create an AdminNotification, and alert Admins by email.
    """
    tb_text = tb_text if tb_text is not None else traceback.format_exc()
    err_type = type(exc).__name__
    err_msg = str(exc) or err_type
    req_path = request.path[:300] if has_request_context() else '/'
    req_method = request.method[:10] if has_request_context() else 'GET'

    last_tb_line = ''
    if tb_text:
        tb_lines = [ln.strip() for ln in tb_text.strip().splitlines() if ln.strip()]
        if tb_lines:
            last_tb_line = tb_lines[-1]

    fp_raw = f"{err_type}:{req_path}:{last_tb_line}"
    fingerprint = hashlib.sha256(fp_raw.encode('utf-8')).hexdigest()

    user_role = 'anonymous'
    uid = None
    reporter_email = None
    user_info = 'Anonymous Visitor'
    try:
        if current_user and current_user.is_authenticated:
            user_role = 'admin' if current_user.is_admin else 'teacher'
            uid = current_user.id
            reporter_email = current_user.email
            user_info = f"{current_user.username} ({user_role}, {current_user.email})"
    except Exception:
        pass

    cutoff = datetime.utcnow() - timedelta(hours=24)
    existing = ErrorReport.query.filter(
        ErrorReport.fingerprint == fingerprint,
        ErrorReport.status.in_(['open', 'investigating']),
        ErrorReport.created_at >= cutoff,
    ).order_by(ErrorReport.id.desc()).first()

    now = datetime.utcnow()
    should_email = True
    if existing:
        existing.hit_count = int(existing.hit_count or 1) + 1
        existing.error_message = err_msg[:4000]
        existing.traceback_text = tb_text[:10000]
        if existing.last_emailed_at and (now - existing.last_emailed_at).total_seconds() < 600:
            should_email = False
        else:
            existing.last_emailed_at = now
        report = existing
        db.session.commit()
    else:
        ref_code = f"ERR-{now.strftime('%Y%m%d')}-{secrets.token_hex(2).upper()}"
        while ErrorReport.query.filter_by(ref_code=ref_code).first():
            ref_code = f"ERR-{now.strftime('%Y%m%d')}-{secrets.token_hex(2).upper()}"
        report = ErrorReport(
            ref_code=ref_code,
            fingerprint=fingerprint,
            status_code=status_code,
            request_path=req_path,
            request_method=req_method,
            error_type=err_type[:120],
            error_message=err_msg[:4000],
            traceback_text=tb_text[:10000],
            user_role=user_role,
            user_id=uid,
            reporter_email=reporter_email,
            hit_count=1,
            status='open',
            last_emailed_at=now,
        )
        db.session.add(report)
        db.session.commit()

    if should_email:
        try:
            errors_url = url_for('admin.admin_errors', _external=True) if has_request_context() else '/admin/errors'
        except Exception:
            errors_url = '/admin/errors'
        db.session.add(AdminNotification(
            notification_type='error_report',
            title=f"500 Error {report.ref_code}: {err_type}"[:200],
            message=(
                f"Reference: {report.ref_code} (Hits: {report.hit_count})\n"
                f"Route: {req_method} {req_path}\n"
                f"User: {user_info}\n"
                f"Error: {err_type}: {err_msg[:500]}"
            ),
            actor_type=user_role if user_role in ('teacher', 'admin') else 'system',
            actor_id=uid,
            actor_name=user_info[:100],
        ))
        db.session.commit()

        admins = User.query.filter_by(is_admin=True).order_by(User.id.asc()).all()
        for adm in admins:
            if not adm.wants_admin_email_for('error_report'):
                continue
            ok_addr, clean_addr, _err = validate_real_email(adm.email, check_mx=False)
            if not ok_addr:
                continue
            send_templated_email(
                'server_error_alert',
                clean_addr,
                context={
                    'ref_code': report.ref_code,
                    'error_type': err_type,
                    'error_message': err_msg[:500],
                    'request_path': req_path,
                    'request_method': req_method,
                    'user_info': user_info,
                    'traceback_excerpt': tb_text[-1500:] if tb_text else err_msg,
                    'admin_errors_url': errors_url,
                },
                lang=adm.preferred_lang or 'en',
                category='essential',
            )
        from app.automation_engine import emit_event
        emit_event('server_error_500', {
            'ref_code': report.ref_code,
            'error_type': err_type,
            'request_path': req_path,
            'request_method': req_method,
            'hit_count': report.hit_count,
        })

    return report


def dispatch_portal_notification(
    recipient_type,
    account_obj,
    notification_type,
    title,
    message,
    sender_user_id=None,
    related_url=None,
    email_template_key=None,
    email_context=None,
    commit=True,
    force_email=False,
):
    """
    Create a personal PortalNotification for a unified Guest/Student (`Student` record)
    and optionally deliver an email copy unless muted (or `force_email=True` for essential notices).
    """
    if not account_obj:
        return None

    is_unified = isinstance(account_obj, Student)
    resolved_role = (account_obj.account_role if is_unified else recipient_type)
    notif = PortalNotification(
        recipient_type=resolved_role,
        guest_account_id=(
            account_obj.linked_guest_account_id if is_unified
            else (account_obj.id if recipient_type == 'guest' else None)
        ),
        student_record_id=(
            account_obj.id if is_unified
            else (account_obj.id if recipient_type == 'student' else None)
        ),
        notification_type=notification_type,
        title=(title or 'Notification')[:200],
        message=message or '',
        sender_user_id=sender_user_id,
        related_url=related_url[:300] if related_url else None,
    )
    db.session.add(notif)
    if commit:
        db.session.commit()

    allow_mail = force_email or bool(getattr(account_obj, 'email_notifications_enabled', True))
    if (
        email_template_key
        and getattr(account_obj, 'email', None)
        and allow_mail
    ):
        ok_addr, clean_addr, _err = validate_real_email(account_obj.email, check_mx=False)
        if ok_addr:
            ctx = dict(email_context or {})
            try:
                portal_url = url_for('portal.portal_access', _external=True) if has_request_context() else '/portal/access'
            except Exception:
                portal_url = '/portal/access'
            ctx.setdefault('portal_url', portal_url)
            rec_lang = getattr(account_obj, 'preferred_lang', 'en') or 'en'
            ctx.setdefault(
                'name',
                account_obj.display_name(rec_lang) if is_unified or recipient_type == 'student'
                else account_obj.display_name()
            )
            unsub_kind = 'student' if is_unified else recipient_type
            unsub = make_unsubscribe_token(unsub_kind, account_obj.id)
            enqueue_templated_email(
                email_template_key,
                clean_addr,
                context=ctx,
                lang=rec_lang,
                category='essential' if force_email else 'notification',
                unsubscribe_token=None if force_email else unsub,
                bypass_quota=bool(force_email),
                email_type='portal_notifications',
            )

    return notif
