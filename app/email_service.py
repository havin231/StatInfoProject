import hashlib
import hmac
import html
import json
import secrets
import smtplib
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from email.message import EmailMessage

import email_validator
from flask import current_app, has_request_context, session
from flask_babel import get_locale, gettext as _

from app import db
from app.models import EmailLog, EmailSettings, EmailTemplate, EmailVerification

DISPOSABLE_EMAIL_DOMAINS = {
    '10minutemail.com', '10minutemail.net', 'burnermail.io', 'dispostable.com',
    'fakeinbox.com', 'getnada.com', 'guerrillamail.biz', 'guerrillamail.com',
    'guerrillamail.de', 'guerrillamail.info', 'guerrillamail.net', 'guerrillamail.org',
    'maildrop.cc', 'mailinator.com', 'mailinator.net', 'mailness.com', 'mohmal.com',
    'sharklasers.com', 'temp-mail.io', 'temp-mail.org', 'tempmail.com',
    'tempmail.net', 'tempmailaddress.com', 'throwawaymail.com', 'trashmail.com',
    'trashmail.net', 'yopmail.com', 'yopmail.fr', 'yopmail.net',
}

DEFAULT_EMAIL_TEMPLATES = [
    {
        'template_key': 'email_verification_otp',
        'name_en': 'Email Verification Code (OTP)',
        'name_ku': 'کۆدی دڵنیاکردنەوەی ئیمەیڵ (OTP)',
        'description_en': 'Sent to confirm a real email address for Guests, Teacher signups, and Staff email changes.',
        'description_ku': 'دەنێردرێت بۆ دڵنیابوونەوە لە ئیمەیڵی ڕاستەقینەی میوانان، داواکاری مامۆستا و گۆڕینی ئیمەیڵی ستاف.',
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
        'name_en': 'Welcome Guest — Auto-Generated 8-Char Code',
        'name_ku': 'بەخێربێیت میوان — کۆدی ٨ پیتی خۆکار',
        'description_en': 'Automatically sent to Guests on their first verified comment, feedback, or exam with their reusable 8-char code.',
        'description_ku': 'خۆکارانە دەنێردرێت بۆ میوانان لە یەکەم لێدوان، فیدباک یان تاقیکردنەوەی دڵنیاکراودا لەگەڵ کۆدە ٨ پیتییەکەیان.',
        'subject_en': '{site_name} — Your Personal 8-Character Guest Code: {code}',
        'subject_ku': '{site_name} — کۆدە ٨ پیتییە تایبەتەکەت: {code}',
        'body_en': (
            'Hello {name},\n\n'
            'Thank you for verifying your email ({email}) on {site_name}!\n\n'
            'Your personal 8-character Guest Code is: {code}\n\n'
            'Save this code! Next time you post a lecture comment, send feedback, or take a public exam/quiz, '
            'enter "{code}" instead of re-entering your personal details.'
        ),
        'body_ku': (
            'سڵاو {name}،\n\n'
            'سوپاس بۆ دڵنیاکردنەوەی ئیمەیڵەکەت ({email}) لە {site_name}!\n\n'
            'کۆدە ٨ پیتییە تایبەتەکەت بریتییە لە: {code}\n\n'
            'ئەم کۆدە بپارێزە! جاری داهاتوو بۆ لێدوان، فیدباک، یان تاقیکردنەوەی گشتی، '
            'تەنها کۆدی "{code}" بنووسە بێ ئەوەی پێویست بکات زانیارییەکانت بنووسیتەوە.'
        ),
        'placeholders_hint': '{name}, {code}, {email}, {site_name}',
        'is_enabled': True,
    },
    {
        'template_key': 'guest_code_resend',
        'name_en': 'Resend 8-Char Guest Code Reminder',
        'name_ku': 'ناردنەوەی کۆدی ٨ پیتی میوان',
        'description_en': 'Sent when a returning Guest asks to resend their 8-character code to their email.',
        'description_ku': 'دەنێردرێت کاتێک میوانێکی پێشوو داوای ناردنەوەی کۆدە ٨ پیتییەکەی دەکات بۆ ئیمەیڵەکەی.',
        'subject_en': '{site_name} — Your Saved 8-Character Guest Code',
        'subject_ku': '{site_name} — کۆدە ٨ پیتییە پاشەکەوتکراوەکەت',
        'body_en': (
            'Hello {name},\n\n'
            'You requested your saved 8-character Guest Code for {email} on {site_name}.\n\n'
            'Your 8-character Guest Code is: {code}\n\n'
            'Use this code on Comments, Feedback, and Public Exams.'
        ),
        'body_ku': (
            'سڵاو {name}،\n\n'
            'تۆ داوای کۆدە ٨ پیتییە پاشەکەوتکراوەکەت کرد بۆ ئیمەیڵی {email} لە {site_name}.\n\n'
            'کۆدە ٨ پیتییەکەت بریتییە لە: {code}\n\n'
            'ئەم کۆدە بەکاربهێنە بۆ لێدوان، فیدباک و تاقیکردنەوە گشتییەکان.'
        ),
        'placeholders_hint': '{name}, {code}, {email}, {site_name}',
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
]


class _SafeFormatDict(dict):
    def __missing__(self, key):
        return '{' + key + '}'


def get_email_settings():
    """Return the singleton EmailSettings row, creating sensible defaults if absent."""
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
        )
        db.session.add(settings)
        db.session.commit()
    return settings


def ensure_default_email_templates():
    """Ensure all 6 default automated email templates exist in the DB and return them in order."""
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


def _log_email_attempt(recipient_email, sender_email, template_key, subject, body_preview, provider, status, error_message=None):
    try:
        db.session.add(EmailLog(
            recipient_email=(recipient_email or '')[:120],
            sender_email=(sender_email or '')[:120] or None,
            template_key=(template_key or '')[:50] or None,
            subject=(subject or '')[:250],
            body_preview=(body_preview or '')[:1000] or None,
            provider=(provider or '')[:30] or None,
            status=status[:20],
            error_message=str(error_message)[:1000] if error_message else None,
        ))
        db.session.commit()
    except Exception:
        db.session.rollback()


def _send_via_brevo(settings, recipient_email, subject, text_body, html_body):
    if not (settings.api_key or '').strip():
        raise ValueError('Brevo API key is missing in Admin Email Settings.')
    payload = {
        'sender': {
            'name': settings.sender_name or 'StatInfoPRO',
            'email': settings.sender_email,
        },
        'to': [{'email': recipient_email}],
        'subject': subject,
        'textContent': text_body,
        'htmlContent': html_body,
    }
    req = urllib.request.Request(
        'https://api.brevo.com/v3/smtp/email',
        data=json.dumps(payload).encode('utf-8'),
        headers={
            'accept': 'application/json',
            'api-key': settings.api_key.strip(),
            'content-type': 'application/json',
            'User-Agent': 'StatInfoPRO/0.9.3',
        },
        method='POST',
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            if resp.status >= 400:
                raise RuntimeError(f'Brevo API returned HTTP {resp.status}')
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode('utf-8', errors='replace')[:300]
        raise RuntimeError(f'Brevo API HTTP {exc.code}: {detail}') from exc


def _send_via_sendgrid(settings, recipient_email, subject, text_body, html_body):
    if not (settings.api_key or '').strip():
        raise ValueError('SendGrid API key is missing in Admin Email Settings.')
    payload = {
        'personalizations': [{'to': [{'email': recipient_email}]}],
        'from': {
            'email': settings.sender_email,
            'name': settings.sender_name or 'StatInfoPRO',
        },
        'subject': subject,
        'content': [
            {'type': 'text/plain', 'value': text_body},
            {'type': 'text/html', 'value': html_body},
        ],
    }
    req = urllib.request.Request(
        'https://api.sendgrid.com/v3/mail/send',
        data=json.dumps(payload).encode('utf-8'),
        headers={
            'Authorization': f'Bearer {settings.api_key.strip()}',
            'Content-Type': 'application/json',
            'User-Agent': 'StatInfoPRO/0.9.3',
        },
        method='POST',
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            if resp.status >= 400:
                raise RuntimeError(f'SendGrid API returned HTTP {resp.status}')
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode('utf-8', errors='replace')[:300]
        raise RuntimeError(f'SendGrid API HTTP {exc.code}: {detail}') from exc


def _send_via_smtp(settings, recipient_email, subject, text_body, html_body):
    host = (settings.smtp_host or '').strip()
    if not host:
        raise ValueError('SMTP host is missing in Admin Email Settings.')
    port = int(settings.smtp_port or 587)

    msg = EmailMessage()
    sender_display = f'{settings.sender_name} <{settings.sender_email}>' if settings.sender_name else settings.sender_email
    msg['From'] = sender_display
    msg['To'] = recipient_email
    msg['Subject'] = subject
    msg.set_content(text_body)
    msg.add_alternative(html_body, subtype='html')

    if settings.smtp_use_ssl:
        with smtplib.SMTP_SSL(host, port, timeout=15) as server:
            if settings.smtp_username and settings.smtp_password:
                server.login(settings.smtp_username.strip(), settings.smtp_password)
            server.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=15) as server:
            if settings.smtp_use_tls:
                server.starttls()
            if settings.smtp_username and settings.smtp_password:
                server.login(settings.smtp_username.strip(), settings.smtp_password)
            server.send_message(msg)


def send_email(recipient_email, subject, text_body, html_body=None, template_key=None):
    """
    Send an email using the Admin-configured EmailSettings (Brevo API, SendGrid API, SMTP, or Console).
    Returns (success_bool, error_message_or_none).
    """
    settings = get_email_settings()
    sender_email = (settings.sender_email or '').strip() or 'noreply@statinfopro.local'
    sender_name = (settings.sender_name or '').strip() or 'StatInfoPRO'
    provider = (settings.provider or 'console').strip().lower()

    if not html_body:
        escaped = html.escape(text_body or '').replace('\n', '<br>')
        html_body = f'<div style="font-family: sans-serif; line-height: 1.6;">{escaped}</div>'

    is_testing = bool(current_app and current_app.config.get('TESTING'))
    suppress = bool(current_app and current_app.config.get('MAIL_SUPPRESS_SEND'))

    if suppress or provider == 'console' or (is_testing and provider == 'console'):
        if current_app:
            current_app.extensions.setdefault('outbox', []).append({
                'to': recipient_email,
                'from_email': sender_email,
                'from_name': sender_name,
                'template_key': template_key,
                'subject': subject,
                'text_body': text_body,
                'html_body': html_body,
            })
            current_app.logger.info(f"[Email:{provider}] To={recipient_email} From={sender_email} Subject={subject}")
        _log_email_attempt(recipient_email, sender_email, template_key, subject, text_body, provider, 'simulated')
        return True, None

    try:
        if provider == 'brevo_api':
            _send_via_brevo(settings, recipient_email, subject, text_body, html_body)
        elif provider == 'sendgrid_api':
            _send_via_sendgrid(settings, recipient_email, subject, text_body, html_body)
        elif provider == 'smtp':
            _send_via_smtp(settings, recipient_email, subject, text_body, html_body)
        else:
            raise ValueError(f'Unsupported email provider: {provider}')

        _log_email_attempt(recipient_email, sender_email, template_key, subject, text_body, provider, 'sent')
        return True, None
    except Exception as exc:
        err = str(exc)
        if current_app:
            current_app.logger.error(f"Email send failure ({provider}) to {recipient_email}: {err}")
        _log_email_attempt(recipient_email, sender_email, template_key, subject, text_body, provider, 'failed', err)
        return False, err


def send_templated_email(template_key, recipient_email, context=None, lang=None):
    """
    Render an Admin-editable bilingual EmailTemplate with safe placeholder substitution and send it.
    Returns (success_bool, error_message_or_none).
    """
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
    return send_email(recipient_email, subject, text_body, html_body=html_body, template_key=template_key)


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
