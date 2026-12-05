from datetime import date
import importlib.util
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch


def load(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


shadow = load('ai_shadow')
engines = shadow.engines
DAY = date(2026, 12, 5)


def plan(*queries):
    return dict(queries=list(queries), employers=[], filters=[])


def only_enabled(name):
    return {engine: {'enabled': engine == name} for engine in engines.NAMES}


class LeadQueryRegressions(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.queue = self.root / 'queue.sqlite3'
        self.profile = load('test_search_profile').minimal()
        self.profile['work_rules'].update(home_country='Uruguay', authorized_countries=['Uruguay'])
        self.profile['goals']['lanes'][0].update(titles=['Data Analyst'], duties=[])

    def test_jobsdato_spanish_plan_is_followed_by_profile_queries(self):
        spanish = [dict(engine='jobsdato', words=words, place='Uruguay') for words in
                   ('analista de datos', 'analista de operaciones de ventas')]
        duplicate = dict(spanish[0], words='ANALISTA DE DATOS', place='uruguay')
        rows = engines.queries_for('jobsdato', plan(*spanish, duplicate), self.profile)
        self.assertEqual(rows, [*spanish, *engines.native_plans(self.profile)])

    def test_engine_without_rows_uses_all_plan_rows_then_unique_native_rows(self):
        rows = [dict(engine='jobsdato', words='analista de datos', place='Uruguay'),
                dict(engine='web_search', words='DATA ANALYST', place='uruguay')]
        self.assertEqual(engines.queries_for('careerjet', plan(*rows), self.profile),
                         [*rows, dict(words='Data Analyst', place='Remote')])

    def test_registry_filters_disallowed_native_words_and_places(self):
        self.profile['owner'] = {'name': 'Fictional Private Name'}
        self.profile['goals']['lanes'][0]['titles'].append('Fictional Private Name Analyst')
        self.profile['work_rules']['authorized_countries'].append('Fictional Private Name')
        reader = Mock(return_value=[])
        engines.find(self.profile, plan(), DAY, self.queue, {}, registry={'jobsdato': reader},
                     allowed=shadow.query_guard(self.profile, {}))
        reader.assert_called_once_with([dict(words='Data Analyst', place='Uruguay'),
                                        dict(words='Data Analyst', place='Remote')])

    def test_agent_context_gets_allowed_native_queries_after_plan_rows(self):
        evidence = {'E-001': {'what': 'Fictional private evidence', 'role': ''}}
        self.profile['goals']['lanes'][0]['duties'].append(evidence['E-001']['what'])
        row = dict(engine='agent_search', words='reporting analyst', place='Uruguay')
        agent = engines.load('agent_search')
        with patch.object(agent, 'read', return_value=([], '')) as read:
            engines.find(self.profile, plan(row), DAY, self.queue, only_enabled('agent_search'),
                         profile_root=self.root, allowed=shadow.query_guard(self.profile, evidence),
                         agent_allowed=shadow.query_guard(self.profile, evidence, protect_evidence=True))
        self.assertEqual(read.call_args.args[3]['queries'], [dict(words=row['words'], place=row['place']),
                                                             *engines.native_plans(self.profile)[:2]])

    def test_workday_review_distinguishes_a_known_age_from_an_unknown_date(self):
        board = dict(label='Example Workshop', provider='workday', board='example',
                     host='example.wd1.myworkdayjobs.com', site='Careers')
        self.profile['search']['companies'] = [board]
        listings = [dict(title='Data Analyst', externalPath='/job/Data-Analyst_R1',
                         locationsText='Uruguay', postedOn='Posted 30+ Days Ago', bulletFields=['R1']),
                    dict(title='Reporting Analyst', externalPath='/job/Reporting-Analyst_R2',
                         locationsText='Uruguay', bulletFields=['R2'])]

        def fetch(method, url, body=None):
            if method == 'POST' and url.endswith('/jobs'):
                return {'total': len(listings), 'jobPostings': listings}
            if method == 'GET' and url.endswith(listings[0]['externalPath']):
                return {'jobPostingInfo': {'jobReqId': 'R1', 'location': 'Uruguay'}}
            raise AssertionError('Unexpected Workday request')

        batches = engines.find(self.profile, plan(), DAY, self.queue, only_enabled('workday'), board_fetch=fetch)
        self.assertEqual(shadow.enqueue(self.profile, DAY, self.queue, None, batches), 0)
        hidden = {}
        with engines.search.connect(self.queue) as db:
            for body, reason in db.execute('SELECT body, reason FROM review_hidden'):
                job = json.loads(body)
                hidden[job['posting_id']] = (reason, job['posted_on'])
        self.assertEqual(hidden, {
            'R1': ('The employer posting is older than 14 days.', ''),
            'R2': ('The employer posting date could not be confirmed.', ''),
        })


if __name__ == '__main__':
    unittest.main()
