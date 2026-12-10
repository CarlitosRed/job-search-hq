"""CHQ-50/51/52: job report score and fake-posting check, form answers, outreach drafts.
Offline: a fake runner stands in for Codex. Fictional evidence and postings only. Nothing is ever sent or submitted.
"""
import copy
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
import uuid

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('pc_ai_apply_faster', HERE / 'ai_tasks.py')
ai = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ai)

from lead_policy_fixtures import fictional_analysis

POSTING_TEXT = ('Example Robotics is hiring an Agent Engineer to build and review AI agent systems. '
                'You will design evaluation pipelines and work with product teams. '
                'We value clear writing and careful testing of agent output. Apply through our careers page.')
LINK = 'https://boards.greenhouse.io/examplerobotics/jobs/123'

FORM = {'provider': 'greenhouse', 'questions': [
    {'id': 'q1', 'label': 'Why do you want to build agent systems here?', 'type': 'long_text', 'required': True, 'options': [], 'group': 'question'},
    {'id': 'q2', 'label': 'Which agent frameworks have you used?', 'type': 'choice', 'required': False,
     'options': ['LangGraph', 'Claude Agent SDK', 'None'], 'group': 'question'},
    {'id': 'q3', 'label': 'Email', 'type': 'text', 'required': True, 'options': [], 'group': 'details'},
    {'id': 'q4', 'label': 'What are your salary expectations?', 'type': 'text', 'required': False, 'options': [], 'group': 'pay'},
    {'id': 'q5', 'label': 'VeteranStatus', 'type': 'choice', 'required': False, 'options': ['Decline'], 'group': 'eeo'},
    {'id': 'q6', 'label': 'Describe your experience with robot hardware.', 'type': 'long_text', 'required': False, 'options': [], 'group': 'question'},
    {'id': 'q7', 'label': 'Resume/CV', 'type': 'file', 'required': True, 'options': [], 'group': 'file'},
    {'id': 'q8', 'label': 'Have you shipped an agent to production?', 'type': 'yes_no', 'required': True, 'options': ['Yes', 'No'], 'group': 'question'},
    {'id': 'q9', 'label': 'Are you open to a 6-month engagement?', 'type': 'choice', 'required': True, 'options': ['Yes', 'No'], 'group': 'question'},
]}


class ApplyFaster(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='hq-apply-faster-')
        self.state = Path(self.temp.name)
        self.calls = []
        self.bank = {'rubric_version': 'v3.2', 'rules': 'Fictional evidence only.',
                     'entries': {'E-999': {'level': 'stated', 'text': 'Reviewed fictional agent output for a sample team.'}}}
        self.analysis = {'is_job_posting': True, 'readable': True, 'company': 'Example Robotics', 'role': 'Agent Engineer', 'link': LINK,
                         'posting_text': '', 'rubric_version': 'v3.2', 'analysis': fictional_analysis(), 'summary': 'Fictional match.',
                         'location_ok': 'unclear', 'gaps': [], 'flags': [],
                         'matches': [{'requirement': 'Agent review', 'evidence': 'E-999', 'importance': 'must', 'level': 'partial',
                                      'clause': 'build and review AI agent systems', 'rationale': 'Fictional scope', 'unsupported_scope': ''}],
                         'judge': {'score': 4.24, 'reasons': [
                             {'text': 'You review agent output.', 'quote': 'build and  review AI agent systems', 'evidence': ['E-999']},
                             {'text': 'Testing matters to them.', 'quote': 'Careful testing of agent output', 'evidence': ['E-999']},
                             {'text': 'Invented quote.', 'quote': 'leads a team of forty', 'evidence': ['E-999']},
                             {'text': 'Uncitable evidence.', 'quote': 'work with product teams', 'evidence': ['E-123']},
                         ]}}
        self.answers = {'answers': [
            {'id': 'q1', 'answer': 'I review fictional agent output for a sample team and want to do it at scale.', 'evidence': ['E-999']},
            {'id': 'q2', 'answer': 'Claude Agent SDK', 'evidence': ['E-999']},
            {'id': 'q6', 'answer': 'I built robot arms.', 'evidence': []},
            {'id': 'q3', 'answer': 'someone@example.com', 'evidence': ['E-999']},
            {'id': 'zzz', 'answer': 'Not a question on the form.', 'evidence': ['E-999']},
            {'id': 'q8', 'answer': 'Yes', 'evidence': ['E-999']},
            {'id': 'q9', 'answer': 'Yes', 'evidence': ['E-999']},
        ], 'flags': []}
        self.outreach = {'subject': '', 'body': 'Hi [First name], I reviewed fictional agent output for a sample team. '
                         'Could I ask how your team tests agents, as a [Their role]? Thank you.',
                         'claims': [{'text': 'reviewed fictional agent output for a sample team', 'evidence': ['E-999']}],
                         'sources': ['E-999'], 'flags': []}
        self.form = copy.deepcopy(FORM)
        self.form_links = []

        def runner(prompt, kind, folder, images):
            self.calls.append((prompt, kind))
            return copy.deepcopy({'analyze': self.analysis, 'answers': self.answers, 'outreach': self.outreach}[kind])

        def form_reader(link):
            self.form_links.append(link)
            return copy.deepcopy(self.form)
        self.tasks = ai.Tasks(self.state, runner=runner, bank_loader=lambda: self.bank,
                              link_reader=lambda link: None, form_reader=form_reader)

    def tearDown(self):
        self.tasks.stop()
        self.temp.cleanup()

    def run_task(self, payload):
        key = self.tasks.submit(dict(payload, requestId=str(uuid.uuid4())))
        self.tasks.process_one()
        return next(t for t in self.tasks.list_tasks() if t['id'] == key)

    def analyze(self, text=POSTING_TEXT, link=LINK, company='Example Robotics'):
        task = self.run_task({'kind': 'analyze', 'posting': {'company': company, 'role': 'Agent Engineer', 'link': link, 'text': text}, 'images': []})
        self.assertEqual(task['status'], 'done', task['message'])
        return task['id']


class JobReport(ApplyFaster):
    """CHQ-50: one AI call gives the analysis and the 1-5 score; code checks every reason."""

    def test_score_and_reasons_in_the_same_call(self):
        key = self.analyze()
        self.assertEqual([kind for _, kind in self.calls], ['analyze'])
        self.assertIn('score', ai.schema('analyze')['properties']['judge']['properties'])
        judgement = self.tasks.posting(key)['fit']['judgement']
        self.assertEqual(judgement['score'], 4.2)
        self.assertEqual(judgement['action'], 'Worth applying')
        self.assertEqual([r['text'] for r in judgement['reasons']], ['You review agent output.', 'Testing matters to them.'])
        self.assertEqual(judgement['reasons'][0]['evidence'], ['E-999'])
        self.assertNotIn('score', self.tasks.posting(key)['fit'])

    def test_actions_follow_the_tracker_judge_table(self):
        for raw, expected in ((4.5, (4.5, 'Apply now')), (9, (5.0, 'Apply now')), (3.96, (4.0, 'Worth applying')),
                              (3.5, (3.5, 'Only with a reason')), (3.0, (3.0, 'Worth a look')), (2.9, (2.9, 'Skip')), (-1, (1.0, 'Skip'))):
            with self.subTest(raw=raw):
                self.analysis['judge']['score'] = raw
                judgement = self.tasks.posting(self.analyze())['fit']['judgement']
                self.assertEqual((judgement['score'], judgement['action']), expected)

    def test_fewer_than_two_checked_reasons_is_not_scored(self):
        self.analysis['judge']['reasons'] = self.analysis['judge']['reasons'][1:]
        self.assertIsNone(self.tasks.posting(self.analyze())['fit']['judgement'])

    def test_missing_judge_still_saves_the_analysis(self):
        del self.analysis['judge']
        self.assertIsNone(self.tasks.posting(self.analyze())['fit']['judgement'])

    def test_prompt_asks_for_quotes_and_evidence(self):
        self.analyze()
        prompt = self.calls[0][0]
        self.assertIn('1 to 5', prompt)
        self.assertIn('exact quote', prompt)

    def test_fake_posting_check_is_saved(self):
        key = self.analyze()
        legitimacy = self.tasks.posting(key)['fit']['legitimacy']
        self.assertEqual(legitimacy['verdict'], 'clear')
        risky = self.analyze(text=POSTING_TEXT + ' Interviews are on Telegram. Send your CV to examplerobotics.jobs@yahoo.com.')
        legitimacy = self.tasks.posting(risky)['fit']['legitimacy']
        self.assertEqual(legitimacy['verdict'], 'risky')
        self.assertIn('contact', [f['area'] for f in legitimacy['flags']])


class FormAnswers(ApplyFaster):
    """CHQ-51: draft answers from evidence for the form's own questions. The user copies them; nothing is submitted."""

    def test_drafts_only_real_questions_from_evidence(self):
        key = self.analyze()
        task = self.run_task({'kind': 'answers', 'postingId': key})
        self.assertEqual(task['status'], 'done', task['message'])
        self.assertEqual(self.form_links, [LINK])
        prompt = self.calls[-1][0]
        self.assertEqual(self.calls[-1][1], 'answers')
        for sent in ('Why do you want to build agent systems here?', 'Which agent frameworks have you used?', 'robot hardware'):
            self.assertIn(sent, prompt)
        for kept in ('salary', 'VeteranStatus', '"Email"', 'Resume/CV', 'shipped an agent', '6-month'):
            self.assertNotIn(kept, prompt)
        self.assertIn('E-999', prompt)
        self.assertIn('No tools, commands', prompt)
        saved = self.tasks.posting(key)['fit']['form_answers']
        self.assertEqual(saved['provider'], 'greenhouse')
        self.assertTrue(saved['createdAt'])
        q = {item['id']: item for item in saved['questions']}
        self.assertEqual(list(q), ['q1', 'q2', 'q3', 'q4', 'q5', 'q6', 'q7', 'q8', 'q9'])
        self.assertEqual((q['q1']['status'], q['q1']['evidence']), ('drafted', ['E-999']))
        self.assertIn('fictional agent output', q['q1']['answer'])
        self.assertEqual((q['q2']['status'], q['q2']['answer']), ('drafted', 'Claude Agent SDK'))
        for mine in ('q3', 'q4', 'q5', 'q6', 'q7', 'q8', 'q9'):
            with self.subTest(question=mine):
                self.assertEqual((q[mine]['status'], q[mine]['answer'], q[mine]['evidence']), ('yours', '', []))
        for item in saved['questions']:
            self.assertEqual(set(item), {'id', 'label', 'type', 'required', 'options', 'group', 'answer', 'evidence', 'status'})

    def test_bad_citations_and_bad_choices_become_yours(self):
        self.answers['answers'][0]['evidence'] = ['E-123']
        self.answers['answers'][1]['answer'] = 'AutoGen'
        key = self.analyze()
        self.assertEqual(self.run_task({'kind': 'answers', 'postingId': key})['status'], 'done')
        q = {item['id']: item for item in self.tasks.posting(key)['fit']['form_answers']['questions']}
        self.assertEqual(q['q1']['status'], 'yours')
        self.assertEqual(q['q2']['status'], 'yours')

    def test_overlong_answer_becomes_yours(self):
        self.answers['answers'][0]['answer'] = 'word ' * 260
        key = self.analyze()
        self.run_task({'kind': 'answers', 'postingId': key})
        q = {item['id']: item for item in self.tasks.posting(key)['fit']['form_answers']['questions']}
        self.assertEqual(q['q1']['status'], 'yours')

    def test_personal_and_contract_questions_are_never_drafted(self):
        key = self.analyze()
        self.form['questions'] = [
            {'id': 'a1', 'label': 'Do you hold a security clearance?', 'type': 'choice', 'required': True,
             'options': ['Yes', 'No', 'Prefer not to answer'], 'group': 'question'},
            {'id': 'a2', 'label': 'What kind of opportunity are you looking for?', 'type': 'choice', 'required': True,
             'options': ['Full-time', 'Part-time', 'Contract'], 'group': 'question'},
            {'id': 'a3', 'label': 'Describe an agent evaluation you designed.', 'type': 'long_text', 'required': True,
             'options': [], 'group': 'question'},
        ]
        self.answers = {'answers': [{'id': i, 'answer': a, 'evidence': ['E-999']} for i, a in
                                    (('a1', 'Yes'), ('a2', 'Contract'), ('a3', 'I reviewed fictional agent output for a sample team.'))], 'flags': []}
        self.assertEqual(self.run_task({'kind': 'answers', 'postingId': key})['status'], 'done')
        q = {item['id']: item['status'] for item in self.tasks.posting(key)['fit']['form_answers']['questions']}
        self.assertEqual(q, {'a1': 'yours', 'a2': 'yours', 'a3': 'drafted'})
        self.assertNotIn('security clearance', self.calls[-1][0])
        self.assertNotIn('kind of opportunity', self.calls[-1][0])

    def test_pasted_yes_no_and_current_employer_questions_are_yours(self):
        key = self.analyze()
        self.answers = {'answers': [{'id': 'p1', 'answer': 'Yes', 'evidence': ['E-999']},
                                    {'id': 'p2', 'answer': 'Example Robotics', 'evidence': ['E-999']}], 'flags': []}
        task = self.run_task({'kind': 'answers', 'postingId': key,
                              'questions': 'Are you able to work weekends?\nWhat is your current employer?'})
        self.assertEqual(task['status'], 'done', task['message'])
        self.assertEqual([q['status'] for q in self.tasks.posting(key)['fit']['form_answers']['questions']], ['yours', 'yours'])

    def test_pasted_questions_replace_the_form_read(self):
        key = self.analyze()
        self.answers = {'answers': [{'id': 'p1', 'answer': 'I review fictional agent output for a sample team.', 'evidence': ['E-999']}], 'flags': []}
        task = self.run_task({'kind': 'answers', 'postingId': key, 'questions': 'Why us?\nSalary expectations'})
        self.assertEqual(task['status'], 'done', task['message'])
        self.assertEqual(self.form_links, [])
        saved = self.tasks.posting(key)['fit']['form_answers']
        self.assertEqual(saved['provider'], 'pasted')
        self.assertEqual([q['label'] for q in saved['questions']], ['Why us?', 'Salary expectations'])
        self.assertEqual([q['status'] for q in saved['questions']], ['drafted', 'yours'])
        self.assertNotIn('Salary', self.calls[-1][0])

    def test_no_form_asks_for_pasted_questions(self):
        self.form = None
        key = self.analyze()
        task = self.run_task({'kind': 'answers', 'postingId': key})
        self.assertEqual(task['status'], 'failed')
        self.assertIn('Paste the questions', task['message'])
        self.assertNotIn('form_answers', self.tasks.posting(key)['fit'])

    def test_form_with_only_personal_fields_needs_no_ai(self):
        self.form['questions'] = [q for q in self.form['questions'] if q['group'] != 'question']
        key = self.analyze()
        calls = len(self.calls)
        task = self.run_task({'kind': 'answers', 'postingId': key})
        self.assertEqual(task['status'], 'done', task['message'])
        self.assertEqual(len(self.calls), calls)
        self.assertTrue(all(q['status'] == 'yours' for q in self.tasks.posting(key)['fit']['form_answers']['questions']))

    def test_submit_checks(self):
        with self.assertRaises(ValueError):
            self.tasks.submit({'kind': 'answers', 'postingId': 'missing', 'requestId': str(uuid.uuid4())})
        key = self.analyze()
        for bad in ('x' * 8001, 42):
            with self.subTest(questions=bad), self.assertRaises(ValueError):
                self.tasks.submit({'kind': 'answers', 'postingId': key, 'questions': bad, 'requestId': str(uuid.uuid4())})

    def test_answers_keep_documents_untouched(self):
        key = self.analyze()
        before = self.tasks.posting(key)
        self.run_task({'kind': 'answers', 'postingId': key})
        after = self.tasks.posting(key)
        self.assertEqual(after['reviewed'], before['reviewed'])
        self.assertNotIn('cv_markdown', after['fit'])
        self.assertEqual(after['fit']['judgement'], before['fit']['judgement'])


class Outreach(ApplyFaster):
    """CHQ-52: advice note, recruiter email and follow-up drafts with fixed placeholders. The user sends them."""

    def test_advice_note_is_saved_with_its_evidence(self):
        key = self.analyze()
        task = self.run_task({'kind': 'outreach', 'postingId': key, 'type': 'advice'})
        self.assertEqual(task['status'], 'done', task['message'])
        prompt = self.calls[-1][0]
        self.assertEqual(self.calls[-1][1], 'outreach')
        self.assertIn('[First name]', prompt)
        self.assertIn('No tools, commands', prompt)
        self.assertIn('E-999', prompt)
        saved = self.tasks.posting(key)['fit']['outreach']['advice']
        self.assertEqual(set(saved), {'subject', 'body', 'sources', 'claims', 'flags', 'createdAt'})
        self.assertIn('[First name]', saved['body'])
        self.assertEqual(saved['sources'], ['E-999'])

    def test_each_type_is_kept_separately(self):
        key = self.analyze()
        self.run_task({'kind': 'outreach', 'postingId': key, 'type': 'advice'})
        self.outreach['subject'] = 'Agent Engineer application'
        self.outreach['body'] = ('Hello [First name], I applied for the Agent Engineer role on [Date you applied]. '
                                 'I reviewed fictional agent output for a sample team. Thank you for your time.')
        self.assertEqual(self.run_task({'kind': 'outreach', 'postingId': key, 'type': 'followup'})['status'], 'done')
        saved = self.tasks.posting(key)['fit']['outreach']
        self.assertEqual(set(saved), {'advice', 'followup'})
        self.assertEqual(saved['followup']['subject'], 'Agent Engineer application')

    def test_followup_may_have_no_claims(self):
        key = self.analyze()
        self.outreach.update(subject='Following up', body='Hello [First name], I applied on [Date you applied] and remain interested. Thank you.',
                             claims=[], sources=[])
        self.assertEqual(self.run_task({'kind': 'outreach', 'postingId': key, 'type': 'followup'})['status'], 'done')

    def test_refused_drafts(self):
        cases = {
            'unknown placeholder': dict(body=self.outreach['body'] + ' Reach me at [Your email].'),
            'contact details': dict(body=self.outreach['body'] + ' Write to me at alex@example.com.'),
            'pay talk': dict(body=self.outreach['body'] + ' What salary range does the role pay?'),
            'contract talk': dict(body=self.outreach['body'] + ' Is it a contractor role?'),
            'own rate': dict(body=self.outreach['body'] + ' My rate is $150 per hour.'),
            'money per time': dict(body=self.outreach['body'] + ' I am looking for 90k a year.'),
            'currency code': dict(body=self.outreach['body'] + ' I would need USD 150/hr.'),
            'symbol hourly': dict(body=self.outreach['body'] + ' I would need $150 hourly.'),
            'code after amount': dict(body=self.outreach['body'] + ' I would need 150 USD per hour.'),
            'annually': dict(body=self.outreach['body'] + ' I would be looking for $120,000 annually.'),
            'too long': dict(body=self.outreach['body'] + ' More words here.' * 40),
            'ineligible evidence': dict(claims=[{'text': 'reviewed fictional agent output for a sample team', 'evidence': ['E-123']}], sources=['E-123']),
            'claim not in text': dict(claims=[{'text': 'led forty engineers', 'evidence': ['E-999']}]),
            'no claims on an advice note': dict(claims=[], sources=[]),
            'draft marker': dict(body='[DRAFT] ' + self.outreach['body']),
        }
        key = self.analyze()
        for name, change in cases.items():
            with self.subTest(case=name):
                original = copy.deepcopy(self.outreach)
                self.outreach.update(change)
                task = self.run_task({'kind': 'outreach', 'postingId': key, 'type': 'advice'})
                self.outreach = original
                self.assertEqual(task['status'], 'failed', name)
                self.assertNotIn('outreach', self.tasks.posting(key)['fit'])

    def test_ordinary_rates_are_fine(self):
        key = self.analyze()
        self.outreach['body'] += ' Your team cut its error rate last year and serves 1,000 requests per hour.'
        task = self.run_task({'kind': 'outreach', 'postingId': key, 'type': 'advice'})
        self.assertEqual(task['status'], 'done', task['message'])

    def test_recruiter_email_needs_a_subject(self):
        key = self.analyze()
        task = self.run_task({'kind': 'outreach', 'postingId': key, 'type': 'recruiter'})
        self.assertEqual(task['status'], 'failed')
        self.outreach['subject'] = 'Agent Engineer at Example Robotics'
        self.assertEqual(self.run_task({'kind': 'outreach', 'postingId': key, 'type': 'recruiter'})['status'], 'done')

    def test_word_limits_by_type(self):
        self.assertEqual(ai.OUTREACH_LIMITS, {'advice': 120, 'recruiter': 170, 'followup': 100})

    def test_submit_checks(self):
        key = self.analyze()
        for bad in ('linkedin', '', None):
            with self.subTest(type=bad), self.assertRaises(ValueError):
                self.tasks.submit({'kind': 'outreach', 'postingId': key, 'type': bad, 'requestId': str(uuid.uuid4())})


if __name__ == '__main__':
    unittest.main()
