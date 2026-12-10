"""CHQ-53 revise, CHQ-54 interview stories and CHQ-5 parallel career tasks.

Offline only: every person, employer, posting and evidence entry is fictional, and the AI is a fake runner.
"""
import importlib.util
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest import mock
import uuid

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('doc_features_ai', HERE / 'ai_tasks.py')
ai = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ai)
spec = importlib.util.spec_from_file_location('doc_features_strong', HERE / 'test_strong_cv.py')
strong = importlib.util.module_from_spec(spec)
spec.loader.exec_module(strong)
from lead_policy_fixtures import fictional_analysis  # noqa: E402  (ai_tasks puts this folder on the path)

BANK = {'rubric_version': ai.RUBRIC_VERSION, 'rules': 'Fictional evidence only.', 'entries': {
    'E-101': {'level': 'verified', 'text': 'Built a small script that replaced a weekly manual spreadsheet match; '
                                           'the weekly job went from a half day to a few minutes.'},
    'E-102': {'level': 'stated', 'text': 'Trained three new hires on the support tools and gave each of them '
                                         'written feedback.'},
    'E-103': {'level': 'stated', 'text': 'Answered customer questions and wrote 10 knowledge-base articles.'},
}}
LETTER = ('Dear Example Company team,\n\nI built a small script that replaced a weekly manual spreadsheet match.\n\n'
          'Kind regards,\nAlex Example')
LETTER_CLAIMS = [{'text': 'I built a small script that replaced a weekly manual spreadsheet match.', 'evidence': ['E-101']}]
REVISED = ('Dear Example Company team,\n\nI trained three new hires on the support tools.\n\nKind regards,\nAlex Example')
REVISED_CLAIMS = [{'text': 'I trained three new hires on the support tools.', 'evidence': ['E-102']}]
MATCHES = [{'requirement': 'Process automation', 'importance': 'must', 'level': 'strong', 'evidence': 'E-101'},
           {'requirement': 'Coaching new staff', 'importance': 'nice', 'level': 'partial', 'evidence': 'E-102'}]


def story(title='Cut a weekly manual match to minutes', evidence=('E-101',), result='The weekly job went from a half day to a few minutes.'):
    return {'title': title, 'requirement': 'Process automation',
            'situation': 'A weekly spreadsheet match was done by hand.',
            'task': 'Make the weekly match faster.',
            'action': 'Built a small script that replaced the manual match.',
            'result': result, 'evidence': list(evidence)}


GOOD_STORIES = {'stories': [story(), dict(story('Coached new hires', ('E-102',), 'Each new hire got written feedback.'),
                                          requirement='Coaching new staff',
                                          situation='Three new hires joined the support team.',
                                          task='Teach them the support tools.',
                                          action='Trained them and wrote feedback for each.')]}


class Base(unittest.TestCase):
    max_parallel = 2

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='hq-doc-features-')
        self.state = Path(self.temp.name)
        self.calls = []
        self.answers = []
        self.lock = threading.Lock()

        def runner(prompt, kind, folder, images):
            with self.lock:
                self.calls.append((prompt, kind))
                answer = self.answers.pop(0) if self.answers else None
            if callable(answer):
                return answer(prompt, kind)
            if isinstance(answer, BaseException):
                raise answer
            return json.loads(json.dumps(answer))
        self.runner = runner
        self.tasks = ai.Tasks(self.state, runner=runner, bank_loader=lambda: BANK,
                              link_reader=lambda link: None, max_parallel=self.max_parallel)

    def tearDown(self):
        self.tasks.stop()
        self.temp.cleanup()

    def posting(self, fit=None, job_id='Jobs|7'):
        record = {'company': 'Example Company', 'role': 'Example Role', 'text': 'Fictional posting about automation.',
                  'jobId': job_id, 'fit': dict({'matches': MATCHES}, **(fit or {})), 'reviewed': True, 'review': None}
        key = str(uuid.uuid4())
        with self.tasks.connect() as db, db:
            db.execute('INSERT INTO postings VALUES(?,?)', (key, json.dumps(record)))
        return key

    def task(self, key):
        return next(t for t in self.tasks.list_tasks() if t['id'] == key)

    def submit(self, **payload):
        return self.tasks.submit(dict(payload, requestId=str(uuid.uuid4())))


class Revise(Base):
    """CHQ-53: the owner types what to change; the same truth checks run again."""

    def letter_posting(self):
        return self.posting({'cover_letter_markdown': LETTER, 'letter_claims': LETTER_CLAIMS, 'letter_sources': ['E-101'],
                             'sources': ['E-101'], 'sentiment': 'Calm confidence', 'withoutSentiment': False})

    def test_revised_letter_replaces_the_draft_and_keeps_the_sentiment(self):
        key = self.letter_posting()
        self.answers = [{'cover_letter_markdown': REVISED, 'sources': ['E-102'], 'flags': [], 'claims': REVISED_CLAIMS}]
        task = self.submit(kind='revise', postingId=key, doc='letter', feedback='Lead with the training work instead.')
        self.tasks.process_one()
        self.assertEqual(self.task(task)['status'], 'done')
        record = self.tasks.posting(key)
        fit = record['fit']
        self.assertEqual(fit['cover_letter_markdown'], REVISED)
        self.assertEqual(fit['letter_claims'], REVISED_CLAIMS)
        self.assertEqual(fit['sentiment'], 'Calm confidence')
        self.assertEqual([r['feedback'] for r in fit['letter_revisions']], ['Lead with the training work instead.'])
        self.assertFalse(record['reviewed'])
        prompt = self.calls[0][0]
        self.assertIn(LETTER.splitlines()[2], prompt)
        self.assertIn('Lead with the training work instead.', prompt)
        self.assertIn('never adds a fact', prompt)
        self.assertEqual(self.calls[0][1], 'letter')

    def test_unsupported_revision_is_rejected_and_the_old_draft_stays(self):
        key = self.letter_posting()
        bad = {'cover_letter_markdown': 'Dear team,\n\nI managed 40 people.\n\nKind regards,\nAlex Example',
               'sources': ['E-998'], 'flags': [], 'claims': [{'text': 'I managed 40 people.', 'evidence': ['E-998']}]}
        self.answers = [bad, bad]
        task = self.submit(kind='revise', postingId=key, doc='letter', feedback='Say I managed 40 people.')
        self.tasks.process_one()
        self.assertEqual(self.task(task)['status'], 'failed')
        self.assertIn('not eligible', self.task(task)['message'])
        fit = self.tasks.posting(key)['fit']
        self.assertEqual(fit['cover_letter_markdown'], LETTER)
        self.assertNotIn('letter_revisions', fit)

    def test_revise_needs_a_draft_and_short_feedback(self):
        key = self.posting()
        with self.assertRaises(ValueError):
            self.submit(kind='revise', postingId=key, doc='letter', feedback='Shorter.')
        key = self.letter_posting()
        for doc, feedback in (('letter', ''), ('letter', '   '), ('letter', 'x' * 1001), ('letter', 5),
                              ('report', 'Shorter.'), (None, 'Shorter.')):
            with self.subTest(doc=doc, feedback=feedback), self.assertRaises(ValueError):
                self.submit(kind='revise', postingId=key, doc=doc, feedback=feedback)
        self.assertEqual(self.calls, [])

    def test_revised_cv_goes_through_the_cv_checks(self):
        with mock.patch.dict(ai.SETTINGS, {'owner_name': 'Alex Example', 'owner_contact': '', 'owner_links': [],
                                           'cv_skills_placement': 'end', 'cv_fixed_sections': [],
                                           'cv_skill_groups': {'Data': ['Python', 'SQL', 'Reporting']},
                                           'cv_ai_role_words': ['AI', 'agent']}):
            (self.state / 'cv').mkdir()
            tasks = ai.Tasks(self.state / 'cv', runner=self.runner, bank_loader=lambda: strong.BANK,
                             link_reader=lambda link: None)
            record = {'company': 'Example Corp', 'role': 'Fictional analyst', 'text': 'SQL reporting',
                      'fit': {'matches': strong.MATCHES, 'cv_markdown': 'Old CV text', 'cv_claims': [], 'cv_sources': []}}
            key = str(uuid.uuid4())
            with tasks.connect() as db, db:
                db.execute('INSERT INTO postings VALUES(?,?)', (key, json.dumps(record)))
            self.answers = [{'cv_markdown': strong.CV, 'sources': list(strong.BANK['entries']),
                             'claims': strong.CLAIMS + strong.SUMMARY_CLAIMS, 'flags': []}]
            task = tasks.submit({'kind': 'revise', 'postingId': key, 'doc': 'cv', 'feedback': 'Put SQL first.',
                                 'requestId': str(uuid.uuid4())})
            tasks.process_one()
            done = next(t for t in tasks.list_tasks() if t['id'] == task)
            self.assertEqual(done['status'], 'done', done['message'])
            fit = tasks.posting(key)['fit']
            self.assertTrue(fit['cv_markdown'].startswith('# Alex Example'))
            self.assertEqual([r['feedback'] for r in fit['cv_revisions']], ['Put SQL first.'])
            self.assertIn('Old CV text', self.calls[0][0])
            self.assertEqual(self.calls[0][1], 'cv')
            tasks.stop()


class Stories(Base):
    """CHQ-54: STAR stories from evidence, attached to applied jobs."""

    def test_stories_are_saved_with_their_evidence(self):
        key = self.posting()
        self.answers = [GOOD_STORIES]
        task = self.tasks.submit({'kind': 'stories', 'postingId': key, 'requestId': str(uuid.uuid4())},
                                 applied_jobs={'Jobs|7'})
        self.tasks.process_one()
        self.assertEqual(self.task(task)['status'], 'done', self.task(task)['message'])
        stories = self.tasks.posting(key)['fit']['stories']
        self.assertEqual([s['title'] for s in stories], ['Cut a weekly manual match to minutes', 'Coached new hires'])
        self.assertEqual(stories[0]['evidence'], ['E-101'])
        self.assertEqual(set(stories[0]), {'title', 'requirement', 'situation', 'task', 'action', 'result', 'evidence'})
        prompt, kind = self.calls[0]
        self.assertEqual(kind, 'stories')
        self.assertIn('Process automation', prompt)
        self.assertIn('E-102', prompt)
        self.assertIn('STAR', prompt)
        schema = ai.schema('stories')
        self.assertEqual(schema['properties']['stories']['minItems'], 2)
        self.assertEqual(schema['properties']['stories']['maxItems'], 4)

    def test_stories_need_a_linked_applied_job(self):
        unlinked = self.posting(job_id='')
        with self.assertRaises(ValueError):
            self.tasks.submit({'kind': 'stories', 'postingId': unlinked, 'requestId': str(uuid.uuid4())},
                              applied_jobs={'Jobs|7'})
        key = self.posting(job_id='Jobs|8')
        with self.assertRaisesRegex(ValueError, 'applied'):
            self.tasks.submit({'kind': 'stories', 'postingId': key, 'requestId': str(uuid.uuid4())},
                              applied_jobs={'Jobs|7'})
        self.assertEqual(self.calls, [])

    def test_applied_job_ids_use_the_post_applied_stages(self):
        jobs = [{'_id': 'Jobs|1', 'My status': 'Applied'}, {'_id': 'Jobs|2', 'My status': 'Interview'},
                {'_id': 'Jobs|3', 'My status': 'Offer'}, {'_id': 'Jobs|4', 'My status': 'Apply'},
                {'_id': 'Jobs|5', 'My status': 'Rejected'}, {'_id': 'Jobs|6'}]
        self.assertEqual(ai.applied_job_ids(jobs), {'Jobs|1', 'Jobs|2', 'Jobs|3'})

    def test_a_number_missing_from_the_cited_evidence_is_rejected(self):
        key = self.posting()
        invented = {'stories': [story(result='The weekly job went from 8 hours to 5 minutes.'), GOOD_STORIES['stories'][1]]}
        self.answers = [invented, invented]
        task = self.tasks.submit({'kind': 'stories', 'postingId': key, 'requestId': str(uuid.uuid4())},
                                 applied_jobs={'Jobs|7'})
        self.tasks.process_one()
        self.assertEqual(self.task(task)['status'], 'failed')
        self.assertIn('8', self.task(task)['message'])
        self.assertNotIn('stories', self.tasks.posting(key)['fit'])

    def test_ineligible_evidence_is_rejected(self):
        key = self.posting()
        bad = {'stories': [story(evidence=('E-998',)), GOOD_STORIES['stories'][1]]}
        self.answers = [bad, bad]
        task = self.tasks.submit({'kind': 'stories', 'postingId': key, 'requestId': str(uuid.uuid4())},
                                 applied_jobs={'Jobs|7'})
        self.tasks.process_one()
        self.assertEqual(self.task(task)['status'], 'failed')
        self.assertNotIn('stories', self.tasks.posting(key)['fit'])

    def test_a_number_in_the_cited_entry_is_allowed(self):
        key = self.posting()
        ok = {'stories': [dict(story('Wrote the help articles', ('E-103',), 'The team had 10 knowledge-base articles.')),
                          GOOD_STORIES['stories'][1]]}
        self.answers = [ok]
        task = self.tasks.submit({'kind': 'stories', 'postingId': key, 'requestId': str(uuid.uuid4())},
                                 applied_jobs={'Jobs|7'})
        self.tasks.process_one()
        self.assertEqual(self.task(task)['status'], 'done', self.task(task)['message'])


class Retry(Base):
    """CHQ-5: a rejected draft is retried once, with its reason."""

    def test_a_rejected_draft_is_retried_once_with_the_reason(self):
        key = self.posting()
        bad = {'cover_letter_markdown': LETTER, 'sources': ['E-101'], 'flags': [],
               'claims': [{'text': 'A sentence that is not in the letter.', 'evidence': ['E-101']}]}
        good = {'cover_letter_markdown': LETTER, 'sources': ['E-101'], 'flags': [], 'claims': LETTER_CLAIMS}
        self.answers = [bad, good]
        task = self.submit(kind='letter', postingId=key, sentiment='Calm confidence')
        self.tasks.process_one()
        self.assertEqual(self.task(task)['status'], 'done', self.task(task)['message'])
        self.assertEqual(len(self.calls), 2)
        self.assertIn('The evidence map does not match the document text.', self.calls[1][0])
        self.assertNotIn('PREVIOUS DRAFT WAS REJECTED', self.calls[0][0])
        self.assertIn('PREVIOUS DRAFT WAS REJECTED', self.calls[1][0])

    def test_a_second_rejection_is_shown_and_not_retried_again(self):
        key = self.posting()
        bad = {'cover_letter_markdown': LETTER, 'sources': ['E-998'], 'flags': [],
               'claims': [{'text': LETTER_CLAIMS[0]['text'], 'evidence': ['E-998']}]}
        self.answers = [bad, bad, bad]
        task = self.submit(kind='letter', postingId=key, sentiment='Calm confidence')
        self.tasks.process_one()
        self.assertEqual(self.task(task)['status'], 'failed')
        self.assertEqual(len(self.calls), 2)
        self.assertNotIn('cover_letter_markdown', self.tasks.posting(key)['fit'])

    def test_a_runner_failure_is_not_retried(self):
        key = self.posting()
        self.answers = [RuntimeError('Codex could not finish.')]
        task = self.submit(kind='letter', postingId=key, sentiment='Calm confidence')
        self.tasks.process_one()
        self.assertEqual(self.task(task)['status'], 'failed')
        self.assertEqual(len(self.calls), 1)

    def test_the_cv_prompt_forbids_first_person_in_headline_and_summary(self):
        prompt = ai.prompt_for('cv', {'company': 'Example', 'role': 'Example', 'text': 'Fictional', 'fit': {}}, BANK)
        self.assertIn('no first person', prompt.lower())


class Parallel(Base):
    """CHQ-5: several tasks wait in the queue and up to max_parallel run at once."""

    def wait(self, check, seconds=10):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if check():
                return True
            time.sleep(0.05)
        return False

    def analyze(self):
        return self.submit(kind='analyze', posting={'company': 'Example', 'role': 'Example',
                                                    'text': 'Fictional posting requirements. ' * 10}, images=[])

    def analysis(self, prompt, kind):
        return {'is_job_posting': True, 'readable': True, 'company': 'Example', 'role': 'Example', 'link': '',
                'posting_text': '', 'rubric_version': ai.RUBRIC_VERSION,
                'analysis': fictional_analysis(),
                'summary': 'Fictional.', 'location_ok': 'unclear', 'gaps': [], 'flags': [],
                'matches': [{'requirement': 'Example skill', 'evidence': 'E-101', 'importance': 'must', 'level': 'partial',
                             'clause': 'Fictional clause', 'rationale': 'Fictional', 'unsupported_scope': 'None'}]}

    def test_several_tasks_can_wait_but_the_queue_has_a_limit(self):
        keys = [self.analyze() for _ in range(ai.MAX_WAITING)]
        self.assertEqual(len(set(keys)), ai.MAX_WAITING)
        with self.assertRaisesRegex(ValueError, 'queue is full'):
            self.analyze()

    def test_two_tasks_overlap_and_the_limit_holds(self):
        running, peak, seen = [0], [0], []
        gate = threading.Barrier(2, timeout=5)

        def slow(prompt, kind):
            with self.lock:
                running[0] += 1
                peak[0] = max(peak[0], running[0])
                waits = len(seen) < 2
                seen.append(kind)
            if waits:  # only the first two meet: they can only meet if they run at the same time
                try:
                    gate.wait()
                except threading.BrokenBarrierError:
                    pass
            time.sleep(0.2)
            with self.lock:
                running[0] -= 1
            return self.analysis(prompt, kind)
        self.answers = [slow, slow, slow]
        keys = [self.analyze() for _ in range(3)]
        started = time.monotonic()
        self.tasks.start()
        self.assertTrue(self.wait(lambda: all(self.task(k)['status'] == 'done' for k in keys)),
                        [self.task(k) for k in keys])
        self.assertEqual(peak[0], 2)
        self.assertFalse(gate.broken)
        self.assertLess(time.monotonic() - started, 8)
        for key in keys:
            self.assertTrue(self.task(key)['startedAt'])
            self.assertGreaterEqual(self.task(key)['finishedAt'], self.task(key)['startedAt'])

    def test_submit_does_not_wait_for_a_running_task(self):
        release = threading.Event()

        def blocked(prompt, kind):
            release.wait(5)
            return self.analysis(prompt, kind)
        self.answers = [blocked]
        first = self.analyze()
        self.tasks.start()
        self.assertTrue(self.wait(lambda: self.task(first)['status'] == 'running'))
        before = time.monotonic()
        self.analyze()
        self.assertLess(time.monotonic() - before, 1)
        release.set()

    def test_the_same_posting_never_runs_twice_at_once(self):
        key = self.posting()
        letter = self.submit(kind='letter', postingId=key, sentiment='Calm confidence')
        stories = self.tasks.submit({'kind': 'stories', 'postingId': key, 'requestId': str(uuid.uuid4())},
                                    applied_jobs={'Jobs|7'})
        other = self.submit(kind='letter', postingId=self.posting(), sentiment='Calm confidence')
        first = self.tasks.claim()
        self.assertEqual(first['id'], letter)
        second = self.tasks.claim()
        self.assertEqual(second['id'], other)
        self.assertIsNone(self.tasks.claim())
        self.assertEqual(self.task(stories)['status'], 'queued')

    def test_one_worker_runs_one_task_at_a_time(self):
        (self.state / 'one').mkdir()
        tasks = ai.Tasks(self.state / 'one', runner=self.runner, bank_loader=lambda: BANK, max_parallel=1)
        try:
            for _ in range(2):
                tasks.submit({'kind': 'analyze', 'requestId': str(uuid.uuid4()),
                              'posting': {'text': 'Fictional posting requirements. ' * 10}, 'images': []})
            self.assertIsNotNone(tasks.claim())
            self.assertIsNone(tasks.claim())
        finally:
            tasks.stop()

    def test_restart_marks_running_tasks_interrupted(self):
        keys = [self.analyze() for _ in range(2)]
        self.tasks.claim()
        self.tasks.claim()
        resumed = ai.Tasks(self.state, runner=self.runner, bank_loader=lambda: BANK)
        self.assertEqual({t['status'] for t in resumed.list_tasks() if t['id'] in keys}, {'interrupted'})
        resumed.stop()

    def test_a_usage_limit_pauses_new_starts_and_keeps_the_rest_queued(self):
        self.answers = [ai.UsageLimit('Codex usage limit reached.')]
        first, second = self.analyze(), self.analyze()
        self.tasks.process_one()
        self.assertEqual(self.task(first)['status'], 'queued')
        self.assertIn('usage limit', self.task(first)['message'].lower())
        self.assertEqual(self.task(second)['status'], 'queued')
        self.assertIsNone(self.tasks.claim())
        self.assertEqual(len(self.calls), 1)
        self.tasks.paused_until = 0
        self.assertIsNotNone(self.tasks.claim())

    def test_the_worker_limit_is_a_setting_from_1_to_4(self):
        (self.state / 'a').mkdir()
        default = ai.Tasks(self.state / 'a', bank_loader=lambda: BANK)
        self.assertEqual(default.max_parallel, ai.SETTINGS.get('ai_max_parallel', 2))
        default.stop()
        for bad in (0, 5, '2', 2.5, True):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                ai.Tasks(self.state, bank_loader=lambda: BANK, max_parallel=bad)


class ReviewFixes(Base):
    """Claude review of the first build (2026-12-09)."""

    def test_stop_waits_for_running_task_threads(self):
        release = threading.Event()

        def slow(prompt, kind):
            release.wait(0.5)
            return Parallel.analysis(self, prompt, kind)
        self.answers = [slow]
        key = self.submit(kind='analyze', posting={'text': 'Fictional posting requirements. ' * 10}, images=[])
        self.tasks.start()
        end = time.monotonic() + 5
        while self.task(key)['status'] != 'running' and time.monotonic() < end:
            time.sleep(0.05)
        self.tasks.stop()
        self.assertEqual(self.task(key)['status'], 'done')
        self.assertFalse([t for t in threading.enumerate() if t.name == 'hq-career-task'])

    def test_only_a_clear_limit_message_counts_as_a_usage_limit(self):
        seam = importlib.util.spec_from_file_location('doc_features_seam', HERE / 'ai_seam.py')
        module = importlib.util.module_from_spec(seam)
        seam.loader.exec_module(module)
        for text in ('tokens used\n1,429', 'error: exit 429 lines', 'quota of tests: 3'):
            with self.subTest(text=text):
                module._raise_usage_limit('Codex', text)
        for text in ("You've hit your usage limit.", 'Rate limit reached', '429 Too Many Requests',
                     'insufficient_quota: quota exceeded'):
            with self.subTest(text=text), self.assertRaises(module.UsageLimitError):
                module._raise_usage_limit('Codex', text)


class CodexReview(Base):
    """Codex Sol review of the Claude-written fixes (2026-12-10)."""

    def seam(self):
        spec = importlib.util.spec_from_file_location('doc_features_seam2', HERE / 'ai_seam.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def run_cli(self, module, stdout='', stderr=''):
        done = mock.Mock(returncode=1, stdout=stdout, stderr=stderr)
        with mock.patch.object(module.shutil, 'which', return_value='codex'), \
                mock.patch.object(module.subprocess, 'run', return_value=done):
            module.run_cli('prompt', {'type': 'object'}, self.state)

    def test_an_echoed_prompt_that_mentions_a_rate_limit_is_not_a_usage_limit(self):
        module = self.seam()
        echoed = ('user\nFictional posting: you will design rate limit and quota exceeded handling.\n'
                  'ERROR: stream disconnected before completion\n')
        with self.assertRaises(RuntimeError) as caught:
            self.run_cli(module, stderr=echoed)
        self.assertFalse(getattr(caught.exception, 'usage_limit', False))
        with self.assertRaises(module.UsageLimitError):
            self.run_cli(module, stderr="user\nFictional posting.\nERROR: You've hit your usage limit. Try again later.\n")

    def test_a_claude_session_limit_is_a_usage_limit(self):
        module = self.seam()
        envelope = json.dumps({'type': 'result', 'is_error': True, 'api_error_status': 429,
                               'result': "You've hit your session limit"})
        done = mock.Mock(returncode=1, stdout=envelope, stderr='')
        with mock.patch.object(module.shutil, 'which', return_value='claude'), \
                mock.patch.object(module.subprocess, 'run', return_value=done), \
                self.assertRaises(module.UsageLimitError):
            module.claude_envelope('prompt', {'type': 'object'})

    def test_stop_never_joins_a_worker_that_has_not_started(self):
        self.tasks.start()
        with self.tasks.lock:
            self.tasks.workers.append(threading.Thread(target=lambda: None, name='hq-career-task'))
        self.tasks.stop()


if __name__ == '__main__':
    unittest.main()
