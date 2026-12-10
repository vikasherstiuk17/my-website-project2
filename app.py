from flask import Flask, abort, flash, jsonify, render_template, request, redirect, send_file, url_for, session
from io import BytesIO
import os
import re
import secrets
import sqlite3
from statistics import median
from pathlib import Path
from xml.sax.saxutils import escape
from urllib.parse import urlsplit
from werkzeug.security import generate_password_hash, check_password_hash
from flask_wtf.csrf import CSRFProtect
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, HRFlowable
from translations import UKRAINIAN

app = Flask(__name__)
app_environment = os.environ.get('APP_ENV', 'development').strip().lower()
configured_secret_key = os.environ.get('SECRET_KEY')
if app_environment == 'production' and not configured_secret_key:
    raise RuntimeError('SECRET_KEY must be configured when APP_ENV=production.')
configured_database_path = os.environ.get('DATABASE_PATH')
if app_environment == 'production' and not configured_database_path:
    raise RuntimeError('DATABASE_PATH must be configured when APP_ENV=production.')
if app_environment == 'production' and not Path(configured_database_path).expanduser().is_absolute():
    raise RuntimeError('DATABASE_PATH must be absolute when APP_ENV=production.')
app.config.update(
    SECRET_KEY=configured_secret_key or secrets.token_hex(32),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE='Lax',
    SESSION_COOKIE_SECURE=app_environment == 'production',
)
app.config['DATABASE'] = configured_database_path or str(Path(__file__).resolve().with_name('database.db'))
csrf = CSRFProtect(app)


def translate(text):
    if session.get('language', 'en') == 'uk':
        return UKRAINIAN.get(text, text)
    return text


app.jinja_env.globals['_'] = translate


@app.context_processor
def inject_language():
    return {'language': session.get('language', 'en')}


def get_db_connection():
    database_path = Path(app.config['DATABASE']).expanduser()
    database_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(database_path))
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA foreign_keys = ON')
    return conn

# Инициализация базы данных (создаем таблицу пользователей, если ее нет)
def init_db():
    conn = get_db_connection()
    try:
        conn.execute('BEGIN IMMEDIATE')
        conn.execute('''
                 CREATE TABLE IF NOT EXISTS users (
                                                      id INTEGER PRIMARY KEY AUTOINCREMENT,
                                                      username TEXT UNIQUE NOT NULL,
                                                      password TEXT NOT NULL
                 )
                 ''')
        profile_columns = {
            'full_name': "TEXT NOT NULL DEFAULT ''",
            'headline': "TEXT NOT NULL DEFAULT ''",
            'location': "TEXT NOT NULL DEFAULT ''",
            'bio': "TEXT NOT NULL DEFAULT ''",
            'skills': "TEXT NOT NULL DEFAULT ''",
            'salary_expectation': "TEXT NOT NULL DEFAULT ''",
            'experience': "TEXT NOT NULL DEFAULT ''",
            'availability': "TEXT NOT NULL DEFAULT ''",
            'role': "TEXT NOT NULL DEFAULT 'candidate'",
            'company_name': "TEXT NOT NULL DEFAULT ''",
            'employer_enabled': 'INTEGER NOT NULL DEFAULT 0',
            'anonymous': 'INTEGER NOT NULL DEFAULT 0',
        }
        existing_user_columns = {column['name'] for column in conn.execute('PRAGMA table_info(users)').fetchall()}
        for column, definition in profile_columns.items():
            if column not in existing_user_columns:
                conn.execute(f'ALTER TABLE users ADD COLUMN {column} {definition}')
        conn.execute('''
                 CREATE TABLE IF NOT EXISTS jobs (
                                                     id INTEGER PRIMARY KEY AUTOINCREMENT,
                                                     title TEXT NOT NULL,
                                                     company TEXT NOT NULL,
                                                     location TEXT NOT NULL,
                                                     job_type TEXT NOT NULL,
                                                     skills TEXT NOT NULL,
                                                     user_id INTEGER NOT NULL REFERENCES users(id)
                 )
                 ''')
        columns = conn.execute('PRAGMA table_info(jobs)').fetchall()
        owner = next((column for column in columns if column['name'] == 'user_id'), None)
        foreign_keys = conn.execute('PRAGMA foreign_key_list(jobs)').fetchall()
        has_owner_fk = any(fk['from'] == 'user_id' and fk['table'] == 'users' and fk['to'] == 'id' for fk in foreign_keys)
        if not owner or not owner['notnull'] or not has_owner_fk:
            expected = ['id', 'title', 'company', 'location', 'job_type', 'skills', 'user_id']
            if [column['name'] for column in columns] != expected:
                raise RuntimeError('Unsupported jobs schema; migrate it manually without losing data.')
            schema = conn.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'jobs'").fetchone()['sql']
            normalized = re.sub(r'\s+', ' ', schema.strip()).lower()
            if not re.fullmatch(r'create table (?:if not exists )?jobs\s*\(\s*id integer primary key autoincrement\s*,\s*title text not null\s*,\s*company text not null\s*,\s*location text not null\s*,\s*job_type text not null\s*,\s*skills text not null\s*,\s*user_id integer\s*\)', normalized):
                raise RuntimeError('Unsupported jobs schema; migrate it manually without losing data.')
            if conn.execute('SELECT 1 FROM jobs LEFT JOIN users ON jobs.user_id = users.id WHERE users.id IS NULL LIMIT 1').fetchone():
                raise RuntimeError('Cannot migrate jobs: orphan or unowned jobs must be assigned to existing users first.')
            objects = conn.execute("SELECT sql FROM sqlite_master WHERE tbl_name = 'jobs' AND type IN ('index', 'trigger') AND sql IS NOT NULL").fetchall()
            sequence = conn.execute("SELECT seq FROM sqlite_sequence WHERE name = 'jobs'").fetchone()
            conn.execute('''CREATE TABLE jobs_migrated (
                id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, company TEXT NOT NULL,
                location TEXT NOT NULL, job_type TEXT NOT NULL, skills TEXT NOT NULL,
                user_id INTEGER NOT NULL REFERENCES users(id))''')
            conn.execute('INSERT INTO jobs_migrated SELECT id, title, company, location, job_type, skills, user_id FROM jobs')
            conn.execute('DROP TABLE jobs')
            conn.execute('ALTER TABLE jobs_migrated RENAME TO jobs')
            if sequence:
                conn.execute("INSERT INTO sqlite_sequence (name, seq) SELECT 'jobs', ? WHERE NOT EXISTS (SELECT 1 FROM sqlite_sequence WHERE name = 'jobs')", (sequence['seq'],))
                conn.execute("UPDATE sqlite_sequence SET seq = MAX(seq, ?) WHERE name = 'jobs'", (sequence['seq'],))
            for obj in objects:
                conn.execute(obj['sql'])
        if 'logo_url' not in {column['name'] for column in conn.execute('PRAGMA table_info(jobs)')}:
            conn.execute("ALTER TABLE jobs ADD COLUMN logo_url TEXT NOT NULL DEFAULT ''")
        job_columns = {
            'workplace': "TEXT NOT NULL DEFAULT ''",
            'schedule': "TEXT NOT NULL DEFAULT ''",
            'experience': "TEXT NOT NULL DEFAULT ''",
            'salary_min': 'INTEGER',
            'salary_max': 'INTEGER',
            'created_at': 'TEXT',
            'description': "TEXT NOT NULL DEFAULT ''",
            'expires_at': 'TEXT',
            'is_archived': 'INTEGER NOT NULL DEFAULT 0',
        }
        existing_job_columns = {column['name'] for column in conn.execute('PRAGMA table_info(jobs)')}
        for column, definition in job_columns.items():
            if column not in existing_job_columns:
                conn.execute(f'ALTER TABLE jobs ADD COLUMN {column} {definition}')
        conn.execute("""
            UPDATE jobs
            SET expires_at = datetime(COALESCE(created_at, CURRENT_TIMESTAMP), '+30 days')
            WHERE expires_at IS NULL
        """)
        conn.execute("""
            UPDATE users
            SET role = 'employer',
                company_name = COALESCE(
                    NULLIF(company_name, ''),
                    (SELECT company FROM jobs WHERE jobs.user_id = users.id ORDER BY jobs.id LIMIT 1),
                    username
                )
            WHERE id IN (SELECT DISTINCT user_id FROM jobs)
        """)
        conn.execute("""
            UPDATE users SET employer_enabled = 1
            WHERE role = 'employer' OR id IN (SELECT DISTINCT user_id FROM jobs)
        """)
        conn.execute('''
            CREATE TABLE IF NOT EXISTS saved_jobs (
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (user_id, job_id)
            )
        ''')
        conn.execute('''
            CREATE TABLE IF NOT EXISTS job_applications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
                cover_letter TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'Submitted'
                    CHECK (status IN ('Submitted', 'Reviewing', 'Interview', 'Rejected', 'Accepted')),
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                status_updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                first_response_at TEXT,
                UNIQUE (user_id, job_id)
            )
        ''')
        application_columns = {
            'status_updated_at': 'TEXT',
            'first_response_at': 'TEXT',
        }
        existing_application_columns = {
            column['name'] for column in conn.execute('PRAGMA table_info(job_applications)')
        }
        for column, definition in application_columns.items():
            if column not in existing_application_columns:
                conn.execute(f'ALTER TABLE job_applications ADD COLUMN {column} {definition}')
        conn.execute('''
            UPDATE job_applications SET status_updated_at = created_at
            WHERE status_updated_at IS NULL
        ''')
        conn.execute('''
            CREATE TABLE IF NOT EXISTS chat_conversations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                application_id INTEGER NOT NULL UNIQUE
                    REFERENCES job_applications(id) ON DELETE CASCADE,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                candidate_last_read_at TEXT,
                employer_last_read_at TEXT,
                candidate_last_read_message_id INTEGER NOT NULL DEFAULT 0,
                employer_last_read_message_id INTEGER NOT NULL DEFAULT 0
            )
        ''')
        conn.execute('''
            CREATE TABLE IF NOT EXISTS chat_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                conversation_id INTEGER NOT NULL
                    REFERENCES chat_conversations(id) ON DELETE CASCADE,
                sender_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                body TEXT NOT NULL CHECK (length(trim(body)) BETWEEN 1 AND 4000),
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        existing_conversation_columns = {
            column['name'] for column in conn.execute('PRAGMA table_info(chat_conversations)')
        }
        for column in ('candidate_last_read_message_id', 'employer_last_read_message_id'):
            if column not in existing_conversation_columns:
                conn.execute(
                    f'ALTER TABLE chat_conversations ADD COLUMN {column} INTEGER NOT NULL DEFAULT 0'
                )
        conn.execute('''
            CREATE INDEX IF NOT EXISTS chat_messages_conversation_idx
            ON chat_messages (conversation_id, id)
        ''')
        conn.execute('''
            INSERT OR IGNORE INTO chat_conversations (application_id)
            SELECT id FROM job_applications
        ''')
        conn.execute('''
            CREATE TABLE IF NOT EXISTS job_alerts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                query TEXT NOT NULL DEFAULT '',
                location TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE (user_id, query, location)
            )
        ''')
        if conn.execute('PRAGMA foreign_key_check').fetchone():
            raise RuntimeError('Database contains foreign key violations; resolve them before starting.')
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

init_db()


@app.route('/healthz')
def health_check():
    try:
        conn = get_db_connection()
        try:
            conn.execute('SELECT 1')
        finally:
            conn.close()
    except sqlite3.Error:
        return jsonify(status='unavailable'), 503
    return jsonify(status='ok')


def archive_expired_jobs(conn):
    result = conn.execute("""
        UPDATE jobs SET is_archived = 1
        WHERE is_archived = 0 AND expires_at IS NOT NULL
          AND datetime(expires_at) <= datetime('now')
    """)
    if result.rowcount:
        conn.commit()


def get_profile_user(conn):
    user_id = session.get('user_id')
    if user_id is None:
        return None
    user = conn.execute('SELECT * FROM users WHERE id = ?', (user_id,)).fetchone()
    if user is None:
        return None
    session['employer_enabled'] = bool(user['employer_enabled'])
    return dict(user, role=session.get('role', user['role']))


def require_role(user, role):
    has_role = role == 'candidate' or (role == 'employer' and user['employer_enabled'])
    if session.get('role') != role or not has_role:
        abort(403)


def skill_match(job_skills, candidate_skills):
    def normalized(skills):
        return {
            re.sub(r'\s+', ' ', skill.strip()).casefold(): skill.strip()
            for skill in re.split(r'[,;\n]', skills or '') if skill.strip()
        }

    required = normalized(job_skills)
    candidate = normalized(candidate_skills)
    matched = [label for key, label in required.items() if key in candidate]
    return {
        'percentage': round(len(matched) * 100 / len(required)) if required else 0,
        'matched': matched,
        'required_count': len(required),
    }


def safe_return_url(default):
    candidate = urlsplit(request.form.get('next', ''))
    if candidate.path.startswith('/') and not candidate.path.startswith('//') and '\\' not in candidate.path and not candidate.netloc and not candidate.scheme:
        return candidate.path + (f'?{candidate.query}' if candidate.query else '')
    return default


@app.route('/language', methods=('POST',))
def set_language():
    language = request.form.get('language', '')
    if language not in ('en', 'uk'):
        abort(400, 'Unsupported language.')
    session['language'] = language
    return redirect(safe_return_url(url_for('index')))


@app.route('/')
def index():
    conn = get_db_connection()
    try:
        archive_expired_jobs(conn)
    finally:
        conn.close()
    query = request.args.get('q', '')
    filters = {name: request.args.get(name, '').strip() for name in ('location', 'schedule', 'date')}
    selected_filters = {}
    for field in ('skill', 'workplace', 'experience'):
        values = list(dict.fromkeys(value.strip() for value in request.args.getlist(field) if value.strip()))
        if len(values) > 25 or any(len(value) > 100 for value in values):
            abort(400, f'Invalid {field} filter.')
        selected_filters[field] = values
    salary_filters = {}
    for field in ('min_salary', 'max_salary'):
        value = request.args.get(field, '').strip()
        if value and not re.fullmatch(r'[0-9]{1,9}', value):
            abort(400, f'Invalid {field.replace("_", " ")} filter.')
        salary_filters[field] = int(value) if value else None
    if (salary_filters['min_salary'] is not None and salary_filters['max_salary'] is not None
            and salary_filters['min_salary'] > salary_filters['max_salary']):
        abort(400, 'Minimum salary cannot exceed maximum salary.')
    disclosed_values = request.args.getlist('salary_disclosed')
    if len(disclosed_values) > 1 or (disclosed_values and disclosed_values[0] != '1'):
        abort(400, 'Invalid disclosed salary filter.')
    disclosed_salary = bool(disclosed_values)
    clauses = ['is_archived = 0']
    params = []
    if query:
        clauses.append('(title LIKE ? OR skills LIKE ? OR company LIKE ?)')
        params.extend([f'%{query}%'] * 3)
    if filters['location']:
        clauses.append("location LIKE ? ESCAPE '\\'")
        location = filters['location'].replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
        params.append(f'%{location}%')
    for field in ('workplace', 'experience'):
        if selected_filters[field]:
            clauses.append('(' + ' OR '.join(f'{field} = ? COLLATE NOCASE' for _ in selected_filters[field]) + ')')
            params.extend(selected_filters[field])
    if selected_filters['skill']:
        clauses.append('(' + ' OR '.join("(',' || replace(lower(skills), ' ', '') || ',') LIKE ? ESCAPE '\\'"
                                         for _ in selected_filters['skill']) + ')')
        for skill in selected_filters['skill']:
            normalized = skill.lower().replace(' ', '')
            escaped = normalized.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
            params.append(f'%,{escaped},%')
    if filters['schedule']:
        clauses.append('schedule = ? COLLATE NOCASE')
        params.append(filters['schedule'])
    dates = {'24h': '-1 day', '7d': '-7 days', '30d': '-30 days'}
    if filters['date']:
        if filters['date'] not in dates:
            abort(400, 'Invalid date filter.')
        clauses.append("datetime(created_at) >= datetime('now', ?)")
        params.append(dates[filters['date']])
    if salary_filters['min_salary'] is not None:
        clauses.append('COALESCE(salary_max, salary_min) >= ?')
        params.append(salary_filters['min_salary'])
    if salary_filters['max_salary'] is not None:
        clauses.append('COALESCE(salary_min, salary_max) <= ?')
        params.append(salary_filters['max_salary'])
    if disclosed_salary:
        clauses.append('(salary_min IS NOT NULL OR salary_max IS NOT NULL)')
    conn = get_db_connection()
    jobs = conn.execute('SELECT * FROM jobs' + (' WHERE ' + ' AND '.join(clauses) if clauses else ''), params).fetchall()
    saved_job_ids = set()
    applied_status_by_job = {}
    applied_conversation_by_job = {}
    if session.get('user_id') is not None and session.get('role') == 'candidate':
        saved_job_ids = {
            row['job_id'] for row in conn.execute(
                'SELECT job_id FROM saved_jobs WHERE user_id = ?', (session['user_id'],)
            ).fetchall()
        }
        applications = conn.execute(
            '''SELECT job_applications.job_id, job_applications.status,
                      chat_conversations.id AS conversation_id
               FROM job_applications
               JOIN chat_conversations ON chat_conversations.application_id = job_applications.id
               WHERE job_applications.user_id = ?''',
            (session['user_id'],)
        ).fetchall()
        applied_status_by_job = {
            row['job_id']: row['status'] for row in applications
        }
        applied_conversation_by_job = {
            row['job_id']: row['conversation_id'] for row in applications
        }
    conn.close()
    active_filter_count = sum((
        salary_filters['min_salary'] is not None or salary_filters['max_salary'] is not None,
        bool(selected_filters['skill']), bool(selected_filters['experience']), bool(selected_filters['workplace']),
        bool(filters['location']), bool(filters['schedule']), bool(filters['date']), disclosed_salary,
    ))
    is_catalog = bool(query or active_filter_count or request.args.get('view') == 'all' or 'job' in request.args)
    template = 'catalog.html' if is_catalog else 'index.html'
    return render_template(template, jobs=jobs, query=query, saved_job_ids=saved_job_ids,
                           applied_status_by_job=applied_status_by_job,
                           applied_conversation_by_job=applied_conversation_by_job,
                           salary_filters=salary_filters,
                           selected_filters=selected_filters, active_filter_count=active_filter_count)


@app.route('/jobs/<int:job_id>')
def job_link(job_id):
    conn = get_db_connection()
    try:
        archive_expired_jobs(conn)
        job = conn.execute('''
            SELECT jobs.*, users.username AS employer_username
            FROM jobs JOIN users ON users.id = jobs.user_id
            WHERE jobs.id = ?
        ''', (job_id,)).fetchone()
        if job is None:
            abort(404)
        user_id = session.get('user_id')
        is_owner = user_id == job['user_id']
        can_apply = session.get('role') == 'candidate'
        saved = bool(can_apply and conn.execute(
            'SELECT 1 FROM saved_jobs WHERE user_id = ? AND job_id = ?', (user_id, job_id)
        ).fetchone())
        application = None
        if can_apply:
            application = conn.execute(
                '''SELECT job_applications.status, chat_conversations.id AS conversation_id
                   FROM job_applications
                   JOIN chat_conversations ON chat_conversations.application_id = job_applications.id
                   WHERE job_applications.user_id = ? AND job_applications.job_id = ?''',
                (user_id, job_id)
            ).fetchone()
    finally:
        conn.close()
    return render_template('job_detail.html', job=job, is_owner=is_owner, can_apply=can_apply, saved=saved,
                           application=application)


@app.route('/profile')
def profile():
    if 'user_id' not in session:
        return redirect(url_for('login'))
    conn = get_db_connection()
    try:
        archive_expired_jobs(conn)
        user = get_profile_user(conn)
        if user is None:
            session.clear()
            return redirect(url_for('login'))
        require_role(user, 'candidate')
        saved_jobs = conn.execute('''
            SELECT jobs.* FROM jobs
            JOIN saved_jobs ON saved_jobs.job_id = jobs.id
            WHERE saved_jobs.user_id = ?
            ORDER BY saved_jobs.created_at DESC, jobs.id DESC
        ''', (user['id'],)).fetchall()
        applications = conn.execute('''
            SELECT job_applications.*, jobs.title, jobs.company, jobs.location, jobs.job_type,
                   chat_conversations.id AS conversation_id
            FROM job_applications JOIN jobs ON jobs.id = job_applications.job_id
            JOIN chat_conversations ON chat_conversations.application_id = job_applications.id
            WHERE job_applications.user_id = ?
            ORDER BY job_applications.created_at DESC, job_applications.id DESC
        ''', (user['id'],)).fetchall()
        alerts = conn.execute(
            'SELECT * FROM job_alerts WHERE user_id = ? ORDER BY created_at DESC, id DESC', (user['id'],)
        ).fetchall()
        alert_matches = {}
        for alert in alerts:
            clauses = []
            params = []
            if alert['query']:
                clauses.append('(title LIKE ? OR skills LIKE ? OR company LIKE ?)')
                params.extend([f"%{alert['query']}%"] * 3)
            if alert['location']:
                clauses.append('location LIKE ?')
                params.append(f"%{alert['location']}%")
            clauses.insert(0, 'is_archived = 0')
            alert_matches[alert['id']] = conn.execute(
                'SELECT id, title, company, location FROM jobs WHERE ' + ' AND '.join(clauses) +
                ' ORDER BY created_at DESC, id DESC LIMIT 5',
                params,
            ).fetchall()
    finally:
        conn.close()
    return render_template('profile.html', user=user, username=user['username'], saved_jobs=saved_jobs,
                           applications=applications, alerts=alerts, alert_matches=alert_matches, editing=False)


def get_conversation_member(conn, conversation_id, user):
    conversation = conn.execute('''
        SELECT chat_conversations.id, job_applications.user_id AS candidate_id,
               job_applications.status,
               jobs.user_id AS employer_id, users.username AS candidate_username,
               users.full_name AS candidate_name, users.anonymous,
               employers.company_name, jobs.title, jobs.company, jobs.location,
               job_applications.job_id
        FROM chat_conversations
        JOIN job_applications ON job_applications.id = chat_conversations.application_id
        JOIN jobs ON jobs.id = job_applications.job_id
        JOIN users ON users.id = job_applications.user_id
        JOIN users AS employers ON employers.id = jobs.user_id
        WHERE chat_conversations.id = ?
    ''', (conversation_id,)).fetchone()
    if conversation is None:
        abort(404)
    if user['role'] == 'candidate':
        is_member = user['id'] == conversation['candidate_id']
        read_column = 'candidate_last_read_message_id'
    elif user['role'] == 'employer':
        is_member = user['id'] == conversation['employer_id']
        read_column = 'employer_last_read_message_id'
    else:
        abort(403)
    if not is_member:
        abort(404)
    conn.execute(f'''
        UPDATE chat_conversations
        SET {read_column} = COALESCE(
            (SELECT MAX(id) FROM chat_messages WHERE conversation_id = ?), 0
        )
        WHERE id = ?
    ''', (conversation_id, conversation_id))
    conn.commit()
    return conversation


@app.route('/messages')
def messages():
    if 'user_id' not in session:
        return redirect(url_for('login'))
    conn = get_db_connection()
    try:
        user = get_profile_user(conn)
        if user is None:
            session.clear()
            return redirect(url_for('login'))
        if user['role'] not in ('candidate', 'employer'):
            abort(403)
        role_clause = 'job_applications.user_id = ?' if user['role'] == 'candidate' else 'jobs.user_id = ?'
        conversations = conn.execute(f'''
            SELECT chat_conversations.id, jobs.title, jobs.company, jobs.location,
                   job_applications.status, job_applications.created_at,
                   candidates.username AS candidate_username, candidates.full_name AS candidate_name,
                   candidates.anonymous, employers.company_name,
                   (SELECT body FROM chat_messages
                    WHERE chat_messages.conversation_id = chat_conversations.id
                    ORDER BY chat_messages.id DESC LIMIT 1) AS last_message,
                   (SELECT COUNT(*) FROM chat_messages
                    WHERE chat_messages.conversation_id = chat_conversations.id
                      AND chat_messages.sender_id != ?
                      AND chat_messages.id > COALESCE(
                          chat_conversations.{ 'candidate_last_read_message_id' if user['role'] == 'candidate' else 'employer_last_read_message_id' },
                          0
                      )) AS unread_count
            FROM chat_conversations
            JOIN job_applications ON job_applications.id = chat_conversations.application_id
            JOIN jobs ON jobs.id = job_applications.job_id
            JOIN users AS candidates ON candidates.id = job_applications.user_id
            JOIN users AS employers ON employers.id = jobs.user_id
            WHERE {role_clause}
            ORDER BY chat_conversations.id DESC
        ''', (user['id'], user['id'])).fetchall()
    finally:
        conn.close()
    return render_template('messages.html', user=user, conversations=conversations)


@app.route('/messages/<int:conversation_id>', methods=('GET', 'POST'))
def conversation(conversation_id):
    if 'user_id' not in session:
        return redirect(url_for('login'))
    conn = get_db_connection()
    try:
        user = get_profile_user(conn)
        if user is None:
            session.clear()
            return redirect(url_for('login'))
        details = get_conversation_member(conn, conversation_id, user)
        if request.method == 'POST':
            body = request.form.get('body', '').strip()
            if not body or len(body) > 4000:
                abort(400, 'Messages must contain between 1 and 4,000 characters.')
            conn.execute(
                'INSERT INTO chat_messages (conversation_id, sender_id, body) VALUES (?, ?, ?)',
                (conversation_id, user['id'], body),
            )
            conn.commit()
            return redirect(url_for('conversation', conversation_id=conversation_id))
        messages = conn.execute('''
            SELECT id, sender_id, body, created_at FROM chat_messages
            WHERE conversation_id = ? ORDER BY id DESC LIMIT 100
        ''', (conversation_id,)).fetchall()
        messages = list(reversed(messages))
    finally:
        conn.close()
    return render_template(
        'conversation.html', user=user, details=details, messages=messages,
        conversation_id=conversation_id,
    )


@app.route('/messages/<int:conversation_id>/updates')
def conversation_updates(conversation_id):
    if 'user_id' not in session:
        return jsonify(error='Authentication required.'), 401
    after_value = request.args.get('after', '0')
    if not re.fullmatch(r'[0-9]{1,12}', after_value):
        abort(400, 'Invalid message cursor.')
    conn = get_db_connection()
    try:
        user = get_profile_user(conn)
        if user is None:
            session.clear()
            return jsonify(error='Authentication required.'), 401
        details = get_conversation_member(conn, conversation_id, user)
        rows = conn.execute('''
            SELECT id, sender_id, body, created_at FROM chat_messages
            WHERE conversation_id = ? AND id > ? ORDER BY id LIMIT 100
        ''', (conversation_id, int(after_value))).fetchall()
    finally:
        conn.close()
    sender_label = (
        'Anonymous candidate' if user['role'] == 'employer' and details['anonymous']
        else (details['candidate_name'] or details['candidate_username'])
        if user['role'] == 'employer'
        else (details['company_name'] or 'Employer')
    )
    return jsonify(messages=[{
        'id': row['id'],
        'body': row['body'],
        'created_at': row['created_at'],
        'is_mine': row['sender_id'] == user['id'],
        'sender': 'You' if row['sender_id'] == user['id'] else sender_label,
    } for row in rows])


@app.route('/profile/resume.pdf')
def export_resume():
    if 'user_id' not in session:
        return redirect(url_for('login'))
    conn = get_db_connection()
    try:
        user = get_profile_user(conn)
        if user is None:
            session.clear()
            return redirect(url_for('login'))
        require_role(user, 'candidate')
    finally:
        conn.close()

    font_candidates = [
        Path(os.environ.get('NOVAWORK_PDF_FONT', '')) if os.environ.get('NOVAWORK_PDF_FONT') else None,
        Path('C:/Windows/Fonts/arial.ttf'),
        Path('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf'),
        Path('/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf'),
    ]
    font_path = next((path for path in font_candidates if path and path.is_file()), None)
    if font_path is None:
        raise RuntimeError('A Unicode TrueType font is required for resume PDF export.')
    if 'NovaWorkResume' not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont('NovaWorkResume', str(font_path)))

    output = BytesIO()
    document = SimpleDocTemplate(
        output, pagesize=A4, rightMargin=48, leftMargin=48, topMargin=48, bottomMargin=48
    )
    styles = getSampleStyleSheet()
    styles.add(ParagraphStyle(
        name='ResumeTitle', parent=styles['Title'], fontName='NovaWorkResume',
        fontSize=24, leading=29, textColor=colors.HexColor('#27144b'), alignment=0,
    ))
    styles.add(ParagraphStyle(
        name='ResumeHeading', parent=styles['Heading2'], fontName='NovaWorkResume',
        fontSize=13, leading=18, textColor=colors.HexColor('#6037a5'), spaceBefore=16,
    ))
    styles.add(ParagraphStyle(
        name='ResumeBody', parent=styles['BodyText'], fontName='NovaWorkResume',
        fontSize=10, leading=15,
    ))
    title = user['full_name'] or user['username']
    story = [
        Paragraph(escape(title), styles['ResumeTitle']),
        Spacer(1, 8),
    ]
    for value in (user['headline'], user['location'], user['experience'], user['availability']):
        if value:
            story.append(Paragraph(escape(value), styles['ResumeBody']))
    story.append(HRFlowable(width='100%', thickness=1, color=colors.HexColor('#ded5ef'), spaceBefore=12))
    for heading, value in (
        ('About', user['bio']),
        ('Skills', user['skills']),
        ('Salary expectation', user['salary_expectation']),
    ):
        if value:
            story.append(Paragraph(escape(heading), styles['ResumeHeading']))
            story.append(Paragraph(escape(value).replace('\n', '<br/>'), styles['ResumeBody']))
    document.build(story)
    output.seek(0)
    return send_file(output, mimetype='application/pdf', as_attachment=True, download_name='resume.pdf')


@app.route('/profile/edit', methods=('GET', 'POST'))
def edit_profile():
    if 'user_id' not in session:
        return redirect(url_for('login'))
    conn = get_db_connection()
    try:
        user = get_profile_user(conn)
        if user is None:
            session.clear()
            return redirect(url_for('login'))
        require_role(user, 'candidate')
        if request.method == 'POST':
            fields = ('full_name', 'headline', 'location', 'bio', 'skills', 'salary_expectation', 'experience', 'availability')
            profile_data = {field: request.form.get(field, '').strip() for field in fields}
            limits = {'full_name': 120, 'headline': 160, 'location': 160, 'bio': 2000, 'skills': 500,
                      'salary_expectation': 80, 'experience': 120, 'availability': 80}
            if any(len(profile_data[field]) > limit for field, limit in limits.items()):
                return render_template('profile.html', user=profile_data, username=user['username'], saved_jobs=[], editing=True,
                                       error='Please shorten one or more profile fields.'), 400
            conn.execute('''
                UPDATE users SET full_name = ?, headline = ?, location = ?, bio = ?, skills = ?,
                    salary_expectation = ?, experience = ?, availability = ?, anonymous = ?
                WHERE id = ?
            ''', (*profile_data.values(), 1 if request.form.get('anonymous') == '1' else 0, user['id']))
            conn.commit()
            return redirect(url_for('profile'))
    finally:
        conn.close()
    return render_template('profile.html', user=user, username=user['username'], saved_jobs=[], editing=True)


@app.route('/jobs/<int:job_id>/save', methods=('POST',))
def save_job(job_id):
    if 'user_id' not in session:
        return redirect(url_for('login'))
    conn = get_db_connection()
    try:
        user = get_profile_user(conn)
        if user is None:
            session.clear()
            return redirect(url_for('login'))
        require_role(user, 'candidate')
        if conn.execute('SELECT 1 FROM jobs WHERE id = ?', (job_id,)).fetchone() is None:
            abort(404)
        conn.execute('INSERT OR IGNORE INTO saved_jobs (user_id, job_id) VALUES (?, ?)', (user['id'], job_id))
        conn.commit()
    finally:
        conn.close()
    return redirect(safe_return_url(url_for('profile')))


@app.route('/jobs/<int:job_id>/unsave', methods=('POST',))
def unsave_job(job_id):
    if 'user_id' not in session:
        return redirect(url_for('login'))
    conn = get_db_connection()
    try:
        user = get_profile_user(conn)
        if user is None:
            session.clear()
            return redirect(url_for('login'))
        require_role(user, 'candidate')
        conn.execute('DELETE FROM saved_jobs WHERE user_id = ? AND job_id = ?', (user['id'], job_id))
        conn.commit()
    finally:
        conn.close()
    return redirect(safe_return_url(url_for('profile')))


@app.route('/jobs/<int:job_id>/apply', methods=('POST',))
def apply_job(job_id):
    if 'user_id' not in session:
        return redirect(url_for('login'))
    cover_letter = request.form.get('cover_letter', '').strip()
    if len(cover_letter) > 5000:
        flash('Please keep your cover letter under 5,000 characters.', 'error')
        return redirect(url_for('job_link', job_id=job_id))
    conn = get_db_connection()
    try:
        archive_expired_jobs(conn)
        user = get_profile_user(conn)
        if user is None:
            session.clear()
            return redirect(url_for('login'))
        require_role(user, 'candidate')
        job = conn.execute(
            'SELECT user_id, is_archived FROM jobs WHERE id = ?', (job_id,)
        ).fetchone()
        if job is None:
            abort(404)
        if job['user_id'] == user['id']:
            flash('You cannot apply to your own job listing.', 'error')
        elif job['is_archived']:
            flash('This job listing is no longer accepting applications.', 'error')
        else:
            try:
                result = conn.execute(
                    'INSERT INTO job_applications (user_id, job_id, cover_letter, status_updated_at) '
                    'VALUES (?, ?, ?, CURRENT_TIMESTAMP)',
                    (user['id'], job_id, cover_letter),
                )
                conn.execute(
                    'INSERT INTO chat_conversations (application_id) VALUES (?)', (result.lastrowid,)
                )
                conn.commit()
                flash('Your application has been sent.')
            except sqlite3.IntegrityError:
                flash('You have already applied to this job.', 'error')
    finally:
        conn.close()
    return redirect(url_for('job_link', job_id=job_id))


@app.route('/employer/jobs')
def employer_jobs():
    if 'user_id' not in session:
        return redirect(url_for('login'))
    conn = get_db_connection()
    try:
        archive_expired_jobs(conn)
        user = get_profile_user(conn)
        if user is None:
            session.clear()
            return redirect(url_for('login'))
        require_role(user, 'employer')
        jobs = conn.execute('''
            SELECT jobs.*, COUNT(job_applications.id) AS application_count
            FROM jobs LEFT JOIN job_applications ON job_applications.job_id = jobs.id
            WHERE jobs.user_id = ?
            GROUP BY jobs.id
            ORDER BY jobs.created_at DESC, jobs.id DESC
        ''', (user['id'],)).fetchall()
        applications = conn.execute('''
            SELECT job_applications.*, jobs.title AS job_title, users.username,
                   users.full_name, users.headline, users.location AS candidate_location,
                   users.skills, users.anonymous, chat_conversations.id AS conversation_id,
                   jobs.skills AS job_skills
            FROM job_applications
            JOIN jobs ON jobs.id = job_applications.job_id
            JOIN users ON users.id = job_applications.user_id
            JOIN chat_conversations ON chat_conversations.application_id = job_applications.id
            WHERE jobs.user_id = ?
            ORDER BY job_applications.created_at DESC, job_applications.id DESC
        ''', (user['id'],)).fetchall()
        applications = [{
            **dict(application),
            'skill_match': skill_match(application['job_skills'], application['skills']),
        } for application in applications]
    finally:
        conn.close()
    return render_template(
        'employer_jobs.html', username=user['username'], jobs=jobs, applications=applications,
        application_statuses=('Submitted', 'Reviewing', 'Interview', 'Accepted', 'Rejected'),
    )


@app.route('/applications/<int:application_id>/status', methods=('POST',))
def update_application_status(application_id):
    if 'user_id' not in session:
        return redirect(url_for('login'))
    status = request.form.get('status', '')
    if status not in ('Submitted', 'Reviewing', 'Interview', 'Rejected', 'Accepted'):
        abort(400, 'Invalid application status.')
    conn = get_db_connection()
    try:
        user = get_profile_user(conn)
        if user is None:
            session.clear()
            return redirect(url_for('login'))
        require_role(user, 'employer')
        application = conn.execute('''
            SELECT job_applications.id, job_applications.status FROM job_applications
            JOIN jobs ON jobs.id = job_applications.job_id
            WHERE job_applications.id = ? AND jobs.user_id = ?
        ''', (application_id, user['id'])).fetchone()
        if application is None:
            abort(404)
        if application['status'] != status:
            conn.execute('''
                UPDATE job_applications
                SET status = ?, status_updated_at = CURRENT_TIMESTAMP,
                    first_response_at = CASE
                        WHEN status = 'Submitted' AND ? != 'Submitted'
                        THEN CURRENT_TIMESTAMP ELSE first_response_at
                    END
                WHERE id = ?
            ''', (status, status, application_id))
            conn.commit()
    finally:
        conn.close()
    flash('Application status updated.')
    return redirect(url_for('employer_jobs') + f'#application-{application_id}')


@app.route('/applications/statuses')
def application_statuses():
    if 'user_id' not in session:
        return jsonify(error='Authentication required.'), 401
    conn = get_db_connection()
    try:
        user = get_profile_user(conn)
        if user is None:
            session.clear()
            return jsonify(error='Authentication required.'), 401
        if user['role'] != 'candidate':
            return jsonify(error='Candidate account required.'), 403
        applications = conn.execute('''
            SELECT id, status, status_updated_at
            FROM job_applications
            WHERE user_id = ?
            ORDER BY created_at DESC, id DESC
        ''', (user['id'],)).fetchall()
    finally:
        conn.close()
    return jsonify(applications=[{
        'id': application['id'],
        'status': translate(application['status']),
        'updated': application['status_updated_at'][:10],
    } for application in applications])


@app.route('/alerts', methods=('POST',))
def create_job_alert():
    if 'user_id' not in session:
        return redirect(url_for('login'))
    query = request.form.get('q', '').strip()
    location = request.form.get('location', '').strip()
    if len(query) > 200 or len(location) > 200 or not (query or location):
        flash('Add a job title, skill, company, or location to create an alert.', 'error')
        return redirect(url_for('index', view='all'))
    conn = get_db_connection()
    try:
        user = get_profile_user(conn)
        if user is None:
            session.clear()
            return redirect(url_for('login'))
        require_role(user, 'candidate')
        conn.execute(
            'INSERT OR IGNORE INTO job_alerts (user_id, query, location) VALUES (?, ?, ?)',
            (user['id'], query, location),
        )
        conn.commit()
    finally:
        conn.close()
    flash('Search alert saved. Matching jobs will appear in your profile.')
    return redirect(url_for('profile'))


@app.route('/alerts/<int:alert_id>/delete', methods=('POST',))
def delete_job_alert(alert_id):
    if 'user_id' not in session:
        return redirect(url_for('login'))
    conn = get_db_connection()
    try:
        user = get_profile_user(conn)
        if user is None:
            session.clear()
            return redirect(url_for('login'))
        require_role(user, 'candidate')
        conn.execute('DELETE FROM job_alerts WHERE id = ? AND user_id = ?', (alert_id, user['id']))
        conn.commit()
    finally:
        conn.close()
    return redirect(url_for('profile'))


@app.route('/companies')
def companies():
    conn = get_db_connection()
    try:
        archive_expired_jobs(conn)
        companies = conn.execute('''
            SELECT company, COUNT(*) AS job_count, MAX(logo_url) AS logo_url
            FROM jobs
            WHERE is_archived = 0
            GROUP BY company COLLATE NOCASE
            ORDER BY company COLLATE NOCASE
        ''').fetchall()
    finally:
        conn.close()
    return render_template('companies.html', companies=companies)


@app.route('/companies/<path:company>')
def company_detail(company):
    conn = get_db_connection()
    try:
        archive_expired_jobs(conn)
        jobs = conn.execute(
            'SELECT * FROM jobs WHERE company = ? COLLATE NOCASE AND is_archived = 0 '
            'ORDER BY created_at DESC, id DESC',
            (company,),
        ).fetchall()
        response_delays = conn.execute('''
            SELECT MAX(0, (julianday(job_applications.first_response_at) -
                           julianday(job_applications.created_at)) * 24) AS hours
            FROM job_applications
            JOIN jobs ON jobs.id = job_applications.job_id
            WHERE jobs.company = ? COLLATE NOCASE
              AND job_applications.first_response_at IS NOT NULL
            ORDER BY job_applications.id
        ''', (company,)).fetchall()
    finally:
        conn.close()
    if not jobs:
        abort(404)
    response_time_days = None
    response_time_under_day = False
    if len(response_delays) >= 3:
        median_hours = median(row['hours'] for row in response_delays)
        if median_hours < 24:
            response_time_under_day = True
        else:
            response_time_days = max(1, round(median_hours / 24))
    return render_template(
        'company_detail.html', company=jobs[0]['company'], jobs=jobs,
        response_time_days=response_time_days, response_time_under_day=response_time_under_day,
    )


@app.route('/salaries')
def salaries():
    conn = get_db_connection()
    try:
        archive_expired_jobs(conn)
        salary_data = conn.execute('''
            SELECT title, COUNT(*) AS job_count,
                   CAST(ROUND(AVG(CASE
                       WHEN salary_min IS NOT NULL AND salary_max IS NOT NULL
                           THEN (salary_min + salary_max) / 2.0
                       ELSE COALESCE(salary_min, salary_max)
                   END)) AS INTEGER) AS average_salary,
                   MIN(COALESCE(salary_min, salary_max)) AS lowest_salary,
                   MAX(COALESCE(salary_max, salary_min)) AS highest_salary
            FROM jobs
            WHERE is_archived = 0 AND (salary_min IS NOT NULL OR salary_max IS NOT NULL)
            GROUP BY title COLLATE NOCASE
            ORDER BY job_count DESC, title COLLATE NOCASE
        ''').fetchall()
    finally:
        conn.close()
    return render_template('salaries.html', salary_data=salary_data)


@app.route('/register', methods=('GET', 'POST'))
def register():
    if request.method == 'POST':
        username = request.form.get('username', '').strip()
        raw_password = request.form.get('password', '')
        role = request.form.get('role', 'candidate')
        company_name = request.form.get('company_name', '').strip()
        if not username or not raw_password.strip():
            return render_template('register.html', error='Username and password are required.'), 400
        if role not in ('candidate', 'employer'):
            return render_template('register.html', error='Choose a valid account type.'), 400
        if len(username) > 120 or len(company_name) > 200:
            return render_template('register.html', error='Please shorten one or more account fields.'), 400
        if role == 'employer' and not company_name:
            return render_template('register.html', error='Company name is required for employer accounts.'), 400
        password = generate_password_hash(raw_password)

        conn = get_db_connection()
        try:
            result = conn.execute(
                'INSERT INTO users (username, password, role, company_name, employer_enabled) '
                'VALUES (?, ?, ?, ?, ?)',
                (username, password, role, company_name, role == 'employer'),
            )
            conn.commit()
        except sqlite3.IntegrityError:
            conn.close()
            return render_template('register.html', error='Username is already taken.'), 400
        conn.close()
        language = session.get('language')
        session.clear()
        if language in ('en', 'uk'):
            session['language'] = language
        session['user_id'] = result.lastrowid
        session['username'] = username
        session['role'] = role
        session['employer_enabled'] = role == 'employer'
        return redirect(url_for('employer_jobs' if role == 'employer' else 'index'))

    return render_template('register.html')

@app.route('/login', methods=('GET', 'POST'))
def login():
    if request.method == 'POST':
        username = request.form.get('username', '').strip()
        password = request.form.get('password', '')
        if not username or not password.strip():
            return render_template('login.html', error='Username and password are required.'), 400

        conn = get_db_connection()
        user = conn.execute('SELECT * FROM users WHERE username = ?', (username,)).fetchone()
        conn.close()

        if user and check_password_hash(user['password'], password):
            session['user_id'] = user['id']
            session['username'] = user['username']
            session['role'] = user['role']
            session['employer_enabled'] = bool(user['employer_enabled'])
            return redirect(url_for('employer_jobs' if user['role'] == 'employer' else 'index'))
        return render_template('login.html', error='Invalid username or password.'), 400

    return render_template('login.html')


@app.route('/account/mode', methods=('POST',))
def switch_account_mode():
    if 'user_id' not in session:
        return redirect(url_for('login'))
    role = request.form.get('role', '')
    if role not in ('candidate', 'employer'):
        abort(400, 'Choose a valid account mode.')

    conn = get_db_connection()
    try:
        user = get_profile_user(conn)
        if user is None:
            session.clear()
            return redirect(url_for('login'))
        if role == 'employer' and not user['employer_enabled']:
            abort(403)
        conn.execute('UPDATE users SET role = ? WHERE id = ?', (role, user['id']))
        conn.commit()
        session['role'] = role
        session['employer_enabled'] = bool(user['employer_enabled'])
    finally:
        conn.close()
    flash('Switched to job seeker mode.' if role == 'candidate' else 'Switched to employer mode.')
    return redirect(safe_return_url(url_for('employer_jobs' if role == 'employer' else 'index')))


@app.route('/employer/setup', methods=('GET', 'POST'))
def employer_setup():
    if 'user_id' not in session:
        return redirect(url_for('login'))

    conn = get_db_connection()
    try:
        user = get_profile_user(conn)
        if user is None:
            session.clear()
            return redirect(url_for('login'))
        if request.method == 'POST':
            company_name = request.form.get('company_name', '').strip()
            if not company_name or len(company_name) > 200:
                return render_template(
                    'employer_setup.html', company_name=company_name,
                    error='Enter a company name no longer than 200 characters.',
                ), 400
            conn.execute(
                "UPDATE users SET company_name = ?, employer_enabled = 1, role = 'employer' WHERE id = ?",
                (company_name, user['id']),
            )
            conn.commit()
            session['role'] = 'employer'
            session['employer_enabled'] = True
            flash('Employer profile is ready.')
            return redirect(url_for('employer_jobs'))
        company_name = user['company_name']
    finally:
        conn.close()
    return render_template('employer_setup.html', company_name=company_name, error=None)


@app.route('/logout')
def logout():
    session.clear()
    return redirect(url_for('index'))

@app.route('/add', methods=('GET', 'POST'))
def add_job():
    return handle_job_form()


@app.route('/jobs/<int:job_id>/edit', methods=('GET', 'POST'))
def edit_job(job_id):
    return handle_job_form(job_id)


def handle_job_form(job_id=None):
    if 'user_id' not in session:
        return redirect(url_for('login'))
    conn = get_db_connection()
    try:
        user = get_profile_user(conn)
        if user is None:
            session.clear()
            return redirect(url_for('login'))
        require_role(user, 'employer')
        job = None
        if job_id is not None:
            job = conn.execute('SELECT * FROM jobs WHERE id = ? AND user_id = ?', (job_id, user['id'])).fetchone()
            if job is None:
                abort(404)
        if request.method == 'POST':
            fields = ('title', 'company', 'location', 'skills', 'description', 'logo_url')
            values = {field: request.form.get(field, '').strip() for field in fields}
            metadata = {field: request.form.get(field, '').strip() for field in ('workplace', 'schedule', 'experience')}
            values['job_type'] = metadata['schedule']
            if not all(values[field] for field in ('title', 'company', 'location', 'job_type', 'skills')):
                return render_template('add_job.html', error='All job fields are required.', job=values,
                                       editing=job_id is not None), 400
            if metadata['schedule'] not in ('Full-time', 'Part-time', 'Contract', 'Internship'):
                return render_template('add_job.html', error='Choose a valid employment type.', job=values,
                                       editing=job_id is not None), 400
            limits = {'title': 200, 'company': 200, 'location': 200, 'job_type': 100, 'skills': 1000,
                      'description': 10000, 'logo_url': 2048}
            if any(len(value) > limits[field] for field, value in values.items()) or any(
                    len(value) > 100 for value in metadata.values()):
                return render_template('add_job.html', error='Please shorten one or more job fields.', job=values,
                                       editing=job_id is not None), 400
            salaries = []
            for field in ('salary_min', 'salary_max'):
                value = request.form.get(field, '').strip()
                if not value:
                    return render_template('add_job.html', error='Salary range is required.', job=values,
                                           editing=job_id is not None), 400
                if value and not re.fullmatch(r'[0-9]{1,9}', value):
                    return render_template('add_job.html', error='Salary must be a non-negative whole number.',
                                           job=values, editing=job_id is not None), 400
                salary = int(value)
                if salary < 1:
                    return render_template('add_job.html', error='Salary must be a positive whole number.',
                                           job=values, editing=job_id is not None), 400
                salaries.append(salary)
            if salaries[0] is not None and salaries[1] is not None and salaries[0] > salaries[1]:
                return render_template('add_job.html', error='Minimum salary cannot exceed maximum salary.',
                                       job=values, editing=job_id is not None), 400
            if values['logo_url']:
                try:
                    parsed = urlsplit(values['logo_url'])
                    valid_logo = (parsed.scheme in ('http', 'https') and parsed.hostname
                                  and not parsed.username and not parsed.password and parsed.port != 0
                                  and not re.search(r'[\s\x00-\x1f\x7f\\]', values['logo_url']))
                except ValueError:
                    valid_logo = False
                if not valid_logo:
                    return render_template('add_job.html', error='Please enter a valid HTTP or HTTPS logo URL.',
                                           job=values, editing=job_id is not None), 400
            if job_id is None:
                conn.execute('''
                    INSERT INTO jobs (title, company, location, job_type, skills, user_id, logo_url,
                        workplace, schedule, experience, salary_min, salary_max, created_at, description, expires_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP, ?, datetime('now', '+30 days'))
                ''', (values['title'], values['company'], values['location'], values['job_type'], values['skills'],
                      user['id'], values['logo_url'], *metadata.values(), *salaries, values['description']))
            else:
                conn.execute('''
                    UPDATE jobs SET title = ?, company = ?, location = ?, job_type = ?, skills = ?, logo_url = ?,
                        workplace = ?, schedule = ?, experience = ?, salary_min = ?, salary_max = ?, description = ?
                    WHERE id = ? AND user_id = ?
                ''', (values['title'], values['company'], values['location'], values['job_type'], values['skills'],
                      values['logo_url'], *metadata.values(), *salaries, values['description'], job_id, user['id']))
            conn.commit()
            flash('Job listing saved.')
            return redirect(url_for('employer_jobs'))
    finally:
        conn.close()
    return render_template('add_job.html', job=job, editing=job_id is not None)


@app.route('/jobs/<int:job_id>/delete', methods=('POST',))
def delete_job(job_id):
    if 'user_id' not in session:
        return redirect(url_for('login'))
    conn = get_db_connection()
    try:
        user = get_profile_user(conn)
        if user is None:
            session.clear()
            return redirect(url_for('login'))
        require_role(user, 'employer')
        result = conn.execute('DELETE FROM jobs WHERE id = ? AND user_id = ?', (job_id, user['id']))
        if result.rowcount == 0:
            abort(404)
        conn.commit()
    finally:
        conn.close()
    flash('Job listing deleted.')
    return redirect(url_for('employer_jobs'))


@app.route('/jobs/<int:job_id>/archive', methods=('POST',))
def archive_job(job_id):
    if 'user_id' not in session:
        return redirect(url_for('login'))
    conn = get_db_connection()
    try:
        user = get_profile_user(conn)
        if user is None:
            session.clear()
            return redirect(url_for('login'))
        require_role(user, 'employer')
        result = conn.execute(
            'UPDATE jobs SET is_archived = 1 WHERE id = ? AND user_id = ?', (job_id, user['id'])
        )
        if result.rowcount == 0:
            abort(404)
        conn.commit()
    finally:
        conn.close()
    flash('Job listing archived.')
    return redirect(url_for('employer_jobs'))


@app.route('/jobs/<int:job_id>/renew', methods=('POST',))
def renew_job(job_id):
    if 'user_id' not in session:
        return redirect(url_for('login'))
    conn = get_db_connection()
    try:
        user = get_profile_user(conn)
        if user is None:
            session.clear()
            return redirect(url_for('login'))
        require_role(user, 'employer')
        result = conn.execute("""
            UPDATE jobs
            SET is_archived = 0, expires_at = datetime('now', '+30 days')
            WHERE id = ? AND user_id = ?
        """, (job_id, user['id']))
        if result.rowcount == 0:
            abort(404)
        conn.commit()
    finally:
        conn.close()
    flash('Job listing renewed for 30 days.')
    return redirect(url_for('employer_jobs'))

if __name__ == '__main__':
    app.run()