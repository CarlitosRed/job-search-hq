"""CHQ-95: source health and closed postings through the search and review path. Offline only."""
import importlib.util
import unittest
from datetime import date
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from urllib.error import HTTPError


def load(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class SourceHealth(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.work = Path(folder.name)
        self.queue = self.work / 'search-backlog.sqlite3'
        self.shadow = load('ai_shadow')
        self.profile = load('test_search_profile').minimal()
        self.day = date(2026, 11, 25)
        self.profile['work_rules']['home_country'] = 'Fableland'
        self.profile['goals']['lanes'][0]['titles'] = ['Research Analyst']
        self.profile['search']['companies'] = [
            dict(provider='greenhouse', board=token, label=token.title(), found_by='Fixture')
            for token in ('healthy', 'quiet', 'down', 'limited')]
        self.job = dict(company='Healthy', title='Research Analyst', provider='greenhouse', posting_id='1',
                        link='https://jobs.healthy.example/1', date_source='greenhouse',
                        posted_on=self.day.isoformat(), place_text='Fableland', remote=False, open=True,
                        description='Research work.', found_by='Employer website')
        self.calls = []

    def fetch(self, method, url, body=None):
        token = url.split('/boards/')[1].split('/')[0]
        self.calls.append(token)
        if token == 'limited':
            raise HTTPError(url, 429, 'Too Many Requests', {}, None)
        if token == 'down':
            raise HTTPError(url, 503, 'Unavailable', {}, None)
        rows = [{'id': '1', 'title': 'Research Analyst', 'absolute_url': self.job['link'],
                 'location': {'name': 'Fableland'}, 'first_published': self.day.isoformat()}]
        return {'jobs': rows if token == 'healthy' else []}

    def search(self, run_id):
        settings = {name: {'enabled': False} for name in self.shadow.engines.NAMES if name != 'configured_boards'}
        return self.shadow.run(
            self.profile, {}, self.day, run_id, self.queue, self.work / 'applications-tracker.sqlite3',
            self.work / 'ai-usage.sqlite3', Mock(return_value=dict(queries=[], employers=[], filters=[])),
            settings=settings, fetch=self.fetch)

    def view(self):
        return self.shadow.review(self.queue, self.profile['id'], self.day, self.profile)

    def test_blocked_source_is_read_once_and_unavailable_is_not_closed(self):
        self.shadow.enqueue(self.profile, self.day, self.queue, None,
                            [('configured_boards', 'down', [dict(self.job, company='Down', link='https://jobs.down.example/1')], 1, '')])
        detail = self.search('run-1')
        self.assertEqual(self.calls.count('limited'), 1, detail)
        self.assertEqual(sorted(job['company'] for job in self.view()['jobs']), ['Down', 'Healthy'], detail)

    def test_daily_runner_does_not_return_to_a_refused_host(self):
        boards = self.profile['search']['companies']
        boards.insert(1, boards.pop())  # The rate-limited board is now second on the shared host.
        result = self.shadow.search.run(self.profile, self.fetch, self.queue, self.day)
        self.assertEqual(self.calls, ['healthy', 'limited'])
        self.assertEqual([row['read'] for row in result['boards']], ['complete', 'failed', 'failed', 'failed'])
        self.assertTrue(all('blocked' in row['reason'] or 'HTTP 429' in row['reason'] for row in result['boards'][1:]))

    def test_a_bot_check_is_blocked_and_not_retried(self):
        boards = self.shadow.search.boards
        challenge = b'<html><title>Just a moment...</title><body>Verify you are human. CAPTCHA</body></html>'
        with patch.object(boards, 'fetch_bounded', return_value=challenge):
            with self.assertRaises(boards.BoardReadError) as caught:
                boards.fetch_json('GET', 'https://api.lever.co/v0/postings/fixture')
        self.assertTrue(boards.is_blocked(caught.exception))
        for status in (500, 503):
            self.assertFalse(boards.is_blocked(HTTPError('https://api.lever.co', status, 'x', {}, None)))
        opener = Mock()
        opener.open.side_effect = lambda *args, **kwargs: (_ for _ in ()).throw(
            HTTPError('https://api.lever.co', 503, 'x', {}, BytesIO(challenge)))
        with patch.object(boards, 'build_opener', return_value=opener):
            with self.assertRaises(boards.BoardReadError) as caught:
                boards.fetch_json('GET', 'https://api.lever.co/v0/postings/fixture')
        self.assertTrue(boards.is_blocked(caught.exception))
        self.assertEqual(opener.open.call_count, 1)

    def test_review_shows_quiet_and_blocked_sources_apart(self):
        self.search('run-1')
        sources = {row['source']: row['state'] for row in self.view().get('sources', [])}
        self.assertEqual({key: sources.get(key) for key in ('Healthy', 'Quiet', 'Limited', 'Down')},
                         dict(Healthy='ok', Quiet='quiet', Limited='blocked', Down='unavailable'))
        self.assertEqual(sorted(sources), ['Down', 'Healthy', 'Limited', 'Quiet'])

    def test_confirmed_closed_posting_leaves_the_review_list(self):
        self.shadow.enqueue(self.profile, self.day, self.queue, None, [('careers_page', '', [self.job], 1, '')])
        self.assertEqual(len(self.view()['jobs']), 1)
        # The shape the search engine emits for the agent: no place or posting date.
        closed = {key: self.job[key] for key in ('provider', 'company', 'title', 'link', 'posting_id')}
        closed['open'] = False
        self.shadow.enqueue(self.profile, self.day, self.queue, None, [('agent_search', '', [closed], 1, '')])
        self.assertEqual(self.view()['jobs'], [])

    def test_a_closure_only_withdraws_the_posting_it_names(self):
        jobs = [dict(self.job, link=f'https://jobs.healthy.example/{index}', posting_id=str(index),
                     title=f'Research Analyst {index}') for index in (1, 2, 3)]
        self.shadow.enqueue(self.profile, self.day, self.queue, None, [('careers_page', '', jobs, 3, '')])
        self.assertEqual(len(self.view()['jobs']), 3)
        # Same employer and provider as the others, but a different link and posting id.
        closed = dict(provider='greenhouse', company='Healthy', link='https://jobs.healthy.example/2#apply',
                      posting_id='2', open=False, withdraw_only=True)
        self.shadow.enqueue(self.profile, self.day, self.queue, None, [('careers_page', '', [closed], 0, '')])
        self.assertEqual(sorted(job['link'] for job in self.view()['jobs']),
                         ['https://jobs.healthy.example/1', 'https://jobs.healthy.example/3'])

    def queued(self, url, **facts):
        job = dict(self.job, link=url, **facts)
        self.shadow.enqueue(self.profile, self.day, self.queue, None, [('careers_page', '', [job], 1, '')])
        self.assertEqual(len(self.view()['jobs']), 1)

    def rediscover(self, url, api, page):
        settings = {name: {'enabled': False} for name in self.shadow.engines.NAMES if name != 'careers_page'}
        self.profile['search']['companies'] = []
        plan = dict(queries=[], filters=[], employers=[dict(name='Healthy', why='Fixture.', url=url)])
        batches = self.shadow.engines.find(self.profile, plan, self.day, self.queue, settings, api=api, page=page)
        self.shadow.enqueue(self.profile, self.day, self.queue, None, batches)

    def http(self, status):
        def api(method, url, *args, **kwargs):
            raise HTTPError(url, status, 'Fixture', {}, None)
        return api

    def test_employer_api_removal_reaches_the_queue(self):
        url = 'https://fixture.fa.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1/job/123'
        self.queued(url, provider='oracle', posting_id='123')
        self.rediscover(url, self.http(404), Mock(return_value=(200, 'text/html', '<p>Careers</p>')))
        self.assertEqual(self.view()['jobs'], [])

    def test_removed_employer_page_reaches_the_queue(self):
        for status in (404, 410):
            with self.subTest(status=status):
                url = f'https://jobs.healthy.example/removed/{status}'
                self.queued(url, posting_id=str(status), title=f'Research Analyst {status}')
                self.rediscover(url, self.http(503), Mock(return_value=(status, 'text/html', '')))
                self.assertEqual(self.view()['jobs'], [])

    def test_errors_and_absence_do_not_close_a_queued_posting(self):
        url = 'https://jobs.healthy.example/kept'
        self.queued(url)
        for status in (500, 503, 403, 429):
            self.rediscover(url, self.http(status), Mock(return_value=(status, 'text/html', '')))
        self.rediscover(url, self.http(503), Mock(return_value=(200, 'text/html', '<p>Open roles</p>')))
        self.assertEqual(len(self.view()['jobs']), 1)


if __name__ == '__main__':
    unittest.main()
