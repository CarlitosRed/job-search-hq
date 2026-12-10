"""CHQ-50: the fake-posting check is plain code, never AI. Fictional postings only.
"""
import importlib.util
from pathlib import Path
import unittest

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('hq_posting_check', HERE / 'posting_check.py')
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)

CLEAN_TEXT = ('Example Robotics is hiring an Agent Engineer to build and review AI agent systems. '
              'You will design evaluation pipelines and work with product teams. Apply through our careers page.')
CLEAN = dict(link='https://boards.greenhouse.io/examplerobotics/jobs/123', company='Example Robotics', text=CLEAN_TEXT)


def areas(result, level=None):
    return [flag['area'] for flag in result['flags'] if level is None or flag['level'] == level]


class PostingCheck(unittest.TestCase):
    def test_clean_posting_has_no_flags(self):
        result = check.check_posting(**CLEAN)
        self.assertEqual(result['verdict'], 'clear')
        self.assertEqual(result['label'], 'No red flags found')
        self.assertEqual(result['flags'], [])

    def test_result_shape(self):
        result = check.check_posting(link='http://198.51.100.7/job', company='', text='Earn money fast')
        self.assertEqual(set(result), {'verdict', 'label', 'flags'})
        for flag in result['flags']:
            self.assertEqual(set(flag), {'area', 'level', 'text'})
            self.assertIn(flag['area'], ('company', 'link', 'salary', 'contact'))
            self.assertIn(flag['level'], ('check', 'risky'))
            self.assertTrue(flag['text'].strip())
            self.assertNotRegex(flag['text'], r'E-\d{3}')

    def test_company_not_named(self):
        for company in ('', 'Unknown', '  '):
            with self.subTest(company=company):
                result = check.check_posting(**dict(CLEAN, company=company))
                self.assertIn('company', areas(result, 'check'))
                self.assertEqual(result['verdict'], 'check')

    def test_company_missing_from_text_and_link(self):
        result = check.check_posting(link='https://jobs.example.net/123', company='Northwind Labs', text=CLEAN_TEXT)
        self.assertIn('company', areas(result, 'check'))

    def test_company_in_link_only_is_fine(self):
        result = check.check_posting(link='https://jobs.lever.co/northwindlabs/abc', company='Northwind Labs', text=CLEAN_TEXT)
        self.assertNotIn('company', areas(result))

    def test_link_not_secure(self):
        result = check.check_posting(**dict(CLEAN, link='http://boards.greenhouse.io/examplerobotics/jobs/123'))
        self.assertIn('link', areas(result, 'check'))

    def test_link_ip_address_is_risky(self):
        result = check.check_posting(**dict(CLEAN, link='https://198.51.100.7/careers/agent'))
        self.assertIn('link', areas(result, 'risky'))
        self.assertEqual(result['verdict'], 'risky')
        self.assertEqual(result['label'], 'Looks risky: check before applying')

    def test_short_link_hides_the_site(self):
        for link in ('https://bit.ly/3abcde', 'https://tinyurl.com/abc123'):
            with self.subTest(link=link):
                self.assertIn('link', areas(check.check_posting(**dict(CLEAN, link=link)), 'check'))

    def test_free_site_or_form_is_risky(self):
        for link in ('https://forms.gle/abc123', 'https://docs.google.com/forms/d/e/abc/viewform',
                     'https://examplerobotics.wixsite.com/jobs', 'https://examplerobotics.blogspot.com/2026/12/jobs.html'):
            with self.subTest(link=link):
                self.assertIn('link', areas(check.check_posting(**dict(CLEAN, link=link)), 'risky'))

    def test_no_link_is_a_check(self):
        result = check.check_posting(**dict(CLEAN, link=''))
        self.assertIn('link', areas(result, 'check'))

    def test_big_pay_with_no_experience(self):
        text = CLEAN_TEXT + ' No experience needed! Earn $5,000 per week from home.'
        self.assertIn('salary', areas(check.check_posting(**dict(CLEAN, text=text)), 'risky'))

    def test_ordinary_salary_range_is_fine(self):
        text = CLEAN_TEXT + ' The salary range for this role is $120,000 to $150,000 per year, plus benefits.'
        self.assertEqual(check.check_posting(**dict(CLEAN, text=text))['flags'], [])

    def test_fees_and_checks_are_risky(self):
        for extra in ('A small training fee of $99 is required.', 'You must purchase your equipment and we reimburse you.',
                      'We will send you a check to deposit for your home office.', 'Payment by gift card.'):
            with self.subTest(extra=extra):
                self.assertIn('salary', areas(check.check_posting(**dict(CLEAN, text=CLEAN_TEXT + ' ' + extra)), 'risky'))

    def test_personal_email_contact(self):
        for domain in ('yahoo.com', 'outlook.com', 'proton.me'):
            with self.subTest(domain=domain):
                text = CLEAN_TEXT + f' Send your CV to examplerobotics.hiring@{domain} today.'
                result = check.check_posting(**dict(CLEAN, text=text))
                self.assertIn('contact', areas(result, 'risky'))
                self.assertEqual(areas(result).count('contact'), 1)

    def test_email_off_the_company_domain_is_a_check(self):
        text = CLEAN_TEXT + ' Send your CV to hiring@talent-desk.example.org today.'
        result = check.check_posting(**dict(CLEAN, text=text))
        self.assertEqual([(f['area'], f['level']) for f in result['flags']], [('contact', 'check')])

    def test_company_email_is_fine(self):
        text = CLEAN_TEXT + ' Questions? Write to talent@examplerobotics.com.'
        self.assertEqual(check.check_posting(**dict(CLEAN, text=text))['flags'], [])

    def test_chat_app_interview(self):
        for app in ('Telegram', 'WhatsApp', 'Signal'):
            with self.subTest(app=app):
                text = CLEAN_TEXT + f' Interviews are held on {app}; add our recruiter.'
                self.assertIn('contact', areas(check.check_posting(**dict(CLEAN, text=text)), 'risky'))

    def test_email_domain_needs_the_company_as_its_own_name(self):
        for email in ('hiring@examplerobotics-careers.example.net', 'jobs@examplerobotics.careers-portal.example'):
            with self.subTest(email=email):
                result = check.check_posting(link='https://careers.example.org/1', company='Example Robotics',
                                             text=CLEAN_TEXT + f' Write to {email}.')
                self.assertIn(('contact', 'check'), [(f['area'], f['level']) for f in result['flags']])
        result = check.check_posting(link='https://careers.example.org/1', company='Mail', text='Mail is hiring. Write to hiring@megamail.com.')
        self.assertIn('contact', areas(result))

    def test_messaging_app_links(self):
        for extra in ('Apply here: https://wa.me/15550102020', 'Message our recruiter at https://t.me/northwindrecruiting'):
            with self.subTest(extra=extra):
                self.assertIn('contact', areas(check.check_posting(**dict(CLEAN, text=CLEAN_TEXT + ' ' + extra)), 'risky'))

    def test_job_board_domains_do_not_verify_an_email(self):
        for host in ('www.indeed.com', 'www.linkedin.com'):
            with self.subTest(host=host):
                board = host.split('.', 1)[1]
                result = check.check_posting(link=f'https://{host}/viewjob?jk=123', company='Example Robotics',
                                             text=f'Example Robotics is hiring. To apply, send your CV to hiring@{board}.')
                self.assertIn('contact', areas(result))

    def test_shared_job_platforms_and_lookalikes_do_not_verify_an_email(self):
        result = check.check_posting(link='https://northwind.wd1.myworkdayjobs.com/Careers/job/42', company='Northwind Labs',
                                     text='Northwind Labs is hiring. Write to hiring@someothercompany.myworkdayjobs.com.')
        self.assertIn('contact', areas(result))
        result = check.check_posting(link='https://careers.example.org/1', company='Example Robotics',
                                     text='Example Robotics is hiring. Write to hiring@example-robotics.net.')
        self.assertIn('contact', areas(result))

    def test_email_on_the_link_domain_is_fine(self):
        result = check.check_posting(link='https://careers.northwind.example/jobs/1', company='Northwind Labs',
                                     text='Northwind Labs is hiring. Write to talent@northwind.example.')
        self.assertNotIn('contact', areas(result))

    def test_chat_app_instructions_only(self):
        risky = CLEAN_TEXT + ' Send your resume via WhatsApp.'
        self.assertIn('contact', areas(check.check_posting(**dict(CLEAN, text=risky)), 'risky'))
        for work in (' Our recruiter will contact you after you apply; you will build WhatsApp integrations.',
                     ' In this role, you will build WhatsApp chat integrations.'):
            with self.subTest(work=work):
                self.assertNotIn('contact', areas(check.check_posting(**dict(CLEAN, text=CLEAN_TEXT + work))))
        self.assertIn('contact', areas(check.check_posting(**dict(CLEAN, text=CLEAN_TEXT + ' Contact our recruiter on the Signal app.')), 'risky'))

    def test_asks_for_bank_or_id_details(self):
        for extra in ('Send your bank account details to get started.', 'Include your social security number with the application.'):
            with self.subTest(extra=extra):
                self.assertIn('contact', areas(check.check_posting(**dict(CLEAN, text=CLEAN_TEXT + ' ' + extra)), 'risky'))

    def test_check_label(self):
        result = check.check_posting(**dict(CLEAN, company=''))
        self.assertEqual(result['label'], 'Check these before applying')

    def test_blank_inputs_never_crash(self):
        result = check.check_posting()
        self.assertEqual(result['verdict'], 'check')


if __name__ == '__main__':
    unittest.main()
