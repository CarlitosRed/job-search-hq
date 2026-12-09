"""CHQ-6 offline tests: one employer posting read from its public Workday, Ashby, Lever or Workable API.

The fixtures in fixtures/employer_postings/ are trimmed copies of public job-board answers with the
company, people and text replaced. Nothing here touches the network or the tracker.
"""
from datetime import date
import importlib.util
from io import BytesIO
import json
from email.message import Message
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, call, patch
from urllib.error import HTTPError, URLError


def load(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


shadow = load('ai_shadow')
engines = shadow.engines
FIXTURES = Path(__file__).with_name('fixtures') / 'employer_postings'
DAY = date(2026, 12, 8)

WORKDAY = 'https://example.wd5.myworkdayjobs.com/en-US/ExampleCareers/job/US-CA-Santa-Clara/Agent-Workflow-Engineer_JR0000001'
WORKDAY_API = ('https://example.wd5.myworkdayjobs.com/wday/cxs/example/ExampleCareers/job/US-CA-Santa-Clara/'
               'Agent-Workflow-Engineer_JR0000001')
WORKDAY_HOST = 'example.wd5.myworkdayjobs.com'
WORKDAY_2 = WORKDAY.replace('JR0000001', 'JR0000002')
WORKDAY_API_2 = WORKDAY_API.replace('JR0000001', 'JR0000002')
ASHBY = 'https://jobs.ashbyhq.com/example/11111111-1111-4111-8111-111111111111'
ASHBY_OLD = 'https://jobs.ashbyhq.com/example/22222222-2222-4222-8222-222222222222'
ASHBY_UNDATED = 'https://jobs.ashbyhq.com/example/33333333-3333-4333-8333-333333333333'
ASHBY_GONE = 'https://jobs.ashbyhq.com/example/99999999-9999-4999-8999-999999999999'
ASHBY_API = 'https://api.ashbyhq.com/posting-api/job-board/example'
LEVER = 'https://jobs.lever.co/example/44444444-4444-4444-8444-444444444444'
LEVER_API = 'https://api.lever.co/v0/postings/example/44444444-4444-4444-8444-444444444444'
WORKABLE = 'https://apply.workable.com/example/j/AB12CD34EF/'
WORKABLE_SHORT = 'https://apply.workable.com/j/AB12CD34EF'
WORKABLE_API = 'https://apply.workable.com/api/v2/accounts/example/jobs/AB12CD34EF'


def fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding='utf-8'))


def http_error(url, code, retry_after=None):
    headers = Message()
    if retry_after is not None:
        headers['Retry-After'] = retry_after
    return HTTPError(url, code, 'fixture', headers, BytesIO(b'{}'))


class Api:
    """Serves fixture JSON by URL; a list value is answered one item per call (errors are raised)."""

    def __init__(self, answers):
        self.answers = {url: list(value) if isinstance(value, list) else [value] for url, value in answers.items()}
        self.calls = []

    def __call__(self, method, url, body=None, **kwargs):
        self.calls.append(url)
        key = url.split('?', 1)[0]
        if key not in self.answers:
            raise http_error(url, 404)
        queue = self.answers[key]
        answer = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(answer, BaseException):
            raise answer
        return json.loads(json.dumps(answer))


def answers():
    return {WORKDAY_API: fixture('workday_posting.json'), ASHBY_API: fixture('ashby_board.json'),
            LEVER_API: fixture('lever_posting.json'), WORKABLE_API: fixture('workable_posting.json')}


class Targets(unittest.TestCase):
    def setUp(self):
        self.postings = engines.load('employer_postings')

    def test_supported_posting_links_map_to_their_public_api(self):
        cases = {
            WORKDAY: ('workday', WORKDAY_API),
            WORKDAY.replace('/en-US', ''): ('workday', WORKDAY_API),
            ASHBY: ('ashby', ASHBY_API),
            ASHBY + '/application?utm_source=fixture': ('ashby', ASHBY_API),
            LEVER: ('lever', LEVER_API),
            LEVER + '/apply': ('lever', LEVER_API),
            LEVER.replace('jobs.lever.co', 'jobs.eu.lever.co'): ('lever', LEVER_API.replace('api.lever.co', 'api.eu.lever.co')),
            WORKABLE: ('workable', WORKABLE_API),
            WORKABLE + 'apply/': ('workable', WORKABLE_API),
        }
        for url, (provider, api) in cases.items():
            with self.subTest(url=url):
                target = self.postings.target(url)
                self.assertEqual((target['provider'], target['api_url'].split('?', 1)[0]), (provider, api))

    def test_ashby_target_names_the_posting_id(self):
        self.assertEqual(self.postings.target(ASHBY + '/application')['posting_id'],
                         '11111111-1111-4111-8111-111111111111')

    def test_other_links_are_not_posting_targets(self):
        for url in ('https://example.com/careers/1', 'https://jobs.lever.co/example',
                    'https://jobs.ashbyhq.com/example', 'https://apply.workable.com/example/',
                    'https://example.wd5.myworkdayjobs.com/ExampleCareers', 'http://jobs.lever.co/example/1',
                    'https://jobs.lever.co.evil.example/example/44444444-4444-4444-8444-444444444444',
                    'https://boards.greenhouse.io/example/jobs/1', 'not a link', ''):
            with self.subTest(url=url):
                self.assertIsNone(self.postings.target(url))

    def test_workable_short_link_needs_its_redirect(self):
        target = self.postings.target(WORKABLE_SHORT)
        self.assertEqual((target['provider'], target['posting_id'], target['api_url']), ('workable', 'AB12CD34EF', None))


class ReadPosting(unittest.TestCase):
    def setUp(self):
        self.postings = engines.load('employer_postings')
        self.wait = Mock()

    def read(self, url, api, **kwargs):
        kwargs.setdefault('wait', self.wait)
        return self.postings.read(url, api, DAY, **kwargs)

    def test_each_provider_gives_date_title_place_remote_and_apply_link(self):
        expected = {
            WORKDAY: dict(provider='workday', date_source='workday', posted_on='2026-12-01',
                          title='Agent Workflow Engineer', remote=True,
                          apply_url=fixture('workday_posting.json')['jobPostingInfo']['externalUrl'] + '/apply'),
            ASHBY: dict(provider='ashby', date_source='ashby', posted_on='2026-12-03',
                        title='Agent Platform Engineer', remote=True, apply_url=ASHBY + '/application'),
            LEVER: dict(provider='lever', date_source='lever', posted_on='2026-12-04',
                        title='Agent Reliability Engineer', remote=True, apply_url=LEVER + '/apply'),
            WORKABLE: dict(provider='workable', date_source=engines.search.workable.SOURCE, posted_on='2026-12-02',
                           title='Agent Systems Engineer - EMEA Remote', remote=True,
                           apply_url=WORKABLE.rstrip('/') + '/apply'),
        }
        for url, fields in expected.items():
            with self.subTest(url=url):
                result = self.read(url, Api(answers()), company='Example Labs')
                self.assertEqual(result['state'], 'open', result)
                job = result['job']
                self.assertIs(job['open'], True)
                for key, value in fields.items():
                    self.assertEqual(job[key], value, key)
                self.assertTrue(job['place_text'])
                self.assertTrue(job['link'].startswith('https://'))
                self.assertEqual(job['company'], 'Example Labs')
                self.assertIn('AI agent workflows', job['description'])

    def test_place_text_comes_from_the_employer(self):
        self.assertIn('Portugal', self.read(LEVER, Api(answers()))['job']['place_text'])
        self.assertIn('Portugal', self.read(WORKABLE, Api(answers()))['job']['place_text'])
        self.assertIn('Santa Clara', self.read(WORKDAY, Api(answers()))['job']['place_text'])

    def test_missing_or_bad_date_stays_unknown(self):
        self.assertEqual(self.read(ASHBY_UNDATED, Api(answers()))['job']['posted_on'], '')
        lever = fixture('lever_posting.json')
        lever['createdAt'] = 'yesterday'
        self.assertEqual(self.read(LEVER, Api({LEVER_API: lever}))['job']['posted_on'], '')
        workday = fixture('workday_posting.json')
        workday['jobPostingInfo'].pop('startDate')
        job = self.read(WORKDAY, Api({WORKDAY_API: workday}))['job']
        self.assertEqual(job['posted_on'], '')  # "Posted 7 Days Ago" is a label, not the employer's date

    def test_ashby_board_is_read_once_per_run_and_matched_by_id(self):
        api, cache = Api(answers()), {}
        for url in (ASHBY, ASHBY_OLD, ASHBY_UNDATED):
            self.assertEqual(self.read(url, api, cache=cache)['state'], 'open')
        self.assertEqual(sum(1 for call in api.calls if call.startswith(ASHBY_API)), 1)
        self.assertEqual(self.read(ASHBY_OLD, api, cache=cache)['job']['posted_on'], '2026-10-01')

    def test_removed_postings_are_closed(self):
        workday_missing = http_error(WORKDAY_API, 404)
        cases = {WORKDAY: Api({WORKDAY_API: workday_missing}),
                 LEVER: Api({}), WORKABLE: Api({WORKABLE_API: http_error(WORKABLE_API, 404)})}
        for url, api in cases.items():
            with self.subTest(url=url):
                result = self.read(url, api)
                self.assertEqual(result['state'], 'closed', result)
        unpublished = fixture('workable_posting.json')
        unpublished['state'] = 'archived'
        self.assertEqual(self.read(WORKABLE, Api({WORKABLE_API: unpublished}))['state'], 'closed')
        stopped = fixture('workday_posting.json')
        stopped['jobPostingInfo']['canApply'] = False
        self.assertEqual(self.read(WORKDAY, Api({WORKDAY_API: stopped}))['state'], 'closed')

    def test_ashby_posting_missing_from_the_public_list_stays_unread(self):
        # The public Ashby list leaves out unlisted postings, so a missing row is not proof it closed.
        result = self.read(ASHBY_GONE, Api(answers()))
        self.assertEqual((result['state'], result['job']), ('unread', None))

    def test_unexpected_errors_stay_unread(self):
        for error in (KeyError('x'), TypeError('x'), AttributeError('x'), RuntimeError('x')):
            with self.subTest(error=type(error).__name__):
                self.assertEqual(self.read(LEVER, Api({LEVER_API: error}))['state'], 'unread')

    def test_rate_limit_waits_as_asked_and_retries_once(self):
        api = Api({WORKDAY_API: [http_error(WORKDAY_API, 429, '3'), fixture('workday_posting.json')]})
        result = self.read(WORKDAY, api)
        self.assertEqual(result['state'], 'open')
        self.wait.assert_called_once_with(3.0)
        self.assertEqual(len(api.calls), 2)

    def test_second_rate_limit_or_long_wait_leaves_it_unread(self):
        api = Api({WORKDAY_API: [http_error(WORKDAY_API, 429, '1'), http_error(WORKDAY_API, 429, '1')]})
        result = self.read(WORKDAY, api)
        self.assertEqual((result['state'], result['status']), ('unread', 429))
        self.assertIn('slow down', result['reason'])
        self.assertEqual(len(api.calls), 2)
        self.wait.reset_mock()
        api = Api({WORKDAY_API: http_error(WORKDAY_API, 429, '3600')})
        result = self.read(WORKDAY, api)
        self.assertEqual((result['state'], len(api.calls)), ('unread', 1))
        self.wait.assert_not_called()

    def test_timeout_is_retried_once(self):
        for error in (TimeoutError('slow'), URLError(TimeoutError('slow'))):
            with self.subTest(error=type(error).__name__):
                api = Api({LEVER_API: [error, fixture('lever_posting.json')]})
                self.assertEqual(self.read(LEVER, api)['state'], 'open')
                self.assertEqual(len(api.calls), 2)
        api = Api({LEVER_API: TimeoutError('slow')})
        result = self.read(LEVER, api)
        self.assertEqual((result['state'], len(api.calls)), ('unread', 2))
        self.assertIn('timed out', result['reason'])

    def test_server_errors_and_bad_answers_stay_unread(self):
        for answer in (http_error(LEVER_API, 503), http_error(LEVER_API, 403), ['not', 'a', 'posting'],
                       {'id': 'x'}, ValueError('bad json'), OSError('reset')):
            with self.subTest(answer=answer):
                self.assertEqual(self.read(LEVER, Api({LEVER_API: answer}))['state'], 'unread')

    def test_workable_short_link_follows_one_redirect_on_the_same_host(self):
        resolve = Mock(return_value=WORKABLE.rstrip('/'))
        result = self.read(WORKABLE_SHORT, Api(answers()), resolve=resolve)
        self.assertEqual(result['state'], 'open')
        resolve.assert_called_once_with(WORKABLE_SHORT)
        closed = self.read(WORKABLE_SHORT, Api(answers()),
                           resolve=Mock(return_value='https://apply.workable.com/example/?not_found=true'))
        self.assertEqual(closed['state'], 'closed')
        for elsewhere in ('https://evil.example/example/j/AB12CD34EF', None,
                          'https://apply.workable.com/example/j/ZZ99ZZ99ZZ'):
            with self.subTest(elsewhere=elsewhere):
                self.assertEqual(self.read(WORKABLE_SHORT, Api(answers()),
                                           resolve=Mock(return_value=elsewhere))['state'], 'unread')
        self.assertEqual(self.read(WORKABLE_SHORT, Api(answers()))['state'], 'unread')

    def test_dates_feed_the_fourteen_day_rule(self):
        profile = load('test_search_profile').minimal()
        facts = engines.search.posting_facts
        old = self.read(ASHBY_OLD, Api(answers()), company='Example Labs')['job']
        self.assertIn('older than', facts(profile, dict(old, first_seen=DAY.isoformat()), DAY))
        undated = self.read(ASHBY_UNDATED, Api(answers()), company='Example Labs')['job']
        self.assertEqual(facts(profile, dict(undated, first_seen=DAY.isoformat()), DAY),
                         'The employer posting date could not be confirmed.')
        for url in (WORKDAY, ASHBY, LEVER, WORKABLE):
            with self.subTest(url=url):
                job = self.read(url, Api(answers()), company='Example Labs')['job']
                reason = facts(profile, dict(job, first_seen=DAY.isoformat()), DAY)
                self.assertNotIn(reason, ('The posting could not be confirmed open.',
                                          'The employer posting date could not be confirmed.'))
                self.assertNotIn('older than', reason)


def completed(rows):
    output = [dict(type='web_search_call', id='ws_0'),
              dict(type='message', content=[dict(type='output_text', text=json.dumps(rows))])]
    event = dict(type='response.completed', response=dict(output=output, usage=dict(input_tokens=10, output_tokens=10)))
    return 200, 'event: response.completed\ndata: ' + json.dumps(event) + '\n\n'


class AgentLinks(unittest.TestCase):
    """The Dec 4 copy run lost these links because their HTML pages could not be read."""

    def setUp(self):
        self.enterContext(patch('shutil.which', return_value=None))
        self.enterContext(patch('time.sleep'))
        self.root = Path(self.enterContext(TemporaryDirectory()))
        (self.root / 'work').mkdir()
        self.queue = self.root / 'work' / 'search-backlog.sqlite3'
        self.profile = load('test_search_profile').minimal()
        self.profile.update(id='fixture-chq6')
        self.profile['search']['companies'] = []
        self.settings = {name: {'enabled': name in ('agent_search', 'careers_page')} for name in engines.NAMES}
        self.settings['agent_search'] = {'enabled': True}
        self.http = Mock()
        store = engines.load('agent_search').auth.Store(self.root, self.profile['id'], http=self.http)
        store.set_key('sk-fixture-chq6-0000')

    def search(self, urls, api, page):
        self.http.return_value = completed([dict(url=url, title='Agent role', company='Example Labs',
                                                 reason='Matches the agent lane.') for url in urls])
        batches = engines.find(self.profile, dict(queries=[], employers=[], filters=[]), DAY, self.queue,
                               self.settings, api=api, page=page, profile_root=self.root, agent_http=self.http,
                               usage=self.root / 'work' / 'ai-usage.sqlite3', run_id='chq6')
        return batches, next(row for row in batches if row[0] == 'agent_search')

    def unreadable_pages(self, url):
        if 'myworkdayjobs' in url:
            return 429, 'text/html', ''
        if 'ashbyhq' in url:
            return None  # above the page size limit
        if 'lever' in url:
            raise TimeoutError('page timed out')
        return 200, 'text/html', '<html><body>Open roles</body></html>', 'https://apply.workable.com/example/?not_found=true'

    def test_links_whose_pages_fail_are_confirmed_from_the_employer_api(self):
        api = Api(dict(answers(), **{WORKDAY_API: [http_error(WORKDAY_API, 429, '1'), fixture('workday_posting.json')],
                                     LEVER_API: [TimeoutError('slow'), fixture('lever_posting.json')]}))
        page = Mock(side_effect=self.unreadable_pages)
        _, (_, _, jobs, _, _) = self.search([WORKDAY, ASHBY, LEVER, WORKABLE], api, page)
        found = {job['provider']: job for job in jobs}
        self.assertEqual(set(found), {'workday', 'ashby', 'lever', 'workable'})
        for job in jobs:
            self.assertIs(job['open'], True)
            self.assertEqual(job['agent_reason'], 'Matches the agent lane.')
            self.assertTrue(job['posted_on'])
        self.assertEqual(found['lever']['posted_on'], '2026-12-04')
        self.assertEqual(found['workday']['posted_on'], '2026-12-01')
        # The HTML page is not needed when the employer API answered.
        self.assertEqual(page.call_count, 0)

    def test_a_removed_posting_is_not_kept_and_its_host_stays_usable(self):
        api = Api(dict(answers(), **{WORKDAY_API: http_error(WORKDAY_API, 404),
                                     WORKDAY_API_2: fixture('workday_posting.json')}))
        batches, (_, _, jobs, _, _) = self.search([WORKDAY, WORKDAY_2, LEVER], api,
                                                  Mock(side_effect=self.unreadable_pages))
        self.assertEqual(sorted(job['provider'] for job in jobs if job.get('open')), ['lever', 'workday'])
        self.assertIn(WORKDAY_API_2, api.calls)
        self.assertNotIn(WORKDAY_HOST, [row[1] for row in batches if row[0] == 'careers_page'])

    def test_rate_limit_does_not_block_the_host_for_other_postings(self):
        api = Api(dict(answers(), **{WORKDAY_API: http_error(WORKDAY_API, 429, '1'),
                                     WORKDAY_API_2: fixture('workday_posting.json')}))
        batches, (_, _, jobs, _, _) = self.search([WORKDAY, WORKDAY_2], api, Mock(return_value=(404, '', '')))
        self.assertEqual(api.calls.count(WORKDAY_API), 2)
        self.assertIn(WORKDAY_API_2, api.calls)
        self.assertEqual([job['provider'] for job in jobs if job.get('open')], ['workday'])
        self.assertNotIn(WORKDAY_HOST, [row[1] for row in batches if row[0] == 'careers_page'])

    def test_each_posting_is_listed_once(self):
        api = Api(answers())
        _, (_, _, jobs, _, _) = self.search([WORKDAY, ASHBY, LEVER, WORKABLE], api, Mock(return_value=(404, '', '')))
        self.assertEqual(len(jobs), 4)

    def test_unread_api_falls_back_to_the_page_reader(self):
        posting = {'@type': 'JobPosting', 'title': 'Agent Reliability Engineer',
                   'hiringOrganization': {'name': 'Example Labs'}, 'datePosted': '2026-12-04',
                   'jobLocation': {'address': {'addressCountry': 'Portugal'}}, 'url': LEVER}
        page = Mock(return_value=(200, 'text/html',
                                  '<script type="application/ld+json">' + json.dumps(posting) + '</script>'))
        for answer in (http_error(LEVER_API, 503), KeyError('surprise')):
            with self.subTest(answer=type(answer).__name__):
                page.reset_mock()
                batches, (_, _, jobs, _, _) = self.search([LEVER], Api({LEVER_API: answer}), page)
                page.assert_any_call(LEVER)
                self.assertEqual([job['link'] for job in jobs if job.get('open')], [LEVER])
                careers = ' '.join(row[4] for row in batches if row[0] == 'careers_page')
                self.assertNotIn('employer API', careers)  # the page answered, so no read problem is shown

    def test_a_host_that_timed_out_is_not_asked_again_this_run(self):
        lever_2 = LEVER.replace('44444444-4444-4444-8444-444444444444', '55555555-5555-4555-8555-555555555555')
        api = Api({LEVER_API: TimeoutError('slow')})
        page = Mock(return_value=(404, '', ''))
        self.search([LEVER, lever_2], api, page)
        self.assertEqual(sum(1 for call in api.calls if call.startswith('https://api.lever.co/v0/postings/example/')
                             and call.count('/') == 6), 2)
        page.assert_any_call(lever_2)

    def test_a_bot_check_answer_blocks_the_host(self):
        api = Api({WORKDAY_API: engines.SiteBlocked(engines.SITE_BLOCKED)})
        page = Mock(return_value=(404, '', ''))
        batches, _ = self.search([WORKDAY], api, page)
        self.assertIn(WORKDAY_HOST, [row[1] for row in batches if row[0] == 'careers_page'])
        self.assertNotIn(call(WORKDAY), page.call_args_list)

    def test_unsupported_links_still_use_the_page_reader(self):
        page = Mock(return_value=(404, '', ''))
        self.search(['https://careers.example.org/jobs/1'], Api({}), page)
        page.assert_called_with('https://careers.example.org/jobs/1')


if __name__ == '__main__':
    unittest.main()
