"""
Verification suite for StatInfoPRO v0.9.2 features:
1. ToolBase single-add fix (no silent submit drop), URL normalization, inline edit, CSV import, bilingual KU display.
2. About Us & Help 2-tab page, role-based How-to-Use guides (Guest / Teacher / Admin sees all 3), and expandable FAQ accordion.
3. Unified Admin Content & Help Manager (/admin/edit/about with novalidate + TinyMCE triggerSave & bilingual FAQ CRUD).
4. Global footer feedback box across pages -> AdminNotifications ('user_feedback'), CommentGuest 8-char code interoperability, and staff direct feedback.
5. 22-CSV Full Backup & Zero-Loss Restore including SiteInfo help guides, FaqItem (22_faqs.csv), and user_feedback notifications.
"""
import io
import zipfile
from app.models import (
    Tool, SiteInfo, FaqItem, AdminNotification, CommentGuest, GuestAccount
)
from tests.conftest import verify_otp_for_email


def _login(client, email, password):
    return client.post('/login', data={'email': email, 'password': password}, follow_redirects=True)


def test_toolbase_add_normalize_edit_import_and_permissions(client, db, admin_user, teacher_user):
    """Adding a tool without 'submit' key works, URLs normalize safely, inline edit works, CSV imports EN/KU, non-admins blocked."""
    # Non-admin POST blocked
    resp_guest = client.post('/toolbase', data={'title': 'Blocked', 'link': 'https://example.com'})
    assert resp_guest.status_code == 403

    _login(client, 'teacher@test.com', 'teacher123')
    resp_teacher = client.post('/toolbase', data={'title': 'Blocked', 'link': 'https://example.com'})
    assert resp_teacher.status_code == 403
    client.get('/logout')

    # Admin login & add without 'submit' field name, plus bare domain auto-normalization
    _login(client, 'admin@test.com', 'admin123')
    r_add = client.post('/toolbase', data={
        'form_action': 'add_tool',
        'title': 'Desmos Graphing',
        'title_kurdish': 'دێسمۆس',
        'link': 'desmos.com/calculator',
        'description': 'Interactive graphing calculator',
        'description_kurdish': 'ژمێریاری گرافیکی',
    }, follow_redirects=True)
    assert r_add.status_code == 200
    tool = Tool.query.first()
    assert tool is not None
    assert tool.link == 'https://desmos.com/calculator'
    assert tool.title_kurdish == 'دێسمۆس'

    # Reject javascript: scheme
    r_xss = client.post('/toolbase', data={
        'form_action': 'add_tool',
        'title': 'Evil',
        'link': 'javascript:alert(1)',
    }, follow_redirects=True)
    assert r_xss.status_code == 200
    assert Tool.query.filter_by(title='Evil').count() == 0

    # Edit tool (Teacher blocked -> 403; Admin succeeds)
    client.get('/logout')
    _login(client, 'teacher@test.com', 'teacher123')
    assert client.post(f'/toolbase/edit/{tool.id}', data={'title': 'Hack', 'link': 'https://x.com'}).status_code == 403
    client.get('/logout')

    _login(client, 'admin@test.com', 'admin123')
    r_edit = client.post(f'/toolbase/edit/{tool.id}', data={
        'title': 'Desmos Studio',
        'title_kurdish': 'ستۆدیۆی دێسمۆس',
        'link': 'www.desmos.com',
        'description': 'Updated desc',
        'description_kurdish': 'وەسفی نوێکراو',
    }, follow_redirects=True)
    assert r_edit.status_code == 200
    db.session.refresh(tool)
    assert tool.title == 'Desmos Studio'
    assert tool.link == 'https://www.desmos.com'

    # Check Kurdish rendering on /toolbase
    client.get('/set-lang/ku')
    r_ku = client.get('/toolbase').get_data(as_text=True)
    assert 'ستۆدیۆی دێسمۆس' in r_ku
    assert 'وەسفی نوێکراو' in r_ku
    client.get('/set-lang/en')

    # Bulk CSV import with UTF-8 + Kurdish columns
    csv_bytes = (
        "Name,Name_Kurdish,Link,Description,Description_Kurdish\n"
        "GeoGebra,جیۆجیبرا,geogebra.org,Geometry suite,ئامرازی ئەندازە\n"
    ).encode('utf-8-sig')
    r_imp = client.post(
        '/toolbase',
        data={'form_action': 'import_tools', 'file': (io.BytesIO(csv_bytes), 'tools.csv')},
        content_type='multipart/form-data',
        follow_redirects=True
    )
    assert r_imp.status_code == 200
    geo = Tool.query.filter_by(title='GeoGebra').first()
    assert geo is not None
    assert geo.title_kurdish == 'جیۆجیبرا'
    assert geo.link == 'https://geogebra.org'


def test_about_edit_manager_and_role_based_help_visibility(client, db, admin_user, teacher_user):
    """Unified /admin/edit/about saves all 4 TinyMCE sections and enforces Guest / Teacher / Admin (all 3) visibility."""
    # Teacher cannot access /admin/edit/about or FAQ mutations
    _login(client, 'teacher@test.com', 'teacher123')
    assert client.get('/admin/edit/about').status_code == 403
    assert client.post('/admin/faq/add', data={'question': 'Q', 'answer': 'A'}).status_code == 403
    client.get('/logout')

    # Admin accesses /admin/edit/about and verifies novalidate + triggerSave + 5 section links
    _login(client, 'admin@test.com', 'admin123')
    r_mgr = client.get('/admin/edit/about').get_data(as_text=True)
    assert 'novalidate' in r_mgr
    assert 'tinymce.triggerSave()' in r_mgr
    for sec in ['about', 'help_guest', 'help_teacher', 'help_admin', 'faq']:
        assert f'section={sec}' in r_mgr

    sections = {
        'about': ('About Platform', 'دەربارەی سەکۆکە', '<p>ABOUT_UNIQUE_BODY_EN</p>', '<p>ABOUT_UNIQUE_BODY_KU</p>'),
        'help_guest': ('Guest Guide', 'ڕێنمایی میوان', '<p>GUEST_GUIDE_MARKER_EN</p>', '<p>GUEST_GUIDE_MARKER_KU</p>'),
        'help_teacher': ('Teacher Guide', 'ڕێنمایی مامۆستا', '<p>TEACHER_GUIDE_MARKER_EN</p>', '<p>TEACHER_GUIDE_MARKER_KU</p>'),
        'help_admin': ('Admin Guide', 'ڕێنمایی بەڕێوەبەر', '<p>ADMIN_GUIDE_MARKER_EN</p>', '<p>ADMIN_GUIDE_MARKER_KU</p>'),
    }
    for key, (t_en, t_ku, c_en, c_ku) in sections.items():
        resp = client.post('/admin/edit/about', data={
            'section': key,
            'title': t_en,
            'title_kurdish': t_ku,
            'content': c_en,
            'content_kurdish': c_ku,
        }, follow_redirects=True)
        assert resp.status_code == 200
        assert SiteInfo.query.filter_by(key=key).first().content == c_en

    # 1. Admin sees ALL THREE guides together in Help tab + About Us tab
    r_admin_about = client.get('/about').get_data(as_text=True)
    assert 'id="about-pane"' in r_admin_about
    assert 'id="help-pane"' in r_admin_about
    assert 'ABOUT_UNIQUE_BODY_EN' in r_admin_about
    assert 'ADMIN_GUIDE_MARKER_EN' in r_admin_about
    assert 'TEACHER_GUIDE_MARKER_EN' in r_admin_about
    assert 'GUEST_GUIDE_MARKER_EN' in r_admin_about

    # ?tab=help activates Help tab
    r_help_tab = client.get('/about?tab=help').get_data(as_text=True)
    assert 'id="help-tab"' in r_help_tab
    assert 'id="help-pane"' in r_help_tab
    assert 'class="tab-pane fade show active"\n                id="help-pane"' in r_help_tab

    # 2. Teacher sees ONLY teacher guide
    client.get('/logout')
    _login(client, 'teacher@test.com', 'teacher123')
    r_teacher_about = client.get('/about').get_data(as_text=True)
    assert 'ABOUT_UNIQUE_BODY_EN' in r_teacher_about
    assert 'TEACHER_GUIDE_MARKER_EN' in r_teacher_about
    assert 'GUEST_GUIDE_MARKER_EN' not in r_teacher_about
    assert 'ADMIN_GUIDE_MARKER_EN' not in r_teacher_about
    client.get('/logout')

    # 3. Guest sees ONLY guest guide (EN & KU)
    r_guest_en = client.get('/about').get_data(as_text=True)
    assert 'ABOUT_UNIQUE_BODY_EN' in r_guest_en
    assert 'GUEST_GUIDE_MARKER_EN' in r_guest_en
    assert 'TEACHER_GUIDE_MARKER_EN' not in r_guest_en
    assert 'ADMIN_GUIDE_MARKER_EN' not in r_guest_en

    client.get('/set-lang/ku')
    r_guest_ku = client.get('/about').get_data(as_text=True)
    assert 'ABOUT_UNIQUE_BODY_KU' in r_guest_ku
    assert 'GUEST_GUIDE_MARKER_KU' in r_guest_ku
    assert 'TEACHER_GUIDE_MARKER_KU' not in r_guest_ku


def test_faq_bilingual_crud_and_expandable_accordion(client, db, admin_user, teacher_user):
    """Admin creates/edits/deletes bilingual FAQs and /about Help tab renders expandable FAQ box."""
    _login(client, 'admin@test.com', 'admin123')
    r_add = client.post('/admin/faq/add', data={
        'question': 'How do I take an exam?',
        'question_kurdish': 'چۆن تاقیکردنەوە ئەنجام بدەم؟',
        'answer': 'Open any subject and press Start Exam.',
        'answer_kurdish': 'هەر وانەیەک بکەرەوە و دەستپێکردن داگرە.',
        'sort_order': 1,
    }, follow_redirects=True)
    assert r_add.status_code == 200
    faq = FaqItem.query.first()
    assert faq is not None
    assert faq.question == 'How do I take an exam?'

    # Edit FAQ
    r_edit = client.post(f'/admin/faq/{faq.id}/edit', data={
        'question': 'How do I start a quiz?',
        'question_kurdish': 'چۆن کویز دەستپێبکەم؟',
        'answer': 'Open a lesson and click Take Quiz.',
        'answer_kurdish': 'وانەیەک بکەرەوە و کویز هەڵبژێرە.',
        'sort_order': 2,
    }, follow_redirects=True)
    assert r_edit.status_code == 200
    db.session.refresh(faq)
    assert faq.question == 'How do I start a quiz?'
    assert faq.sort_order == 2
    client.get('/logout')

    # Verify EN + KU accordion rendering on /about
    r_en = client.get('/about').get_data(as_text=True)
    assert 'id="howToUseCollapse"' in r_en
    assert 'id="faqSectionCollapse"' in r_en
    assert 'id="faqAccordion"' in r_en
    assert 'How do I start a quiz?' in r_en
    assert 'Open a lesson and click Take Quiz.' in r_en

    client.get('/set-lang/ku')
    r_ku = client.get('/about').get_data(as_text=True)
    assert 'چۆن کویز دەستپێبکەم؟' in r_ku
    assert 'وانەیەک بکەرەوە و کویز هەڵبژێرە.' in r_ku
    client.get('/set-lang/en')

    # Teacher blocked from deleting FAQ; Admin can delete
    _login(client, 'teacher@test.com', 'teacher123')
    assert client.post(f'/admin/faq/{faq.id}/delete').status_code == 403
    client.get('/logout')

    _login(client, 'admin@test.com', 'admin123')
    r_del = client.post(f'/admin/faq/{faq.id}/delete', follow_redirects=True)
    assert r_del.status_code == 200
    assert FaqItem.query.count() == 0


def test_global_footer_feedback_box_guest_codes_and_admin_notifications(
    app, client, db, admin_user, teacher_user, sample_subject, sample_page
):
    """Footer feedback box renders across pages, supports verified email + auto-emailed 8-char unified GuestAccount reuse, and staff direct submit."""
    # Footer appears across multiple pages
    for path in ['/', '/about', '/toolbase']:
        html = client.get(path).get_data(as_text=True)
        assert 'id="site-feedback-footer"' in html
        assert 'id="footerFeedbackModal"' in html

    # Guest submits feedback with verified real email + OTP (auto-creates unified GuestAccount)
    otp_salar = verify_otp_for_email(app, client, 'salar@example.com')
    r_fb1 = client.post('/feedback', data={
        'next_url': '/about?tab=help',
        'source_page': '/about',
        'feedback_text': 'پێشنیارێکی بەسوود بۆ ماڵپەڕەکە',
        'guest_mode': 'details',
        'author_name': 'Salar Visitor',
        'author_email': 'salar@example.com',
        'email_otp': otp_salar,
        'author_birth_date': '2003-04-10',
        'personality_info': '2nd year stats student',
    }, follow_redirects=True)
    assert r_fb1.status_code == 200

    ga = GuestAccount.query.filter_by(name='Salar Visitor').first()
    assert ga is not None and len(ga.guest_code) == 8

    notif1 = AdminNotification.query.filter_by(notification_type='user_feedback').first()
    assert notif1 is not None
    assert notif1.actor_name == 'Salar Visitor'
    assert ga.guest_code in notif1.message
    assert 'پێشنیارێکی بەسوود بۆ ماڵپەڕەکە' in notif1.message

    # Exact same GuestAccount code works in the lecture comment system!
    r_comment = client.post(f'/subject/{sample_subject.slug}/page/{sample_page.id}/comment', data={
        'guest_mode': 'code',
        'comment_guest_code': ga.guest_code,
        'comment_text': 'Using my feedback code on a lesson comment!',
    }, follow_redirects=True)
    assert r_comment.status_code == 200
    assert ga.guest_code in r_fb1.get_data(as_text=True)

    # Code generated in lecture comments also works in footer /feedback!
    otp_narin = verify_otp_for_email(app, client, 'narin.v@example.com')
    r_comment2 = client.post(f'/subject/{sample_subject.slug}/page/{sample_page.id}/comment', data={
        'guest_mode': 'details',
        'author_name': 'Narin',
        'author_email': 'narin.v@example.com',
        'email_otp': otp_narin,
        'author_birth_date': '2004-06-15',
        'comment_text': 'First lesson comment',
    }, follow_redirects=True)
    assert r_comment2.status_code == 200
    ga_narin = GuestAccount.query.filter_by(name='Narin').first()
    assert ga_narin is not None

    r_fb2 = client.post('/feedback', data={
        'next_url': '/toolbase',
        'source_page': '/toolbase',
        'feedback_text': 'Great graphing tools!',
        'guest_mode': 'code',
        'comment_guest_code': ga_narin.guest_code,
    }, follow_redirects=True)
    assert r_fb2.status_code == 200
    notif2 = AdminNotification.query.filter_by(notification_type='user_feedback', actor_name='Narin').first()
    assert notif2 is not None
    assert 'Great graphing tools!' in notif2.message

    # Invalid guest code or missing birth date rejected cleanly
    client.post('/feedback', data={
        'next_url': '/',
        'feedback_text': 'Bad code test',
        'guest_mode': 'code',
        'comment_guest_code': 'ZZZZ9999',
    }, follow_redirects=True)
    assert AdminNotification.query.filter(AdminNotification.message.contains('Bad code test')).count() == 0

    # Logged-in Teacher submits feedback directly without personal detail fields
    _login(client, 'teacher@test.com', 'teacher123')
    html_staff = client.get('/toolbase').get_data(as_text=True)
    assert 'id="site-feedback-footer"' in html_staff
    assert 'id="footerFeedbackModal"' not in html_staff

    r_fb_t = client.post('/feedback', data={
        'next_url': '/teacher/dashboard',
        'source_page': '/teacher/dashboard',
        'feedback_text': 'Teacher suggestion for dashboard',
    }, follow_redirects=True)
    assert r_fb_t.status_code == 200
    notif_t = AdminNotification.query.filter_by(
        notification_type='user_feedback', actor_type='teacher', actor_id=teacher_user.id
    ).first()
    assert notif_t is not None
    assert 'Teacher suggestion for dashboard' in notif_t.message
    client.get('/logout')

    # Admin sees User Feedback in dashboard unread box & /admin/notifications?type=user_feedback
    _login(client, 'admin@test.com', 'admin123')
    dash_html = client.get('/teacher/dashboard').get_data(as_text=True)
    assert 'User Feedback' in dash_html
    assert 'Salar Visitor' in dash_html

    notif_page_html = client.get('/admin/notifications?type=user_feedback').get_data(as_text=True)
    assert 'Teacher suggestion for dashboard' in notif_page_html
    assert 'User Feedback' in notif_page_html


def test_backup_restore_includes_help_guides_faqs_and_feedback_22_csvs(client, db, admin_user):
    """22-CSV Backup & Restore preserves all 4 SiteInfo keys, FaqItem (22_faqs.csv), and user_feedback notifications."""
    db.session.add_all([
        SiteInfo(key='about', title='About Us', title_kurdish='دەربارە', content='<p>About</p>', content_kurdish='<p>دەربارە</p>'),
        SiteInfo(key='help_guest', title='Guest', content='<p>Guest Help</p>'),
        SiteInfo(key='help_teacher', title='Teacher', content='<p>Teacher Help</p>'),
        SiteInfo(key='help_admin', title='Admin', content='<p>Admin Help</p>'),
        FaqItem(question='Q1?', question_kurdish='پ١؟', answer='A1\nLine2', answer_kurdish='و١', sort_order=3),
        AdminNotification(
            notification_type='user_feedback',
            title='Feedback from Tara',
            message='From: Tara\nFeedback: Nice help tab!',
            actor_type='visitor',
            actor_name='Tara',
        ),
    ])
    db.session.commit()

    _login(client, 'admin@test.com', 'admin123')
    zip_bytes = client.get('/admin/export/full_backup').data
    with zipfile.ZipFile(io.BytesIO(zip_bytes), 'r') as zf:
        names = set(zf.namelist())
        assert '22_faqs.csv' in names
        assert len(names) == 32

    # Wipe & re-setup temp admin & restore
    client.post('/admin/system/wipe_clean', data={'confirm_wipe': 'y'}, follow_redirects=True)
    assert FaqItem.query.count() == 0
    assert SiteInfo.query.count() == 0

    client.post('/setup', data={
        'username': 'TempAdmin',
        'email': 'temp@test.com',
        'password': 'temppassword',
        'confirm_password': 'temppassword',
    })
    _login(client, 'temp@test.com', 'temppassword')
    resp = client.post(
        '/admin/system/restore',
        data={'backup_file': (io.BytesIO(zip_bytes), 'backup.zip'), 'confirm_wipe': 'y'},
        content_type='multipart/form-data',
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert SiteInfo.query.filter_by(key='help_guest', content='<p>Guest Help</p>').count() == 1
    assert SiteInfo.query.filter_by(key='help_teacher', content='<p>Teacher Help</p>').count() == 1
    assert SiteInfo.query.filter_by(key='help_admin', content='<p>Admin Help</p>').count() == 1
    faq = FaqItem.query.filter_by(question='Q1?', question_kurdish='پ١؟', sort_order=3).first()
    assert faq is not None and faq.answer == 'A1\nLine2'
    assert AdminNotification.query.filter_by(notification_type='user_feedback', actor_name='Tara').count() == 1
