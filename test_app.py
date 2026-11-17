import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from unittest.mock import patch

from flask import request, template_rendered
import app as backend


class FormValidationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(dir='.')
        database = os.path.join(self.directory.name, 'test.db')

        def connect():
            conn = sqlite3.connect(database)
            conn.row_factory = sqlite3.Row
            return conn

        self.connection_patch = patch.object(backend, 'get_db_connection', connect)
        self.connection_patch.start()
        backend.init_db()
        backend.app.config['TESTING'] = True
        self.client = backend.app.test_client()

    def tearDown(self):
        self.connection_patch.stop()
        self.directory.cleanup()

    def rendered_post(self, url, data):
        captured = []

        def record(sender, template, context, **extra):
            captured.append((template.name, context, request.form.to_dict()))

        with template_rendered.connected_to(record, backend.app):
            response = self.client.post(url, data=data)
        return response, captured[0]

    def test_registration_validation_and_duplicate(self):
        response, (template, context, form) = self.rendered_post('/register', {'username': 'Alice'})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(template, 'register.html')
        self.assertTrue(context['error'])
        self.assertEqual(form['username'], 'Alice')
        self.assertEqual(self.client.post('/register', data={'username': 'Alice', 'password': 'pw'}).status_code, 302)
        response, (_, context, form) = self.rendered_post('/register', {'username': 'Alice', 'password': 'pw'})
        self.assertEqual(response.status_code, 400)
        self.assertTrue(context['error'])
        self.assertEqual(form['username'], 'Alice')

    def test_login_failure_preserves_form(self):
        response, (template, context, form) = self.rendered_post('/login', {'username': 'Alice', 'password': 'wrong'})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(template, 'login.html')
        self.assertTrue(context['error'])
        self.assertEqual(form['username'], 'Alice')

    def test_job_validation_preserves_form(self):
        with self.client.session_transaction() as session:
            session['user_id'] = 1
        response, (template, context, form) = self.rendered_post('/add', {'title': 'Developer', 'company': ' '})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(template, 'add_job.html')
        self.assertTrue(context['error'])
        self.assertEqual(form['title'], 'Developer')

    def test_job_logo_url_validation_and_persistence(self):
        self.client.post('/register', data={'username': 'Alice', 'password': 'secret'})
        self.client.post('/login', data={'username': 'Alice', 'password': 'secret'})
        self.assertIn(b'name="logo_url"', self.client.get('/add').data)
        data = {'title': 'Developer', 'company': 'Orbit', 'location': 'Remote',
                'job_type': 'Full-time', 'skills': 'Python'}
        for invalid in ('javascript:alert(1)', '//example.com/logo.png', 'https://', 'https://example.com/\nlogo'):
            with self.subTest(invalid=invalid):
                response = self.client.post('/add', data={**data, 'logo_url': invalid})
                self.assertEqual(response.status_code, 400)
        self.assertEqual(self.client.post('/add', data={**data, 'logo_url': ' https://example.com/logo.png '}).status_code, 302)
        self.assertEqual(self.client.post('/add', data=data).status_code, 302)
        with closing(backend.get_db_connection()) as conn:
            rows = conn.execute('SELECT logo_url FROM jobs ORDER BY id').fetchall()
            self.assertEqual([row['logo_url'] for row in rows], ['https://example.com/logo.png', ''])
        captured = []
        def record(sender, template, context, **extra):
            captured.append(context)
        with template_rendered.connected_to(record, backend.app):
            self.client.get('/?view=all')
        self.assertEqual(captured[0]['jobs'][0]['logo_url'], 'https://example.com/logo.png')

    def test_index_context(self):
        captured = []

        def record(sender, template, context, **extra):
            captured.append(context)

        with template_rendered.connected_to(record, backend.app):
            response = self.client.get('/?q=python')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(captured[0]['query'], 'python')
        self.assertEqual(captured[0]['jobs'], [])

    def test_metadata_filters_validation_and_share_link(self):
        self.client.post('/register', data={'username': 'Alice', 'password': 'secret'})
        self.client.post('/login', data={'username': 'Alice', 'password': 'secret'})
        data = {'title': 'Engineer', 'company': 'Orbit', 'location': 'New York',
                'job_type': 'Full-time', 'skills': 'Python', 'workplace': 'Remote',
                'schedule': 'Full-time', 'experience': 'Senior', 'salary_min': '50000', 'salary_max': '80000'}
        for field, value in (('salary_min', '-1'), ('salary_max', '1.5'), ('salary_min', '90000'), ('workplace', 'x' * 101)):
            with self.subTest(field=field, value=value):
                self.assertEqual(self.client.post('/add', data={**data, field: value}).status_code, 400)
        self.assertEqual(self.client.post('/add', data=data).status_code, 302)
        self.assertEqual(self.client.post('/add', data={**data, 'title': 'Other', 'workplace': 'Hybrid'}).status_code, 302)
        with closing(backend.get_db_connection()) as conn, conn:
            conn.execute("UPDATE jobs SET created_at = datetime('now', '-40 days') WHERE title = 'Other'")
            row = conn.execute('SELECT * FROM jobs WHERE title = ?', ('Engineer',)).fetchone()
            self.assertEqual((row['workplace'], row['salary_min'], row['salary_max']), ('Remote', 50000, 80000))
            self.assertIsNotNone(row['created_at'])
        captured = []
        def record(sender, template, context, **extra):
            captured.append((template.name, context))
        with template_rendered.connected_to(record, backend.app):
            response = self.client.get('/', query_string={'q': 'Python', 'location': 'york', 'workplace': 'remote',
                                       'schedule': 'Full-time', 'experience': 'Senior', 'date': '7d', 'min_salary': '75000', 'job': '1'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(captured[0][0], 'catalog.html')
        self.assertEqual([job['title'] for job in captured[0][1]['jobs']], ['Engineer'])
        for query in ({'location': '%'}, {'workplace': 'On-site'}, {'date': '24h', 'min_salary': '80001'}):
            with template_rendered.connected_to(record, backend.app):
                self.client.get('/', query_string=query)
            self.assertEqual(captured[-1][1]['jobs'], [])
        for query in ({'date': 'invalid'}, {'min_salary': '-1'}, {'min_salary': '9999999999'}):
            self.assertEqual(self.client.get('/', query_string=query).status_code, 400)
        self.assertEqual(self.client.get('/jobs/1').location, '/?job=1')
        self.assertIn(b'Engineer', self.client.get('/jobs/1', follow_redirects=True).data)
        self.assertEqual(self.client.get('/jobs/999').status_code, 404)

    def test_catalog_multi_select_salary_range_and_preserved_query_params(self):
        self.client.post('/register', data={'username': 'Alice', 'password': 'secret'})
        self.client.post('/login', data={'username': 'Alice', 'password': 'secret'})
        base = {'company': 'Orbit', 'location': 'Kyiv', 'job_type': 'Full-time', 'schedule': 'Full-time'}
        self.assertEqual(self.client.post('/add', data={**base, 'title': 'Python Engineer', 'skills': 'Python, Flask',
                                                        'workplace': 'Remote', 'experience': 'Senior',
                                                        'salary_min': '5000', 'salary_max': '7000'}).status_code, 302)
        self.assertEqual(self.client.post('/add', data={**base, 'title': 'Flask Intern', 'skills': 'Flask',
                                                        'workplace': 'Hybrid', 'experience': 'Junior',
                                                        'salary_min': '1000', 'salary_max': '3000'}).status_code, 302)
        self.assertEqual(self.client.post('/add', data={**base, 'title': 'Flask Lead', 'skills': 'Flask',
                                                        'workplace': 'Hybrid', 'experience': 'Junior',
                                                        'salary_min': '7000', 'salary_max': '9000'}).status_code, 302)
        self.assertEqual(self.client.post('/add', data={**base, 'title': 'Undisclosed Engineer', 'skills': 'Python',
                                                        'workplace': 'Remote', 'experience': 'Senior'}).status_code, 302)
        captured = []

        def record(sender, template, context, **extra):
            captured.append((template.name, context))

        query = {'view': 'all', 'skill': ['Python', 'Flask'], 'workplace': ['Remote', 'Hybrid'],
                 'experience': ['Senior', 'Junior']}
        with template_rendered.connected_to(record, backend.app):
            response = self.client.get('/', query_string=query)
            salary_response = self.client.get('/', query_string={**query, 'min_salary': '4500', 'max_salary': '6000',
                                                                  'salary_disclosed': '1'})
            disclosed_response = self.client.get('/', query_string={**query, 'salary_disclosed': '1'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(captured[0][0], 'catalog.html')
        self.assertEqual([job['title'] for job in captured[0][1]['jobs']],
                         ['Python Engineer', 'Flask Intern', 'Flask Lead', 'Undisclosed Engineer'])
        self.assertEqual(captured[0][1]['active_filter_count'], 3)
        self.assertEqual([job['title'] for job in captured[1][1]['jobs']], ['Python Engineer'])
        self.assertEqual(captured[1][1]['active_filter_count'], 5)
        self.assertEqual([job['title'] for job in captured[2][1]['jobs']],
                         ['Python Engineer', 'Flask Intern', 'Flask Lead'])
        self.assertIn(b'skill=Python&amp;skill=Flask', salary_response.data)
        self.assertIn(b'name="max_salary"', salary_response.data)
        self.assertEqual(self.client.get('/', query_string={**query, 'min_salary': '7000', 'max_salary': '6000'}).status_code, 400)

    def test_complete_job_search_flow(self):
        self.assertEqual(self.client.get('/add').status_code, 302)
        self.assertEqual(self.client.post('/register', data={'username': 'Alice', 'password': 'secret'}).status_code, 302)
        self.assertEqual(self.client.post('/login', data={'username': 'Alice', 'password': 'secret'}).status_code, 302)
        home = self.client.get('/')
        self.assertIn(b'Log out', home.data)
        self.assertEqual(self.client.post('/add', data={
            'title': 'Developer', 'company': 'Orbit', 'location': 'Remote',
            'job_type': 'Full-time', 'skills': 'Python',
        }).status_code, 302)
        for query in ('Developer', 'Orbit', 'Python'):
            self.assertIn(b'Developer', self.client.get('/', query_string={'q': query}).data)
        self.assertNotIn(b'Developer', self.client.get('/?q=missing').data)
        self.client.get('/logout')
        self.assertIn(b'Register', self.client.get('/').data)
        self.assertEqual(self.client.get('/add').status_code, 302)

    def test_home_design_renders_real_jobs_and_static_styles(self):
        self.client.post('/register', data={'username': 'Alice', 'password': 'secret'})
        self.client.post('/login', data={'username': 'Alice', 'password': 'secret'})
        self.client.post('/add', data={
            'title': 'Engineer', 'company': 'Orbit', 'location': 'Kyiv',
            'job_type': 'Hybrid', 'skills': 'Python, Flask',
        })
        response = self.client.get('/?q=Orbit')
        for text in (b'Find work that matters', b'Engineer', b'Orbit', b'Kyiv', b'Hybrid', b'Python', b'Flask', b'Alice', b'Log out'):
            self.assertIn(text, response.data)
        self.assertIn(b'value="Orbit"', response.data)
        self.assertIn(b'/static/style.css', response.data)
        self.assertIn(b'<svg aria-hidden="true"', response.data)
        self.assertNotIn('⌕'.encode(), response.data)
        self.assertNotIn('⌖'.encode(), response.data)
        stylesheet = self.client.get('/static/style.css')
        self.assertEqual(stylesheet.status_code, 200)
        self.assertIn(b'radial-gradient(1px 1px at 24px 36px', stylesheet.data)
        stylesheet.close()
        self.assertNotIn(b'$4,500', response.data)
        self.assertIn(b'No listings match', self.client.get('/?q=missing').data)

    def test_homepage_uses_starred_landing_design_and_catalog_link(self):
        self.client.post('/register', data={'username': 'Alice', 'password': 'secret'})
        self.client.post('/login', data={'username': 'Alice', 'password': 'secret'})
        self.client.post('/add', data={
            'title': 'Engineer', 'company': 'Orbit', 'location': 'Kyiv',
            'job_type': 'Hybrid', 'skills': 'Python, Flask',
        })

        homepage = self.client.get('/')
        for text in (b'Your career. Next level.', b'Ambitious teams.', b'Engineer', b'Orbit'):
            self.assertIn(text, homepage.data)
        self.assertIn(b'class="brand-sparkle"', homepage.data)
        self.assertIn(b'href="/?view=all"', homepage.data)
        self.assertIn(b'href="/?job=1"', homepage.data)
        self.assertIn(b'name="view" value="all"', homepage.data)
        stylesheet = self.client.get('/static/style.css')
        self.assertIn(b'radial-gradient(1px 1px at 24px 36px', stylesheet.data)
        stylesheet.close()

        catalog = self.client.get('/?view=all')
        self.assertIn(b'Find work that matters', catalog.data)
        self.assertIn(b'Engineer', catalog.data)
        self.assertIn(b'Find work that matters', self.client.get('/?view=all&q=').data)

    def test_catalog_selection_preserves_search_and_handles_empty_results(self):
        self.client.post('/register', data={'username': 'Alice', 'password': 'secret'})
        self.client.post('/login', data={'username': 'Alice', 'password': 'secret'})
        for title in ('First engineer', 'Second engineer'):
            self.client.post('/add', data={
                'title': title, 'company': 'Orbit', 'location': 'Kyiv',
                'job_type': 'Hybrid', 'skills': 'Python, Flask',
            })
        response = self.client.get('/', query_string={'q': 'Orbit', 'job': 2})
        detail = response.data.split(b'aria-label="Selected job details"', 1)[1]
        self.assertIn(b'Second engineer', detail)
        self.assertNotIn(b'First engineer', detail)
        self.assertIn(b'q=Orbit&amp;job=1', response.data)
        detail = self.client.get('/?job=999').data.split(b'aria-label="Selected job details"', 1)[1]
        self.assertIn(b'First engineer', detail)
        response = self.client.get('/?q=missing&job=2')
        self.assertIn(b'No listings match', response.data)
        self.assertIn(b'Job details will appear here', response.data)
        self.assertNotIn(b'Second engineer', response.data)

    def test_profile_requires_login_and_persists_candidate_fields(self):
        response = self.client.get('/profile')
        self.assertEqual(response.status_code, 302)
        self.assertIn('/login', response.location)
        with self.client.session_transaction() as session:
            session['user_id'] = 999
            session['username'] = 'Former user'
        response = self.client.get('/profile')
        self.assertEqual(response.status_code, 302)
        with self.client.session_transaction() as session:
            self.assertNotIn('user_id', session)

        self.client.post('/register', data={'username': 'Alice', 'password': 'secret'})
        self.client.post('/login', data={'username': 'Alice', 'password': 'secret'})
        response = self.client.get('/profile')
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'No saved jobs yet', response.data)
        self.assertIn(b'Applications are not available yet', response.data)
        self.assertIn(b'Job alerts are not available yet', response.data)

        response = self.client.post('/profile/edit', data={
            'full_name': 'Alice Candidate',
            'headline': 'Full-stack Engineer',
            'location': 'Kyiv, Ukraine',
            'bio': 'Building thoughtful products with Python.',
            'skills': 'Python, Flask, React',
            'salary_expectation': '5000',
            'experience': '6 years',
            'availability': 'Open to opportunities',
        })
        self.assertEqual(response.status_code, 302)
        edit_page = self.client.get('/profile/edit')
        self.assertEqual(edit_page.status_code, 200)
        self.assertIn(b'value="Alice Candidate"', edit_page.data)
        profile = self.client.get('/profile')
        for value in (b'Alice Candidate', b'Full-stack Engineer', b'Kyiv, Ukraine', b'Python', b'Flask', b'React', b'5000', b'6 years'):
            self.assertIn(value, profile.data)
        self.assertIn(b'href="/profile/edit"', profile.data)

    def test_saved_jobs_are_user_scoped_and_can_be_removed(self):
        response = self.client.post('/jobs/1/save')
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.location, '/login')
        self.client.post('/register', data={'username': 'Alice', 'password': 'secret'})
        self.client.post('/login', data={'username': 'Alice', 'password': 'secret'})
        self.client.post('/add', data={
            'title': 'Engineer', 'company': 'Orbit', 'location': 'Kyiv',
            'job_type': 'Hybrid', 'skills': 'Python, Flask',
        })
        catalog = self.client.get('/?view=all')
        self.assertIn(b'href="/profile"', catalog.data)
        self.assertIn(b'action="/jobs/1/save"', catalog.data)
        self.assertEqual(self.client.post('/jobs/999/save').status_code, 404)
        response = self.client.post('/jobs/1/save', data={'next': 'https://example.com/redirect'})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.location, '/profile')
        self.assertIn(b'Engineer', self.client.get('/profile').data)

        self.client.get('/logout')
        self.client.post('/register', data={'username': 'Bob', 'password': 'secret'})
        self.client.post('/login', data={'username': 'Bob', 'password': 'secret'})
        self.assertNotIn(b'Engineer', self.client.get('/profile').data)
        self.assertEqual(self.client.post('/jobs/1/save').status_code, 302)
        self.assertIn(b'Engineer', self.client.get('/profile').data)
        self.assertEqual(self.client.post('/jobs/1/unsave').status_code, 302)
        self.assertIn(b'No saved jobs yet', self.client.get('/profile').data)

        self.client.get('/logout')
        self.client.post('/login', data={'username': 'Alice', 'password': 'secret'})
        self.assertIn(b'Engineer', self.client.get('/profile').data)


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(dir='.')
        self.database = os.path.abspath(os.path.join(self.directory.name, 'test.db'))
        self.old_database = backend.app.config.get('DATABASE')
        backend.app.config['DATABASE'] = self.database

    def tearDown(self):
        backend.app.config['DATABASE'] = self.old_database
        self.directory.cleanup()

    def legacy_database(self, owner):
        with closing(sqlite3.connect(self.database)) as conn, conn:
            conn.execute('CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE NOT NULL, password TEXT NOT NULL)')
            conn.execute('CREATE TABLE jobs (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, company TEXT NOT NULL, location TEXT NOT NULL, job_type TEXT NOT NULL, skills TEXT NOT NULL, user_id INTEGER)')
            conn.execute("INSERT INTO users VALUES (7, 'Alice', 'hash')")
            conn.execute("INSERT INTO jobs VALUES (9, 'Dev', 'Acme', 'Remote', 'Full time', 'Python', ?)", (owner,))

    def test_fresh_database_enforces_ownership(self):
        backend.init_db()
        with closing(backend.get_db_connection()) as conn, conn:
            self.assertEqual(conn.execute('PRAGMA foreign_keys').fetchone()[0], 1)
            for owner in (None, 42):
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute("INSERT INTO jobs (title, company, location, job_type, skills, user_id) VALUES ('a', 'b', 'c', 'd', 'e', ?)", (owner,))

    def test_existing_owned_jobs_gain_empty_logo(self):
        with closing(sqlite3.connect(self.database)) as conn, conn:
            conn.execute('CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE NOT NULL, password TEXT NOT NULL)')
            conn.execute('CREATE TABLE jobs (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, company TEXT NOT NULL, location TEXT NOT NULL, job_type TEXT NOT NULL, skills TEXT NOT NULL, user_id INTEGER NOT NULL REFERENCES users(id))')
            conn.execute("INSERT INTO users VALUES (1, 'Alice', 'hash')")
            conn.execute("INSERT INTO jobs VALUES (1, 'Dev', 'Acme', 'Remote', 'Full time', 'Python', 1)")
        backend.init_db()
        backend.init_db()
        with closing(backend.get_db_connection()) as conn:
            self.assertEqual(conn.execute('SELECT logo_url FROM jobs').fetchone()['logo_url'], '')

    def test_legacy_migration_preserves_rows_and_is_idempotent(self):
        self.legacy_database(7)
        with closing(sqlite3.connect(self.database)) as conn, conn:
            conn.execute('CREATE INDEX job_title_idx ON jobs(title)')
            conn.execute("UPDATE sqlite_sequence SET seq = 20 WHERE name = 'jobs'")
        backend.init_db()
        backend.init_db()
        with closing(backend.get_db_connection()) as conn, conn:
            self.assertEqual(tuple(conn.execute('SELECT * FROM jobs').fetchone()), (9, 'Dev', 'Acme', 'Remote', 'Full time', 'Python', 7, '', '', '', '', None, None, None))
            self.assertEqual(tuple(conn.execute('SELECT * FROM users').fetchone()),
                             (7, 'Alice', 'hash', '', '', '', '', '', '', '', ''))
            self.assertEqual(conn.execute('PRAGMA foreign_key_check').fetchall(), [])
            self.assertIsNotNone(conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'job_title_idx'").fetchone())
            self.assertEqual(conn.execute("SELECT seq FROM sqlite_sequence WHERE name = 'jobs'").fetchone()[0], 20)
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute('UPDATE jobs SET user_id = NULL')

    def test_orphan_migration_fails_without_losing_data(self):
        for owner in (None, 42):
            with self.subTest(owner=owner):
                if os.path.exists(self.database):
                    os.remove(self.database)
                self.legacy_database(owner)
                with self.assertRaisesRegex(RuntimeError, 'orphan'):
                    backend.init_db()
                with closing(sqlite3.connect(self.database)) as conn:
                    self.assertEqual(conn.execute('SELECT user_id FROM jobs').fetchone()[0], owner)
                    self.assertEqual(conn.execute('SELECT count(*) FROM users').fetchone()[0], 1)


if __name__ == '__main__':
    unittest.main()