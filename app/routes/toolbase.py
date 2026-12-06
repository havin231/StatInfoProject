import pandas as pd
from flask import Blueprint, render_template, url_for, flash, redirect, request, abort
from flask_babel import gettext as _
from flask_login import login_required, current_user
from sqlalchemy import desc

from app import db
from app.models import Tool
from app.forms import ToolForm, BulkImportForm

tools = Blueprint('tools', __name__)


def _normalize_tool_url(raw_link):
    """
    Normalize and sanitize external tool URLs.
    Prepends https:// when no scheme is supplied and rejects unsafe schemes.
    """
    cleaned = (raw_link or '').strip()
    if not cleaned:
        return None
    lower = cleaned.lower()
    if lower.startswith(('javascript:', 'data:', 'vbscript:')):
        return None
    if not lower.startswith(('http://', 'https://', '/')):
        cleaned = f'https://{cleaned}'
    return cleaned


def _flash_form_errors(form_obj):
    """Flash WTForms validation errors visibly so submissions never fail silently."""
    messages = []
    for field_name, errors in form_obj.errors.items():
        for err in errors:
            messages.append(str(err))
    if messages:
        flash(' '.join(messages), 'danger')


# ==============================================================================
# SECTION: TOOL BASE
# ==============================================================================

@tools.route('/toolbase', methods=['GET', 'POST'])
def toolbase():
    """
    TOOL BASE / EXTERNAL LINKS MANAGER
    """
    is_admin = bool(current_user.is_authenticated and current_user.is_admin)

    form = ToolForm()
    import_form = BulkImportForm()

    if request.method == 'POST':
        if not is_admin:
            abort(403)

        action = (request.form.get('form_action') or '').strip()
        uploaded_candidate = request.files.get('file')
        has_uploaded_file = bool(uploaded_candidate and (uploaded_candidate.filename or '').strip())

        # B. BULK IMPORT
        if action == 'import_tools' or (action == '' and has_uploaded_file):
            if import_form.validate_on_submit():
                uploaded_file = import_form.file.data
                filename = (uploaded_file.filename or '').lower()

                try:
                    if filename.endswith('.csv'):
                        try:
                            df = pd.read_csv(uploaded_file, encoding='utf-8-sig')
                        except Exception:
                            uploaded_file.stream.seek(0)
                            df = pd.read_csv(uploaded_file)
                    else:
                        df = pd.read_excel(uploaded_file)

                    df.columns = [str(c).lower().strip() for c in df.columns]

                    if 'name' not in df.columns or 'link' not in df.columns:
                        flash(_('Import Error: CSV must have "Name" and "Link" columns.'), 'danger')
                        return redirect(url_for('tools.toolbase'))

                    def _clean(val):
                        return '' if pd.isna(val) else str(val).strip()

                    count = 0
                    for _idx, row in df.iterrows():
                        t_title = _clean(row['name'])
                        t_link = _normalize_tool_url(_clean(row['link']))
                        t_desc = _clean(row.get('description', '')) if 'description' in df.columns else ''
                        t_title_ku = _clean(row.get('name_kurdish', '')) if 'name_kurdish' in df.columns else ''
                        t_desc_ku = _clean(row.get('description_kurdish', '')) if 'description_kurdish' in df.columns else ''

                        if t_title and t_link:
                            new_tool = Tool(
                                title=t_title[:100],
                                title_kurdish=t_title_ku[:100] or None,
                                link=t_link[:500],
                                description=t_desc or None,
                                description_kurdish=t_desc_ku or None
                            )
                            db.session.add(new_tool)
                            count += 1

                    db.session.commit()
                    flash(_('Success! Imported %(count)s tools from file.', count=count), 'success')
                    return redirect(url_for('tools.toolbase'))

                except Exception as e:
                    db.session.rollback()
                    flash(_('Import Failed: %(error)s', error=str(e)), 'danger')
            else:
                _flash_form_errors(import_form)

        # A. SINGLE TOOL ADD
        else:
            if form.validate_on_submit():
                raw_title = (form.title.data or '').strip()
                normalized_link = _normalize_tool_url(form.link.data)

                if not raw_title:
                    flash(_('Tool name is required.'), 'danger')
                elif not normalized_link:
                    flash(_('Please enter a valid URL (http:// or https://).'), 'danger')
                else:
                    new_tool = Tool(
                        title=raw_title[:100],
                        title_kurdish=((form.title_kurdish.data or '').strip()[:100] or None),
                        link=normalized_link[:500],
                        description=((form.description.data or '').strip() or None),
                        description_kurdish=((form.description_kurdish.data or '').strip() or None)
                    )
                    try:
                        db.session.add(new_tool)
                        db.session.commit()
                        flash(_('New tool added successfully.'), 'success')
                        return redirect(url_for('tools.toolbase'))
                    except Exception as e:
                        db.session.rollback()
                        flash(_('Error adding tool: %(error)s', error=str(e)), 'danger')
            else:
                _flash_form_errors(form)

    all_tools = Tool.query.order_by(desc(Tool.created_at), desc(Tool.id)).all()
    return render_template('toolbase.html', form=form, import_form=import_form, tools=all_tools, is_admin=is_admin)


@tools.route('/toolbase/edit/<int:tool_id>', methods=['POST'])
@login_required
def edit_tool(tool_id):
    """Update an existing external tool (Admin Only)."""
    if not current_user.is_admin:
        abort(403)

    tool = Tool.query.get_or_404(tool_id)
    new_title = (request.form.get('title') or '').strip()
    new_title_ku = (request.form.get('title_kurdish') or '').strip()
    normalized_link = _normalize_tool_url(request.form.get('link'))
    new_desc = (request.form.get('description') or '').strip()
    new_desc_ku = (request.form.get('description_kurdish') or '').strip()

    if not new_title:
        flash(_('Tool name is required.'), 'danger')
        return redirect(url_for('tools.toolbase'))

    if not normalized_link:
        flash(_('Please enter a valid URL (http:// or https://).'), 'danger')
        return redirect(url_for('tools.toolbase'))

    try:
        tool.title = new_title[:100]
        tool.title_kurdish = new_title_ku[:100] or None
        tool.link = normalized_link[:500]
        tool.description = new_desc or None
        tool.description_kurdish = new_desc_ku or None
        db.session.commit()
        flash(_('Tool updated successfully.'), 'success')
    except Exception as e:
        db.session.rollback()
        flash(_('Error updating tool: %(error)s', error=str(e)), 'danger')

    return redirect(url_for('tools.toolbase'))


@tools.route('/toolbase/delete/<int:tool_id>', methods=['POST'])
@login_required
def delete_tool(tool_id):
    if not current_user.is_admin:
        abort(403)

    tool = Tool.query.get_or_404(tool_id)
    try:
        db.session.delete(tool)
        db.session.commit()
        flash(_('Tool deleted.'), 'success')
    except Exception:
        db.session.rollback()
        flash(_('Error deleting tool.'), 'danger')

    return redirect(url_for('tools.toolbase'))


@tools.route('/toolbase/delete_all', methods=['POST'])
@login_required
def delete_all_tools():
    """
    DELETE ALL TOOLS
    """
    if not current_user.is_admin:
        abort(403)

    try:
        num_deleted = db.session.query(Tool).delete()
        db.session.commit()
        flash(_('All tools deleted! (%(count)s removed)', count=num_deleted), 'warning')
    except Exception as e:
        db.session.rollback()
        flash(_('Error deleting all tools: %(error)s', error=str(e)), 'danger')

    return redirect(url_for('tools.toolbase'))
