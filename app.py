"""
Flask web app for Meesho PDF extraction:
1. Supplier Manifest: Picklist & Courier Packing Lists
2. Sub Order Labels: High-performance multi-page shipping labels parser (handles 1,000+ pages)
3. Mapping Manager: Admin-protected SKU → Category mapping editor
"""

import json
import os
import traceback
from datetime import timedelta
from functools import wraps

from flask import Flask, render_template, request, session, redirect, url_for, flash
from parsers import parse_manifest, parse_labels
from werkzeug.utils import secure_filename

app = Flask(__name__)
app.secret_key = 'mg-meesho-7f3k9p-secret-2026'
app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(days=30)
app.config['SESSION_COOKIE_HTTPONLY'] = True
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
app.config['UPLOAD_FOLDER'] = os.path.join(os.path.dirname(__file__), 'uploads')
app.config['MAX_CONTENT_LENGTH'] = 150 * 1024 * 1024  # 150 MB max upload
os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)

# --- Auth ---
ADMIN_USER = "Darshil"
ADMIN_PASS = "msh@2026"

# --- Mapping, Excel columns & UI config files ---
MAPPING_FILE = os.path.join(os.path.dirname(__file__), 'mapping.json')
EXCEL_COLUMNS_FILE = os.path.join(os.path.dirname(__file__), 'excel_columns.json')
UI_CONFIG_FILE = os.path.join(os.path.dirname(__file__), 'ui_config.json')

DEFAULT_UI_CONFIG = [
    {"id": "horizontal_excel", "label": "Sheet Row Format (Ready to Paste)", "visible": True},
    {"id": "detailed_excel", "label": "Excel-Ready Detailed Grid", "visible": True},
    {"id": "overall_total", "label": "Overall Total (By SKU)", "visible": True},
    {"id": "category_total", "label": "By Product Category", "visible": True},
    {"id": "courier_cards", "label": "Per-Courier Breakdown Cards", "visible": True},
]


def load_mapping():
    if os.path.exists(MAPPING_FILE):
        with open(MAPPING_FILE, 'r', encoding='utf-8') as f:
            return json.load(f)
    return {}


def save_mapping(mapping):
    with open(MAPPING_FILE, 'w', encoding='utf-8') as f:
        json.dump(mapping, f, indent=2, ensure_ascii=False)


def load_excel_columns():
    if os.path.exists(EXCEL_COLUMNS_FILE):
        with open(EXCEL_COLUMNS_FILE, 'r', encoding='utf-8') as f:
            return json.load(f)
    return []


def save_excel_columns(columns):
    with open(EXCEL_COLUMNS_FILE, 'w', encoding='utf-8') as f:
        json.dump(columns, f, indent=2, ensure_ascii=False)


def load_ui_config():
    if os.path.exists(UI_CONFIG_FILE):
        with open(UI_CONFIG_FILE, 'r', encoding='utf-8') as f:
            saved = json.load(f)
        # Ensure any new default sections are appended if missing
        saved_ids = {s.get('id') for s in saved}
        for d in DEFAULT_UI_CONFIG:
            if d['id'] not in saved_ids:
                saved.append(dict(d))
        return saved
    return [dict(d) for d in DEFAULT_UI_CONFIG]


def save_ui_config(config):
    with open(UI_CONFIG_FILE, 'w', encoding='utf-8') as f:
        json.dump(config, f, indent=2, ensure_ascii=False)


def apply_category_mapping(courier_groups, mapping):
    """
    Given courier_groups {courier: [(sku, qty)]} and a mapping {sku: category},
    return ({courier: {category: qty}}, [unmapped_skus]) for JS-driven category filtering.
    """
    # Build a lowercase lookup for case-insensitive matching
    lower_map = {k.strip().lower(): v.strip() for k, v in mapping.items()}

    result = {}
    unmapped_skus = []
    unmapped_seen = set()

    for courier, items in courier_groups.items():
        cat_totals = {}
        for sku, qty in items:
            raw_category = (
                mapping.get(sku)
                or mapping.get(sku.strip())
                or lower_map.get(sku.strip().lower())
            )
            if not raw_category:
                clean_sku = sku.strip()
                if clean_sku not in unmapped_seen:
                    unmapped_seen.add(clean_sku)
                    unmapped_skus.append(clean_sku)
                category = 'Other'
            else:
                category = raw_category
            cat_totals[category] = cat_totals.get(category, 0) + qty
        result[courier] = cat_totals
    return result, unmapped_skus


def prepare_mapping_data(data):
    """
    Apply SKU-to-category mapping to parsed PDF data and return
    (category_by_courier_json, unmapped_error_or_none).
    """
    mapping = load_mapping()
    category_by_courier, unmapped_skus = apply_category_mapping(data['courier_groups'], mapping)
    data['courier_groups_json'] = json.dumps({
        courier: [[sku, qty] for sku, qty in items]
        for courier, items in data['courier_groups'].items()
    })
    error = None
    if unmapped_skus:
        sku_list = ', '.join(unmapped_skus)
        error = f'Missing group mapping for SKU(s): {sku_list}. Please add them in SKU Mapping.'
    return json.dumps(category_by_courier), error


def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get('logged_in'):
            return redirect(url_for('login'))
        return f(*args, **kwargs)
    return decorated


# ─────────────────────────────────────────────
# Auth routes
# ─────────────────────────────────────────────

@app.route('/login', methods=['GET', 'POST'])
def login():
    if session.get('logged_in'):
        return redirect(url_for('mapping_page'))
    error = None
    if request.method == 'POST':
        username = request.form.get('username', '').strip()
        password = request.form.get('password', '').strip()
        if username == ADMIN_USER and password == ADMIN_PASS:
            session.permanent = True
            session['logged_in'] = True
            return redirect(url_for('mapping_page'))
        error = 'Invalid username or password.'
    return render_template('login.html', error=error)


@app.route('/logout')
def logout():
    session.clear()
    return redirect(url_for('login'))


# ─────────────────────────────────────────────
# Mapping admin routes
# ─────────────────────────────────────────────

@app.route('/mapping', methods=['GET'])
@login_required
def mapping_page():
    mapping = load_mapping()
    return render_template(
        'mapping.html',
        admin_tab='mapping',
        mapping=mapping,
    )


@app.route('/mapping/save', methods=['POST'])
@login_required
def mapping_save():
    skus = request.form.getlist('sku[]')
    cats = request.form.getlist('category[]')
    new_mapping = {}
    for sku, cat in zip(skus, cats):
        sku = sku.strip()
        cat = cat.strip()
        if sku:
            new_mapping[sku] = cat
    save_mapping(new_mapping)
    flash(f'Mapping saved — {len(new_mapping)} entries updated.', 'success')
    return redirect(url_for('mapping_page'))


@app.route('/mapping/excel-format', methods=['GET'])
@login_required
def excel_format_page():
    mapping = load_mapping()
    excel_columns = load_excel_columns()
    categories = sorted({v.strip() for v in mapping.values() if v and v.strip()}, key=str.lower)
    return render_template(
        'admin_excel.html',
        admin_tab='excel',
        excel_columns=excel_columns,
        categories=categories,
    )


@app.route('/mapping/excel-columns/save', methods=['POST'])
@login_required
def excel_columns_save():
    mapping = load_mapping()
    valid_categories = {v.strip() for v in mapping.values() if v and v.strip()}
    valid_categories.add('Other')

    columns_json_raw = request.form.get('columns_json', '').strip()
    new_columns = []

    if columns_json_raw:
        try:
            parsed = json.loads(columns_json_raw)
            for item in parsed:
                header = str(item.get('header', '')).strip()
                raw_cats = item.get('categories', [])
                cats = [str(c).strip() for c in raw_cats if str(c).strip() in valid_categories]
                if header and cats:
                    new_columns.append({'header': header, 'categories': cats})
        except Exception:
            pass
    else:
        headers = request.form.getlist('col_header[]')
        categories = request.form.getlist('col_category[]')
        for header, category in zip(headers, categories):
            header = header.strip()
            category = category.strip()
            if header and category in valid_categories:
                new_columns.append({'header': header, 'categories': [category]})

    save_excel_columns(new_columns)
    flash(f'Excel format saved — {len(new_columns)} columns configured.', 'success')
    return redirect(url_for('excel_format_page'))


@app.route('/mapping/ui-layout', methods=['GET'])
@login_required
def ui_layout_page():
    ui_config = load_ui_config()
    return render_template(
        'admin_ui.html',
        admin_tab='ui',
        ui_config=ui_config,
    )


@app.route('/mapping/ui-config/save', methods=['POST'])
@login_required
def ui_config_save():
    section_ids = request.form.getlist('section_id[]')
    visible_ids = set(request.form.getlist('section_visible[]'))
    label_map = {d['id']: d['label'] for d in DEFAULT_UI_CONFIG}
    new_config = []
    seen = set()
    for sid in section_ids:
        if sid in label_map and sid not in seen:
            seen.add(sid)
            new_config.append({
                'id': sid,
                'label': label_map[sid],
                'visible': sid in visible_ids,
            })
    for d in DEFAULT_UI_CONFIG:
        if d['id'] not in seen:
            new_config.append(dict(d))
    save_ui_config(new_config)
    flash('UI layout & section order saved.', 'success')
    return redirect(url_for('ui_layout_page'))


# ─────────────────────────────────────────────
# Main pages
# ─────────────────────────────────────────────

@app.route('/', methods=['GET', 'POST'])
def manifest():
    data = None
    error = None
    category_by_courier_json = '{}'
    excel_columns_json = json.dumps(load_excel_columns())
    ui_config = load_ui_config()
    ui_config_json = json.dumps(ui_config)

    if request.method == 'POST':
        file = request.files.get('pdf')
        if not file or not file.filename:
            error = 'Please select a Supplier Manifest PDF file.'
        elif not file.filename.lower().endswith('.pdf'):
            error = 'Only PDF files are allowed.'
        else:
            safe_name = secure_filename(file.filename) or 'manifest.pdf'
            filepath = os.path.join(app.config['UPLOAD_FOLDER'], safe_name)
            file.save(filepath)
            try:
                data = parse_manifest(filepath)
                if not data or data.get('grand_total', 0) == 0:
                    error = 'No manifest data could be found in this PDF. Please check if this is a Supplier Manifest PDF.'
                else:
                    category_by_courier_json, error = prepare_mapping_data(data)
            except Exception as e:
                traceback.print_exc()
                error = f'Failed to process Supplier Manifest: {str(e)}'
            finally:
                if os.path.exists(filepath):
                    try:
                        os.remove(filepath)
                    except Exception:
                        pass

    return render_template(
        'index.html',
        active_tab='manifest',
        page_title='Supplier Manifest Manager',
        page_desc='Upload Supplier Manifest PDF → Courier-wise SKU summary',
        upload_placeholder='Drop your Supplier Manifest PDF here or click to browse',
        data=data,
        error=error,
        category_by_courier_json=category_by_courier_json,
        excel_columns_json=excel_columns_json,
        ui_config=ui_config,
        ui_config_json=ui_config_json,
    )


@app.route('/labels', methods=['GET', 'POST'])
def labels():
    data = None
    error = None
    category_by_courier_json = '{}'
    excel_columns_json = json.dumps(load_excel_columns())
    ui_config = load_ui_config()
    ui_config_json = json.dumps(ui_config)

    if request.method == 'POST':
        file = request.files.get('pdf')
        if not file or not file.filename:
            error = 'Please select a Sub Order Labels PDF file.'
        elif not file.filename.lower().endswith('.pdf'):
            error = 'Only PDF files are allowed.'
        else:
            safe_name = secure_filename(file.filename) or 'labels.pdf'
            filepath = os.path.join(app.config['UPLOAD_FOLDER'], safe_name)
            file.save(filepath)
            try:
                data = parse_labels(filepath)
                if not data or data.get('grand_total', 0) == 0:
                    error = 'No shipping labels could be parsed from this PDF. Please verify this is a Sub Order Labels PDF.'
                else:
                    category_by_courier_json, error = prepare_mapping_data(data)
            except Exception as e:
                traceback.print_exc()
                error = f'Failed to process Sub Order Labels: {str(e)}'
            finally:
                if os.path.exists(filepath):
                    try:
                        os.remove(filepath)
                    except Exception:
                        pass

    return render_template(
        'index.html',
        active_tab='labels',
        page_title='Sub Order Labels Manager',
        page_desc='Upload Sub Order Labels PDF → Multi-page courier & SKU summary (Fast: supports 1,000+ pages)',
        upload_placeholder='Drop your Sub Order Labels PDF here or click to browse',
        data=data,
        error=error,
        category_by_courier_json=category_by_courier_json,
        excel_columns_json=excel_columns_json,
        ui_config=ui_config,
        ui_config_json=ui_config_json,
    )


if __name__ == '__main__':
    app.run(debug=True, host='0.0.0.0', port=5000)
