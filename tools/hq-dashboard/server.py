"""Password protected PC hosting with durable saves.

Only the listed routes exist: no directory serving or arbitrary shell endpoint.
Typed AI tasks run through the restricted worker; search reads bounded public job boards.
Secrets and login throttle state live outside the checkout, in LOCALAPPDATA.
"""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
from datetime import date, datetime, timezone
import getpass
import hashlib
import hmac
import importlib.util
import io
import ipaddress
import json
import os
import re
from pathlib import Path
import secrets
import sqlite3
import sys
import threading
import time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, parse_qs

HERE = Path(__file__).resolve().parent
_settings_spec = importlib.util.spec_from_file_location('server_owner_settings', HERE / 'hq_settings.py')
hq_settings = importlib.util.module_from_spec(_settings_spec)
_settings_spec.loader.exec_module(hq_settings)
_daily_spec = importlib.util.spec_from_file_location('hq_daily_run', HERE.parent / 'tracker' / 'daily_run.py')
daily_run = importlib.util.module_from_spec(_daily_spec)
_daily_spec.loader.exec_module(daily_run)
ROOT = hq_settings.data_root()
APP = hq_settings.app_root()
agent_search = daily_run.ai_shadow.engines.load('agent_search')
DEFAULT_STATE = Path(os.environ.get('LOCALAPPDATA', Path.home())) / 'JobSearchHQ'
# Private state path with public request limits.
REQUEST_DEADLINE_SECONDS = 30
AI_UPLOAD_DEADLINE_SECONDS = 600
MAX_REQUEST_WORKERS = 32
LOGIN = '''<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Sign in — Job Search HQ</title>
<style>body{font:18px system-ui;background:#f5f6fa;color:#182034;margin:0;padding:24px}main{max-width:380px;margin:12vh auto;background:white;padding:28px;border-radius:20px}input,button{box-sizing:border-box;width:100%;font:inherit;padding:14px;margin:12px 0;border:1px solid #afb7c8;border-radius:10px}button{background:#244acb;color:white}p{line-height:1.5}</style>
<main><h1>Job Search HQ</h1><p>Your private job-search desk, running on your PC.</p>
<form method="post" action="/api/login"><label for="password">HQ password</label>
<input id="password" name="password" type="password" autocomplete="current-password" required maxlength="512">
<button>Sign in</button></form></main></html>'''


def password_hash(password, salt):
    return hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=16384, r=8, p=1).hex()


def client_key(peer, forwarded_values):
    address = ipaddress.ip_address(peer)
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    if address.is_loopback and len(forwarded_values) == 1:
        try:
            address = ipaddress.ip_address(forwarded_values[0].rsplit(',', 1)[-1].strip())
        except ValueError:
            return 'unparsed-forwarded'
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped:
            return str(address.ipv4_mapped)
        return str(ipaddress.IPv6Network((int(address), 64), strict=False))
    return str(address)


def set_password(state):
    password = getpass.getpass('Choose an HQ password (at least 16 characters): ')
    if len(password) < 16 or len(password) > 512:
        raise SystemExit('Use 16 to 512 characters. Nothing was saved.')
    if password != getpass.getpass('Type it again: '):
        raise SystemExit('Passwords did not match. Nothing was saved.')
    state.mkdir(parents=True, exist_ok=True)
    salt = secrets.token_hex(16)
    # The raw password is never written or printed.
    temp = state / 'password.new'
    temp.write_text(json.dumps({'salt': salt, 'hash': password_hash(password, salt)}), encoding='utf-8')
    temp.replace(state / 'password.json')
    print('Password hash saved outside the repository. Restart HQ to use it.')


def unlock(state):
    """Local-only: clear the login lockout. Needs file access to the state folder, so a web visitor cannot use it.
    The throttle is read from disk on every login, so no restart is needed."""
    db_path = state / 'login-throttle.sqlite3'
    if not db_path.exists():
        raise SystemExit('No lockout record found. Nothing to clear.')
    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute('UPDATE throttle SET failures=0,until=0 WHERE id=1')
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='address_throttle'").fetchone():
            db.execute('DELETE FROM address_throttle')
    print('Sign-in lockout cleared. No restart needed.')


def load_tracker(workbook):
    spec = importlib.util.spec_from_file_location('pc_tracker', APP / 'tools' / 'tracker' / 'server.py')
    tracker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tracker)
    tracker.XLSX = Path(workbook).resolve()
    tracker.BACKUPS = tracker.XLSX.parent / '.tracker-backups'
    return tracker


def load_queue():
    spec = importlib.util.spec_from_file_location('hq_write_queue', HERE / 'write_queue.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.WriteQueue


def load_component(name):
    spec=importlib.util.spec_from_file_location('hq_'+name,HERE/(name+'.py'))
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def stage_history(db, stages, daily_clock, job_keys):
    """Replay surviving jobs on each recorded local day, returning counts and dated activity."""
    if isinstance(daily_clock, str):
        daily_clock = daily_run.preferences.DailyClock({}, daily_clock)
    stage_ids = {stage['name']: stage['id'] for stage in stages}
    jobs = {job_id: (ref, status, first_seen)
            for job_id, sheet, row, status, first_seen in db.execute(
                'SELECT id, sheet, row, status, first_seen FROM jobs')
            if (ref := f'{sheet}|{row}') in job_keys}
    moves = defaultdict(list)
    for move_id, job_id, before, after, at in db.execute('SELECT id, job_id, from_status, to_status, at FROM moves'):
        if job_id not in jobs:
            continue
        moment = daily_clock.recorded(at)
        if moment is not None:
            moves[job_id].append((moment, move_id, before, after))

    days = defaultdict(list)
    activity = []
    for job_id, (ref, status, first_seen) in jobs.items():
        seen = daily_clock.recorded(first_seen)
        recorded = sorted(moves.get(job_id, ()), key=lambda item: (item[0].astimezone(timezone.utc), item[1]))
        if seen is not None:
            activity.append((seen, 0, dict(key=ref, date=seen.date().isoformat())))
        if recorded:
            first_move = recorded[0]
            start = min(seen.date(), first_move[0].date()) if seen is not None else first_move[0].date()
            days[start].append((job_id, first_move[2]))
        elif seen is not None:
            days[seen.date()].append((job_id, status))
        for moment, move_id, _, after in recorded:
            days[moment.date()].append((job_id, after))
            activity.append((moment, move_id, dict(key=ref, date=moment.date().isoformat(), status=after or '')))

    # Add jobs at the beginning of their first known day, then replay that day's moves.
    counts = Counter()
    current = {}
    history = []
    for day, changes in sorted(days.items()):
        for job_id, status in changes:
            if job_id in current:
                counts[current[job_id]] -= 1
            stage_id = stage_ids.get(str(status or '').strip())
            current[job_id] = stage_id
            counts[stage_id] += 1
        history.append(dict(date=day.isoformat(), total=len(current),
                            **{stage_id: counts[stage_id] for stage_id in stage_ids.values()}))
    activity.sort(key=lambda item: (item[0].astimezone(timezone.utc), item[1]), reverse=True)
    return history, [event for _, _, event in activity]


def judgement_text(value):
    return re.sub(r'\bE-\d+\b', 'evidence', value, flags=re.I) if isinstance(value, str) else ''


def evidence_titles():
    root = hq_settings.data_root()
    excluded = hq_settings.load(root, defaults_root=hq_settings.app_root())['excluded_evidence_ids']
    try:
        entries = daily_run.judge.judge_evidence(root, excluded)
    except (OSError, UnicodeError):
        return {}
    return {key: judgement_text(entry['title']) or 'Untitled evidence' for key, entry in entries.items()}


def json_list(value):
    try:
        items = json.loads(value or '[]')
    except (TypeError, ValueError):
        return []
    return items if isinstance(items, list) else []


def qualification_page_data(row, titles):
    def names(item):
        evidence = item.get('evidence')
        if not isinstance(evidence, list):
            return []
        return list(dict.fromkeys(titles[key] for key in evidence if isinstance(key, str) and key in titles))

    requirements = []
    for item in json_list(row['requirements']):
        if not isinstance(item, dict) or not (label := judgement_text(item.get('text'))):
            continue
        state = item.get('state')
        theme = dict(text=label, state=state if state in daily_run.judge.STATES else 'unknown',
                     evidenceTitles=names(item))
        if years := daily_run.judge.years_text(item):
            theme['years'] = years
        if note := judgement_text(item.get('note')):
            theme['note'] = note
        requirements.append(theme)
    reasons = [
        dict(text=judgement_text(item.get('text')), quote=item['quote'], evidenceTitles=names(item))
        for item in json_list(row['why']) if isinstance(item, dict) and isinstance(item.get('quote'), str)
    ]
    return dict(score=row['score'], action=row['fit'], reasons=reasons,
                notes=[judgement_text(line) for line in json_list(row['notes']) if isinstance(line, str)],
                requirements=requirements)


def fit_version(db):
    if not daily_run.land_search.store.migrations.columns(db, 'judgements'):
        return None
    return db.execute('SELECT MAX(id) FROM judgements WHERE pass=?',
                      (daily_run.judge.PASS,)).fetchone()[0]


def review_access(session_profile, configured_profile, requested_profile=None):
    return bool(session_profile and session_profile == configured_profile and
                (requested_profile is None or requested_profile == session_profile))


class App:
    def __init__(self, state, workbook, origin):
        self.state = Path(state).resolve()
        self.credentials = json.loads((self.state / 'password.json').read_text(encoding='utf-8'))
        self.tracker = load_tracker(workbook)
        self.tracker_db_path = self.tracker.store.db_path(self.tracker.XLSX)
        self.origin = origin.rstrip('/')
        u = urlsplit(self.origin)
        if u.scheme not in ('http', 'https') or u.path or u.query or u.fragment or u.username or u.password:
            raise ValueError('Origin must be a bare URL, with no path.')
        if u.scheme != 'https' and u.hostname not in ('127.0.0.1', 'localhost'):
            raise ValueError('Public origin must use HTTPS.')
        self.host = u.netloc
        self.sessions = {}
        self.review_sessions = {}
        self.auth_lock = threading.RLock()
        self.db_path = self.state / 'login-throttle.sqlite3'
        with closing(sqlite3.connect(self.db_path)) as db, db:
            db.execute('CREATE TABLE IF NOT EXISTS throttle (id INTEGER PRIMARY KEY, failures INTEGER, until REAL)')
            db.execute('INSERT OR IGNORE INTO throttle VALUES (1,0,0)')
            db.execute('CREATE TABLE IF NOT EXISTS address_throttle '
                       '(address TEXT PRIMARY KEY, failures INTEGER, first_failure REAL, until REAL)')
        self.tracker.Conflict.hq_conflict = True
        self.queue = load_queue()(self.state, self.write)
        self.scan_log_dir = ROOT / 'work' / 'logs'
        ai_module = load_component('ai_tasks')
        self.ai = ai_module.Tasks(self.state)
        self.applied_job_ids = ai_module.applied_job_ids
        self.evidence_notes = ai_module.evidence_notes
        self.rubric_version = ai_module.RUBRIC_VERSION
        self.cv_page_warning = ai_module.cv_page_warning
        self.cv_draft_hash = ai_module.cv_draft_hash
        # Worker imports/checks the canonical v3.2 policy before serving analysis.
        #
        # Public employer-board discovery has its own durable journal and never
        # writes to the tracker.
        self.search = load_component('job_search').Searches(self.state)
        self.files = load_component('pc_files')
        self.cv_work = ROOT/'work'

    @property
    def store_path(self):
        return self.tracker_db_path if self.tracker_db_path.is_file() else None

    def health(self):
        scan = {'state': 'unknown', 'message': 'No scan result is available yet.'}
        # Preserve the private runner's log names through settings.
        logs = sorted(self.scan_log_dir.glob(load_component('hq_settings').load()['scan_log_glob']))
        if logs:
            # Read only the log tail; never expose the prompt or posting contents.
            with logs[-1].open('rb') as stream:
                stream.seek(0, 2)
                stream.seek(max(0, stream.tell() - 8192))
                tail = stream.read().decode('utf-8', errors='replace')
            match = re.search(r'=== ([^\r\n]+) end \(exit (\d+)\) ===\s*$', tail)
            if match:
                scan = {'state': 'finished' if match[2] == '0' else 'failed', 'finishedAt': match[1],
                        'message': ('Last scan finished: ' if match[2] == '0' else 'Last scan failed: ') + match[1]}
            else:
                scan = {'state': 'unconfirmed', 'message': 'The latest scan has no completion message yet. It may be running or interrupted.'}
        return {'server': 'running', 'workbookAvailable': bool(self.tracker.version()),
                'aiWorker': 'configured; live call not yet verified', 'pendingWrites': sum(w['status'] in ('waiting', 'applying') for w in self.queue.recent()), 'scan': scan}

    # Use the TCP peer by default. Trust only the last entry of a single
    # X-Forwarded-For header from a loopback peer, where Funnel sets the client IP.
    def login(self, password, client='127.0.0.1'):
        with self.auth_lock, closing(sqlite3.connect(self.db_path)) as db, db:
            now = time.time()
            db.execute('DELETE FROM address_throttle WHERE until<=? AND first_failure<?', (now, now - 900))
            row = db.execute('SELECT failures,first_failure,until FROM address_throttle WHERE address=?',
                             (client,)).fetchone()
            failures, first_failure, until = row if row else (0, now, 0)
            if until > now:
                return None, 429
            if until:
                failures, first_failure = 0, now
            valid = hmac.compare_digest(password_hash(password, self.credentials['salt']), self.credentials['hash'])
            if not valid:
                failures += 1
                until = now + 900 if failures >= 5 else 0
                db.execute('INSERT OR REPLACE INTO address_throttle VALUES (?,?,?,?)',
                           (client, failures, first_failure, until))
                if until:
                    at = datetime.fromtimestamp(now, timezone.utc).isoformat()
                    print(f'Sign-in locked for 15 minutes: address={client} at={at}', file=sys.stderr)
                return None, 401
            db.execute('DELETE FROM address_throttle WHERE address=?', (client,))
            self.sessions = {k: expiry for k, expiry in self.sessions.items() if expiry > now}
            self.review_sessions = {k: owner for k, owner in self.review_sessions.items() if k in self.sessions}
            token = secrets.token_urlsafe(32)
            key = hashlib.sha256(token.encode()).hexdigest()
            self.sessions[key] = now + 43200
            self.review_sessions[key] = self.review_profile()
            return token, 200

    def review_profile(self, *, enabled=False):
        try:
            profile = daily_run.daily_search.profiles.load(ROOT / 'profile.json')
        except ValueError:
            return None
        return profile['id'] if not enabled or profile['search']['review_queue'] else None

    def review_owner(self, cookie, requested=None):
        with self.auth_lock:
            owner = self.review_sessions.get(self.session_key(cookie))
        return owner if review_access(owner, self.review_profile(enabled=True), requested) else None

    def agent_owner(self, session):
        with self.auth_lock:
            owner = self.review_sessions.get(session)
            active = self.sessions.get(session, 0) > time.time()
        return owner if active and owner and owner == self.review_profile() else None

    def session_key(self, cookie):
        try:
            c = SimpleCookie(cookie)
            token = c['hq_session'].value
            key = hashlib.sha256(token.encode()).hexdigest()
            with self.auth_lock:
                return key if self.sessions.get(key, 0) > time.time() else None
        except (KeyError, ValueError):
            return None

    def data(self):
        with self.tracker.LOCK:
            d = json.loads(self.tracker.cached())
            for j in d['jobs']:
                j['_id'] = j['_sheet'] + '|' + str(j['_row'])
                j.update(starred=False, judgement=None)
            for c in d['contacts']:
                c['_id'] = 'Contacts|' + str(c['_row'])
            # Card 03: closing and re-check.
            d['stale_boards'] = []
            d['history'], d['activity'] = [], []
            d['fitVersion'] = None
            d['canStar'] = False
            for job in d['jobs']:
                job['posting'] = dict(state='unknown', since=None, reason='', checked=None)
            tracker_db = self.store_path
            try:
                values = hq_settings.load()
                d['weekly_target'] = hq_settings.weekly_target(values)
                if not isinstance(values['daily_run'], dict):
                    values = dict(values, daily_run={})
                daily_clock = daily_run.preferences.resolve(settings=values).clock
                now = daily_clock.current()
                clock_error = False
            except (OSError, ValueError, KeyError, TypeError):
                d['weekly_target'] = 5
                daily_clock = daily_run.preferences.DailyClock({})
                now = daily_clock.current()
                clock_error = True
            if tracker_db is not None:
                store = daily_run.land_search.store
                with closing(store.Store(tracker_db.as_uri() + '?mode=ro', upgrade=False)) as storage, storage.db:
                    storage.db.execute('BEGIN')
                    d['history'], d['activity'] = stage_history(
                        storage.db, self.tracker.stages.STAGES, daily_clock,
                        {job['_id'] for job in d['jobs']})
                    # Pre-check schemas can still supply history. Leave their posting status unknown.
                    columns = store.migrations.columns
                    if d['version'] == f"db-{storage.meta('revision')}":
                        self.add_fit_data(storage.db, columns, d)
                    if ({'observation', 'detail'} <= columns(storage.db, 'checks') and
                            {'state', 'closed_on', 'close_reason'} <= columns(storage.db, 'postings')):
                        for job in d['jobs']:
                            job_id = storage.job_ref(job['_id'])
                            if job_id is not None:
                                job['posting'] = daily_run.recheck.posting_status(storage, job_id)
                    if columns(storage.db, 'board_reads'):
                        try:
                            profile = daily_run.daily_search.profiles.load(hq_settings.data_root() / 'profile.json')
                            current = {(c['provider'], c['label']) for c in profile['search']['companies']}
                        except (OSError, ValueError, KeyError, TypeError):
                            current = set()
                        d['stale_boards'] = daily_run.recheck.stale_boards(storage, now.date(), current=current)
            try:
                if clock_error:
                    raise ValueError('Daily time settings are invalid.')
                config = values['daily_run']
                d['daily_run'] = daily_run.status(self.tracker.XLSX.parent / 'daily-runs.sqlite3',
                                                  now, daily_clock=daily_clock,
                                                  review=bool(self.review_profile(enabled=True)),
                                                  enabled=config.get('enabled', True))
            except (OSError, ValueError, sqlite3.Error, KeyError, TypeError):
                d['daily_run'] = dict(state='failed', tone='r',
                                     message='The daily search record could not be read.',
                                     last_success=None, last_run=None, missed_since=None)
            return d

    def add_fit_data(self, db, columns, data):
        data['canStar'] = True
        jobs = {job['_id']: job for job in data['jobs']}
        if 'starred' in columns(db, 'jobs'):
            for sheet, row, starred in db.execute('SELECT sheet, row, starred FROM jobs'):
                if (job := jobs.get(f'{sheet}|{row}')) is not None:
                    job['starred'] = bool(starred)
        data['fitVersion'] = fit_version(db)
        if data['fitVersion'] is None or 'score' not in columns(db, 'judgements'):
            return
        titles = evidence_titles()
        rows = db.execute('''SELECT j.sheet, j.row, q.score, q.fit, q.why, q.notes, q.requirements, q.created,
                                    (SELECT latest.error IS NOT NULL FROM judgements latest
                                     WHERE latest.job_id=q.job_id AND latest.pass=q.pass AND latest.id>q.id
                                     ORDER BY latest.id DESC LIMIT 1) AS refresh_failed
                             FROM jobs j JOIN judgements q ON q.job_id=j.id
                             WHERE q.pass=? AND q.current=1 AND q.error IS NULL AND q.score IS NOT NULL ORDER BY q.id DESC''',
                          (daily_run.judge.PASS,))
        for row in rows:
            job = jobs.get(f"{row['sheet']}|{row['row']}")
            if job is not None and job['judgement'] is None and row['fit'] in daily_run.judge.ACTIONS:
                displayed = qualification_page_data(row, titles)
                if row['refresh_failed']:
                    day = (row['created'] or '')[:10]
                    displayed['notes'].append(f'Last judgement: {day}. The latest check failed.' if day
                                              else 'The latest check failed. Showing the last judgement.')
                job['judgement'] = displayed

    def version(self):
        version = self.tracker.version()
        tracker_db = self.store_path
        if tracker_db is None:
            return {'version': version, 'fitVersion': None}
        with closing(sqlite3.connect(tracker_db.as_uri() + '?mode=ro', uri=True)) as db:
            return {'version': version, 'fitVersion': fit_version(db)}

    def write(self, path, payload):
        t = self.tracker
        with t.LOCK, t.workbook_lock(t.XLSX):
            if payload.get('version') != t.version():
                raise t.Conflict('The spreadsheet changed. Reload before saving this edit.')
            # Reject formula injection and silent Excel truncation before calling the existing writer.
            allowed = (set(t.ADD_FIELDS) if path == '/api/add' else
                       {'date', 'type', 'note'} if path == '/api/rounds' else {'status', 'date', 'note', 'reason'})
            for field in allowed:
                value = payload.get(field)
                if value is not None and not isinstance(value, str):
                    raise ValueError('Text fields must contain text.')
                if isinstance(value, str) and (len(value) > 32767 or len(value.encode('utf-16-le')) // 2 > 32767):
                    raise ValueError('That text is too long for a spreadsheet cell.')
                if isinstance(value, str) and t.is_formula_text(value):
                    raise ValueError('Text cannot start with an equals sign. Add a word before it.')
            if path in ('/api/update', '/api/rounds', '/api/star'):
                expected = payload.get('expect')
                keys = ('Person',) if path == '/api/update' and payload.get('sheet') == 'Contacts' else ('Company', 'Role')
                if not isinstance(expected, dict) or any(not expected.get(k) for k in keys):
                    raise ValueError('Reload this entry before editing it.')
                result = {'ok': True}
                if path == '/api/star':
                    result['starred'], result['choice'] = t.star(payload)
                elif path == '/api/rounds':
                    t.rounds(payload)
                else:
                    choice = t.update(payload)
                    if choice is not None:
                        result['choice'] = choice
                return {**result, 'version': t.version()}
            row, saved = t.add(payload)
            return {'ok': True, 'row': row, 'id': payload['sheet'] + '|' + str(row), 'saved': saved, 'version': t.version()}


def attachment(name):
    # Header-safe ASCII file name; the bytes served never depend on it.
    return {'Content-Disposition':'attachment; filename="'+(re.sub(r'[^A-Za-z0-9._-]','_',name) or 'document')+'"'}


class BoundedHTTPServer(ThreadingHTTPServer):
    def __init__(self, server_address, RequestHandlerClass, *,
                 request_deadline_seconds=REQUEST_DEADLINE_SECONDS,
                 max_workers=MAX_REQUEST_WORKERS):
        self.request_deadline_seconds = request_deadline_seconds
        self._workers = threading.BoundedSemaphore(max_workers)
        self._deadlines = {}
        # Request threads are daemons, so server_close() does not wait for them; wait_for_requests() can.
        self._active = 0
        self._idle = threading.Condition()
        super().__init__(server_address, RequestHandlerClass)

    def get_request(self):
        request, client_address = super().get_request()
        self._deadlines[request] = time.monotonic() + self.request_deadline_seconds
        return request, client_address

    def process_request(self, request, client_address):
        if not self._workers.acquire(blocking=False):
            self._deadlines.pop(request, None)
            self.shutdown_request(request)
            return
        with self._idle:
            self._active += 1
        try:
            super().process_request(request, client_address)
        except Exception:
            self._deadlines.pop(request, None)
            self._finished()
            raise

    def finish_request(self, request, client_address):
        self.RequestHandlerClass(request, client_address, self,
                                 request_deadline=self._deadlines[request])

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._deadlines.pop(request, None)
            self._finished()

    def _finished(self):
        self._workers.release()
        with self._idle:
            self._active -= 1
            self._idle.notify_all()

    def wait_for_requests(self, timeout):
        """After shutdown(), wait for requests still being answered; True once none are left."""
        with self._idle:
            return self._idle.wait_for(lambda: self._active == 0, timeout)


class DeadlineReader(io.RawIOBase):
    """Check the absolute deadline on every recv, including buffered readline."""
    def __init__(self, connection, deadline):
        super().__init__()
        self.connection = connection
        self.deadline = deadline

    def readable(self):
        return True

    def readinto(self, buffer):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError('Request deadline exceeded')
        self.connection.settimeout(min(15, remaining))
        size = self.connection.recv_into(buffer)
        if time.monotonic() >= self.deadline:
            raise TimeoutError('Request deadline exceeded')
        return size


def handler(app):
    class Handler(BaseHTTPRequestHandler):
        def __init__(self, *args, request_deadline=None, **kwargs):
            self.request_deadline = (time.monotonic() + REQUEST_DEADLINE_SECONDS
                                     if request_deadline is None else request_deadline)
            super().__init__(*args, **kwargs)

        def setup(self):
            super().setup()
            self.rfile.close()
            self.rfile = io.BufferedReader(DeadlineReader(self.connection, self.request_deadline))
            self.connection.settimeout(15)

        def end_headers(self):
            # The request read budget must not shorten response/download writes.
            self.connection.settimeout(15)
            super().end_headers()

        def log_message(self, *args):
            pass  # Never log passwords, request bodies, cookie values or job content.

        def send(self, status, body='', content_type='application/json', headers=None):
            if not isinstance(body, (str, bytes)):
                body = json.dumps(body)
            body = body.encode('utf-8') if isinstance(body, str) else body
            self.send_response(status)
            for k, v in {'Content-Type': content_type, 'Content-Length': str(len(body)), 'Cache-Control': 'no-store',
                         'X-Content-Type-Options': 'nosniff', 'X-Frame-Options': 'DENY',
                         # no-referrer makes normal form POSTs send Origin: null.
                         # Preserve same-origin form provenance without sending referrers to other sites.
                         'Referrer-Policy': 'same-origin',
                         'Content-Security-Policy': "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; connect-src 'self'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'",
                         **(headers or {})}.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def valid_host(self):
            return len(self.headers.get_all('Host', [])) == 1 and self.headers.get('Host') == app.host

        def agent_settings(self, action='', payload=None):
            session = app.session_key(self.headers.get('Cookie', ''))
            owner = app.agent_owner(session)
            if not owner:
                return self.send(404, {'error': 'Search agent settings are unavailable for this profile.'})
            store = agent_search.auth.Store(ROOT, owner, http=getattr(app, 'agent_http', None))
            payload = payload or {}
            try:
                if action == 'provider':
                    if 'provider' not in payload:
                        raise ValueError('Choose Automatic, Codex or Claude.')
                    with app.auth_lock:
                        hq_settings.load(ROOT, defaults_root=APP)
                        hq_settings.save_ai_provider(ROOT, payload['provider'])
                values = hq_settings.load()
                options = values['search_engines'].get('agent_search', {})
                explicit = values['ai'].get('provider')
                if action == 'key':
                    store.set_key(payload.get('key'))
                elif action == 'preferences':
                    mode, model = payload.get('mode'), payload.get('model', '')
                    if model:
                        if mode == 'plan':
                            models = agent_search.listed_models(store)
                            agent_search.choose_model(mode, model, {}, models)
                            if model not in models:
                                raise agent_search.auth.Stop('Choose a model listed for your ChatGPT plan.')
                        elif mode == 'api_key':
                            agent_search.choose_model(mode, model, {})
                    store.preferences(mode, model)
                elif action == 'authorize':
                    return self.send(200, {'url': agent_search.auth.listen(store, lambda: app.agent_owner(session) == owner)})
                elif action == 'sign-out':
                    store.sign_out(options.get('revocation_endpoint') or agent_search.auth.REVOKE_URL)
                elif action == 'models':
                    models = agent_search.listed_models(store)
                    return self.send(200, {'models': models, 'note': agent_search.SEARCH_ONLY
                                          if any(model not in agent_search.CodexAgent.priced_models for model in models) else ''})
                accounts = agent_search.accounts(agent_search.connection(ROOT, owner)) if explicit is None else ()
                provider = daily_run.preferences.ai_provider(explicit, accounts)
                return self.send(200, {**(store.view() if provider != 'claude' else {}),
                                       'provider': provider, 'explicit_provider': explicit,
                                       'enabled': agent_search.enabled(options),
                                       'claude_model': options.get('claude_model', agent_search.ClaudeAgent.models[0]),
                                       'priced_models': list(agent_search.CodexAgent.priced_models)})
            except (agent_search.auth.Stop, ValueError) as error:
                return self.send(400, {'error': str(error)})
            except OSError:
                return self.send(400, {'error': 'Could not read or save AI settings.'})

        def do_GET(self):
            if not self.valid_host():
                return self.send(404)
            if self.path == '/login':
                return self.send(200, LOGIN, 'text/html; charset=utf-8')
            if not app.session_key(self.headers.get('Cookie', '')):
                return self.send(401, {'error': 'Sign in required.'}) if self.path.startswith('/api/') else self.send(303, headers={'Location': '/login'})
            try:
                url = urlsplit(self.path)
                if self.path == '/settings':
                    return self.send(200, (HERE / 'hosted' / 'agent-settings.html').read_bytes(),
                                     'text/html; charset=utf-8')
                if self.path in ('/api/agent-settings', '/api/agent-settings/models'):
                    return self.agent_settings('models' if self.path.endswith('/models') else '')
                if self.path == '/api/settings/weekly-target':
                    values = hq_settings.load()
                    return self.send(200, {'target': hq_settings.weekly_target(values)})
                if url.path == '/api/to-review':
                    requested = parse_qs(url.query, keep_blank_values=True).get('profile', [None])
                    owner = app.review_owner(self.headers.get('Cookie', ''), requested[0])
                    if not owner or len(requested) != 1:
                        return self.send(404, {'error': 'The review list is unavailable.'})
                    profile = daily_run.daily_search.profiles.load(ROOT / 'profile.json')
                    if profile['id'] != owner or not profile['search']['review_queue']:
                        return self.send(404, {'error': 'The review list is unavailable.'})
                    day = daily_run.preferences.resolve(profile, root=ROOT).clock.current().date()
                    return self.send(200, daily_run.ai_shadow.review(ROOT / 'work' / 'search-backlog.sqlite3', owner,
                                                                     profile=profile, day=day))
                if self.path in ('/', '/index.html'):
                    return self.send(200, (HERE / 'pc-index.html').read_bytes(), 'text/html; charset=utf-8')
                if self.path == '/api/data':
                    return self.send(200, app.data())
                if self.path == '/api/version':
                    return self.send(200, app.version())
                if self.path == '/api/writes':
                    return self.send(200, {'writes': app.queue.recent()})
                if self.path == '/api/health':
                    return self.send(200, app.health())
                if self.path == '/api/ai/state':
                    postings = app.ai.postings()
                    for posting in postings:
                        fit = posting.get('fit')
                        if not isinstance(fit, dict):
                            continue
                        content = fit.get('cv_markdown')
                        if isinstance(content, str) and (warning := app.cv_page_warning(content)):
                            fit['cv_page_warning'] = warning
                            fit['cv_draft_hash'] = app.cv_draft_hash(content)
                    try:
                        applied = sorted(app.applied_job_ids(app.data()['jobs']))
                    except Exception:
                        applied = []
                    return self.send(200, {'rubric_version':app.rubric_version,'tasks':app.ai.list_tasks(),
                                          'postings':postings,'evidence_titles':evidence_titles(),
                                          'applied_jobs':applied})
                if self.path == '/api/search/state':
                    return self.send(200, app.search.state())
                if self.path == '/api/cvs':
                    return self.send(200, {'files':app.files.existing(app.cv_work,store_path=app.store_path)})
                if self.path.startswith('/api/cvs/'):
                    path=app.files.existing_file(self.path.removeprefix('/api/cvs/'),app.cv_work,store_path=app.store_path)
                    return self.send(200,path.read_bytes(),app.files.MIME,attachment(path.name))
                # Documents tab (Claude · HQ Builder (Opus), 2026-11-05): CVs, cover letters and reports, all allowlisted.
                if self.path == '/api/docs':
                    docs=app.files.documents(app.cv_work,store_path=app.store_path)
                    titles = evidence_titles()
                    notes = [dict(note, title=titles.get(note['id'], 'Evidence entry'))
                             for note in app.evidence_notes()]
                    return self.send(200,{'cvs':[d for d in docs if d['kind']=='cv'],'letters':[d for d in docs if d['kind']=='cl'],
                                          'reports':app.files.reports(app.cv_work),'evidence_notes':notes})
                if self.path.startswith('/api/docs/'):
                    path=app.files.existing_file(self.path.removeprefix('/api/docs/'),app.cv_work,('cv','cl'),store_path=app.store_path)
                    return self.send(200,path.read_bytes(),app.files.MIME,attachment(path.name))
                if self.path.startswith('/api/reports/'):
                    key,_,fmt=self.path.removeprefix('/api/reports/').partition('/')
                    if fmt=='':
                        return self.send(200,app.files.report_view(key,app.cv_work))
                    if fmt=='md':
                        path,_=app.files.report_file(key,app.cv_work)
                        return self.send(200,path.read_bytes(),app.files.MD_MIME,attachment(path.name))
                    if fmt=='docx':
                        name,body=app.files.report_docx(key,app.cv_work)
                        return self.send(200,body,app.files.MIME,attachment(name))
                return self.send(404)
            except ValueError:
                return self.send(404, {'error':'Unknown document.'})
            except OSError:
                return self.send(503, {'error': 'Cannot read the spreadsheet right now. Try again shortly.'})
            except Exception:
                return self.send(500, {'error': 'Could not load this page. Check the local setup.'})

        def do_POST(self):
            if not self.valid_host():
                return self.send(404)
            if self.headers.get('Origin') != app.origin:
                return self.send(403, {'error': 'Open HQ directly and try again.'})
            if self.headers.get('Transfer-Encoding'):
                return self.send(400)
            try:
                length = int(self.headers.get('Content-Length', '-1'))
                maximum = 4096 if self.path == '/api/login' else (56*1024*1024 if self.path == '/api/ai/submit' else 262144)
                if not 0 <= length <= maximum:
                    return self.send(413)
                if self.path != '/api/login' and not app.session_key(self.headers.get('Cookie', '')):
                    return self.send(401, {'error': 'Sign in required.'})
                if self.path == '/api/ai/submit':
                    # Signed-in phone uploads of photos can be large and slow; only the unauthenticated routes keep the short deadline.
                    self.rfile.raw.deadline = max(self.rfile.raw.deadline, time.monotonic() + AI_UPLOAD_DEADLINE_SECONDS)
                content_type = self.headers.get('Content-Type', '').split(';')[0]
                chunks = []
                remaining = length
                while remaining:
                    chunk = self.rfile.read(min(65536, remaining))
                    if not chunk:
                        break
                    chunks.append(chunk)
                    remaining -= len(chunk)
                self.connection.settimeout(15)
                raw = b''.join(chunks).decode('utf-8')
                if self.path == '/api/login':
                    if content_type != 'application/x-www-form-urlencoded':
                        return self.send(415)
                    password = parse_qs(raw).get('password', [''])[0]
                    if len(password) > 512:
                        return self.send(413)
                    client = client_key(self.client_address[0], self.headers.get_all('X-Forwarded-For', []))
                    token, status = app.login(password, client)
                    if not token:
                        return self.send(status, 'Sign in failed. After five failures, wait 15 minutes. Return to sign in to retry.', 'text/plain; charset=utf-8')
                    return self.send(303, headers={'Location': '/', 'Set-Cookie': f'hq_session={token}; Path=/; Secure; HttpOnly; SameSite=Strict; Max-Age=43200'})
                if self.path == '/api/logout':
                    with app.auth_lock:
                        session = app.session_key(self.headers.get('Cookie', ''))
                        app.sessions.pop(session, None)
                        app.review_sessions.pop(session, None)
                    return self.send(200, {'ok': True}, headers={'Set-Cookie': 'hq_session=; Path=/; Secure; HttpOnly; SameSite=Strict; Max-Age=0'})
                if self.path not in ('/api/add', '/api/update', '/api/rounds', '/api/star', '/api/writes/dismiss',
                                     '/api/ai/submit', '/api/ai/link', '/api/ai/export', '/api/search/submit',
                                     '/api/to-review/answer', '/api/to-review/filter', '/api/to-review/restore',
                                     '/api/ai/cv-trim/preview', '/api/ai/cv-trim/apply',
                                     '/api/agent-settings/key', '/api/agent-settings/preferences',
                                     '/api/agent-settings/authorize', '/api/agent-settings/sign-out',
                                     '/api/agent-settings/provider', '/api/settings/weekly-target'):
                    return self.send(404)
                if content_type != 'application/json':
                    return self.send(415)
                payload = json.loads(raw)
                if not isinstance(payload, dict):
                    return self.send(400)
                if self.path == '/api/settings/weekly-target':
                    target = payload.get('target')
                    try:
                        with app.auth_lock:
                            hq_settings.save_weekly_target(ROOT, target)
                    except ValueError:
                        return self.send(400, {'error': 'Choose a whole number between 1 and 50.'})
                    except OSError:
                        return self.send(400, {'error': 'Could not save the weekly target.'})
                    return self.send(200, {'target': target})
                if self.path.startswith('/api/agent-settings/'):
                    return self.agent_settings(self.path.rsplit('/', 1)[1], payload)
                if self.path in ('/api/to-review/answer', '/api/to-review/filter', '/api/to-review/restore'):
                    owner = app.review_owner(self.headers.get('Cookie', ''), payload.get('profile'))
                    if not owner:
                        return self.send(404, {'error': 'The review list is unavailable.'})
                    queue = ROOT / 'work' / 'search-backlog.sqlite3'
                    try:
                        if self.path.endswith('/filter'):
                            langs = daily_run.preferences.resolve(root=ROOT).search['posting_languages']
                            answer = daily_run.ai_shadow.filter_choice(queue, owner, payload.get('id'),
                                                                        payload.get('action'), languages=langs)
                        else:
                            profile = daily_run.daily_search.profiles.load(ROOT / 'profile.json')
                            if profile['id'] != owner or not profile['search']['review_queue']:
                                return self.send(404, {'error': 'The review list is unavailable.'})
                            now = daily_run.preferences.resolve(profile, root=ROOT).clock.current()
                            if self.path.endswith('/restore'):
                                answer = daily_run.ai_shadow.restore_review(queue, profile, payload.get('identity'), now.date())
                            elif payload.get('choice') == 'yes':
                                with app.tracker.LOCK, app.tracker.workbook_lock(app.tracker.XLSX):
                                    answer = daily_run.ai_shadow.answer_review(
                                        queue, owner, payload.get('identities'), 'yes',
                                        xlsx=app.tracker.XLSX, profile=profile, now=now)
                            else:
                                answer = daily_run.ai_shadow.answer_review(
                                    queue, owner, payload.get('identities'), payload.get('choice'),
                                    payload.get('reason', ''), profile=profile, now=now)
                    except LookupError as error:
                        return self.send(404, {'error': str(error)})
                    except ValueError as error:
                        return self.send(400, {'error': str(error)})
                    return self.send(200, answer)
                if self.path=='/api/search/submit':
                    try:
                        return self.send(202, {'id': app.search.submit(payload)})
                    except ValueError as error:
                        return self.send(400, {'error': str(error)})
                if self.path=='/api/ai/submit':
                    prefs = daily_run.preferences.resolve(root=ROOT)
                    reply = daily_run.judge.posting_text.reply_language(
                        prefs.ui['language'], self.headers.get('Accept-Language'))
                    options = {'reply': reply, 'languages': prefs.search['posting_languages']}
                    if payload.get('kind') == 'stories':
                        options['applied_jobs'] = app.applied_job_ids(app.data()['jobs'])
                    try:
                        task_id = app.ai.submit(payload, **options)
                    except ValueError as error:
                        return self.send(400, {'error': str(error)})
                    return self.send(202, {'id': task_id})
                if self.path in ('/api/ai/cv-trim/preview', '/api/ai/cv-trim/apply'):
                    if not isinstance(payload.get('id'), str):
                        return self.send(400, {'error': 'Choose a CV draft first.'})
                    try:
                        trim = app.ai.preview_cv_trim if self.path.endswith('/preview') else app.ai.apply_cv_trim
                        return self.send(200, trim(payload))
                    except ValueError as error:
                        return self.send(400, {'error': str(error)})
                if self.path=='/api/ai/link':
                    job_id=payload.get('jobId')
                    if not any(j['_id']==job_id for j in app.data()['jobs']):raise ValueError('Unknown tracker entry.')
                    with app.ai.connect() as db,db,app.ai.edit_posting(db,payload.get('id')) as record:
                        record['jobId']=job_id
                    return self.send(200,{'ok':True})
                if self.path=='/api/ai/export':
                    try:
                        record=app.ai.posting(payload.get('id'))
                        path=app.files.export_draft(app.state,payload['id'],payload.get('kind'),record,
                                                    work=app.cv_work,store_path=app.store_path)
                    except ValueError as error:
                        return self.send(400,{'error':str(error)})
                    return self.send(200,path.read_bytes(),app.files.MIME,attachment(path.name))
                if self.path == '/api/writes/dismiss':
                    return self.send(200, {'write': app.queue.dismiss(payload.get('id'))})
                if self.path in ('/api/star', '/api/update', '/api/add'):
                    payload['choiceKey'] = payload.get('requestId')
                item = app.queue.submit(self.path, payload)
                if item['status'] == 'saved':
                    return self.send(200, {**item['result'], 'writeId': item['id']})
                if item['status'] == 'waiting':
                    return self.send(202, {'queued': True, 'write': item})
                return self.send(409 if item['status'] in ('conflict', 'needs_check') else 400,
                                 {'error': item['message'], 'write': item})
            except (TimeoutError, ConnectionError):
                self.close_connection = True
                return
            except app.tracker.Conflict as e:
                return self.send(409, {'error': str(e)})
            except PermissionError:
                return self.send(409, {'error': 'Close the spreadsheet in Excel, then save again. This edit has not been saved.'})
            except (ValueError, KeyError, TypeError):
                return self.send(400, {'error': 'Invalid edit. Check the fields and reload if needed.'})
            except Exception:
                return self.send(500, {'error': 'Could not save. Your edit has not been confirmed.'})
    return Handler


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--state', type=Path, default=DEFAULT_STATE)
    p.add_argument('--workbook', type=Path, default=ROOT / 'work' / 'applications-tracker.xlsx')
    p.add_argument('--port', type=int, default=8770)
    p.add_argument('--origin', default='http://127.0.0.1:8770')
    p.add_argument('--set-password', action='store_true')
    p.add_argument('--unlock', action='store_true', help='clear the sign-in lockout (local use only)')
    a = p.parse_args()
    if a.state.resolve().is_relative_to(APP) or a.state.resolve().is_relative_to(ROOT):
        p.error('Password state must be outside the repository.')
    if a.unlock:
        return unlock(a.state)
    if a.set_password:
        return set_password(a.state)
    if not (a.state / 'password.json').exists():
        p.error('First run this command with --set-password to choose your private password.')
    if not (HERE / 'pc-index.html').exists():
        p.error('First run port_tracker.py --backend pc.')
    # Acquire before opening journals: a duplicate start must not reset a live task.
    with load_tracker(a.workbook).workbook_lock(a.state/'server-instance'):
        try:
            agent_search.auth.repair_directory(agent_search.auth.credential_directory(ROOT))
        except agent_search.auth.Stop as error:
            print(error, file=sys.stderr)
        app = App(a.state, a.workbook, a.origin)
        print(f'HQ listening only on 127.0.0.1:{a.port}. Expected browser origin: {app.origin}',flush=True)
        server = BoundedHTTPServer(('127.0.0.1', a.port), handler(app))
        app.queue.start()
        app.ai.start()
        app.search.start()
        try:
            server.serve_forever()
        finally:
            server.server_close()
            app.queue.stop()
            app.ai.stop()
            app.search.stop()


if __name__ == '__main__':
    main()
