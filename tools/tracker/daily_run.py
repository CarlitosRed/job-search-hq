"""Run and resume the daily search, with a durable record of every phase."""
import argparse
from contextlib import closing, contextmanager
from datetime import date, datetime, timedelta, timezone
from functools import partial
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import time as clock
import traceback
import uuid


def load_component(name, folder):
    spec = importlib.util.spec_from_file_location('runner_' + name, folder / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


HERE = Path(__file__).resolve().parent
land_search = load_component('land_search', HERE)
# Card 03: closing and re-check.
recheck = load_component('recheck', HERE)
# Card 04a: qualification judge.
judge = load_component('judge', HERE)
ai_shadow = load_component('ai_shadow', HERE.parent / 'hq-dashboard')
agent_search = ai_shadow.engines.load('agent_search')
link_fetch = load_component('link_fetch', HERE.parent / 'hq-dashboard')
daily_search = land_search.daily_search
settings = daily_search.settings
preferences = daily_search.preferences
SUCCESS = ('done', 'done_with_warnings')


class RunBusy(Exception):
    pass


@contextmanager
def run_lock(root):
    """Hold a nonblocking OS lock; the OS also releases it on process death."""
    path = Path(root) / 'work' / 'daily-run.lock'
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a+b') as stream:
        if os.name == 'nt':
            import msvcrt
            if path.stat().st_size == 0:
                stream.write(b'0')
                stream.flush()
            stream.seek(0)
            acquire = lambda: msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            release = lambda: msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            acquire = lambda: fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            release = lambda: fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
        try:
            acquire()
        except OSError as error:
            raise RunBusy() from error
        try:
            yield
        finally:
            stream.seek(0)
            release()


def read_runs(db):
    db.row_factory = sqlite3.Row
    return [dict(row) for row in db.execute('SELECT * FROM runs ORDER BY rowid')]


def missed_slot(runs, slot):
    successes = [date.fromisoformat(r['slot'][:10]) for r in runs
                 if r['status'] in SUCCESS and (r['trigger'] != 'manual' or len(r['slot']) == 10)]
    if not successes:
        return None
    first = max(successes) + timedelta(days=1)
    return first.isoformat() if first < slot else None


def phases_for(db, run_id):
    return {row['name']: {'status': row['status'], 'detail': row['detail']}
            for row in db.execute('SELECT * FROM phases WHERE run_id=? ORDER BY rowid', (run_id,))}


def configuration(root, *, values=None, prefs=None):
    if values is None:
        values = settings.load(root, defaults_root=settings.app_root(), merge_search_engines=True)
    if prefs is None:
        prefs, _ = configured_preferences(root, load_profile(Path(root)), values)
    config = {'enabled': True, 'before': [], 'copies': [], 'recheck': 'on', 'judge': 'on',
              **prefs.daily_run, 'at': prefs.clock.at}
    if not isinstance(config['enabled'], bool):
        raise ValueError('The daily enabled setting must be true or false.')
    if config['recheck'] not in ('on', 'preview'):
        raise ValueError('The daily recheck setting must be on or preview.')
    # Card 04a: qualification judge.
    if config['judge'] not in ('on', 'preview'):
        raise ValueError('The daily judge setting must be on or preview.')
    # Card 04c: Claude as a judge option.
    for group in ('before', 'copies'):
        if not isinstance(config[group], list):
            raise ValueError('Daily steps must be a list.')
        names = set()
        for step in config[group]:
            if (not isinstance(step, dict) or
                    any(not isinstance(step.get(key), str) or not step[key].strip()
                        for key in ('name', 'owner', 'destination')) or
                    not isinstance(step.get('command'), list) or not step['command'] or
                    any(not isinstance(part, str) for part in step['command'])):
                raise ValueError('Each daily step needs a name, owner, destination and a list of command strings.')
            if step['name'] in names:
                raise ValueError('Daily step names must be unique within each group.')
            names.add(step['name'])
    return config


def jobs_text(n):
    return f"{n} new {'job' if n == 1 else 'jobs'}."


def last_output_line(output):
    return next((line.strip()[:200] for line in reversed(output.splitlines()) if line.strip()), '')


def command_step(step, root):
    try:
        result = subprocess.run(step['command'], cwd=root, timeout=600, capture_output=True,
                                text=True, encoding='utf-8', errors='replace', shell=False)
        output = last_output_line('\n'.join((result.stdout, result.stderr)))
        return ('done', 'Completed.') if result.returncode == 0 else ('failed', output or 'Command failed.')
    except subprocess.TimeoutExpired as error:
        output = '\n'.join(part.decode('utf-8', errors='replace') if isinstance(part, bytes) else part or ''
                           for part in (error.stdout, error.stderr))
        return 'failed', last_output_line(output) or 'Command timed out.'
    except OSError as error:
        return 'failed', 'Command could not run: ' + str(error)[-500:]


def load_profile(root):
    try:
        return daily_search.profiles.load(root / 'profile.json')
    except (OSError, ValueError):
        return None


def configured_preferences(root, profile, values):
    connection = agent_search.connection(root, profile['id'] if profile else None)
    accounts = () if values.get('ai', {}).get('provider') else judge.seam.connected_accounts(
        agent_connected=bool(connection.get('key') or connection.get('plan')))
    return preferences.resolve(profile, values, connected_accounts=accounts), connection


def skipped_slots(runs, scheduled, schedule, legacy_at):
    """Enumerate bypassed slots since the latest completed scheduled run or the first due day."""
    history = [row for row in runs if row['trigger'] != 'manual' or len(row['slot']) == 10]
    completed = [row['slot'] if len(row['slot']) != 10 else f"{row['slot']}T{legacy_at}"
                 for row in history if row['status'] in SUCCESS]
    previous = max(completed, default='')
    first_attempt = min((row['slot'][:10] for row in history), default=scheduled.date().isoformat())
    day = date.fromisoformat(previous[:10] or first_attempt)
    if day > scheduled.date():
        return
    while day <= scheduled.date():
        for at in schedule:
            label = f'{day}T{at}'
            if previous < label and datetime.fromisoformat(label) < scheduled:
                yield label
        day += timedelta(days=1)


def scheduled_keys(scheduled, daily_clock, review):
    """Match old date-only records when a legacy runner gains an explicit time list."""
    label = scheduled.date().isoformat()
    if not review and not daily_clock.explicit_times:
        return (label,)
    stamp = scheduled.isoformat(timespec='minutes')
    if not review and scheduled.strftime('%H:%M') == daily_clock.at:
        return stamp, label
    return (stamp,)


def run_daily(root, now=None, fetch=None, force=False, trigger='scheduled', link_check=None, complete=None):
    root = Path(root)
    owner = settings.load(root, defaults_root=settings.app_root(), merge_search_engines=True)
    profile = load_profile(root)
    prefs = preferences.resolve(profile, owner)
    config = configuration(root, values=owner, prefs=prefs)
    daily_clock = prefs.clock
    now = daily_clock.current(now)
    review_on = profile is not None and profile['search']['review_queue']
    schedule = daily_clock.schedule(review_on)
    legacy = not (review_on or daily_clock.explicit_times)
    latest = daily_clock.slot(now, schedule)
    scheduled = latest if trigger != 'manual' else None
    day_slot = latest if legacy else scheduled
    slot = day_slot.date() if day_slot else now.date()
    if scheduled or legacy:
        keys = scheduled_keys(day_slot, daily_clock, review_on)
    else:
        keys = (now.replace(tzinfo=None).isoformat(timespec='seconds'),)
    slot_key = keys[0]
    empty = dict(run_id=None, status='already_running', slot=slot_key, phases={}, missed_since=None)
    if not config['enabled'] and trigger != 'manual':
        return dict(empty, status='paused')
    if scheduled is None and trigger != 'manual':
        return dict(empty, status='manual_only', slot=None)
    try:
        with run_lock(root):
            return run_locked(root, now, fetch or daily_search.boards.fetch_json, force, trigger, config, slot,
                              link_check or recheck.link_status, complete, keys, review_on, owner, prefs,
                              scheduled, schedule)
    except RunBusy:
        return empty


def run_locked(root, now, fetch, force, trigger, config, slot, link_check, complete, keys, review_on,
               owner, prefs, scheduled, schedule):
    work = root / 'work'
    slot_key = keys[0]
    with closing(sqlite3.connect(work / 'daily-runs.sqlite3')) as db:
        db.executescript('''
            CREATE TABLE IF NOT EXISTS runs (run_id TEXT PRIMARY KEY, profile_id TEXT, slot TEXT,
                trigger TEXT, started TEXT, finished TEXT, status TEXT, missed_since TEXT);
            CREATE TABLE IF NOT EXISTS phases (run_id TEXT, name TEXT, status TEXT, started TEXT,
                finished TEXT, detail TEXT, PRIMARY KEY(run_id, name));
            CREATE TABLE IF NOT EXISTS missed_slots (slot TEXT PRIMARY KEY, caught_up_by TEXT);
        ''')
        runs = read_runs(db)
        current = [r for r in runs if r['slot'] in keys]
        successful = [r for r in current if r['status'] in SUCCESS]
        if successful and not force:
            run = successful[-1]
            return dict(run_id=run['run_id'], status='up_to_date', slot=run['slot'],
                        phases=phases_for(db, run['run_id']), missed_since=run['missed_since'])
        missed_slots = list(skipped_slots(runs, scheduled, schedule, prefs.clock.at)) if scheduled else []
        missed = missed_slots[0][:10] if missed_slots else None
        run_id = current[-1]['run_id'] if current and not force else uuid.uuid4().hex
        stamp = now.replace(tzinfo=None).isoformat(timespec='seconds')
        with db:
            db.executemany('INSERT OR IGNORE INTO missed_slots VALUES (?,?)',
                           ((label, slot_key) for label in missed_slots))
            if scheduled:
                db.execute('DELETE FROM missed_slots WHERE slot=?', (scheduled.isoformat(timespec='minutes'),))
            db.execute('INSERT OR IGNORE INTO runs VALUES (?,NULL,?,?,?,NULL,?,?)',
                       (run_id, slot_key, trigger, stamp, 'running', missed))
            db.execute("UPDATE runs SET status='running', finished=NULL WHERE run_id=?", (run_id,))
        phases = phases_for(db, run_id)
        missed = db.execute('SELECT missed_since FROM runs WHERE run_id=?', (run_id,)).fetchone()[0]
        snapshot = work / 'daily-runs' / (run_id + '.json')
        backlog = work / 'search-backlog.sqlite3'
        jobicy_pages = {}
        began = clock.monotonic()
        instant = now.astimezone(timezone.utc)

        def timestamp(timespec='seconds'):
            current = prefs.clock.current(instant + timedelta(seconds=clock.monotonic() - began))
            return current.replace(tzinfo=None).isoformat(timespec=timespec)

        def save_snapshot(result):
            result['settings_fingerprint'] = settings_fingerprint
            result['metadata']['read_at'] = timestamp('seconds' if review_on else 'minutes')
            snapshot.parent.mkdir(parents=True, exist_ok=True)
            temp = snapshot.with_suffix('.tmp')
            temp.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
            temp.replace(snapshot)

        def phase(name, action):
            old = phases.get(name, {})
            if (old.get('status') == 'done' or old.get('status') == 'partial' and name != 'recheck') or (
                    name != 'recheck' and old.get('status') == 'skipped'
                    and old.get('detail', '').startswith('not built yet')):
                return old['status']
            with db:
                db.execute('INSERT INTO phases VALUES (?,?,?,?,NULL,?) ON CONFLICT(run_id,name) '
                           'DO UPDATE SET status=excluded.status, started=excluded.started, finished=NULL, detail=excluded.detail',
                           (run_id, name, 'running', timestamp(), ''))
            try:
                state, detail = action()
            except Exception:
                traceback.print_exc()
                state, detail = 'failed', 'The ' + name + ' step could not finish. Please retry.'
            with db:
                db.execute('UPDATE phases SET status=?, finished=?, detail=? WHERE run_id=? AND name=?',
                           (state, timestamp(), detail, run_id, name))
            phases[name] = dict(status=state, detail=detail)
            return state

        def finish(state):
            with db:
                db.execute('UPDATE runs SET status=?, finished=? WHERE run_id=?', (state, timestamp(), run_id))
            return dict(run_id=run_id, status=state, slot=slot_key, phases=phases, missed_since=missed)

        def search():
            if profile is None:
                return 'failed', 'The search profile is missing or invalid. Check the profile before retrying.'
            with db:
                db.execute('UPDATE runs SET profile_id=? WHERE run_id=?', (profile['id'], run_id))
            if review_on:
                if saved is not None:
                    return 'done', saved.get('review_detail', 'The review list was updated.')
                readings = []
                detail = search_for_owner(profile, readings)
                result = dict(metadata=dict(date=slot.isoformat(), profile_id=profile['id']),
                              boards=readings, landing=[], source_errors=[],
                              review_detail=detail)
                save_snapshot(result)
                return 'done', detail
            result = saved
            if result is None:
                result = daily_search.run(profile, fetch, backlog, slot, mark_landed=False,
                                          tracker=work / 'applications-tracker.sqlite3', profile_root=root,
                                          prefs=prefs, now=now)
                save_snapshot(result)
            total = sum(not row.get('search_only') for row in result.get('boards', []))
            if 'boards' not in result:
                total = len(profile['search']['companies'])
            failed = len(result['source_errors'])
            detail = f'{total - failed} of {total} job boards read; {failed} could not be checked completely.'
            workday = result['metadata'].get('workday', {})
            if workday.get('total'):
                country = profile['work_rules']['home_country'].strip()
                detail += f" Workday: {workday['read']} of {workday['total']} boards read for {country}."
            search_read = next((row for row in result.get('boards', [])
                                if row['provider'] == daily_search.workable.SOURCE), None)
            workable_failed = search_read is not None and search_read['read'] == 'failed'
            if search_read and 'checked' in search_read and 'kept' in search_read:
                detail += f" Workable: {search_read['checked']} postings checked, {search_read['kept']} kept for review."
            if search_read and search_read['reason']:
                detail += ' ' + search_read['reason']
            discovery_failed = False
            for row in result.get('boards', []):
                label = daily_search.discovery.LABELS.get(row['provider'])
                if not label:
                    if row.get('search_only') and row['provider'] != daily_search.workable.SOURCE and row.get('reason'):
                        detail += f" {row['board']}: {row['reason']}"
                    continue
                discovery_failed |= row['read'] == 'failed'
                hidden = ', '.join(f"{count} ({reason.rstrip('.')})" for reason, count in row['hidden'].items())
                detail += (f" {label} found {row['rows']}, kept {row['kept']} for review, "
                           f"and hid {hidden or '0'}.")
                if row['reason']:
                    detail += ' ' + row['reason']
            blocked = [row['board'] for row in result.get('boards', [])
                       if daily_search.boards.BLOCKED_REASON.search(row.get('reason', ''))]
            if blocked:
                detail += BLOCKED_BY + ', '.join(dict.fromkeys(blocked)) + '.'
            if not daily_search.boards_read(result):
                # An outage skips closing, but its readings are still useful.
                tracker = work / 'applications-tracker.sqlite3'
                if config['recheck'] == 'on' and tracker.is_file():
                    with closing(land_search.store.Store(tracker)) as storage, storage.db:
                        recheck.record_board_reads(storage.db, run_id, slot.isoformat(),
                                                   result['metadata']['read_at'], result['boards'])
                return 'failed', detail
            return ('partial' if failed or workable_failed or discovery_failed else 'done'), detail

        def land():
            return 'skipped', 'Jobs reach the tracker only when you say yes.'

        def check_postings():
            preview = config['recheck'] == 'preview'
            tracker = work / 'applications-tracker.sqlite3'
            if not tracker.is_file():
                return 'skipped', 'Migrate the tracker to SQLite to re-check tracked jobs.'
            with closing(land_search.store.Store(':memory:' if preview else tracker)) as storage:
                if preview:
                    with closing(sqlite3.connect(tracker.resolve().as_uri() + '?mode=ro', uri=True)) as source:
                        source.backup(storage.db)
                    with storage.db:
                        for _, _, step in land_search.store.migrations.STEPS:
                            step(storage.db)
                report = recheck.recheck(storage, json.loads(snapshot.read_text(encoding='utf-8')),
                                         slot, run_id, link_check, backlog=backlog, dry_run=preview,
                                         daily_clock=prefs.clock, languages=prefs.search['posting_languages'],
                                         reply=judge.posting_text.reply_language(prefs.ui['language']))
            if preview:
                target = snapshot.with_name(run_id + '-recheck-preview.json')
                temporary = target.with_suffix('.tmp')
                temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
                temporary.replace(target)
            detail = (f"{report['checked']} jobs checked; {len(report['closed'])} closed; "
                      f"{len(report['not_checked'])} not checked.")
            if preview:
                detail = (f"Preview: {len(report['closed'])} would close now (links gone). "
                          'Closes after two missed reads start once re-check is on.')
            errors = len(report['errors'])
            if errors:
                detail += f' {errors} jobs could not be checked.'
            return ('partial' if errors else 'done'), detail

        # Card 04a: qualification judge.
        def judge_jobs():
            preview = config['judge'] == 'preview'
            tracker = work / 'applications-tracker.sqlite3'
            if not tracker.is_file():
                return 'skipped', 'Migrate the tracker to SQLite to score jobs.'
            excluded = owner['excluded_evidence_ids']
            evidence = judge.judge_evidence(root, excluded)
            with closing(land_search.store.Store(':memory:' if preview else tracker)) as storage:
                if preview:
                    with closing(sqlite3.connect(tracker.resolve().as_uri() + '?mode=ro', uri=True)) as source:
                        source.backup(storage.db)
                    with storage.db:
                        for _, _, step in land_search.store.migrations.STEPS:
                            step(storage.db)
                # Card 04c: tests pass their own AI; otherwise the setting picks Codex or Claude.
                engine = prefs.daily_run['judge_ai']
                if engine is None and complete is None:
                    return 'skipped', judge.seam.CHOOSE_PROVIDER
                ask = complete or (lambda prompt, schema: judge.seam.complete(prompt, schema, engine=engine))
                read_link = link_fetch.fetch_posting_text
                if prefs.search['posting_languages']:
                    read_link = partial(read_link, languages=prefs.search['posting_languages'])
                report = judge.judge_pending(storage, profile, evidence, slot, run_id, ask,
                                             min(20, profile['search']['judge_budget']), dry_run=preview,
                                             deadline=clock.monotonic() + 30 * 60, backlog=backlog,
                                             # Previews run on a copy, so the real usage file is named here.
                                             usage=work / 'ai-usage.sqlite3',
                                             preview_cache=snapshot.with_name('judge-preview-cache.json'),
                                             model=judge.seam.model_label(engine) if engine else judge.MODEL,
                                             settings_fingerprint=judge_fingerprint,
                                             read_link=read_link,
                                             reply=judge.posting_text.reply_language(prefs.ui['language']))
            if preview:
                target = snapshot.with_name(run_id + '-judge-preview.json')
                temporary = target.with_suffix('.tmp')
                temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
                temporary.replace(target)
            def count(n):
                return f"{n} {'job' if n == 1 else 'jobs'}"
            read = report['postings_read']
            read_detail = f" {read} {'posting' if read == 1 else 'postings'} read from links."
            if report['posting_read_issues']:
                read_detail += ' ' + ' '.join(report['posting_read_issues'])
            if report['ai_unavailable'] and not report['judged']:
                return 'skipped', 'AI unavailable. Jobs without a score are still unscored.' + read_detail
            detail = (f"{count(report['judged'])} {'would be ' if preview else ''}judged; "
                      f"{report['pending']} waiting for tomorrow." + read_detail)
            if preview:
                detail = 'Preview: ' + detail + ' No judgements were saved.'
            if report['failed']:
                detail += f" {count(len(report['failed']))} could not be judged."
            no_text = sum(item['reason'] == judge.NO_TEXT for item in report['skipped_jobs'])
            if no_text:
                detail += f" {count(no_text)} without posting text yet."
            if any(item['reason'] == judge.NOT_ENOUGH for item in report['skipped_jobs']):
                detail += ' ' + judge.NOT_ENOUGH + '.'
            if report['backed_off']:
                detail += f" {count(report['backed_off'])} failed recently and will be tried again later."
            if report['ai_unavailable']:
                return 'partial', detail + ' The AI became unavailable; the remaining jobs keep their current scores.'
            return 'done', detail

        def search_for_owner(profile, readings):
            evidence = judge.judge_evidence(root, owner['excluded_evidence_ids'])
            profile = dict(profile, owner_name=owner.get('owner_name'),
                           owner_short_name=owner.get('owner_short_name'), owner_contact=owner.get('owner_contact'))
            engine = prefs.daily_run['judge_ai']
            ask = complete or (lambda prompt, schema: judge.seam.complete(prompt, schema, engine=engine))
            return ai_shadow.run(profile, evidence, slot, run_id, backlog,
                                 work / 'applications-tracker.sqlite3', work / 'ai-usage.sqlite3',
                                 ask, fetch=None if fetch is daily_search.boards.fetch_json else fetch,
                                 settings=owner.get('search_engines'), profile_root=root,
                                 board_reads=readings, jobicy_pages=jobicy_pages,
                                 prefs=prefs, now=now)

        for step in config['before']:
            if phase('before:' + step['name'], lambda step=step: command_step(step, root)) == 'failed':
                return finish('failed')
        profile = load_profile(root)
        prefs, connection = configured_preferences(root, profile, owner)
        read_hosts = settings.automatic_read_hosts(root, legacy=prefs.search['sources'] is None)
        judge_fingerprint = prefs.result_fingerprint(
            profile, excluded=owner['excluded_evidence_ids'], read_hosts=read_hosts)
        settings_fingerprint = preferences.fingerprint(judge_fingerprint,
            {key: owner.get(key) for key in ('owner_name', 'owner_contact', 'owner_short_name')},
            connection if prefs.ai['provider'] == 'codex' else ())
        try:
            saved = json.loads(snapshot.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            saved = None
        if not isinstance(saved, dict) or saved.get('settings_fingerprint') != settings_fingerprint:
            saved = None
            downstream = ('search', 'land', 'recheck', 'judge')
            with db:
                db.executemany('DELETE FROM phases WHERE run_id=? AND name=?',
                               ((run_id, name) for name in downstream))
            for name in downstream:
                phases.pop(name, None)
        elif (not isinstance(saved.get('source_errors'), list)
              or saved['source_errors'] and not daily_search.boards_read(saved)
              or phases.get('search', {}).get('status') == 'failed'):
            saved = None
            phases.pop('search', None)
        if phase('search', search) == 'failed':
            phase('land', land)
            return finish('failed')
        phase('land', land)
        if phase('recheck', check_postings) == 'failed':
            return finish('failed')
        phase('judge', judge_jobs)
        for step in config['copies']:
            phase('copy:' + step['name'], lambda step=step: command_step(step, root))
        warning = any(p['status'] in ('failed', 'partial') for p in phases.values())
        return finish('done_with_warnings' if warning else 'done')


BLOCKED_BY = ' Blocked, and not retried: '


def blocked_note(detail):
    names = detail.partition(BLOCKED_BY)[2]
    return (BLOCKED_BY + names).strip() if names else ''


def last_search_label(finished, now):
    day = 'today' if finished.date() == now.date() else f'on {finished:%b} {finished.day}'
    return f'Last search {day} at {finished:%H:%M}'


def status(record_path, now=None, at=None, enabled=True, *, daily_clock=None, review=False):
    if daily_clock is None:
        daily_clock = preferences.DailyClock({'times': at} if isinstance(at, list) else
                                             {'at': at or preferences.DEFAULT_TIMES[0]})
    now = daily_clock.current(now)
    schedule = daily_clock.schedule(review)
    legacy = not (review or daily_clock.explicit_times)
    scheduled = daily_clock.slot(now, schedule)
    wall = now.replace(tzinfo=None)
    result = dict(state='never', tone='n', message="Daily search hasn't run yet.",
                  last_success=None, last_run=None, missed_since=None, missed_slots=[])
    paused = enabled is False
    if paused:
        result.update(state='paused', message='Daily search is paused.')
    elif scheduled is None:
        result.update(state='manual_only', message='Daily search is set to manual runs.')
    else:
        slot = scheduled.date()
        keys = scheduled_keys(scheduled, daily_clock, review)
        at = scheduled.strftime('%H:%M')
        overdue = (not legacy or slot == now.date()) and wall - scheduled > timedelta(minutes=60)
    path = Path(record_path)
    if not path.is_file():
        return result
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
            runs = read_runs(db)
            if not runs:
                return result
            latest = runs[-1]
            successful = [r for r in runs if r['status'] in SUCCESS]
            success = successful[-1] if successful else None
            result.update(last_run=latest['finished'] or latest['started'],
                          last_success=success['finished'] if success else None)
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='missed_slots'").fetchone():
                result['missed_slots'] = [row[0] for row in db.execute(
                    'SELECT slot FROM missed_slots ORDER BY slot DESC LIMIT 30')]
            if paused:
                if result['last_success']:
                    finished = daily_clock.recorded(result['last_success'])
                    result['message'] += ' ' + last_search_label(finished, now) + '.'
                return result
            if scheduled is not None:
                result['missed_since'] = missed_slot(runs, slot)
            phases = phases_for(db, latest['run_id'])
            if latest['status'] == 'running':
                stale = (now.astimezone(timezone.utc) -
                         daily_clock.recorded(latest['started']).astimezone(timezone.utc)) > timedelta(hours=3)
                result.update(state='running', tone='a' if stale else 'n',
                              message='The last daily search stopped part way. It resumes at the next run.'
                              if stale else 'Daily search is running now.')
            elif latest['status'] == 'failed':
                failed = next((name for name, p in phases.items() if p['status'] == 'failed'), '')
                label = 'searching' if failed == 'search' else 'landing' if failed == 'land' else 'preparing the search'
                if failed == 'recheck':
                    message = 'Daily search found jobs, but the re-check could not finish; it will retry.'
                elif failed.startswith('before:'):
                    detail = last_output_line(phases[failed]['detail'])
                    message = f'Daily search stopped because the {failed[7:]} step failed: {detail}'
                    if not message.endswith('.'):
                        message += '.'
                else:
                    message = 'Last daily search failed while ' + label + '. Nothing was lost; it retries at the next run.'
                    if note := blocked_note(phases.get('search', {}).get('detail', '')):
                        message += ' ' + note
                result.update(state='failed', tone='r', message=message)
            elif result['missed_since']:
                day = date.fromisoformat(result['missed_since'])
                result.update(state='missed', tone='a', message=f'Daily search missed since {day:%b} {day.day}. '
                              'A catch-up starts automatically.')
            elif scheduled is not None and overdue and not any(r['slot'] in keys for r in successful):
                label = "Today's" if slot == now.date() else f"The {slot:%b} {slot.day}"
                result.update(state='missed', tone='a', message=f"{label} {at} search hasn't run yet.")
            elif scheduled is None:
                if success:
                    result['message'] += ' ' + last_search_label(daily_clock.recorded(success['finished']), now) + '.'
            elif latest['status'] in SUCCESS:
                finished = daily_clock.recorded(latest['finished'])
                prefix = last_search_label(finished, now)
                warnings = [name[5:] + ': ' + last_output_line(p['detail']) for name, p in phases.items()
                            if name.startswith('copy:') and p['status'] == 'failed']
                if phases.get('search', {}).get('status') == 'partial':
                    warnings.append('some job boards could not be checked')
                if note := blocked_note(phases.get('search', {}).get('detail', '')):
                    warnings.append(note.rstrip('.'))
                if phases.get('recheck', {}).get('status') == 'partial':
                    warnings.append(last_output_line(phases['recheck']['detail']))
                if phases.get('judge', {}).get('status') == 'partial':
                    warnings.append('the AI became unavailable while judging; the remaining jobs keep their current scores')
                if warnings:
                    message = prefix + ' finished, but ' + '; '.join(warnings)
                    result.update(state='warning', tone='a', message=message if message.endswith('.') else message + '.')
                else:
                    result.update(state='ok', tone='n', message=prefix + ': ' + phases.get('land', {}).get('detail', 'Search completed.'))
                if result['missed_slots'] and latest['missed_since']:
                    last_skipped = datetime.fromisoformat(result['missed_slots'][0])
                    result['message'] += f' The {last_skipped:%b %d %H:%M} slot was missed.'
                if phases.get('judge', {}).get('detail') == judge.seam.CHOOSE_PROVIDER:
                    result['message'] += ' ' + judge.seam.CHOOSE_PROVIDER
            else:
                result.update(state='warning', tone='a', message='The daily search is running or was interrupted. It resumes at the next run.')
    except (OSError, ValueError, sqlite3.Error, KeyError, TypeError):
        if not paused:
            result.update(state='failed', tone='r', message='The daily search record could not be read.')
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--now', type=datetime.fromisoformat, default=None)
    parser.add_argument('--force', action='store_true')
    parser.add_argument('--watch', action='store_true', help='Check the configured schedule once a minute.')
    parser.add_argument('--trigger', choices=('scheduled', 'catch-up', 'manual'), default='scheduled')
    args = parser.parse_args()
    if args.watch:
        if args.now or args.force or args.trigger == 'manual':
            parser.error('Use --watch by itself.')
        while True:
            try:
                run_daily(settings.data_root())
            except (OSError, ValueError, sqlite3.Error):
                print('Daily search failed: check the daily settings and writable data folder.', flush=True)
            except KeyboardInterrupt:
                return 0
            try:
                clock.sleep(60)
            except KeyboardInterrupt:
                return 0
    try:
        root = settings.data_root()
        result = run_daily(root, args.now, force=args.force, trigger=args.trigger)
    except (OSError, ValueError, sqlite3.Error):
        print('Daily search failed: check the daily settings and writable data folder.')
        return 1
    state = result['status']
    if state == 'up_to_date':
        print("Up to date: today's search already ran.")
    elif state == 'already_running':
        print('Daily search is already running.')
    elif state == 'paused':
        print('Daily search is paused.')
    elif state == 'manual_only':
        print('Daily search is set to manual runs.')
    elif state == 'failed':
        profile = load_profile(root)
        daily_clock = preferences.resolve(profile or {}, root=root).clock
        print(status(root / 'work' / 'daily-runs.sqlite3', args.now, daily_clock=daily_clock,
                     review=bool(profile and profile['search']['review_queue']))['message'])
    else:
        print('Daily search ' + ('done with warnings' if state == 'done_with_warnings' else 'done') +
              ': ' + result['phases']['land']['detail'])
        if result['phases'].get('judge', {}).get('detail') == judge.seam.CHOOSE_PROVIDER:
            print(judge.seam.CHOOSE_PROVIDER)
    return 2 if state == 'already_running' else 1 if state == 'failed' else 0


if __name__ == '__main__':
    raise SystemExit(main())
