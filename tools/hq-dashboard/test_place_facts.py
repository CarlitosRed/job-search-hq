"""Country evidence in posting locations and titles."""
import importlib.util
from pathlib import Path
import unittest


HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('place_daily_search_test', HERE / 'daily_search.py')
search = importlib.util.module_from_spec(spec)
spec.loader.exec_module(search)


def profile(home='Uruguay', authorized=()):
    return {'work_rules': dict(home_country=home, authorized_countries=list(authorized),
                               sponsorship_needed=False, remote_regions=[])}


def posting(location, title='Data Analyst', *, remote=False):
    return dict(place_text=location, title=title, remote=remote, description='')


class PlaceFactsTests(unittest.TestCase):
    def test_home_country_code(self):
        for location in ('Montevideo, UY', 'Punta del Este, UY', 'UY'):
            with self.subTest(location=location):
                self.assertEqual(search.place_facts(profile(), posting(location)), ('ok', location))

    def test_code_for_another_country_does_not_match(self):
        self.assertEqual(search.place_facts(profile(), posting('Lima, PY'))[0], 'check')
        self.assertEqual(search.place_facts(profile('Paraguay'), posting('Asuncion, PY'))[0], 'ok')

    def test_us_state_and_canadian_province_codes_never_count_as_countries(self):
        cases = [('Denver, CO', 'Colombia'), ('San Jose, CA', 'Canada'), ('Pittsburgh, PA', 'Panama'),
                 ('Indianapolis, IN', 'India'), ('Lima, PE', 'Peru'), ('St. Johns, NL', 'Netherlands')]
        for location, country in cases:
            with self.subTest(location=location):
                self.assertEqual(search.place_facts(profile(country), posting(location))[0], 'check')

    def test_country_in_title(self):
        job = posting('Montevideo', 'Data Analyst (Hybrid - Uruguay)')
        self.assertEqual(search.place_facts(profile(), job), ('ok', job['title']))

    def test_authorized_country_by_code(self):
        job = posting('Asuncion, PY')
        self.assertEqual(search.place_facts(profile(), job)[0], 'check')
        self.assertEqual(search.place_facts(profile(authorized=('Paraguay',)), job)[0], 'ok')

    def test_title_country_requires_permission(self):
        job = posting('City office', 'Analyst - Mexico')
        self.assertEqual(search.place_facts(profile(), job)[0], 'check')
        self.assertEqual(search.place_facts(profile('Mexico'), job)[0], 'ok')

    def test_home_country_by_code_or_title_skips_the_sponsorship_refusal(self):
        rules = profile(authorized=('Uruguay',))
        rules['work_rules']['sponsorship_needed'] = True
        for job in (posting('Montevideo, UY'), posting('Montevideo', 'Analyst - Uruguay')):
            job['description'] = 'We offer no visa sponsorship for this role.'
            with self.subTest(job=job['place_text']):
                self.assertEqual(search.place_facts(rules, job)[0], 'ok')

    def test_only_exact_uppercase_final_segment_counts(self):
        for location in ('Montevideo, UY, Hybrid', 'Montevideo, uy', 'Montevideo, UY.', 'Montevideo UY'):
            with self.subTest(location=location):
                self.assertEqual(search.place_facts(profile(), posting(location))[0], 'check')
        self.assertEqual(search.place_facts(profile(), posting('Montevideo,  UY  '))[0], 'ok')

    def test_discovery_preserves_title_and_trailing_code(self):
        for job in (posting('Montevideo, UY', remote=True), posting('Montevideo', 'Analyst - Uruguay', remote=True)):
            with self.subTest(job=job):
                self.assertEqual(search.place_facts(profile(), search.discovery.place_input(profile(), job))[0], 'ok')

    def test_tracker_judge_uses_posting_title(self):
        spec = importlib.util.spec_from_file_location('place_judge_test', HERE.parent / 'tracker' / 'judge.py')
        judge = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(judge)
        job = judge.place_input(dict(place='Montevideo', title='Analyst - Uruguay', description=''))
        self.assertEqual(search.place_facts(profile(), job)[0], 'ok')


if __name__ == '__main__':
    unittest.main()
