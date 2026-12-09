"""Offline contracts for two starter profiles on both search paths."""
from contextlib import ExitStack
from datetime import date, timedelta
import importlib.util
from io import BytesIO
import json
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from urllib.request import OpenerDirector


spec = importlib.util.spec_from_file_location('profile_contract_review', Path(__file__).with_name('ai_shadow.py'))
shadow = importlib.util.module_from_spec(spec)
spec.loader.exec_module(shadow)
search = shadow.search
DAY = date(2026, 12, 6)
SPANISH_ONLY = 'Se requiere español C2. El trabajo se realiza exclusivamente en español.'
ENGLISH_DUTY = 'Maintain personnel records.'
LANGUAGE_UNCONFIRMED = 'The available evidence leaves some requirements unclear.'


def starter(persona, root):
    ops = persona == 'ops'
    home = 'CR' if ops else 'ES'
    titles = ['Analista de operaciones', 'Operations Analyst'] if ops else ['HR Generalist']
    languages = [dict(code='es', level='C2'), dict(code='en', level='B2')] if ops else [dict(code='en', level='C2')]
    board = dict(label='Example Workshop', provider='greenhouse', board=persona, found_by='fixture')
    companies = [board]
    if ops:
        companies.append(dict(label='Example Studio', provider='workday', board='fixture',
                              host='fixture.wd1.myworkdayjobs.com', site='Careers', found_by='fixture'))
    profile = dict(
        id=persona, version=1, revision=1, updated=DAY.isoformat(),
        goals=dict(lanes=[dict(id=persona, label=persona, titles=titles, duties=[])],
                   seniority=dict(allowed=[], stretch=[]), stretch_interests=[]),
        proven=dict(skills=[]),
        work_rules=dict(home_country=home, authorized_countries=[home], remote_regions=[],
                        work_modes=['remote', 'hybrid'] if ops else ['on-site'],
                        languages=languages, relocation_wish=ops, sponsorship_needed=False,
                        location_aliases={} if ops else {'Madrid': 'ES'},
                        show_unconfirmed_places=False),
        search=dict(companies=companies, exclude_titles=[], exclude_companies=[], posting_languages=[],
                    workday_page_pause_seconds=0, search_sources=['himalayas', 'jobicy']),
        review=dict(reviewed_by='fixture', reviewed_on=DAY.isoformat(), open_questions=[]),
    )
    path = root / 'profile.json'
    path.write_text(json.dumps(search.profiles.starter_profile(profile)), encoding='utf-8')
    return search.profiles.load(path)


class FixtureNetwork:
    def __init__(self, persona):
        self.persona = persona
        self.workable_queries = []
        self.himalayas_queries = []
        self.unexpected = []

    def reject(self, operation):
        self.unexpected.append(operation)
        raise AssertionError('Unexpected network operation: ' + operation)

    def block(self, *args, **kwargs):
        self.reject('real socket or DNS access')

    def open(self, request, *args, **kwargs):
        if isinstance(request, str):
            self.reject('unexpected URL opening: ' + request)
        result = self.fetch(request.get_method(), request.full_url)
        body = result if isinstance(result, str) else json.dumps(result)
        response = BytesIO(body.encode('utf-8'))
        response.status = 200
        return response

    def fetch(self, method, url):
        request = urlsplit(url)
        if request.hostname == 'jobs.workable.com' and request.path == '/jobs.md' and method == 'GET':
            params = parse_qs(request.query)
            place = params.get('location', [''])[0]
            words = params.get('query', [''])[0]
            if words:
                self.workable_queries.append((words, place))
            # The Remote filter returns the worldwide total, so the runner should skip that market.
            count = 0 if words else 100 if place in ('', 'Remote') else 10
            return f'Found **{count}** matching jobs.'
        if request.hostname == 'himalayas.app' and request.path == '/jobs/api/search' and method == 'GET':
            params = parse_qs(request.query)
            self.himalayas_queries.append((params['q'][0], params['country'][0]))
            return {'jobs': [], 'totalCount': 0, 'limit': 20}
        if request.hostname == 'jobicy.com' and method == 'GET':
            if request.path == '/api/jobs':
                return {'locations': []}
            if request.path == '/api/v2/remote-jobs':
                return {'jobs': []}
        empty_feeds = {
            ('remotive.com', '/api/remote-jobs'): {'jobs': []},
            ('remoteok.com', '/api'): [],
            ('www.arbeitnow.com', '/api/job-board-api'): {'data': []},
            ('www.amazon.jobs', '/en/search.json'): {'jobs': []},
            ('www.getonbrd.com', '/api/v0/search/jobs'): {'data': []},
        }
        if method == 'GET' and request.hostname == 'www.elempleo.com' and '/ofertas-empleo/' in request.path:
            return '<html></html>'
        key = (request.hostname, request.path)
        if method == 'GET' and key in empty_feeds:
            return empty_feeds[key]
        if (method, request.hostname, request.path) == (
                'GET', 'boards-api.greenhouse.io', f'/v1/boards/{self.persona}/jobs'):
            return {'jobs': self.greenhouse_jobs()}
        if request.hostname == 'fixture.wd1.myworkdayjobs.com' and self.persona == 'ops':
            if method == 'POST' and request.path == '/wday/cxs/fixture/Careers/jobs':
                return {'total': 2, 'jobPostings': [
                    dict(title='Analista de operaciones', externalPath='/job/remote_R1',
                         locationsText='Remoto · Todo el mundo', postedOn='Publicado hace 3 días'),
                    dict(title='Analista de operaciones, Inventario', externalPath='/job/relative_R2',
                         locationsText='Remoto · Todo el mundo', postedOn='Publicado hace 3 días'),
                ]}
            if method == 'GET' and request.path == '/wday/cxs/fixture/Careers/job/remote_R1':
                return {'jobPostingInfo': dict(jobReqId='R1', jobDescription='Analizar procesos.',
                                               startDate=DAY.isoformat())}
            if method == 'GET' and request.path == '/wday/cxs/fixture/Careers/job/relative_R2':
                return {'jobPostingInfo': dict(jobReqId='R2', jobDescription='Analizar inventario.')}
        self.reject(f'{method} {url}')

    def greenhouse_jobs(self):
        def job(token, title, place, description):
            return dict(id=token, title=title, location={'name': place}, content=description,
                        absolute_url=f'https://example.invalid/jobs/{token}', first_published=DAY.isoformat())

        if self.persona == 'ops':
            return [job('relocation', 'Operations Analyst', 'Fixture City, Exampleland · On-site',
                        'We offer relocation assistance.')]
        return [
            job('spanish', 'HR Generalist, Payroll', 'Madrid, ES', SPANISH_ONLY),
            job('english', 'HR Generalist, Records', 'Madrid, ES', ENGLISH_DUTY),
        ]


class TwoProfiles(unittest.TestCase):
    def test_starter_profiles_through_review_and_legacy(self):
        for runner in ('review', 'legacy'):
            with self.subTest(runner=runner), TemporaryDirectory() as folder:
                root = Path(folder)
                # The two personas share the same database within each runner.
                backlog = root / 'backlog.sqlite3'
                for persona in ('ops', 'hr'):
                    with self.subTest(persona=persona):
                        private = root / persona
                        private.mkdir()
                        self.run_persona(runner, persona, private, backlog)

    def run_persona(self, runner, persona, root, backlog):
        profile = starter(persona, root)
        expected = {'configured_boards', 'workday', 'careers_page', 'workable_search', 'arbeitnow', 'rss_feeds'}
        if persona == 'ops':
            expected.update(('himalayas', 'jobicy', 'remotive', 'remoteok', 'elempleo', 'getonbrd'))
        self.assertCountEqual(profile['search']['sources'], expected)
        net = FixtureNetwork(persona)
        model_postings = []

        def complete(prompt, schema):
            if schema is shadow.PLAN_SCHEMA:
                return dict(queries=[], employers=[], filters=[])
            self.assertIs(schema, shadow.judge.REVIEW_SCHEMA)
            if persona == 'hr':
                self.assertIn('"languages": [{"code": "en", "level": "C2"}]', prompt)
            spanish = SPANISH_ONLY in prompt
            model_postings.append('spanish' if spanish else 'english')
            clause = SPANISH_ONLY if spanish else ENGLISH_DUTY
            citations = [] if spanish else ['E-001']
            return dict(themes=[dict(text=clause, kind='language' if spanish else 'core',
                                     state='supported', evidence=citations, roles=[], years_asked=None, note='')],
                        reasons=[dict(text='The profile supports this requirement.', quote=clause, evidence=citations)],
                        score=4, complete=True, place_sentence='',
                        review=dict(fit='fit', reason='The evidence supports this work.', requirement=''))

        with ExitStack() as stack:
            for name in ('connect', 'connect_ex', 'sendto'):
                stack.enter_context(patch.object(socket.socket, name, side_effect=net.block))
            for name in ('getaddrinfo', 'gethostbyname', 'gethostbyname_ex', 'gethostbyaddr'):
                stack.enter_context(patch.object(socket, name, side_effect=net.block))
            stack.enter_context(patch.object(search.time, 'sleep'))
            stack.enter_context(patch.object(OpenerDirector, 'open', side_effect=net.open))
            try:
                if runner == 'review':
                    evidence = {} if persona == 'ops' else {'E-001': dict(what=ENGLISH_DUTY)}
                    summary = shadow.run(profile, evidence, DAY, 'morning', backlog, None, root / 'usage.sqlite3',
                                         complete, profile_root=root)
                    result = shadow.review(backlog, persona, DAY, profile=profile)
                    jobs = result['jobs']
                    with search.connect(backlog) as db:
                        reasons = dict(db.execute('SELECT source,reason FROM search_runs WHERE profile_id=? AND run_id=?',
                                                  (persona, 'morning')).fetchall())
                        if persona == 'ops':
                            body, = db.execute('SELECT body FROM review_hidden WHERE profile_id=? AND run_id=?',
                                               (persona, 'morning')).fetchone()
                            relative = json.loads(body)
                            self.assertEqual(relative['date_source'], 'workday-about')
                            self.assertEqual(relative['posted_on'], (DAY - timedelta(days=3)).isoformat())
                            hidden, = result['filtered_out']
                            self.assertEqual(hidden['title'], 'Analista de operaciones, Inventario')
                            self.assertEqual(hidden['reason'], 'The employer posting date could not be confirmed.')
                    self.assert_review_summary(profile, reasons, summary)
                else:
                    result = search.run(profile, search.boards.fetch_json, backlog, DAY, profile_root=root)
                    jobs = result['landing']
                    reasons = {row['provider']: row['reason'] for row in result['boards'] if row['reason']}
            finally:
                self.assertEqual(net.unexpected, [])

        if persona == 'ops':
            phrases = {'Analista de operaciones', 'Operations Analyst'}
            self.assertCountEqual(net.workable_queries,
                                  [(word, 'CR') for word in phrases] +
                                  [(word + ' relocation', '') for word in phrases])
            self.assertEqual(set(net.himalayas_queries), {(word, 'CR') for word in phrases})
            self.assertIn('Remote: Workable location filter could not be confirmed.', reasons['workable_search'])
            if runner == 'review':
                self.assertIn(reasons['workable_search'], summary)
            by_title = {job['title']: job for job in jobs}
            expected = phrases | ({'Analista de operaciones, Inventario'} if runner == 'legacy' else set())
            self.assertEqual(set(by_title), expected)
            remote = by_title['Analista de operaciones']
            self.assertEqual(remote['posted_on'], DAY.isoformat())
            self.assertEqual(remote['place_text'], 'Remoto · Todo el mundo')
            self.assertIn('Exampleland', by_title['Operations Analyst']['place_text'])
            if runner == 'legacy':
                self.assertTrue(remote['remote'])
                self.assertEqual(remote['place'], 'ok')
                relative = by_title['Analista de operaciones, Inventario']
                self.assertEqual(relative['posted_on'], (DAY - timedelta(days=3)).isoformat())
                self.assertEqual(relative['date_source'], 'workday-about')
        else:
            self.assertEqual(net.workable_queries, [('HR Generalist', 'ES')])
            self.assertEqual(net.himalayas_queries, [])
            by_title = {job['title']: job for job in jobs}
            self.assertEqual(set(by_title), {'HR Generalist, Payroll', 'HR Generalist, Records'})
            spanish = by_title['HR Generalist, Payroll']
            if runner == 'review':
                self.assertCountEqual(model_postings, ['spanish', 'english'])
                self.assertEqual(spanish['fit_check'], 'stretch')
                self.assertEqual(spanish['fit_reason'], LANGUAGE_UNCONFIRMED)
                self.assertEqual(by_title['HR Generalist, Records']['fit_check'], 'fit')
            else:
                self.assertNotIn('fit_check', spanish)
                for source in ('himalayas', 'jobicy'):
                    self.assertEqual(reasons[source], 'This source was not selected.')
        if runner == 'legacy':
            self.assertEqual(reasons['rss_feeds'], 'No RSS or Atom feed URLs are configured.')

    def assert_review_summary(self, profile, reasons, summary):
        skipped = set(shadow.engines.NAMES) - set(profile['search']['sources'])
        self.assertTrue(skipped)
        for source in skipped:
            reason = 'This source was not selected.'
            self.assertEqual(reasons[source], reason)
            self.assertIn(f'{source.replace("_", " ").title()}: {reason}', summary)
        reason = 'No RSS or Atom feed URLs are configured.'
        self.assertEqual(reasons['rss_feeds'], reason)
        self.assertIn(f'Rss Feeds: {reason}', summary)
        if profile['id'] == 'hr':
            reason = 'No starting boards are configured for this engine.'
            self.assertEqual(reasons['workday'], reason)
            self.assertIn(f'Workday: {reason}', summary)


if __name__ == '__main__':
    unittest.main()
