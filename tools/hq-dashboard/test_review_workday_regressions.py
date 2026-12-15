from contextlib import closing
from datetime import timedelta
from email.message import Message
import importlib.util
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError

from unittest import TestCase, main

spec = importlib.util.spec_from_file_location('fixtures', Path(__file__).with_name('test_lead_query_regressions.py'))
fixtures = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixtures)
DAY, engines, shadow = fixtures.DAY, fixtures.engines, fixtures.shadow


class ReviewWorkdayRegressions(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.queue = self.root / 'queue.sqlite3'
        self.profile = fixtures.load('test_search_profile').minimal()
        self.profile['goals']['lanes'][0].update(titles=['Data Analyst'], duties=[])
        self.profile['work_rules'].update(home_country='Uruguay', authorized_countries=['Uruguay'])
        self.profile['work_rules']['remote_regions'] = ['Example Region']
        self.profile['search']['workday_page_pause_seconds'] = 0

    def test_landing_and_shadow_location_preferences(self):
        self.profile['search']['max_per_company'] = 4

        def fetch(method, url, body=None):
            return {'jobs': [
                dict(id=number, title=f'Data Analyst, {team}', location={'name': place},
                     absolute_url=f'https://example.com/jobs/{number}', first_published=DAY.isoformat(),
                     content=description)
                for number, team, place, description in [
                    (1, 'Reporting', 'Remote', 'Maintain dashboards.'),
                    (2, 'Operations', 'Remote Example Region', 'Maintain dashboards.'),
                    (3, 'Systems', 'Example City', 'We offer relocation assistance.'),
                    (4, 'Training', 'Example City', 'No visa sponsorship is available.'),
                ]
            ]}

        rules = self.profile['work_rules']
        rules['relocation_wish'] = True
        for key in (None, True, False):
            with self.subTest(preference=key):
                if key is not None:
                    rules['show_unconfirmed_places'] = key
                result = engines.search.run(self.profile, fetch, self.queue, DAY)
                self.assertEqual({str(job['posting_id']) for job in result['landing']},
                                 {'2', '3'} if key is False else {'1', '2', '3', '4'})
                batches = engines.search.run(self.profile, fetch, self.queue, DAY, review_queries={})
                self.assertEqual({str(job['posting_id']) for _, _, jobs, _, _ in batches for job in jobs
                                  if not shadow.fact_reason(self.profile, job, DAY)}, {'2', '3'})

    def test_profile_validates_optional_boolean(self):
        path = self.root / 'profile.json'
        for value in (True, False, 'false', None, 0):
            self.profile['work_rules']['show_unconfirmed_places'] = value
            path.write_text(json.dumps(self.profile), encoding='utf-8')
            if isinstance(value, bool):
                self.assertIs(engines.search.profiles.load(path)['work_rules']['show_unconfirmed_places'], value)
            else:
                with self.assertRaisesRegex(engines.search.profiles.ProfileError, 'work_rules.show_unconfirmed_places'):
                    engines.search.profiles.load(path)

    def test_relocation_refusal_does_not_satisfy_strict_preference(self):
        self.profile['work_rules'].update(show_unconfirmed_places=False, relocation_wish=True)
        job = dict(title='Data Analyst', place_text='Example City', remote=False,
                   description='No relocation assistance is available.', open=True,
                   posted_on=DAY.isoformat(), first_seen=DAY.isoformat(), date_source='greenhouse',
                   provider='greenhouse', company='Example Workshop', posting_id='R1',
                   link='https://example.com/jobs/1')
        ranked = engines.search.rank(self.profile, job)
        self.assertEqual(ranked['place'], 'check')
        self.assertEqual(engines.search.landing_set(self.profile, [ranked]), [])
        self.assertIn('place', shadow.fact_reason(self.profile, job, DAY))

    def workday(self, **options):
        board = dict(label='Example Workshop', provider='workday', board='example',
                     host='example.wd1.myworkdayjobs.com', site='Careers', **options)
        self.profile['search']['companies'] = [board]
        return board

    def find(self, api, day=DAY):
        reads = []
        batches = engines.find(self.profile, fixtures.plan(), day, self.queue, fixtures.only_enabled('workday'),
                               api=api, board_reads=reads)
        return batches, reads[0]

    def test_large_board_seeds_late_matches_when_order_is_unknown(self):
        self.assert_large_board(newest_first=None)

    def test_large_newest_first_board_stops_after_old_page(self):
        self.assert_large_board(newest_first=True)

    def assert_large_board(self, newest_first):
        board = self.workday(**({'newest_first': True} if newest_first else {}))
        recent = dict(title='Data Analyst', externalPath='/job/Data-Analyst_R1',
                      locationsText='Uruguay', postedOn='Posted 2 Days Ago')
        calls = []

        def api(method, url, body=None, **kwargs):
            calls.append((method, body))
            if method == 'GET':
                self.assertTrue(url.endswith(recent['externalPath']))
                return {'jobPostingInfo': {'jobReqId': 'R1', 'location': 'Uruguay',
                                           'startDate': (DAY - timedelta(days=2)).isoformat()}}
            if body['searchText']:
                self.assertEqual(body['searchText'], 'Data Analyst')
                return {'total': 1, 'jobPostings': [recent]}
            offset = body['offset']
            page = [dict(title='Example Clerk', externalPath=f'/job/Clerk_R{n}',
                         locationsText='Uruguay', postedOn='Posted 25 Days Ago') for n in range(offset, offset + 20)]
            if newest_first and offset == 0:
                page[0] = recent
            if newest_first is None and offset == 2800:
                page[0] = recent
            return {'total': 3200, 'jobPostings': page}

        batches, read = self.find(api)
        self.assertEqual(shadow.enqueue(self.profile, DAY, self.queue, None, batches), 1)
        self.assertEqual(sum(method == 'GET' for method, _ in calls), 1)
        if newest_first:
            self.assertEqual(len(calls), 4)
            self.assertIn('last 14 days after page 2 of 160', read['reason'])
        else:
            self.assertLess(len(calls), 150)
            self.assertIn('resume paging on the next day', read['reason'])
            search = engines.search
            progress = search.workday_progress(self.queue, self.profile['id'])
            self.assertEqual(progress[search.workday_key(board)], (DAY.isoformat(), 0, 800))
            calls.clear()
            self.find(api, DAY + timedelta(days=1))
            self.assertEqual([body['offset'] for method, body in calls if method == 'POST'][:2], [0, 800])
        self.assertFalse(read['full_read'])

    def assert_queued_posting_withdrawn(self, detail):
        self.workday()
        listing = dict(title='Data Analyst', externalPath='/job/Data-Analyst_R1',
                       locationsText='Uruguay', postedOn='Posted 2 Days Ago')
        info = {'jobReqId': 'R1', 'location': 'Uruguay', 'startDate': (DAY - timedelta(days=2)).isoformat()}
        state = dict(info=info)

        def api(method, url, body=None, **kwargs):
            if method == 'GET':
                if state['info'] is None:
                    raise HTTPError(url, 404, 'Not Found', Message(), None)
                return {'jobPostingInfo': state['info']}
            return {'total': 1, 'jobPostings': [listing]}

        batches, _ = self.find(api)
        self.assertEqual(shadow.enqueue(self.profile, DAY, self.queue, None, batches), 1)
        state['info'] = None if detail is None else dict(info, **detail)
        batches, _ = self.find(api)
        shadow.enqueue(self.profile, DAY, self.queue, None, batches)
        self.assertEqual(shadow.review(self.queue, self.profile['id'], DAY)['jobs'], [])

    def test_workday_posting_that_cannot_be_applied_to_leaves_the_queue(self):
        self.assert_queued_posting_withdrawn({'canApply': False})

    def test_workday_posting_whose_details_were_removed_leaves_the_queue(self):
        self.assert_queued_posting_withdrawn(None)

    def test_page_zero_429_is_recorded_and_retried(self):
        board = self.workday()
        self.profile['search']['workday_board_budget_seconds'] = 2
        headers = Message()
        headers['Retry-After'] = '60'
        offsets = []

        def limited(method, url, body=None, **kwargs):
            offsets.append(body['offset'])
            raise HTTPError(url, 429, 'Too Many Requests', headers, None)

        _, partial = self.find(limited)
        self.assertEqual((partial['read'], partial['page'], partial['http_status']), ('partial', 0, 429))
        self.assertIn('continues next run', partial['reason'])
        search = engines.search
        progress = search.workday_progress(self.queue, self.profile['id'])
        self.assertEqual(progress[search.workday_key(board)], (DAY.isoformat(), 0, 0))

        def recovered(method, url, body=None, **kwargs):
            offsets.append(body['offset'])
            return {'total': 0, 'jobPostings': []}

        _, read = self.find(recovered, DAY + timedelta(days=1))
        self.assertEqual(read['read'], 'complete')
        self.assertEqual(offsets, [0, 0])

    def test_page_zero_429_is_not_retried_even_when_the_budget_allows(self):
        self.workday()
        headers = Message()
        headers['Retry-After'] = '0'
        calls = []

        def api(method, url, body=None, **kwargs):
            calls.append(body['offset'])
            raise HTTPError(url, 429, 'Too Many Requests', headers, None)

        _, read = self.find(api)
        self.assertEqual((read['read'], read['http_status']), ('partial', 429))
        self.assertEqual(calls, [0])


if __name__ == '__main__':
    main()
