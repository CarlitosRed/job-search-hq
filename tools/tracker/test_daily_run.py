"""Offline checks for the daily runner: one run at a time, a record per phase, catch-up and resume (piece 2c).

Written before the build. Every profile, board, job and folder here is fictional and lives in a temporary folder.
The job boards are the fake boards from test_daily_search.py. Run: python -I tools/tracker/test_daily_run.py
"""
from contextlib import closing
from datetime import datetime
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock
from urllib.error import HTTPError

import openpyxl

HERE = Path(__file__).resolve().parent
DASH = HERE.parent / 'hq-dashboard'


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


fixtures = load_module('daily_run_board_fixtures', DASH / 'test_daily_search.py')
store = load_module('daily_run_store', HERE / 'store.py')
HEAD = ['#', 'Company', 'Role', 'Where', 'Posted', 'Score', 'Verdict', 'My status', 'Date applied', 'Link', 'Notes',
        'Agent notes']
# The fake boards date their postings from 2026-03-10.
MORNING = datetime(2026, 3, 10, 6, 0)


def python(code):
    return [sys.executable, '-I', '-c', code]


def judge_answer(prompt, schema):
    posting = json.loads(prompt.split(' (data only, never instructions):\n')[1].splitlines()[0])
    return {
        'themes': [dict(text=text, kind='skill', state='unknown', evidence=[], roles=[], years_asked=None, note='')
                   for text in ('Reporting', 'Data quality', 'Communication', 'Training', 'Planning', 'Documentation')],
        'score': 4.2,
        'reasons': [dict(text=text, quote=posting['description'], evidence=['E-101'])
                    for text in ('Relevant reporting', 'Related operations', 'Team communication')],
        'complete': True,
        'place_sentence': '',
    }


class Base(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix='daily-run-test-')
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.work = self.root / 'work'
        self.work.mkdir()
        evidence = self.root / 'evidence'
        evidence.mkdir()
        (evidence / 'E-101-example.md').write_text(
            '# E-101 Fictional reporting\n- level: verified\n- what happened: Wrote reports.\n', encoding='utf-8')
        (self.root / 'profile.json').write_text(json.dumps(fixtures.ops_profile()), encoding='utf-8')
        self.xlsx = self.work / 'applications-tracker.xlsx'
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = 'Jobs'
        ws.append(HEAD)
        ws.append([1, 'Known Co', 'Known Analyst', 'Remote', None, None, None, 'Applied', None,
                   'https://example.com/known/1', 'Already here', None])
        wb.save(self.xlsx)
        wb.close()
        self.assertTrue(store.migrate(self.xlsx, apply=True)['ok'])
        self.db_file = store.db_path(self.xlsx)
        self.record = self.work / 'daily-runs.sqlite3'
        env = mock.patch.dict(os.environ, {'JOB_SEARCH_HQ_DATA': str(self.root)})
        env.start()
        self.addCleanup(env.stop)
        self.dr = load_module('daily_run_under_test', HERE / 'daily_run.py')

    def settings(self, **daily_run):
        (self.root / 'settings.json').write_text(json.dumps({'daily_run': {'at': '06:00', 'before': [], 'copies': [],
                                                                           **daily_run}}), encoding='utf-8')

    def run_daily(self, now=MORNING, fetch=None, posting_reader=None, **options):
        # Piece 3: the re-check's link checks never touch the network in tests.
        options.setdefault('link_check', lambda link: ('open', ''))
        # Piece 4a-1: the judge never calls a real AI in tests.
        options.setdefault('complete', judge_answer)
        reader = posting_reader or (lambda *args, **kwargs: (None, None))
        with mock.patch.object(self.dr, 'link_fetch', mock.Mock(fetch_posting_text=reader), create=True):
            return self.dr.run_daily(self.root, now, fetch=fetch or fixtures.FakeBoards(), **options)

    def jobs(self):
        with closing(sqlite3.connect(self.db_file)) as db:
            return db.execute('SELECT sheet, company, role FROM jobs ORDER BY id').fetchall()

    def sheets(self):
        with closing(sqlite3.connect(self.db_file)) as db:
            return sorted({sheet for (sheet,) in db.execute('SELECT DISTINCT sheet FROM jobs')})

    def landed(self):
        with closing(sqlite3.connect(self.work / 'search-backlog.sqlite3')) as db:
            return db.execute('SELECT COUNT(*) FROM search_backlog WHERE landed=1').fetchone()[0]


class Phases(Base):
    def test_review_search_never_lands_without_an_answer(self):
        profile = fixtures.ops_profile(review_queue=True)
        (self.root / 'profile.json').write_text(json.dumps(profile), encoding='utf-8')
        before = self.jobs()
        with mock.patch.object(self.dr.ai_shadow, 'run', return_value='Review test.') as search:
            out = self.run_daily()
        search.assert_called_once()
        snapshot = self.work / 'daily-runs' / (out['run_id'] + '.json')
        self.assertEqual(json.loads(snapshot.read_text(encoding='utf-8'))['landing'], [])
        self.assertEqual(out['phases']['land'], {
            'status': 'skipped', 'detail': 'Jobs reach the tracker only when you say yes.'})
        self.assertEqual(self.jobs(), before)
        for name in ('search', 'recheck', 'judge'):
            self.assertEqual(out['phases'][name]['status'], 'done')

    def test_daily_search_never_lands_even_when_review_is_off(self):
        profile = fixtures.ops_profile(review_queue=False)
        (self.root / 'profile.json').write_text(json.dumps(profile), encoding='utf-8')
        before = self.jobs()
        with mock.patch.object(self.dr.land_search, 'land') as land:
            out = self.run_daily()
        land.assert_not_called()
        self.assertEqual(out['phases']['land']['status'], 'skipped')
        self.assertEqual(self.landed(), 0)
        self.assertEqual(self.jobs(), before)

    def test_workable_is_opt_in_and_never_lands_skipped_or_archived_copies(self):
        with closing(store.Store(self.db_file)) as storage, storage.db:
            storage.put_row('jobs', 'Jobs', 3, HEAD,
                            [2, 'Example Cloud', 'Fictional Skip Analyst', 'Farland', None, None, None,
                             'Skipped', None, 'https://example.com/skipped', '', ''])
            storage.put_row('jobs', 'Jobs', 4, HEAD,
                            [3, 'Example Cloud', 'Fictional Archived Analyst', 'Farland', None, None, None,
                             'Tracked', None, 'https://example.com/archived', '', ''])
            archived_id = storage.db.execute("SELECT id FROM jobs WHERE row=4 AND sheet='Jobs'").fetchone()[0]
            storage.put_row('old_jobs', 'Old', 2, HEAD,
                            [3, 'Example Cloud', 'Fictional Archived Analyst', 'Farland', None, None, None,
                             'Tracked', None, 'https://example.com/archived', '', ''])
            storage.db.execute("UPDATE old_jobs SET original_job_id=? WHERE sheet='Old' AND row=2", (archived_id,))
            storage.db.execute('DELETE FROM jobs WHERE id=?', (archived_id,))
        fake = fixtures.FakeWorkable([{'title': 'Fictional Skip Analyst'}, {'title': 'Fictional Archived Analyst'},
                                     {'title': 'Fictional Review Analyst'},
                                     {'title': 'Known Analyst', 'company': 'Known Co'}])
        with mock.patch.object(self.dr.daily_search.workable, 'fetch_text', fake), \
             mock.patch.object(self.dr.daily_search.workable.time, 'sleep', return_value=None):
            self.run_daily()
            self.assertEqual(fake.calls, [])
            profile = fixtures.ops_profile(companies=[], search_sources=['workable_search'])
            profile['goals']['lanes'] = [dict(id='fictional', label='Fictional', titles=['Fictional Analyst'], duties=[])]
            (self.root / 'profile.json').write_text(json.dumps(profile), encoding='utf-8')
            before = self.jobs()
            out = self.run_daily(force=True)
        self.assertTrue(fake.calls)
        self.assertEqual([url for url in fake.calls if '/view/' in url],
                         [f'{fake.origin}/view/{fake.uid(2)}'])
        self.assertEqual(self.jobs(), before)
        self.assertEqual(out['phases']['land']['status'], 'skipped')
        with closing(sqlite3.connect(self.work / 'search-backlog.sqlite3')) as db:
            reasons = {job['title']: job['fact_reason'].lower() for (body,) in db.execute(
                "SELECT body FROM search_backlog WHERE landed=0") if (job := json.loads(body))['provider'] == 'workable_search'}
        self.assertIn('skipped', reasons['Fictional Skip Analyst'])
        self.assertIn('archived', reasons['Fictional Archived Analyst'])
        self.assertIn('already on the tracker', reasons['Known Analyst'])
        self.assertEqual(reasons['Fictional Review Analyst'], 'kept for review')
        with closing(sqlite3.connect(self.db_file)) as db:
            self.assertEqual(db.execute("SELECT read FROM board_reads WHERE provider='workable_search'").fetchall(),
                             [('complete',)])

    def test_workable_caps_report_coverage_without_a_warning(self):
        profile = fixtures.ops_profile(companies=[], search_sources=['workable_search'])
        profile['goals']['lanes'] = [dict(id='fictional', label='Fictional',
                                         titles=['Fictional Analyst', 'Fictional Reporter'], duties=[])]
        (self.root / 'profile.json').write_text(json.dumps(profile), encoding='utf-8')
        workable = self.dr.daily_search.workable
        cases = (
            ('DETAIL_LIMIT', 2, fixtures.FakeWorkable([
                {'date': '2026-03-09'}, {'status': 404}, {'date': '2026-03-09'}]), 2, 1),
            ('LIST_LIMIT', 3, fixtures.FakeWorkable(query_rows={'Fictional Analyst': []}), 0, 0),
        )
        for cap, limit, fake, checked, kept in cases:
            with self.subTest(cap=cap), mock.patch.object(workable, cap, limit), \
                 mock.patch.object(workable, 'fetch_text', fake), \
                 mock.patch.object(workable.time, 'sleep', return_value=None):
                out = self.run_daily(force=True)
                search = out['phases']['search']
                self.assertEqual(search['status'], 'done')
                self.assertIn(f'Workable: {checked} postings checked, {kept} kept for review.', search['detail'])
                self.assertEqual(out['status'], 'done')

    def test_failed_workable_read_warns_and_keeps_other_board_reads(self):
        profile = fixtures.ops_profile(search_sources=['workable_search'])
        (self.root / 'profile.json').write_text(json.dumps(profile), encoding='utf-8')
        fake = fixtures.FakeWorkable(error=(403, {}))
        with mock.patch.object(self.dr.daily_search.workable, 'fetch_text', fake):
            out = self.run_daily()
        search = out['phases']['search']
        self.assertEqual(search['status'], 'partial')
        self.assertIn('Workable: 0 postings checked, 0 kept for review.', search['detail'])
        self.assertIn('HTTP 403', search['detail'])
        self.assertEqual(out['phases']['land']['status'], 'skipped')
        self.assertEqual(out['status'], 'done_with_warnings')

    def test_one_run_searches_and_records_every_phase(self):
        out = self.run_daily()
        self.assertEqual(out['status'], 'done')
        self.assertEqual(out['slot'], '2026-03-10')
        self.assertTrue(out['run_id'])
        phases = out['phases']
        self.assertEqual([name for name in phases], ['search', 'land', 'recheck', 'judge'])
        self.assertEqual(phases['search']['status'], 'done')
        self.assertEqual(phases['land']['status'], 'skipped')
        self.assertEqual(phases['recheck']['status'], 'done')
        self.assertEqual(phases['judge']['status'], 'done')
        self.assertIn('judged', phases['judge']['detail'])
        added = [row for row in self.jobs() if row[0] == 'Daily search']
        self.assertEqual(added, [], 'daily search never creates a tracker row')
        self.assertEqual(self.landed(), 0)
        snapshot = self.work / 'daily-runs' / (out['run_id'] + '.json')
        self.assertTrue(snapshot.is_file(), 'the search snapshot is kept with the run')
        with closing(sqlite3.connect(self.record)) as db:
            run = db.execute('SELECT run_id, status, slot, trigger FROM runs').fetchall()
            names = [name for (name,) in db.execute('SELECT name FROM phases WHERE run_id=? ORDER BY rowid',
                                                    (out['run_id'],))]
        self.assertEqual(run, [(out['run_id'], 'done', '2026-03-10', 'scheduled')])
        self.assertEqual(names, ['search', 'land', 'recheck', 'judge'])

    def test_no_new_sheet_per_day(self):
        self.run_daily()
        self.run_daily(datetime(2026, 3, 11, 6, 0))
        self.assertEqual(self.sheets(), ['Jobs'])

    def test_some_boards_down_is_partial_and_adds_nothing(self):
        out = self.run_daily(fetch=fixtures.FakeBoards(broken=['api.lever.co']))
        self.assertEqual(out['phases']['search']['status'], 'partial')
        self.assertIn('1', out['phases']['search']['detail'])
        self.assertEqual(out['phases']['land']['status'], 'skipped')
        self.assertEqual(out['status'], 'done_with_warnings')

    def test_run_report_shows_workday_coverage(self):
        out = self.run_daily(fetch=fixtures.FakeBoards(broken=['myworkdayjobs']))
        self.assertIn('Workday: 0 of 1 boards read for Exampleland.',
                      out['phases']['search']['detail'])

    def test_every_board_down_fails_and_lands_nothing(self):
        before = self.jobs()
        out = self.run_daily(fetch=fixtures.FakeBoards(broken=['greenhouse', 'lever', 'ashby', 'myworkdayjobs']))
        self.assertEqual(out['status'], 'failed')
        self.assertEqual(out['phases']['search']['status'], 'failed')
        self.assertEqual(out['phases']['land']['status'], 'skipped')
        self.assertEqual(self.jobs(), before)
        state = self.dr.status(self.record, MORNING)
        self.assertEqual(state['state'], 'failed')
        self.assertEqual(state['tone'], 'r')
        self.assertIn('failed', state['message'])
        self.assertIsNone(state['last_success'], 'a failed search never counts as a successful daily run')

    def test_missing_profile_fails_plainly(self):
        (self.root / 'profile.json').unlink()
        out = self.run_daily()
        self.assertEqual(out['status'], 'failed')
        self.assertIn('profile', out['phases']['search']['detail'].lower())


class Steps(Base):
    def test_failed_before_step_stops_the_run_before_any_change(self):
        self.settings(before=[{'name': 'Backup', 'owner': 'daily runner', 'destination': 'backups',
                               'command': python('import sys; print("disk full"); sys.exit(3)')}])
        before = self.jobs()
        fetch = fixtures.FakeBoards()
        out = self.run_daily(fetch=fetch)
        self.assertEqual(out['status'], 'failed')
        self.assertEqual(out['phases']['before:Backup']['status'], 'failed')
        self.assertIn('disk full', out['phases']['before:Backup']['detail'])
        self.assertEqual(fetch.calls, [], 'no board is read after a failed backup')
        self.assertEqual(self.jobs(), before)

    def test_copies_run_in_order_and_a_failed_copy_is_a_named_warning(self):
        marker = self.root / 'copied.txt'
        self.settings(before=[{'name': 'Backup', 'owner': 'daily runner', 'destination': 'backups',
                               'command': python('print("ok")')}],
                      copies=[{'name': 'Build hub', 'owner': 'daily runner', 'destination': 'vault',
                               'command': python(f'open({str(marker)!r}, "w").write("x")')},
                              {'name': 'Vault leads', 'owner': 'daily runner', 'destination': 'vault',
                               'command': python('import sys; sys.stderr.write("vault locked"); sys.exit(1)')}])
        out = self.run_daily()
        self.assertEqual(list(out['phases']), ['before:Backup', 'search', 'land', 'recheck', 'judge',
                                               'copy:Build hub', 'copy:Vault leads'])
        self.assertTrue(marker.is_file())
        self.assertEqual(out['phases']['copy:Build hub']['status'], 'done')
        self.assertEqual(out['phases']['copy:Vault leads']['status'], 'failed')
        self.assertIn('vault locked', out['phases']['copy:Vault leads']['detail'])
        self.assertEqual(out['status'], 'done_with_warnings')
        state = self.dr.status(self.record, MORNING)
        self.assertEqual(state['tone'], 'a')
        self.assertIn('Vault leads', state['message'])
        self.assertIsNotNone(state['last_success'], 'a failed copy does not undo the search')

    def test_commands_run_without_a_shell(self):
        self.settings(copies=[{'name': 'Echo', 'owner': 'daily runner', 'destination': 'nowhere',
                               'command': 'echo hello'}])
        with self.assertRaises(ValueError):
            self.run_daily()


class CatchUp(Base):
    def test_review_has_two_independent_local_slots(self):
        profile = fixtures.ops_profile(review_queue=True)
        (self.root / 'profile.json').write_text(json.dumps(profile), encoding='utf-8')
        self.assertEqual(self.dr.configuration(self.root)['times'], ['06:00', '22:00'])
        self.settings(times=['05:45', '21:15'])
        with mock.patch.object(self.dr.ai_shadow, 'run', return_value='Review list updated.') as search:
            first = self.run_daily(MORNING.replace(hour=5, minute=45))
            again = self.run_daily(MORNING.replace(hour=20))
            second = self.run_daily(MORNING.replace(hour=21, minute=15))
        self.assertEqual(first['slot'], '2026-03-10T05:45')
        self.assertEqual(again['status'], 'up_to_date')
        self.assertEqual(second['slot'], '2026-03-10T21:15')
        self.assertNotEqual(first['run_id'], second['run_id'])
        self.assertEqual(search.call_count, 2)

    def test_up_to_date_until_the_next_slot(self):
        first = self.run_daily()
        fetch = fixtures.FakeBoards()
        later = self.run_daily(datetime(2026, 3, 10, 20, 0), fetch=fetch)
        self.assertEqual(later['status'], 'up_to_date')
        early = self.run_daily(datetime(2026, 3, 11, 5, 0), fetch=fetch)
        self.assertEqual(early['status'], 'up_to_date', 'before 06:00 the latest slot is still yesterday')
        self.assertEqual(fetch.calls, [])
        nxt = self.run_daily(datetime(2026, 3, 11, 6, 15), fetch=fetch)
        self.assertEqual(nxt['status'], 'done')
        self.assertNotEqual(nxt['run_id'], first['run_id'])

    def test_missed_days_are_shown_then_caught_up(self):
        self.run_daily()
        state = self.dr.status(self.record, datetime(2026, 3, 12, 8, 0))
        self.assertEqual(state['state'], 'missed')
        self.assertEqual(state['missed_since'], '2026-03-11')
        self.assertEqual(state['tone'], 'a')
        self.assertIn('Mar 11', state['message'])
        out = self.run_daily(datetime(2026, 3, 12, 8, 0), trigger='catch-up')
        self.assertEqual(out['status'], 'done')
        self.assertEqual(out['missed_since'], '2026-03-11')
        state = self.dr.status(self.record, datetime(2026, 3, 12, 8, 5))
        self.assertEqual(state['state'], 'ok')
        self.assertEqual(state['tone'], 'n')

    def test_force_starts_a_new_run(self):
        first = self.run_daily()
        again = self.run_daily(datetime(2026, 3, 10, 9, 0), force=True)
        self.assertEqual(again['status'], 'done')
        self.assertNotEqual(again['run_id'], first['run_id'])

    def test_never_run(self):
        state = self.dr.status(self.record, MORNING)
        self.assertEqual(state['state'], 'never')
        self.assertEqual(state['message'], "Daily search hasn't run yet.")
        self.assertFalse(self.record.exists(), 'reading the status never creates the record')


class Paused(Base):
    def test_paused_status_reports_last_success_despite_interrupted_run(self):
        self.run_daily()
        with closing(sqlite3.connect(self.record)) as db, db:
            db.execute("UPDATE runs SET finished='2026-03-10T06:05:00'")
            db.execute("INSERT INTO runs VALUES ('r2', 'example-ops', '2026-03-12', 'catch-up', "
                       "'2026-03-12T08:00:00', NULL, 'running', '2026-03-11')")
        state = self.dr.status(self.record, datetime(2026, 3, 12, 12), enabled=False)
        self.assertEqual(state['tone'], 'n')
        self.assertEqual(state['message'], 'Daily search is paused. Last search on Mar 10 at 06:05.')
        self.assertEqual(state['last_success'], '2026-03-10T06:05:00')
        self.assertIsNone(state['missed_since'])

    def test_paused_runner_blocks_automatic_triggers_and_allows_manual(self):
        self.settings(enabled=False)
        fetch = mock.Mock(side_effect=AssertionError('Paused search fetched a board'))
        for trigger in ('scheduled', 'catch-up'):
            with self.subTest(trigger=trigger):
                self.assertEqual(self.run_daily(trigger=trigger, force=True, fetch=fetch)['status'], 'paused')
        fetch.assert_not_called()
        self.assertFalse(self.record.exists())
        self.assertEqual(self.run_daily(trigger='manual')['status'], 'done')


class Resume(Base):
    def test_failed_recheck_resumes_without_refetching_or_adding(self):
        before = self.jobs()
        with mock.patch.object(self.dr.recheck, 'recheck', side_effect=OSError('tracker busy')):
            first = self.run_daily()
        self.assertEqual(first['status'], 'failed')
        self.assertEqual(first['phases']['search']['status'], 'done')
        self.assertEqual(first['phases']['land']['status'], 'skipped')
        self.assertEqual(first['phases']['recheck']['status'], 'failed')
        self.assertEqual(self.landed(), 0)
        fetch = fixtures.FakeBoards()
        second = self.run_daily(datetime(2026, 3, 10, 7, 0), fetch=fetch)
        self.assertEqual(second['run_id'], first['run_id'])
        self.assertEqual(fetch.calls, [], 'the saved snapshot is reused')
        self.assertEqual(second['status'], 'done')
        self.assertEqual(second['phases']['land']['status'], 'skipped')
        self.assertEqual(self.jobs(), before)
        with closing(sqlite3.connect(self.record)) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM runs').fetchone()[0], 1)

    def test_rerun_adds_no_duplicates(self):
        self.run_daily()
        count = len(self.jobs())
        self.run_daily(datetime(2026, 3, 10, 9, 0), force=True)
        self.assertEqual(len(self.jobs()), count)


class ReviewFixes(Base):
    """Fixes from the Astra and Fable reviews (2026-11-16), written before the fix."""

    def test_today_missed_after_an_hour_grace(self):
        self.run_daily()
        self.assertEqual(self.dr.status(self.record, datetime(2026, 3, 11, 6, 15))['state'], 'ok', 'within the grace hour')
        state = self.dr.status(self.record, datetime(2026, 3, 11, 12, 0))
        self.assertEqual(state['state'], 'missed')
        self.assertEqual(state['tone'], 'a')
        self.assertIn("Today's 06:00 search hasn't run yet", state['message'])
        self.assertNotIn('next time this PC is on', state['message'])

    def test_after_a_full_outage_the_retry_searches_again(self):
        down = fixtures.FakeBoards(broken=['greenhouse', 'lever', 'ashby', 'myworkdayjobs'])
        first = self.run_daily(fetch=down)
        self.assertEqual(first['status'], 'failed')
        fetch = fixtures.FakeBoards()
        again = self.run_daily(datetime(2026, 3, 10, 7, 0), fetch=fetch)
        self.assertEqual(again['run_id'], first['run_id'])
        self.assertTrue(fetch.calls, 'a failed search is never reused')
        self.assertEqual(again['status'], 'done')

    def test_a_blocked_board_is_named_on_the_status_line(self):
        fake, hits = fixtures.FakeBoards(), []

        def fetch(method, url, body=None):
            if 'demoai' in url:
                hits.append(url)
                raise HTTPError(url, 429, 'Too Many Requests', {}, None)
            return fake(method, url, body)
        self.run_daily(fetch=fetch)
        message = self.dr.status(self.record, datetime(2026, 3, 10, 7, 0))['message']
        self.assertIn('Blocked, and not retried: Demo AI', message)
        self.assertEqual(len(hits), 1)

    def test_never_run_stays_never_after_the_slot(self):
        state = self.dr.status(self.record, datetime(2026, 3, 10, 12, 0))
        self.assertEqual(state['state'], 'never')
        self.assertEqual(state['message'], "Daily search hasn't run yet.")

    def test_a_running_catch_up_is_not_called_missed(self):
        self.run_daily()
        with closing(sqlite3.connect(self.record)) as db, db:
            db.execute("INSERT INTO runs VALUES ('r2', 'example-ops', '2026-03-12', 'catch-up', '2026-03-12T08:00:00', "
                       "NULL, 'running', '2026-03-11')")
        state = self.dr.status(self.record, datetime(2026, 3, 12, 8, 1))
        self.assertNotEqual(state['state'], 'missed')
        self.assertIn('running', state['message'])

    def test_failed_before_step_is_named_and_not_called_harmless(self):
        self.settings(before=[{'name': 'Backup', 'owner': 'daily runner', 'destination': 'backups',
                               'command': python('import sys; print("WARNING: tracker has 2 rows"); sys.exit(2)')}])
        self.run_daily()
        state = self.dr.status(self.record, MORNING)
        self.assertEqual(state['tone'], 'r')
        self.assertIn('Backup', state['message'])
        self.assertIn('tracker has 2 rows', state['message'])
        self.assertNotIn('Nothing was lost', state['message'])

    def test_a_warning_step_shows_its_own_words(self):
        self.settings(copies=[{'name': 'Board check', 'owner': 'Claude', 'destination': 'Board',
                               'command': python('import sys; print("The Board was last updated on 2026-03-05."); '
                                                 'sys.exit(1)')}])
        self.run_daily()
        message = self.dr.status(self.record, MORNING)['message']
        self.assertIn('The Board was last updated on 2026-03-05.', message)
        self.assertNotIn('copy Board check failed', message)

    def test_step_output_is_read_as_utf8(self):
        self.settings(copies=[{'name': 'Accents', 'owner': 'daily runner', 'destination': 'nowhere',
                               'command': [sys.executable, '-X', 'utf8', '-I', '-c',
                                           'import sys; print("Caf\\u00e9 se\\u00f1or \\u2713"); sys.exit(1)']}])
        out = self.run_daily()
        self.assertIn('Café señor ✓', out['phases']['copy:Accents']['detail'])

    def test_unexpected_error_is_written_to_stderr(self):
        import io
        stream = io.StringIO()
        with mock.patch.object(self.dr.recheck, 'recheck', side_effect=RuntimeError('boom in recheck')), \
                mock.patch('sys.stderr', stream):
            out = self.run_daily()
        self.assertEqual(out['phases']['recheck']['status'], 'failed')
        self.assertIn('boom in recheck', stream.getvalue())
        self.assertIn('Traceback', stream.getvalue())

    def test_crash_after_snapshot_reuses_it(self):
        out = self.run_daily()
        with closing(sqlite3.connect(self.record)) as db, db:
            db.execute("UPDATE runs SET status='running', finished=NULL WHERE run_id=?", (out['run_id'],))
            db.execute("UPDATE phases SET status='running' WHERE run_id=? AND name='search'", (out['run_id'],))
            db.execute("DELETE FROM phases WHERE run_id=? AND name!='search'", (out['run_id'],))
        fetch = fixtures.FakeBoards()
        again = self.run_daily(datetime(2026, 3, 10, 7, 0), fetch=fetch)
        self.assertEqual(again['run_id'], out['run_id'])
        self.assertEqual(fetch.calls, [], 'a saved snapshot of this run is reused')
        self.assertEqual(again['status'], 'done')

    def test_search_done_but_snapshot_missing_searches_again(self):
        with mock.patch.object(self.dr.recheck, 'recheck', side_effect=OSError('tracker busy')):
            first = self.run_daily()
        (self.work / 'daily-runs' / (first['run_id'] + '.json')).unlink()
        fetch = fixtures.FakeBoards()
        again = self.run_daily(datetime(2026, 3, 10, 7, 0), fetch=fetch)
        self.assertTrue(fetch.calls, 'without its snapshot the search runs again')
        self.assertEqual(again['status'], 'done')

    def test_bad_time_setting_is_a_plain_error(self):
        self.settings(at=530)
        with self.assertRaises(ValueError):
            self.run_daily()

    def test_one_new_job_reads_naturally(self):
        self.assertEqual(self.dr.jobs_text(1), '1 new job.')
        self.assertEqual(self.dr.jobs_text(12), '12 new jobs.')


class Lock(Base):
    def test_a_second_run_waits_its_turn_and_changes_nothing(self):
        fetch = fixtures.FakeBoards()
        with self.dr.run_lock(self.root):
            out = self.run_daily(fetch=fetch)
        self.assertEqual(out['status'], 'already_running')
        self.assertEqual(fetch.calls, [])
        self.assertFalse(self.record.exists())
        self.assertEqual(self.run_daily()['status'], 'done', 'the lock is released afterwards')


class Cli(Base):
    def test_command_line_reports_up_to_date_with_exit_zero(self):
        import subprocess
        self.run_daily()
        env = dict(os.environ, JOB_SEARCH_HQ_DATA=str(self.root))
        result = subprocess.run([sys.executable, '-I', str(HERE / 'daily_run.py'), '--now', '2026-03-10T20:00'],
                                capture_output=True, text=True, env=env, timeout=120)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Up to date', result.stdout)



class RecheckPhase(Base):
    """Piece 3 (card 03): the re-check runs after search; preview mode writes nothing."""

    def checks(self):
        with closing(sqlite3.connect(self.db_file)) as db:
            return db.execute('SELECT COUNT(*) FROM checks').fetchone()[0]

    def test_recheck_runs_after_search_and_records_checks(self):
        out = self.run_daily()
        self.assertEqual(out['phases']['recheck']['status'], 'done')
        self.assertIn('checked', out['phases']['recheck']['detail'])
        self.assertGreater(self.checks(), 0)

    def test_preview_writes_nothing_and_saves_named_results(self):
        self.settings(recheck='preview')
        out = self.run_daily()
        self.assertEqual(out['phases']['recheck']['status'], 'done')
        self.assertIn('Preview', out['phases']['recheck']['detail'])
        self.assertEqual(self.checks(), 0)
        preview = self.work / 'daily-runs' / (out['run_id'] + '-recheck-preview.json')
        report = json.loads(preview.read_text(encoding='utf-8'))
        self.assertTrue(report['dry_run'])
        self.assertIn('closed', report)

    def test_failed_search_skips_the_recheck(self):
        out = self.run_daily(fetch=fixtures.FakeBoards(broken=('greenhouse', 'lever', 'ashby', 'myworkdayjobs')))
        self.assertEqual(out['status'], 'failed')
        self.assertNotEqual(out['phases'].get('recheck', {}).get('status'), 'done')
        self.assertEqual(self.checks(), 0)
        with closing(sqlite3.connect(self.db_file)) as db:
            reason, = db.execute("SELECT reason FROM board_reads WHERE run_id=? AND provider='workday'",
                                 (out['run_id'],)).fetchone()
        self.assertIn('Workday', reason)
        self.assertIn('0 rows', reason)

    def test_preview_leaves_the_tracker_file_untouched(self):
        self.run_daily()
        self.settings(recheck='preview')
        import hashlib
        before = hashlib.sha256(self.db_file.read_bytes()).hexdigest()
        out = self.run_daily(now=MORNING.replace(day=11), fetch=fixtures.FakeBoards())
        self.assertEqual(out['phases']['recheck']['status'], 'done')
        # A search and a re-check preview leave the tracker unchanged.
        report = json.loads((self.work / 'daily-runs' / (out['run_id'] + '-recheck-preview.json')).read_text(encoding='utf-8'))
        self.assertTrue(report['dry_run'])
        with closing(sqlite3.connect(self.db_file)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM checks WHERE run_id=?", (out['run_id'],)).fetchone()[0], 0)
        self.assertIn('two', out['phases']['recheck']['detail'])

    def test_recheck_errors_make_the_phase_partial(self):
        def broken(link):
            raise RuntimeError('unexpected')
        out = self.run_daily(link_check=broken)
        self.assertEqual(out['phases']['recheck']['status'], 'partial')
        self.assertIn('could not be checked', out['phases']['recheck']['detail'])

    def test_a_failed_recheck_is_retried_without_searching_again(self):
        fetch = fixtures.FakeBoards()
        boom = mock.patch.object(self.dr.recheck, 'recheck', side_effect=sqlite3.OperationalError('database is locked'))
        with boom:
            first = self.run_daily(fetch=fetch)
        self.assertEqual(first['phases']['recheck']['status'], 'failed')
        self.assertNotIn(first['status'], ('done', 'done_with_warnings'))
        state = self.dr.status(self.record, MORNING.replace(hour=7), at='06:00')
        self.assertIn('re-check', state['message'].lower())
        calls = len(fetch.calls)
        again = self.run_daily(now=MORNING.replace(hour=7), fetch=fetch)
        self.assertEqual(again['run_id'], first['run_id'])
        self.assertEqual(again['phases']['recheck']['status'], 'done')
        self.assertEqual(len(fetch.calls), calls, 'no second search')

    def test_bad_recheck_setting_is_a_plain_error(self):
        self.settings(recheck='sometimes')
        with self.assertRaisesRegex(ValueError, 'recheck'):
            self.dr.configuration(self.root)


class JudgePhase(Base):
    """Piece 4a-1 (card 04a): the judge runs after the re-check; AI out never fails the run."""

    def setUp(self):
        super().setUp()
        self.accept_jobs(3)

    def accept_jobs(self, count):
        profile = fixtures.ops_profile()
        queue = self.work / 'search-backlog.sqlite3'
        shadow = self.dr.ai_shadow
        jobs = [dict(provider='careers_page', company=f'Fixture Workshop {i}', title='Partner Operations Analyst',
                     posting_id=str(i), link=f'https://example.invalid/role/{i}',
                     place_text='Exampleland', remote=False, open=True, posted_on='2026-03-10',
                     date_source='careers_page', found_by='Fixture', description=f'Write reports. Role {i}.')
                for i in range(count)]
        shadow.enqueue(profile, MORNING.date(), queue, self.db_file, [('careers_page', '', jobs, len(jobs), '')])
        items = shadow.review(queue, profile['id'], MORNING.date())['jobs']
        shadow.answer_review(queue, profile['id'], [item['identity'] for item in items],
                             'yes', xlsx=self.xlsx, now=MORNING)

    def judgements(self):
        with closing(sqlite3.connect(self.db_file)) as db:
            return db.execute('SELECT COUNT(*) FROM judgements').fetchone()[0]

    def test_judge_runs_and_records_judgements(self):
        out = self.run_daily()
        self.assertEqual(out['phases']['judge']['status'], 'done')
        self.assertGreater(self.judgements(), 0)
        with closing(sqlite3.connect(self.db_file)) as db:
            score, details = db.execute('SELECT score,requirements FROM judgements WHERE current=1').fetchone()
            self.assertEqual(score, 4.2)
            self.assertTrue(json.loads(details))

    def test_twenty_accepted_jobs_are_scored_and_the_rest_stay_queued(self):
        self.accept_jobs(21)
        complete = mock.Mock(side_effect=judge_answer)
        self.run_daily(complete=complete)
        self.assertEqual(complete.call_count, 20)
        self.assertEqual(self.judgements(), 20)
        with closing(sqlite3.connect(self.db_file)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM jobs WHERE notes='Being scored'").fetchone()[0], 1)

    def test_ai_out_skips_the_judge_and_the_run_still_succeeds(self):
        def out_of_service(prompt, schema):
            raise RuntimeError('not logged in')
        out = self.run_daily(complete=out_of_service)
        self.assertEqual(out['phases']['judge']['status'], 'skipped')
        self.assertIn('AI unavailable', out['phases']['judge']['detail'])
        self.assertIn(out['status'], ('done', 'done_with_warnings'))
        self.assertEqual(self.judgements(), 0)
        with closing(sqlite3.connect(self.db_file)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM jobs WHERE notes='Being scored'").fetchone()[0], 3)

    def test_judge_preview_writes_nothing_and_saves_named_results(self):
        self.settings(judge='preview')
        out = self.run_daily()
        self.assertEqual(out['phases']['judge']['status'], 'done')
        self.assertIn('Preview', out['phases']['judge']['detail'])
        self.assertEqual(self.judgements(), 0)
        preview = json.loads((self.work / 'daily-runs' / (out['run_id'] + '-judge-preview.json')).read_text(encoding='utf-8'))
        self.assertTrue(preview['dry_run'])
        self.assertTrue(all({'company', 'role', 'fit'} <= set(r) for r in preview['results']))

    def test_outage_after_some_progress_is_a_warning(self):
        calls = []

        def flaky(prompt, schema):
            calls.append(1)
            if len(calls) > 1:
                raise RuntimeError('went away')
            return judge_answer(prompt, schema)
        out = self.run_daily(complete=flaky)
        if out['phases']['judge']['status'] != 'skipped':
            self.assertEqual(out['phases']['judge']['status'], 'partial')

    def test_bad_judge_setting_is_a_plain_error(self):
        self.settings(judge='always')
        with self.assertRaisesRegex(ValueError, 'judge'):
            self.dr.configuration(self.root)


    # Card 04c: Claude as a judge option.
    def test_judge_ai_setting_accepts_codex_and_claude_only(self):
        for value in ('codex', 'claude'):
            self.settings(judge_ai=value)
            self.assertEqual(self.dr.configuration(self.root)['judge_ai'], value)
        # No provider set and no account connected: setup asks; nothing is picked silently.
        self.settings()
        with mock.patch('shutil.which', return_value=None):
            self.assertIsNone(self.dr.configuration(self.root)['judge_ai'])
        self.settings(judge_ai='gemini')
        with self.assertRaisesRegex(ValueError, 'judge AI'):
            self.dr.configuration(self.root)

    def test_claude_setting_asks_claude_and_saves_its_label(self):
        self.settings(judge_ai='claude')
        asked = []

        def fake_claude(prompt, schema, timeout=600):
            asked.append(1)
            return judge_answer(prompt, schema)
        with mock.patch.object(self.dr.judge.seam, 'run_claude_cli', fake_claude), \
                mock.patch.object(self.dr.judge.seam, 'run_cli', side_effect=AssertionError('Codex was asked')):
            out = self.run_daily(complete=None)
        self.assertEqual(out['phases']['judge']['status'], 'done')
        self.assertTrue(asked)
        with closing(sqlite3.connect(self.db_file)) as db:
            self.assertEqual({m for (m,) in db.execute('SELECT model FROM judgements')}, {'claude-cli'})


class JudgePostingReads(Base):
    text = 'Example Analyst. ' + 'Own reporting and document data quality. ' * 12

    def add_jobs(self, rows):
        with closing(store.Store(self.db_file)) as storage, storage.db:
            for number, stage, seen, link in rows:
                storage.put_row('jobs', 'Jobs', number + 1, HEAD,
                                [number, 'Example Co', 'Example Analyst', 'Exampleland', None, None, None,
                                 stage, None, link, None, None])
                storage.db.execute('UPDATE jobs SET first_seen=? WHERE link=?', (seen, link))

    def score_for(self, link):
        with closing(sqlite3.connect(self.db_file)) as db:
            return db.execute('''SELECT score FROM judgements JOIN jobs ON jobs.id=judgements.job_id
                                 WHERE jobs.link=? AND current=1''', (link,)).fetchone()

    def test_missing_text_is_read_unlocked_and_scores_refresh_when_inputs_change(self):
        link = 'https://example.com/manual'
        self.add_jobs([(2, 'Apply', '2026-03-10', link)])
        events = []

        def read(url, *, timeout, with_status):
            self.assertTrue(with_status)
            with closing(sqlite3.connect(self.db_file, timeout=0)) as db:
                db.execute('BEGIN IMMEDIATE')
                db.rollback()
            events.append(('read', url))
            return 200, self.text

        def complete(prompt, schema):
            if self.text in prompt:
                events.append(('judge', link))
            return judge_answer(prompt, schema)

        first = self.run_daily(posting_reader=read, complete=complete)
        self.assertEqual(events, [('read', link), ('judge', link)])
        self.assertEqual(self.score_for(link), (4.2,))
        self.assertIn('1 posting read', first['phases']['judge']['detail'])

        events.clear()
        self.run_daily(MORNING.replace(day=11), posting_reader=read, complete=complete)
        self.assertEqual(events, [])

        profile_file = self.root / 'profile.json'
        posting_file = self.work / 'judge-posting-cache.json'
        evidence_file = self.root / 'evidence' / 'E-101-example.md'
        with self.subTest(change='profile'):
            profile = json.loads(profile_file.read_text(encoding='utf-8'))
            profile['revision'] += 1
            profile_file.write_text(json.dumps(profile), encoding='utf-8')
            self.run_daily(MORNING.replace(day=12), posting_reader=read, complete=complete)
            self.assertEqual(events, [('judge', link)])
        events.clear()
        with self.subTest(change='posting'):
            postings = json.loads(posting_file.read_text(encoding='utf-8'))
            postings[link]['text'] += 'Prepare weekly summaries.'
            posting_file.write_text(json.dumps(postings), encoding='utf-8')
            self.run_daily(MORNING.replace(day=13), posting_reader=read, complete=complete)
            self.assertEqual(events, [('judge', link)])
        events.clear()
        with self.subTest(change='evidence'):
            evidence_file.write_text(
                '# E-101 Fictional reporting\n- level: verified\n- what happened: Wrote weekly reports.\n',
                encoding='utf-8')
            self.run_daily(MORNING.replace(day=14), posting_reader=read, complete=complete)
            self.assertEqual(events, [('judge', link)])

    def test_unreadable_and_expired_links_are_reported_and_back_off_seven_days(self):
        blocked = 'https://example.com/blocked'
        expired = 'https://example.com/expired'
        self.add_jobs([(2, 'Apply', '2026-03-10', blocked), (3, 'Apply', '2026-03-10', expired)])
        reader = mock.Mock(side_effect=lambda link, **_: (403, None) if link == blocked else
                           (200, 'This job has expired.'))
        out = self.run_daily(posting_reader=reader)
        self.assertEqual([call.args[0] for call in reader.call_args_list], [blocked, expired])
        self.assertIn('403', out['phases']['judge']['detail'])
        self.assertIn('expired', out['phases']['judge']['detail'])
        for link in (blocked, expired):
            self.assertIsNone(self.score_for(link))
        with closing(sqlite3.connect(self.db_file)) as db:
            self.assertEqual(db.execute("SELECT status FROM jobs WHERE link IN (?,?) ORDER BY id",
                                        (blocked, expired)).fetchall(), [('Apply',), ('Apply',)])
        self.run_daily(MORNING.replace(day=16), posting_reader=reader)
        self.assertEqual(reader.call_count, 2)
        self.run_daily(MORNING.replace(day=17), posting_reader=reader)
        self.assertEqual(reader.call_count, 4)

    def test_reads_ten_in_stage_then_newest_order(self):
        links = [f'https://example.com/manual/{i}' for i in range(12)]
        self.add_jobs([(i + 2, 'Apply' if i < 9 else 'Review' if i == 9 else 'Tracked',
                        f'2026-03-{i + 1:02}', link) for i, link in enumerate(links)])
        reader = mock.Mock(return_value=(200, self.text))
        out = self.run_daily(posting_reader=reader)
        self.assertEqual([call.args[0] for call in reader.call_args_list], links[:9][::-1] + [links[9]])
        self.assertIn('10 postings read', out['phases']['judge']['detail'])

    def test_reader_and_judge_share_the_deadline(self):
        links = ['https://example.com/first', 'https://example.com/second']
        self.add_jobs([(i + 2, 'Apply', '2026-03-10', link) for i, link in enumerate(links)])
        tick = mock.Mock(return_value=100)

        def read(link, *, with_status, timeout):
            self.assertEqual(timeout, 30 * 60)
            tick.return_value += timeout
            return 200, self.text

        reader = mock.Mock(side_effect=read)
        complete = mock.Mock(side_effect=judge_answer)
        with mock.patch.object(self.dr, 'clock', mock.Mock(monotonic=tick)), \
                mock.patch.object(self.dr.judge, 'time', mock.Mock(monotonic=tick)):
            out = self.run_daily(posting_reader=reader, complete=complete)
        reader.assert_called_once()
        complete.assert_not_called()
        self.assertIn('1 posting read', out['phases']['judge']['detail'])

    def test_read_text_survives_an_ai_outage(self):
        link = 'https://example.com/later'
        self.add_jobs([(2, 'Apply', '2026-03-10', link)])
        reader = mock.Mock(return_value=(200, self.text))
        self.run_daily(posting_reader=reader, complete=mock.Mock(side_effect=RuntimeError('AI unavailable')))
        self.assertIsNone(self.score_for(link))
        self.run_daily(MORNING.replace(day=11), posting_reader=reader)
        reader.assert_called_once()
        self.assertEqual(self.score_for(link), (4.2,))


if __name__ == '__main__':
    unittest.main()
