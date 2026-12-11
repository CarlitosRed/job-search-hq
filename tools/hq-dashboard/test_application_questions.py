"""CHQ-51: read the public application questions from Greenhouse, Ashby and Lever. Fictional fixtures only;
shapes copied from the providers' public responses (checked 2026-12-09). Nothing here submits a form.
"""
import html
import importlib.util
import json
from pathlib import Path
import unittest

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('hq_application_questions', HERE / 'application_questions.py')
aq = importlib.util.module_from_spec(spec)
spec.loader.exec_module(aq)

GROUPS = ('question', 'details', 'pay', 'eeo', 'file')
TYPES = ('text', 'long_text', 'choice', 'multi_choice', 'yes_no', 'file', 'other')

GREENHOUSE = {
    'id': 123, 'title': 'Agent Engineer', 'company_name': 'Example Robotics',
    'questions': [
        {'label': 'First Name', 'required': True, 'description': None, 'fields': [{'name': 'first_name', 'type': 'input_text', 'values': []}]},
        {'label': 'Email', 'required': True, 'description': None, 'fields': [{'name': 'email', 'type': 'input_text', 'values': []}]},
        {'label': 'Resume/CV', 'required': True, 'description': None, 'fields': [
            {'name': 'resume', 'type': 'input_file', 'values': []}, {'name': 'resume_text', 'type': 'textarea', 'values': []}]},
        {'label': 'Why do you want to build agent systems at Example Robotics?', 'required': True, 'description': None,
         'fields': [{'name': 'question_1001', 'type': 'textarea', 'values': []}]},
        {'label': 'Which agent frameworks have you used?', 'required': False, 'description': None,
         'fields': [{'name': 'question_1002', 'type': 'multi_value_multi_select', 'values': [
             {'label': 'LangGraph', 'value': 1}, {'label': 'Claude Agent SDK', 'value': 2}, {'label': 'None', 'value': 3}]}]},
        {'label': 'What is your current country of residence?', 'required': True, 'description': None,
         'fields': [{'name': 'question_1003', 'type': 'multi_value_single_select', 'values': [
             {'label': 'Portugal', 'value': 10}, {'label': 'Spain', 'value': 11}]}]},
        {'label': 'Will you now or in the future require visa sponsorship?', 'required': True, 'description': None,
         'fields': [{'name': 'question_1004', 'type': 'boolean', 'values': [{'label': 'Yes', 'value': 1}, {'label': 'No', 'value': 0}]}]},
        {'label': 'What are your salary expectations?', 'required': False, 'description': None,
         'fields': [{'name': 'question_1005', 'type': 'input_text', 'values': []}]},
    ],
    'location_questions': [],
    'compliance': [{'type': 'eeoc', 'questions': [{'required': False, 'label': 'VeteranStatus', 'fields': [
        {'name': 'veteran_status', 'type': 'multi_value_single_select', 'values': [{'label': "I don't wish to answer", 'value': '3'}]}]}]}],
    'demographic_questions': None,
}


def ashby_field(title, kind, required, values=None):
    field = {'id': 'f-' + title[:6], 'path': '_systemfield_x', 'title': title, 'type': kind, 'isNullable': not required}
    if values is not None:
        field['selectableValues'] = [{'label': v, 'value': v} for v in values]
    return {'id': 'e-' + title[:6], 'field': field, 'isRequired': required}


ASHBY = {'data': {'jobPosting': {'id': 'job-1', 'title': 'Agent Engineer', 'applicationForm': {'sections': [{'title': '', 'fieldEntries': [
    ashby_field('Name', 'String', True),
    ashby_field('Email', 'Email', True),
    ashby_field('Resume', 'File', False),
    ashby_field('LinkedIn Profile', 'String', True),
    ashby_field('Which country do you intend to work from?', 'Location', True),
    ashby_field('Will you now or in the future require sponsorship for employment visa status?', 'Boolean', True),
    ashby_field("What is something you've built that you're proud of?", 'LongText', True),
    ashby_field('How many years have you reviewed AI agent output?', 'ValueSelect', False, ['0-1', '2-4', '5+']),
]}]}}}}

LEVER_CARD = {'text': 'Additional questions', 'fields': [
    {'type': 'multiple-choice', 'text': 'Have you shipped an AI agent to production?', 'required': True, 'id': 'c1',
     'options': [{'text': 'Yes'}, {'text': 'No'}]},
    {'type': 'textarea', 'text': 'Tell us about an agent evaluation you designed.', 'required': False, 'id': 'c2'},
    {'type': 'multiple-select', 'text': 'Are you eligible to work in Portugal?', 'required': True, 'id': 'c3',
     'options': [{'text': 'Yes'}, {'text': 'No'}]},
]}
LEVER_HTML = ('<html><body><form><div class="application-question"><div class="application-label">Full name</div>'
              '<input name="name" required></div>'
              '<input type="hidden" name="cards[11111111-2222-3333-4444-555555555555][baseTemplate]" value="'
              + html.escape(json.dumps(LEVER_CARD), quote=True) + '">'
              '<input type="hidden" name="surveysResponses[aaaa][baseTemplate]" value="'
              + html.escape(json.dumps({'text': 'Voluntary survey', 'fields': [{'type': 'multiple-choice', 'text': 'Gender', 'required': False,
                                                                                    'options': [{'text': 'Decline'}]}]}), quote=True) + '">'
              '</form></body></html>')


def by_label(questions):
    return {q['label']: q for q in questions}


class Shape(unittest.TestCase):
    def assert_questions(self, questions):
        self.assertTrue(questions)
        ids = [q['id'] for q in questions]
        self.assertEqual(len(ids), len(set(ids)), 'question ids must be unique')
        for q in questions:
            self.assertEqual(set(q), {'id', 'label', 'type', 'required', 'options', 'group'})
            self.assertIsInstance(q['id'], str)
            self.assertTrue(q['label'].strip())
            self.assertIn(q['type'], TYPES)
            self.assertIn(q['group'], GROUPS)
            self.assertIsInstance(q['required'], bool)
            self.assertIsInstance(q['options'], list)


class Greenhouse(Shape):
    def test_parse(self):
        questions = aq.parse_greenhouse(GREENHOUSE)
        self.assert_questions(questions)
        q = by_label(questions)
        self.assertEqual(q['First Name']['group'], 'details')
        self.assertEqual(q['Email']['group'], 'details')
        self.assertEqual(q['Resume/CV']['group'], 'file')
        why = q['Why do you want to build agent systems at Example Robotics?']
        self.assertEqual((why['group'], why['type'], why['required']), ('question', 'long_text', True))
        tools = q['Which agent frameworks have you used?']
        self.assertEqual((tools['group'], tools['type']), ('question', 'multi_choice'))
        self.assertEqual(tools['options'], ['LangGraph', 'Claude Agent SDK', 'None'])
        self.assertEqual(q['What is your current country of residence?']['group'], 'details')
        self.assertEqual(q['Will you now or in the future require visa sponsorship?']['group'], 'details')
        self.assertEqual(q['What are your salary expectations?']['group'], 'pay')
        self.assertEqual(q['VeteranStatus']['group'], 'eeo')

    def test_bad_data_gives_empty_list(self):
        for data in (None, [], {}, {'questions': 'x'}, {'questions': [None, {'label': ''}]}):
            with self.subTest(data=data):
                self.assertEqual(aq.parse_greenhouse(data), [])


class Ashby(Shape):
    def test_parse(self):
        questions = aq.parse_ashby(ASHBY)
        self.assert_questions(questions)
        q = by_label(questions)
        self.assertEqual(q['Name']['group'], 'details')
        self.assertEqual(q['LinkedIn Profile']['group'], 'details')
        self.assertEqual(q['Resume']['group'], 'file')
        self.assertEqual(q['Which country do you intend to work from?']['group'], 'details')
        self.assertEqual(q['Will you now or in the future require sponsorship for employment visa status?']['group'], 'details')
        built = q["What is something you've built that you're proud of?"]
        self.assertEqual((built['group'], built['type'], built['required']), ('question', 'long_text', True))
        years = q['How many years have you reviewed AI agent output?']
        self.assertEqual((years['type'], years['options']), ('choice', ['0-1', '2-4', '5+']))

    def test_errors_give_empty_list(self):
        self.assertEqual(aq.parse_ashby({'errors': [{'message': 'nope'}]}), [])
        self.assertEqual(aq.parse_ashby({'data': {'jobPosting': None}}), [])


class Lever(Shape):
    def test_parse(self):
        questions = aq.parse_lever(LEVER_HTML)
        self.assert_questions(questions)
        q = by_label(questions)
        shipped = q['Have you shipped an AI agent to production?']
        self.assertEqual((shipped['group'], shipped['type'], shipped['options'], shipped['required']), ('question', 'yes_no', ['Yes', 'No'], True))
        self.assertEqual(q['Tell us about an agent evaluation you designed.']['type'], 'long_text')
        self.assertEqual(q['Are you eligible to work in Portugal?']['group'], 'details')
        self.assertEqual(q['Gender']['group'], 'eeo')

    def test_page_without_cards(self):
        self.assertEqual(aq.parse_lever('<html><body>No form</body></html>'), [])


class Pasted(Shape):
    def test_one_question_per_line(self):
        questions = aq.parse_pasted('Why us?\n\n  What is your notice period?  \nSalary expectations\n* Describe an agent you reviewed.\n')
        self.assert_questions(questions)
        labels = [q['label'] for q in questions]
        self.assertEqual(labels, ['Why us?', 'What is your notice period?', 'Salary expectations', 'Describe an agent you reviewed.'])
        self.assertEqual(by_label(questions)['Salary expectations']['group'], 'pay')
        self.assertEqual(by_label(questions)['Why us?']['type'], 'long_text')

    def test_limits(self):
        self.assertEqual(aq.parse_pasted(''), [])
        self.assertEqual(len(aq.parse_pasted('\n'.join(f'Question {i}?' for i in range(80)))), 40)


class Classify(unittest.TestCase):
    def test_groups(self):
        cases = {
            'question': ['Why this role?', 'Describe a time you debugged an agent loop.', 'Which tools have you used?'],
            'details': ['Phone', 'Full name', 'Preferred name', 'Website', 'GitHub URL', 'Current location', 'Are you legally authorized to work in Portugal?',
                        'Notice period', 'Earliest start date', 'How did you hear about us?'],
            'pay': ['Desired compensation', 'Expected salary (EUR)', 'What hourly rate do you expect?', 'Contract type preference'],
            'eeo': ['Gender', 'Race / Ethnicity', 'Disability status', 'Veteran status', 'Sexual orientation', 'Pronouns'],
        }
        for group, labels in cases.items():
            for label in labels:
                with self.subTest(label=label):
                    self.assertEqual(aq.classify(label, 'text'), group)
        self.assertEqual(aq.classify('Cover letter', 'file'), 'file')
        for label in ('Are you open to a 6-month contract?', 'What employment type do you prefer?'):
            with self.subTest(label=label):
                self.assertEqual(aq.classify(label, 'choice'), 'pay')

    def test_past_work_and_location_wording(self):
        for label in ('Have you worked for Northwind Labs before?', 'Have you ever worked for our company?',
                      'Have you previously interviewed with us?', 'Where are you located?',
                      'Are you currently located in Portugal?', 'Are you a former employee?',
                      'Have you ever been employed by Northwind Labs?', 'Where are you physically based?',
                      'Do you live in the United States?', 'Are you currently working for Example Robotics?', 'When can you start?'):
            with self.subTest(label=label):
                self.assertEqual(aq.classify(label, 'text'), 'details')
        for label in ('Describe a defect you located in production.', 'Describe a project you previously led.',
                      'Describe a project you worked on before joining your current team.', 'Have you worked with Python?'):
            with self.subTest(label=label):
                self.assertEqual(aq.classify(label, 'long_text'), 'question')


class FormSource(unittest.TestCase):
    def test_greenhouse(self):
        for link in ('https://boards.greenhouse.io/examplerobotics/jobs/123', 'https://job-boards.greenhouse.io/examplerobotics/jobs/123?gh_src=x'):
            with self.subTest(link=link):
                source = aq.form_source(link)
                self.assertEqual(source['provider'], 'greenhouse')
                self.assertEqual(source['url'], 'https://boards-api.greenhouse.io/v1/boards/examplerobotics/jobs/123?questions=true')
                self.assertIsNone(source['body'])

    def test_ashby(self):
        job = '7458d4e9-da2e-47bd-98cb-adfda43d42b2'
        for link in (f'https://jobs.ashbyhq.com/examplerobotics/{job}', f'https://jobs.ashbyhq.com/examplerobotics/{job}/application'):
            with self.subTest(link=link):
                source = aq.form_source(link)
                self.assertEqual(source['provider'], 'ashby')
                self.assertEqual(source['url'], 'https://jobs.ashbyhq.com/api/non-user-graphql?op=ApiJobPosting')
                self.assertEqual(source['body']['variables'], {'organizationHostedJobsPageName': 'examplerobotics', 'jobPostingId': job})
                self.assertIn('applicationForm', source['body']['query'])

    def test_lever(self):
        for link in ('https://jobs.lever.co/examplerobotics/abc-123', 'https://jobs.lever.co/examplerobotics/abc-123/apply'):
            with self.subTest(link=link):
                source = aq.form_source(link)
                self.assertEqual(source['provider'], 'lever')
                self.assertEqual(source['url'], 'https://jobs.lever.co/examplerobotics/abc-123/apply')

    def test_unknown(self):
        for link in ('', 'https://example.com/jobs/1', 'javascript:alert(1)', 'https://boards.greenhouse.io.evil.example/x/jobs/1'):
            with self.subTest(link=link):
                self.assertIsNone(aq.form_source(link))


class ReadForm(unittest.TestCase):
    def test_reads_through_the_injected_fetch(self):
        calls = []

        def fetch(url, body=None):
            calls.append((url, body))
            return json.dumps(GREENHOUSE)
        form = aq.read_form('https://boards.greenhouse.io/examplerobotics/jobs/123', fetch=fetch)
        self.assertEqual(form['provider'], 'greenhouse')
        self.assertTrue(any(q['group'] == 'question' for q in form['questions']))
        self.assertEqual(calls[0][0], 'https://boards-api.greenhouse.io/v1/boards/examplerobotics/jobs/123?questions=true')

    def test_ashby_posts_the_query(self):
        seen = []

        def fetch(url, body=None):
            seen.append(body)
            return json.dumps(ASHBY)
        form = aq.read_form('https://jobs.ashbyhq.com/examplerobotics/7458d4e9-da2e-47bd-98cb-adfda43d42b2', fetch=fetch)
        self.assertEqual(form['provider'], 'ashby')
        self.assertIsInstance(seen[0], dict)

    def test_failures_give_none(self):
        self.assertIsNone(aq.read_form('https://example.com/jobs/1', fetch=lambda url, body=None: '{}'))
        self.assertIsNone(aq.read_form('https://boards.greenhouse.io/x/jobs/1', fetch=lambda url, body=None: None))
        self.assertIsNone(aq.read_form('https://boards.greenhouse.io/x/jobs/1', fetch=lambda url, body=None: 'not json'))

        def boom(url, body=None):
            raise OSError('offline')
        self.assertIsNone(aq.read_form('https://boards.greenhouse.io/x/jobs/1', fetch=boom))


if __name__ == '__main__':
    unittest.main()
