import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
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
        backend.app.config['WTF_CSRF_ENABLED'] = False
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
        registration = self.client.post('/register', data={'username': 'Alice', 'password': 'pw'})
        self.assertEqual(registration.status_code, 302)
        self.assertEqual(registration.location, '/')
        with self.client.session_transaction() as account_session:
            self.assertEqual(account_session['username'], 'Alice')
            self.assertEqual(account_session['role'], 'candidate')
            self.assertFalse(account_session['employer_enabled'])
        response, (_, context, form) = self.rendered_post('/register', {'username': 'Alice', 'password': 'pw'})
        self.assertEqual(response.status_code, 400)
        self.assertTrue(context['error'])
        self.assertEqual(form['username'], 'Alice')

    def test_employer_registration_requires_company_name(self):
        response = self.client.post('/register', data={
            'username': 'Recruiter', 'password': 'secret', 'role': 'employer',
        })
        self.assertEqual(response.status_code, 400)
        with closing(backend.get_db_connection()) as conn:
            self.assertEqual(conn.execute('SELECT count(*) FROM users').fetchone()[0], 0)
        response = self.client.post('/register', data={
            'username': 'Recruiter', 'password': 'secret', 'role': 'employer',
            'company_name': 'Orbit',
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.location, '/employer/jobs')
        with self.client.session_transaction() as account_session:
            self.assertEqual(account_session['role'], 'employer')
            self.assertTrue(account_session['employer_enabled'])
        login = self.client.post('/login', data={'username': 'Recruiter', 'password': 'secret'})
        self.assertEqual(login.location, '/employer/jobs')
        with self.client.session_transaction() as session:
            self.assertEqual(session['role'], 'employer')

    def test_candidate_can_add_employer_mode_and_switch_back(self):
        registration = self.client.post('/register', data={'username': 'Seeker', 'password': 'secret'})
        self.assertEqual(registration.location, '/')
        self.assertEqual(self.client.get('/profile').status_code, 200)
        self.assertEqual(self.client.get('/employer/jobs').status_code, 403)
        self.assertIn(b'Set up employer profile', self.client.get('/profile').data)
        self.assertEqual(self.client.post('/account/mode', data={'role': 'employer'}).status_code, 403)

        setup = self.client.post('/employer/setup', data={'company_name': 'Orbit'})
        self.assertEqual(setup.status_code, 302)
        self.assertEqual(setup.location, '/employer/jobs')
        self.assertEqual(self.client.get('/employer/jobs').status_code, 200)
        self.assertEqual(self.client.get('/profile').status_code, 403)
        self.assertIn(b'Job seeker mode', self.client.get('/employer/jobs').data)

        switch = self.client.post('/account/mode', data={'role': 'candidate'})
        self.assertEqual(switch.status_code, 302)
        self.assertEqual(switch.location, '/')
        self.assertEqual(self.client.get('/profile').status_code, 200)
        self.assertEqual(self.client.get('/employer/jobs').status_code, 403)
        self.assertIn(b'Employer mode', self.client.get('/profile').data)

        switch = self.client.post('/account/mode', data={'role': 'employer'})
        self.assertEqual(switch.status_code, 302)
        self.assertEqual(switch.location, '/employer/jobs')
        self.assertEqual(self.client.get('/add').status_code, 200)

    def test_login_failure_preserves_form(self):
        response, (template, context, form) = self.rendered_post('/login', {'username': 'Alice', 'password': 'wrong'})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(template, 'login.html')
        self.assertTrue(context['error'])
        self.assertEqual(form['username'], 'Alice')

    def test_login_password_visibility_control_is_rendered(self):
        response = self.client.get('/login')
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'id="password" type="password"', response.data)
        self.assertIn(b'class="password-toggle" type="button"', response.data)
        self.assertIn(b'data-show-label="Show password"', response.data)
        self.assertIn(b'data-hide-label="Hide password"', response.data)
        self.assertIn(b'data-eye="open" hidden', response.data)
        self.assertIn(b'data-eye="closed"><path', response.data)
        self.assertIn(b'input::-ms-reveal', response.data)
        self.assertIn(b'input::-ms-clear', response.data)
        self.assertIn(b'passwordInput.type = showPassword ? \'text\' : \'password\'', response.data)
        self.assertIn(b'querySelector(\'[data-eye="open"]\').toggleAttribute(\'hidden\', !showPassword)', response.data)

    def test_registration_page_loads_form_state_preservation(self):
        response = self.client.get('/register')
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'preserve-form-state.js', response.data)

    def test_public_pages_use_the_shared_brand_header(self):
        for path in ('/', '/?view=all', '/companies', '/salaries', '/login', '/register'):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertIn(b'class="brand-mark"', response.data)
                self.assertIn(b'class="brand-sparkle"', response.data)
                self.assertIn(b'preserve-scroll-position.js', response.data)

    def test_job_validation_preserves_form(self):
        self.client.post('/register', data={'username': 'Alice', 'password': 'secret', 'role': 'employer',
                                            'company_name': 'Orbit'})
        self.client.post('/login', data={'username': 'Alice', 'password': 'secret'})
        response, (template, context, form) = self.rendered_post('/add', {'title': 'Developer', 'company': ' '})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(template, 'add_job.html')
        self.assertTrue(context['error'])
        self.assertEqual(form['title'], 'Developer')

    def test_job_logo_url_validation_and_persistence(self):
        self.client.post('/register', data={'username': 'Alice', 'password': 'secret', 'role': 'employer',
                                            'company_name': 'Orbit'})
        self.client.post('/login', data={'username': 'Alice', 'password': 'secret'})
        self.assertIn(b'name="logo_url"', self.client.get('/add').data)
        data = {'title': 'Developer', 'company': 'Orbit', 'location': 'Kyiv, Ukraine',
                'schedule': 'Full-time', 'skills': 'Python', 'workplace': 'Remote',
                'salary_min': '5000', 'salary_max': '7000'}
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

    def test_job_form_requires_employment_type_and_salary_range(self):
        self.client.post('/register', data={'username': 'Alice', 'password': 'secret', 'role': 'employer',
                                            'company_name': 'Orbit'})
        self.client.post('/login', data={'username': 'Alice', 'password': 'secret'})
        form = self.client.get('/add')
        self.assertIn(b'name="schedule" required', form.data)
        self.assertNotIn(b'name="job_type"', form.data)
        self.assertIn(b'placeholder="e.g. Kyiv, Ukraine"', form.data)
        self.assertIn(b'name="salary_min"', form.data)
        self.assertIn(b'name="salary_max"', form.data)
        self.assertEqual(form.data.count(b'required value=""'), 2)

        data = {'title': 'Engineer', 'company': 'Orbit', 'location': 'Kyiv, Ukraine',
                'schedule': 'Full-time', 'skills': 'Python'}
        missing_salary = self.client.post('/add', data=data)
        self.assertEqual(missing_salary.status_code, 400)
        self.assertIn(b'Salary range is required.', missing_salary.data)
        invalid_type = self.client.post('/add', data={**data, 'schedule': 'Flexible', 'salary_min': '5000',
                                                      'salary_max': '5000'})
        self.assertEqual(invalid_type.status_code, 400)
        self.assertIn(b'Choose a valid employment type.', invalid_type.data)
        self.assertEqual(self.client.post('/add', data={**data, 'salary_min': '5000',
                                                        'salary_max': '5000'}).status_code, 302)
        with closing(backend.get_db_connection()) as conn:
            row = conn.execute('SELECT job_type, schedule, salary_min, salary_max FROM jobs').fetchone()
        self.assertEqual(tuple(row), ('Full-time', 'Full-time', 5000, 5000))

    def test_index_context(self):
        captured = []

        def record(sender, template, context, **extra):
            captured.append(context)

        with template_rendered.connected_to(record, backend.app):
            response = self.client.get('/?q=python')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(captured[0]['query'], 'python')
        self.assertEqual(captured[0]['jobs'], [])

    def test_language_switch_is_persistent_and_preserves_local_destination(self):
        english = self.client.get('/?view=all&q=Python')
        self.assertIn(b'<html lang="en">', english.data)
        self.assertIn(b'Smarter search. Your next role.', english.data)
        self.assertIn(b'>EN</button>', english.data)
        self.assertIn(b'>UA</button>', english.data)
        self.assertIn(b'aria-pressed="true">EN</button>', english.data)
        self.assertEqual(english.data.count(b'type="submit" name="language"'), 2)

        response = self.client.post('/language', data={'language': 'uk', 'next': '/?view=all&q=Python'})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.location, '/?view=all&q=Python')
        ukrainian = self.client.get(response.location)
        self.assertIn(b'<html lang="uk">', ukrainian.data)
        self.assertIn('Розумний пошук'.encode(), ukrainian.data)
        self.assertIn('Вакансії'.encode(), ukrainian.data)
        self.assertIn(b'value="Python"', ukrainian.data)
        self.assertIn(b'aria-pressed="false">EN</button>', ukrainian.data)
        self.assertIn(b'aria-pressed="true">UA</button>', ukrainian.data)
        self.assertEqual(ukrainian.data.count(b'type="submit" name="language"'), 2)
        self.client.post('/register', data={'username': 'Alice', 'password': 'secret', 'role': 'employer',
                                            'company_name': 'Orbit'})
        self.client.post('/login', data={'username': 'Alice', 'password': 'secret'})
        job_form = self.client.get('/add')
        self.assertIn(b'<html lang="uk">', job_form.data)
        self.assertIn('Нова можливість'.encode(), job_form.data)
        candidate = backend.app.test_client()
        candidate.post('/register', data={'username': 'Candidate', 'password': 'secret'})
        candidate.post('/login', data={'username': 'Candidate', 'password': 'secret'})
        candidate.post('/language', data={'language': 'uk'})
        profile_form = candidate.get('/profile/edit')
        self.assertIn('Редагувати профіль'.encode(), profile_form.data)

    def test_language_switch_rejects_unknown_locale_and_external_redirect(self):
        self.assertEqual(self.client.post('/language', data={'language': 'fr'}).status_code, 400)
        response = self.client.post('/language', data={'language': 'uk', 'next': 'https://example.com'})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.location, '/')
        self.assertIn('Робота'.encode(), self.client.get('/').data)

    def test_metadata_filters_validation_and_share_link(self):
        self.client.post('/register', data={'username': 'Alice', 'password': 'secret', 'role': 'employer',
                                            'company_name': 'Orbit'})
        self.client.post('/login', data={'username': 'Alice', 'password': 'secret'})
        data = {'title': 'Engineer', 'company': 'Orbit', 'location': 'New York',
                'skills': 'Python', 'workplace': 'Remote',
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
        job_detail = self.client.get('/jobs/1')
        self.assertEqual(job_detail.status_code, 200)
        self.assertIn(b'Engineer', job_detail.data)
        self.assertEqual(self.client.get('/jobs/999').status_code, 404)

    def test_catalog_multi_select_salary_range_and_preserved_query_params(self):
        self.client.post('/register', data={'username': 'Alice', 'password': 'secret', 'role': 'employer',
                                            'company_name': 'Orbit'})
        self.client.post('/login', data={'username': 'Alice', 'password': 'secret'})
        base = {'company': 'Orbit', 'location': 'Kyiv', 'schedule': 'Full-time',
                'salary_min': '1000', 'salary_max': '2000'}
        self.assertEqual(self.client.post('/add', data={**base, 'title': 'Python Engineer', 'skills': 'Python, Flask',
                                                        'workplace': 'Remote', 'experience': 'Senior',
                                                        'salary_min': '5000', 'salary_max': '7000'}).status_code, 302)
        self.assertEqual(self.client.post('/add', data={**base, 'title': 'Flask Intern', 'skills': 'Flask',
                                                        'workplace': 'Hybrid', 'experience': 'Junior',
                                                        'salary_min': '1000', 'salary_max': '3000'}).status_code, 302)
        self.assertEqual(self.client.post('/add', data={**base, 'title': 'Flask Lead', 'skills': 'Flask',
                                                        'workplace': 'Hybrid', 'experience': 'Junior',
                                                        'salary_min': '7000', 'salary_max': '9000'}).status_code, 302)
        self.assertEqual(self.client.post('/add', data={**base, 'title': 'Python Junior', 'skills': 'Python',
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
                         ['Python Engineer', 'Flask Intern', 'Flask Lead', 'Python Junior'])
        self.assertEqual(captured[0][1]['active_filter_count'], 3)
        self.assertIn(b'data-filter-accordion data-active="true"', response.data)
        self.assertIn(b'<span>Skills</span>', response.data)
        self.assertIn(b'Employment type', response.data)
        self.assertNotIn(b'Match any selected', response.data)
        self.assertEqual([job['title'] for job in captured[1][1]['jobs']], ['Python Engineer'])
        self.assertEqual(captured[1][1]['active_filter_count'], 5)
        self.assertEqual([job['title'] for job in captured[2][1]['jobs']],
                         ['Python Engineer', 'Flask Intern', 'Flask Lead', 'Python Junior'])
        self.assertIn(b'skill=Python&amp;skill=Flask', salary_response.data)
        self.assertIn(b'name="max_salary"', salary_response.data)
        self.assertEqual(self.client.get('/', query_string={**query, 'min_salary': '7000', 'max_salary': '6000'}).status_code, 400)

    def test_quick_apply_and_application_kanban(self):
        self.client.post('/register', data={'username': 'Employer', 'password': 'secret', 'role': 'employer',
                                            'company_name': 'Orbit'})
        self.client.post('/login', data={'username': 'Employer', 'password': 'secret'})
        self.client.post('/add', data={
            'title': 'Engineer', 'company': 'Orbit', 'location': 'Kyiv',
            'schedule': 'Full-time', 'skills': 'Python', 'salary_min': '5000', 'salary_max': '7000',
        })

        candidate = backend.app.test_client()
        candidate.post('/register', data={'username': 'Candidate', 'password': 'secret'})
        candidate.post('/login', data={'username': 'Candidate', 'password': 'secret'})
        catalog = candidate.get('/?view=all&job=1')
        self.assertIn(b'Quick apply', catalog.data)
        self.assertIn(b'Save this job', catalog.data)
        self.assertIn(b'data-preserve-scroll', catalog.data)
        self.assertEqual(candidate.post('/jobs/1/apply').status_code, 302)
        applied_catalog = candidate.get('/?view=all&job=1')
        self.assertIn(b'Applied', applied_catalog.data)
        self.assertIn(b'Message employer', applied_catalog.data)
        self.assertIn(b'href="/messages/1"', applied_catalog.data)
        self.assertIn(b'Updated', candidate.get('/profile').data)

        dashboard = self.client.get('/employer/jobs')
        self.assertIn(b'class="application-board"', dashboard.data)
        self.assertIn(b'Applications by stage', dashboard.data)
        self.assertIn(b'Candidate', dashboard.data)

    def test_expired_jobs_are_archived_and_can_be_renewed(self):
        self.client.post('/register', data={'username': 'Employer', 'password': 'secret', 'role': 'employer',
                                            'company_name': 'Orbit'})
        self.client.post('/login', data={'username': 'Employer', 'password': 'secret'})
        self.client.post('/add', data={
            'title': 'Expiring Engineer', 'company': 'Orbit', 'location': 'Kyiv',
            'schedule': 'Full-time', 'skills': 'Python', 'salary_min': '5000', 'salary_max': '7000',
        })
        with closing(backend.get_db_connection()) as conn, conn:
            conn.execute("UPDATE jobs SET expires_at = datetime('now', '-1 day') WHERE id = 1")

        catalog = self.client.get('/?view=all')
        self.assertNotIn(b'Expiring Engineer', catalog.data)
        with closing(backend.get_db_connection()) as conn:
            row = conn.execute('SELECT is_archived FROM jobs WHERE id = 1').fetchone()
            self.assertEqual(row['is_archived'], 1)
        dashboard = self.client.get('/employer/jobs')
        self.assertIn(b'Renew for 30 days', dashboard.data)
        candidate = backend.app.test_client()
        candidate.post('/register', data={'username': 'Candidate', 'password': 'secret'})
        candidate.post('/login', data={'username': 'Candidate', 'password': 'secret'})
        self.assertIn(b'no longer accepting applications', candidate.get('/jobs/1').data)
        candidate.post('/jobs/1/apply')
        with closing(backend.get_db_connection()) as conn:
            self.assertEqual(conn.execute('SELECT count(*) FROM job_applications').fetchone()[0], 0)
        self.assertEqual(self.client.post('/jobs/1/renew').status_code, 302)
        self.assertIn(b'Expiring Engineer', self.client.get('/?view=all').data)

    def test_company_response_metric_waits_for_three_employer_responses(self):
        self.client.post('/register', data={'username': 'Employer', 'password': 'secret', 'role': 'employer',
                                            'company_name': 'Orbit'})
        self.client.post('/login', data={'username': 'Employer', 'password': 'secret'})
        self.client.post('/add', data={
            'title': 'Engineer', 'company': 'Orbit', 'location': 'Kyiv',
            'schedule': 'Full-time', 'skills': 'Python', 'salary_min': '5000', 'salary_max': '7000',
        })
        for index in range(3):
            candidate = backend.app.test_client()
            candidate.post('/register', data={'username': f'Candidate{index}', 'password': 'secret'})
            candidate.post('/login', data={'username': f'Candidate{index}', 'password': 'secret'})
            candidate.post('/jobs/1/apply')

        self.client.post('/applications/1/status', data={'status': 'Reviewing'})
        with closing(backend.get_db_connection()) as conn:
            first_response_at = conn.execute(
                'SELECT first_response_at FROM job_applications WHERE id = 1'
            ).fetchone()['first_response_at']
        self.client.post('/applications/1/status', data={'status': 'Interview'})
        with closing(backend.get_db_connection()) as conn:
            self.assertEqual(
                conn.execute('SELECT first_response_at FROM job_applications WHERE id = 1').fetchone()['first_response_at'],
                first_response_at,
            )
        self.client.post('/applications/2/status', data={'status': 'Interview'})
        self.assertIn(b'Response time data appears after 3 employer replies', self.client.get('/companies/Orbit').data)
        self.client.post('/applications/3/status', data={'status': 'Rejected'})
        company = self.client.get('/companies/Orbit')
        self.assertIn(b'Typical recruiter response time', company.data)
        self.assertIn(b'Under 1 day', company.data)

    def test_complete_job_search_flow(self):
        self.assertEqual(self.client.get('/add').status_code, 302)
        self.assertEqual(self.client.post('/register', data={'username': 'Alice', 'password': 'secret',
                                                              'role': 'employer', 'company_name': 'Orbit'}).status_code, 302)
        self.assertEqual(self.client.post('/login', data={'username': 'Alice', 'password': 'secret'}).status_code, 302)
        home = self.client.get('/')
        self.assertIn(b'Log out', home.data)
        self.assertEqual(self.client.post('/add', data={
            'title': 'Developer', 'company': 'Orbit', 'location': 'Kyiv',
            'schedule': 'Full-time', 'workplace': 'Remote', 'skills': 'Python',
            'salary_min': '5000', 'salary_max': '7000',
        }).status_code, 302)
        for query in ('Developer', 'Orbit', 'Python'):
            self.assertIn(b'Developer', self.client.get('/', query_string={'q': query}).data)
        self.assertNotIn(b'Developer', self.client.get('/?q=missing').data)
        self.client.get('/logout')
        self.assertIn(b'Register', self.client.get('/').data)
        self.assertEqual(self.client.get('/add').status_code, 302)

    def test_home_design_renders_real_jobs_and_static_styles(self):
        self.client.post('/register', data={'username': 'Alice', 'password': 'secret', 'role': 'employer',
                                            'company_name': 'Orbit'})
        self.client.post('/login', data={'username': 'Alice', 'password': 'secret'})
        self.client.post('/add', data={
            'title': 'Engineer', 'company': 'Orbit', 'location': 'Kyiv',
            'schedule': 'Full-time', 'workplace': 'Hybrid', 'skills': 'Python, Flask',
            'salary_min': '5000', 'salary_max': '7000',
        })
        response = self.client.get('/?q=Orbit')
        for text in (b'Find work that matters', b'Engineer', b'Orbit', b'Kyiv', b'Hybrid', b'Python', b'Flask', b'Alice', b'Log out'):
            self.assertIn(text, response.data)
        self.assertNotIn(b'GENESIS', response.data)
        self.assertNotIn(b'WHERE GREAT TEAMS CONNECT', response.data)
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
        self.client.post('/register', data={'username': 'Alice', 'password': 'secret', 'role': 'employer',
                                            'company_name': 'Orbit'})
        self.client.post('/login', data={'username': 'Alice', 'password': 'secret'})
        self.client.post('/add', data={
            'title': 'Engineer', 'company': 'Orbit', 'location': 'Kyiv',
            'schedule': 'Full-time', 'workplace': 'Hybrid', 'skills': 'Python, Flask',
            'salary_min': '5000', 'salary_max': '7000',
        })

        homepage = self.client.get('/')
        for text in (b'Your career. Next level.', b'Ambitious teams.', b'Engineer', b'Orbit'):
            self.assertIn(text, homepage.data)
        self.assertIn(b'class="brand-sparkle"', homepage.data)
        self.assertIn(b'class="keyword-search" data-preserve-scroll action=', homepage.data)
        self.assertIn(b'data-preserve-scroll-link', homepage.data)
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
        self.client.post('/register', data={'username': 'Alice', 'password': 'secret', 'role': 'employer',
                                            'company_name': 'Orbit'})
        self.client.post('/login', data={'username': 'Alice', 'password': 'secret'})
        for title in ('First engineer', 'Second engineer'):
            self.client.post('/add', data={
                'title': title, 'company': 'Orbit', 'location': 'Kyiv',
                'schedule': 'Full-time', 'workplace': 'Hybrid', 'skills': 'Python, Flask',
                'salary_min': '5000', 'salary_max': '7000',
            })
        default_catalog = self.client.get('/?view=all')
        self.assertIn(b'class="search-layout filters-collapsed"', default_catalog.data)
        self.assertIn(b'id="filters-panel" class="filters-panel" aria-labelledby="filters-title" hidden', default_catalog.data)
        self.assertIn(b'class="split-catalog"', default_catalog.data)
        self.assertNotIn(b'class="split-catalog has-requested-job"', default_catalog.data)
        response = self.client.get('/', query_string={'q': 'Orbit', 'job': 2})
        detail = response.data.split(b'aria-label="Selected job details"', 1)[1]
        self.assertIn(b'Second engineer', detail)
        self.assertNotIn(b'First engineer', detail)
        self.assertIn(b'class="split-catalog has-requested-job"', response.data)
        self.assertIn(b'class="catalog-job-link" data-preserve-scroll-link', response.data)
        self.assertIn(b'class="mobile-back-to-results" data-preserve-scroll-link', response.data)
        self.assertIn(b'job=', response.data)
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
        self.assertIn(b'class="profile-hero"', response.data)
        self.assertIn(b'id="saved-jobs"', response.data)
        self.assertIn(b'Job preferences', response.data)
        self.assertIn(b'No saved jobs yet', response.data)
        self.assertIn('You haven’t applied to any jobs yet'.encode(), response.data)
        self.assertIn(b'Save a search from the jobs page', response.data)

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

    def test_application_flow_and_employer_status_updates(self):
        self.assertEqual(self.client.get('/applications/statuses').status_code, 401)
        self.client.post('/register', data={'username': 'Employer', 'password': 'secret', 'role': 'employer',
                                            'company_name': 'Orbit'})
        self.client.post('/login', data={'username': 'Employer', 'password': 'secret'})
        self.assertEqual(self.client.post('/add', data={
            'title': 'Engineer', 'company': 'Orbit', 'location': 'Kyiv',
            'schedule': 'Full-time', 'skills': 'Python', 'description': 'Build useful products.',
            'salary_min': '5000', 'salary_max': '7000',
        }).status_code, 302)
        detail = self.client.get('/jobs/1')
        self.assertIn(b'Build useful products.', detail.data)
        self.assertIn(b'Edit listing', detail.data)
        self.assertEqual(self.client.post('/jobs/1/apply').status_code, 403)
        self.assertNotIn(b'Apply for this job', self.client.get('/jobs/1').data)

        candidate = backend.app.test_client()
        candidate.post('/register', data={'username': 'Candidate', 'password': 'secret'})
        candidate.post('/login', data={'username': 'Candidate', 'password': 'secret'})
        self.assertEqual(candidate.post('/jobs/1/apply', data={'cover_letter': 'I build Python apps.'}).status_code, 302)
        candidate.post('/jobs/1/apply', data={'cover_letter': 'Duplicate application.'})
        profile = candidate.get('/profile')
        self.assertIn(b'Engineer', profile.data)
        self.assertIn(b'Submitted', profile.data)
        self.assertIn(b'application-status.js', profile.data)
        self.assertEqual(candidate.get('/applications/statuses').json['applications'][0]['status'], 'Submitted')
        self.assertEqual(candidate.get('/jobs/1').status_code, 200)
        self.assertIn(b'You applied', candidate.get('/jobs/1').data)

        dashboard = self.client.get('/employer/jobs')
        self.assertIn(b'I build Python apps.', dashboard.data)
        self.assertIn(b'1 application(s)', dashboard.data)
        self.assertIn(b'preserve-scroll-position.js', dashboard.data)
        self.assertIn(b'id="application-1"', dashboard.data)
        status_update = self.client.post('/applications/1/status', data={'status': 'Interview'})
        self.assertEqual(status_update.status_code, 302)
        self.assertEqual(status_update.location, '/employer/jobs#application-1')
        self.assertIn(b'id="application-1"', self.client.get(status_update.location).data)
        self.assertIn(b'Interview', candidate.get('/profile').data)
        self.assertEqual(candidate.get('/applications/statuses').json['applications'][0]['status'], 'Interview')
        self.assertEqual(candidate.post('/applications/1/status', data={'status': 'Accepted'}).status_code, 403)
        self.assertEqual(self.client.post('/applications/1/status', data={'status': 'invalid'}).status_code, 400)

    def test_role_boundaries_anonymous_applications_chat_and_resume_export(self):
        employer = self.client
        employer.post('/register', data={
            'username': 'Recruiter', 'password': 'secret', 'role': 'employer',
            'company_name': 'Orbit',
        })
        employer.post('/login', data={'username': 'Recruiter', 'password': 'secret'})
        self.assertEqual(employer.post('/add', data={
            'title': 'Backend Engineer', 'company': 'Orbit', 'location': 'Kyiv',
            'schedule': 'Full-time', 'workplace': 'Remote', 'skills': 'Python, Flask',
            'salary_min': '5000', 'salary_max': '7000',
        }).status_code, 302)

        candidate = backend.app.test_client()
        candidate.post('/register', data={'username': 'Seeker', 'password': 'secret'})
        candidate.post('/login', data={'username': 'Seeker', 'password': 'secret'})
        self.assertEqual(candidate.get('/employer/jobs').status_code, 403)
        self.assertEqual(candidate.get('/add').status_code, 403)
        self.assertEqual(candidate.post('/jobs/1/save').status_code, 302)
        self.assertEqual(candidate.post('/profile/edit', data={
            'full_name': 'Jordan Candidate',
            'headline': 'Backend Engineer',
            'location': 'Kyiv',
            'skills': 'Python, React',
            'anonymous': '1',
        }).status_code, 302)
        self.assertEqual(candidate.post('/jobs/1/apply', data={'cover_letter': 'Please contact me.'}).status_code, 302)
        self.assertEqual(candidate.get('/messages').status_code, 200)
        self.assertEqual(candidate.get('/messages/1').status_code, 200)
        self.assertEqual(candidate.post('/messages/1', data={'body': 'I would like to discuss the role.'}).status_code, 302)
        resume = candidate.get('/profile/resume.pdf')
        self.assertEqual(resume.status_code, 200)
        self.assertEqual(resume.mimetype, 'application/pdf')
        self.assertTrue(resume.data.startswith(b'%PDF-'))

        dashboard = employer.get('/employer/jobs')
        self.assertIn(b'Anonymous candidate', dashboard.data)
        self.assertNotIn(b'Jordan Candidate', dashboard.data)
        self.assertIn(b'Skill match', dashboard.data)
        self.assertIn(b'50%', dashboard.data)
        employer_inbox = employer.get('/messages')
        self.assertEqual(employer_inbox.status_code, 200)
        self.assertIn(b'1 new', employer_inbox.data)
        employer_conversation = employer.get('/messages/1')
        self.assertEqual(employer_conversation.status_code, 200)
        self.assertIn(b'Anonymous candidate', employer_conversation.data)
        self.assertEqual(employer.post('/messages/1', data={'body': 'Thanks for applying.'}).status_code, 302)
        updates = candidate.get('/messages/1/updates?after=1')
        self.assertEqual(updates.status_code, 200)
        self.assertEqual(updates.json['messages'][0]['sender'], 'Orbit')
        self.assertEqual(updates.json['messages'][0]['body'], 'Thanks for applying.')

        outsider = backend.app.test_client()
        outsider.post('/register', data={'username': 'Outsider', 'password': 'secret'})
        outsider.post('/login', data={'username': 'Outsider', 'password': 'secret'})
        self.assertEqual(outsider.get('/messages/1').status_code, 404)
        self.assertEqual(outsider.post('/messages/1', data={'body': 'Intrusion'}).status_code, 404)
        self.assertEqual(outsider.get('/messages/1/updates?after=0').status_code, 404)

    def test_job_edit_delete_and_owner_access(self):
        self.client.post('/register', data={'username': 'Owner', 'password': 'secret', 'role': 'employer',
                                            'company_name': 'Orbit'})
        self.client.post('/login', data={'username': 'Owner', 'password': 'secret'})
        self.client.post('/add', data={
            'title': 'Developer', 'company': 'Orbit', 'location': 'Kyiv',
            'schedule': 'Full-time', 'skills': 'Python', 'description': 'Original description.',
            'salary_min': '5000', 'salary_max': '7000',
        })
        self.assertEqual(self.client.get('/jobs/1/edit').status_code, 200)
        self.assertIn(b'Original description.', self.client.get('/jobs/1/edit').data)
        self.assertEqual(self.client.post('/jobs/1/edit', data={
            'title': 'Senior Developer', 'company': 'Orbit', 'location': 'Kyiv',
            'schedule': 'Full-time', 'skills': 'Python, Flask', 'description': 'Updated description.',
            'salary_min': '6000', 'salary_max': '8000',
        }).status_code, 302)
        self.assertIn(b'Updated description.', self.client.get('/jobs/1').data)

        other = backend.app.test_client()
        other.post('/register', data={'username': 'Other', 'password': 'secret', 'role': 'employer',
                                      'company_name': 'Other Co'})
        other.post('/login', data={'username': 'Other', 'password': 'secret'})
        self.assertEqual(other.get('/jobs/1/edit').status_code, 404)
        self.assertEqual(other.post('/jobs/1/delete').status_code, 404)
        self.assertEqual(other.post('/jobs/1/archive').status_code, 404)
        self.assertEqual(other.post('/jobs/1/renew').status_code, 404)
        self.assertEqual(self.client.post('/jobs/1/archive').status_code, 302)
        self.assertIn(b'Archived', self.client.get('/employer/jobs').data)
        self.assertEqual(self.client.post('/jobs/1/renew').status_code, 302)
        self.assertEqual(self.client.post('/jobs/1/delete').status_code, 302)
        self.assertEqual(self.client.get('/jobs/1').status_code, 404)

    def test_company_salary_pages_and_saved_search_alerts(self):
        self.client.post('/register', data={'username': 'Employer', 'password': 'secret', 'role': 'employer',
                                            'company_name': 'Orbit'})
        self.client.post('/login', data={'username': 'Employer', 'password': 'secret'})
        self.client.post('/add', data={
            'title': 'Python Engineer', 'company': 'Orbit', 'location': 'Kyiv',
            'schedule': 'Full-time', 'skills': 'Python, Flask',
            'salary_min': '5000', 'salary_max': '7000',
        })
        self.assertIn(b'Orbit', self.client.get('/companies').data)
        self.assertIn(b'Python Engineer', self.client.get('/companies/Orbit').data)
        salaries = self.client.get('/salaries')
        self.assertIn(b'$6,000', salaries.data)
        candidate = backend.app.test_client()
        candidate.post('/register', data={'username': 'Candidate', 'password': 'secret'})
        candidate.post('/login', data={'username': 'Candidate', 'password': 'secret'})
        self.assertEqual(candidate.post('/alerts', data={'q': 'Python', 'location': 'Kyiv'}).status_code, 302)
        profile = candidate.get('/profile')
        self.assertIn(b'Python', profile.data)
        self.assertIn(b'Python Engineer', profile.data)
        self.assertEqual(candidate.post('/alerts/1/delete').status_code, 302)
        self.assertIn(b'No saved alerts yet', candidate.get('/profile').data)

    def test_saved_jobs_are_user_scoped_and_can_be_removed(self):
        response = self.client.post('/jobs/1/save')
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.location, '/login')
        self.client.post('/register', data={'username': 'Employer', 'password': 'secret',
                                            'role': 'employer', 'company_name': 'Orbit'})
        self.client.post('/login', data={'username': 'Employer', 'password': 'secret'})
        self.client.post('/add', data={
            'title': 'Engineer', 'company': 'Orbit', 'location': 'Kyiv',
            'schedule': 'Full-time', 'workplace': 'Hybrid', 'skills': 'Python, Flask',
            'salary_min': '5000', 'salary_max': '7000',
        })
        candidate = backend.app.test_client()
        candidate.post('/register', data={'username': 'Seeker', 'password': 'secret'})
        candidate.post('/login', data={'username': 'Seeker', 'password': 'secret'})
        catalog = candidate.get('/?view=all')
        self.assertIn(b'href="/profile"', catalog.data)
        self.assertIn(b'action="/jobs/1/save"', catalog.data)
        self.assertEqual(candidate.post('/jobs/999/save').status_code, 404)
        response = candidate.post('/jobs/1/save', data={'next': 'https://example.com/redirect'})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.location, '/profile')
        self.assertIn(b'Engineer', candidate.get('/profile').data)

        other_candidate = backend.app.test_client()
        other_candidate.post('/register', data={'username': 'Bob', 'password': 'secret'})
        other_candidate.post('/login', data={'username': 'Bob', 'password': 'secret'})
        self.assertNotIn(b'Engineer', other_candidate.get('/profile').data)
        self.assertEqual(other_candidate.post('/jobs/1/save').status_code, 302)
        self.assertIn(b'Engineer', other_candidate.get('/profile').data)
        self.assertEqual(other_candidate.post('/jobs/1/unsave').status_code, 302)
        self.assertIn(b'No saved jobs yet', other_candidate.get('/profile').data)

        self.assertIn(b'Engineer', candidate.get('/profile').data)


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
            self.assertIsNotNone(conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'job_applications'").fetchone())
            self.assertIsNotNone(conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'job_alerts'").fetchone())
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
            conn.execute('''
                CREATE TABLE job_applications (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    job_id INTEGER NOT NULL,
                    cover_letter TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'Submitted',
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE (user_id, job_id)
                )
            ''')
            conn.execute("INSERT INTO job_applications (user_id, job_id) VALUES (7, 9)")
        backend.init_db()
        backend.init_db()
        with closing(backend.get_db_connection()) as conn, conn:
            job = conn.execute('SELECT * FROM jobs').fetchone()
            self.assertEqual(tuple(job[:15]), (9, 'Dev', 'Acme', 'Remote', 'Full time', 'Python', 7, '', '', '', '', None, None, None, ''))
            self.assertIsNotNone(job['expires_at'])
            self.assertEqual(job['is_archived'], 0)
            self.assertEqual(tuple(conn.execute('SELECT * FROM users').fetchone()),
                             (7, 'Alice', 'hash', '', '', '', '', '', '', '', '', 'employer', 'Acme', 1, 0))
            self.assertEqual(conn.execute('PRAGMA foreign_key_check').fetchall(), [])
            self.assertIsNotNone(conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'job_title_idx'").fetchone())
            self.assertEqual(conn.execute("SELECT seq FROM sqlite_sequence WHERE name = 'jobs'").fetchone()[0], 20)
            application = conn.execute('SELECT status_updated_at, first_response_at FROM job_applications').fetchone()
            self.assertIsNotNone(application['status_updated_at'])
            self.assertIsNone(application['first_response_at'])
            self.assertEqual(conn.execute('SELECT count(*) FROM chat_conversations').fetchone()[0], 1)
            self.assertEqual(conn.execute(
                'SELECT application_id FROM chat_conversations'
            ).fetchone()['application_id'], 1)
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


class ProductionReadinessTests(unittest.TestCase):
    def setUp(self):
        self.old_testing = backend.app.config.get('TESTING')
        self.old_csrf_enabled = backend.app.config.get('WTF_CSRF_ENABLED')
        backend.app.config.update(TESTING=False, WTF_CSRF_ENABLED=True)
        self.client = backend.app.test_client()

    def tearDown(self):
        backend.app.config['TESTING'] = self.old_testing
        backend.app.config['WTF_CSRF_ENABLED'] = self.old_csrf_enabled

    def test_post_without_csrf_token_is_rejected(self):
        response = self.client.post('/register', data={'username': 'Alice', 'password': 'secret'})
        self.assertEqual(response.status_code, 400)
        self.assertIn(b'CSRF', response.data)

    def test_post_forms_render_csrf_token(self):
        response = self.client.get('/register')
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'name="csrf_token"', response.data)

    def test_health_check_reports_application_ready(self):
        response = self.client.get('/healthz')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json, {'status': 'ok'})


class ProductionConfigurationTests(unittest.TestCase):
    def run_app_import(self, database_path=None):
        environment = os.environ.copy()
        environment['APP_ENV'] = 'production'
        environment['SECRET_KEY'] = 'test-secret'
        if database_path is None:
            environment.pop('DATABASE_PATH', None)
        else:
            environment['DATABASE_PATH'] = database_path
        return subprocess.run(
            [sys.executable, '-c', 'import app'],
            cwd=Path(__file__).resolve().parent,
            env=environment,
            capture_output=True,
            text=True,
        )

    def test_production_requires_absolute_database_path(self):
        missing_path = self.run_app_import()
        self.assertNotEqual(missing_path.returncode, 0)
        self.assertIn('DATABASE_PATH must be configured', missing_path.stderr)

        relative_path = self.run_app_import('data/site.db')
        self.assertNotEqual(relative_path.returncode, 0)
        self.assertIn('DATABASE_PATH must be absolute', relative_path.stderr)

        with tempfile.TemporaryDirectory() as directory:
            absolute_path = str(Path(directory) / 'site.db')
            valid_config = self.run_app_import(absolute_path)
            self.assertEqual(valid_config.returncode, 0, valid_config.stderr)


if __name__ == '__main__':
    unittest.main()