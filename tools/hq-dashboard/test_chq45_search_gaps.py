from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta
from email.message import Message
import importlib.util
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

import openpyxl


HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('fixtures', HERE / 'test_lead_query_regressions.py')
fixtures = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixtures)
DAY, engines, shadow = fixtures.DAY, fixtures.engines, fixtures.shadow
DATA = HERE / 'fixtures' / 'chq45'


def recorded(name):
    content = (DATA / name).read_bytes()
    return json.loads(content) if name.endswith('.json') else content


class SearchGaps(TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.root = Path(folder)
        self.queue = self.root / 'queue.sqlite3'
        self.profile = fixtures.load('test_search_profile').minimal()
        self.profile['goals']['lanes'][0].update(titles=['Data Analyst'], duties=[])
        self.profile['work_rules'].update(home_country='Portugal', authorized_countries=['Portugal'],
                                         work_modes=['remote', 'hybrid', 'onsite'])
        self.enterContext(patch('socket.create_connection', side_effect=AssertionError('Unexpected network')))
        self.enterContext(patch('socket.getaddrinfo', side_effect=AssertionError('Unexpected DNS')))

    def settings(self, *sources):
        self.profile['search']['sources'] = list(sources)
        return {name: {'enabled': name in sources} for name in engines.NAMES}

    def test_linkedin_guest_goes_to_review_but_cannot_land_automatically(self):
        def api(method, url, body=None, **kwargs):
            self.assertEqual(method, 'GET')
            self.assertNotIn('Cookie', kwargs.get('headers') or {})
            path = urlsplit(url).path
            if path.endswith('/search'):
                self.assertIn('f_TPR', parse_qs(urlsplit(url).query))
                return (DATA / 'linkedin-search.html').read_bytes()
            self.assertTrue(path.endswith('/jobPosting/10001'), path)
            return (DATA / 'linkedin-detail.html').read_bytes()

        batches = engines.find(self.profile, fixtures.plan(), DAY, self.queue,
                               self.settings('linkedin_guest'), api=api)
        xlsx = self.root / 'applications-tracker.xlsx'
        workbook = openpyxl.Workbook()
        workbook.active.title = 'Jobs'
        workbook.active.append(shadow.landing.HEADER)
        workbook.save(xlsx)
        workbook.close()
        self.assertTrue(shadow.landing.store.migrate(xlsx, apply=True)['ok'])
        tracker = xlsx.with_suffix('.sqlite3')
        self.assertEqual(shadow.enqueue(self.profile, DAY, self.queue, tracker, batches), 1)
        row, = shadow.review(self.queue, self.profile['id'], DAY, self.profile)['jobs']
        self.assertEqual((row['date_source'], row['date_confirmed'], row['date_note']),
                         ('linkedin', False, 'Date not confirmed by employer'))
        job, = [job for source, _, jobs, _, _ in batches if source == 'linkedin_guest' for job in jobs]
        self.assertIn('date', engines.search.posting_facts(self.profile, job, DAY))
        landing = shadow.landing
        storage = Mock()
        with self.assertRaisesRegex(ValueError, 'employer'):
            landing.land_jobs(storage, {'metadata': {}, 'landing': [job]}, DAY)
        storage.db.execute.assert_not_called()
        with closing(sqlite3.connect(tracker)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM jobs').fetchone()[0], 0)
        shadow.answer_review(self.queue, self.profile['id'], [row['identity']], 'yes', xlsx=xlsx,
                             profile=self.profile, now=datetime.combine(DAY, datetime.min.time()))
        with closing(sqlite3.connect(tracker)) as db:
            self.assertEqual(db.execute('SELECT link FROM jobs').fetchall(), [(job['link'],)])

    def test_guest_stops_after_first_rate_limit(self):
        for status in (429, 999):
            with self.subTest(status=status):
                api = Mock(side_effect=HTTPError('https://www.linkedin.com/', status, '', {}, None))
                batches = engines.find(self.profile, fixtures.plan(), DAY, self.queue,
                                       self.settings('linkedin_guest'), api=api)
                row, = [batch for batch in batches if batch[0] == 'linkedin_guest']
                self.assertIn(str(status), row[-1])
                self.assertEqual(api.call_count, 1)
        api = Mock(return_value=b'<form action="/login"><input type="password"></form>')
        batches = engines.find(self.profile, fixtures.plan(), DAY, self.queue,
                               self.settings('linkedin_guest'), api=api)
        self.assertIn('requires sign-in', next(batch[-1] for batch in batches if batch[0] == 'linkedin_guest'))
        self.assertEqual(api.call_count, 1)

    def test_alert_requires_an_explicit_date_and_place(self):
        settings = self.settings('linkedin')
        path = self.root / 'alerts.eml'
        settings['linkedin']['path'] = str(path)
        path.write_text('Subject: Job alert\nContent-Type: text/plain\n\n'
                        'Title: Data Analyst\nCompany: Example Workshop\nLocation: Portugal\n'
                        'Posted on: December 4, 2026\nhttps://www.linkedin.com/jobs/view/10001\n'
                        'Title: Data Analyst\nCompany: Example Studio\nLocation: Portugal\n'
                        '3 days ago\nhttps://www.linkedin.com/jobs/view/10002\n', encoding='utf-8')
        api = Mock(side_effect=AssertionError('Alert export must be local'))
        batches = engines.find(self.profile, fixtures.plan(), DAY, self.queue, settings, api=api)
        self.assertEqual(shadow.enqueue(self.profile, DAY, self.queue, None, batches), 1)
        review = shadow.review(self.queue, self.profile['id'], DAY, self.profile)
        row, = review['jobs']
        self.assertEqual((row['posted_on'], row['date_source']), ('2026-12-04', 'linkedin'))
        self.assertEqual(review['filtered_out'][0]['reason'], engines.NOT_CONFIRMED)
        api.assert_not_called()

    def test_careers_page_uses_only_absolute_publication_dates(self):
        url = 'https://example-workshop.invalid/jobs/data-analyst'
        markup = '''<script type="application/ld+json">
        {"@type":"JobPosting","title":"Data Analyst","hiringOrganization":{"name":"Example Workshop"}}
        </script>'''
        for date_markup, expected in (
                ('<time datetime="2026-12-04">Yesterday</time>', '2026-12-04'),
                ('<p>Publicado: <span>4 Dic 2026</span></p>', '2026-12-04'),
                ('<p>Posted on 3 days ago</p>', '')):
            with self.subTest(date_markup=date_markup):
                jobs, *_ = engines.careers.read(lambda url: (200, 'text/html', markup + date_markup),
                                                [url], DAY, languages=('en', 'es'))
                self.assertEqual(jobs[0]['posted_on'], expected)

    def test_new_board_urls(self):
        for provider, url in (
            ('oracle', 'https://example.fa.ocs.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1/job/101'),
            ('cornerstone', 'https://example.csod.com/ux/ats/careersite/2/home/requisition/101'),
            ('amazon', 'https://www.amazon.jobs/en/jobs/101/data-analyst'),
        ):
            with self.subTest(provider=provider):
                self.assertEqual(engines.careers.board_for(url)['provider'], provider)
                self.assertEqual(engines.load('employer_postings').target(url)['provider'], provider)

    def test_getonbrd_reads_publication_and_market(self):
        listing = recorded('getonbrd.json')
        reader = engines.load('getonbrd')
        company = {'data': {'attributes': {'name': 'Example Workshop'}}}
        jobs = list(reader.read(Mock(side_effect=[listing, company]), [dict(words='analista', place='Uruguay')],
                                {}, origin=engines.capabilities.GETONBRD_ORIGIN))
        self.assertEqual(jobs[0]['posted_on'], '2026-12-04')
        self.assertEqual(jobs[0]['company'], 'Example Workshop')

    def test_getonbrd_accepts_numeric_company_ids(self):
        # The live API returns the company id as a number.
        listing = recorded('getonbrd.json')
        listing['data'][0]['attributes']['company']['data']['id'] = 4821
        fetch = Mock(side_effect=[listing, {'data': {'attributes': {'name': 'Example Workshop'}}}])
        jobs = list(engines.load('getonbrd').read(fetch, [dict(words='analista', place='Uruguay')],
                                                  {}, origin=engines.capabilities.GETONBRD_ORIGIN))
        self.assertEqual(jobs[0]['company'], 'Example Workshop')
        self.assertTrue(fetch.call_args_list[1].args[1].endswith('/api/v0/companies/4821'))

    def test_latam_sources_feed_the_review_queue(self):
        self.profile['work_rules'].update(home_country='Colombia', authorized_countries=['Colombia'],
                                         work_modes=['remote', 'onsite'], remote_regions=['Latin America'])
        self.profile['goals']['lanes'][0]['titles'] = ['Analista de datos']
        self.profile['search']['posting_languages'] = ['es']
        settings = self.settings('elempleo', 'getonbrd')

        def api(method, url, body=None, **kwargs):
            self.assertEqual(method, 'GET')
            target = urlsplit(url)
            if target.hostname == 'www.elempleo.com':
                fixture = 'elempleo-detail.html' if '/ofertas-trabajo/' in target.path else 'elempleo-list.html'
                return recorded(fixture)
            self.assertEqual(target.hostname, 'www.getonbrd.com')
            if '/companies/' in target.path:
                return {'data': {'attributes': {'name': 'Example Studio'}}}
            response = recorded('getonbrd.json')
            response['data'][0]['attributes'].update(countries=['Remote'], remote=True, remote_zone='Latin America')
            return response

        batches = engines.find(self.profile, fixtures.plan(), DAY, self.queue, settings, api=api)
        self.assertEqual(shadow.enqueue(self.profile, DAY, self.queue, None, batches), 2)
        jobs = shadow.review(self.queue, self.profile['id'], DAY, self.profile)['jobs']
        self.assertEqual({(row['date_source'], row['date_confirmed'], row['date_note']) for row in jobs},
                         {(name, False, 'Date not confirmed by employer') for name in ('elempleo', 'getonbrd')})

    def test_elempleo_legacy_detail_has_date_location_and_company(self):
        adapter = engines.load('elempleo')
        job = adapter.legacy_posting(recorded('elempleo-legacy-detail.html'),
                                     'https://www.elempleo.com/cr/ofertas-trabajo/analista/101',
                                     'Colombia', engines.careers, ('es',))
        self.assertEqual((job['title'], job['company'], job['place_text'], job['posted_on']),
                         ('Analista de datos', 'Example Workshop', 'Ciudad Ejemplo', '2026-12-04'))

    def test_employer_posting_wins_over_newer_linkedin_date(self):
        source = 'https://www.linkedin.com/jobs/view/10001'
        employer = 'https://example-workshop.invalid/jobs/101'
        confirmed = dict(title='Data Analyst', company='Example Workshop', link=employer, posting_id='101',
                         open=True, place_text='Portugal', posted_on='2026-12-02', remote=False,
                         provider='greenhouse', date_source='greenhouse', description='Prepare reports.')
        lead = dict(confirmed, url=source, posted_on=DAY.isoformat())
        with patch.object(engines.load('linkedin_guest'), 'read', return_value=[lead]):
            batches = engines.find(self.profile, fixtures.plan(), DAY, self.queue,
                                   self.settings('linkedin_guest'), confirmed_boards=[confirmed])
        self.assertEqual(shadow.enqueue(self.profile, DAY, self.queue, None, batches), 1)
        row, = shadow.review(self.queue, self.profile['id'], DAY, self.profile)['jobs']
        self.assertEqual((row['link'], row['posted_on'], row['source_link']), (employer, '2026-12-02', source))

    def employer_fixtures(self):
        return {
            'successfactors': 'https://careers.example-workshop.invalid/job/data-analyst/101/',
            'oracle': 'https://example.fa.ocs.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1/job/101',
            'cornerstone': 'https://example.csod.com/ux/ats/careersite/2/home/requisition/101',
            'amazon': 'https://www.amazon.jobs/en/jobs/101/data-analyst',
        }

    def employer_api(self, method, url, body=None, *, headers=None, **kwargs):
        target = urlsplit(url)
        path = target.path
        if target.hostname == 'www.amazon.jobs' and path == '/en/search.json':
            self.assertEqual(method, 'GET')
            return recorded('amazon-board.json')
        if path == '/services/rss/job/':
            return recorded('successfactors-search.xml')
        if target.hostname == 'careers.example-workshop.invalid' and path.endswith('/101/'):
            return recorded('successfactors-detail.html')
        if path.endswith('recruitingCEJobRequisitions'):
            self.assertTrue(parse_qs(target.query)['finder'][0].startswith('findReqs;siteNumber=CX_1'))
            return recorded('oracle-board.json')
        if path.endswith('recruitingCEJobRequisitionDetails'):
            self.assertEqual(parse_qs(target.query)['finder'], ['ById;Id=101,siteNumber=CX_1'])
            return recorded('oracle-detail.json')
        if path.endswith('/2/home'):
            self.assertFalse((headers or {}).get('Authorization'))
            return recorded('cornerstone-site.html')
        self.assertEqual((headers or {}).get('Authorization'), 'Bearer fixture-placeholder')
        if path == '/rec-job-search/external/jobs':
            self.assertEqual((method, body['careerSitePageId']), ('POST', 2))
            return recorded('cornerstone-board.json')
        if path.endswith('/v1/requisition/101'):
            return recorded('cornerstone-postings.json')
        if path.endswith('/101/jobDetails'):
            return recorded('cornerstone-detail.json')
        self.fail(f'Unmatched request {method} {url}')

    def test_new_employer_readers_supply_absolute_dates(self):
        for provider, url in self.employer_fixtures().items():
            with self.subTest(provider=provider):
                page = recorded('successfactors-detail.html').decode() if provider == 'successfactors' else ''
                board = dict(engines.careers.board_for(url, page), label='Example Workshop')
                jobs, count = engines.extra_rows(board, [dict(words='Data Analyst', place='Portugal')],
                                                 self.employer_api, DAY)
                self.assertEqual(count, 1)
                reading = engines.load('employer_postings').read(url, self.employer_api, DAY, company='Example Workshop')
                self.assertEqual(reading['state'], 'open', reading)
                for job in (jobs[0], reading['job']):
                    self.assertEqual((job['date_source'], job['posted_on'], job['open']),
                                     (provider, '2026-12-04', True))
                    self.assertEqual(shadow.fact_reason(self.profile, job, DAY), '')

    def test_unlisted_employer_readers_discover_the_board_from_a_lead_url(self):
        self.profile['search']['companies'] = []
        settings = self.settings('getonbrd', 'careers_page')
        for provider, url in self.employer_fixtures().items():
            with self.subTest(provider=provider):
                lead = dict(url='https://www.getonbrd.com/jobs/data/example-workshop', employer_url=url,
                            title='Data Analyst', company='Example Workshop', place_text='Portugal',
                            posted_on=DAY.isoformat(), remote=False)

                def page(link):
                    self.assertEqual(link, url)
                    payload = recorded('successfactors-detail.html').decode() if provider == 'successfactors' else ''
                    return (200, 'text/html', payload, link)

                def api(method, link, body=None, **kwargs):
                    path = urlsplit(link).path
                    if path.startswith(('/v1/boards/', '/posting-api/job-board/', '/v0/postings/',
                                        '/v1/companies/', '/api/accounts/')):
                        raise HTTPError(link, 404, '', {}, None)
                    if provider != 'amazon' and urlsplit(link).hostname == 'www.amazon.jobs':
                        return {'jobs': []}
                    return self.employer_api(method, link, body, **kwargs)

                with patch.object(engines.load('getonbrd'), 'read', return_value=[lead]):
                    batches = engines.find(self.profile, fixtures.plan(), DAY, self.root / (provider + '.sqlite3'),
                                           settings, api=api, page=page)
                jobs = [job for source, _, jobs, _, _ in batches if source == 'getonbrd' for job in jobs]
                self.assertEqual({(job['provider'], job['posted_on']) for job in jobs}, {(provider, '2026-12-04')})

    def test_workday_posting_lead_discovers_and_reads_the_unlisted_board(self):
        self.profile['search'].update(companies=[], workday_page_pause_seconds=0)
        settings = self.settings('getonbrd', 'careers_page')
        url = 'https://example.wd1.myworkdayjobs.com/Careers/job/data-analyst_R101'
        lead = dict(url='https://www.getonbrd.com/jobs/data/example-workshop', employer_url=url,
                    title='Data Analyst', company='Example Workshop', place_text='Portugal', posted_on=DAY.isoformat())
        requests = []

        def api(method, url, body=None, **kwargs):
            parsed = urlsplit(url)
            if parsed.hostname == 'www.amazon.jobs':
                return {'jobs': []}
            if parsed.hostname != 'example.wd1.myworkdayjobs.com':
                raise HTTPError(url, 404, '', {}, None)
            requests.append((method, parsed.path))
            if method == 'POST':
                return {'total': 1, 'jobPostings': [
                    dict(title='Data Analyst', externalPath='/job/data-analyst_R101',
                         locationsText='Portugal', postedOn='Posted 2 Days Ago')]}
            return {'jobPostingInfo': {'jobReqId': 'R101', 'location': 'Portugal', 'startDate': '2026-12-04'}}

        with patch.object(engines.load('getonbrd'), 'read', return_value=[lead]):
            batches = engines.find(self.profile, fixtures.plan(), DAY, self.queue, settings, api=api,
                                   page=lambda _: (200, 'text/html', ''))
        jobs = [job for source, _, jobs, _, _ in batches if source == 'getonbrd' for job in jobs]
        self.assertEqual([(job['date_source'], job['posted_on']) for job in jobs], [('workday', '2026-12-04')])
        self.assertEqual(requests, [('POST', '/wday/cxs/example/Careers/jobs'),
                                    ('GET', '/wday/cxs/example/Careers/job/data-analyst_R101')])

    def test_existing_ats_boards_can_be_found_from_an_unlisted_employer_lead(self):
        self.profile['search']['companies'] = []
        settings = self.settings('getonbrd', 'careers_page')
        urls = {
            'greenhouse': 'https://boards.greenhouse.io/example-workshop/jobs/101',
            'lever': 'https://jobs.lever.co/example-workshop/101',
            'ashby': 'https://jobs.ashbyhq.com/example-workshop/11111111-2222-4333-8444-555555555555',
            'workable': 'https://apply.workable.com/example-workshop/j/101/',
            'smartrecruiters': 'https://jobs.smartrecruiters.com/example-workshop/101',
        }
        title = 'Data Analyst'
        posted = '2026-12-04'
        results = {
            'greenhouse': ('boards-api.greenhouse.io', {'jobs': [
                dict(title=title, first_published=posted, absolute_url=urls['greenhouse'],
                     location={'name': 'Portugal'}, id=101)]}),
            'lever': ('api.lever.co', [
                dict(text=title, createdAt=1796342400000, hostedUrl=urls['lever'],
                     categories={'location': 'Portugal'}, id='101')]),
            'ashby': ('api.ashbyhq.com', {'jobs': [
                dict(title=title, publishedAt=posted, jobUrl=urls['ashby'], location='Portugal', id='101')]}),
            'workable': ('www.workable.com', {'jobs': [
                dict(title=title, published_on=posted, url=urls['workable'], location={'country': 'Portugal'}, id=101)]}),
            'smartrecruiters': ('api.smartrecruiters.com', {'content': [
                dict(name=title, releasedDate=posted, postingUrl=urls['smartrecruiters'],
                     location={'country': 'Portugal'}, id='101')]}),
        }
        for provider, url in urls.items():
            with self.subTest(provider=provider):
                endpoint, answer = results[provider]
                lead = dict(url='https://www.getonbrd.com/jobs/data/101', employer_url=url,
                            title=title, company='Example Workshop', place_text='Portugal', posted_on=DAY.isoformat())

                def api(method, url, body=None, **kwargs):
                    target = urlsplit(url)
                    if target.hostname == 'www.amazon.jobs':
                        return {'jobs': []}
                    if target.hostname == endpoint and 'example-workshop' in target.path:
                        return answer
                    raise HTTPError(url, 404, '', {}, None)

                with patch.object(engines.load('getonbrd'), 'read', return_value=[lead]):
                    batches = engines.find(self.profile, fixtures.plan(), DAY, self.root / (provider + '.sqlite3'),
                                           settings, api=api, page=lambda _: (200, 'text/html', ''))
                jobs = [job for source, _, jobs, _, _ in batches if source == 'getonbrd' for job in jobs]
                self.assertEqual([(job['provider'], job['posted_on']) for job in jobs], [(provider, posted)])

    def test_amazon_reads_profile_places_without_a_search_plan(self):
        self.profile['search']['companies'] = []
        lookups = []

        def api(method, url, body=None, **kwargs):
            parsed = urlsplit(url)
            self.assertEqual((method, parsed.hostname, parsed.path), ('GET', 'www.amazon.jobs', '/en/search.json'))
            lookups.append(parse_qs(parsed.query)['loc_query'][0])
            return recorded('amazon-board.json')

        results = engines.find(self.profile, fixtures.plan(), DAY, self.queue, self.settings('careers_page'),
                               api=api)
        self.assertIn('Portugal', lookups)
        self.assertTrue(any(job['date_source'] == 'amazon' for _, _, jobs, _, _ in results for job in jobs))

    def test_discovery_prioritizes_fresh_lane_lead_and_tries_hyphenation(self):
        settings = self.settings('linkedin_guest', 'careers_page')
        module = engines.load('linkedin_guest')
        hits = [dict(url=f'https://www.linkedin.com/jobs/view/{n}', title='Data Analyst',
                     company=f'Old Workshop {n}', posted_on='2026-10-01') for n in range(35)]
        hits.append(dict(url='https://www.linkedin.com/jobs/view/10001', title='Data Analyst',
                         company='Example Workshop', posted_on=DAY.isoformat(), place_text='Portugal'))
        visited = []

        def api(method, url, body=None, **kwargs):
            visited.append(urlsplit(url).path)
            return {'jobs': [], 'content': []}

        with patch.object(module, 'read', return_value=hits):
            engines.find(self.profile, fixtures.plan(), DAY, self.queue, settings, api=api,
                         page=Mock(side_effect=AssertionError('Unexpected page')))
        self.assertTrue(any('example-workshop' in path for path in visited))

    def test_workday_large_read_resumes_in_both_runners_after_per_host_request_cap(self):
        for runner in ('review', 'legacy'):
            with self.subTest(runner=runner):
                self.assert_workday_resumes(runner)

    def test_workday_worldwide_pass_has_its_own_cursor(self):
        board = dict(provider='workday', board='example', label='Example Workshop',
                     host='example.wd1.myworkdayjobs.com', site='Careers')
        self.profile['search'].update(companies=[board], workday_page_pause_seconds=0, sources=['workday'])
        listings = [dict(title='Example Clerk', externalPath=f'/job/Clerk_R{n}',
                         locationsText='Portugal', postedOn='Posted 2 Days Ago') for n in range(61)]
        facets = [dict(facetParameter='locationCountry', values=[dict(descriptor='Portugal', id='home')])]

        def fetch(method, url, body):
            self.assertEqual(method, 'POST')
            if body['appliedFacets']:
                return {'total': 1, 'jobPostings': listings[:1], 'facets': facets}
            offset = body['offset']
            return {'total': len(listings), 'jobPostings': listings[offset:offset + 20], 'facets': facets}

        with patch.object(engines.search.preferences.UserPrefs, 'transport', return_value=(0, 4, 12)):
            earlier = engines.search.run(self.profile, fetch, self.queue, DAY, wait=0)['boards'][0]['worldwide']
            later = engines.search.run(self.profile, fetch, self.queue, DAY, wait=0)['boards'][0]['worldwide']
        self.assertEqual((earlier['read'], later['read']), ('partial', 'complete'))
        seen = [row[0] for read in (earlier, later) for row in read['seen']]
        self.assertEqual((len(seen), len(set(seen))), (61, 61))

    def assert_workday_resumes(self, runner):
        self.profile['search'].update(
            companies=[dict(provider='workday', board='example', label='Example Workshop',
                            host='example.wd1.myworkdayjobs.com', site='Careers')],
            workday_page_pause_seconds=0,
        )
        offsets, seen, states = Counter(), Counter(), []
        headers = Message()
        headers['Retry-After'] = '0'

        def api(method, url, body=None, **kwargs):
            self.assertEqual(method, 'POST')
            if body['searchText']:
                return {'total': 0, 'jobPostings': []}
            offset = body['offset']
            offsets[offset] += 1
            if offset in (0, 880) and offsets[offset] == 1:
                raise HTTPError(url, 429, 'Too Many Requests', headers, None)
            rows = [dict(title='Example Clerk', externalPath=f'/job/Clerk_R{n}',
                         locationsText='Portugal', postedOn='Posted 2 Days Ago')
                    for n in range(offset, offset + 20)]
            return {'total': 3200, 'jobPostings': rows}

        settings = self.settings('workday')
        queue = self.root / (runner + '.sqlite3')
        with patch.object(engines.search.preferences.UserPrefs, 'transport', return_value=(0, 24, 12)):
            for i in range(14):
                # Both runners can continue even when several segments run on the same date.
                day = DAY + timedelta(days=i // 2)
                if runner == 'legacy':
                    snapshot = engines.search.run(self.profile, api, queue, day, wait=0)
                    reads = [board for board in snapshot['boards'] if board['provider'] == 'workday']
                    self.assertEqual(snapshot['source_errors'], [])
                else:
                    reads = []
                    engines.find(self.profile, fixtures.plan(), day, queue, settings, api=api, board_reads=reads)
                self.assertEqual(len(reads), 1)
                board, = reads
                states.append(board['read'])
                seen.update(row[0] for row in board['seen'])
                self.assertNotIn('could not', board['reason'])
                if board['read'] == 'partial':
                    self.assertIn('continues next run', board['reason'])
                if board['read'] == 'complete':
                    break
        # Each rate limit now ends that run, so the read needs more runs than when it was retried.
        partial_runs = 8
        self.assertEqual(states, ['partial'] * partial_runs + ['complete'])
        self.assertEqual(len(seen), 3200)
        self.assertEqual(set(seen.values()), {1})


if __name__ == '__main__':
    main()
