from flask import Flask, abort, render_template, request, redirect, url_for, session
import os
import re
import secrets
import sqlite3
from pathlib import Path
from urllib.parse import urlsplit
from werkzeug.security import generate_password_hash, check_password_hash

app = Flask(__name__)
app.secret_key = os.environ.get('SECRET_KEY') or secrets.token_hex(32)
app.config['DATABASE'] = os.environ.get('DATABASE_PATH') or str(Path(__file__).resolve().with_name('database.db'))

def get_db_connection():
    conn = sqlite3.connect(app.config['DATABASE'])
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
        }
        existing_job_columns = {column['name'] for column in conn.execute('PRAGMA table_info(jobs)')}
        for column, definition in job_columns.items():
            if column not in existing_job_columns:
                conn.execute(f'ALTER TABLE jobs ADD COLUMN {column} {definition}')
        conn.execute('''
            CREATE TABLE IF NOT EXISTS saved_jobs (
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (user_id, job_id)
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


def get_profile_user(conn):
    user_id = session.get('user_id')
    if user_id is None:
        return None
    return conn.execute('SELECT * FROM users WHERE id = ?', (user_id,)).fetchone()


def safe_return_url(default):
    candidate = urlsplit(request.form.get('next', ''))
    if candidate.path.startswith('/') and not candidate.path.startswith('//') and '\\' not in candidate.path and not candidate.netloc and not candidate.scheme:
        return candidate.path + (f'?{candidate.query}' if candidate.query else '')
    return default

@app.route('/')
def index():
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
    clauses = []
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
    if session.get('user_id') is not None:
        saved_job_ids = {
            row['job_id'] for row in conn.execute(
                'SELECT job_id FROM saved_jobs WHERE user_id = ?', (session['user_id'],)
            ).fetchall()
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
                           selected_filters=selected_filters, active_filter_count=active_filter_count)


@app.route('/jobs/<int:job_id>')
def job_link(job_id):
    conn = get_db_connection()
    try:
        if conn.execute('SELECT 1 FROM jobs WHERE id = ?', (job_id,)).fetchone() is None:
            abort(404)
    finally:
        conn.close()
    return redirect(url_for('index', job=job_id))


@app.route('/profile')
def profile():
    if 'user_id' not in session:
        return redirect(url_for('login'))
    conn = get_db_connection()
    try:
        user = get_profile_user(conn)
        if user is None:
            session.clear()
            return redirect(url_for('login'))
        saved_jobs = conn.execute('''
            SELECT jobs.* FROM jobs
            JOIN saved_jobs ON saved_jobs.job_id = jobs.id
            WHERE saved_jobs.user_id = ?
            ORDER BY saved_jobs.created_at DESC, jobs.id DESC
        ''', (user['id'],)).fetchall()
    finally:
        conn.close()
    return render_template('profile.html', user=user, username=user['username'], saved_jobs=saved_jobs, editing=False)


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
                    salary_expectation = ?, experience = ?, availability = ?
                WHERE id = ?
            ''', (*profile_data.values(), user['id']))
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
        conn.execute('DELETE FROM saved_jobs WHERE user_id = ? AND job_id = ?', (user['id'], job_id))
        conn.commit()
    finally:
        conn.close()
    return redirect(safe_return_url(url_for('profile')))

@app.route('/register', methods=('GET', 'POST'))
def register():
    if request.method == 'POST':
        username = request.form.get('username', '').strip()
        raw_password = request.form.get('password', '')
        if not username or not raw_password.strip():
            return render_template('register.html', error='Username and password are required.'), 400
        password = generate_password_hash(raw_password)

        conn = get_db_connection()
        try:
            conn.execute('INSERT INTO users (username, password) VALUES (?, ?)', (username, password))
            conn.commit()
        except sqlite3.IntegrityError:
            conn.close()
            return render_template('register.html', error='Username is already taken.'), 400
        conn.close()
        return redirect(url_for('login'))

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
            return redirect(url_for('index'))
        return render_template('login.html', error='Invalid username or password.'), 400

    return render_template('login.html')

@app.route('/logout')
def logout():
    session.clear()
    return redirect(url_for('index'))

@app.route('/add', methods=('GET', 'POST'))
def add_job():
    if 'user_id' not in session:
        return redirect(url_for('login'))

    if request.method == 'POST':
        title = request.form.get('title', '').strip()
        company = request.form.get('company', '').strip()
        location = request.form.get('location', '').strip()
        job_type = request.form.get('job_type', '').strip()
        skills = request.form.get('skills', '').strip()
        logo_url = request.form.get('logo_url', '').strip()
        metadata = {field: request.form.get(field, '').strip() for field in ('workplace', 'schedule', 'experience')}
        if not all((title, company, location, job_type, skills)):
            return render_template('add_job.html', error='All job fields are required.'), 400
        if any(len(value) > limit for value, limit in ((title, 200), (company, 200), (location, 200),
                                                       (job_type, 100), (skills, 1000),
                                                       *((value, 100) for value in metadata.values()))):
            return render_template('add_job.html', error='Please shorten one or more job fields.'), 400
        salaries = []
        for field in ('salary_min', 'salary_max'):
            value = request.form.get(field, '').strip()
            if value and not re.fullmatch(r'[0-9]{1,9}', value):
                return render_template('add_job.html', error='Salary must be a non-negative whole number.'), 400
            salaries.append(int(value) if value else None)
        if salaries[0] is not None and salaries[1] is not None and salaries[0] > salaries[1]:
            return render_template('add_job.html', error='Minimum salary cannot exceed maximum salary.'), 400
        if logo_url:
            try:
                parsed = urlsplit(logo_url)
                valid_logo = (len(logo_url) <= 2048 and parsed.scheme in ('http', 'https')
                              and parsed.hostname and not parsed.username and not parsed.password
                              and parsed.port != 0 and not re.search(r'[\s\x00-\x1f\x7f\\]', logo_url))
            except ValueError:
                valid_logo = False
            if not valid_logo:
                return render_template('add_job.html', error='Please enter a valid HTTP or HTTPS logo URL.'), 400
        user_id = session['user_id']

        conn = get_db_connection()
        conn.execute('''INSERT INTO jobs (title, company, location, job_type, skills, user_id, logo_url,
                        workplace, schedule, experience, salary_min, salary_max, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)''',
                     (title, company, location, job_type, skills, user_id, logo_url, *metadata.values(), *salaries))
        conn.commit()
        conn.close()
        return redirect(url_for('index'))

    return render_template('add_job.html')

if __name__ == '__main__':
    app.run()