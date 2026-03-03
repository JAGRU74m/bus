from flask import Flask, render_template, request, jsonify, redirect, url_for, session, flash
from flask_sqlalchemy import SQLAlchemy
from werkzeug.security import generate_password_hash, check_password_hash
from functools import wraps
import os
import csv
import io
from datetime import timedelta

app = Flask(__name__)
app.config['SECRET_KEY'] = os.environ.get('SECRET_KEY', 'dev-secret-change-in-production')
app.config['SQLALCHEMY_DATABASE_URI'] = os.environ.get('DATABASE_URL', 'sqlite:///bustimetable.db')
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(minutes=30)
app.config['MAX_CONTENT_LENGTH'] = 5 * 1024 * 1024

db = SQLAlchemy(app)

# ===========================================================================
# MODELS
# ===========================================================================

class BusRoute(db.Model):
    __tablename__ = 'bus_routes'
    id             = db.Column(db.Integer, primary_key=True)
    from_location  = db.Column(db.String(100), nullable=False, index=True)
    to_location    = db.Column(db.String(100), nullable=False, index=True)
    bus_name       = db.Column(db.String(100), nullable=False)
    departure_time = db.Column(db.String(5), nullable=False)

    stops = db.relationship('RouteStop', backref='route',
                            cascade='all, delete-orphan',
                            order_by='RouteStop.stop_order', lazy='select')

    __table_args__ = (db.Index('idx_from_to', 'from_location', 'to_location'),)

    def to_dict(self):
        return {'id': self.id, 'from_location': self.from_location,
                'to_location': self.to_location, 'bus_name': self.bus_name,
                'departure_time': self.departure_time,
                'via': [s.stop_name for s in self.stops]}


class RouteStop(db.Model):
    __tablename__ = 'route_stops'
    id         = db.Column(db.Integer, primary_key=True)
    route_id   = db.Column(db.Integer, db.ForeignKey('bus_routes.id', ondelete='CASCADE'), nullable=False, index=True)
    stop_name  = db.Column(db.String(100), nullable=False)
    stop_order = db.Column(db.Integer, nullable=False, default=0)


class AdminUser(db.Model):
    __tablename__ = 'admin_users'
    id            = db.Column(db.Integer, primary_key=True)
    username      = db.Column(db.String(80), unique=True, nullable=False)
    password_hash = db.Column(db.String(200), nullable=False)

    def set_password(self, pw):
        self.password_hash = generate_password_hash(pw, method='pbkdf2:sha256')

    def check_password(self, pw):
        return check_password_hash(self.password_hash, pw)


class SiteSettings(db.Model):
    """Key-value store for all admin-configurable site settings."""
    __tablename__ = 'site_settings'
    key   = db.Column(db.String(80), primary_key=True)
    value = db.Column(db.Text, default='')


class SearchLog(db.Model):
    """Every search is logged here to power real Top-5 popular routes."""
    __tablename__ = 'search_log'
    id            = db.Column(db.Integer, primary_key=True)
    from_location = db.Column(db.String(100), nullable=False, index=True)
    to_location   = db.Column(db.String(100), nullable=False, index=True)
    searched_at   = db.Column(db.DateTime, server_default=db.func.now())


class UserMessage(db.Model):
    """Contact messages submitted by site visitors."""
    __tablename__ = 'user_messages'
    id       = db.Column(db.Integer, primary_key=True)
    name     = db.Column(db.String(120), nullable=False)
    email    = db.Column(db.String(120), nullable=False)
    bus_name = db.Column(db.String(100), nullable=True)
    message  = db.Column(db.Text, nullable=False)
    is_read  = db.Column(db.Boolean, default=False, nullable=False)
    sent_at  = db.Column(db.DateTime, server_default=db.func.now(), index=True)


# ===========================================================================
# SETTINGS HELPERS
# ===========================================================================

SETTING_DEFAULTS = {
    'site_name':       'BusTrail',
    'logo_url':        '',
    'primary_color':   '#c8973a',
    'accent_color':    '#1a6b6b',
    'hero_bg_color':   '#0f0e0a',
    'nav_bg_color':    '#0f0e0a',
    'body_bg_color':   '#f5f2ea',
    'card_bg_color':   '#ffffff',
    'text_color':      '#0f0e0a',
    'font_color':      '#f5f2ea',
    'hero_bg_image':   '',
    'footer_text':     'BusTrail — Find your next bus.',
    'contact_phone':   '',
    'contact_email':   '',
    'contact_address': '',
    'contact_show':    '1',
}


def get_settings():
    rows = SiteSettings.query.all()
    data = dict(SETTING_DEFAULTS)
    for row in rows:
        data[row.key] = row.value
    return data


def save_setting(key, value):
    row = SiteSettings.query.get(key)
    if row:
        row.value = value
    else:
        db.session.add(SiteSettings(key=key, value=value))


@app.context_processor
def inject_settings():
    try:
        unread_count = int(UserMessage.query.filter_by(is_read=False).count() or 0)
    except Exception:
        unread_count = 0
    return dict(site_settings=get_settings(), admin_unread_count=unread_count)


# ===========================================================================
# AUTH
# ===========================================================================

def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if 'admin_id' not in session:
            return redirect(url_for('admin_login'))
        return f(*args, **kwargs)
    return decorated


# ===========================================================================
# SUGGEST (with in-process cache)
# ===========================================================================

LOCATION_ALIASES = {
    'cal': 'Kolkata', 'calcutta': 'Kolkata', 'kol': 'Kolkata',
    'man': 'Manbazar', 'pur': 'Purulia', 'hwd': 'Howrah', 'how': 'Howrah',
    'dum': 'Dum Dum', 'bur': 'Burdwan', 'ban': 'Bankura', 'bis': 'Bishnupur',
    'med': 'Medinipur', 'kha': 'Kharagpur', 'bol': 'Bolpur',
    'san': 'Santiniketan', 'bar': 'Barasat',
}

_suggest_cache: dict = {}


def invalidate_suggest_cache():
    _suggest_cache.clear()


def get_suggestions(query):
    q = query.strip().lower()
    if len(q) < 2:
        return []
    if q in _suggest_cache:
        return _suggest_cache[q]

    all_locs = db.session.query(BusRoute.from_location).union(
        db.session.query(BusRoute.to_location)
    ).union(db.session.query(RouteStop.stop_name)).all()
    unique = list({row[0] for row in all_locs})

    results, seen = [], set()
    for alias, canonical in LOCATION_ALIASES.items():
        if alias.startswith(q) or q.startswith(alias):
            if canonical not in seen and canonical in unique:
                results.append(canonical); seen.add(canonical)
    for loc in sorted(unique):
        if loc.lower().startswith(q) and loc not in seen:
            results.append(loc); seen.add(loc)
    for loc in sorted(unique):
        if q in loc.lower() and loc not in seen:
            results.append(loc); seen.add(loc)

    out = results[:8]
    _suggest_cache[q] = out
    return out


# ===========================================================================
# USER-FACING ROUTES
# ===========================================================================

@app.route('/')
def home():
    # Real top-5 by search frequency
    popular = db.session.query(
        SearchLog.from_location, SearchLog.to_location,
        db.func.count(SearchLog.id).label('search_count')
    ).group_by(SearchLog.from_location, SearchLog.to_location)\
     .order_by(db.desc('search_count')).limit(5).all()

    # Fallback when log is empty
    if not popular:
        popular = db.session.query(
            BusRoute.from_location, BusRoute.to_location,
            db.func.count(BusRoute.id).label('search_count')
        ).group_by(BusRoute.from_location, BusRoute.to_location)\
         .order_by(db.desc('search_count')).limit(5).all()

    return render_template('index.html', popular_routes=popular)


@app.route('/search', methods=['POST'])
def search():
    from_loc = request.form.get('from_location', '').strip()
    to_loc   = request.form.get('to_location', '').strip()

    if not from_loc or not to_loc:
        flash('Please enter both departure and destination.', 'error')
        return redirect(url_for('home'))

    # Log search for popularity tracking
    try:
        db.session.add(SearchLog(from_location=from_loc.title(), to_location=to_loc.title()))
        db.session.commit()
    except Exception:
        db.session.rollback()

    # Use composite index for fast lookup
    results = BusRoute.query.filter(
        db.func.lower(BusRoute.from_location) == from_loc.lower(),
        db.func.lower(BusRoute.to_location)   == to_loc.lower()
    ).order_by(BusRoute.departure_time).all()

    suggestions = {}
    if not results:
        alt_from = BusRoute.query.filter(BusRoute.from_location.ilike(f'%{from_loc}%'))\
                       .with_entities(BusRoute.from_location).distinct().limit(3).all()
        alt_to   = BusRoute.query.filter(BusRoute.to_location.ilike(f'%{to_loc}%'))\
                       .with_entities(BusRoute.to_location).distinct().limit(3).all()
        suggestions = {'from': [r[0] for r in alt_from], 'to': [r[0] for r in alt_to]}

    return render_template('search_results.html', results=results,
                           from_loc=from_loc, to_loc=to_loc, suggestions=suggestions)


@app.route('/all-routes')
def all_routes():
    q = request.args.get('q', '').strip().lower()
    routes_q = db.session.query(
        BusRoute.from_location, BusRoute.to_location,
        db.func.count(BusRoute.id).label('count')
    ).group_by(BusRoute.from_location, BusRoute.to_location)

    if q:
        routes_q = routes_q.filter(db.or_(
            db.func.lower(BusRoute.from_location).contains(q),
            db.func.lower(BusRoute.to_location).contains(q)
        ))

    routes = routes_q.order_by(BusRoute.from_location, BusRoute.to_location).all()
    return render_template('all_routes.html', routes=routes, query=q)


@app.route('/route/<from_loc>/<to_loc>')
def route_detail(from_loc, to_loc):
    time_filter = request.args.get('time', 'all')
    all_buses = BusRoute.query.filter(
        db.func.lower(BusRoute.from_location) == from_loc.lower(),
        db.func.lower(BusRoute.to_location)   == to_loc.lower()
    ).order_by(BusRoute.departure_time).all()

    def hour(b):
        try: return int(b.departure_time.split(':')[0])
        except: return 0

    if   time_filter == 'morning':   buses = [b for b in all_buses if 5  <= hour(b) < 12]
    elif time_filter == 'afternoon': buses = [b for b in all_buses if 12 <= hour(b) < 17]
    elif time_filter == 'evening':   buses = [b for b in all_buses if 17 <= hour(b) < 21]
    elif time_filter == 'night':     buses = [b for b in all_buses if hour(b) >= 21 or hour(b) < 5]
    else:                            buses = all_buses

    stats = {}
    if all_buses:
        stats = {'first': all_buses[0].departure_time,
                 'last': all_buses[-1].departure_time, 'total': len(all_buses)}

    return render_template('route_detail.html', buses=buses, all_buses=all_buses,
                           from_loc=from_loc, to_loc=to_loc,
                           time_filter=time_filter, stats=stats)


@app.route('/contact', methods=['POST'])
def contact():
    name     = request.form.get('name', '').strip()
    email    = request.form.get('email', '').strip()
    bus_name = request.form.get('bus_name', '').strip()
    message  = request.form.get('message', '').strip()

    if not name or not email or not message:
        flash('Please fill in all required fields.', 'error')
        return redirect(url_for('home') + '#contact')

    db.session.add(UserMessage(name=name, email=email,
                               bus_name=bus_name or None, message=message))
    db.session.commit()
    flash('Your message has been sent! We\'ll get back to you soon.', 'success')
    return redirect(url_for('home') + '#contact')


# ===========================================================================
# API
# ===========================================================================

@app.route('/api/locations')
def api_locations():
    locs = db.session.query(BusRoute.from_location).union(
        db.session.query(BusRoute.to_location)
    ).union(db.session.query(RouteStop.stop_name)).all()
    return jsonify(sorted({r[0] for r in locs}))


@app.route('/api/suggest-locations')
def api_suggest():
    return jsonify(get_suggestions(request.args.get('q', '')))


# ===========================================================================
# ADMIN — AUTH
# ===========================================================================

@app.route('/admin/login', methods=['GET', 'POST'])
def admin_login():
    if 'admin_id' in session:
        return redirect(url_for('admin_dashboard'))
    error = None
    if request.method == 'POST':
        user = AdminUser.query.filter_by(username=request.form.get('username', '').strip()).first()
        if user and user.check_password(request.form.get('password', '')):
            session.permanent = True
            session['admin_id'] = user.id
            session['admin_username'] = user.username
            return redirect(url_for('admin_dashboard'))
        error = 'Invalid username or password.'
    return render_template('admin/login.html', error=error)


@app.route('/admin/logout')
def admin_logout():
    session.clear()
    return redirect(url_for('admin_login'))


# ===========================================================================
# ADMIN — DASHBOARD
# ===========================================================================

@app.route('/admin/dashboard')
@login_required
def admin_dashboard():
    total_routes   = int(BusRoute.query.count() or 0)
    unique_locs    = int(db.session.query(db.func.count(db.distinct(BusRoute.from_location))).scalar() or 0)
    total_searches = int(SearchLog.query.count() or 0)
    # unread_msgs is available via context_processor as admin_unread_count
    return render_template('admin/dashboard.html', total_routes=total_routes,
                           unique_locs=unique_locs, total_searches=total_searches)


# ===========================================================================
# ADMIN — ROUTES CRUD
# ===========================================================================

@app.route('/admin/add-route', methods=['GET', 'POST'])
@login_required
def admin_add_route():
    if request.method == 'POST':
        route = BusRoute(
            from_location= request.form['from_location'].strip().title(),
            to_location=   request.form['to_location'].strip().title(),
            bus_name=      request.form['bus_name'].strip(),
            departure_time=request.form['departure_time'].strip(),
        )
        db.session.add(route); db.session.flush()
        via_raw = request.form.get('via_stops', '').strip()
        if via_raw:
            for order, name in enumerate(via_raw.split(',')):
                name = name.strip().title()
                if name:
                    db.session.add(RouteStop(route_id=route.id, stop_name=name, stop_order=order))
        db.session.commit()
        invalidate_suggest_cache()
        flash('Route added successfully.', 'success')
        return redirect(url_for('admin_dashboard'))
    return render_template('admin/add_route.html')


@app.route('/admin/edit-route/<int:id>', methods=['GET', 'POST'])
@login_required
def admin_edit_route(id):
    route = BusRoute.query.get_or_404(id)
    if request.method == 'POST':
        route.from_location  = request.form['from_location'].strip().title()
        route.to_location    = request.form['to_location'].strip().title()
        route.bus_name       = request.form['bus_name'].strip()
        route.departure_time = request.form['departure_time'].strip()
        RouteStop.query.filter_by(route_id=route.id).delete()
        via_raw = request.form.get('via_stops', '').strip()
        if via_raw:
            for order, name in enumerate(via_raw.split(',')):
                name = name.strip().title()
                if name:
                    db.session.add(RouteStop(route_id=route.id, stop_name=name, stop_order=order))
        db.session.commit()
        invalidate_suggest_cache()
        flash('Route updated.', 'success')
        return redirect(url_for('admin_routes'))
    return render_template('admin/edit_route.html', route=route)


@app.route('/admin/delete-route/<int:id>')
@login_required
def admin_delete_route(id):
    route = BusRoute.query.get_or_404(id)
    db.session.delete(route); db.session.commit()
    invalidate_suggest_cache()
    flash('Route deleted.', 'success')
    return redirect(url_for('admin_routes'))


@app.route('/admin/routes')
@login_required
def admin_routes():
    page  = request.args.get('page', 1, type=int)
    q     = request.args.get('q', '').strip()
    query = BusRoute.query
    if q:
        query = query.filter(db.or_(
            BusRoute.from_location.ilike(f'%{q}%'),
            BusRoute.to_location.ilike(f'%{q}%'),
            BusRoute.bus_name.ilike(f'%{q}%'),
        ))
    routes = query.order_by(BusRoute.from_location).paginate(page=page, per_page=25)
    return render_template('admin/routes.html', routes=routes, q=q)


@app.route('/admin/upload-csv', methods=['GET', 'POST'])
@login_required
def admin_upload_csv():
    results = None
    if request.method == 'POST':
        if 'csv_file' not in request.files:
            flash('No file selected.', 'error'); return redirect(request.url)
        f = request.files['csv_file']
        if f.filename == '' or not f.filename.endswith('.csv'):
            flash('Please upload a valid .csv file.', 'error'); return redirect(request.url)
        stream  = io.StringIO(f.stream.read().decode('utf-8'))
        reader  = csv.DictReader(stream)
        required = {'from_location', 'to_location', 'bus_name', 'departure_time'}
        if not required.issubset(set(reader.fieldnames or [])):
            flash(f'CSV must have columns: {", ".join(required)}', 'error'); return redirect(request.url)
        added, errors = 0, []
        for i, row in enumerate(reader, start=2):
            try:
                route = BusRoute(
                    from_location= row['from_location'].strip().title(),
                    to_location=   row['to_location'].strip().title(),
                    bus_name=      row['bus_name'].strip(),
                    departure_time=row['departure_time'].strip(),
                )
                db.session.add(route); db.session.flush()
                via_raw = row.get('via', '').strip()
                if via_raw:
                    for order, stop in enumerate(via_raw.split(';')):
                        stop = stop.strip().title()
                        if stop:
                            db.session.add(RouteStop(route_id=route.id, stop_name=stop, stop_order=order))
                added += 1
            except Exception as e:
                errors.append(f'Row {i}: {e}')
        db.session.commit()
        invalidate_suggest_cache()
        results = {'added': added, 'errors': errors}
    return render_template('admin/upload_csv.html', results=results)


# ===========================================================================
# ADMIN — MESSAGES INBOX
# ===========================================================================

@app.route('/admin/messages')
@login_required
def admin_messages():
    page    = request.args.get('page', 1, type=int)
    filter_ = request.args.get('filter', 'all')
    query   = UserMessage.query
    if filter_ == 'unread': query = query.filter_by(is_read=False)
    elif filter_ == 'read': query = query.filter_by(is_read=True)
    messages = query.order_by(UserMessage.sent_at.desc()).paginate(page=page, per_page=20)
    unread   = UserMessage.query.filter_by(is_read=False).count()
    return render_template('admin/messages.html', messages=messages, msg_filter=filter_, unread=int(unread or 0))


@app.route('/admin/messages/<int:id>/read')
@login_required
def admin_mark_read(id):
    msg = UserMessage.query.get_or_404(id)
    msg.is_read = True; db.session.commit()
    return redirect(url_for('admin_messages'))


@app.route('/admin/messages/<int:id>/delete')
@login_required
def admin_delete_message(id):
    msg = UserMessage.query.get_or_404(id)
    db.session.delete(msg); db.session.commit()
    flash('Message deleted.', 'success')
    return redirect(url_for('admin_messages'))


# ===========================================================================
# SERVE UPLOADED FILES
# ===========================================================================

import mimetypes
from pathlib import Path

UPLOAD_FOLDER = os.path.join(os.path.dirname(__file__), 'uploads')
os.makedirs(UPLOAD_FOLDER, exist_ok=True)

@app.route('/uploads/<path:filename>')
def uploaded_file(filename):
    from flask import send_from_directory
    return send_from_directory(UPLOAD_FOLDER, filename)


# ===========================================================================
# ADMIN — SITE SETTINGS
# ===========================================================================

ALLOWED_IMAGE_EXTS = {'.jpg', '.jpeg', '.png', '.gif', '.webp', '.svg'}


@app.route('/admin/settings', methods=['GET', 'POST'])
@login_required
def admin_settings():
    if request.method == 'POST':
        # Save all text settings
        for key in SETTING_DEFAULTS:
            if key == 'hero_bg_image':
                continue  # handled separately below
            val = request.form.get(key, '').strip()
            # checkbox -> value is only present when checked
            if key == 'contact_show':
                val = '1' if request.form.get('contact_show') else '0'
            save_setting(key, val)

        # Handle hero background image upload
        img_file = request.files.get('hero_bg_image_file')
        if img_file and img_file.filename:
            ext = Path(img_file.filename).suffix.lower()
            if ext in ALLOWED_IMAGE_EXTS:
                safe_name = f'hero_bg{ext}'
                img_file.save(os.path.join(UPLOAD_FOLDER, safe_name))
                save_setting('hero_bg_image', safe_name)
            else:
                flash('Invalid image format. Use JPG, PNG, GIF, WEBP or SVG.', 'error')

        # Allow clearing the hero image
        if request.form.get('clear_hero_image'):
            save_setting('hero_bg_image', '')

        db.session.commit()
        flash('Settings saved successfully.', 'success')
        return redirect(url_for('admin_settings'))
    return render_template('admin/settings.html', settings=get_settings())


# ===========================================================================
# DB INIT
# ===========================================================================

def init_db():
    with app.app_context():
        db.create_all()
        if not AdminUser.query.filter_by(username='admin').first():
            admin = AdminUser(username='admin')
            admin.set_password('admin123')
            db.session.add(admin); db.session.commit()
            print('Default admin created: admin / admin123')

import os

if __name__ == '__main__':
    init_db()
    port = int(os.environ.get("PORT", 10000))
    app.run(host='0.0.0.0', port=port)
