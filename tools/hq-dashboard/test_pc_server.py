# Fictional fixtures and settings-aware expectations.
# Activation updates: Codex - Activation Builder, 2026-11-07.
"""Synthetic integration checks; no real workbook or AI calls."""
import hashlib
import http.client
import importlib.util
import json
import os
import re
from contextlib import closing
from pathlib import Path
import secrets
import socket
import sqlite3
import ssl
import subprocess
import tempfile
import threading
import time
import sys
import shutil
import unittest
import uuid
from types import SimpleNamespace
from unittest import mock
from urllib.parse import urlencode, urlsplit

import openpyxl

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('hq_pc', HERE / 'server.py')
hq = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hq)

# CHQ-7: Give one-time PowerShell startup costs a separate budget from the launcher.
POWERSHELL_WARMUP_TIMEOUT = 120
_powershell_warmed = False


def warm_powershell():
    global _powershell_warmed
    if _powershell_warmed:
        return
    command = (
        "$ErrorActionPreference = 'Stop'; "
        "Join-Path $PSHOME 'powershell.exe' | Out-Null; "
        "Get-Command Set-Content | Out-Null; "
        "$mutex = New-Object Threading.Mutex; $mutex.Dispose(); "
        "$sha = [Security.Cryptography.SHA256]::Create(); $sha.Dispose()"
    )
    subprocess.run(['powershell', '-NoProfile', '-Command', command],
                   stdin=subprocess.DEVNULL, capture_output=True, check=True,
                   timeout=POWERSHELL_WARMUP_TIMEOUT)
    _powershell_warmed = True


class StageHistory(unittest.TestCase):
    def test_replays_only_recorded_days_and_surviving_jobs(self):
        store = hq.daily_run.land_search.store
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE jobs (id INTEGER PRIMARY KEY, sheet TEXT, row INTEGER, status TEXT, first_seen TEXT);
            CREATE TABLE moves (id INTEGER PRIMARY KEY, job_id INTEGER, from_status TEXT, to_status TEXT, at TEXT);
        """)
        db.executemany('INSERT INTO jobs VALUES (?,?,?,?,?)', [
            (1, 'Example jobs', 2, 'Applied', '2026-01-02'),
            (2, 'Example jobs', 3, 'Skipped', '2026-01-05'),
            (3, 'Example jobs', 4, 'Offer', None),
        ])
        db.executemany('INSERT INTO moves VALUES (?,?,?,?,?)', [
            (1, 1, 'Tracked', 'Review', '2026-01-05T22:00:00+00:00'),
            (2, 1, 'Review', 'Apply', '2026-01-06T02:00:00+00:00'),
            (3, 1, 'Apply', 'Applied', '2026-01-06T06:00:00+00:00'),
            (4, 99, 'Applied', 'Rejected', '2026-01-01T12:00:00+00:00'),
        ])
        job_keys = {'Example jobs|2', 'Example jobs|3', 'Example jobs|4'}
        history, activity = hq.stage_history(db, store.stages.STAGES, '-06:00', job_keys)
        stages = dict(tracked=0, review=0, apply=0, applied=0, interview=0, offer=0, rejected=0, skipped=0)
        self.assertEqual(history, [
            dict(stages, date='2026-01-02', total=1, tracked=1),
            dict(stages, date='2026-01-05', total=2, apply=1, skipped=1),
            dict(stages, date='2026-01-06', total=2, applied=1, skipped=1),
        ])
        self.assertEqual(activity, [
            dict(key='Example jobs|2', date='2026-01-06', status='Applied'),
            dict(key='Example jobs|2', date='2026-01-05', status='Apply'),
            dict(key='Example jobs|2', date='2026-01-05', status='Review'),
            dict(key='Example jobs|3', date='2026-01-05'),
            dict(key='Example jobs|2', date='2026-01-02'),
        ])
        utc, _ = hq.stage_history(db, store.stages.STAGES, '+00:00', job_keys)
        self.assertEqual(utc[1], dict(stages, date='2026-01-05', total=2, review=1, skipped=1))


class RequestLimits(unittest.TestCase):
    def start_server(self, deadline=1, max_workers=2):
        self.started = threading.Semaphore(0)
        self.finished = threading.Semaphore(0)
        self.login_calls = []
        app = SimpleNamespace(host='', origin='')

        def login(password, client='127.0.0.1'):
            self.login_calls.append(password)
            return None, 401

        app.login = login
        started, finished = self.started, self.finished

        class Handler(hq.handler(app)):
            def setup(self):
                super().setup()
                started.release()

        class Server(hq.BoundedHTTPServer):
            def process_request_thread(self, request, client_address):
                try:
                    super().process_request_thread(request, client_address)
                finally:
                    finished.release()

        self.server = Server(('127.0.0.1', 0), Handler,
                             request_deadline_seconds=deadline, max_workers=max_workers)
        self.port = self.server.server_port
        app.host = f'127.0.0.1:{self.port}'
        app.origin = f'http://{app.host}'
        self.app = app
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()

        def cleanup():
            self.server.shutdown()
            self.server.server_close()
            thread.join(timeout=2)

        self.addCleanup(cleanup)

    def assert_login_page(self):
        c = http.client.HTTPConnection('127.0.0.1', self.port, timeout=2)
        try:
            c.request('GET', '/login', headers={'Host': self.app.host})
            r = c.getresponse()
            self.assertEqual(r.status, 200)
            self.assertIn(b'Sign in', r.read())
        finally:
            c.close()

    def test_slow_request_line_headers_and_login_body_have_absolute_deadline(self):
        self.start_server()
        prefixes = (
            b'GET /login HTTP/1.1',
            b'GET /login HTTP/1.1\r\nX-Slow: ',
            (f'POST /api/login HTTP/1.1\r\nHost: {self.app.host}\r\n'
             f'Origin: {self.app.origin}\r\nContent-Type: application/x-www-form-urlencoded\r\n'
             'Content-Length: 100\r\n\r\npassword=').encode(),
        )
        for prefix in prefixes:
            with self.subTest(prefix=prefix):
                stop = threading.Event()
                sent = []
                with socket.create_connection(('127.0.0.1', self.port), timeout=3) as client:
                    began = time.monotonic()
                    client.sendall(prefix)
                    self.assertTrue(self.started.acquire(timeout=2))

                    def trickle():
                        while not stop.wait(0.05):
                            try:
                                client.sendall(b'x')
                                sent.append(1)
                            except OSError:
                                return

                    writer = threading.Thread(target=trickle, daemon=True)
                    writer.start()
                    try:
                        try:
                            self.assertEqual(client.recv(1), b'')
                        except ConnectionResetError:
                            pass
                        self.assertLess(time.monotonic() - began, 2.5)
                        self.assertGreaterEqual(len(sent), 3)
                    finally:
                        stop.set()
                        writer.join(timeout=1)
                self.assertTrue(self.finished.acquire(timeout=2))
        self.assertEqual(self.login_calls, [])
        self.assert_login_page()
        c = http.client.HTTPConnection('127.0.0.1', self.port, timeout=2)
        try:
            c.request('POST', '/api/login', 'password=fictional', headers={
                'Host': self.app.host, 'Origin': self.app.origin,
                'Content-Type': 'application/x-www-form-urlencoded',
            })
            r = c.getresponse()
            self.assertEqual(r.status, 401)
            r.read()
            self.assertEqual(self.login_calls, ['fictional'])
        finally:
            c.close()

    def test_worker_cap_closes_extra_connection_and_releases_slots(self):
        self.start_server(deadline=5, max_workers=2)
        clients = []
        try:
            for _ in range(2):
                client = socket.create_connection(('127.0.0.1', self.port), timeout=2)
                clients.append(client)
                self.assertTrue(self.started.acquire(timeout=2))
            with socket.create_connection(('127.0.0.1', self.port), timeout=1) as extra:
                began = time.monotonic()
                try:
                    self.assertEqual(extra.recv(1), b'')
                except ConnectionResetError:
                    pass
                self.assertLess(time.monotonic() - began, 1)
            self.assertFalse(self.started.acquire(blocking=False))
            clients.pop().close()
            self.assertTrue(self.finished.acquire(timeout=2))
            # One slow connection remains open while the released slot serves normally.
            self.assert_login_page()
        finally:
            for client in clients:
                client.close()



class SaveNoticeUI(unittest.TestCase):
    # Offline UI regressions.
    def test_save_notice_lifecycle(self):
        from playwright.sync_api import sync_playwright, expect
        with sync_playwright() as p:
            browser = p.webkit.launch()
            page = browser.new_page(reduced_motion='reduce')
            page.route('**/*', lambda route: route.abort())
            tracker = (HERE.parent / 'tracker' / 'index.html').read_text(encoding='utf-8')
            css = tracker.split('<style>', 1)[1].split('</style>', 1)[0]
            css += (HERE / 'hosted' / 'pc.css').read_text(encoding='utf-8')
            page.set_content('<style>' + css + '</style><header class="top"></header>')
            # Deterministic time without sleeping, network, workbook writes or a provider.
            page.add_script_tag(content="""
                let tick=0, timerID=0; const timers=new Map();
                window.setTimeout=(fn,ms=0)=>{timers.set(++timerID,{fn,at:tick+ms});return timerID};
                window.clearTimeout=id=>timers.delete(id);
                window.advance=ms=>{const end=tick+ms;while(true){
                    const next=[...timers].filter(([,t])=>t.at<=end).sort((a,b)=>a[1].at-b[1].at)[0];
                    if(!next)break;tick=next[1].at;timers.delete(next[0]);next[1].fn();
                }tick=end};
                window.writes=[]; window.offline=false; window.dismissed=[];
            """)
            page.add_script_tag(content=(HERE / 'hosted' / 'pc-data.js').read_text(encoding='utf-8'))
            page.evaluate("""() => {
                pcFetch=async(path,options)=>{if(offline)throw Error('offline');
                    if(options){const {id}=JSON.parse(options.body);dismissed.push(id);
                        writes=writes.map(w=>w.id===id?{...w,status:'cancelled'}:w);return {}};
                    return {writes}};
                reloadJobs=async()=>{};
            }""")
            def poll(items):
                page.evaluate('(items)=>{writes=items;return pcWrites()}', items)

            saved = dict(id='fictional-1', label='<Example>', status='saved', message='Saved to your spreadsheet.')
            poll([])  # B5: the page opens first; only saves finished after that are announced.
            poll([saved])
            box = page.locator('#pc-saves')
            expect(box).to_be_visible()
            expect(box).to_have_attribute('role', 'status')
            expect(box).to_have_attribute('aria-live', 'polite')
            expect(box).to_have_class('banner n')
            expect(box).to_contain_text('<Example>: Saved to your spreadsheet.')
            self.assertEqual(box.locator('example').count(), 0, 'Untrusted labels must stay text')
            page.evaluate('advance(4000)')
            poll([saved])
            page.evaluate('advance(1000)')
            expect(box).to_be_hidden()
            poll([saved])
            expect(box).to_be_hidden()
            # A new message gets a fresh five seconds; pointer/focus pause expiry.
            waiting = dict(id='fictional-2', label='Example', status='waiting', message='Waiting for Excel')
            poll([waiting])
            page.evaluate('advance(4000)')
            applying = {**waiting, 'status': 'applying', 'message': 'Saving now'}
            poll([applying])
            page.evaluate('advance(1000)')
            expect(box).to_be_visible()
            box.dispatch_event('pointerenter')
            page.evaluate('advance(6000)')
            expect(box).to_be_visible()
            box.dispatch_event('pointerleave')
            page.evaluate('advance(5000)')
            expect(box).to_be_hidden()
            poll([waiting])
            box.locator('button').focus()
            page.evaluate('advance(6000)')
            expect(box).to_be_visible()
            page.evaluate('document.activeElement.blur();advance(5000)')
            expect(box).to_be_hidden()
            # An older failure must remain visible even alongside a newer waiting edit.
            for status in ('conflict', 'needs_check', 'failed'):
                error = dict(id='error-'+status, label='Example', status=status, message='Check spreadsheet')
                poll([waiting, error])
                expect(box).to_have_attribute('role', 'alert')
                expect(box).to_have_class('banner')
                page.evaluate('advance(10000)')
                expect(box).to_be_visible()
                expect(box).to_contain_text('1 edit waiting or saving')
                box.locator('button').click()
                self.assertEqual(page.evaluate('dismissed.at(-1)'), error['id'])
            poll([waiting, {**waiting, 'id': 'fictional-3'}])
            expect(box).to_contain_text('2 edits waiting or saving')
            self.assertEqual(page.locator('#pc-saves').count(), 1)
            page.evaluate('offline=true;pcWrites()')
            expect(box).to_contain_text('Server unreachable')
            page.evaluate('advance(10000)')
            expect(box).to_be_visible()
            box.get_by_role('button', name='Dismiss', exact=True).click()
            page.evaluate('pcWrites()')
            expect(box).to_be_hidden()
            page.evaluate('offline=false;writes=[];pcWrites()')
            expect(box).to_be_hidden()
            # Normal motion fades after the delay; reduced motion above hides immediately.
            page.mouse.move(0, 0)
            box.dispatch_event('pointerleave')
            page.evaluate('advance(0)')
            page.emulate_media(reduced_motion='no-preference')
            poll([saved])
            page.evaluate('advance(5000)')
            expect(box).to_have_class('banner n pc-save-fade')
            page.evaluate('advance(180)')
            expect(box).to_be_hidden()
            browser.close()


class Integration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Self-contained page fixture.
        fixture = tempfile.TemporaryDirectory(prefix='hq-pc-page-test-')
        cls.addClassCleanup(fixture.cleanup)
        dashboard = Path(fixture.name) / 'tools' / 'hq-dashboard'
        tracker = dashboard.parent / 'tracker'
        dashboard.mkdir(parents=True)
        tracker.mkdir()
        # Include the fixture's settings dependencies.
        for name in ('settings.example.json', 'settings.json'):
            source = HERE.parents[1] / name
            if source.is_file():
                shutil.copyfile(source, Path(fixture.name) / name)
        # Keep the server's existing HERE-based module loading in the fixture tree.
        for source, target in ((HERE, dashboard), (HERE.parent / 'tracker', tracker)):
            for path in [*source.glob('*.py'), *source.glob('*.json')]:  # stages.json: the store reads it (step 05a)
                shutil.copyfile(path, target / path.name)
        page_spec = importlib.util.spec_from_file_location('pc_page_fixture', HERE / 'port_tracker.py')
        page = importlib.util.module_from_spec(page_spec)
        page_spec.loader.exec_module(page)
        # Read tracked UI sources, but generate the real PC page only in temporary storage.
        page.HERE = dashboard
        with mock.patch.object(sys, 'argv', ['port_tracker.py', '--backend', 'pc']):
            page.main()
        paths = mock.patch.object(hq, 'HERE', dashboard)
        paths.start()
        cls.addClassCleanup(paths.stop)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='hq-pc-test-')
        self.state = Path(self.tmp.name)
        self.password = secrets.token_urlsafe(24)
        salt = secrets.token_hex(16)
        (self.state / 'password.json').write_text(json.dumps({'salt': salt, 'hash': hq.password_hash(self.password, salt)}))
        self.book = self.state / 'fictional.xlsx'
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = 'Fictional jobs'
        ws.append(['#', 'Company', 'Role', 'My status', 'Date applied', 'Notes', 'Link'])
        ws.append([1, 'Example Company', 'Example Engineer', 'Review', '', 'Example only', 'https://example.com/job'])
        wb.save(self.book)
        wb.close()
        self.app = hq.App(self.state, self.book, 'http://127.0.0.1')
        self.app.scan_log_dir = self.state
        self.app.cv_work = self.state
        self.server = hq.BoundedHTTPServer(('127.0.0.1', 0), hq.handler(self.app))
        self.port = self.server.server_port
        self.app.origin = f'http://127.0.0.1:{self.port}'
        self.app.host = f'127.0.0.1:{self.port}'
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.cookie = ''

    def tearDown(self):
        self.stop_server()
        self.tmp.cleanup()

    def stop_server(self):
        if self.server is None:
            return
        self.app.queue.stop()
        self.app.ai.stop()
        self.app.search.stop()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        # A page poll may still be answered after shutdown; it must finish before the state folder goes.
        self.assertTrue(self.server.wait_for_requests(10), 'a request was still running 10 s after the server stopped')
        self.server = None

    def test_stop_server_waits_for_a_request_still_reading_the_queue(self):
        """CHQ-43: a page poll still being answered when a test ends must not keep the queue file open."""
        self.login()
        reading, release = threading.Event(), threading.Event()
        recent, replies = self.app.queue.recent, []

        def slow_recent():
            with self.app.queue.connect():  # the poll holds the queue file, as a slow computer does
                reading.set()
                release.wait(10)
            return recent()

        self.app.queue.recent = slow_recent
        poll = threading.Thread(target=lambda: replies.append(self.request('GET', '/api/writes')[0]), daemon=True)
        poll.start()
        self.assertTrue(reading.wait(5))
        server_loop = self.thread

        def release_after_the_server_loop_ends():
            server_loop.join(10)
            time.sleep(0.5)  # stop_server() without its wait would already be past this point
            release.set()

        threading.Thread(target=release_after_the_server_loop_ends, daemon=True).start()
        self.stop_server()
        # Nothing may still hold the queue file once the server is stopped.
        queue_file = self.state / 'pending-writes.sqlite3'
        queue_file.rename(queue_file.with_suffix('.moved'))
        poll.join(5)
        self.assertEqual(replies, [200])

    def request(self, method, path, data=None, origin=True, host=None):
        headers = {'Host': host or self.app.host, 'Cookie': self.cookie}
        if origin:
            headers['Origin'] = origin if isinstance(origin,str) else self.app.origin
        if path == '/api/login':
            body = urlencode({'password': data or ''})
            headers['Content-Type'] = 'application/x-www-form-urlencoded'
        else:
            body = json.dumps(data) if data is not None else None
            headers['Content-Type'] = 'application/json'
        c = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        c.request(method, path, body, headers)
        r = c.getresponse()
        result = r.status, dict(r.getheaders()), r.read()
        c.close()
        return result

    def login(self):
        status, headers, _ = self.request('POST', '/api/login', self.password)
        self.assertEqual(status, 303)
        self.cookie = headers['Set-Cookie'].split(';')[0]
        return headers

    def data(self):
        status, _, body = self.request('GET', '/api/data')
        self.assertEqual(status, 200)
        return json.loads(body)

    def edit(self, **extra):
        d = self.data()
        p = dict(sheet='Fictional jobs', row=2, version=d['version'], expect={'Company': 'Example Company', 'Role': 'Example Engineer'}, note='Saved fictional note',requestId=str(uuid.uuid4()))
        p.update(extra)
        return self.request('POST', '/api/update', p)

    def dismiss_latest(self):
        item = self.app.queue.recent()[0]
        self.assertEqual(self.request('POST','/api/writes/dismiss',{'id':item['id']})[0],200)

    def test_queue_survives_restart_and_retries_once(self):
        self.login()
        lock = self.book.with_name('~$' + self.book.name)
        lock.touch()
        request_id = str(uuid.uuid4())
        self.assertEqual(self.edit(note='Wait for Excel',requestId=request_id)[0],202)
        self.assertEqual(self.edit(note='Second edit blocked')[0],400)
        app2 = hq.App(self.state,self.book,self.app.origin)
        self.assertEqual(app2.queue.get(request_id)['status'],'waiting')
        lock.unlink()
        app2.queue.process_one()
        self.assertEqual(app2.queue.get(request_id)['status'],'saved')
        self.assertEqual(self.data()['jobs'][0]['Notes'],'Wait for Excel')
        version = self.app.tracker.version()
        app2.queue.process_one()
        self.assertEqual(self.app.tracker.version(),version)

    def test_queue_changed_workbook_requires_confirmation(self):
        self.login()
        lock = self.book.with_name('~$' + self.book.name)
        lock.touch()
        self.assertEqual(self.edit(note='Pending note')[0],202)
        lock.unlink()
        wb = openpyxl.load_workbook(self.book)
        wb.active.cell(2,6).value='Edited on PC'
        wb.save(self.book)
        wb.close()
        self.app.queue.process_one()
        self.assertEqual(self.app.queue.recent()[0]['status'],'conflict')
        self.assertEqual(self.data()['jobs'][0]['Notes'],'Edited on PC')
        self.dismiss_latest()

    def test_idempotent_add_and_interrupted_write(self):
        self.login()
        p={'sheet':'Fictional jobs','Company':'Another Example','Role':'Test','version':self.data()['version'],'requestId':str(uuid.uuid4())}
        self.assertEqual(self.request('POST','/api/add',p)[0],200)
        self.assertEqual(self.request('POST','/api/add',p)[0],200)
        self.assertEqual(len(self.data()['jobs']),2)
        p['Company']='Different payload'
        self.assertEqual(self.request('POST','/api/add',p)[0],400)
        with self.app.queue.connect() as db, db:
            db.execute("UPDATE edits SET status='applying' WHERE id=?",(p['requestId'],))
        app2=hq.App(self.state,self.book,self.app.origin)
        self.assertEqual(app2.queue.recent()[0]['status'],'needs_check')
        app2.queue.process_one()
        self.assertEqual(len(self.data()['jobs']),2)

    def test_data_carries_the_daily_run_banner(self):
        # Piece 2c: the run record sits next to the tracker; none yet means "hasn't run yet".
        self.login()
        banner = self.data()['daily_run']
        self.assertEqual(banner['state'], 'never')
        self.assertEqual(banner['message'], "Daily search hasn't run yet.")
        self.assertFalse((self.book.parent / 'daily-runs.sqlite3').exists())

    def test_data_reports_paused_daily_search_before_first_run(self):
        self.login()
        load = hq.hq_settings.load
        with mock.patch.object(hq.hq_settings, 'load', side_effect=lambda: dict(load(), daily_run={'enabled': False})):
            banner = self.data()['daily_run']
        self.assertEqual(banner['tone'], 'n')
        self.assertEqual(banner['message'], 'Daily search is paused.')
        self.assertIsNone(banner['last_success'])

    def test_data_handles_non_mapping_daily_run(self):
        self.login()
        load = hq.hq_settings.load
        for config in (None, False, 'paused', ['06:00']):
            with self.subTest(config=config), mock.patch.object(
                    hq.hq_settings, 'load', side_effect=lambda: dict(load(), daily_run=config)):
                self.assertEqual(self.data()['daily_run']['state'], 'never')

    def cv_trim_fixture(self, roles=4, bullets=7, tail=''):
        posting_id = str(uuid.uuid4())
        lines, claims, entries = ['## Experience'], [], {}
        for role in range(roles):
            title = f'Analyst | Fictional Studio {role} | 2024'
            lines.append('### ' + title)
            for bullet in range(bullets):
                key = f'E-{100 + role * bullets + bullet:03}'
                claim = (f'Checked sample {role}.{bullet} and prepared fictional records for the monthly reporting '
                         'exercise and comprehensive documentation reconciliation.')
                lines.append('- ' + claim)
                claims.append({'text': claim, 'evidence': [key]})
                entries[key] = {'text': claim, 'roles': [title]}
        content = '\n'.join(lines) + '\n' + tail
        record = {'role': 'Fictional analyst', 'reviewed': True, 'review': {'result': 'clear'},
                  'fit': {'cv_markdown': content, 'cv_claims': claims, 'sources': list(entries)}}
        self.app.ai.bank_loader = lambda: {'entries': entries}
        with self.app.ai.connect() as db, db:
            db.execute('INSERT INTO postings VALUES (?, ?)', (posting_id, json.dumps(record)))
        return posting_id, record

    def cv_trim_request(self, action, posting_id, **fields):
        status, _, body = self.request('POST', '/api/ai/cv-trim/' + action, {'id': posting_id, **fields})
        return status, json.loads(body)

    def test_cv_page_warning_is_only_for_long_drafts(self):
        self.login()
        short, _ = self.cv_trim_fixture(roles=1, bullets=1)
        long, _ = self.cv_trim_fixture()
        status, _, body = self.request('GET', '/api/ai/state')
        self.assertEqual(status, 200, body)
        fits = {posting['_id']: posting['fit'] for posting in json.loads(body)['postings']}
        self.assertNotIn('cv_page_warning', fits[short])
        self.assertRegex(fits[long]['cv_page_warning'], r'^About \d+\.\d pages\. A CV should fit on one\.$')

    def test_cv_trim_preview_is_read_only_and_apply_deletes_exactly_its_lines(self):
        self.login()
        posting_id, record = self.cv_trim_fixture()
        status, preview = self.cv_trim_request('preview', posting_id)
        self.assertEqual(status, 200, preview)
        self.assertTrue(preview['removed'])
        self.assertLessEqual(preview['pages'], 1)
        self.assertEqual(self.app.ai.posting(posting_id), record)
        status, reply = self.cv_trim_request('apply', posting_id, draftHash=preview['draftHash'],
                                             previewHash=preview['previewHash'])
        self.assertEqual(status, 200, reply)
        saved = self.app.ai.posting(posting_id)
        expected = record['fit']['cv_markdown'].splitlines()
        for line in preview['removed']:
            expected.remove(line)
        self.assertEqual(saved['fit']['cv_markdown'].splitlines(), expected)
        claims = [claim for claim in record['fit']['cv_claims'] if claim['text'] in saved['fit']['cv_markdown']]
        self.assertEqual(saved['fit']['cv_claims'], claims)
        self.assertEqual(saved['fit']['sources'], [claim['evidence'][0] for claim in claims])
        self.assertFalse(saved['reviewed'])
        self.assertIsNone(saved['review'])

    def test_cv_trim_apply_refuses_a_changed_draft(self):
        self.login()
        posting_id, record = self.cv_trim_fixture()
        status, preview = self.cv_trim_request('preview', posting_id)
        self.assertEqual(status, 200, preview)
        with self.app.ai.connect() as db, db, self.app.ai.edit_posting(db, posting_id) as latest:
            latest['fit']['cv_markdown'] += '\n'
        changed = self.app.ai.posting(posting_id)
        status, reply = self.cv_trim_request('apply', posting_id, draftHash=preview['draftHash'],
                                             previewHash=preview['previewHash'])
        self.assertEqual(status, 400, reply)
        self.assertIn('changed', reply['error'])
        self.assertEqual(self.app.ai.posting(posting_id), changed)

    def test_cv_trim_apply_refuses_a_draft_that_still_does_not_fit(self):
        self.login()
        posting_id, record = self.cv_trim_fixture(tail='## Training\n' + 'Fictional course.\n' * 72)
        status, preview = self.cv_trim_request('preview', posting_id)
        self.assertEqual(status, 200, preview)
        self.assertGreater(preview['pages'], 1)
        status, reply = self.cv_trim_request('apply', posting_id, draftHash=preview['draftHash'],
                                             previewHash=preview['previewHash'])
        self.assertEqual(status, 400, reply)
        self.assertIn('still', reply['error'])
        self.assertEqual(self.app.ai.posting(posting_id), record)

    def test_cv_trim_routes_require_sign_in(self):
        posting_id, record = self.cv_trim_fixture()
        for action in ('preview', 'apply'):
            with self.subTest(action=action):
                self.assertEqual(self.cv_trim_request(action, posting_id)[0], 401)
        self.assertEqual(self.app.ai.posting(posting_id), record)

    def test_cv_trim_refuses_tag_lines(self):
        self.login()
        posting_id, record = self.cv_trim_fixture(tail='[DRAFT]\n')
        status, reply = self.cv_trim_request('preview', posting_id)
        self.assertEqual(status, 400, reply)
        self.assertIn('came back with a marker line', reply['error'])
        self.assertEqual(self.app.ai.posting(posting_id), record)

    def test_cv_trim_system_exit_is_a_normal_error(self):
        self.login()
        posting_id, record = self.cv_trim_fixture()
        loader = mock.Mock(side_effect=SystemExit('The original lines could not be preserved.'))
        with mock.patch.dict(self.app.ai.preview_cv_trim.__globals__, _load_cv_onepage=loader):
            status, reply = self.cv_trim_request('preview', posting_id)
        self.assertEqual(status, 400, reply)
        self.assertEqual(reply['error'], 'The original lines could not be preserved.')
        self.assertEqual(self.app.ai.posting(posting_id), record)

    def test_cv_trim_does_not_apply_a_different_proposal(self):
        self.login()
        posting_id, record = self.cv_trim_fixture()
        status, preview = self.cv_trim_request('preview', posting_id)
        self.assertEqual(status, 200, preview)
        status, reply = self.cv_trim_request('apply', posting_id, draftHash=preview['draftHash'],
                                             previewHash='0' * 64)
        self.assertEqual(status, 400, reply)
        self.assertIn('proposed trim changed', reply['error'])
        self.assertEqual(self.app.ai.posting(posting_id), record)

    def test_cv_trim_preserves_evidence_for_kept_headings_and_cover_letter(self):
        self.login()
        posting_id, _ = self.cv_trim_fixture()
        tasks = self.app.ai
        bank = tasks.bank_loader()
        title = 'Coordinator | Fictional Studio | 2022'
        bank['entries']['E-901'] = {'text': 'Fictional position.', 'roles': [title]}
        bank['entries']['E-902'] = {'text': 'Fictional letter.'}
        letter_claims = [{'text': 'Fictional letter.', 'evidence': ['E-902']}]
        with tasks.connect() as db, db, tasks.edit_posting(db, posting_id) as record:
            fit = record['fit']
            fit['cv_markdown'] += '### ' + title + '\n'
            fit['sources'] += ['E-901', 'E-902']
            fit.update(cover_letter_markdown='Fictional letter.', letter_claims=letter_claims)
        status, preview = self.cv_trim_request('preview', posting_id)
        self.assertEqual(status, 200, preview)
        status, reply = self.cv_trim_request('apply', posting_id, draftHash=preview['draftHash'],
                                             previewHash=preview['previewHash'])
        self.assertEqual(status, 200, reply)
        fit = tasks.posting(posting_id)['fit']
        self.assertIn('E-901', fit['cv_sources'])
        self.assertNotIn('E-902', fit['cv_sources'])
        self.assertEqual(fit['letter_sources'], ['E-902'])
        self.assertEqual(fit['letter_claims'], letter_claims)

    def test_cv_trim_refuses_when_remaining_claims_no_longer_match_the_bank(self):
        self.login()
        posting_id, record = self.cv_trim_fixture()
        status, preview = self.cv_trim_request('preview', posting_id)
        self.assertEqual(status, 200, preview)
        for entry in self.app.ai.bank_loader()['entries'].values():
            entry['text'] = 'Different fictional evidence.'
        status, reply = self.cv_trim_request('apply', posting_id, draftHash=preview['draftHash'],
                                             previewHash=preview['previewHash'])
        self.assertEqual(status, 400, reply)
        self.assertIn('evidence', reply['error'])
        self.assertEqual(self.app.ai.posting(posting_id), record)

    def test_cv_trim_keeps_sources_for_generated_skills_and_fixed_lines(self):
        self.login()
        posting_id, _ = self.cv_trim_fixture()
        tasks = self.app.ai
        bank = tasks.bank_loader()
        bank['entries'].update({
            'E-901': {'text': 'Fictional spreadsheet practice.', 'skills': ['Spreadsheets']},
            'E-902': {'text': 'Fictional diploma.'},
            'E-903': {'text': 'Fictional course.'},
        })
        fixed = {'name': 'Education', 'lines': [
            {'from': 'text', 'entries': ['E-902', 'E-903'], 'join': ' | '}]}
        fixed_claim = {'text': 'Fictional diploma. | Fictional course.', 'kind': 'bullet',
                       'evidence': ['E-902', 'E-903']}
        with tasks.connect() as db, db, tasks.edit_posting(db, posting_id) as record:
            fit = record['fit']
            fit['cv_markdown'] += ('## Skills\n- **Tools:** Spreadsheets\n## Education\n'
                                   + fixed_claim['text'] + '\n')
            fit['sources'] += ['E-901', 'E-902', 'E-903']
            fit['cv_claims'].append(fixed_claim)
        settings = tasks.apply_cv_trim.__func__.__globals__['SETTINGS']
        with mock.patch.dict(settings, cv_fixed_sections=[fixed], cv_skills_placement='end',
                             cv_skill_groups={'Tools': ['Spreadsheets']}):
            status, preview = self.cv_trim_request('preview', posting_id)
            self.assertEqual(status, 200, preview)
            status, reply = self.cv_trim_request('apply', posting_id, draftHash=preview['draftHash'],
                                                 previewHash=preview['previewHash'])
        self.assertEqual(status, 200, reply)
        fit = tasks.posting(posting_id)['fit']
        self.assertEqual(fit['cv_sources'][-3:], ['E-901', 'E-902', 'E-903'])
        self.assertIn(fixed_claim, fit['cv_claims'])

    def test_link_and_draft_preserve_each_others_updates_in_both_orders(self):
        self.login()
        job_id = self.data()['jobs'][0]['_id']
        tasks = self.app.ai
        tasks.bank_loader = lambda: {'rubric_version': 'v3.2', 'rules': 'Fictional evidence only.',
                                     'entries': {'E-999': {'text': 'Fictional letter.'}}}
        letter = {'cover_letter_markdown': 'Fictional letter.', 'sources': ['E-999'],
                  'claims': [{'text': 'Fictional letter.', 'evidence': ['E-999']}]}
        for first in ('link', 'draft'):
            with self.subTest(first=first):
                posting_id = str(uuid.uuid4())
                record = {'jobId': '', 'text': 'Fictional posting.', 'reviewed': True, 'review': {},
                          'fit': {'cv_markdown': 'Fictional CV.'}}
                with tasks.connect() as db, db:
                    db.execute('INSERT INTO postings VALUES (?, ?)', (posting_id, json.dumps(record)))
                task_id = tasks.submit({'kind': 'letter', 'postingId': posting_id, 'withoutSentiment': True,
                                        'requestId': str(uuid.uuid4())})

                def link():
                    status, _, body = self.request('POST', '/api/ai/link', {'id': posting_id, 'jobId': job_id})
                    self.assertEqual(status, 200, body)

                if first == 'link':
                    def runner(*args):
                        link()
                        return letter

                    tasks.runner = runner
                    tasks.process_one()
                else:
                    tasks.runner = lambda *args: letter
                    app_data = self.app.data

                    def data_after_draft():
                        tasks.process_one()
                        return app_data()

                    with mock.patch.object(self.app, 'data', side_effect=data_after_draft):
                        link()
                task = next(task for task in tasks.list_tasks() if task['id'] == task_id)
                self.assertEqual(task['status'], 'done', task['message'])
                saved = tasks.posting(posting_id)
                self.assertEqual(saved['jobId'], job_id)
                self.assertEqual(saved['fit']['cover_letter_markdown'], 'Fictional letter.')
                self.assertEqual(saved['fit']['cv_markdown'], 'Fictional CV.')
                self.assertFalse(saved['reviewed'])

    def test_authentication_and_logout(self):
        self.assertEqual(self.request('GET', '/')[0], 303)
        self.assertEqual(self.request('GET', '/api/data')[0], 401)
        headers = self.login()
        for flag in ('Secure', 'HttpOnly', 'SameSite=Strict'):
            self.assertIn(flag, headers['Set-Cookie'])
        self.assertEqual(len(self.data()['jobs']), 1)
        self.assertEqual(self.request('GET', '/')[0], 200)
        self.assertEqual(self.request('POST', '/api/logout', {})[0], 200)
        self.assertEqual(self.request('GET', '/api/data')[0], 401)

    def test_host_origin_and_route_boundaries(self):
        self.login()
        self.assertEqual(self.request('GET', '/api/data', host='evil.example')[0], 404)
        self.assertEqual(self.request('POST', '/api/update', {}, origin=False)[0], 403)
        self.assertEqual(self.request('POST', '/api/update', {}, origin='null')[0],403)
        self.assertEqual(self.request('POST', '/api/update', {}, origin='https://evil.example')[0],403)
        self.assertEqual(self.request('GET','/login')[1]['Referrer-Policy'],'same-origin')
        for path in ('/server.py', '/../../work/applications-tracker.xlsx', '/.env', '/api/exec'):
            self.assertEqual(self.request('GET', path)[0], 404)

    def test_edits_stale_rows_and_excel_lock(self):
        self.login()
        self.assertEqual(self.edit()[0], 200)
        self.assertEqual(self.data()['jobs'][0]['Notes'], 'Saved fictional note')
        self.assertEqual(self.edit(version='stale')[0], 409)
        self.dismiss_latest()
        self.assertEqual(self.edit(expect={'Company': 'Wrong company', 'Role': 'Example Engineer'})[0], 409)
        self.dismiss_latest()
        lock = self.book.with_name('~$' + self.book.name)
        lock.touch()
        self.assertEqual(self.edit(note='Do not save')[0], 202)
        lock.unlink()
        self.assertEqual(self.data()['jobs'][0]['Notes'], 'Saved fictional note')

    def test_formula_and_long_text_rejected(self):
        self.login()
        self.assertEqual(self.edit(note='=1+1')[0], 400)
        self.assertEqual(self.edit(note='x' * 32768)[0], 400)
        self.assertEqual(self.edit(note='😀' * 17000)[0], 400)

    def test_add_formula_after_whitespace_rejected(self):
        self.login()
        expected = None
        for note in ('=1+1', ' \t=1+1', '\u2003\u00a0=1+1', '\x01\t=1+1', '\u200b\ufeff=1+1'):
            with self.subTest(note=repr(note)):
                p = {'sheet': 'Fictional jobs', 'Company': 'Second Example', 'Role': 'Test role',
                     'Notes': note, 'version': self.data()['version'], 'requestId': str(uuid.uuid4())}
                status, _, raw = self.request('POST', '/api/add', p)
                self.assertEqual(status, 400)
                body = json.loads(raw)
                self.assertEqual(body['write']['status'], 'failed')
                # Compare the response body except per-request identifiers and timestamps.
                for key in ('id', 'created', 'updated'):
                    body['write'].pop(key)
                expected = body if expected is None else expected
                self.assertEqual(body, expected)
                self.assertEqual(len(self.data()['jobs']), 1)

    def test_tracker_formula_text_saved_as_string(self):
        tracker = self.app.tracker
        for note in ('=1+1', ' \t=1+1', '\u2003=1+1', '\u200b=1+1', ' Ordinary note '):
            with self.subTest(note=repr(note)):
                row, _ = tracker.add({'sheet': 'Fictional jobs', 'Company': 'Second Example',
                                      'Role': 'Test role', 'Notes': note})
                tracker.update({'sheet': 'Fictional jobs', 'row': 2, 'note': note})
                wb = openpyxl.load_workbook(self.book)
                try:
                    self.assertEqual(wb.active.cell(row, 6).value, note.strip())
                    self.assertEqual(wb.active.cell(row, 6).data_type, 's')
                    self.assertEqual(wb.active.cell(2, 6).value, note)
                    self.assertEqual(wb.active.cell(2, 6).data_type, 's')
                finally:
                    wb.close()

    def test_login_oversize_rejected_before_body_read(self):
        # Send headers only: waiting for the declared body must fail this test.
        c = http.client.HTTPConnection('127.0.0.1', self.port, timeout=2)
        try:
            c.putrequest('POST', '/api/login', skip_host=True)
            c.putheader('Host', self.app.host)
            c.putheader('Origin', self.app.origin)
            c.putheader('Content-Type', 'application/x-www-form-urlencoded')
            c.putheader('Content-Length', '4097')
            c.endheaders()
            r = c.getresponse()
            self.assertEqual(r.status, 413)
            self.assertEqual(r.read(), b'')
        finally:
            c.close()

    def test_add_and_read_external_save(self):
        self.login()
        p = {'sheet': 'Fictional jobs', 'Company': 'Second Example', 'Role': 'Test role', 'version': self.data()['version'],'requestId':str(uuid.uuid4())}
        self.assertEqual(self.request('POST', '/api/add', p)[0], 200)
        self.assertEqual(len(self.data()['jobs']), 2)
        wb = openpyxl.load_workbook(self.book)
        wb.active.cell(2, 6).value = 'Fictional scan result'
        wb.save(self.book)
        wb.close()
        self.assertEqual(self.data()['jobs'][0]['Notes'], 'Fictional scan result')

    def test_lockout_survives_restart(self):
        for _ in range(5):
            self.assertEqual(self.request('POST', '/api/login', 'wrong')[0], 401)
        self.assertEqual(self.request('POST', '/api/login', self.password)[0], 429)
        app2 = hq.App(self.state, self.book, self.app.origin)
        self.assertEqual(app2.login(self.password)[1], 429)

    def test_local_unlock_clears_lockout_without_restart(self):
        for _ in range(5):
            self.assertEqual(self.request('POST', '/api/login', 'wrong')[0], 401)
        self.assertEqual(self.app.login(self.password)[1], 429)
        hq.unlock(self.state)
        self.assertEqual(self.app.login(self.password)[1], 200)

    def forwarded_login(self, password, forwarded):
        # The server only listens on loopback; Funnel sets X-Forwarded-For to the client address.
        c = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        c.request('POST', '/api/login', urlencode({'password': password}), {
            'Host': self.app.host, 'Origin': self.app.origin, 'X-Forwarded-For': forwarded,
            'Content-Type': 'application/x-www-form-urlencoded'})
        r = c.getresponse()
        r.read()
        c.close()
        return r.status

    def test_chq1_lockout_is_per_address_and_owner_can_still_sign_in(self):
        # CHQ-1: five failures lock only that address; the owner signs in from another one.
        stranger, owner = '203.0.113.7', '203.0.113.8'
        err = __import__('io').StringIO()
        with mock.patch.object(sys, 'stderr', err):
            for _ in range(5):
                self.assertEqual(self.forwarded_login('wrong-guess', stranger), 401)
        self.assertEqual(self.forwarded_login(self.password, stranger), 429)
        self.assertEqual(self.forwarded_login(self.password, owner), 303)
        # A direct local sign-in (no proxy header) is not locked either.
        self.assertEqual(self.request('POST', '/api/login', self.password)[0], 303)
        # The lock is logged with address, never the password.
        self.assertIn(stranger, err.getvalue())
        self.assertNotIn('wrong-guess', err.getvalue())
        # The lock survives a restart, still only for that address.
        app2 = hq.App(self.state, self.book, self.app.origin)
        self.assertEqual(app2.login(self.password, stranger)[1], 429)
        self.assertEqual(app2.login(self.password, owner)[1], 200)
        hq.unlock(self.state)
        self.assertEqual(app2.login(self.password, stranger)[1], 200)

    def test_chq1_client_cannot_pick_its_own_address(self):
        # A client-written X-Forwarded-For entry is ignored; only the last (proxy-added) hop counts.
        for n in range(5):
            self.assertEqual(self.forwarded_login('wrong', f'198.51.100.{n}, 203.0.113.7'), 401)
        self.assertEqual(self.forwarded_login(self.password, '198.51.100.99, 203.0.113.7'), 429)
        # IPv6 clients are grouped by /64, so rotating the interface part does not reset the count.
        for n in range(5):
            self.assertEqual(self.forwarded_login('wrong', f'2001:db8:1:2::{n + 1}'), 401)
        self.assertEqual(self.forwarded_login(self.password, '2001:db8:1:2::99'), 429)
        self.assertEqual(self.forwarded_login(self.password, '2001:db8:1:3::1'), 303)

    def test_health_requires_completion_marker(self):
        self.assertEqual(self.app.health()['scan']['state'],'unknown')
        log=self.state/hq.load_component('hq_settings').load()['scan_log_glob'].replace('*','2026-11-04')
        log.write_text('=== example start ===\n')
        self.assertEqual(self.app.health()['scan']['state'],'unconfirmed')
        log.write_text('=== 2026-11-04T11:38:14+00:00 end (exit 0) ===\n')
        self.assertEqual(self.app.health()['scan']['state'],'finished')
        log.write_text('=== 2026-11-04T11:38:14+00:00 end (exit 1) ===\n')
        self.assertEqual(self.app.health()['scan']['state'],'failed')

    def test_public_search_auth_contract_and_explicit_workbook_save(self):
        # No network or real workbook.
        source={'id':'example','label':'Example Discovery','provider':'greenhouse','board':'example'}
        self.app.search.sources=(source,)
        self.app.search.fetcher=lambda _: {'jobs':[{'title':'AI Workflow Engineer','location':{'name':'Remote'},'absolute_url':'https://example.org/jobs/new'}]}
        payload={'query':'AI','location':'','remote':True,'requestId':str(uuid.uuid4())}
        self.assertEqual(self.request('GET','/api/search/state')[0],401)
        self.assertEqual(self.request('POST','/api/search/submit',payload)[0],401)
        self.login()
        self.assertEqual(self.request('POST','/api/search/submit',payload,origin='https://other.example')[0],403)
        status,_,raw=self.request('POST','/api/search/submit',payload)
        self.assertEqual(status,202)
        key=json.loads(raw)['id']
        self.assertEqual(self.request('POST','/api/search/submit',payload)[0],202)
        self.app.search.process_one()
        state=json.loads(self.request('GET','/api/search/state')[2])
        item=state['searches'][0]
        self.assertEqual((item['id'],item['status']),(key,'completed'))
        self.assertEqual(item['results'][0]['link'],'https://example.org/jobs/new')
        self.assertEqual(len(self.data()['jobs']),1,'Discovery must not silently add a tracker row')
        result=item['results'][0]
        add={'sheet':'Fictional jobs','Company':result['company'],'Role':result['role'],'Link':result['link'],
             'My status':'Tracked','version':self.data()['version'],'requestId':str(uuid.uuid4())}
        self.assertEqual(self.request('POST','/api/add',add)[0],200)
        self.assertEqual(len(self.data()['jobs']),2)
        self.assertEqual(self.request('POST','/api/search/submit',{**payload,'query':'AI','url':'http://localhost/private'})[0],400)

    def test_other_process_writer_lock_queues_edit(self):
        self.login()
        ready=self.state/'lock-ready'
        code='''import importlib.util,sys
from pathlib import Path
s=importlib.util.spec_from_file_location('fixture_lock',sys.argv[1])
m=importlib.util.module_from_spec(s)
s.loader.exec_module(m)
with m.workbook_lock(sys.argv[2]):
    Path(sys.argv[3]).touch()
    sys.stdin.readline()
'''
        child=subprocess.Popen([sys.executable,'-I','-c',code,str(HERE.parent/'tracker'/'workbook_lock.py'),str(self.book),str(ready)],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        try:
            deadline=time.monotonic()+5
            while not ready.exists() and time.monotonic()<deadline and child.poll() is None:
                time.sleep(.05)
            self.assertTrue(ready.exists(),'Lock fixture failed to start')
            self.assertEqual(self.edit(note='After scan lock')[0],202)
            child.communicate('\n',timeout=5)
            self.assertEqual(child.returncode,0)
            self.app.queue.process_one()
            self.assertEqual(self.data()['jobs'][0]['Notes'],'After scan lock')
        finally:
            if child.poll() is None:
                child.kill()
                child.communicate(timeout=5)

    def test_scan_launcher_coordinates_without_real_scan(self):
        root=self.state/'scan-fixture'
        (root/'work'/'logs').mkdir(parents=True)
        book=root/'work'/'applications-tracker.xlsx'
        shutil.copyfile(self.book,book)
        # Synthetic launcher only; no ignored local script or provider is needed.
        #
        launcher=r'''$repo = 'C:\Fictional\JobSearchHQ'
$book = [IO.Path]::GetFullPath((Join-Path $repo 'work\applications-tracker.xlsx')).ToLowerInvariant()
$sha = [Security.Cryptography.SHA256]::Create()
try {
    $hash = [BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($book))).Replace('-', '').ToLowerInvariant()
} finally { $sha.Dispose() }
$mutex = New-Object Threading.Mutex($false, ('Global\JobSearchHQ-Workbook-' + $hash.Substring(0, 24)))
$owned = $false
try {
    try { $owned = $mutex.WaitOne(0) }
    catch [Threading.AbandonedMutexException] { $owned = $true }
    if (-not $owned) { exit 1 }
    $result = claude
    $code = $global:LASTEXITCODE
    $log = Join-Path $repo 'work\logs\scan-fictional.log'
    @($result, "=== fictional end (exit $code) ===") | Set-Content -LiteralPath $log -Encoding UTF8
    exit $code
} finally {
    if ($owned) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
}
'''
        old="$repo = 'C:\\Fictional\\JobSearchHQ'"
        self.assertEqual(launcher.count(old),1)
        launcher=launcher.replace(old,"$repo = '"+str(root).replace("'","''")+"'")
        # A function shadows the provider executable. This fixture never invokes AI.
        fake='''function global:claude {
    $global:LASTEXITCODE = 0
    '{"result":"Synthetic scan only","subtype":"success","total_cost_usd":0,"num_turns":0,"duration_ms":1,"is_error":false}'
}
'''
        script=self.state/'synthetic-scan.ps1'
        script.write_text(fake+launcher,encoding='utf-8-sig')
        command=['powershell','-NoProfile','-File',str(script)]
        warm_powershell()
        with self.app.tracker.workbook_lock(book):
            blocked=subprocess.run(command,stdin=subprocess.DEVNULL,capture_output=True,text=True,timeout=15)
        self.assertEqual(blocked.returncode,1,blocked.stderr)
        self.assertFalse(list((root/'work'/'logs').glob('*.log')))
        run=subprocess.run(command,stdin=subprocess.DEVNULL,capture_output=True,text=True,timeout=15)
        self.assertEqual(run.returncode,0,run.stderr)
        logs=list((root/'work'/'logs').glob('*.log'))
        self.assertEqual(len(logs),1)
        self.assertIn('end (exit 0)',logs[0].read_text(encoding='utf-8-sig'))

    def test_scan_launcher_coordinates_after_cold_powershell_start(self):
        real_run = subprocess.run
        cold = True

        def run(command, **kwargs):
            nonlocal cold
            if cold and command[0] in ('powershell', 'powershell.exe'):
                cold = False
                if kwargs['timeout'] < 20:
                    raise subprocess.TimeoutExpired(command, kwargs['timeout'])
            return real_run(command, **kwargs)

        with (mock.patch.object(sys.modules[__name__], '_powershell_warmed', False),
              mock.patch.object(subprocess, 'run', side_effect=run)):
            self.test_scan_launcher_coordinates_without_real_scan()

    # Documents tab: fictional files only, in the temporary work folder. Claude · HQ Builder (Opus), 2026-11-05.
    REPORT = ('# Fictional shortlist\nIntro with **bold** and [a link](https://example.com/x).\n'
              '<script>window.PWNED=1</script><img src=x onerror="window.PWNED=2">\n\n'
              '| Company | Score |\n|---|---|\n| Example Company | 4.1 |\n\n- First fictional point\n')

    def make_documents(self):
        import docx
        for kind in ('CV', 'CL'):
            d = docx.Document()
            d.add_paragraph(f'Fictional {kind} for Example Company')
            d.save(self.state / (self.app.files.SETTINGS['document_prefix'] + f'{kind}_Example_Engineer.docx'))
        (self.state / 'report-fictional-shortlist-2026-11-05.md').write_bytes(self.REPORT.encode('utf-8'))
        return {d['kind']: d for d in self.app.files.documents(self.state)}, self.app.files.reports(self.state)[0]

    def test_documents_allowlist(self):
        docs, report = self.make_documents()
        for path in ('/api/docs', '/api/docs/' + docs['cl']['id'], '/api/reports/' + report['id'], '/api/reports/' + report['id'] + '/md'):
            self.assertEqual(self.request('GET', path)[0], 401, path)
        self.login()
        listing = json.loads(self.request('GET', '/api/docs')[2])
        self.assertEqual([d['pair'] for d in listing['cvs']], ['Example_Engineer'])
        self.assertEqual([d['pair'] for d in listing['letters']], ['Example_Engineer'])
        self.assertEqual([r['name'] for r in listing['reports']], ['report-fictional-shortlist-2026-11-05.md'])
        self.assertEqual([d['kind'] for d in json.loads(self.request('GET', '/api/cvs')[2])['files']], ['cv'])
        status, headers, body = self.request('GET', '/api/docs/' + docs['cl']['id'])
        self.assertEqual(status, 200)
        self.assertIn((self.app.files.SETTINGS['document_prefix'] + 'CL_Example_Engineer.docx'), headers['Content-Disposition'])
        self.assertEqual(self.request('GET', '/api/cvs/' + docs['cl']['id'])[0], 404, 'the CV route serves CVs only')
        view = json.loads(self.request('GET', '/api/reports/' + report['id'])[2])
        self.assertIn('<script>window.PWNED=1</script>', json.dumps(view['blocks']).replace('\\u003c', '<'))
        self.assertEqual(self.request('GET', '/api/reports/' + report['id'] + '/md')[2].decode(), self.REPORT)
        status, headers, body = self.request('GET', '/api/reports/' + report['id'] + '/docx')
        self.assertEqual((status, headers['Content-Type']), (200, self.app.files.MIME))
        # Unknown ids, traversal, wrong format, files outside the patterns, oversize and links are refused.
        (self.state / 'notes.md').write_text('private', encoding='utf-8')
        (self.state / (self.app.files.SETTINGS['document_prefix'] + 'CL_Huge.docx')).write_bytes(b'0' * (5 * 1024 * 1024 + 1))
        (self.state / 'report-huge.md').write_text('x' * (1024 * 1024 + 1), encoding='utf-8')
        (self.state / 'sub').mkdir()
        (self.state / 'sub' / 'report-nested.md').write_text('nested', encoding='utf-8')
        subprocess.run(['cmd', '/c', 'mklink', '/J', str(self.state / 'report-junction.md'), str(self.state / 'sub')], capture_output=True)
        for path in ('/api/docs/' + '0' * 24, '/api/docs/..%2F..%2Fserver.py', '/api/docs/../../server.py', '/api/reports/' + '0' * 24,
                     '/api/reports/' + report['id'] + '/exe', '/api/reports/..%2Fnotes.md', '/api/docs/' + hashlib.sha256(b'notes.md').hexdigest()[:24],
                     '/api/reports/' + hashlib.sha256(b'report-huge.md').hexdigest()[:24],
                     '/api/docs/' + hashlib.sha256(((self.app.files.SETTINGS['document_prefix'] + 'CL_Huge.docx').encode())).hexdigest()[:24]):
            self.assertEqual(self.request('GET', path)[0], 404, path)
        names = {d['name'] for d in self.app.files.documents(self.state)} | {r['name'] for r in self.app.files.reports(self.state)}
        self.assertEqual(names, {(self.app.files.SETTINGS['document_prefix'] + 'CV_Example_Engineer.docx'), (self.app.files.SETTINGS['document_prefix'] + 'CL_Example_Engineer.docx'),
                                 'report-fictional-shortlist-2026-11-05.md'})
        # A symbolic link is refused. Windows needs a privilege to create one, so the link check is simulated if needed.
        link = self.state / (self.app.files.SETTINGS['document_prefix'] + 'CL_Linked.docx')
        try:
            link.symlink_to(self.state / (self.app.files.SETTINGS['document_prefix'] + 'CL_Example_Engineer.docx'))
        except OSError:
            from unittest import mock
            shutil.copyfile(self.state / (self.app.files.SETTINGS['document_prefix'] + 'CL_Example_Engineer.docx'), link)
            real = Path.is_symlink
            with mock.patch.object(Path, 'is_symlink', lambda p: p.name == link.name or real(p)):
                self.assertNotIn(link.name, {d['name'] for d in self.app.files.documents(self.state)})
        else:
            self.assertNotIn(link.name, {d['name'] for d in self.app.files.documents(self.state)})

    def serve_tls(self):
        # Real local HTTPS and cookie transport; no public service or real data.
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.assertTrue(self.server.wait_for_requests(10), 'a request was still running 10 s after the server stopped')
        cert, key = self.state / 'test-cert.pem', self.state / 'test-key.pem'
        openssl = Path('C:/Program Files/Git/usr/bin/openssl.exe')
        subprocess.run([str(openssl),'req','-x509','-newkey','rsa:2048','-nodes','-keyout',str(key),'-out',str(cert),'-days','1','-subj','/CN=localhost'],
                       check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        # B6: bound TLS handshakes in worker threads so idle preconnects cannot stall accept().
        class TLSServer(hq.BoundedHTTPServer):
            def finish_request(self, request, client_address):
                request.settimeout(10)
                request.do_handshake()
                super().finish_request(request, client_address)

            def handle_error(self, request, client_address):
                if isinstance(sys.exc_info()[1], (ssl.SSLError, TimeoutError, ConnectionError, OSError)):
                    return
                super().handle_error(request, client_address)

        self.server = TLSServer(('127.0.0.1',0),hq.handler(self.app))
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(cert,key)
        self.server.socket = tls.wrap_socket(self.server.socket,server_side=True,do_handshake_on_connect=False)
        self.port = self.server.server_port
        self.app.origin = f'https://127.0.0.1:{self.port}'
        self.app.host = f'127.0.0.1:{self.port}'
        self.thread = threading.Thread(target=self.server.serve_forever,daemon=True)
        self.thread.start()

    def test_tls_server_survives_idle_connection(self):
        # B6: a browser may open a connection and send nothing (a preconnect). The test HTTPS server must keep
        # answering other requests meanwhile; before the fix the TLS handshake ran on the one accept thread.
        import socket, http.client
        self.serve_tls()
        idle = socket.create_connection(('127.0.0.1', self.port))
        try:
            time.sleep(0.3)
            result = {}
            def fetch():
                try:
                    conn = http.client.HTTPSConnection('127.0.0.1', self.port, timeout=5,
                                                       context=ssl._create_unverified_context())
                    conn.request('GET', '/login', headers={'Host': self.app.host})
                    result['status'] = conn.getresponse().status
                    conn.close()
                except Exception as error:
                    result['error'] = repr(error)
            worker = threading.Thread(target=fetch, daemon=True)
            worker.start()
            worker.join(8)
            self.assertEqual(result.get('status'), 200, 'Sign-in page did not load while another connection was idle: '+str(result))
        finally:
            idle.close()

    def expect_fit_labels(self, page, labels):
        # CHQ-64: a compact List row shows the score; the full fit label is its accessible name.
        from playwright.sync_api import expect
        chips = page.locator('.lcard .fit-chip')
        expect(chips).to_have_text([label.split(' · ')[0] if ' · ' in label else '–' for label in labels])
        self.assertEqual(chips.evaluate_all('es => es.map(e => e.getAttribute("aria-label"))'), labels)

    def browser_login(self, page):
        page.goto(self.app.origin)
        page.fill('#password', self.password)
        page.click('button')
        try:
            page.wait_for_selector('#sync', timeout=5000)
        except Exception:
            self.fail('Browser sign-in did not finish: '+page.url+' '+page.locator('body').inner_text()[:300])

    def test_tab_geometry_is_stable(self):
        # Top tabs keep position and size in every view, including Documents, at desktop, computer, tablet and phone widths.
        from playwright.sync_api import sync_playwright, expect
        self.serve_tls()
        rects = "() => [...document.querySelectorAll('.seg button')].map(b => {const r = b.getBoundingClientRect(); return [Math.round(r.x), Math.round(r.y + scrollY), Math.round(r.width), Math.round(r.height)]})"
        with sync_playwright() as p:
            browser = p.webkit.launch()
            for width in (1440, 1280, 1024, 375):
                context = browser.new_context(viewport={'width': width, 'height': 900}, ignore_https_errors=True)
                page = context.new_page()
                self.browser_login(page)
                expect(page.locator('#sync')).to_contain_text('1 jobs', timeout=10000)
                self.assertEqual(page.locator('.seg [data-v="review"]').inner_text().strip(), 'Documents')
                first = None
                for view in ('overview', 'board', 'list', 'contacts', 'search', 'review', 'overview'):
                    page.click(f'.seg [data-v="{view}"]')
                    page.wait_for_timeout(150)
                    now = page.evaluate(rects)
                    first = first or now
                    self.assertEqual(now, first, f'tabs moved at {width}px in {view}')
                    if width == 375:
                        self.assertTrue(page.locator('.seg').evaluate('(s) => s.scrollWidth <= s.clientWidth'),
                                        f'phone tabs overflow in {view}, allowing viewShown to scroll them')
                    if view not in ('search', 'review'):
                        page.locator('#q').focus()
                        page.wait_for_timeout(300)
                        self.assertEqual(page.evaluate(rects), first, f'focused search shifted tabs at {width}px')
                        self.assertTrue(page.locator('#appSearch').evaluate("""search => {
                            const a = search.getBoundingClientRect();
                            return [...document.querySelectorAll('.seg button')].every(tab => {
                                const b = tab.getBoundingClientRect();
                                return a.right <= b.left || b.right <= a.left || a.bottom <= b.top || b.bottom <= a.top;
                            });
                        }"""), f'focused search covers tabs at {width}px in {view}')
                        page.locator('#q').blur()
                    self.assertLessEqual(page.evaluate('document.documentElement.scrollWidth'), width,
                                         f'page overflows at {width}px in {view}')
                context.close()
            browser.close()

    def test_board_stages_browser(self):
        """Step 01a: eight stages in order, Rejected only after Applied, moves save, same page on the phone."""
        from playwright.sync_api import sync_playwright, expect
        ids = ['tracked', 'review', 'apply', 'skipped', 'applied', 'interview', 'offer', 'rejected']
        wb = openpyxl.load_workbook(self.book)
        wb.active.append([2, 'Second Company', 'Second Engineer', 'Applied', '2026-01-03', '', 'https://example.com/job2'])
        wb.save(self.book)
        wb.close()
        self.serve_tls()

        def status(company):
            return next(j['My status'] for j in self.app.data()['jobs'] if j['Company'] == company)

        def wait_status(company, wanted):
            for _ in range(100):
                if status(company) == wanted:
                    return
                time.sleep(0.1)
            self.assertEqual(status(company), wanted)

        with sync_playwright() as p:
            browser = p.webkit.launch()
            # Check the initial Applied card on the phone before the desktop moves it to Rejected.
            for name, options in (('phone', p.devices['iPhone 15']), ('desktop', {'viewport': {'width': 1440, 'height': 900}})):
                context = browser.new_context(**options, ignore_https_errors=True)
                page = context.new_page()
                errors = []
                page.on('pageerror', lambda e: errors.append(str(e)))
                self.browser_login(page)
                expect(page.locator('#sync')).to_contain_text('2 jobs', timeout=10000)
                page.click('.seg [data-v="board"]')
                page.get_by_role('checkbox', name=re.compile(r'^Show Skipped')).check()  # CHQ-67: Skipped is hidden by default; exercise every stage.
                self.assertEqual(page.eval_on_selector_all('.board-cols > .col[data-stage]', 'cs => cs.map(c => c.dataset.stage)'), ids, name)
                dot = "(stage) => getComputedStyle(document.querySelector(`.col[data-stage='${stage}'] .col-h .dot`)).backgroundColor"
                colors = {stage: page.evaluate(dot, stage) for stage in ids}
                gray = {colors[s] for s in ids if s not in ('offer', 'rejected')}
                self.assertEqual(len(gray), 1, colors)
                self.assertNotIn(colors['offer'], gray | {colors['rejected']})
                self.assertNotIn(colors['rejected'], gray)
                self.assertIn('green', page.evaluate("STAGES.find(s => s.id === 'offer').c"))
                self.assertIn('red', page.evaluate("STAGES.find(s => s.id === 'rejected').c"))
                menu = lambda stage: page.eval_on_selector_all(f'.col[data-stage="{stage}"] .bcard-move-item', 'xs => xs.map(x => x.dataset.moveto)')
                self.assertNotIn('rejected', menu('review'))
                self.assertIn('skipped', menu('review'))
                self.assertIn('rejected', menu('applied'))
                self.assertNotIn('skipped', menu('applied'))
                result = page.evaluate('trackerSelfTest()')
                self.assertTrue(result['ok'], result['lines'] if 'lines' in result else result)
                if name == 'desktop':
                    def move(stage, target):
                        # CHQ-43: the page's last step of a save is a redraw. Aim only once the page (not just the
                        # server) has finished the previous move, or the redraw can land inside the click.
                        self.wait_until(lambda: page.evaluate('() => PENDING.size') == 0, 'the page did not finish the previous move')
                        # A save re-renders the board and closes an open menu, so retry the open-and-pick a few times.
                        for attempt in range(5):
                            try:
                                page.click(f'.col[data-stage="{stage}"] [data-act="open-move"]', timeout=3000)
                                page.click(f'.col[data-stage="{stage}"] .bcard-move-item[data-moveto="{target}"]', timeout=3000)
                                return
                            except Exception:
                                if attempt == 4:
                                    raise
                                page.wait_for_timeout(300)
                    move('review', 'apply')
                    expect(page.locator('.col[data-stage="apply"]')).to_contain_text('Example Company')
                    wait_status('Example Company', 'Apply')
                    move('apply', 'review')
                    expect(page.locator('.col[data-stage="review"]')).to_contain_text('Example Company')
                    wait_status('Example Company', 'Review')
                    move('applied', 'rejected')
                    wait_status('Second Company', 'Rejected')
                # The Overview keeps its flow chart (Sankey): one node per stage, the possible steps as links.
                page.click('.seg [data-v="overview"]')
                keys = page.eval_on_selector_all('#sk .nd[data-key]', 'ns => ns.map(n => n.dataset.key)')
                self.assertEqual(sorted(keys), sorted(ids), name)
                links = page.eval_on_selector_all('#sk [data-link]', 'ls => ls.map(l => l.dataset.link)')
                self.assertEqual(sorted(links), sorted(['Tracked to Review', 'Review to Apply', 'Apply to Skipped', 'Apply to Applied',
                                                       'Applied to Interview', 'Applied to Rejected', 'Interview to Offer']), name)
                self.assertTrue(page.eval_on_selector_all('#sk path[data-link]', "ps => ps.every(p => (p.getAttribute('d') || '').includes('C'))"),
                                'flow links are curves')
                self.assertEqual(errors, [], name)
                context.close()
            browser.close()

    def board_with_two_jobs(self, p):
        # Example Company in Review plus Second Company in Applied, signed in on a desktop Board.
        from playwright.sync_api import expect
        wb = openpyxl.load_workbook(self.book)
        wb.active.append([2, 'Second Company', 'Second Engineer', 'Applied', '2026-01-03', '', 'https://example.com/job2'])
        wb.save(self.book)
        wb.close()
        self.serve_tls()
        browser = p.webkit.launch()
        page = browser.new_page(viewport={'width': 1440, 'height': 900}, ignore_https_errors=True)
        errors = []
        page.on('pageerror', lambda e: errors.append(str(e)))
        self.browser_login(page)
        expect(page.locator('#sync')).to_contain_text('2 jobs', timeout=10000)
        self.wait_until(lambda: page.evaluate('() => PC_SAVE_SEEN !== null'),  # boot has read the saves made before the page
                        'the page did not finish loading its save status')
        page.click('.seg [data-v="board"]')
        page.get_by_role('checkbox', name=re.compile(r'^Show Skipped')).check()
        return browser, page, errors

    def stop_page_poll(self, page):
        # The 5-second poll skips hidden pages; the test then decides when each reload or save notice runs.
        page.evaluate("() => Object.defineProperty(document, 'hidden', {configurable: true, get: () => true})")

    def wait_until(self, check, message, seconds=10):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if check():
                return
            time.sleep(0.05)
        self.fail(message() if callable(message) else message)

    def status_of(self, company):
        return next(j['My status'] for j in self.app.data()['jobs'] if j['Company'] == company)

    def test_second_move_waits_for_the_first_save(self):
        """CHQ-43: a move made while another move is still saving must not be sent with the older version.

        CI saw 'Applied' != 'Rejected' in test_board_stages_browser: the second save carried the version
        from before the first one and the server refused it as a changed spreadsheet.
        """
        from playwright.sync_api import sync_playwright, expect
        with sync_playwright() as p:
            browser, page, errors = self.board_with_two_jobs(p)
            # Hold the first save's reply, as a slow computer does, so the second move happens during it.
            page.evaluate("""() => { const f = window.fetch; let armed = true; window.HELD = [];
                window.fetch = (u, o) => { const r = f(u, o); if (!armed || !String(u).includes('/api/update')) return r;
                    armed = false; return r.then(x => new Promise(done => window.HELD.push(() => done(x)))); };
                setStatus(D.jobs.find(j => j.Company === 'Example Company'), 'Apply') }""")
            self.wait_until(lambda: page.evaluate('() => HELD.length') == 1 and self.status_of('Example Company') == 'Apply',
                            'precondition: the first move is saved and its reply is held')
            page.evaluate("() => { setStatus(D.jobs.find(j => j.Company === 'Second Company'), 'Rejected') }")
            page.evaluate('() => HELD.forEach(done => done())')
            self.wait_until(lambda: self.status_of('Second Company') == 'Rejected'
                            and [w['status'] for w in self.app.queue.recent()] == ['saved', 'saved'],
                            lambda: 'the second move was not saved: ' + repr([(w['label'], w['status']) for w in self.app.queue.recent()]))
            expect(page.locator('.col[data-stage="apply"]')).to_contain_text('Example Company')
            expect(page.locator('.col[data-stage="rejected"]')).to_contain_text('Second Company')
            self.assertEqual(errors, [])
            browser.close()

    def test_late_background_reload_does_not_undo_a_saved_move(self):
        """CHQ-43: a background reload that started before a move must not land after it.

        A stale reply would put the card back in its old column and the page's old version back,
        so the next move would be refused as a changed spreadsheet.
        """
        from playwright.sync_api import sync_playwright, expect
        with sync_playwright() as p:
            browser, page, errors = self.board_with_two_jobs(p)
            self.stop_page_poll(page)
            # The 5-second poll starts a reload; its reply is slow and arrives after the move below.
            page.evaluate("""() => { const f = window.fetch; let armed = true; window.HELD = [];
                window.fetch = (u, o) => { const r = f(u, o); if (!armed || !String(u).includes('/api/data')) return r;
                    armed = false; return r.then(x => new Promise(done => window.HELD.push(() => done(x)))); };
                window.STALE = reloadJobs(true) }""")
            self.wait_until(lambda: page.evaluate('() => HELD.length') == 1, 'precondition: the background reload is held')
            page.evaluate("() => { setStatus(D.jobs.find(j => j.Company === 'Example Company'), 'Apply') }")
            self.wait_until(lambda: self.status_of('Example Company') == 'Apply' and page.evaluate('() => PENDING.size') == 0,
                            'precondition: the move is saved and the page has finished it')
            page.evaluate('() => { HELD.forEach(done => done()); return window.STALE }')
            # Checked at once: the 5-second poll would repair the page later, which is the race CI lost.
            self.assertEqual(page.evaluate("() => [D.version, D.jobs.find(j => j.Company === 'Example Company')['My status']]"),
                             [self.app.version()['version'], 'Apply'], 'the late reload put back the old version and stage')
            expect(page.locator('.col[data-stage="apply"]')).to_contain_text('Example Company', timeout=1000)
            page.evaluate("() => { setStatus(D.jobs.find(j => j.Company === 'Second Company'), 'Rejected') }")
            self.wait_until(lambda: self.status_of('Second Company') == 'Rejected'
                            and [w['status'] for w in self.app.queue.recent()] == ['saved', 'saved'],
                            lambda: 'the next move was refused: ' + repr([(w['label'], w['status']) for w in self.app.queue.recent()]))
            self.assertEqual(errors, [])
            browser.close()

    def test_reload_dropped_for_a_save_is_asked_again(self):
        """CHQ-43 review: a reload reply dropped because a save started must still get the change drawn.

        Here the save fails, so no later reload follows it; the dropped reload has to ask again itself.
        """
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            browser, page, errors = self.board_with_two_jobs(p)
            self.stop_page_poll(page)
            page.evaluate("""() => { const f = window.fetch; let armed = true; window.HELD = [];
                window.fetch = (u, o) => {
                    if (String(u).includes('/api/update')) return Promise.reject(new TypeError('offline'));
                    const r = f(u, o); if (!armed || !String(u).includes('/api/data')) return r;
                    armed = false; return r.then(x => new Promise(done => window.HELD.push(() => done(x)))); };
                window.SLOW = reloadJobs(true) }""")
            self.wait_until(lambda: page.evaluate('() => HELD.length') == 1, 'precondition: the reload is held')
            wb = openpyxl.load_workbook(self.book)  # a change made in Excel: no save notice will announce it
            wb.active.cell(2, 4).value = 'Apply'
            wb.save(self.book)
            wb.close()
            # A save starts and fails while the reload is out, so nothing reloads after it.
            self.assertIsNone(page.evaluate("() => post('/api/update', {id: D.jobs[1]._id, sheet: D.jobs[1]._sheet, note: 'x'})"))
            page.evaluate('() => { HELD.forEach(done => done()); return window.SLOW }')
            self.assertEqual(page.evaluate("() => [D.version, D.jobs.find(j => j.Company === 'Example Company')['My status']]"),
                             [self.app.version()['version'], 'Apply'], 'the change made elsewhere was never drawn')
            self.assertEqual(errors, [])
            browser.close()

    def test_redraw_keeps_focus_in_an_open_move_menu(self):
        """CHQ-43 review: a redraw (held until after a press, or from a poll) keeps keyboard focus in an open Move menu."""
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            browser, page, errors = self.board_with_two_jobs(p)
            page.click('.col[data-stage="review"] [data-act="open-move"]')
            before = page.evaluate('() => document.activeElement.dataset.moveto')
            self.assertTrue(before, 'precondition: opening the menu focuses its first item')
            page.evaluate('() => render()')
            self.assertEqual(page.evaluate('() => [document.activeElement.isConnected, document.activeElement.dataset.moveto, '
                                           'document.activeElement.closest(".bcard-move-menu")?.hidden === false]'), [True, before, True],
                             'the redraw took keyboard focus out of the open Move menu')
            page.keyboard.press('ArrowDown')
            self.assertNotEqual(page.evaluate('() => document.activeElement.dataset.moveto'), before, 'arrow keys still move in the menu')
            self.assertEqual(errors, [])
            browser.close()

    def test_move_click_survives_a_redraw_during_the_press(self):
        """CHQ-43: a board redraw between pressing and releasing Move... > Apply must not lose the click.

        CI lost the second move in test_board_stages_browser: the reload after the first save redrew the
        board while the test's click on the menu item was halfway (mouse down, redraw, mouse up).
        """
        from playwright.sync_api import sync_playwright, expect
        with sync_playwright() as p:
            browser, page, errors = self.board_with_two_jobs(p)
            page.click('.col[data-stage="review"] [data-act="open-move"]')
            item = page.locator('.col[data-stage="review"] .bcard-move-item[data-moveto="apply"]')
            item.scroll_into_view_if_needed()
            box = item.bounding_box()
            x, y = box['x'] + box['width'] / 2, box['y'] + box['height'] / 2
            self.assertTrue(page.evaluate('([x, y, el]) => el.contains(document.elementFromPoint(x, y))', [x, y, item.element_handle()]),
                            'precondition: the pointer is over the menu item')
            page.mouse.move(x, y)
            page.mouse.down()
            page.evaluate('() => render()')  # what the reload after a save does
            page.mouse.up()
            self.wait_until(lambda: self.status_of('Example Company') == 'Apply',
                            lambda: 'the click during the redraw was lost; stage is ' + self.status_of('Example Company'))
            expect(page.locator('.col[data-stage="apply"]')).to_contain_text('Example Company')
            self.assertEqual(errors, [])
            browser.close()

    def test_a_saved_move_does_not_shift_the_board(self):
        """CHQ-43: the board stays put after a move saves, so the next click lands where it was aimed.

        CI lost the second move in test_board_stages_browser after the first fix: the "Saved to your
        spreadsheet" bar appeared above the board just after the first save and pushed it 59 px down
        between the click's aim and the click. The move's own message already confirms the save.
        """
        from playwright.sync_api import sync_playwright, expect
        with sync_playwright() as p:
            browser, page, errors = self.board_with_two_jobs(p)
            self.stop_page_poll(page)
            top = "() => Math.round(document.querySelector('.board-cols').getBoundingClientRect().top)"
            before = page.evaluate(top)
            # Hold the save's reply; meanwhile the poll (run here by hand) already sees the save as done.
            page.evaluate("""() => { const f = window.fetch; let armed = true; window.HELD = [];
                window.fetch = (u, o) => { const r = f(u, o); if (!armed || !String(u).includes('/api/update')) return r;
                    armed = false; return r.then(x => new Promise(done => window.HELD.push(() => done(x)))); };
                setStatus(D.jobs.find(j => j.Company === 'Example Company'), 'Apply') }""")
            self.wait_until(lambda: page.evaluate('() => HELD.length') == 1
                            and [w['status'] for w in self.app.queue.recent()] == ['saved'], 'precondition: saved, reply held')
            page.evaluate('() => pcWrites()')
            self.assertEqual(page.evaluate(top), before, 'the board moved when the poll announced the save')
            page.evaluate('() => HELD.forEach(done => done())')
            self.wait_until(lambda: page.evaluate('() => PENDING.size') == 0, 'the page did not finish the move')
            expect(page.locator('#tmsg')).to_contain_text('Review → Apply')
            page.evaluate('() => pcWrites()')
            self.assertEqual(page.evaluate(top), before, 'the board moved when the save was announced')
            self.assertTrue(page.locator('#pc-saves').is_hidden(), 'the save is announced once, by its own message')
            self.assertEqual(errors, [])
            browser.close()

    def test_board_horizontal_scroll_browser(self):
        from playwright.sync_api import sync_playwright, expect

        self.serve_tls()
        stages = ['tracked', 'review', 'apply', 'skipped', 'applied', 'interview', 'offer', 'rejected']
        with sync_playwright() as p:
            browser = p.webkit.launch()
            for width in (1440, 375):
                with self.subTest(width=width):
                    phone = width == 375
                    context = browser.new_context(viewport={'width': width, 'height': 900},
                                                  is_mobile=phone, has_touch=phone, ignore_https_errors=True)
                    page = context.new_page()
                    self.browser_login(page)
                    expect(page.locator('#sync')).to_contain_text('1 job')
                    page.click('.seg [data-v="board"]')
                    expect(page.locator('.jobviews, [data-jv]')).to_have_count(0)  # CHQ-64: no view chips on the Board
                    board = page.locator('.board-cols')
                    columns = board.locator(':scope > [data-stage]').evaluate_all(
                        'cs => cs.map(c => [c.dataset.stage, c.getBoundingClientRect().width])')
                    self.assertEqual([stage for stage, _ in columns], [s for s in stages if s != 'skipped'])  # CHQ-67
                    for _, column_width in columns:
                        self.assertAlmostEqual(column_width, width * .84 if phone else 280, delta=1)
                    if phone:
                        self.assertEqual(board.evaluate('b => getComputedStyle(b).scrollSnapType'), 'x mandatory')
                    self.assertTrue(board.evaluate('b => b.scrollWidth > b.clientWidth && b.scrollLeft === 0'))
                    heading_x = page.locator('.board-title').bounding_box()['x']
                    filters_x = page.locator('.board-top-pills').bounding_box()['x']
                    board.evaluate('b => { b.scrollLeft = b.scrollWidth; }')
                    page.wait_for_function("""() => {
                        const b = document.querySelector('.board-cols');
                        return b.scrollLeft > 0 && b.scrollWidth - b.clientWidth - b.scrollLeft < 2;
                    }""")
                    expect(board.locator('[data-stage="rejected"]')).to_be_in_viewport()
                    self.assertEqual(page.locator('.board-title').bounding_box()['x'], heading_x)
                    self.assertEqual(page.locator('.board-top-pills').bounding_box()['x'], filters_x)
                    self.assertTrue(page.evaluate("""() => {
                        window.scrollTo(1000, window.scrollY);
                        const root = document.scrollingElement;
                        return window.scrollX === 0 && root.scrollWidth === root.clientWidth;
                    }"""))
                    context.close()
            browser.close()

    def test_board_drag_scrolls_to_offscreen_rejected_and_saves(self):
        from playwright.sync_api import sync_playwright, expect

        wb = openpyxl.load_workbook(self.book)
        wb.active.cell(2, 4).value = 'Applied'
        wb.active.cell(2, 5).value = '2026-01-03'
        wb.save(self.book)
        wb.close()
        self.serve_tls()
        with sync_playwright() as p:
            browser = p.webkit.launch()
            context = browser.new_context(viewport={'width': 1440, 'height': 900}, ignore_https_errors=True)
            page = context.new_page()
            self.browser_login(page)
            expect(page.locator('#sync')).to_contain_text('1 job')
            page.click('.seg [data-v="board"]')  # CHQ-64: the Board shows every stage but Skipped.

            board = page.locator('.board-cols')
            source = board.locator('[data-stage="applied"] .bcard-top')
            rejected = board.locator('[data-stage="rejected"]')
            expect(source).to_be_in_viewport()
            expect(rejected).not_to_be_in_viewport()
            self.assertEqual(board.evaluate('b => b.scrollLeft'), 0)
            bounds = board.bounding_box()
            start = source.bounding_box()
            x, y = start['x'] + 30, start['y'] + 12
            # Hold within the tracker's 48px edge zone, away from the scrollbar and viewport edge.
            edge_x = bounds['x'] + bounds['width'] - 32
            page.mouse.move(x, y)
            page.mouse.down()
            try:
                page.mouse.move(x + 12, y, steps=4)
                expect(page.locator('body.is-dragging')).to_have_count(1)
                edge_y = bounds['y'] + 24
                page.mouse.move(edge_x, edge_y, steps=8)
                page.mouse.move(edge_x, edge_y)
                deadline = time.monotonic() + 15
                while not board.evaluate("""board => {
                    const target = board.querySelector('[data-stage="rejected"]').getBoundingClientRect();
                    return board.scrollLeft > 0 && target.right <= board.getBoundingClientRect().right;
                }"""):
                    if time.monotonic() >= deadline:
                        self.fail('Dragging did not scroll the Rejected column fully into the board viewport.')
                    time.sleep(0.05)
                target = rejected.locator('.col-empty').bounding_box()
                drop_x, drop_y = target['x'] + target['width'] / 2, target['y'] + target['height'] / 2
                page.mouse.move(drop_x, drop_y, steps=4)
                page.mouse.move(drop_x, drop_y)
                expect(board.locator('[data-stage="rejected"].over')).to_have_count(1)
            finally:
                page.mouse.up()

            expect(rejected.locator('.bcard')).to_contain_text('Example Company')
            for _ in range(100):
                saved = self.app.data()['jobs'][0]['My status']
                if saved == 'Rejected':
                    break
                time.sleep(0.1)
            self.assertEqual(saved, 'Rejected')
            context.close()
            browser.close()

    def test_overview_empty_history_and_same_origin_browser(self):
        from playwright.sync_api import sync_playwright, expect

        self.serve_tls()
        app_data = self.app.data

        def data_with_notices():
            return dict(app_data(), daily_run={'state': 'failed', 'tone': 'n', 'message': 'Example scan failed.'},
                        stale_boards=[{'board': 'Example Board', 'since': '2026-01-01', 'reason': 'Incomplete results'}])

        self.enterContext(mock.patch.object(self.app, 'data', side_effect=data_with_notices))
        outside = []
        origin = urlsplit(self.app.origin)

        def guard(route):
            url = urlsplit(route.request.url)
            if (url.scheme, url.netloc) != (origin.scheme, origin.netloc):
                outside.append(route.request.url)
                route.abort()
            else:
                route.continue_()

        with sync_playwright() as p:
            browser = p.webkit.launch()
            context = browser.new_context(viewport={'width': 1440, 'height': 900}, ignore_https_errors=True)
            context.add_init_script("""window.blockedExternal = [];
                document.addEventListener('securitypolicyviolation', e => {
                    if (e.blockedURI.startsWith('http') && new URL(e.blockedURI).origin !== location.origin)
                        window.blockedExternal.push(e.blockedURI);
                });""")
            context.route('**/*', guard)
            page = context.new_page()
            self.browser_login(page)
            expect(page.locator('#sync')).to_contain_text('1 jobs')
            page.click('.seg [data-v="overview"]')
            # CHQ-67: the notices are two small pills; the details open on click.
            expect(page.locator('#main .banner[role="status"]')).to_have_count(0)
            expect(page.locator('#main .sys-pill')).to_have_text(['Example scan failed', '1 board partly read'])
            chart_status = page.locator('#main .chart-carousel [role="status"]')
            expect(chart_status).to_have_text('')
            page.get_by_role('button', name='1 board partly read').click()
            expect(page.get_by_role('dialog', name='1 job board not fully read').locator('li')).to_have_text(
                ['Example Board: not fully read since Jan 1 (Incomplete results)'])
            page.keyboard.press('Escape')
            expect(page.locator('#sk')).to_be_visible()
            expect(page.locator('.sk-empty')).to_contain_text('No applications yet.')
            page.get_by_role('button', name='Show Activity over time').click()
            expect(chart_status).to_have_text('Activity over time')
            expect(page.get_by_text('History starts once stage changes are recorded.')).to_be_visible()
            expect(page.locator('#activity-chart')).to_have_count(0)
            expect(page.locator('.ov-activity-feed')).to_have_count(0)
            page.click('.seg [data-v="search"]')
            expect(page.get_by_role('button', name='Search now')).to_be_visible()
            guide = page.locator('.bento-guide-card')
            expect(guide).to_contain_text('select Search now')
            expect(guide).to_contain_text('select Add to tracker for each result you want to keep')
            expect(page.locator('.search-aside')).not_to_contain_text('crawler')
            self.assertEqual(page.locator('link[rel="preconnect"], link[rel="dns-prefetch"]').evaluate_all(
                'links => links.map(link => link.href).filter(href => new URL(href).origin !== location.origin)'), [])
            self.assertEqual(page.evaluate('window.blockedExternal'), [])
            self.assertEqual(outside, [])
            context.close()
            browser.close()

    def test_overview_donut_tracked_and_empty_browser(self):
        from playwright.sync_api import sync_playwright, expect

        wb = openpyxl.load_workbook(self.book)
        ws = wb.active
        ws.cell(2, 4).value = 'Tracked'
        ws.append([2, 'Second Company', 'Example Analyst', 'Tracked'])
        ws.append([3, 'Third Company', 'Example Analyst', 'Tracked'])
        wb.save(self.book)
        wb.close()
        self.serve_tls()
        with sync_playwright() as p:
            browser = p.webkit.launch()
            context = browser.new_context(viewport={'width': 1440, 'height': 900}, ignore_https_errors=True)
            page = context.new_page()
            self.browser_login(page)
            expect(page.locator('#sync')).to_contain_text('3 jobs')
            page.click('.seg [data-v="overview"]')
            expect(page.get_by_role('region', name='Application progress')).to_have_count(0)
            actions = page.get_by_role('region', name='Score actions')
            expect(actions.locator('.ov-donut-center b')).to_have_text('3')
            expect(actions.locator('.ov-legend-row[data-stage="Not scored yet"]')).to_have_text('Not scored yet 3')
            expect(actions.locator('.ov-donut-slice')).to_have_count(1)
            expect(actions.locator('.ov-donut-slice title')).to_have_text('Not scored yet: 3 (100.0%)')

            wb = openpyxl.load_workbook(self.book)
            wb.active.delete_rows(2, 3)
            wb.save(self.book)
            wb.close()
            page.reload()
            expect(page.locator('#sync')).to_contain_text('0 jobs')
            page.click('.seg [data-v="overview"]')
            expect(actions.locator('.ov-donut-center b')).to_have_text('0')
            expect(actions.locator('.ov-legend-row[data-stage="Not scored yet"]')).to_have_text('Not scored yet 0')
            expect(actions.locator('.ov-donut-slice')).to_have_count(0)
            context.close()
            browser.close()

    def test_shortcuts_popover_one_toggle_per_activation_browser(self):
        from playwright.sync_api import sync_playwright, expect

        self.serve_tls()
        with sync_playwright() as p:
            browser = p.webkit.launch()
            for native in (True, False):
                with self.subTest(native=native):
                    context = browser.new_context(viewport={'width': 1440, 'height': 900}, ignore_https_errors=True)
                    if native:
                        context.add_init_script("""window.scriptPopoverToggles = 0;
                            const toggle = HTMLElement.prototype.togglePopover;
                            HTMLElement.prototype.togglePopover = function(...args) {
                                if (this.id === 'help') window.scriptPopoverToggles++;
                                return toggle.apply(this, args);
                            };""")
                    else:
                        context.add_init_script("Object.defineProperty(HTMLElement.prototype, 'showPopover', {value: undefined});")
                    page = context.new_page()
                    self.browser_login(page)
                    trigger = page.get_by_role('button', name='Keyboard shortcuts')
                    help_panel = page.locator('#help')
                    expect(help_panel).to_be_hidden()
                    trigger.click()
                    expect(help_panel).to_be_visible()
                    if native:
                        self.assertTrue(help_panel.evaluate('el => el.matches(":popover-open")'))
                    else:
                        expect(trigger).to_have_attribute('aria-expanded', 'true')
                    trigger.press('Enter')
                    expect(help_panel).to_be_hidden()
                    if native:
                        self.assertEqual(page.evaluate('window.scriptPopoverToggles'), 0)
                    else:
                        expect(trigger).to_have_attribute('aria-expanded', 'false')
                    context.close()
            browser.close()

    def test_phone_browser(self):
        from playwright.sync_api import sync_playwright, expect
        docs, report = self.make_documents()
        import docx
        noted = docx.Document()
        noted.add_paragraph('Sentiment: fictional note left in the file')
        noted.save(self.state / (self.app.files.SETTINGS['document_prefix'] + 'CL_Other_Noted.docx'))
        self.serve_tls()
        with sync_playwright() as p:
            browser = p.webkit.launch()
            # Exercise native browser Origin handling; never inject a passing header.
            context = browser.new_context(**p.devices['iPhone 15'],ignore_https_errors=True,accept_downloads=True)
            page = context.new_page()
            errors = []
            page.on('pageerror', lambda e: errors.append(str(e)))
            self.browser_login(page)
            self.assertEqual(errors, [])
            expect(page.locator('#sync')).to_contain_text('1 jobs', timeout=10000)
            for view in ('board', 'list', 'contacts', 'search', 'review', 'overview'):
                page.click(f'.seg [data-v="{view}"]')
            self.assertEqual(errors, [])
            self.assertLessEqual(page.evaluate('document.documentElement.scrollWidth'), 394)
            lock = self.book.with_name('~$' + self.book.name)
            lock.touch()
            # Exercise the PC adapter and pending banner over the real HTTPS connection.
            page.evaluate("() => post('/api/update',{id:D.jobs[0]._id,sheet:D.jobs[0]._sheet,note:'Phone queued note'})")
            expect(page.locator('#pc-saves')).to_contain_text('Waiting for Excel')
            self.assertEqual(self.app.queue.recent()[0]['status'],'waiting')
            lock.unlink()
            self.app.queue.process_one()
            page.evaluate('() => pcWrites()')
            expect(page.locator('#pc-saves')).to_contain_text('Saved to your spreadsheet')
            # Success remains observable, then clears without a repeating-poll revival.
            expect(page.locator('#pc-saves')).to_have_attribute('role', 'status')
            expect(page.locator('#pc-saves')).to_have_attribute('aria-live', 'polite')
            expect(page.locator('#pc-saves')).to_be_hidden(timeout=7000)
            page.evaluate('() => pcWrites()')
            expect(page.locator('#pc-saves')).to_be_hidden()
            # Render the fictional Link column in the drawer without requesting that URL.
            page.evaluate('() => openJob(D.jobs[0]._id)')
            posting = page.locator('#drawer a[href="https://example.com/job"]')
            expect(posting).to_have_attribute('target', '_blank')
            expect(posting).to_have_attribute('rel', 'noopener noreferrer')
            page.evaluate('() => closeDrawers()')
            wb = openpyxl.load_workbook(self.book)
            self.assertEqual(wb.active.cell(2,6).value,'Phone queued note')
            wb.close()
            # Entire UI path uses a fake provider and fictional evidence, never a live call.
            self.app.ai.bank_loader=lambda:{'rubric_version':'v3.2','rules':'Fictional only','entries':{'E-999':{'level':'stated','text':'Fictional skill.'}}}
            def fake_runner(prompt,kind,folder,images):
                if kind=='analyze':return {'is_job_posting':True,'readable':True,'company':'Example Company','role':'Example Role','link':'','posting_text':'',
                                          'rubric_version':'v3.2','analysis':__import__('lead_policy_fixtures').fictional_analysis(),'summary':'Fictional result only','location_ok':'unclear','matches':[],'gaps':[],'flags':[]}
                if kind=='letter':return {'cover_letter_markdown':'Dear Example Company team,\n\nFictional skill.\n\nKind regards,\nAlex Example',
                                          'sources':['E-999'],'flags':[],'claims':[{'text':'Fictional skill.','evidence':['E-999']}]}
                return {'cv_markdown':'## Fictional CV\nFictional skill.','sources':['E-999'],'flags':[],
                        'claims':[{'text':'Fictional skill.','evidence':['E-999']}]}
            self.app.ai.runner=fake_runner
            page.click('.seg [data-v="review"]')
            page.fill('#r-text','Fictional job posting with example requirements. '*8)
            page.click('#r-go')
            expect(page.locator('#r-op')).to_contain_text('Waiting for Codex')
            self.app.ai.process_one()
            expect(page.locator('#result')).to_contain_text('Fictional result only',timeout=10000)
            page.get_by_role('button',name='Create CV',exact=True).click()
            expect(page.locator('#result')).to_contain_text('Waiting for Codex')
            self.app.ai.process_one()
            expect(page.locator('#result')).to_contain_text('Fictional CV',timeout=10000)
            expect(page.locator('#result')).to_contain_text('awaiting separate truth review')
            page.get_by_role('button',name='Create cover letter',exact=True).click()
            expect(page.locator('#r-sent')).to_be_visible()
            self.assertEqual(len(self.app.ai.list_tasks()),2,'Opening sentiment must not create a letter')
            # Documents tab: three sections, a CV/letter pair, a cover letter download and a safely rendered report.
            page.click('.seg [data-v="review"]')
            for box in ('#cvs', '#cls'):
                expect(page.locator(box)).to_contain_text('Example Engineer')
            expect(page.locator('#cvs')).to_contain_text('Has a cover letter')
            expect(page.locator('#reports')).to_contain_text('Fictional shortlist 2026-11-05')
            with page.expect_download() as download:
                page.locator('#cls').get_by_role('button', name='Download Example Engineer cover letter').click()
            self.assertEqual(download.value.suggested_filename, (self.app.files.SETTINGS['document_prefix'] + 'CL_Example_Engineer.docx'))
            expect(page.locator('#cls li', has_text='Other Noted')).to_contain_text('Has notes')
            expect(page.locator('#cls li', has_text='Example Engineer')).not_to_contain_text('Has notes')
            # A CV downloads through /api/cvs (served by every HQ version); a failed download keeps the page in place.
            with page.expect_request('**/api/cvs/' + docs['cv']['id']), page.expect_download() as download:
                page.locator('#cvs').get_by_role('button', name='Download Example Engineer CV').click()
            self.assertEqual(download.value.suggested_filename, (self.app.files.SETTINGS['document_prefix'] + 'CV_Example_Engineer.docx'))
            (self.state / (self.app.files.SETTINGS['document_prefix'] + 'CL_Other_Noted.docx')).unlink()
            url = page.url
            page.locator('#cls').get_by_role('button', name='Download Other Noted cover letter').click()
            expect(page.locator('#tmsg')).to_contain_text('not available')
            self.assertEqual(page.url, url)
            page.locator('#reports').get_by_role('button', name='Read', exact=True).click()
            view = page.locator('#report-view')
            expect(view).to_be_visible()
            expect(view.locator('h3').nth(1)).to_have_text('Fictional shortlist')
            expect(view).to_contain_text('Company: Example Company')
            expect(view).to_contain_text('<script>window.PWNED=1</script>')
            self.assertEqual(view.locator('script, img, a, iframe').count(), 0)
            self.assertIsNone(page.evaluate('window.PWNED'))
            with page.expect_download() as download:
                view.get_by_role('button', name='Download .docx').click()
            self.assertEqual(download.value.suggested_filename, 'report-fictional-shortlist-2026-11-05.docx')
            import docx
            self.assertIn('Company: Example Company', '\n'.join(x.text for x in docx.Document(download.value.path()).paragraphs))
            self.assertLessEqual(page.evaluate('document.documentElement.scrollWidth'), 394)
            # A job's detail links its CV and letter (company in the file name) and starts a letter on the website.
            page.click('.seg [data-v="list"]')
            page.evaluate('() => openJob(D.jobs[0]._id)')
            drawer = page.locator('#drawer')
            # Step 05a: with no document record (Excel mode) a file is never offered as this job's CV.
            expect(drawer).to_contain_text('Older files for Example Company (made outside the site)')
            expect(drawer.get_by_role('button', name='Download CV (.docx)')).to_have_count(0)
            expect(drawer.get_by_role('button', name='Download Example Engineer CV (made outside the site)')).to_be_visible()
            with page.expect_download() as download:
                drawer.get_by_role('button', name='Download Example Engineer cover letter (made outside the site)').click()
            self.assertEqual(download.value.suggested_filename, (self.app.files.SETTINGS['document_prefix'] + 'CL_Example_Engineer.docx'))
            drawer.get_by_role('button', name='Write a cover letter', exact=True).click()
            expect(page.locator('#v-review')).to_be_visible()
            self.assertEqual([page.input_value(f) for f in ('#r-company', '#r-role', '#r-link')], ['Example Company', 'Example Engineer', 'https://example.com/job'])
            expect(page.locator('#r-hint')).to_contain_text('Writing a cover letter for Example Company')
            page.fill('#r-text', 'Fictional job posting with example requirements. '*8)
            # The worker must see this submission, and the sentiment form from
            # the earlier result must not count as completion of this analysis.
            with page.expect_response(lambda r: r.url.endswith('/api/ai/submit') and r.request.method == 'POST') as submitted:
                page.click('#r-go')
            self.assertTrue(submitted.value.ok)
            self.assertEqual(submitted.value.request.post_data_json['posting']['jobId'], self.app.data()['jobs'][0]['_id'])
            self.app.ai.process_one()
            expect(page.locator('#r-go')).to_be_enabled(timeout=10000)
            expect(page.locator('#r-sent')).to_be_visible(timeout=10000)
            self.assertEqual([t['kind'] for t in self.app.ai.list_tasks()].count('letter'), 0, 'A letter waits for the sentiment choice')
            self.assertIn(self.app.data()['jobs'][0]['_id'], [x.get('jobId') for x in self.app.ai.postings()])
            page.get_by_role('button', name='Confident', exact=True).click()
            page.get_by_role('button', name='Write the letter', exact=True).click()
            expect(page.locator('#result')).to_contain_text('Waiting for Codex')
            letter_task = next(t for t in self.app.ai.list_tasks() if t['kind'] == 'letter')
            self.assertEqual(letter_task['status'], 'queued')
            self.app.ai.process_one()
            expect(page.locator('#result')).to_contain_text('Dear Example Company team', timeout=10000)
            # B6: the export reloads the document list, which moves the footer (and Sign out) on a phone; wait for it.
            with page.expect_response(lambda r: r.url.endswith('/api/docs') and r.request.method == 'GET') as docs_reloaded:
                with page.expect_download() as download:
                    page.locator('#result [data-pc-doc="cl"]').click()
            self.assertTrue(docs_reloaded.value.ok)
            letter = docx.Document(download.value.path())
            self.assertEqual({x.style.name for x in letter.paragraphs}, {'Normal'})
            self.assertNotIn('Sentiment', '\n'.join(x.text for x in letter.paragraphs))
            self.assertNotIn('DRAFT', download.value.suggested_filename)
            self.assertEqual(errors, [])
            # B6 diagnostics: on failure, report every request, response, navigation and console line after the click.
            trail, started = [], time.monotonic()
            def note(kind, text):
                trail.append(f'{time.monotonic()-started:6.2f}s {kind} {text}')
            page.on('request', lambda r: note('request', r.method + ' ' + r.url))
            page.on('response', lambda r: note('response', str(r.status) + ' ' + r.url))
            page.on('requestfailed', lambda r: note('failed', r.url + ' ' + str(r.failure)))
            page.on('framenavigated', lambda f: note('navigated', f.url) if f == page.main_frame else None)
            page.on('console', lambda m: note('console', m.type + ' ' + m.text[:200]))
            page.on('pageerror', lambda e: note('pageerror', str(e)[:200]))
            sign_out = page.get_by_role('button', name='Sign out', exact=True)
            sign_out.scroll_into_view_if_needed()
            boxes = []
            for _ in range(50):  # the list redraw lands just after its response; tap once the button holds still
                boxes.append(sign_out.bounding_box())
                if len(boxes) > 2 and boxes[-1] == boxes[-2] == boxes[-3]:
                    break
                page.wait_for_timeout(100)
            sign_out.click()
            note('clicked', 'Sign out')
            try:
                page.wait_for_selector('#password', timeout=15000)
            except Exception:
                workers = self.server._workers._value
                try:
                    state = page.evaluate('() => [document.readyState, location.href, document.title, document.body ? document.body.innerHTML.length : -1]')
                except Exception as error:
                    state = repr(error)
                self.fail('Sign out did not reach the sign-in page: ' + page.url + ' ' + page.locator('body').inner_text()[:300]
                          + f'\nfree server workers: {workers}; threads: {threading.active_count()}; page: {state}\n' + '\n'.join(trail[-60:]))
            browser.close()

    # Step 01b: interview rounds
    def round_request(self, **extra):
        d = self.data()
        p = dict(sheet='Fictional jobs', row=2, version=d['version'], action='add',
                 expect={'Company': 'Example Company', 'Role': 'Example Engineer'}, requestId=str(uuid.uuid4()))
        p.update(extra)
        return self.request('POST', '/api/rounds', p)

    def login_and_move_to_interview(self):
        self.login()
        for stage in ('Apply', 'Applied', 'Interview'):
            self.assertEqual(self.edit(status=stage, note=None)[0], 200)

    def test_rounds_api(self):
        """Step 01b, Excel only: a round is refused with a plain message; moves still work."""
        self.login_and_move_to_interview()
        status, _, body = self.round_request()
        self.assertEqual(status, 400)
        self.assertIn('database', json.loads(body)['error'])
        self.dismiss_latest()
        self.assertEqual(self.data()['jobs'][0]['_rounds'], [])

    def test_rounds_browser(self):
        self.skipTest('Rounds need the database; the browser check runs in IntegrationSQLite.')

    # CHQ-47: weekly applications target.
    def weekly_root(self):
        root = mock.patch.object(hq, 'ROOT', self.state)
        root.start()
        self.addCleanup(root.stop)
        # /api/data reads settings from the data root, which is ROOT in production.
        data = mock.patch.dict(os.environ, {'JOB_SEARCH_HQ_DATA': str(self.state)})
        data.start()
        self.addCleanup(data.stop)
        # The page fixture copies Python files only; /settings serves the tracked settings page.
        hosted = hq.HERE / 'hosted'
        hosted.mkdir(exist_ok=True)
        shutil.copyfile(HERE / 'hosted' / 'agent-settings.html', hosted / 'agent-settings.html')

    def test_weekly_target_api(self):
        self.weekly_root()
        self.assertEqual(self.request('POST', '/api/settings/weekly-target', {'target': 7})[0], 401)
        self.login()
        self.assertEqual(self.data()['weekly_target'], 5)
        status, _, body = self.request('POST', '/api/settings/weekly-target', {'target': 7})
        self.assertEqual(status, 200, body)
        self.assertEqual(json.loads(body), {'target': 7})
        self.assertEqual(self.data()['weekly_target'], 7)
        saved = json.loads((self.state / 'settings.json').read_text(encoding='utf-8'))
        self.assertEqual(saved['tracker']['weekly_applications_target'], 7)
        for bad in (0, 51, '6', 2.5, True, None):
            status, _, body = self.request('POST', '/api/settings/weekly-target', {'target': bad})
            self.assertEqual(status, 400, repr(bad))
            self.assertIn('1 and 50', json.loads(body)['error'])
        self.assertEqual(self.request('POST', '/api/settings/weekly-target', {'target': 6}, origin='http://evil.example')[0], 403)
        self.assertEqual(self.data()['weekly_target'], 7)
        status, _, page = self.request('GET', '/api/settings/weekly-target')
        self.assertEqual((status, json.loads(page)), (200, {'target': 7}))
        status, _, page = self.request('GET', '/settings')
        self.assertEqual(status, 200)
        self.assertIn(b'Weekly applications target', page)

    def test_weekly_target_browser(self):
        from playwright.sync_api import sync_playwright, expect
        self.weekly_root()
        self.serve_tls()
        with sync_playwright() as p:
            browser = p.webkit.launch()
            context = browser.new_context(viewport={'width': 1280, 'height': 900}, ignore_https_errors=True)
            page = context.new_page()
            self.browser_login(page)
            expect(page.locator('#sync')).to_contain_text('1 jobs', timeout=10000)
            page.click('.seg [data-v="overview"]')
            tile = page.locator('#weekly-target')
            expect(tile).to_contain_text('Applied this week')
            expect(tile).to_contain_text('0 / 5')
            page.goto(self.app.origin + '/settings')
            page.fill('#weekly-target-input', '2')
            page.click('#weekly-target-form [type=submit]')
            expect(page.locator('#weekly-status')).to_contain_text('saved')
            page.goto(self.app.origin)
            page.click('.seg [data-v="overview"]')
            expect(page.locator('#weekly-target')).to_contain_text('0 / 2')
            browser.close()

    def test_apply_faster_report_browser(self):
        """CHQ-50/51/52: the saved review shows the score, the fake-posting check, form answers and outreach drafts,
        each with a way to make it on demand. Fictional record; nothing is sent."""
        from playwright.sync_api import sync_playwright, expect
        key = str(uuid.uuid4())
        record = {'company': 'Example Robotics', 'role': 'Agent Engineer', 'link': 'https://boards.greenhouse.io/examplerobotics/jobs/123',
                  'createdAt': '2026-12-09T10:00:00+00:00', 'reviewed': False, 'review': None, 'status': 'draft',
                  'fit': {'summary': 'Fictional summary.', 'matches': [], 'gaps': ['Robot hardware'], 'flags': [],
                          'judgement': {'score': 4.2, 'action': 'Worth applying', 'reasons': [
                              {'text': 'You review agent output.', 'quote': 'build and review AI agent systems', 'evidence': ['E-999']}]},
                          'legitimacy': {'verdict': 'check', 'label': 'Check these before applying', 'flags': [
                              {'area': 'link', 'level': 'check', 'text': 'Short link hides the real site.'}]},
                          'form_answers': {'provider': 'greenhouse', 'createdAt': '2026-12-09T10:05:00+00:00', 'questions': [
                              {'id': 'q1', 'label': 'Why agent systems?', 'type': 'long_text', 'required': True, 'options': [], 'group': 'question',
                               'answer': 'I review fictional agent output.', 'evidence': ['E-999'], 'status': 'drafted'},
                              {'id': 'q2', 'label': 'Email', 'type': 'text', 'required': True, 'options': [], 'group': 'details',
                               'answer': '', 'evidence': [], 'status': 'yours'}]},
                          'outreach': {'advice': {'subject': '', 'body': 'Hi [First name], could I ask how your team tests agents?',
                                                  'sources': ['E-999'], 'claims': [], 'flags': [], 'createdAt': '2026-12-09T10:06:00+00:00'}}}}
        with self.app.ai.connect() as db, db:
            db.execute('INSERT INTO postings VALUES(?,?)', (key, json.dumps(record)))
        self.serve_tls()
        with sync_playwright() as p:
            browser = p.webkit.launch()
            context = browser.new_context(viewport={'width': 1280, 'height': 900}, ignore_https_errors=True)
            page = context.new_page()
            self.browser_login(page)
            page.click('.seg [data-v="review"]')
            page.click(f'[data-posting="{key}"]')
            result = page.locator('#result')
            expect(result.locator('.job-score')).to_contain_text('4.2 · Worth applying')
            expect(result.locator('.job-score')).to_contain_text('You review agent output.')
            expect(result.locator('.legit-check')).to_contain_text('Check these before applying')
            expect(result.locator('.legit-check')).to_contain_text('Short link hides the real site.')
            answers = result.locator('.form-answers')
            expect(answers).to_contain_text('Why agent systems?')
            expect(answers).to_contain_text('I review fictional agent output.')
            expect(answers.locator('[data-copy-answer="q1"]')).to_be_visible()
            expect(answers).to_contain_text('Fill these yourself')
            expect(answers).to_contain_text('Email')
            expect(answers.locator('[data-rv="answers"]')).to_be_visible()
            expect(answers.locator('#r-questions')).to_be_attached()
            outreach = result.locator('.outreach')
            expect(outreach).to_contain_text('Hi [First name], could I ask how your team tests agents?')
            for kind in ('advice', 'recruiter', 'followup'):
                expect(outreach.locator(f'[data-rv="outreach"][data-type="{kind}"]')).to_be_visible()
            expect(outreach).to_contain_text('HQ never sends')
            expect(result.locator('[data-rv="cv"]').first).to_be_visible()
            browser.close()


class ReviewOwnership(unittest.TestCase):
    """CHQ-109: one rule owns every change to the To review view after an await.

    Rule: every change to the view (cards, status, notes, selection, locks, focus) and to the state that feeds it
    (drafts, selection, answered) is made by the owners below. Their callers are pcReviewRefresh, after its
    newest-read check, and pcReviewSave's confirmed-answer path; nothing else writes after an await."""

    WRITES = ('.textContent', '.innerHTML', '.replaceChildren', '.replaceWith', '.focus(', '.hidden=',
              '.value=', '.checked=', '.readOnly', '.setAttribute', '.removeAttribute', '.append(', '.remove(',
              '.open=', '.tabIndex')
    STATE = re.compile(r'PC_REVIEW\.(drafts|picked|answered|unsure|allowed|names)(\.(set|delete|add|clear)\(|\[)')
    OWNERS = {'pcReviewDraw', 'pcReviewFailed', 'pcReviewAnswered', 'pcReviewLock', 'pcReviewKeep', 'pcReviewCount',
              'pcReviewSettle', 'pcReviewNotes'}

    def functions(self):
        source = (HERE / 'hosted' / 'pc-tools.js').read_text(encoding='utf-8')
        review = source[source.index('let PC_REVIEW_AGENT'):source.index('/* Floating Settings popup')]
        found = {m.group(2): m.group(0) for m in re.finditer(r'^(async )?function (\w+)\(.*?\n\}\n', review, re.S | re.M)}
        return review, found

    def calls(self, body):
        return set(re.findall(r'\b(pcReview\w+|pcSourceHealth)\(', body))

    def test_nothing_writes_the_review_view_after_an_await_except_the_owners(self):
        review, bodies = self.functions()
        asynchronous = {name for name, body in bodies.items() if body.startswith('async ')}
        self.assertEqual(asynchronous, {'pcReviewSave', 'pcReviewRefresh'})
        # No direct write after the first await, and the only helpers called after it are the owners.
        allowed_after = {'pcReviewSave': {'pcReviewSettle', 'pcReviewAnswered', 'pcReviewRefresh', 'pcReviewLock', 'pcReviewBusy'},
                         'pcReviewRefresh': {'pcReviewDraw', 'pcReviewFailed', 'pcReviewHeld', 'pcReviewLock', 'pcReviewKeep'}}
        for name in sorted(asynchronous):
            after = bodies[name].split('await ', 1)[1]
            for write in self.WRITES:
                self.assertNotIn(write, after, f'{name} writes {write} after an await')
            self.assertIsNone(self.STATE.search(after), f'{name} changes drafts, selection or answers after an await')
            self.assertLessEqual(self.calls(after) - {name}, allowed_after[name], f'{name} calls a non-owner after an await')
        # Every state change and view write sits only in the owners and the card builder.
        for name, body in bodies.items():
            if self.STATE.search(body):
                self.assertIn(name, {'pcReviewAnswered', 'pcReviewDraw', 'pcReviewCard', 'pcReviewReenter', 'pcReviewSettle'},
                              f'{name} changes review state')
        # The owners are called only from where the rule says.
        callers = {'pcReviewDraw': {'pcReviewRefresh'}, 'pcReviewFailed': {'pcReviewRefresh'},
                   'pcReviewAnswered': {'pcReviewSave'}, 'pcReviewSettle': {'pcReviewSave'}}
        for owner, expected in callers.items():
            found = {name for name, body in bodies.items() if name != owner and owner + '(' in body}
            self.assertEqual(found, expected, owner)
        # The newest-read check comes before anything is drawn, and nothing remembers a focus target.
        refresh = bodies['pcReviewRefresh']
        self.assertLess(refresh.index('if(load!==PC_REVIEW.read)return'), refresh.index('pcReviewDraw('))
        self.assertEqual(refresh.count('load!==PC_REVIEW.read'), 2)  # after the read and after waiting for a save
        self.assertNotIn('from.', review)
        self.assertNotIn('.focus()', bodies['pcReviewSave'] + bodies['pcReviewRefresh'])


class TrackerLauncherDocs(unittest.TestCase):
    def test_plain_launcher_documents_fit_and_star_limitations(self):
        readme = (HERE.parent / 'tracker' / 'README.md').read_text(encoding='utf-8')
        launch = next(line for line in readme.splitlines() if 'open-tracker.bat' in line)
        instructions = readme.split(launch, 1)[1].strip().split('\n- ', 1)[0]
        self.assertIn('Not scored yet', instructions)
        self.assertIn('star is disabled', instructions)
        self.assertIn('tools/hq-dashboard/server.py', instructions)


class IntegrationSQLite(Integration):
    """The same server checks once the tracker lives in SQLite (step 00b).

    Excel is then only a mirror: an open workbook no longer blocks a save, and an
    edit typed into Excel is kept as a copy instead of changing the site.
    """

    def setUp(self):
        super().setUp()
        store_spec = importlib.util.spec_from_file_location('tracker_store_fixture', HERE.parent / 'tracker' / 'store.py')
        store = importlib.util.module_from_spec(store_spec)
        store_spec.loader.exec_module(store)
        self.assertTrue(store.migrate(self.book, apply=True)['ok'])

    def chq101_page(self, width, **options):
        from playwright.sync_api import expect, sync_playwright

        self.serve_tls()
        app_data = self.app.data

        def demo_data():
            data = app_data()
            job = data['jobs'][0]
            data['jobs'] = [
                job,
                {**job, '_id': 'chq101-sample', '_row': 3, 'Company': 'Sample Company', 'My status': 'Apply'},
                {**job, '_id': 'chq101-demo', '_row': 4, 'Company': 'Demo Company', 'My status': 'Applied'},
            ]
            return data

        self.enterContext(mock.patch.object(self.app, 'data', side_effect=demo_data))
        playwright = self.enterContext(sync_playwright())
        browser = playwright.webkit.launch()
        self.addCleanup(browser.close)
        context = browser.new_context(viewport={'width': width, 'height': 900}, ignore_https_errors=True,
                                      **options)
        page = context.new_page()
        self.browser_login(page)
        expect(page.locator('#sync')).to_contain_text('3 jobs')
        return page

    def test_chq101_tile_captions_fit(self):
        page = self.chq101_page(1024)
        captions = page.locator('.ov-tiles .tile-note')
        self.assertGreater(captions.count(), 0)
        self.assertEqual(captions.evaluate_all("""nodes => nodes.filter(node =>
            node.scrollWidth > node.clientWidth || !node.title
        ).map(node => node.textContent)"""), [])
        self.assertEqual(page.locator('.tile').evaluate_all("""tiles => tiles.filter(tile =>
            tile.scrollWidth > tile.clientWidth
        ).map(tile => tile.dataset.tile)"""), [])

    def test_chq101_sankey_text_size_after_svg_scaling(self):
        from playwright.sync_api import expect

        page = self.chq101_page(1024, reduced_motion='reduce')
        chart = page.get_by_role('img', name=re.compile(r'^Job search flow:'))
        links = chart.locator('.lnk-wrap')
        self.assertGreater(links.count(), 0)
        self.assertEqual(links.evaluate_all('nodes => nodes.filter(node => node.tabIndex >= 0).map(node => node.outerHTML)'), [])
        for width in (1024, 375):
            with self.subTest(width=width):
                page.set_viewport_size({'width': width, 'height': 900})
                if width == 375:
                    expect(page.locator('#sk')).to_have_class('compact')
                sizes = page.locator('#sk text, #sk .p').evaluate_all("""labels => labels.map(label =>
                    parseFloat(getComputedStyle(label).fontSize) * label.getScreenCTM().a
                )""")
                self.assertTrue(sizes)
                self.assertGreaterEqual(min(sizes), 12)

    def test_chq101_overview_type_and_contrast(self):
        from playwright.sync_api import expect

        page = self.chq101_page(1440, color_scheme='dark')
        trends = page.locator('.tile-trend').filter(has_text=re.compile(r'^(0\.0|33\.3)%$'))
        expect(trends.filter(has_text='0.0%').first).to_be_visible()
        expect(trends.filter(has_text='33.3%').first).to_be_visible()
        badges = page.locator('.ov-pill-badge')
        expect(page.locator('.ov-pill-badge.g')).to_be_visible()
        expect(page.locator('.ov-pill-badge.r')).to_be_visible()
        for theme, background in (('dark', 'rgb(21, 24, 31)'), ('light', 'rgb(255, 255, 255)')):
            page.locator('html').evaluate('(root, theme) => root.dataset.theme = theme', theme)
            expect(page.locator('.tile').first).to_have_css('background-color', background)
            for elements in (trends, badges):
                results = elements.evaluate_all(r"""nodes => {
                    const luminance = rgb => {
                        const channels = rgb.match(/[0-9]+/g).slice(0, 3).map(n => n / 255);
                        return channels.reduce((sum, n, i) => sum + [0.2126, 0.7152, 0.0722][i] *
                            (n <= 0.04045 ? n / 12.92 : ((n + 0.055) / 1.055) ** 2.4), 0);
                    };
                    return nodes.map(node => {
                        const style = getComputedStyle(node);
                        const card = node.closest('.tile') || node;
                        const a = luminance(style.color), b = luminance(getComputedStyle(card).backgroundColor);
                        return [node.closest('.tile')?.dataset.tile || node.className,
                            (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05)];
                    });
                }""")
                for label, contrast in results:
                    with self.subTest(theme=theme, label=label):
                        self.assertGreaterEqual(contrast, 4.5)
        for selector in ('.tile-lbl', '.tile-note', '.tile-trend', '#sk text', '.ov-pill-badge'):
            with self.subTest(selector=selector):
                sizes = page.locator(selector).evaluate_all('nodes => nodes.map(n => parseFloat(getComputedStyle(n).fontSize))')
                self.assertTrue(sizes)
                self.assertGreaterEqual(min(sizes), 12)

    def test_chq101_one_heading_per_tab(self):
        from playwright.sync_api import expect

        page = self.chq101_page(1440)
        expect(page.locator('.brand h1')).to_have_count(0)
        for tab in page.locator('.seg [role="tab"]:visible:enabled').all():
            with self.subTest(tab=tab.get_attribute('data-v')):
                tab.click()
                expect(page.locator('h1:visible')).to_have_count(1)

    def test_chq101_board_move_and_desktop_header_targets(self):
        page = self.chq101_page(1440)
        with self.subTest(controls='desktop header and navigation'):
            buttons = page.locator('.top button:visible, .seg button:visible, #sidebarToggle')
            heights = buttons.evaluate_all('nodes => nodes.map(n => n.getBoundingClientRect().height)')
            self.assertGreaterEqual(min(heights), 36)
        for width in (1440, 375):
            with self.subTest(width=width):
                page.set_viewport_size({'width': width, 'height': 900})
                page.click('.seg [data-v="board"]')
                moves = page.locator('.bcard-move-btn')
                self.assertEqual(moves.count(), 3)
                job_keys = moves.evaluate_all('nodes => nodes.map(n => n.dataset.k)')
                self.assertTrue(all(job_keys))
                self.assertEqual(len(set(job_keys)), 3)
                self.assertGreaterEqual(min(moves.evaluate_all('nodes => nodes.map(n => n.getBoundingClientRect().height)')), 32)

    def test_chq101_phone_search_title_stacks(self):
        page = self.chq101_page(375)
        page.click('.seg [data-v="search"]')
        self.assertTrue(page.locator('#v-search .ov-header').evaluate("""header => {
            const title = header.querySelector('h1').getBoundingClientRect();
            const subtitle = header.querySelector('.ov-subtitle').getBoundingClientRect();
            return Math.abs(title.width - header.getBoundingClientRect().width) < 1
                && subtitle.top >= title.bottom;
        }"""))

    def test_chq101_named_transitions_and_reduced_motion(self):
        from playwright.sync_api import expect

        tracker = (HERE.parent / 'tracker' / 'index.html').read_text(encoding='utf-8')
        hosted = (HERE / 'hosted' / 'hosted.css').read_text(encoding='utf-8')
        with self.subTest(rule='named transition properties'):
            self.assertEqual(re.findall(r'transition\s*:\s*all\b', tracker + hosted), [])
        page = self.chq101_page(1440)
        hosted_views = (HERE / 'hosted' / 'views.html').read_text(encoding='utf-8')
        # The PC build replaces the hosted Search form. Mount it under the built page's CSS.
        page.locator('#f-search').evaluate("""(form, views) => {
            const hosted = new DOMParser().parseFromString(views, 'text/html');
            form.replaceWith(hosted.querySelector('#f-search'));
        }""", hosted_views)
        card_properties = 'border-color, box-shadow'
        for view, controls in (
            ('search', {
                '.s-chip': 'background, color, border-color, transform',
                '.s-lvl-btn': 'background, color, border-color, box-shadow',
                '.bento-card': card_properties,
            }),
            ('review', {'.docs-panel': card_properties}),
        ):
            page.locator(f'.seg [data-v="{view}"]').click()
            for motion in ('no-preference', 'reduce'):
                page.emulate_media(reduced_motion=motion)
                for selector, normal_properties in controls.items():
                    with self.subTest(motion=motion, selector=selector):
                        control = page.locator(selector).first
                        expect(control).to_be_visible()
                        expected_properties = 'none' if motion == 'reduce' else normal_properties
                        expect(control).to_have_css('transition-property', expected_properties)

    def test_chq101_keyboard_focus_in_search_and_add_dialog(self):
        from playwright.sync_api import expect

        page = self.chq101_page(375, reduced_motion='reduce')
        page.locator('.brand').focus()
        page.keyboard.press('Tab')
        expect(page.locator('#q')).to_be_focused()
        expect(page.locator('#appSearch')).not_to_have_css('box-shadow', 'none')
        page.locator('#addbtn').focus()
        page.keyboard.press('Enter')
        dialog = page.locator('#addDlg')
        expect(dialog).to_be_focused()
        with self.subTest(control='dialog'):
            expect(dialog).to_have_css('outline-style', 'solid')
        focus_color = dialog.evaluate('node => getComputedStyle(node).outlineColor')
        sheet = dialog.locator('#addSheet')
        resting_border = sheet.evaluate('node => getComputedStyle(node).borderTopColor')
        page.keyboard.press('Tab')
        expect(sheet).to_be_focused()
        expect(sheet).not_to_have_css('border-top-color', resting_border)
        # WebKit uses a native select and suppresses its shadow. The blue border is visible.
        expect(sheet).to_have_css('border-top-color', focus_color)
        page.keyboard.press('Tab')
        page.keyboard.press('Tab')
        company = dialog.locator('[name="Company"]')
        expect(company).to_be_focused()
        expect(company).to_have_css('box-shadow', re.compile(r'\b0px 0px 0px 3px\b'))

    def test_store_is_sqlite(self):
        self.login()
        self.assertEqual(self.data()['store'], 'sqlite')

    def test_history_excludes_a_stored_row_the_tracker_hides(self):
        store = self.app.tracker.store
        with closing(store.Store(store.db_path(self.book))) as storage, storage.db:
            db = storage.db
            sheet = 'Fictional jobs'
            head = store.decode(db.execute('SELECT header FROM layouts WHERE sheet=?', (sheet,)).fetchone()[0])
            storage.put_row('jobs', sheet, 3, head,
                            [3, '', 'Example Engineer', 'Applied', '', 'Partial row', ''])
            visible_id, hidden_id = (storage.job_ref(f'{sheet}|{row}') for row in (2, 3))
            self.assertIsNotNone(hidden_id)
            db.execute("UPDATE jobs SET first_seen='2026-01-02' WHERE id=?", (visible_id,))
            db.execute("UPDATE jobs SET first_seen='2026-01-03' WHERE id=?", (hidden_id,))
            db.execute("INSERT INTO moves(job_id, from_status, to_status, at) VALUES (?, 'Review', 'Applied', '2026-01-04')",
                       (hidden_id,))

        self.login()
        data = self.data()
        self.assertEqual([job['_id'] for job in data['jobs']], [f'{sheet}|2'])
        self.assertEqual([(day['date'], day['total'], day['review']) for day in data['history']],
                         [('2026-01-02', 1, 1)])
        self.assertEqual(data['activity'], [{'key': f'{sheet}|2', 'date': '2026-01-02'}])

    def test_page_data_reads_an_older_schema_without_upgrading(self):
        path = self.app.tracker_db_path
        backups = path.parent / '.tracker-backups'

        def snapshot():
            with closing(sqlite3.connect(path)) as db:
                schema = db.execute('SELECT * FROM sqlite_master ORDER BY name').fetchall()
                meta = db.execute('SELECT * FROM meta ORDER BY key').fetchall()
            return schema, meta, backups.exists(), sorted(backups.iterdir()) if backups.exists() else []

        with closing(sqlite3.connect(path)) as db, db:
            db.execute('DROP TABLE board_reads')
            db.execute('DROP TABLE judgements')
            db.execute('DROP TABLE choice_signals')
            for table, columns in {
                'checks': ('run_id', 'posting_row', 'kind', 'observation', 'detail', 'at'),
                'postings': ('state', 'closed_on', 'close_reason', 'title', 'place'),
                'jobs': ('starred',), 'old_jobs': ('starred',),
            }.items():
                for column in columns:
                    db.execute(f'ALTER TABLE {table} DROP COLUMN {column}')
            db.execute("UPDATE meta SET value=3 WHERE key='schema_version'")
            db.execute("UPDATE jobs SET first_seen='2026-01-02'")
        before = snapshot()
        self.login()
        data = self.data()
        self.assertEqual(data['store'], 'sqlite')
        self.assertEqual(data['version'], 'db-1')
        self.assertEqual(data['jobs'][0]['posting']['state'], 'unknown')
        self.assertIsNone(data['jobs'][0]['judgement'])
        self.assertFalse(data['jobs'][0]['starred'])
        self.assertEqual(data['stale_boards'], [])
        self.assertEqual([(day['date'], day['total']) for day in data['history']], [('2026-01-02', 1)])
        self.assertEqual(snapshot(), before)

    def test_unscored_legacy_judgement_is_hidden_on_schema_seven(self):
        path = self.app.tracker_db_path
        with closing(sqlite3.connect(path)) as db, db:
            if 'score' in {row[1] for row in db.execute('PRAGMA table_info(judgements)')}:
                db.execute('ALTER TABLE judgements DROP COLUMN score')
            db.execute("UPDATE meta SET value=7 WHERE key='schema_version'")
            db.execute("INSERT INTO judgements(job_id, current, fit) SELECT id, 1, 'Good' FROM jobs")
        before = path.read_bytes()
        self.login()
        self.assertIsNone(self.data()['jobs'][0]['judgement'])
        self.assertEqual(path.read_bytes(), before)

    def test_score_page_data_uses_current_qualification_and_evidence_titles(self):
        evidence = self.state / 'evidence'
        evidence.mkdir()
        (evidence / 'E-701-example.md').write_text(
            '# E-701 — Example SQL reporting\n\n- level: verified\n', encoding='utf-8')
        with closing(sqlite3.connect(self.app.tracker_db_path)) as db, db:
            job_id = db.execute('SELECT id FROM jobs').fetchone()[0]
            for pass_name, current, fit, score, error in (
                ('qualification', 0, 'Skip', 3.1, None),
                ('qualification', 1, 'Worth applying', 4.2, None),
                ('want', 1, 'Apply now', 4.9, None),
                ('qualification', 0, None, None, 'Temporary failure'),
            ):
                db.execute('''INSERT INTO judgements(job_id, pass, current, fit, score, error, why, requirements)
                              VALUES (?, ?, ?, ?, ?, ?, ?, ?)''',
                           (job_id, pass_name, current, fit, score, error,
                            json.dumps([dict(text='Relevant reporting', quote='Write reports.', evidence=['E-701']),
                                        dict(text='Related analysis', quote='Analyze results.', evidence=['E-701'])]),
                            json.dumps([dict(text='Write reports', state='supported', evidence=['E-701']),
                                        dict(text='Use E-702', state='unknown', evidence=['E-702'])])))
        self.enterContext(mock.patch.object(hq.hq_settings, 'data_root', return_value=self.state))
        self.login()
        data = self.data()
        judge = data['jobs'][0]['judgement']
        self.assertEqual((judge['score'], judge['action']), (4.2, 'Worth applying'))
        self.assertEqual(judge['reasons'], [
            dict(text='Relevant reporting', quote='Write reports.', evidenceTitles=['Example SQL reporting']),
            dict(text='Related analysis', quote='Analyze results.', evidenceTitles=['Example SQL reporting']),
        ])
        self.assertEqual(judge['notes'], ['The latest check failed. Showing the last judgement.'])
        self.assertEqual(judge['requirements'], [
            dict(text='Write reports', state='supported', evidenceTitles=['Example SQL reporting']),
            dict(text='Use evidence', state='unknown', evidenceTitles=[]),
        ])
        self.assertNotRegex(json.dumps(judge), r'\bE-\d+\b')
        version = json.loads(self.request('GET', '/api/version')[2])
        self.assertEqual(version['fitVersion'], data['fitVersion'])

    def test_star_and_unstar_are_idempotent(self):
        self.login()
        start = self.data()
        base = dict(sheet='Fictional jobs', row=2, expect={'Company': 'Example Company', 'Role': 'Example Engineer'})

        def save(**fields):
            payload = dict(base, version=self.data()['version'], requestId=str(uuid.uuid4()), **fields)
            first = self.request('POST', '/api/star', payload)
            self.assertEqual(first[0], 200, first[2])
            self.assertEqual(self.request('POST', '/api/star', payload)[2], first[2])
            return json.loads(first[2])

        star = save(starred=True)
        self.assertTrue(self.data()['jobs'][0]['starred'])
        self.assertEqual(self.data()['fitVersion'], start['fitVersion'])
        self.assertIsNone(save(starred=True)['choice'])
        unstar = save(starred=False)
        self.assertFalse(self.data()['jobs'][0]['starred'])
        restar = save(starred=True)
        self.assertTrue(self.data()['jobs'][0]['starred'])
        save(starred=False)
        self.assertFalse(self.data()['jobs'][0]['starred'])
        with closing(sqlite3.connect(self.app.tracker_db_path)) as db:
            events = db.execute('''SELECT kind, value, active, supersedes, origin, owner, idempotency_key
                                   FROM choice_signals ORDER BY id''').fetchall()
        self.assertEqual([event[:6] for event in events], [
            ('star', '1', 0, None, 'site', 'owner'),
            ('star', '0', 0, star['choice'], 'site', 'owner'),
            ('star', '1', 0, unstar['choice'], 'site', 'owner'),
            ('star', '0', 1, restar['choice'], 'site', 'owner'),
        ])
        self.assertEqual(len({event[-1] for event in events}), 4)

    def test_site_moves_record_choices_without_teaching_rejection(self):
        self.login()
        version, request_id = self.data()['version'], str(uuid.uuid4())
        skipped = self.edit(status='Skipped', reason='Example schedule', version=version, requestId=request_id)
        self.assertEqual(skipped[0], 200, skipped[2])
        self.assertEqual(self.edit(status='Skipped', reason='Example schedule', version=version,
                                   requestId=request_id)[2], skipped[2])
        self.assertEqual(self.edit(status='Review')[0], 200)
        self.assertEqual(self.data()['jobs'][0]['My status'], 'Review')
        self.assertEqual(self.edit(status='Applied', date='2026-01-01')[0], 200)
        self.assertEqual(self.edit(status='Rejected')[0], 200)
        with closing(sqlite3.connect(self.app.tracker_db_path)) as db:
            events = db.execute('SELECT kind, value, active, supersedes, reason FROM choice_signals ORDER BY id').fetchall()
            stages = db.execute('SELECT to_status FROM moves ORDER BY id').fetchall()
        self.assertEqual(events, [
            ('skip', 'Skipped', 1, None, 'Example schedule'),
            ('move', 'Review', 1, None, None),
            ('apply', 'Applied', 1, None, None),
        ])
        self.assertEqual(stages, [('Skipped',), ('Review',), ('Applied',), ('Rejected',)])

    def test_legacy_undo_parameters_do_not_change_choice_recording(self):
        self.login()
        skipped = self.edit(status='Skipped')
        self.assertEqual(skipped[0], 200, skipped[2])
        returned = self.edit(status='Review', undoChoice=json.loads(skipped[2])['choice'])
        self.assertEqual(returned[0], 200, returned[2])
        self.assertEqual(self.data()['jobs'][0]['My status'], 'Review')
        self.assertEqual(self.edit(status='Apply', undoStage=True)[0], 200)

        def star(starred, **extra):
            return self.request('POST', '/api/star', dict(
                sheet='Fictional jobs', row=2, expect={'Company': 'Example Company', 'Role': 'Example Engineer'},
                version=self.data()['version'], requestId=str(uuid.uuid4()), starred=starred, **extra))

        starred = star(True)
        self.assertEqual(starred[0], 200, starred[2])
        removed = star(False, undoChoice=json.loads(starred[2])['choice'])
        self.assertEqual(removed[0], 200, removed[2])
        self.assertFalse(self.data()['jobs'][0]['starred'])
        with closing(sqlite3.connect(self.app.tracker_db_path)) as db:
            self.assertEqual(db.execute('SELECT kind, value FROM choice_signals ORDER BY id').fetchall(), [
                ('skip', 'Skipped'), ('move', 'Review'), ('move', 'Apply'), ('star', '1'), ('star', '0'),
            ])

    def test_move_and_star_offer_no_undo_controls_browser(self):
        from playwright.sync_api import expect, sync_playwright

        self.serve_tls()
        with sync_playwright() as p:
            browser = p.webkit.launch()
            page = browser.new_page(viewport={'width': 1366, 'height': 900}, ignore_https_errors=True)
            self.browser_login(page)
            page.locator('.seg [data-v="board"]').click()
            page.locator('.bcard', has_text='Example Engineer').click()
            drawer = page.locator('#drawer')
            with self.app.tracker.workbook_lock(self.book):
                drawer.locator('select[data-status]').select_option('Skipped')
                expect(page.locator('#pc-saves')).to_contain_text('Waiting for Excel or the job scan')
                waiting = self.app.queue.recent()[0]
                self.assertEqual(waiting['status'], 'waiting')
                self.assertEqual(self.app.data()['jobs'][0]['My status'], 'Review')
            self.app.queue.process_one()
            self.assertEqual(self.app.queue.get(waiting['id'])['status'], 'saved')
            expect(page.locator('#tmsg')).to_contain_text('→ Skipped', timeout=10000)
            expect(page.get_by_role('button', name=re.compile('undo', re.I))).to_have_count(0)
            self.assertEqual(self.app.data()['jobs'][0]['My status'], 'Skipped')

            star = drawer.get_by_role('button', name='Star this job')
            star.click()
            expect(page.locator('#tmsg')).to_have_text('Job starred')
            expect(star).to_have_attribute('aria-pressed', 'true')
            expect(page.get_by_role('button', name=re.compile('undo', re.I))).to_have_count(0)
            drawer.get_by_role('button', name='Close details').click()
            page.locator('.seg [data-v="overview"]').click()
            expect(page.locator('.ov-activity-feed li', has_text='Example Company moved to Skipped')
                   .locator('time')).to_have_attribute('datetime', re.compile(r'^\d{4}-\d{2}-\d{2}$'))
            browser.close()

    def test_starred_lower_score_leads_list_and_overview_browser(self):
        from playwright.sync_api import expect, sync_playwright

        self.login()
        code, _, body = self.request('POST', '/api/add', {
            'sheet': 'Fictional jobs', 'Company': 'Example Higher Score', 'Role': 'Example Analyst',
            'version': self.data()['version'], 'requestId': str(uuid.uuid4()),
        })
        self.assertEqual(code, 200, body)
        with closing(sqlite3.connect(self.app.tracker_db_path)) as db, db:
            db.execute("""INSERT INTO judgements(job_id, current, fit, score)
                          SELECT id, 1, CASE WHEN company='Example Higher Score' THEN 'Apply now' ELSE 'Skip' END,
                          CASE WHEN company='Example Higher Score' THEN 4.8 ELSE 3.2 END FROM jobs""")
        self.serve_tls()
        with sync_playwright() as p:
            browser = p.webkit.launch()
            page = browser.new_page(viewport={'width': 1366, 'height': 900}, ignore_https_errors=True)
            self.browser_login(page)
            page.locator('.seg [data-v="list"]').click()
            self.expect_fit_labels(page, ['4.8 · Apply now', '3.2 · Skip'])
            page.locator('.seg [data-v="board"]').click()
            page.locator('.bcard', has_text='Example Engineer').click()
            drawer = page.locator('#drawer')
            star = drawer.get_by_role('button', name='Star this job')
            star.click()
            expect(star).to_have_attribute('aria-pressed', 'true')
            drawer.get_by_role('button', name='Close details').click()

            # A star still takes priority over score.
            page.locator('.seg [data-v="list"]').click()
            self.expect_fit_labels(page, ['3.2 · Skip', '4.8 · Apply now'])
            page.locator('.seg [data-v="overview"]').click()
            expect(page.locator('.ov-job-list .fit-chip')).to_have_text(['3.2 · Skip', '4.8 · Apply now'])
            browser.close()

    def test_legacy_verify_shows_source_warning_and_keeps_owner_notes_browser(self):
        from playwright.sync_api import expect, sync_playwright

        with self.app.tracker.editing_workbook() as wb:
            sheet = wb['Fictional jobs']
            sheet.cell(1, 8).value = 'Verdict'
            sheet.cell(2, 8).value = 'Verify'
            sheet.cell(2, 6).value = (
                'Lane: Verify\nWhy it fits: Example.\n'
                'Next step: Review the original posting and remaining application checks.\n\n'
                'Owner note: confirm the schedule.'
            )
        self.serve_tls()
        with sync_playwright() as p:
            browser = p.webkit.launch()
            page = browser.new_page(viewport={'width': 1366, 'height': 900}, ignore_https_errors=True)
            self.browser_login(page)
            page.locator('.seg [data-v="board"]').click()
            page.locator('.bcard', has_text='Example Engineer').click()
            drawer = page.locator('#drawer')
            expect(drawer.locator('.judge-note')).to_have_text('Check: source unclear')
            notes = drawer.locator('[data-note]')
            expect(notes).not_to_have_value(re.compile(r'Lane: Verify'))
            expect(notes).to_have_value(re.compile(r'Owner note: confirm the schedule\.'))
            browser.close()

    def test_review_cards_claim_no_more_than_the_list_says_browser(self):
        """CHQ-109: the list has no location verdict, so a card must not say the job passed or is untracked."""
        from playwright.sync_api import expect, sync_playwright

        # A job let in on a relocation offer, with its place still unclear, looks exactly like the plain row.
        rows = [dict(identity=name, title=name, company='Example Company', link='https://example.com/' + name,
                     place_text='Elsewhereland', posted_on='2026-01-05', found_by='Employer website',
                     repost_note='', source_link='', pending_yes=False)
                for name in ('Plain', 'Undated', 'Pending')]
        rows[1].update(date_confirmed=False, date_note='Date not confirmed by employer')
        rows[2]['pending_yes'] = True
        self.serve_tls()
        with sync_playwright() as p:
            browser = p.webkit.launch()
            page = browser.new_page(ignore_https_errors=True)
            page.route('**/api/to-review', lambda route: route.fulfill(
                json=dict(jobs=rows, remaining=len(rows), suggestions=[])))
            page.route('**/api/to-review/answer', lambda route: route.fulfill(json=dict(ok=True, answered=1)))
            self.browser_login(page)
            page.locator('#to-review-tab').click()
            cards = page.locator('#to-review-jobs article')
            plain, undated, pending = (cards.filter(has_text=name + ' \u00b7') for name in ('Plain', 'Undated', 'Pending'))
            expect(plain.locator('.chip')).to_have_text('Eligibility not confirmed')
            expect(undated.locator('.chip')).to_have_text('Needs review')
            expect(pending.locator('.chip')).to_have_text('Save not finished')
            for card in (plain, undated, pending):
                expect(card).to_contain_text('Check location and work authorization in the posting.')
                expect(card).not_to_contain_text('Passed')
            expect(plain).to_contain_text('the title matches a role in your profile')
            expect(pending).not_to_contain_text('the title matches')
            expect(pending).to_contain_text('It may already be in your tracker.')
            plain.get_by_role('button', name='Skip').click()
            expect(plain.locator('.chip')).to_have_text('Skipped')
            expect(plain.locator('.review-result')).to_contain_text('Skipping adds nothing to your tracker')
            expect(plain).not_to_contain_text('Not tracked')
            expect(plain).not_to_contain_text('Not added to your tracker')
            browser.close()

    def test_review_retry_keeps_focus_and_bulk_skip_leaves_pending_browser(self):
        """CHQ-109: retry must not drop focus, and one unfinished Add must not block skipping the others."""
        from playwright.sync_api import expect, sync_playwright

        rows = [dict(identity=name, title=name, company='Example Company', link='https://example.com/' + name,
                     place_text='Elsewhereland', posted_on='2026-01-05', found_by='Employer website',
                     repost_note='', source_link='', pending_yes=name == 'Pending')
                for name in ('Plain', 'Pending')]
        broken, sent = [False], []

        def listing(route):
            if broken[0]:
                route.fulfill(status=503, json=dict(error='Fictional outage.'))
            else:
                route.fulfill(json=dict(jobs=rows, remaining=len(rows), suggestions=[]))

        def answer(route):
            sent.append(route.request.post_data_json)
            route.fulfill(json=dict(ok=True, answered=len(sent[-1]['identities'])))

        self.serve_tls()
        with sync_playwright() as p:
            browser = p.webkit.launch()
            page = browser.new_page(ignore_https_errors=True)
            page.route('**/api/to-review', listing)
            page.route('**/api/to-review/answer', answer)
            self.browser_login(page)
            expect(page.locator('#to-review-tab')).to_be_enabled()
            broken[0] = True
            page.locator('#to-review-tab').click()
            retry = page.get_by_role('button', name='Try again')
            retry.focus()
            page.keyboard.press('Enter')
            expect(retry).to_be_focused()
            broken[0] = False
            page.keyboard.press('Enter')
            expect(page.locator('#to-review-jobs article')).to_have_count(2)
            expect(page.locator('#to-review-status')).to_be_focused()

            cards = page.locator('#to-review-jobs article')
            plain, pending = (cards.filter(has_text=name + ' ·') for name in ('Plain', 'Pending'))
            skip = page.locator('[data-review-bulk="no"]')
            pending.locator('.review-check').check()
            skip.click()
            expect(page.locator('#to-review-status')).to_contain_text('Not skipped')
            self.assertEqual(sent, [])
            plain.locator('.review-check').check()
            skip.click()
            expect(plain.locator('.chip')).to_have_text('Skipped')
            expect(pending.locator('.chip')).to_have_text('Save not finished')
            expect(page.locator('#to-review-status')).to_contain_text('Use Finish adding')
            self.assertEqual([item['identities'] for item in sent], [['Plain']])
            browser.close()

    def test_review_keeps_exact_link_save_result_and_user_focus_browser(self):
        """CHQ-109: exact posting URL, a failed reload keeps the save result, and late replies steal nothing."""
        from playwright.sync_api import expect, sync_playwright

        exact = 'https://EXAMPLE.com:443/jobs/role?ref=Foo#Apply'
        rows = [dict(identity=name, title=name, company='Example Company', link=exact,
                     place_text='Elsewhereland', posted_on='2026-01-05', found_by='Employer website',
                     repost_note='', source_link=exact, pending_yes=False)
                for name in ('Alpha', 'Bravo')]
        mode, loads, answers = ['ok'], [], []
        listed = dict(jobs=rows, remaining=len(rows), suggestions=[])

        def listing(route):
            if mode[0] == 'hold':
                loads.append(route)
            elif mode[0] == 'down':
                route.fulfill(status=503, json=dict(error='Fictional outage.'))
            else:
                route.fulfill(json=listed)

        self.serve_tls()
        with sync_playwright() as p:
            browser = p.webkit.launch()
            page = browser.new_page(ignore_https_errors=True)

            def wait_for(held):
                for _ in range(100):
                    if held:
                        return
                    page.wait_for_timeout(50)
                self.fail('request never arrived')

            page.route('**/api/to-review', listing)
            page.route('**/api/to-review/answer', lambda route: answers.append(route))
            self.browser_login(page)
            page.locator('#to-review-tab').click()
            cards = page.locator('#to-review-jobs article')
            alpha, bravo = (cards.filter(has_text=name + ' ·') for name in ('Alpha', 'Bravo'))
            expect(alpha.get_by_role('link', name='Open posting')).to_have_attribute('href', exact)
            expect(alpha.get_by_role('link', name='Employer website')).to_have_attribute('href', exact)

            # A reply that arrives after the user moved on must not pull focus back.
            alpha.get_by_role('button', name='Skip').focus()
            page.keyboard.press('Enter')
            wait_for(answers)
            bravo.locator('[name="reason"]').focus()
            answers.pop().fulfill(json=dict(ok=True, answered=1))
            expect(alpha.locator('.chip')).to_have_text('Skipped')
            expect(bravo.locator('[name="reason"]')).to_be_focused()

            # A partial save followed by a failed reload keeps the result, also after retry.
            page.locator('.seg [data-v="overview"]').click()
            page.locator('#to-review-tab').click()
            expect(cards).to_have_count(2)
            for card in (alpha, bravo):
                card.locator('.review-check').check()
            page.locator('[data-review-bulk="no"]').click()
            wait_for(answers)
            mode[0] = 'down'
            answers.pop().fulfill(json=dict(ok=True, answered=1))
            status = page.locator('#to-review-status')
            expect(status).to_contain_text('Fictional outage.')
            expect(status).to_contain_text('1 of 2 answers saved')
            page.get_by_role('button', name='Try again').click()
            expect(status).to_contain_text('1 of 2 answers saved')
            expect(status).to_contain_text('Fictional outage.')
            mode[0] = 'hold'
            page.get_by_role('button', name='Try again').click()
            wait_for(loads)
            older = loads.pop()

            # A newer load wins over an older one that fails late.
            mode[0] = 'ok'
            page.locator('.seg [data-v="overview"]').click()
            page.locator('#to-review-tab').click()
            expect(cards).to_have_count(2)
            older.fulfill(status=503, json=dict(error='Stale outage.'))
            page.wait_for_timeout(300)
            expect(cards).to_have_count(2)
            expect(status).not_to_contain_text('Stale outage.')

            browser.close()

    def test_review_date_warning_survives_every_card_state_browser(self):
        """CHQ-109: an unconfirmed date stays marked while pending, added or skipped."""
        from playwright.sync_api import expect, sync_playwright

        # name: (date unconfirmed, pending, button to press, chip before, chip after)
        table = {
            'SureNew': (False, False, None, 'Eligibility not confirmed', None),
            'SureAdded': (False, False, 'Add to tracker', 'Eligibility not confirmed', 'In tracker'),
            'SureSkipped': (False, False, 'Skip', 'Eligibility not confirmed', 'Skipped'),
            'SurePending': (False, True, None, 'Save not finished', None),
            'SureFinished': (False, True, 'Finish adding', 'Save not finished', 'In tracker'),
            'UnsureNew': (True, False, None, 'Needs review', None),
            'UnsureAdded': (True, False, 'Add to tracker', 'Needs review', 'In tracker'),
            'UnsureSkipped': (True, False, 'Skip', 'Needs review', 'Skipped'),
            'UnsurePending': (True, True, None, 'Save not finished', None),
            'UnsureFinished': (True, True, 'Finish adding', 'Save not finished', 'In tracker'),
        }
        rows = []
        for name, (unsure, pending, *_) in table.items():
            row = dict(identity=name, title=name, company='Example Company', link='https://example.com/' + name,
                       place_text='Elsewhereland', posted_on='2026-01-05', found_by='Example job feed',
                       repost_note='', source_link='', pending_yes=pending)
            if unsure:
                row.update(date_confirmed=False, date_note='Date not confirmed by employer')
            rows.append(row)

        self.serve_tls()
        with sync_playwright() as p:
            browser = p.webkit.launch()
            page = browser.new_page(ignore_https_errors=True)
            page.route('**/api/to-review', lambda route: route.fulfill(
                json=dict(jobs=rows, remaining=len(rows), suggestions=[])))
            page.route('**/api/to-review/answer', lambda route: route.fulfill(json=dict(ok=True, answered=1)))
            self.browser_login(page)
            page.locator('#to-review-tab').click()
            wrong = []
            for name, (unsure, pending, button, before, after) in table.items():
                card = page.locator(f'#to-review-jobs article[data-identity="{name}"]')
                expect(card.locator('.chip')).to_have_text(before)
                stages = ['before']
                for stage in (['before', 'after'] if button else stages):
                    if stage == 'after':
                        card.get_by_role('button', name=button).click()
                        expect(card.locator('.chip')).to_have_text(after)
                    text = card.inner_text()
                    if (('Date not confirmed by employer' in text) != unsure
                            or ('date not confirmed)' in text) != unsure):
                        wrong.append(f'{name} {stage}')
                    if stage == 'after' and ('Check location' in text or 'Save not finished' in text):
                        wrong.append(f'{name} {stage}: open-card wording remains')
            self.assertEqual(wrong, [])
            browser.close()

    def review_queue(self, p, names, **extra):
        """A To review page whose list reads and saves are held or answered by the test."""
        rows = [dict(identity=name, title=name, company='Example Company', link='https://example.com/' + name,
                     place_text='Elsewhereland', posted_on='2026-01-05', found_by='Employer website',
                     repost_note='', source_link='', pending_yes=False, **extra) for name in names]
        state = dict(rows=rows, hold=False, down=False, reads=[], saves=[])

        def listing(route):
            if state['hold']:
                state['reads'].append(route)
            elif state['down']:
                route.fulfill(status=503, json=dict(error='Fictional outage.'))
            else:
                route.fulfill(json=self.listed(state['rows']))

        self.serve_tls()
        browser = p.webkit.launch()
        page = browser.new_page(ignore_https_errors=True)
        page.route('**/api/to-review', listing)
        page.route('**/api/to-review/answer', lambda route: state['saves'].append(route))
        self.browser_login(page)

        def held(kind):
            for _ in range(100):
                if state[kind]:
                    return state[kind].pop(0)
                page.wait_for_timeout(50)
            self.fail(kind + ' never arrived')

        def card(name):
            return page.locator(f'#to-review-jobs article[data-identity="{name}"]')

        return browser, page, state, held, card

    def listed(self, rows):
        return dict(jobs=rows, remaining=len(rows), suggestions=[],
                    sources=[dict(state='ok', source='Example board', found=len(rows))])

    def test_review_superseded_requests_touch_nothing_browser(self):
        """CHQ-109: a late retry or a late post-save reload must not move focus or overwrite newer notes."""
        from playwright.sync_api import expect, sync_playwright

        with sync_playwright() as p:
            browser, page, state, held, card = self.review_queue(p, ('Alpha', 'Bravo'))
            expect(page.locator('#to-review-tab')).to_be_enabled()
            state['down'] = True
            page.locator('#to-review-tab').click()
            state.update(down=False, hold=True)
            page.get_by_role('button', name='Try again').focus()
            page.keyboard.press('Enter')
            older = held('reads')
            state['hold'] = False
            page.evaluate('() => { pcReviewRefresh() }')
            note = card('Bravo').locator('[name="reason"]')
            note.fill('typed in the newer view')
            older.fulfill(json=self.listed(state['rows']))
            page.wait_for_timeout(300)
            expect(note).to_be_focused()
            expect(note).to_have_value('typed in the newer view')

            # A partial save starts a reload; a newer read overtakes it and the user keeps typing.
            for name in ('Alpha', 'Bravo'):
                card(name).locator('.review-check').check()
            page.locator('[data-review-bulk="no"]').click()
            save = held('saves')
            state['hold'] = True
            save.fulfill(json=dict(ok=True, answered=1))
            older = held('reads')
            state['hold'] = False
            page.evaluate('() => { pcReviewRefresh() }')
            status = page.locator('#to-review-status')
            expect(status).to_contain_text('1 of 2 answers saved')
            note.fill('newer words')
            older.fulfill(json=self.listed(state['rows']))
            page.wait_for_timeout(300)
            expect(note).to_be_focused()
            expect(note).to_have_value('newer words')
            expect(status).to_contain_text('1 of 2 answers saved')
            browser.close()

    def test_review_saves_and_redraws_keep_state_and_focus_browser(self):
        """CHQ-109: reads that overlap a save cannot revive an answered card; redraws keep the user's place."""
        from playwright.sync_api import expect, sync_playwright

        with sync_playwright() as p:
            browser, page, state, held, card = self.review_queue(p, ('Alpha', 'Bravo', 'Cara'))
            page.locator('#to-review-tab').click()
            expect(card('Cara')).to_be_visible()

            # A redraw keeps the typed note, the cursor, the selection and focus.
            note = card('Bravo').locator('[name="reason"]')
            note.fill('keep these words')
            card('Cara').locator('.review-check').check()
            expect(page.locator('#to-review-bulk input')).to_have_count(0)  # no shared note for a bulk discard
            note.focus()
            page.evaluate('() => { document.activeElement.setSelectionRange(4, 4); return pcReviewRefresh() }')
            expect(note).to_be_focused()
            expect(note).to_have_value('keep these words')
            self.assertEqual(page.evaluate('() => document.activeElement.selectionStart'), 4)
            expect(card('Cara').locator('.review-check')).to_be_checked()

            summary = page.locator('#to-review-sources summary')
            summary.focus()
            page.evaluate('() => { pcReviewRefresh() }')
            expect(summary).to_be_focused()

            # A redraw during a save offers no second answer.
            card('Alpha').get_by_role('button', name='Skip').focus()
            page.keyboard.press('Enter')
            save = held('saves')
            page.evaluate('() => { pcReviewRefresh() }')
            expect(card('Alpha').get_by_role('button', name='Skip')).to_be_focused()
            expect(card('Alpha').get_by_role('button', name='Skip')).to_have_attribute('aria-disabled', 'true')
            page.keyboard.press('Enter')
            page.wait_for_timeout(200)
            self.assertEqual(state['saves'], [])

            # A read sent before the reply, arriving after it, is read again instead of drawn.
            state['hold'] = True
            page.evaluate('() => { pcReviewRefresh() }')
            stale = held('reads')
            before = state['rows']
            state['rows'] = before[1:]  # the server committed the Skip
            save.fulfill(json=dict(ok=True, answered=1))
            expect(card('Alpha').locator('.chip')).to_have_text('Skipped')
            expect(card('Alpha').locator('.review-result')).to_be_focused()
            state['hold'] = False
            stale.fulfill(json=self.listed(before))
            page.wait_for_timeout(300)
            # The stale read is read again; the list without Alpha keeps its confirmed result in place.
            expect(page.locator('#to-review-jobs article')).to_have_count(3)
            expect(card('Alpha').locator('.chip')).to_have_text('Skipped')
            expect(card('Alpha').locator('.review-result')).to_be_focused()
            expect(page.locator('#to-review-status')).to_contain_text('1 answer saved.')

            # Focus on the checkbox of the card being answered lands on its result.
            box = card('Bravo').locator('.review-check')
            box.check()
            page.locator('[data-review-bulk="no"]').click()
            save = held('saves')
            box.focus()
            save.fulfill(json=dict(ok=True, answered=2))
            expect(card('Bravo').locator('.review-result')).to_be_focused()

            # The older of two successful reads cannot replace the newer one.
            state['hold'] = True
            page.evaluate('() => { pcReviewRefresh() }')
            first = held('reads')
            page.evaluate('() => { pcReviewRefresh() }')
            second = held('reads')
            second.fulfill(json=self.listed([]))
            expect(page.locator('#to-review-jobs article form')).to_have_count(0)
            first.fulfill(json=self.listed(before))
            page.wait_for_timeout(300)
            expect(page.locator('#to-review-jobs article form')).to_have_count(0)
            browser.close()

    def test_review_shows_eligibility_and_support_as_the_row_says_browser(self):
        """CHQ-109: the queue words the engine's structured verdict, never judges, and keeps the posting link."""
        from playwright.sync_api import expect, sync_playwright

        quote = 'Must be authorized to work in <Freedonia> & nearby.'
        verdict = dict(reason='The posting asks for a permit you have not listed.', evidence=quote)
        rows = {
            'Fine': dict(eligibility=dict(outcome='eligible', reason='', evidence='')),
            'Clear': dict(eligibility=dict(outcome='no_restriction_found', reason='', evidence='')),
            'Unclear': dict(eligibility=dict(verdict, outcome='needs_review'), queue='home'),
            'Unlikely': dict(eligibility=dict(verdict, outcome='likely_ineligible'), queue='foreign',
                             evidence_url='https://example.com/evidence', sponsorship_note='Sponsorship: fictional.',
                             visa_evidence='We sponsor.', visa_reasons=[['visa', 'We sponsor visas', 'description']],
                             relocation_status='unknown',
                             relocation_reasons=[['relocation', 'Moving help', 'description']],
                             date_confirmed=False, date_note='Date not confirmed by employer'),
            'Absent': dict(),
            'Strange': dict(eligibility=dict(outcome='constructor', reason='Never shown', evidence='Never shown')),
        }
        with sync_playwright() as p:
            browser, page, state, held, card = self.review_queue(p, rows)
            for row in state['rows']:
                row.update(rows[row['identity']])
            page.locator('#to-review-tab').click()
            for name in ('Fine', 'Clear'):  # the older `eligible` reads the same
                expect(card(name).locator('.chip')).to_have_text('No restriction found in the posting')
            expect(card('Unclear').locator('.chip')).to_have_text('Eligibility needs review')
            expect(card('Unlikely').locator('.chip')).to_have_text('Needs review')  # the date is unconfirmed too
            for name in ('Absent', 'Strange'):
                expect(card(name).locator('.chip')).to_have_text('Eligibility not confirmed')
                expect(card(name)).not_to_contain_text('Never shown')
            for text in ('Likely ineligible', verdict['reason'], quote, 'Foreign review', 'Sponsorship: fictional.',
                         'visa (description) · We sponsor visas',
                         'Visa or work-permit wording from the posting', 'Relocation wording from the posting',
                         'Relocation status: unknown',
                         'relocation (description) · Moving help'):
                expect(card('Unlikely')).to_contain_text(text)
            expect(card('Unclear')).to_contain_text('Home review')
            expect(card('Absent')).not_to_contain_text('Home review')
            expect(card('Unlikely').get_by_role('link', name='Open posting')).to_have_attribute(
                'href', 'https://example.com/Unlikely')
            expect(card('Unlikely').get_by_role('link', name='Open evidence link')).to_have_attribute(
                'href', 'https://example.com/evidence')
            for name, button in (('Unlikely', 'Skip'), ('Unclear', 'Add to tracker')):
                card(name).get_by_role('button', name=button).click()
                held('saves').fulfill(json=dict(ok=True, answered=1))
                expect(card(name).locator('.review-result')).to_be_visible()
                expect(card(name)).to_contain_text(quote)
            expect(card('Unlikely')).to_contain_text('Likely ineligible')
            browser.close()

    def test_review_counterexamples_from_review_of_900c1f5_browser(self):
        # CHQ-109: focus moves only when its control goes away; no answer until the screen shows the last one.
        from playwright.sync_api import expect, sync_playwright

        with sync_playwright() as p:
            browser, page, state, held, card = self.review_queue(p, ('Alpha', 'Bravo', 'Cara'))
            filters = [dict(id='f1', kind='title_drop', value='intern', why='Fictional.', state='suggested')]
            posts = []
            page.route('**/api/to-review', lambda route: state['reads'].append(route) if state['hold'] else (
                route.fulfill(status=503, json=dict(error='Fictional outage.')) if state['down'] else
                route.fulfill(json=dict(self.listed(state['rows']), suggestions=filters))))
            page.route('**/api/to-review/filter', lambda route: posts.append(route))
            page.locator('#to-review-tab').click()
            status, skip = page.locator('#to-review-status'), page.locator('[data-review-bulk="no"]')

            # While a partial save is being re-read, nothing else can be answered and focus stays put.
            for name in ('Alpha', 'Bravo'):
                card(name).locator('.review-check').check()
            skip.focus()
            page.keyboard.press('Enter')
            save = held('saves')
            state['hold'] = True
            save.fulfill(json=dict(ok=True, answered=1))
            read = held('reads')
            state['hold'] = False
            card('Cara').get_by_role('button', name='Skip').dispatch_event('click')
            read.fulfill(json=self.listed(state['rows']))
            expect(status).to_contain_text('1 of 2 answers saved')
            expect(skip).to_be_focused()
            self.assertEqual(state['saves'], [])

            # A selection survives the job leaving the list and coming back.
            rows = state['rows']
            state['rows'] = rows[1:]
            page.evaluate('() => { pcReviewRefresh() }')
            expect(card('Alpha')).to_have_count(0)
            state['rows'] = rows
            page.evaluate('() => { pcReviewRefresh() }')
            expect(card('Alpha').locator('.review-check')).to_be_checked()

            # A filter saved but not yet shown cannot be sent again.
            approve = page.get_by_role('button', name='Approve')
            approve.focus()
            page.keyboard.press('Enter')
            for _ in range(100):
                if posts:
                    break
                page.wait_for_timeout(50)
            state['hold'] = True
            posts.pop().fulfill(json=dict(ok=True))
            read = held('reads')
            state['hold'] = False
            page.keyboard.press('Enter')
            page.wait_for_timeout(300)
            self.assertEqual(posts, [])
            filters[0]['state'] = 'approved'
            read.fulfill(json=dict(self.listed(rows), suggestions=filters))
            expect(status).to_contain_text('Filter choice saved.')
            expect(status).to_be_focused()

            # A focused control hidden with its container is not left on the page body.
            summary = page.locator('#to-review-filtered summary')
            summary.focus()
            state['down'] = True
            page.evaluate('() => { pcReviewRefresh() }')
            expect(status).to_be_focused()
            state['down'] = False
            page.evaluate('() => { pcReviewRefresh() }')
            for name in ('Alpha', 'Bravo', 'Cara'):
                card(name).locator('.review-check').check()
            skip.click()
            save = held('saves')
            page.locator('[data-review-bulk="yes"]').focus()
            save.fulfill(json=dict(ok=True, answered=3))
            expect(card('Alpha').locator('.review-result')).to_be_focused()

            # Relocation and visa headings say what the row says, never more.
            rows[0].update(relocation_status='declined', relocation_reasons=[['REFUSAL', 'No moving help', 'description']],
                           visa_reasons=[['REFUSAL', 'We cannot sponsor', 'description']])
            rows[1].update(relocation_status='unknown')
            page.evaluate('() => { pcReviewRefresh() }')
            expect(card('Alpha')).to_contain_text('REFUSAL (description) · No moving help')
            expect(card('Alpha')).to_contain_text('REFUSAL (description) · We cannot sponsor')
            expect(card('Alpha')).to_contain_text('Relocation status: declined')
            expect(card('Alpha')).not_to_contain_text('support')
            expect(card('Bravo')).to_contain_text('Relocation status: unknown')
            browser.close()

    def test_review_counterexamples_from_review_of_58e922e_browser(self):
        # CHQ-109: a lost reply is read again, notes stay as sent, headings match the reasons shown.
        from playwright.sync_api import expect, sync_playwright

        with sync_playwright() as p:
            browser, page, state, held, card = self.review_queue(p, ('Alpha', 'Bravo'))
            filters = [dict(id='f1', kind='title_drop', value='intern', why='Fictional.', state='suggested')]
            posts = []
            page.route('**/api/to-review', lambda route: state['reads'].append(route) if state['hold'] else
                       route.fulfill(json=dict(self.listed(state['rows']), suggestions=filters)))
            page.route('**/api/to-review/filter', lambda route: posts.append(route))
            page.locator('#to-review-tab').click()
            status = page.locator('#to-review-status')

            # A newer note cannot be typed while the answer is out, so none can be dropped.
            note = card('Alpha').locator('[name="reason"]')
            note.fill('first note')
            card('Alpha').get_by_role('button', name='Skip').click()
            save = held('saves')
            self.assertEqual(save.request.post_data_json['reason'], 'first note')
            expect(note).to_have_attribute('readonly', '')
            save.fulfill(json=dict(ok=True, answered=1))
            expect(card('Alpha').locator('.review-result')).to_be_visible()

            # A filter whose reply is lost is not sent again until the list is read.
            approve = page.get_by_role('button', name='Approve')
            approve.focus()
            page.keyboard.press('Enter')
            for _ in range(100):
                if posts:
                    break
                page.wait_for_timeout(50)
            state['hold'] = True
            posts.pop().abort()
            read = held('reads')
            state['hold'] = False
            page.keyboard.press('Enter')
            page.wait_for_timeout(300)
            self.assertEqual(posts, [])
            filters[0]['state'] = 'approved'
            read.fulfill(json=dict(self.listed(state['rows'][1:]), suggestions=filters))
            expect(status).to_contain_text('Couldn’t confirm that change')
            expect(page.get_by_role('button', name='Undo approval')).to_be_visible()

            # Visa wording is listed as sent under a neutral heading, whatever else the row carries.
            state['rows'][1].update(visa_evidence='We sponsor visas',
                                    visa_reasons=[['RESTRICTION', 'Must already hold a permit', 'description']])
            page.evaluate('() => { pcReviewRefresh() }')
            expect(card('Bravo')).to_contain_text('Visa or work-permit wording from the posting')
            expect(card('Bravo')).to_contain_text('RESTRICTION (description) · Must already hold a permit')
            expect(card('Bravo')).not_to_contain_text('support')
            state['rows'][1]['visa_reasons'] = [['OFFER', 'We sponsor visas', 'description']]
            page.evaluate('() => { pcReviewRefresh() }')
            expect(card('Bravo')).to_contain_text('OFFER (description) · We sponsor visas')
            expect(card('Bravo')).not_to_contain_text('support')
            browser.close()

    def test_review_random_interleavings_never_let_a_stale_reply_change_the_view_browser(self):
        # CHQ-109: replay random orders, delays, losses and failures of reads, saves, retries and filter replies
        # against the real page; after every step no stale reply may change controls, notes, selection or focus.
        # Rules stated here from the user's side, not from the code: a bulk Skip carries no note; a typed note
        # is on screen with its job and company until a full reply confirms the request that carried it, whatever
        # else happens; after a lost or partial reply it says it is not confirmed, and stays so until a full reply
        # or an edit, whatever else is pressed; no Skip sends it until the user edits it or chooses to use it
        # again, and that choice is used up by one send; the list's heading never says the notes are unsaved,
        # since some may be saved already; and every control on screen has its own key.
        # The page reports which snapshot it drew (the agent status carries the snapshot id), so the model knows
        # what was really drawn instead of assuming it.
        import random
        from playwright.sync_api import sync_playwright

        names = ('Alpha', 'Bravo', 'Cara', 'Dune')  # Dune is an unfinished Add
        coverage = {}
        only = [int(n) for n in os.environ.get('CHQ_REVIEW_STRESS_ONLY', '').split(',') if n]
        # The extra seeds are there so the default run reaches every action (7 Try again, 13 and 14 Undo, 12 and 28 use a note again).
        seeds = only or sorted({*range(1, int(os.environ.get('CHQ_REVIEW_STRESS_SEEDS', '6')) + 1), 7, 12, 13, 14, 28, 43, 53})
        for seed in seeds:
            rng = random.Random(seed)
            server = dict(live=False, clock=0, committed={}, filter='suggested', restored=False, reads=[], saves=[],
                          snaps={}, reply_seen=set(), behind=None, floor=0, drawn=0, drawn_seen=0, violations=[],
                          source='card', unsure=set(), allowed=set())
            log = []

            def rows():
                made = [dict(identity=n, title='Analyst' if n in ('Alpha', 'Bravo') else n, company=n + ' Co', link='https://example.com/' + n,
                             place_text='Elsewhereland', posted_on='2026-01-05', found_by='Employer website',
                             repost_note='', source_link='', pending_yes=n == 'Dune')
                        for n in names if n not in server['committed']]
                if server['restored'] and 'Eve' not in server['committed']:
                    made.append(dict(made[0], identity='Eve', title='Eve', link='https://example.com/Eve',
                                     pending_yes=False) if made else dict(
                        identity='Eve', title='Eve', company='Example Company', link='https://example.com/Eve',
                        place_text='Elsewhereland', posted_on='2026-01-05', found_by='Employer website',
                        repost_note='', source_link='', pending_yes=False))
                return made

            def listing(route):
                server['clock'] += 1
                snap = f'snap{server["clock"]}'
                server['snaps'][snap] = server['clock']
                suggestions = [] if server['filter'] == 'rejected' else [
                    dict(id=1, kind='title_drop', value='intern', why='Fictional.', state=server['filter'])]
                dropped = [] if server['restored'] else [dict(
                    identity='Eve', title='Eve', company='Example Company', link='https://example.com/Eve',
                    reason='Out of reach.', fit_check='out_of_reach')]
                # Rows the search filtered out carry no identity; copies of one posting share their link.
                dropped = dropped + [dict(title='Twin', company='Example Company', link='https://example.com/Twin',
                                          reason=why) for why in ('Too senior.', 'Foreign.', 'Foreign.')]
                body = dict(jobs=rows(), remaining=0, sources=[], suggestions=suggestions, filtered_out=dropped,
                            agent_status=snap)
                if server['live']:
                    server['reads'].append((route, body, server['clock']))
                else:
                    route.fulfill(json=body)

            def post(route):
                server['clock'] += 1
                if server['saves'] or server['behind'] is not None:
                    server['violations'].append('a change was sent while another was out or the screen was behind')
                payload = route.request.post_data_json
                url = route.request.url
                source = server['source']
                # A Skip that carries a note loses its reply more often: that is the case the note rules are for.
                mode = rng.choice(('ok', 'lost', 'lost', 'lost', 'partial') if payload.get('reason') else ('ok', 'ok', 'lost', 'partial'))
                if url.endswith('/answer'):
                    ids = payload['identities']
                    if payload['choice'] == 'no' and 'Dune' in ids:
                        server['violations'].append('a Skip was sent that includes an unfinished Add')
                    if payload['choice'] == 'no' and source == 'card' and ids[0] in server['unsure'] - server['allowed']:
                        server['violations'].append('a Skip went out while its note was unconfirmed')
                    if payload['choice'] == 'no':
                        wanted = '' if source == 'bulk' else notes.get(ids[0], '').strip()
                        if payload['reason'] != wanted:
                            server['violations'].append(f'a {source} Skip carried the note {payload["reason"]!r}, not {wanted!r}')
                    # A partial reply means another tab had already answered one of them.
                    already = rng.choice(ids) if mode == 'partial' else None
                    # A lost reply may or may not have reached the database.
                    for i in ids if mode != 'lost' or rng.random() < 0.3 else ():
                        server['committed'].setdefault(i, server['clock'] - 0.5 if i == already else server['clock'])
                    item = ('answer', route, ids, len(ids), server['clock'], source, mode, payload['reason'])
                elif url.endswith('/filter'):
                    server['filter'] = dict(approve='approved', undo='suggested', reject='rejected')[payload['action']]
                    item = ('filter', route, [], 0, server['clock'], source, 'lost' if mode == 'lost' else 'ok', '')
                else:
                    server['restored'] = True
                    item = ('restore', route, [], 0, server['clock'], source, 'lost' if mode == 'lost' else 'ok', '')
                server['saves'].append(item)

            notes = {}

            self.serve_tls()
            with sync_playwright() as p:
                browser = p.webkit.launch()
                page = browser.new_page(ignore_https_errors=True)
                page.set_default_timeout(4000)
                errors = []
                page.on('pageerror', lambda error: errors.append(str(error)))
                page.route('**/api/to-review', listing)
                page.route('**/api/to-review/answer', post)
                page.route('**/api/to-review/filter', post)
                page.route('**/api/to-review/restore', post)
                self.browser_login(page)
                page.locator('#to-review-tab').click()
                page.locator('#to-review-jobs article').first.wait_for()
                page.evaluate('() => { document.querySelector("#to-review-filtered").open = true }')
                server['live'] = True
                picked, previous, shown_results = {}, set(), set()

                def view():
                    return page.evaluate('''() => ({cards: [...document.querySelectorAll('#to-review-jobs article[data-identity]')]
                        .map(a => ({id: a.dataset.identity, open: !!a.querySelector('form'),
                            note: a.querySelector('[name=reason]')?.value ?? null,
                            ro: a.querySelector('[name=reason]')?.readOnly ?? null,
                            picked: a.querySelector('.review-check')?.checked ?? null,
                            unsure: !!a.querySelector('[data-unsure]:not([hidden])'),
                            offer: [...a.querySelectorAll('[data-part="confirm"]')].some(b => b.getClientRects().length)})),
                        heading: document.querySelector('#to-review-notes strong')?.innerText ?? '',
                        retry: !!document.querySelector('[data-key="list|retry"]'),
                        shared: document.querySelectorAll('#to-review-bulk input, #to-review-bulk textarea').length,
                        entries: [...document.querySelectorAll('#v-to-review li')]
                            .filter(e => e.getClientRects().length).map(e => e.innerText),
                        status: document.querySelector('#to-review-status').textContent})''')

                def drawn_clock(state):
                    found = [server['snaps'][w] for w in state['status'].split() if w in server['snaps']]
                    return found[0] if found and 'load the review list' not in state['status'] else None

                # What the page drew before the run began is the starting point, not a stale draw.
                server['drawn'] = server['drawn_seen'] = drawn_clock(view()) or 0

                def settle():
                    page.wait_for_timeout(40)

                def hold_focus():
                    page.evaluate('() => { window.__hold(document.activeElement) }')

                # A filtered-out row is known by what it shows, and among look-alikes by its place.
                page.evaluate('''() => {
                    window.__row = element => {
                        const row = element && element.closest('#to-review-filtered-jobs article');
                        if (!row) return null;
                        const like = [...row.parentElement.children].filter(other => other.textContent === row.textContent);
                        return row.textContent + ' #' + like.indexOf(row);
                    };
                    window.__hold = element => {
                        window.__held = element;
                        window.__heldKey = element.dataset.key || '';
                        window.__heldRow = window.__row(element);
                    };
                }''')

                def check(step):
                    state = view()
                    shared = page.evaluate('''() => { const keys = [...document.querySelectorAll('#v-to-review [data-key]')]
                        .map(e => e.dataset.key); return keys.filter((key, at) => keys.indexOf(key) !== at) }''')
                    if shared:
                        server['violations'].append(f'controls share the key {shared[0]!r}')
                    every = [c['id'] for c in state['cards']]
                    if len(every) != len(set(every)):
                        server['violations'].append(f'a job is on screen twice: {every}')
                    open_now = {c['id'] for c in state['cards'] if c['open']}
                    present = {c['id'] for c in state['cards']}
                    for card in state['cards']:
                        if not card['open']:
                            continue
                        if card['id'] in server['reply_seen']:
                            server['violations'].append(f'{card["id"]} is actionable after its save reply arrived')
                        if card['note'] != notes.get(card['id'], ''):
                            server['violations'].append(f'note of {card["id"]} is {card["note"]!r}, typed {notes.get(card["id"], "")!r}')
                        if card['picked'] != picked.get(card['id'], False):
                            server['violations'].append(f'selection of {card["id"]} changed')
                    if state['shared']:
                        server['violations'].append('there is a shared note for a bulk discard')
                    on_card = {c['id'] for c in state['cards'] if c['open']}
                    for who, text in notes.items():
                        if who in on_card or not text:
                            continue
                        title, company = 'Analyst' if who in ('Alpha', 'Bravo') else who, ('Example Company' if who == 'Eve' else who + ' Co')
                        line = [e for e in state['entries'] if f'“{text}”' in e and company in e and title in e]
                        if not line:
                            server['violations'].append(f'the note of {who} is nowhere on screen with its job and company')
                        elif ('not confirmed' in line[0].lower()) != (who in server['unsure']):
                            server['violations'].append(f'the note of {who} is wrongly described: {line[0]!r}')
                    for card in state['cards']:
                        if card['open'] and card['unsure'] != (card['id'] in server['unsure']):
                            server['violations'].append(f'the note of {card["id"]} is marked unconfirmed: {card["unsure"]}, expected otherwise')
                        if card['open'] and card['offer'] != (card['id'] in server['unsure'] - server['allowed']):
                            server['violations'].append(f'"use this note again" is offered for {card["id"]}: {card["offer"]}, expected otherwise')
                    if 'not saved' in state['heading'].lower():
                        server['violations'].append(f'the notes list is headed {state["heading"]!r}, though some may be saved')
                    for gone in shown_results - present:
                        server['violations'].append(f'the confirmed result of {gone} left the screen')
                    shown_results.clear()
                    shown_results.update(c['id'] for c in state['cards'] if not c['open'])
                    if not state['retry']:
                        for gone in previous - present:
                            if gone not in server['committed'] and gone != 'Eve':
                                server['violations'].append(f'{gone} left the screen though nothing answered it')
                    previous.clear()
                    previous.update(open_now)
                    clock = drawn_clock(state)
                    if clock is not None:
                        if clock < server['drawn']:
                            server['violations'].append(f'an older snapshot ({clock}) was drawn after a newer one ({server["drawn"]})')
                        if clock != server['drawn_seen'] and any(r[2] > clock for r in server['reads']):
                            server['violations'].append(f'snapshot {clock} was drawn while a newer read was still out')
                        if clock != server['drawn_seen'] and clock < server['floor']:
                            server['violations'].append(f'a snapshot from before a delivered save reply was drawn ({clock} < {server["floor"]})')
                        if server['behind'] is not None and clock > server['behind']:
                            server['behind'] = None
                        server['drawn'] = max(server['drawn'], clock)
                        server['drawn_seen'] = clock
                    focus = page.evaluate('''() => { const h = window.__held, key = window.__heldKey || '',
                        s = document.querySelector('#v-to-review'), a = document.activeElement;
                        const alive = !h || (h.isConnected && !h.disabled && !h.closest('[hidden]'));
                        const owner = key.slice(0, key.lastIndexOf('|'));
                        const inside = s.contains(a) && a !== s;
                        const successor = a.id === 'to-review-status' || (a.dataset.key || '') === key ||
                            (a.dataset.key || '') === owner + '|result' || (!key && (a.dataset.key || '').endsWith('|result'));
                        const row = window.__heldRow;
                        const result = {alive, same: !h || a === h, inside, successor,
                            row: alive || !row || a.id === 'to-review-status' || window.__row(a) === row};
                        if (!alive) window.__hold(a);
                        return result }''')
                    if not focus['row']:
                        server['violations'].append('focus went to another filtered-out row')
                    if focus['alive'] and not focus['same']:
                        server['violations'].append('focus moved off a control that is still there')
                    if not focus['alive'] and not (focus['inside'] and focus['successor']):
                        server['violations'].append('focus did not go to the status or that card\'s result')
                    if errors:
                        server['violations'].append('page error: ' + errors[-1])
                    if server['violations']:
                        self.fail(f'seed {seed} after {step!r}: {server["violations"][0]}\nsteps: {log}')

                def release_read():
                    route, body, clock = server['reads'].pop(rng.randrange(len(server['reads'])))
                    if rng.random() < 0.25:
                        route.fulfill(status=503, json=dict(error='Fictional outage.'))
                        return 'read fails'
                    route.fulfill(json=body)
                    return 'read ok'

                def release_save(force=None):
                    kind, route, ids, count, clock, source, mode, carried = server['saves'].pop(0)
                    mode = force or mode
                    if mode == 'lost':
                        route.abort()
                        server['behind'] = clock
                    elif kind != 'answer':
                        route.fulfill(json=dict(ok=True))
                        server['behind'] = clock
                    else:
                        answered = len(ids) - (1 if mode == 'partial' else 0)
                        route.fulfill(json=dict(ok=True, answered=answered))
                        if mode == 'partial':
                            server['behind'] = clock
                        else:
                            server['reply_seen'].update(ids)
                            server['behind'] = None
                            server['floor'] = max(server['floor'], clock)
                            for i in ids:
                                picked.pop(i, None)
                    # A note is used up only by a full reply to the request that carried it; anything less leaves it,
                    # unconfirmed.
                    if carried:
                        server['allowed'].discard(ids[0])
                        if mode != 'ok':
                            server['unsure'].add(ids[0])
                        else:
                            server['unsure'].discard(ids[0])
                            notes.pop(ids[0], None)
                    return f'{kind} {mode}'

                def one(css):
                    return page.locator(css + ':visible')

                for _ in range(40):
                    state = view()
                    cards = [c for c in state['cards'] if c['open']]
                    options = ['refresh', 'refresh', 'focus', 'type', 'pick']
                    if page.locator('#to-review-filtered-jobs a:visible').count():
                        options.append('filtered')
                    if cards:
                        options += ['skip', 'skip', 'add']
                    if one('[data-review-bulk="no"]').count():
                        options += ['bulk', 'bulkadd']
                    if state['retry']:
                        options += ['retry'] * 4  # the failure screen offers little else
                    for part in ('approve', 'reject', 'undo', 'restore'):
                        if one(f'[data-part="{part}"]').count():
                            options.append(part)
                    if page.locator('#v-to-review [data-part="confirm"]:visible').count() or server['unsure']:
                        options += ['confirm'] * 4
                    options += ['read'] * 3 if server['reads'] else []
                    options += ['save'] * 3 if server['saves'] else []
                    # Lean towards sending notes: that is where a lost or partial reply matters.
                    noted = [c for c in cards if c['note']]
                    if cards:
                        options += ['pick', 'type']
                    if noted:
                        options += ['skip'] * 8
                    if any(c['picked'] and c['note'] for c in cards) and one('[data-review-bulk="no"]').count():
                        options += ['bulk', 'bulkadd']
                    step = rng.choice(options)
                    target = rng.choice(noted if noted and step == 'skip' else cards)['id'] if cards else None
                    card = f'#to-review-jobs article[data-identity="{target}"]'
                    if step == 'refresh':
                        page.evaluate('() => { pcReviewRefresh() }')
                    elif step == 'retry':
                        page.locator('[data-key="list|retry"]').click()
                        hold_focus()
                    elif step in ('approve', 'reject', 'undo', 'restore'):
                        one(f'[data-part="{step}"]').first.dispatch_event('click')
                    elif step == 'focus':
                        choice = rng.choice(('note', 'check', 'no', 'bulk', 'status'))
                        if choice == 'status' or not target and choice in ('note', 'check', 'no'):
                            page.evaluate('() => { const s = document.querySelector("#to-review-status"); s.tabIndex = -1; s.focus() }')
                        elif choice == 'bulk':
                            if one('[data-review-bulk="no"]').count():
                                one('[data-review-bulk="no"]').focus()
                        else:
                            page.locator(card).locator({'note': '[name="reason"]', 'check': '.review-check',
                                                        'no': '[data-part="no"]'}[choice]).focus()
                        hold_focus()
                    elif step == 'confirm':
                        # The page ignores a click while a save is out; let the screen catch up first so that the click counts.
                        if page.locator('#v-to-review [data-part="confirm"][aria-disabled="true"]:visible').count() and server['reads']:
                            route, body, clock = server['reads'].pop(max(range(len(server['reads'])), key=lambda at: server['reads'][at][2]))
                            route.fulfill(json=body)
                            settle()
                        found = page.locator('#v-to-review [data-part="confirm"]:visible')
                        if not found.count():
                            step = 'no use-again button left'  # catching up redrew the screen
                        else:
                            button = found.nth(rng.randrange(found.count()))
                            box, busy = button.evaluate('''b => [b.closest('article')?.dataset.identity || '',
                                b.getAttribute('aria-disabled') === 'true']''')
                            button.dispatch_event('click')
                            if not busy and box in server['unsure']:
                                server['allowed'].add(box)
                            if busy:
                                step = 'use-again click ignored'
                    elif step == 'filtered':
                        links = page.locator('#to-review-filtered-jobs a:visible')
                        links.nth(rng.randrange(links.count())).focus()
                        hold_focus()
                    elif step == 'type' and target:
                        page.locator(card).locator('[name="reason"]').focus()
                        char = rng.choice('xyz')
                        page.keyboard.type(char)
                        if not state['cards'][[c['id'] for c in state['cards']].index(target)]['ro']:
                            notes[target] = notes.get(target, '') + char
                            server['unsure'].discard(target)
                            server['allowed'].discard(target)
                        hold_focus()
                    elif step == 'pick' and target:
                        page.locator(card).locator('.review-check').dispatch_event('click')
                        picked[target] = not picked.get(target, False)
                    elif step == 'skip' and target:
                        server['source'] = 'card'
                        page.locator(card).locator('[data-part="no"]').dispatch_event('click')
                    elif step == 'add' and target:
                        server['source'] = 'card'
                        page.locator(card).locator('[data-part="yes"]').dispatch_event('click')
                    elif step == 'bulk':
                        server['source'] = 'bulk'
                        page.locator('[data-review-bulk="no"]').dispatch_event('click')
                    elif step == 'bulkadd':
                        server['source'] = 'bulk'
                        page.locator('[data-review-bulk="yes"]').dispatch_event('click')
                    elif step == 'read' and server['reads']:
                        step = release_read()
                    elif step == 'save' and server['saves']:
                        step = release_save()
                    log.append(step)
                    coverage[step.split(' (')[0]] = coverage.get(step.split(' (')[0], 0) + 1
                    settle()
                    print('STEP', step, view()['status'][:90], dict(floor=server['floor'], behind=server['behind'], drawn=server['drawn']), [(i[0], i[4]) for i in server['saves']], [r[2] for r in server['reads']]) if os.environ.get('CHQ_REVIEW_STRESS_TRACE') else None
                    check(step)
                # Drain everything with good replies; the screen must end up matching the server as it is,
                # with no forced refresh to hide a wrong one.
                for _ in range(120):
                    state = view()
                    if server['saves']:
                        release_save('ok' if server['saves'][0][0] != 'answer' else 'lost')
                    elif server['reads']:
                        route, body, clock = server['reads'].pop(0)
                        route.fulfill(json=body)
                    elif state['retry']:
                        page.locator('[data-key="list|retry"]').click()
                        hold_focus()  # the click is the user's own focus move
                    else:
                        page.wait_for_timeout(100)
                        if not (server['reads'] or server['saves']):
                            break
                    settle()
                    check('drain')
                state = view()
                self.assertFalse(state['retry'], f'seed {seed} ended on the failure screen; steps: {log}')
                open_now = sorted(c['id'] for c in state['cards'] if c['open'])
                self.assertEqual(open_now, sorted(n for n in names if n not in server['committed']) +
                                 (['Eve'] if server['restored'] and 'Eve' not in server['committed'] else []),
                                 f'seed {seed} ended with a screen that does not match the server; steps: {log}')
                buttons = page.evaluate('''() => [...document.querySelectorAll('[data-part=approve],[data-part=reject],[data-part=undo],[data-part=restore]')]
                    .map(b => b.dataset.part)''')
                expected = {'suggested': ['approve', 'reject'], 'approved': ['undo'], 'rejected': []}[server['filter']]
                self.assertEqual(sorted(b for b in buttons if b != 'restore'), sorted(expected),
                                 f'seed {seed}: filter buttons do not match the server; steps: {log}')
                self.assertEqual('restore' in buttons, not server['restored'], f'seed {seed}: restore button; steps: {log}')
                browser.close()
        # A run that never exercised an action proves nothing about it.
        required = {'skip', 'add', 'bulk', 'approve', 'restore', 'retry', 'refresh', 'type', 'pick',
                    'read ok', 'read fails', 'answer ok', 'answer lost', 'answer partial', 'filter ok', 'restore ok',
                    'bulkadd', 'reject', 'undo', 'filtered', 'confirm'}
        self.assertEqual(required - set(coverage), set(), f'actions never run: {coverage}')

    def test_review_screen_shows_exactly_what_each_row_field_says_browser(self):
        # CHQ-109: render contract. For every field of the handoff contract the card shows what the row says,
        # labelled only by the engine's own labels, and nothing the row does not say.
        from playwright.sync_api import expect, sync_playwright

        visa, moving = 'Visa or work-permit wording from the posting', 'Relocation wording from the posting'
        # What only a row field may bring onto the card; each must be absent from a card whose row lacks the field.
        labels = (visa, moving, 'Relocation status:', 'Open evidence link', 'Fit check', 'Search agent',
                  'date not confirmed', 'Sponsor-token', 'Repost-token', 'Foreign review', 'Home review')
        each = {
            'sponsorship_note': (dict(sponsorship_note='Sponsor-token note'), ['Sponsor-token note']),
            'visa_reasons': (dict(visa_reasons=[['kind-v', 'Visa-excerpt', 'field-v'], ['kind-w', 'Visa-two', 'field-w']]),
                             ['kind-v (field-v) · Visa-excerpt', 'kind-w (field-w) · Visa-two',
                              visa]),
            'visa_evidence': (dict(visa_evidence='Evidence-only visa words'),
                              ['Evidence-only visa words', visa]),
            'no_kind': (dict(visa_reasons=[['', 'No-kind excerpt', 'field-x']]), ['No-kind excerpt', visa]),
            'relocation_reasons': (dict(relocation_reasons=[['kind-r', 'Reloc-excerpt', 'field-r']]),
                                   ['kind-r (field-r) · Reloc-excerpt', moving]),
            'relocation_status': (dict(relocation_status='status-token'), ['Relocation status: status-token']),
            'queue': (dict(queue='foreign'), ['Foreign review']),
            'evidence_url': (dict(evidence_url='https://example.com/evidence-token'), ['Open evidence link']),
            'eligibility': (dict(eligibility=dict(outcome='needs_review', reason='Reason-token', evidence='Quote-token')),
                            ['Eligibility needs review', 'Reason-token', 'Quote-token']),
            'date': (dict(date_confirmed=False, date_note='Date-token note'), ['Date-token note', 'date not confirmed']),
            'fit': (dict(fit_check='fit', fit_reason='Fit-token'), ['Fit check', 'Fit-token']),
            'agent': (dict(agent_reason='Agent-token'), ['Search agent', 'Agent-token']),
            'repost': (dict(repost_note='Repost-token'), ['Repost-token']),
            'place_evidence': (dict(place_evidence=[['kind', 'Place-evidence-token', 'field']]), []),
        }
        # Wording that would be the queue's own judgment; a row can only bring it in through its own strings.
        judging = ('support', 'declin', 'offered', 'restrict', 'ineligible', 'refus', 'sponsor')
        names = ['Bare'] + list(each)
        with sync_playwright() as p:
            browser, page, state, held, card = self.review_queue(p, names)
            for row in state['rows']:
                row['identity'] = 'id-' + row['identity']
                if row['title'] in each:
                    row.update(each[row['title']][0])
            page.locator('#to-review-tab').click()
            page.locator('#to-review-jobs article').first.wait_for()
            bare = card('id-Bare').inner_text().lower()
            for word in ('wording from the posting', 'relocation', 'sponsor', 'home review', 'foreign review',
                         'supporting source', 'fit check', 'search agent', 'date not confirmed', 'repost'):
                self.assertNotIn(word, bare, f'a bare row shows {word!r}')
            for word in judging:
                self.assertNotIn(word, bare, f'a bare row shows the judging word {word!r}')
            for name, (update, shown) in each.items():
                box = card('id-' + name)
                text = box.inner_text()
                for part in shown:
                    self.assertIn(part, text, f'{name}: {part!r} is not shown')
                own = ' '.join(str(v) for v in update.values()).lower()
                for label in labels:
                    if not any(label in part for part in shown) and label.lower() not in own:
                        self.assertNotIn(label.lower(), text.lower(), f'{name} shows another field\'s {label!r}')
                for word in judging:
                    if word in text.lower():
                        self.assertIn(word, own, f'{name}: the queue added the word {word!r}')
                self.assertNotIn('Place-evidence-token', text)
                self.assertNotIn('id-' + name, text)
            expect(card('id-evidence_url').get_by_role('link', name='Open evidence link')).to_have_attribute(
                'href', 'https://example.com/evidence-token')
            expect(card('id-Bare').get_by_role('link', name='Open posting')).to_have_attribute(
                'href', 'https://example.com/Bare')
            # The kind label is the engine's: a row with no kind shows no label at all.
            self.assertNotIn('()', card('id-no_kind').inner_text())
            self.assertNotIn('field-x', card('id-no_kind').inner_text())
            browser.close()

    def test_review_counterexamples_from_review_of_2c7294f_browser(self):
        # CHQ-109: a batch note is used once, a read cannot draw over a save that is out, evidence-only visa text is neutral.
        from playwright.sync_api import expect, sync_playwright

        with sync_playwright() as p:
            browser, page, state, held, card = self.review_queue(p, ('Alpha', 'Bravo'))
            page.locator('#to-review-tab').click()
            expect(card('Bravo')).to_be_visible()
            bulk = page.locator('[data-review-bulk="no"]')

            # A card's own note is not sent by a bulk Skip, of that job or of another.
            card('Alpha').locator('[name="reason"]').fill('only about Alpha')
            card('Alpha').locator('.review-check').check()
            bulk.click()
            save = held('saves')
            self.assertEqual(save.request.post_data_json['reason'], '')
            save.fulfill(json=dict(ok=True, answered=1))
            expect(card('Alpha').locator('.review-result')).to_be_visible()
            card('Bravo').locator('.review-check').check()
            bulk.click()
            save = held('saves')
            self.assertEqual(save.request.post_data_json['reason'], '')

            # A list read that sees the committed answer first cannot remove the card the reply is about to confirm.
            state['hold'] = True
            page.evaluate('() => { pcReviewRefresh() }')
            read = held('reads')
            state['hold'] = False
            state['rows'] = state['rows'][2:]
            read.fulfill(json=self.listed(state['rows']))
            page.wait_for_timeout(200)
            save.fulfill(json=dict(ok=True, answered=1))
            expect(card('Bravo').locator('.chip')).to_have_text('Skipped')
            expect(card('Bravo').locator('.review-result')).to_be_visible()
            expect(page.locator('#to-review-status')).to_contain_text('1 answer saved.')

            # Visa evidence with no reasons is shown as sent, without a kind.
            state['rows'] = [dict(identity='Cara', title='Cara', company='Example Company', link='https://example.com/Cara',
                                  place_text='Elsewhereland', posted_on='2026-01-05', found_by='Employer website',
                                  repost_note='', source_link='', pending_yes=False,
                                  visa_evidence='Must already hold a work permit')]
            page.evaluate('() => { pcReviewRefresh() }')
            expect(card('Cara')).to_contain_text('Visa or work-permit wording from the posting')
            expect(card('Cara')).to_contain_text('Must already hold a work permit')
            expect(card('Cara')).not_to_contain_text('support')
            browser.close()

    def test_review_counterexamples_from_review_of_36b6e30_browser(self):
        # CHQ-109: a bulk Skip sends no note; a full answer never drops an overlapping refresh.
        from playwright.sync_api import expect, sync_playwright

        with sync_playwright() as p:
            browser, page, state, held, card = self.review_queue(p, ('Alpha', 'Bravo', 'Cara'))
            page.locator('#to-review-tab').click()
            expect(card('Cara')).to_be_visible()

            # A partly answered bulk Skip sends no card's note and loses none.
            for name in ('Bravo', 'Cara'):
                card(name).locator('[name="reason"]').fill('words for ' + name)
                card(name).locator('.review-check').check()
            page.locator('[data-review-bulk="no"]').click()
            save = held('saves')
            self.assertEqual(save.request.post_data_json['reason'], '')
            state['rows'] = [r for r in state['rows'] if r['identity'] == 'Cara']  # Alpha and Bravo are gone
            save.fulfill(json=dict(ok=True, answered=1))
            expect(page.locator('#to-review-status')).to_contain_text('1 of 2 answers saved')
            expect(page.locator('#to-review-notes')).to_contain_text('words for Bravo')
            expect(card('Cara').locator('[name="reason"]')).to_have_value('words for Cara')

            # A reopen that overlaps a confirmed answer still gets its list: the new job appears, the result stays.
            state['rows'] = [dict(r) for r in state['rows']] + [dict(
                identity='Dora', title='Dora', company='Example Company', link='https://example.com/Dora',
                place_text='Elsewhereland', posted_on='2026-01-05', found_by='Employer website',
                repost_note='', source_link='', pending_yes=False)]
            card('Cara').get_by_role('button', name='Skip').click()
            save = held('saves')
            state['hold'] = True
            page.evaluate('() => { pcReviewReenter() }')
            read = held('reads')
            state['hold'] = False
            state['rows'] = [r for r in state['rows'] if r['identity'] != 'Cara']
            read.fulfill(json=self.listed(state['rows']))
            page.wait_for_timeout(150)
            save.fulfill(json=dict(ok=True, answered=1))
            expect(card('Dora').get_by_role('button', name='Skip')).to_be_visible()
            expect(card('Cara').locator('.review-result')).to_be_visible()
            browser.close()

    def test_review_counterexample_from_review_of_6cb880a_browser(self):
        # CHQ-109: a failed replacement read must not remove a confirmed result; Try again sits above it.
        from playwright.sync_api import expect, sync_playwright

        with sync_playwright() as p:
            browser, page, state, held, card = self.review_queue(p, ('Alpha', 'Bravo'))
            page.locator('#to-review-tab').click()
            expect(card('Bravo')).to_be_visible()
            card('Alpha').get_by_role('button', name='Skip').click()
            save = held('saves')
            state['hold'] = True
            page.evaluate('() => { pcReviewRefresh() }')
            held('reads')  # never answered: the next read decides
            state['hold'] = False
            state['down'] = True
            state['rows'] = state['rows'][1:]
            save.fulfill(json=dict(ok=True, answered=1))
            expect(card('Alpha').locator('.review-result')).to_be_visible()
            page.evaluate('() => { pcReviewRefresh() }')
            expect(page.get_by_role('button', name='Try again')).to_be_visible()
            expect(card('Alpha').locator('.chip')).to_have_text('Skipped')
            expect(card('Alpha').locator('.review-result')).to_be_visible()
            state['down'] = False
            page.get_by_role('button', name='Try again').click()
            expect(card('Bravo')).to_be_visible()
            expect(card('Alpha').locator('.chip')).to_have_text('Skipped')
            browser.close()

    def test_review_counterexamples_from_review_of_06f54fa_browser(self):
        # CHQ-109: only a note the request carried is used up; look-alike filtered-out rows keep their own focus.
        from playwright.sync_api import expect, sync_playwright

        with sync_playwright() as p:
            browser, page, state, held, card = self.review_queue(p, ('Alpha', 'Bravo'))
            page.locator('#to-review-tab').click()
            expect(card('Bravo')).to_be_visible()
            draft = card('Alpha').locator('[name="reason"]')
            everyone = [dict(r) for r in state['rows']]

            # Add carries no note, so the card's draft is kept.
            draft.fill('card note')
            card('Alpha').locator('.review-check').check()
            page.locator('[data-review-bulk="yes"]').click()
            save = held('saves')
            self.assertEqual(save.request.post_data_json['reason'], '')
            save.fulfill(json=dict(ok=True, answered=1))
            expect(card('Alpha').locator('.review-result')).to_be_visible()
            # A later list that carries the job opens it again, with what was typed.
            state['rows'] = [dict(r) for r in everyone]
            page.evaluate('() => { pcReviewRefresh() }')
            expect(draft).to_have_value('card note')

            # A card Skip carries its own draft, which is then used up.
            card('Alpha').get_by_role('button', name='Skip').click()
            held('saves').fulfill(json=dict(ok=True, answered=1))
            expect(card('Alpha').locator('.review-result')).to_be_visible()
            page.evaluate('() => { pcReviewRefresh() }')
            expect(draft).to_have_value('')

            # Two filtered-out copies of one posting: a redraw keeps the user on the copy they were on.
            twins = [dict(title='Twin', company='Example Company', link='https://example.com/Twin', reason=why)
                     for why in ('Too senior.', 'Foreign.')]
            page.route('**/api/to-review', lambda route: route.fulfill(
                json=dict(self.listed(state['rows']), filtered_out=twins)))
            page.evaluate('() => { pcReviewRefresh() }')
            expect(page.locator('#to-review-filtered summary')).to_have_text('Filtered out (2)')
            page.locator('#to-review-filtered summary').click()
            links = page.locator('#to-review-filtered-jobs article a')
            links.nth(1).focus()
            page.evaluate('() => pcReviewRefresh()')
            expect(links.nth(1)).to_be_focused()
            browser.close()

    def test_review_counterexample_from_review_of_53d88b9_browser(self):
        # CHQ-109: a note whose save was not confirmed stays, and is never sent again unasked.
        from playwright.sync_api import expect, sync_playwright

        with sync_playwright() as p:
            browser, page, state, held, card = self.review_queue(p, ('Alpha', 'Bravo'))
            page.locator('#to-review-tab').click()
            expect(card('Bravo')).to_be_visible()
            own = card('Alpha').locator('[name="reason"]')
            status = page.locator('#to-review-status')

            own.fill('card words')
            card('Alpha').get_by_role('button', name='Skip').click()
            held('saves').abort()
            expect(card('Alpha').locator('[data-unsure]')).to_be_visible()
            expect(own).to_have_value('card words')
            card('Alpha').get_by_role('button', name='Skip').click()
            expect(status).to_contain_text('isn’t confirmed')
            page.wait_for_timeout(200)
            self.assertEqual(state['saves'], [])

            # Choosing to use it again, or editing it, sends it.
            card('Alpha').get_by_role('button', name='Use this note again').focus()
            page.keyboard.press('Enter')
            expect(card('Alpha').locator('[data-unsure]')).to_be_visible()  # still unconfirmed, now allowed
            expect(card('Alpha').get_by_role('button', name='Use this note again')).to_be_hidden()
            expect(own).to_be_focused()
            card('Alpha').get_by_role('button', name='Skip').click()
            save = held('saves')
            self.assertEqual(save.request.post_data_json['reason'], 'card words')
            save.abort()
            expect(card('Alpha').locator('[data-unsure]')).to_be_visible()
            own.fill('new words')
            expect(card('Alpha').locator('[data-unsure]')).to_be_hidden()
            card('Alpha').get_by_role('button', name='Skip').click()
            save = held('saves')
            self.assertEqual(save.request.post_data_json['reason'], 'new words')
            state['rows'] = state['rows'][1:]
            save.fulfill(json=dict(ok=True, answered=1))
            expect(card('Alpha').locator('.review-result')).to_be_visible()
            expect(page.locator('#to-review-notes')).to_be_hidden()
            browser.close()

    def test_review_counterexamples_from_review_of_38cf118_browser(self):
        # CHQ-109: an unsaved or unconfirmed card note stays on screen, named by job and company.
        from playwright.sync_api import expect, sync_playwright

        with sync_playwright() as p:
            browser, page, state, held, card = self.review_queue(p, ('Alpha', 'Bravo', 'Cara'))
            state['rows'][0].update(title='Data Analyst', company='Acme')
            state['rows'][1].update(title='Data Analyst', company='Globex')
            page.locator('#to-review-tab').click()
            expect(card('Cara')).to_be_visible()
            notes, items = page.locator('#to-review-notes'), page.locator('#to-review-notes li')
            expect(notes).to_be_hidden()

            # A lost reply, then a list that will not load: the words are still there, with job and company.
            card('Alpha').locator('[name="reason"]').fill('about Acme')
            card('Cara').locator('[name="reason"]').fill('about Cara')
            state['down'] = True
            card('Alpha').get_by_role('button', name='Skip').click()
            held('saves').abort()
            expect(page.get_by_role('button', name='Try again')).to_be_visible()
            expect(items.filter(has_text='about Acme')).to_contain_text('Data Analyst at Acme')
            expect(items.filter(has_text='about Acme')).to_contain_text('Not confirmed')
            expect(items.filter(has_text='about Cara')).to_contain_text('Not saved')

            # Alpha's Skip was taken after all; Globex's job of the same title cannot be mistaken for it.
            state['down'] = False
            state['rows'] = state['rows'][1:]
            page.get_by_role('button', name='Try again').click()
            expect(card('Bravo')).to_be_visible()
            expect(items).to_have_count(1)
            expect(items).to_contain_text('Data Analyst at Acme')
            expect(items).not_to_contain_text('Globex')

            # Add and a bulk Skip send no note, and the unsent words stay in sight.
            card('Cara').get_by_role('button', name='Add to tracker').click()
            save = held('saves')
            self.assertEqual(save.request.post_data_json['reason'], '')
            save.fulfill(json=dict(ok=True, answered=1))
            expect(card('Cara').locator('.review-result')).to_be_visible()
            expect(items.filter(has_text='about Cara')).to_contain_text('Cara at Example Company')
            card('Bravo').locator('[name="reason"]').fill('about Globex')
            card('Bravo').locator('.review-check').check()
            page.locator('[data-review-bulk="no"]').click()
            save = held('saves')
            self.assertEqual(save.request.post_data_json['reason'], '')
            state['rows'] = []
            save.fulfill(json=dict(ok=True, answered=1))
            expect(card('Bravo').locator('.review-result')).to_be_visible()
            expect(items.filter(has_text='about Globex')).to_contain_text('Data Analyst at Globex')
            expect(items).to_have_count(3)
            page.evaluate('() => { pcReviewReenter() }')
            expect(card('Bravo')).to_have_count(0)
            expect(items).to_have_count(3)
            browser.close()

    def test_review_counterexamples_from_review_of_edbd65e_browser(self):
        # CHQ-109: using a note again does not make it look saved or unsaved; the list heading claims neither.
        from playwright.sync_api import expect, sync_playwright

        with sync_playwright() as p:
            browser, page, state, held, card = self.review_queue(p, ('Alpha', 'Bravo'))
            page.locator('#to-review-tab').click()
            expect(card('Bravo')).to_be_visible()
            notes, items = page.locator('#to-review-notes'), page.locator('#to-review-notes li')

            # A Skip that committed with its reply lost: the entry may be saved, so the heading does not say it is not.
            card('Alpha').locator('[name="reason"]').fill('about Alpha')
            card('Alpha').get_by_role('button', name='Skip').click()
            state['rows'] = state['rows'][1:]
            held('saves').abort()
            expect(notes).to_be_visible()
            expect(notes.locator('strong')).to_have_text('Notes you typed')
            expect(items).to_contain_text('Not confirmed, it may already be saved')

            # Using a note again changes what may be sent, not what is known about the earlier save.
            card('Bravo').locator('[name="reason"]').fill('about Bravo')
            card('Bravo').get_by_role('button', name='Skip').click()
            held('saves').abort()
            card('Bravo').get_by_role('button', name='Use this note again').click()
            state['down'] = True
            page.evaluate('() => { pcReviewRefresh() }')
            expect(page.get_by_role('button', name='Try again')).to_be_visible()
            expect(items.filter(has_text='about Bravo')).to_contain_text('Not confirmed')
            state['down'] = False
            page.get_by_role('button', name='Try again').click()
            expect(card('Bravo')).to_be_visible()
            expect(card('Bravo').locator('[data-unsure]')).to_be_visible()
            expect(card('Bravo').get_by_role('button', name='Use this note again')).to_be_hidden()
            card('Bravo').get_by_role('button', name='Skip').click()
            save = held('saves')
            self.assertEqual(save.request.post_data_json['reason'], 'about Bravo')
            save.abort()
            # The permission was used up by that send.
            expect(card('Bravo').get_by_role('button', name='Use this note again')).to_be_visible()
            browser.close()

    def test_posting_review_uses_evidence_titles_and_legacy_source_labels_browser(self):
        from playwright.sync_api import expect, sync_playwright

        self.serve_tls()
        with sync_playwright() as p:
            browser = p.webkit.launch()
            page = browser.new_page(ignore_https_errors=True)
            self.browser_login(page)
            page.locator('.seg [data-v="review"]').click()
            page.evaluate("""() => {
                EVIDENCE_TITLES = {'E-701': 'Example SQL reporting'};
                renderResult({_id: 'fixture', company: 'Example Company', fit: {
                    location_ok: 'See E-701', cv_edits: ['Used E-701'],
                    sources: ['L:Example Company']
                }});
            }""")
            result = page.locator('#result')
            expect(result).not_to_contain_text('E-701')
            expect(result).to_contain_text('Location: See Example SQL reporting')
            result.get_by_text('What was tailored in the CV', exact=True).click()
            expect(result.get_by_text('Used Example SQL reporting', exact=True)).to_be_visible()
            expect(result.get_by_text('Evidence used:', exact=False)).to_contain_text('Example Company (legacy CV)')
            browser.close()

    def test_score_requirements_cards_sort_and_star_browser(self):
        from playwright.sync_api import expect, sync_playwright

        evidence = self.state / 'evidence'
        evidence.mkdir()
        (evidence / 'E-701-example.md').write_text(
            '# E-701 — Example SQL reporting\n\n- level: verified\n', encoding='utf-8')
        self.enterContext(mock.patch.object(hq.hq_settings, 'data_root', return_value=self.state))
        self.login()
        for role in ('Example Newer', 'Example Older', 'Example Pending'):
            status, _, body = self.request('POST', '/api/add', {
                'sheet': 'Fictional jobs', 'Company': 'Example Company', 'Role': role,
                'version': self.data()['version'], 'requestId': str(uuid.uuid4()),
            })
            self.assertEqual(status, 200, body)
        with closing(sqlite3.connect(self.app.tracker_db_path)) as db, db:
            for role, posted in (('Example Engineer', '2026-01-05'), ('Example Newer', '2026-01-03'),
                                 ('Example Older', '2026-01-02'), ('Example Pending', '2026-01-04')):
                db.execute('UPDATE jobs SET posted_on=? WHERE role=?', (posted, role))
            requirements = [
                dict(text='Write SQL reports', state='supported', evidence=['E-701'], years_asked=5, years_have=6.5),
                dict(text='Operate a reporting tool', state='adjacent', evidence=['E-701']),
                dict(text='Configure a training sandbox', state='gap', evidence=[]),
                dict(text='Verify the E-702 requirement', state='unknown', evidence=[]),
            ]
            db.execute("""INSERT INTO judgements(job_id, current, fit, score, why, requirements)
                          SELECT id, 1, 'Only with a reason',
                          CASE WHEN role='Example Engineer' THEN 3.7 ELSE 3.8 END, ?, ?
                          FROM jobs WHERE role!='Example Pending'""",
                       (json.dumps([
                            dict(text='Reporting experience', quote='Write SQL reports.', evidence=['E-701']),
                            dict(text='Reporting tools', quote='Operate a reporting tool.', evidence=['E-701']),
                        ]), json.dumps(requirements)))
        self.serve_tls()
        with sync_playwright() as p:
            browser = p.webkit.launch()
            for width in (1366, 375):
                context = browser.new_context(viewport={'width': width, 'height': 900}, ignore_https_errors=True,
                                              has_touch=width == 375)
                page = context.new_page()
                page.goto(self.app.origin + '/login')
                page.locator('#password').fill(self.password)
                page.get_by_role('button', name='Sign in').click()
                expect(page.locator('#sync')).to_contain_text('jobs', timeout=10000)  # CHQ-67: wait for Overview to load
                page.locator('.seg [data-v="list"]').click()
                roles = page.locator('.lcard .ro')
                unstarred = ['Example Newer', 'Example Older', 'Example Engineer', 'Example Pending']
                expect(roles).to_have_text(unstarred)
                self.expect_fit_labels(page, ['3.8 · Only with a reason', '3.8 · Only with a reason',
                                              '3.7 · Only with a reason', 'Not scored yet'])
                page.locator('.seg [data-v="board"]').click()
                card = page.locator('.bcard', has_text='Example Engineer')
                expect(card.locator('.fit-chip')).to_have_text('3.7 · Only with a reason')
                card.click()
                drawer = page.locator('#drawer')
                expect(drawer).to_be_in_viewport()
                fit = drawer.locator('.judge-fit')
                expect(fit.locator('.fit-chip')).to_have_text('3.7 · Only with a reason')
                expect(fit.locator('.judge-why q')).to_have_text(['Write SQL reports.', 'Operate a reporting tool.'])
                expect(fit.locator('.judge-why small')).to_have_text(['Example SQL reporting', 'Example SQL reporting'])
                details = fit.locator('details')
                expect(details.locator('li').first).to_be_hidden()
                details.locator('summary').click()
                expect(details.locator('li .chip')).to_have_text(['Supported', 'Close', 'Missing', 'Unclear'])
                expect(details.locator('.judge-evidence')).to_have_text(['Example SQL reporting', 'Example SQL reporting'])
                expect(details.get_by_text('Years: 6.5 of 5 asked', exact=True)).to_be_visible()
                expect(drawer).not_to_contain_text(re.compile(r'\bE-\d+\b'))
                star = fit.get_by_role('button', name='Star this job')
                expect(star).to_have_attribute('aria-pressed', 'false')
                star.click()
                expect(star).to_have_attribute('aria-pressed', 'true')
                expect(details.locator('.judge-evidence').first).to_be_visible()
                drawer.get_by_role('button', name='Close details').click()
                page.locator('.seg [data-v="list"]').click()
                expect(roles).to_have_text(['Example Engineer', 'Example Newer', 'Example Older', 'Example Pending'])
                page.locator('.seg [data-v="board"]').click()
                card.click()
                star.click()
                expect(star).to_have_attribute('aria-pressed', 'false')
                drawer.get_by_role('button', name='Close details').click()
                page.locator('.seg [data-v="list"]').click()
                expect(roles).to_have_text(unstarred)
                page.reload()
                expect(page.locator('#sync')).to_contain_text('jobs', timeout=10000)
                page.locator('.seg [data-v="list"]').click()  # CHQ-67: a reload opens on Overview
                expect(roles).to_have_text(unstarred)
                expect(page.locator('.ring, .bcard-fit-badge, .gd-match-card')).to_have_count(0)
                self.assertFalse(next(job['starred'] for job in self.app.data()['jobs'] if job['Role'] == 'Example Engineer'))
                context.close()
            browser.close()

    def test_overview_charts_fit_and_dated_activity_browser(self):
        from playwright.sync_api import sync_playwright, expect

        store = self.app.tracker.store
        store.db_path(self.book).unlink()
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = 'Fictional jobs'
        ws.append(('Company', 'Role', 'My status', 'Verdict', 'Score'))
        ws.append(('Example Company', 'Example Engineer', 'Review', 'Long shot', 1.0))
        ws.append(('Sample Company', 'Example Analyst', 'Applied', 'Good fit', 2.0))
        ws.append(('Training Company', 'Example Analyst', 'Apply', 'Stretch', 4.9))
        ws.append(('Demo Company', 'Example Analyst', 'Tracked', 'Long shot', 5.0))
        ws.append(('Example Undated', 'Example Analyst', 'Offer', 'Strong', 5.0))
        wb.save(self.book)
        wb.close()
        self.assertTrue(store.migrate(self.book, apply=True)['ok'])
        with closing(store.Store(store.db_path(self.book))) as storage, storage.db:
            db = storage.db
            job_id = db.execute("SELECT id FROM jobs WHERE company='Example Company'").fetchone()[0]
            db.execute("UPDATE jobs SET first_seen=NULL")
            db.execute("UPDATE jobs SET first_seen='2026-01-01' WHERE id=?", (job_id,))
            db.execute("UPDATE jobs SET first_seen='2026-01-20' WHERE company='Sample Company'")
            db.executemany('''INSERT INTO judgements(job_id, current, fit, score)
                              SELECT id, 1, ?, ? FROM jobs WHERE company=?''', [
                ('Apply now', 4.8, 'Example Company'), ('Worth applying', 4.2, 'Sample Company'),
                ('Only with a reason', 3.8, 'Training Company'), ('Skip', 3.1, 'Demo Company'),
            ])
            db.execute("""INSERT INTO moves(job_id, from_status, to_status, at, who)
                          VALUES (?, 'Tracked', 'Review', '2026-01-19T12:00:00+00:00', 'site')""", (job_id,))
            db.execute("UPDATE meta SET value=CAST(value AS INTEGER)+1 WHERE key='revision'")

        settings = dict(hq.hq_settings.load(), timezone_offset='+00:00')
        self.enterContext(mock.patch.object(hq.hq_settings, 'load', return_value=settings))
        self.serve_tls()
        with sync_playwright() as p:
            browser = p.webkit.launch()
            for width in (1366, 375):
                context = browser.new_context(viewport={'width': width, 'height': 900}, ignore_https_errors=True,
                                              has_touch=width == 375,
                                              reduced_motion='reduce' if width == 375 else 'no-preference')
                page = context.new_page()
                self.browser_login(page)
                expect(page.locator('#sync')).to_contain_text('5 jobs')
                page.click('.seg [data-v="overview"]')
                tiles = page.locator('.ov-tiles .tile')
                expect(tiles).to_have_count(9)
                if width == 1366:
                    self.assertEqual(len(set(tiles.evaluate_all('ts => ts.map(t => t.offsetTop)'))), 1)
                sankey = page.locator('#sk')
                chart = page.locator('#activity-chart')
                carousel = page.get_by_role('region', name='Overview charts')
                summary_dot = carousel.get_by_role('button', name='Show Job search summary')
                activity_dot = carousel.get_by_role('button', name='Show Activity over time')
                expect(carousel.get_by_role('button', name='Next chart')).to_have_count(0)
                expect(carousel.get_by_role('button', name='Previous chart')).to_have_count(0)
                expect(sankey).to_be_visible()
                expect(chart).to_be_hidden()
                expect(summary_dot).to_have_attribute('aria-current', 'true')
                for stage in ('Tracked', 'Review', 'Apply'):
                    node = sankey.locator(f'.nd[data-key="{stage.lower()}"]')
                    expect(node).to_have_attribute('data-n', '1')
                    expect(node.locator('text')).to_contain_text(stage)
                    expect(node.locator('text')).to_have_css('opacity', '1')
                    expect(node.locator('.nd-dot')).to_have_css('opacity', '1')
                    self.assertTrue(node.locator('.nd-dot').evaluate(
                        'dot => getComputedStyle(dot).fill === getComputedStyle(dot).color'))
                    self.assertTrue(node.locator('text').evaluate("""label => {
                        const text = label.getBoundingClientRect(), svg = label.ownerSVGElement.getBoundingClientRect();
                        return text.width > 0 && text.height > 0 && text.left >= svg.left && text.right <= svg.right
                            && text.top >= svg.top && text.bottom <= svg.bottom;
                    }"""), f'{stage} label fits inside the Sankey at {width}px')
                expect(page.locator('#chart-summary .sk-note')).to_contain_text('Previous stages are unknown.')
                self.assertTrue(carousel.evaluate("""c => {
                    const button = c.querySelector('#chart-activity .ov-time-btn');
                    button.focus();
                    return document.activeElement !== button;
                }"""))
                if width == 375:
                    expect(sankey).to_have_class('compact')
                    self.assertEqual(page.locator('.ov-wrap').evaluate("""overview =>
                        [overview, ...overview.querySelectorAll('*')]
                            .filter(el => el.getBoundingClientRect().right > window.innerWidth)
                            .map(el => `${el.tagName}.${el.getAttribute('class') || ''}: ${el.getBoundingClientRect().right}`)
                    """), [], 'Overview elements must fit within the 375px viewport')
                activity_dot.click()
                expect(chart).to_be_visible()
                expect(sankey).to_be_hidden()
                expect(activity_dot).to_have_attribute('aria-current', 'true')
                expect(carousel.get_by_role('heading', name='Job search summary')).to_have_count(0)
                if width == 375:
                    expect(page.locator('#chart-activity')).to_have_css('animation-name', 'none')
                summary_dot.click()
                expect(sankey).to_be_visible()
                expect(sankey.locator('.nd[data-key="apply"] text')).to_have_css('opacity', '1')
                activity_dot.click()
                expect(chart).to_be_visible()
                # Moving away from a chart while one of its controls has focus keeps focus in the carousel.
                carousel.get_by_role('button', name='1W', exact=True).press('ArrowLeft')
                expect(sankey).to_be_visible()
                expect(summary_dot).to_be_focused()
                summary_dot.press('ArrowRight')
                expect(chart).to_be_visible()
                page.reload()
                expect(page.locator('.seg [data-v="overview"]')).to_have_attribute('aria-selected', 'true')  # CHQ-67
                page.click('.seg [data-v="overview"]')
                expect(chart).to_be_visible()
                expect(activity_dot).to_have_attribute('aria-current', 'true')
                expect(chart.locator('path[data-metric]')).to_have_count(9)
                activity_slide = carousel.locator('#chart-activity')

                def expect_dates(start):
                    dates = activity_slide.locator('.rc-x-axis .rc-x-lbl')
                    expect(dates).to_have_count(2)
                    expect(dates.nth(0)).to_have_attribute('datetime', start)
                    expect(dates.nth(1)).to_have_attribute('datetime', '2026-01-20')

                expect_dates('2026-01-19')
                page.get_by_role('button', name='4W', exact=True).click()
                expect_dates('2026-01-01')
                expect(page.locator('.rc-legend-pill[data-metric="all"] b')).to_have_text('2')
                actions = page.get_by_role('region', name='Score actions')
                expect(actions.locator('.ov-donut-slice title')).to_have_text([
                    'Apply now: 1 (20.0%)', 'Worth applying: 1 (20.0%)', 'Only with a reason: 1 (20.0%)',
                    'Skip: 1 (20.0%)', 'Not scored yet: 1 (20.0%)',
                ])
                opportunities = page.locator('.ov-job-list')
                expect(opportunities.locator('.t b')).to_have_text(
                    ['Example Company', 'Sample Company', 'Training Company', 'Demo Company'])
                expect(opportunities.locator('.fit-chip')).to_have_text(['4.8 · Apply now', '4.2 · Worth applying', '3.8 · Only with a reason', '3.1 · Skip'])
                recent = page.locator('.ov-activity-feed')
                expect(recent.locator('time')).to_have_text(['2026-01-20', '2026-01-19', '2026-01-01'])
                expect(recent).to_contain_text('Added Sample Company (Example Analyst)')
                expect(recent).to_contain_text('Example Company moved to Review')
                expect(recent).to_contain_text('Added Example Company (Example Engineer)')
                expect(recent).not_to_contain_text('Example Undated')
                if width == 375:
                    drawer = page.locator('#drawer')
                    close = drawer.get_by_role('button', name='Close details')
                    for entry, company in (
                        (opportunities.get_by_role('button', name='Demo Company', exact=False), 'Demo Company'),
                        (page.locator('.ov-attention-list').get_by_role('button', name='Training Company', exact=False),
                         'Training Company'),
                        (recent.get_by_role('button', name='Added Sample Company', exact=False), 'Sample Company'),
                    ):
                        entry.tap()
                        expect(drawer).to_be_in_viewport()
                        expect(drawer.locator('.detail')).to_contain_text(company)
                        close.tap()
                        expect(page.locator('#drawer.on')).to_have_count(0)
                    entry = recent.get_by_role('button', name='Example Company moved to Review', exact=False)
                    entry.focus()
                    expect(entry).to_be_focused()
                    entry.press('Enter')
                    expect(drawer).to_be_in_viewport()
                    expect(drawer.locator('.detail')).to_contain_text('Example Company')
                    # A tracker refresh replaces the original activity button.
                    page.evaluate('() => render()')
                    close.tap()
                    expect(drawer).to_be_hidden()
                    expect(entry).to_be_focused()
                page.click('.seg [data-v="list"]')
                page.locator('[role="toolbar"][aria-label="List filters"] [data-jv="all"]').click()
                page.locator('#sort').select_option('fit')
                expect(page.locator('.lcard .co')).to_have_count(5)
                self.expect_fit_labels(page, ['4.8 · Apply now', '4.2 · Worth applying', '3.8 · Only with a reason', '3.1 · Skip', 'Not scored yet'])
                page.locator('.lcard', has_text='Example Undated').click()
                match = page.locator('.judge-fit:visible')
                expect(match.locator('.fit-chip')).to_have_text('Not scored yet')
                expect(match.locator('.judge-requirements')).to_have_count(0)
                expect(page.locator('.ring, .bcard-fit-badge, .gd-match-card')).to_have_count(0)
                context.close()
            browser.close()

    def test_queue_survives_restart_and_retries_once(self):
        self.login()
        lock = self.book.with_name('~$' + self.book.name)
        lock.touch()
        try:
            self.assertEqual(self.edit(note='Saved while Excel is open')[0], 200)
            self.assertEqual(self.data()['jobs'][0]['Notes'], 'Saved while Excel is open')
        finally:
            lock.unlink()

    def test_queue_changed_workbook_requires_confirmation(self):
        self.login()
        self.assertEqual(self.edit(note='Site note')[0], 200)
        wb = openpyxl.load_workbook(self.book)
        wb.active.cell(2, 6).value = 'Edited on PC'
        wb.save(self.book)
        wb.close()
        self.assertEqual(self.data()['jobs'][0]['Notes'], 'Site note')
        self.assertEqual(self.edit(note='Second site note')[0], 200)
        self.assertIn('Excel', self.data()['mirrorWarning'])

    def test_edits_stale_rows_and_excel_lock(self):
        self.login()
        self.assertEqual(self.edit()[0], 200)
        self.assertEqual(self.data()['jobs'][0]['Notes'], 'Saved fictional note')
        self.assertEqual(self.edit(version='stale')[0], 409)
        self.dismiss_latest()
        self.assertEqual(self.edit(expect={'Company': 'Wrong company', 'Role': 'Example Engineer'})[0], 409)
        self.dismiss_latest()

    def test_add_and_read_external_save(self):
        self.login()
        p = {'sheet': 'Fictional jobs', 'Company': 'Second Example', 'Role': 'Test role', 'version': self.data()['version'], 'requestId': str(uuid.uuid4())}
        self.assertEqual(self.request('POST', '/api/add', p)[0], 200)
        self.assertEqual(len(self.data()['jobs']), 2)
        wb = openpyxl.load_workbook(self.book)
        self.assertEqual(wb.active.cell(3, 2).value, 'Second Example')
        wb.close()

    def test_tab_geometry_is_stable(self):
        self.skipTest('Browser checks run in Excel mode; the page does not depend on the store.')

    def test_phone_browser(self):
        self.skipTest('Browser checks run in Excel mode; the page does not depend on the store.')

    def test_board_stages_browser(self):
        self.skipTest('Browser checks run in Excel mode; the page does not depend on the store.')

    def test_board_horizontal_scroll_browser(self):
        self.skipTest('Board layout is checked in Excel mode.')

    def test_board_drag_scrolls_to_offscreen_rejected_and_saves(self):
        self.skipTest('Board drag scrolling is checked in Excel mode.')

    def test_second_move_waits_for_the_first_save(self):
        self.skipTest('Board saves are checked in Excel mode; the page does not depend on the store.')

    def test_late_background_reload_does_not_undo_a_saved_move(self):
        self.skipTest('Board saves are checked in Excel mode; the page does not depend on the store.')

    def test_move_click_survives_a_redraw_during_the_press(self):
        self.skipTest('Board saves are checked in Excel mode; the page does not depend on the store.')

    def test_reload_dropped_for_a_save_is_asked_again(self):
        self.skipTest('Board saves are checked in Excel mode; the page does not depend on the store.')

    def test_redraw_keeps_focus_in_an_open_move_menu(self):
        self.skipTest('Board saves are checked in Excel mode; the page does not depend on the store.')

    def test_a_saved_move_does_not_shift_the_board(self):
        self.skipTest('Board saves are checked in Excel mode; the page does not depend on the store.')

    def test_overview_empty_history_and_same_origin_browser(self):
        self.skipTest('The no-history Overview browser check runs in Excel mode.')

    def test_overview_donut_tracked_and_empty_browser(self):
        self.skipTest('The tracked-only and empty Overview fixtures use Excel.')

    def posting(self, cv, job_id=None):
        key = str(uuid.uuid4())
        record = {'company': 'Example Company', 'role': 'Example Engineer', 'jobId': job_id or self.app.data()['jobs'][0]['_id'],
                  'fit': {'cv_markdown': cv, 'sources': ['E-999']}, 'reviewed': False, 'status': 'draft'}
        with self.app.ai.connect() as db, db:
            db.execute('INSERT INTO postings VALUES(?,?)', (key, json.dumps(record)))
        return key

    def test_export_records_and_blocks(self):
        """Step 05a: a site CV is saved in work/ with its record; a CV that reads like internal notes is refused."""
        self.login()
        prefix = self.app.files.SETTINGS['document_prefix']
        bad = self.posting('# Alex Example\n## Experience\n- Shipped PR #77 (github.com/example-user/review-tool/pull/77).')
        status, _, body = self.request('POST', '/api/ai/export', {'id': bad, 'kind': 'cv'})
        self.assertEqual(status, 400)
        self.assertIn('#77', json.loads(body)['error'])
        self.assertEqual(list(self.state.glob('*.docx')), [])
        good = self.posting('# Alex Example\n## Experience\n- Reviewed 21 merged PRs for a fictional team.')
        status, headers, body = self.request('POST', '/api/ai/export', {'id': good, 'kind': 'cv'})
        self.assertEqual(status, 200)
        name = prefix + 'CV_Example_Company_Example_Engineer.docx'
        self.assertIn(name, headers['Content-Disposition'])
        self.assertEqual((self.state / name).read_bytes(), body)
        self.assertFalse((self.state / 'generated-documents').exists())
        listing = json.loads(self.request('GET', '/api/docs')[2])
        cv = next(d for d in listing['cvs'] if d['name'] == name)
        self.assertEqual((cv['made_by'], cv['job_id']), ('site', self.app.data()['jobs'][0]['_id']))
        self.assertIsInstance(listing['evidence_notes'], list)

    def test_documents_drawer_browser(self):
        """Step 05a: the job's site-made CV is listed first; a file made outside the site is labelled and never the job's CV."""
        from playwright.sync_api import sync_playwright, expect
        import docx
        store_spec = importlib.util.spec_from_file_location('tracker_store_drawer', HERE.parent / 'tracker' / 'store.py')
        store = importlib.util.module_from_spec(store_spec)
        store_spec.loader.exec_module(store)
        prefix = self.app.files.SETTINGS['document_prefix']
        outside = self.state / (prefix + 'CV_Example_Company_Example_Engineer.docx')
        d = docx.Document()
        d.add_paragraph('Fictional CV made outside the site')
        d.save(outside)
        self.assertEqual(store.backfill_documents(self.book, self.state, prefix=prefix, apply=True)['added'], 1)
        job = self.app.data()['jobs'][0]
        record = {'company': 'Example Company', 'role': 'Example Engineer', 'jobId': job['_id'],
                  'fit': {'cv_markdown': '# Alex Example\n## Experience\n- Reviewed 21 merged PRs for a fictional team.', 'sources': ['E-999']}}
        site = self.app.files.export_draft(self.app.state, str(uuid.uuid4()), 'cv', record, work=self.state,
                                           store_path=store.db_path(self.book))
        self.assertEqual(site.name, prefix + 'CV_Example_Company_Example_Engineer_2.docx')
        self.serve_tls()
        shots = os.environ.get('HQ_SHOT_DIR')
        first = """() => {
            const d = document.querySelector('#drawer'), b = [...d.querySelectorAll('button')];
            const mine = b.find(x => x.textContent.includes('Download CV (.docx)'));
            const older = b.find(x => (x.getAttribute('aria-label') || '').includes('(made outside the site)'));
            return !!(mine && older && (mine.compareDocumentPosition(older) & Node.DOCUMENT_POSITION_FOLLOWING));
        }"""
        with sync_playwright() as p:
            browser = p.webkit.launch()
            for name, options in (('desktop', {'viewport': {'width': 1440, 'height': 900}}), ('phone', p.devices['iPhone 15'])):
                context = browser.new_context(**options, ignore_https_errors=True, accept_downloads=True)
                page = context.new_page()
                errors = []
                page.on('pageerror', lambda e: errors.append(str(e)))
                self.browser_login(page)
                expect(page.locator('#sync')).to_contain_text('1 job', timeout=10000)
                self.assertNotIn('Review fit + draft CV', page.content())
                page.click('.seg [data-v="review"]')
                expect(page.locator('#cvs li', has_text='Example Company Example Engineer 2')).to_contain_text('Made by the site')
                expect(page.locator('#cvs li', has_text='Example Company Example Engineer').filter(has_not_text='Engineer 2')).to_contain_text('Made outside the site')
                page.click('.seg [data-v="board"]')  # on a wide screen the list selects a card instead of opening the drawer
                page.evaluate('(id) => openJob(id)', job['_id'])
                drawer = page.locator('#drawer')
                expect(drawer).to_contain_text('CV for this role, made by the site on')
                expect(drawer).to_contain_text('Older files for Example Company (made outside the site)')
                mine = drawer.get_by_role('button', name='Download CV (.docx)')
                expect(mine).to_have_count(1)
                older = drawer.get_by_role('button', name='Download Example Company Example Engineer CV (made outside the site)')
                expect(older).to_have_count(1)
                self.assertTrue(page.evaluate(first), 'the site file is listed first')
                expect(drawer.get_by_role('button', name='Check fit and create CV')).to_be_visible()
                if shots:
                    page.wait_for_timeout(1000)
                    page.screenshot(path=str(Path(shots) / f'05a-drawer-{name}.png'), full_page=False)
                with page.expect_download() as download:
                    mine.click()
                self.assertEqual(download.value.suggested_filename, site.name)
                with page.expect_download() as download:
                    older.click()
                self.assertEqual(download.value.suggested_filename, outside.name)
                self.assertEqual(errors, [], name)
                context.close()
            browser.close()


    def test_rounds_api(self):
        """Step 01b: rounds are added and edited through the write queue, with the same checks as other edits."""
        self.login()
        self.assertEqual(self.round_request()[0], 400)  # still in Review
        self.dismiss_latest()
        for stage in ('Apply', 'Applied', 'Interview'):
            self.assertEqual(self.edit(status=stage, note=None)[0], 200)
        job = self.data()['jobs'][0]
        self.assertEqual([r['round'] for r in job['_rounds']], [1])
        status, _, body = self.round_request(type='Recruiter call', note='Fictional note', date='2026-02-10')
        self.assertEqual(status, 200, body)
        rounds = self.data()['jobs'][0]['_rounds']
        self.assertEqual([(r['round'], r['date'], r['type'], r['note']) for r in rounds][1],
                         (2, '2026-02-10', 'Recruiter call', 'Fictional note'))
        status, _, body = self.round_request(action='edit', id=rounds[1]['id'], type='Panel', note='', date='2026-02-11')
        self.assertEqual(status, 200, body)
        self.assertEqual(self.data()['jobs'][0]['_rounds'][1]['type'], 'Panel')
        self.assertEqual(self.round_request(version='stale')[0], 409)
        self.dismiss_latest()
        self.assertEqual(self.round_request(expect={'Company': 'Wrong company', 'Role': 'Example Engineer'})[0], 409)
        self.dismiss_latest()
        self.assertEqual(self.round_request(type='=1+1')[0], 400)
        self.dismiss_latest()
        self.assertEqual(len(self.data()['jobs'][0]['_rounds']), 2)

    def test_rounds_browser(self):
        """Step 01b: the Interview card shows "Round N of ?"; the drawer lists, adds and edits rounds (desktop, then phone)."""
        from playwright.sync_api import sync_playwright, expect
        self.login_and_move_to_interview()
        self.serve_tls()
        shots = os.environ.get('HQ_SHOT_DIR')
        with sync_playwright() as p:
            browser = p.webkit.launch()
            for name, options in (('desktop', {'viewport': {'width': 1440, 'height': 900}}), ('phone', p.devices['iPhone 15'])):
                context = browser.new_context(**options, ignore_https_errors=True)
                page = context.new_page()
                errors = []
                page.on('pageerror', lambda e: errors.append(str(e)))
                self.browser_login(page)
                expect(page.locator('#sync')).to_contain_text('1 job', timeout=10000)
                page.click('.seg [data-v="board"]')
                wanted = 1 if name == 'desktop' else 2
                expect(page.locator('.bcard-round').first).to_have_text(f'Round {wanted} of ?')
                job = self.app.data()['jobs'][0]
                page.evaluate('(id) => openJob(id)', job['_id'])
                drawer = page.locator('#drawer')
                expect(drawer.locator('.rounds')).to_contain_text('Interview rounds')
                if name == 'desktop':
                    expect(drawer.locator('.round')).to_have_count(1)
                    drawer.get_by_role('button', name='Add round').click()
                    expect(drawer.locator('.round')).to_have_count(2, timeout=10000)
                    second = drawer.locator('.round[data-round="2"]')
                    second.locator('input[data-field="type"]').fill('Recruiter call')
                    second.locator('input[data-field="note"]').fill('Fictional note')
                    second.get_by_role('button', name='Save round 2').click()
                    rounds = []
                    for _ in range(100):
                        rounds = self.app.data()['jobs'][0]['_rounds']
                        if len(rounds) == 2 and rounds[1]['type'] == 'Recruiter call':
                            break
                        time.sleep(0.1)
                    self.assertEqual([(r['round'], r['type'], r['note']) for r in rounds],
                                     [(1, '', ''), (2, 'Recruiter call', 'Fictional note')])
                    page.evaluate('closeDrawers()')
                    expect(page.locator('.bcard-round').first).to_have_text('Round 2 of ?')
                else:
                    expect(drawer.locator('.round')).to_have_count(2)
                    expect(drawer.locator('.round[data-round="2"] input[data-field="type"]')).to_have_value('Recruiter call')
                    expect(drawer.get_by_role('button', name='Add round')).to_be_visible()
                if shots:
                    page.wait_for_timeout(1000)
                    page.screenshot(path=str(Path(shots) / f'01b-board-{name}.png'), full_page=False)
                    page.evaluate('(id) => openJob(id)', job['_id'])
                    page.locator('#drawer .rounds').scroll_into_view_if_needed()
                    page.wait_for_timeout(1000)
                    page.screenshot(path=str(Path(shots) / f'01b-drawer-{name}.png'), full_page=False)
                self.assertEqual(errors, [], name)
                context.close()
            browser.close()

    def test_round_saved_while_add_round_is_finishing(self):
        """Bug B4: a Save round click while the Add round write is still reloading must not be dropped."""
        from playwright.sync_api import sync_playwright, expect
        self.login_and_move_to_interview()
        self.serve_tls()
        with sync_playwright() as p:
            browser = p.webkit.launch()
            context = browser.new_context(viewport={'width': 1440, 'height': 900}, ignore_https_errors=True)
            page = context.new_page()
            self.browser_login(page)
            expect(page.locator('#sync')).to_contain_text('1 job', timeout=10000)
            page.click('.seg [data-v="board"]')
            job = self.app.data()['jobs'][0]
            page.evaluate('(id) => openJob(id)', job['_id'])
            drawer = page.locator('#drawer')
            expect(drawer.locator('.round')).to_have_count(1, timeout=10000)
            # Hold back the reload that follows Add round, as a slow computer does.
            page.evaluate("""() => { const f = window.fetch; let armed = true; window.HELD = [];
                window.fetch = (u, o) => { if (armed && String(u).includes('/api/data')) { armed = false;
                    return new Promise(r => window.HELD.push(r)).then(() => f(u, o)); } return f(u, o); }; }""")
            drawer.get_by_role('button', name='Add round').click()
            for _ in range(100):
                if len(self.app.data()['jobs'][0]['_rounds']) == 2:
                    break
                time.sleep(0.05)
            for _ in range(100):
                if page.evaluate('() => HELD.length') == 1:
                    break
                time.sleep(0.05)
            # Another refresh (the page's own poll) draws round 2 while the first reload is still held.
            page.evaluate('() => reloadJobs(true)')
            expect(drawer.locator('.round')).to_have_count(2, timeout=10000)
            second = drawer.locator('.round[data-round="2"]')
            second.locator('input[data-field="type"]').fill('Recruiter call')
            second.locator('input[data-field="note"]').fill('Fictional note')
            self.assertTrue(page.evaluate('() => PENDING.size > 0 && HELD.length === 1'), 'precondition: the Add round write is still finishing')
            second.get_by_role('button', name='Save round 2').click()
            page.evaluate('() => HELD.forEach(r => r())')
            rounds = []
            for _ in range(150):
                rounds = self.app.data()['jobs'][0]['_rounds']
                if len(rounds) == 2 and rounds[1]['type'] == 'Recruiter call':
                    break
                time.sleep(0.1)
            self.assertEqual([(r['type'], r['note']) for r in rounds], [('', ''), ('Recruiter call', 'Fictional note')],
                             'the Save round click was dropped while Add round was finishing')
            browser.close()

    def test_view_buttons_stay_put_after_sign_in(self):
        """Bug B5: a save made before sign-in must not push the view buttons down after the page appears."""
        from playwright.sync_api import sync_playwright, expect
        self.login_and_move_to_interview()  # leaves finished saves in the queue
        self.serve_tls()
        with sync_playwright() as p:
            browser = p.webkit.launch()
            context = browser.new_context(**p.devices['iPhone 15'], ignore_https_errors=True)
            # Hold the first save-notice request until the test releases it, as a slow computer does.
            context.add_init_script("""(() => { const f = window.fetch; let armed = true; window.HELD = [];
                window.fetch = (u, o) => { if (armed && String(u).includes('/api/writes')) { armed = false;
                    return new Promise(r => window.HELD.push(r)).then(() => f(u, o)); } return f(u, o); }; })()""")
            page = context.new_page()
            self.browser_login(page)
            expect(page.locator('#sync')).to_contain_text('1 job', timeout=10000)
            page.click('.seg [data-v="board"]')
            button = page.locator('.board-title')  # CHQ-64: the Board has no view buttons; its header must stay put.
            before = button.bounding_box()['y']
            page.evaluate('() => HELD.forEach(r => r())')
            time.sleep(1.5)
            self.assertEqual(button.bounding_box()['y'], before, 'the view buttons moved after sign-in')
            browser.close()

    def test_sign_out_reaches_sign_in_when_request_fails(self):
        """Bug B4: Sign out always ends on the sign-in page, even if the sign-out request fails."""
        from playwright.sync_api import sync_playwright, expect
        self.serve_tls()
        with sync_playwright() as p:
            browser = p.webkit.launch()
            context = browser.new_context(viewport={'width': 1440, 'height': 900}, ignore_https_errors=True)
            page = context.new_page()
            self.browser_login(page)
            page.route('**/api/logout', lambda route: route.abort())
            page.get_by_role('button', name='Sign out', exact=True).click()
            expect(page.locator('#password')).to_be_visible(timeout=5000)
            # A sign-out request that never answers must not keep the person on the page either.
            page = browser.new_context(viewport={'width': 1440, 'height': 900}, ignore_https_errors=True).new_page()
            self.browser_login(page)
            page.route('**/api/logout', lambda route: None)
            page.get_by_role('button', name='Sign out', exact=True).click()
            expect(page.locator('#password')).to_be_visible(timeout=8000)
            browser.close()

    def test_posted_filter_browser(self):
        """Step 02b: each card says how old the job is; the Posted filter narrows Board and List (desktop, then phone)."""
        from datetime import date, timedelta
        from playwright.sync_api import sync_playwright, expect
        ago = lambda n: (date.today() - timedelta(days=n)).isoformat()
        store_spec = importlib.util.spec_from_file_location('tracker_store_posted', HERE.parent / 'tracker' / 'store.py')
        store = importlib.util.module_from_spec(store_spec)
        store_spec.loader.exec_module(store)
        store.db_path(self.book).unlink()
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = 'Fictional jobs'
        ws.append(['#', 'Company', 'Role', 'Posted', 'My status', 'Date applied', 'Notes', 'Link'])
        rows = [('Today Co', ago(0)), ('Fresh Co', f'{ago(2)} (Lever)'), ('LinkedIn Co', f'{ago(1)} (LinkedIn)'),
                ('Week Co', f'{ago(6)} (Greenhouse)'), ('Month Co', ago(20)), ('Undated Co', None)]
        for n, (company, posted) in enumerate(rows, 1):
            ws.append([n, company, 'Example Engineer', posted, 'Review', '', 'Example only', f'https://example.com/{n}'])
        wb.save(self.book)
        wb.close()
        self.assertTrue(store.migrate(self.book, apply=True)['ok'])
        con = sqlite3.connect(store.db_path(self.book))
        con.execute("UPDATE jobs SET first_seen=? WHERE first_seen IS NULL OR first_seen=''", (ago(0),))
        con.execute("UPDATE jobs SET first_seen=? WHERE company='Undated Co'", (ago(10),))
        con.execute("UPDATE meta SET value=CAST(value AS INTEGER)+1 WHERE key='revision'")
        con.commit()
        con.close()
        lines = {'Today Co': 'Posted today', 'Fresh Co': 'Posted 2 days ago', 'LinkedIn Co': 'Posted about 1 day ago',
                 'Week Co': 'Posted 6 days ago', 'Month Co': 'Posted 20 days ago', 'Undated Co': 'First seen about 10 days ago'}
        self.login()
        self.serve_tls()
        shots = os.environ.get('HQ_SHOT_DIR')
        with sync_playwright() as p:
            browser = p.webkit.launch()
            for name, options in (('desktop', {'viewport': {'width': 1440, 'height': 900}}), ('phone', p.devices['iPhone 15'])):
                context = browser.new_context(**options, ignore_https_errors=True)
                page = context.new_page()
                errors = []
                page.on('pageerror', lambda e: errors.append(str(e)))
                self.browser_login(page)
                expect(page.locator('#sync')).to_contain_text('6 jobs', timeout=10000)
                bar = page.locator('[role="toolbar"][aria-label="List filters"]')

                def choose(label, shown):
                    # CHQ-64: the Posted dropdown on a computer, the one Filters sheet on a phone.
                    if name == 'desktop':
                        bar.locator('.fdd[data-facet="posted"]').click()
                        panel = page.get_by_role('dialog', name='Posted filter')
                    else:
                        bar.get_by_role('button', name=re.compile(r'^Filters')).click()
                        panel = page.get_by_role('dialog', name='Filters')
                    for option in ('Last 3 days', '1 week', '2 weeks', '3 weeks', '4 weeks', 'All'):
                        expect(panel.get_by_label(option, exact=True)).to_be_visible()
                    panel.get_by_label(label, exact=True).check()
                    panel.get_by_role('button', name=f'Show {shown} job{"" if shown == 1 else "s"}').click()
                    expect(panel).to_be_hidden()

                page.click('.seg [data-v="board"]')
                for company, line in lines.items():
                    expect(page.locator('.bcard', has_text=company).locator('.posted-age')).to_have_text(line)
                cards = page.locator('.bcard')
                expect(cards).to_have_count(6)
                page.click('.seg [data-v="list"]')
                choose('1 week', 4)
                if shots:
                    page.wait_for_timeout(1000)
                    page.screenshot(path=str(Path(shots) / f'02b-filter-{name}.png'), full_page=False)
                expect(page.locator('.lcard')).to_have_count(4)
                page.click('.seg [data-v="board"]')
                expect(cards).to_have_count(4)
                for gone in ('Month Co', 'Undated Co'):
                    expect(page.locator('.bcard', has_text=gone)).to_have_count(0)
                expect(page.locator('.fchip', has_text='Posted')).to_be_visible()  # the Board shows what is applied
                if shots:
                    page.wait_for_timeout(1000)
                    page.screenshot(path=str(Path(shots) / f'02b-board-{name}.png'), full_page=False)
                page.reload()
                expect(page.locator('#sync')).to_contain_text('6 jobs', timeout=10000)
                page.click('.seg [data-v="list"]')
                expect(page.locator('.lcard')).to_have_count(4)
                choose('Last 3 days', 3)
                expect(page.locator('.lcard')).to_have_count(3)
                page.locator('.fchips .fchip', has_text='Posted').click()
                expect(page.locator('.lcard')).to_have_count(6)
                choose('2 weeks', 5)
                bar.get_by_role('button', name='Clear all').click()
                expect(page.locator('.lcard')).to_have_count(6)
                self.assertEqual(errors, [], name)
                context.close()
            browser.close()


    def test_job_views_browser(self):
        """CHQ-64: three views (To do by default) inside the one List toolbar; Closed and Skipped are reached under All."""
        from playwright.sync_api import sync_playwright, expect
        store_spec = importlib.util.spec_from_file_location('tracker_store_views', HERE.parent / 'tracker' / 'store.py')
        store = importlib.util.module_from_spec(store_spec)
        store_spec.loader.exec_module(store)
        store.db_path(self.book).unlink()
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = 'Fictional jobs'
        ws.append(['#', 'Company', 'Role', 'My status', 'Date applied', 'Notes', 'Link', 'Open check 2026-01-05'])
        rows = [('Open Review Co', 'Review', 'OPEN (fictional)'), ('Unchecked Tracked Co', 'Tracked', None),
                ('Open Apply Co', 'Apply', 'OPEN (fictional)'), ('Closed Review Co', 'Review', 'CLOSED (fictional)'),
                ('Applied Closed Co', 'Applied', 'CLOSED (fictional)'), ('Interview Co', 'Interview', 'OPEN (fictional)'),
                ('Skipped Co', 'Skipped', 'OPEN (fictional)'), ('Rejected Co', 'Rejected', None)]
        for n, (company, status, check) in enumerate(rows, 1):
            ws.append([n, company, 'Example Analyst', status, '', 'Example only', f'https://example.com/{n}', check])
        wb.save(self.book)
        wb.close()
        self.assertTrue(store.migrate(self.book, apply=True)['ok'])
        views = {'todo': ('To do', ['Open Review Co', 'Unchecked Tracked Co', 'Open Apply Co']),
                 'progress': ('In progress', ['Applied Closed Co', 'Interview Co']),
                 'all': ('All', [r[0] for r in rows])}
        self.login()
        self.serve_tls()
        shots = os.environ.get('HQ_SHOT_DIR')
        with sync_playwright() as p:
            browser = p.webkit.launch()
            for name, options in (('desktop', {'viewport': {'width': 1440, 'height': 900}}), ('phone', p.devices['iPhone 15'])):
                context = browser.new_context(**options, ignore_https_errors=True)
                page = context.new_page()
                errors = []
                page.on('pageerror', lambda e: errors.append(str(e)))
                self.browser_login(page)
                expect(page.locator('#sync')).to_contain_text('8 jobs', timeout=10000)
                # CHQ-67: the page opens on Overview.
                expect(page.locator('.seg [data-v="overview"]')).to_have_attribute('aria-selected', 'true')
                page.click('.seg [data-v="list"]')
                bar = page.locator('[role="toolbar"][aria-label="List filters"]')
                expect(bar.locator('[data-jv]')).to_have_count(3)
                expect(bar.locator('[data-jv="todo"]')).to_have_attribute('aria-pressed', 'true')
                for key, (label, companies) in views.items():
                    button = bar.locator(f'[data-jv="{key}"]')
                    expect(button).to_contain_text(label)
                    expect(button.locator('.n')).to_have_text(str(len(companies)))
                if shots:
                    page.wait_for_timeout(1000)
                    page.screenshot(path=str(Path(shots) / f'01d-todo-{name}.png'), full_page=False)
                for key, (label, companies) in views.items():
                    bar.locator(f'[data-jv="{key}"]').click()
                    expect(bar.locator(f'[data-jv="{key}"]')).to_have_attribute('aria-pressed', 'true')
                    expect(page.locator('.lcard')).to_have_count(len(companies))
                    for company in companies:
                        expect(page.locator('.lcard', has_text=company)).to_have_count(1)
                # Under All, the Posting filter finds closed postings and the Stage filter finds Skipped.
                def open_filter(facet, title):
                    if name == 'desktop':
                        bar.locator(f'.fdd[data-facet="{facet}"]').click()
                        return page.get_by_role('dialog', name=f'{title} filter')
                    bar.get_by_role('button', name=re.compile(r'^Filters')).click()
                    return page.get_by_role('dialog', name='Filters')
                panel = open_filter('posting', 'Posting')
                for label, n in (('Open', 4), ('Closed', 2), ('Not checked', 2)):
                    expect(panel.locator('label:has([data-f="posting"])', has_text=label).locator('.n')).to_have_text(str(n))
                panel.get_by_label('Closed', exact=True).check()
                panel.get_by_role('button', name='Show 2 jobs').click()
                for company in ('Closed Review Co', 'Applied Closed Co'):
                    expect(page.locator('.lcard', has_text=company)).to_have_count(1)
                bar.get_by_role('button', name='Clear all').click()
                panel = open_filter('more', 'More')
                panel.get_by_label('Skipped', exact=True).check()
                panel.get_by_role('button', name='Show 1 job').click()
                expect(page.locator('.lcard')).to_have_count(1)
                expect(page.locator('.lcard', has_text='Skipped Co')).to_have_count(1)
                # The chosen view and filters survive a reload; the page still opens on Overview.
                page.reload()
                expect(page.locator('#sync')).to_contain_text('8 jobs', timeout=10000)
                expect(page.locator('.seg [data-v="overview"]')).to_have_attribute('aria-selected', 'true')
                page.click('.seg [data-v="list"]')
                expect(bar.locator('[data-jv="all"]')).to_have_attribute('aria-pressed', 'true')
                expect(page.locator('.lcard')).to_have_count(1)
                bar.get_by_role('button', name='Clear all').click()
                # Board: every stage but Skipped, no view buttons.
                page.click('.seg [data-v="board"]')
                expect(page.locator('.jobviews, [data-jv]')).to_have_count(0)
                expect(page.locator('.col[data-stage]')).to_have_count(7)
                expect(page.locator('.bcard')).to_have_count(7)
                # Overview still counts every job.
                page.click('.seg [data-v="overview"]')
                expect(page.locator('#main')).to_contain_text('8')
                no_scroll = page.evaluate('document.documentElement.scrollWidth <= window.innerWidth + 1')
                self.assertTrue(no_scroll, f'{name}: page scrolls sideways')
                page.evaluate('localStorage.clear()')
                self.assertEqual(errors, [], name)
                context.close()
            browser.close()

    def test_background_refresh_keeps_clicks_and_typing(self):
        """Bug B3 (2026-11-14): a background refresh must not replace the buttons a person is clicking or wipe what they typed.

        CI lost clicks on the job views and typed round details because the documents list arriving
        after load re-rendered the whole List view. Same data must not re-render; a re-render keeps typed text.
        """
        from playwright.sync_api import sync_playwright, expect
        self.login_and_move_to_interview()
        self.serve_tls()
        with sync_playwright() as p:
            browser = p.webkit.launch()
            context = browser.new_context(viewport={'width': 1440, 'height': 900}, ignore_https_errors=True)
            page = context.new_page()
            errors = []
            page.on('pageerror', lambda e: errors.append(str(e)))
            self.browser_login(page)
            expect(page.locator('#sync')).to_contain_text('1 job', timeout=10000)
            expect(page.locator('.seg [data-v="overview"]')).to_have_attribute('aria-selected', 'true')  # CHQ-67
            page.click('.seg [data-v="list"]')
            # 1. The same documents arriving again does not rebuild the view.
            page.evaluate('window.__jv = document.querySelector(\'[role="toolbar"][aria-label="List filters"] [data-jv="all"]\')')
            page.evaluate('pcDocs({cvs: CVS, letters: CLS, reports: REPORTS})')
            self.assertTrue(page.evaluate('window.__jv && window.__jv.isConnected'),
                            'unchanged documents must not replace the view buttons')
            # 2. A re-render keeps round details that are typed but not saved yet (drawer opens from the Board).
            page.click('.seg [data-v="board"]')
            job = self.app.data()['jobs'][0]
            page.evaluate('(id) => openJob(id)', job['_id'])
            drawer = page.locator('#drawer')
            drawer.get_by_role('button', name='Add round').click()
            expect(drawer.locator('.round')).to_have_count(2, timeout=10000)
            second = drawer.locator('.round[data-round="2"]')
            second.locator('input[data-field="type"]').fill('Recruiter call')
            second.locator('input[data-field="note"]').fill('Fictional note')
            page.evaluate('render()')
            second = drawer.locator('.round[data-round="2"]')
            expect(second.locator('input[data-field="type"]')).to_have_value('Recruiter call')
            expect(second.locator('input[data-field="note"]')).to_have_value('Fictional note')
            self.assertEqual(errors, [])
            context.close()
            browser.close()

if __name__ == '__main__':
    unittest.main(verbosity=2)
