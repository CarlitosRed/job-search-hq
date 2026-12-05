import importlib.util
from datetime import date
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit


def load(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


engines = load('search_engines')
DAY = date(2026, 12, 5)
FEED = 'https://www.caferemote.com/feed.xml'
FIXTURE = 'https://feeds.example.invalid/jobs.xml'
JOB = 'https://jobsdato.com/job/research-analyst-at-fable-workshop-6b05b2a2'
RSS = b'''<rss version="2.0"><channel>
<item><title>Old Role at Fictional Studio</title><link>https://www.caferemote.com/job/old</link>
<pubDate>Sun, 15 Nov 2026 10:00:00 GMT</pubDate></item>
<item><title>Research at Scale at Fable Workshop</title><link>https://www.caferemote.com/job/fresh</link>
<pubDate>Sat, 21 Nov 2026 10:00:00 GMT</pubDate></item>
<item><title>Reporting Analyst</title><link>https://www.caferemote.com/job/plain</link>
<pubDate>Fri, 4 Dec 2026 10:00:00 GMT</pubDate></item>
</channel></rss>'''
MARKDOWN = f'''## Search results
### [Research Analyst]({JOB})
FableWorkshopLatin AmericaRemoteDirect
12 days ago

### [Old Role](https://jobsdato.com/job/old-role-at-fictional-studio-1234abcd)
FictionalStudioRemoteDirect
20 days ago
'''.encode()


class TextLeadEngines(unittest.TestCase):
    def test_rss_freshness_and_last_title_separator(self):
        rows = list(engines.load('rss_feeds').read(Mock(return_value=RSS), [], {}, day=DAY))
        self.assertEqual([(row['title'], row['company']) for row in rows],
                         [('Research at Scale', 'Fable Workshop'), ('Reporting Analyst', '')])

    def test_rss_settings_and_empty_list(self):
        reader = engines.load('rss_feeds')
        fetch = Mock(return_value=RSS)
        self.assertEqual(list(reader.read(fetch, [], {'urls': []}, day=DAY)), [])
        fetch.assert_not_called()
        self.assertEqual(len(list(reader.read(fetch, [], {'urls': [FIXTURE]}, day=DAY))), 2)
        self.assertEqual(fetch.call_args.args, ('GET', FIXTURE))

    def test_unsafe_rss_does_not_stop_later_feeds(self):
        reader = engines.load('rss_feeds')
        for unsafe in ('<!DOCTYPE rss>' + RSS.decode(),
                       '<!DOCTYPE rss [<!ENTITY fixture "unsafe">]>' +
                       RSS.decode().replace('Reporting Analyst', '&fixture;')):
            with self.subTest(unsafe=unsafe.splitlines()[0]):
                fetch = Mock(side_effect=[unsafe.encode('utf-16'), RSS])
                rows = list(reader.read(fetch, [], {'urls': [FEED, FIXTURE]}, day=DAY))
                self.assertEqual(len(rows), 2)
                self.assertEqual(fetch.call_count, 2)

    def test_atom_prefers_publication_date_and_alternate_link(self):
        atom = b'''<feed xmlns="http://www.w3.org/2005/Atom">
          <entry><title>Research Analyst at Fable Workshop</title>
            <link rel="self" href="https://feeds.example.invalid/entry.xml"/>
            <link href="https://feeds.example.invalid/jobs/1"/>
            <published>2026-12-04T18:00:00Z</published><updated>2026-12-05T10:00:00Z</updated>
          </entry>
          <entry><title>Old Role</title><link href="https://feeds.example.invalid/jobs/2"/>
            <published>2026-11-15T18:00:00Z</published><updated>2026-12-05T10:00:00Z</updated>
          </entry></feed>'''
        row, = engines.load('rss_feeds').read(Mock(return_value=atom), [], {}, day=DAY)
        self.assertEqual(row['url'], 'https://feeds.example.invalid/jobs/1')
        self.assertEqual(row['company'], 'Fable Workshop')

    def test_jobsdato_query_and_relative_dates(self):
        reader = engines.load('jobsdato')
        query = dict(words='research & reporting', place='Latin America')
        for age, expected in [('12 days ago', '2026-11-23'), ('1 day ago', '2026-12-04'),
                              ('today', '2026-12-05'), ('2 hours ago', '2026-12-05')]:
            with self.subTest(age=age):
                fetch = Mock(return_value=MARKDOWN.replace(b'12 days ago', age.encode()))
                row, = reader.read(fetch, [query], {}, day=DAY)
                self.assertEqual(row, dict(url=JOB, title='Research Analyst', company='fable workshop',
                                           posted_on=expected))
                request = urlsplit(fetch.call_args.args[1])
                self.assertEqual((request.scheme, request.netloc, request.path),
                                 ('https', 'jobsdato.com', '/.well-known/search'))
                self.assertEqual(parse_qs(request.query), {'q': ['research & reporting Latin America']})

    def test_jobsdato_company_drops_a_long_posting_id(self):
        reader = engines.load('jobsdato')
        for suffix in ('6b05b2a2', '6b05b2a2886f5846e16ec1d1'):
            with self.subTest(suffix=suffix):
                url = 'https://jobsdato.com/job/research-analyst-at-fable-workshop-' + suffix
                fetch = Mock(return_value=MARKDOWN.replace(JOB.encode(), url.encode()))
                row, = reader.read(fetch, [dict(words='research', place='')], {}, day=DAY)
                self.assertEqual(row['company'], 'fable workshop')

    def find(self, name, options, response, *, careers=False, page=None, employers=()):
        profile = load('test_search_profile').minimal()
        profile['goals']['lanes'][0]['titles'] = ['Research Analyst']
        plan = dict(queries=[dict(engine=name, words=f'research analyst {i}', place='') for i in range(15)],
                    employers=list(employers), filters=[])
        settings = {key: {'enabled': False} for key in engines.NAMES if key != name}
        settings[name] = options
        settings['careers_page']['enabled'] = careers
        with TemporaryDirectory() as folder, patch.object(engines.time, 'sleep'), \
                patch.object(engines.search.boards, 'fetch_bounded', side_effect=response) as bounded:
            batches = engines.find(profile, plan, DAY, Path(folder) / 'queue.sqlite3', settings, page=page)
        return batches, bounded

    def test_transport_bound_and_blocked_hosts_for_both_engines(self):
        urls = [f'https://feeds.example.invalid/{i}.xml' for i in range(15)]
        for name, options, empty in [('rss_feeds', {'urls': urls}, b'<rss><channel/></rss>'),
                                     ('jobsdato', {}, b'## No results')]:
            with self.subTest(name=name):
                module = engines.load(name)
                _, bounded = self.find(name, options, lambda *_: empty)
                self.assertEqual(bounded.call_count, module.CAP)
                self.assertTrue(all(call.args[2] == 8_000_000 for call in bounded.call_args_list))
                batches, bounded = self.find(name, options, lambda *_: b'<html>Checking your browser</html>')
                self.assertEqual(bounded.call_count, 1)
                host = urlsplit(bounded.call_args.args[0].full_url).hostname
                self.assertIn(('careers_page', host, [], 0, engines.SITE_BLOCKED), batches)

        batches, bounded = self.find('rss_feeds', {'urls': [*urls[:2], FEED]},
                                     lambda request, *_: (RSS if request.full_url == FEED
                                                          else b'<html>Checking your browser</html>'))
        self.assertEqual([call.args[0].full_url for call in bounded.call_args_list], [urls[0], FEED])
        self.assertEqual(next(batch[3] for batch in batches if batch[0] == 'rss_feeds'), 2)

    def test_new_sources_are_enabled_leads_and_skip_aggregator_pages(self):
        defaults = engines.search.settings.load()['search_engines']
        for name in ('rss_feeds', 'jobsdato'):
            self.assertIn(name, engines.FEEDS)
            self.assertTrue(engines.enabled(defaults, name))
            self.assertFalse(engines.enabled({name: {'enabled': False}}, name))
        self.assertEqual(defaults['rss_feeds']['urls'], [FEED])
        custom = b'''<rss><channel><item><title>Research Analyst at Fable Workshop</title>
        <link>https://feed-aggregator.example.invalid/jobs/1</link>
        <pubDate>Fri, 4 Dec 2026 10:00:00 GMT</pubDate></item></channel></rss>'''
        employer_url = 'https://fable-workshop.example.invalid/jobs/research'
        employer = dict(name='Fable Workshop', url=employer_url, why='Fixture employer.')
        posting = {'@type': 'JobPosting', 'title': 'Research Analyst',
                   'hiringOrganization': {'name': 'Fable Workshop'}, 'datePosted': '2026-12-02'}
        html = f'<script type="application/ld+json">{json.dumps(posting)}</script>'
        for name, options, content, url in (
                ('rss_feeds', {'urls': [FIXTURE]}, custom, 'https://feed-aggregator.example.invalid/jobs/1'),
                ('jobsdato', {}, MARKDOWN, JOB)):
            with self.subTest(name=name):
                page = Mock()
                batches, _ = self.find(name, options, lambda *_: content, careers=True, page=page)
                jobs = next(batch[2] for batch in batches if batch[0] == name)
                self.assertTrue(jobs)
                self.assertTrue(all(job['lead'] and not job['open'] and job['link'] == url for job in jobs))
                page.assert_not_called()
                page.return_value = (200, 'text/html', html, employer_url)
                batches, _ = self.find(name, options, lambda *_: content, careers=True, page=page,
                                       employers=[employer])
                confirmed, = next(batch[2] for batch in batches if batch[0] == name)
                self.assertTrue(confirmed['open'])
                self.assertEqual(confirmed['link'], employer_url)
                self.assertEqual(confirmed['posted_on'], '2026-12-02')
                self.assertEqual(confirmed['source_link'], url)
                page.assert_called_once_with(employer_url)


if __name__ == '__main__':
    unittest.main()
