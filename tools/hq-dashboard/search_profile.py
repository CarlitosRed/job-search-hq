"""Read and check the portable, version-one search profile.

Daily Workday searches use the profile's home and authorized countries.
Set newest_first to false on a Workday company to read past the date cutoff.
"""
import argparse
from copy import deepcopy
from datetime import date
from functools import cache
import importlib.util
import json
from pathlib import Path
import re


DEFAULTS = {'daily_land_limit': 30, 'judge_budget': 20,
            'max_per_company': 3, 'wild_cards': 3}
WORKDAY_DEFAULTS = {'workday_page_pause_seconds': 1.5,
                    'workday_board_budget_seconds': 360,
                    'workday_run_budget_seconds': 1500}
PROVIDERS = ('greenhouse', 'lever', 'ashby', 'workday')
SEARCH_SOURCES = ('workable_search', 'himalayas', 'jobicy')


@cache
def preferences():
    spec = importlib.util.spec_from_file_location('profile_preferences', Path(__file__).with_name('user_prefs.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def starter_profile(profile):
    """Seed a profile during setup. Loading an existing file does not seed it."""
    profile = deepcopy(profile)
    prefs = preferences().resolve(profile)
    capabilities = preferences()._sources
    home = prefs.work_rules['home_country_code']
    starter = [name for name in preferences().STARTER_SOURCES if not prefs.source_mode_reason(name)]
    starter.extend(name for name in ('getonbrd', 'elempleo') if home in capabilities.CAPABILITIES[name]['markets'])
    profile.setdefault('search', {}).setdefault('sources', starter)
    return profile


def workday_countries(profile):
    rules = profile['work_rules']
    countries = {}
    for name in [rules['home_country'], *rules['authorized_countries']]:
        name = name.strip()
        countries.setdefault(name.casefold(), name)
    return countries


def default_path():
    spec = importlib.util.spec_from_file_location('profile_settings', Path(__file__).with_name('hq_settings.py'))
    settings = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(settings)
    return settings.data_root() / 'profile.json'


class ProfileError(ValueError):
    def __init__(self, problems):
        self.problems = list(problems)
        super().__init__('Please fix the profile: ' + '; '.join(self.problems))


def load(path):
    """Return a checked profile with defaults; report all field problems together."""
    try:
        profile = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, UnicodeError, ValueError):
        raise ProfileError(['The profile could not be read as a JSON file.']) from None
    problems = []

    def obj(value, name):
        if not isinstance(value, dict):
            problems.append(name + ' must be an object.')
            return {}
        return value

    def text(value, name):
        if not isinstance(value, str) or not value.strip():
            problems.append(name + ' must be nonempty text.')

    def items(value, name, nonempty=False):
        if not isinstance(value, list):
            problems.append(name + ' must be a list.')
            return []
        if nonempty and not value:
            problems.append(name + ' must have at least one entry.')
        return value

    def words(value, name):
        for index, word in enumerate(items(value, name)):
            text(word, f'{name}[{index}]')

    def integer(value, name, minimum):
        if type(value) is not int or value < minimum:
            problems.append(f'{name} must be a whole number of at least {minimum}.')

    def day(value, name):
        try:
            if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
                raise ValueError()
            date.fromisoformat(value)
        except ValueError:
            problems.append(name + ' must be a real date written YYYY-MM-DD.')

    profile = obj(profile, 'profile')
    text(profile.get('id'), 'id')
    if type(profile.get('version')) is not int or profile['version'] != 1:
        problems.append('version must be 1.')
    if type(profile.get('revision')) is not int or profile['revision'] < 1:
        problems.append('revision must be a positive whole number.')
    day(profile.get('updated'), 'updated')
    goals = obj(profile.get('goals'), 'goals')
    lane_ids = set()
    for index, value in enumerate(items(goals.get('lanes'), 'goals.lanes', True)):
        name = f'goals.lanes[{index}]'
        lane = obj(value, name)
        for key in ('id', 'label'):
            text(lane.get(key), name + '.' + key)
        if 'priority' in lane:
            integer(lane['priority'], name + '.priority', 0)
        lane_id = lane.get('id')
        if isinstance(lane_id, str):
            if lane_id in lane_ids:
                problems.append(name + '.id must be different from the other lanes.')
            lane_ids.add(lane_id)
        for key in ('titles', 'duties'):
            words(lane.get(key), name + '.' + key)
        if lane.get('titles') == [] and lane.get('duties') == []:
            problems.append(name + ' needs a title or duty phrase.')
    seniority = obj(goals.get('seniority'), 'goals.seniority')
    for key in ('allowed', 'stretch'):
        words(seniority.get(key), 'goals.seniority.' + key)
    if 'stretch_gap_years' in seniority:
        integer(seniority['stretch_gap_years'], 'goals.seniority.stretch_gap_years', 0)
    words(goals.get('stretch_interests'), 'goals.stretch_interests')
    proven = obj(profile.get('proven'), 'proven')
    for index, value in enumerate(items(proven.get('skills'), 'proven.skills')):
        name = f'proven.skills[{index}]'
        skill = obj(value, name)
        text(skill.get('name'), name + '.name')
        words(skill.get('evidence'), name + '.evidence')
        if skill.get('status') not in ('verified', 'stated'):
            problems.append(name + '.status must be verified or stated.')
    rules = obj(profile.get('work_rules'), 'work_rules')
    text(rules.get('home_country'), 'work_rules.home_country')
    for key in ('authorized_countries', 'remote_regions', 'work_modes'):
        words(rules.get(key), 'work_rules.' + key)
    if 'location_aliases' in rules:
        for alias, target in obj(rules['location_aliases'], 'work_rules.location_aliases').items():
            text(alias, 'work_rules.location_aliases key')
            text(target, 'work_rules.location_aliases value')
    for index, value in enumerate(items(rules.get('languages', []), 'work_rules.languages')):
        name = f'work_rules.languages[{index}]'
        language = obj(value, name)
        for key in ('code', 'level'):
            text(language.get(key), name + '.' + key)
    for key in ('relocation_wish', 'sponsorship_needed'):
        if not isinstance(rules.get(key), bool):
            problems.append('work_rules.' + key + ' must be true or false.')
    if 'show_unconfirmed_places' in rules and not isinstance(rules['show_unconfirmed_places'], bool):
        problems.append('work_rules.show_unconfirmed_places must be true or false.')
    if 'legacy_english_soft_flag' in rules and type(rules['legacy_english_soft_flag']) is not bool:
        problems.append('work_rules.legacy_english_soft_flag must be true or false.')
    search = obj(profile.get('search'), 'search')
    for key in ('max_posting_age_days', 'landing_max_age_days', 'feedback_window_days'):
        if key in search:
            integer(search[key], 'search.' + key, 1)
    for key in ('sources', 'market_priority', 'posting_languages', 'lead_hosts'):
        if key in search:
            words(search[key], 'search.' + key)
    if isinstance(search.get('sources'), list) and any(
            isinstance(name, str) and name not in preferences().CAPABILITIES for name in search['sources']):
        problems.append('search.sources must name supported sources from docs/sources.md.')
    if 'allow_undated_leads' in search and type(search['allow_undated_leads']) is not bool:
        problems.append('search.allow_undated_leads must be true or false.')
    if search.get('date_basis', 'earliest') not in ('earliest', 'posting_date'):
        problems.append('search.date_basis must be earliest or posting_date.')
    sources = items(search.setdefault('search_sources', []), 'search.search_sources')
    if any(source not in SEARCH_SOURCES for source in sources):
        problems.append('search.search_sources may only include ' + ', '.join(SEARCH_SOURCES) + '.')
    review_enabled = search.get('review_queue', search.get('ai_shadow')) is True
    optional_boards = sources or review_enabled or 'sources' in search
    companies = items(search.get('companies', [] if optional_boards else None),
                      'search.companies', not optional_boards)
    if optional_boards:
        search.setdefault('companies', companies)
    if len(companies) > 300:
        problems.append('search.companies may have at most 300 boards.')
    for index, value in enumerate(companies):
        name = f'search.companies[{index}]'
        company = obj(value, name)
        for key in ('label', 'board', 'found_by'):
            text(company.get(key), name + '.' + key)
        if company.get('provider') not in PROVIDERS:
            problems.append(name + '.provider must be greenhouse, lever, ashby or workday.')
        if not isinstance(company.get('board'), str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,80}', company['board']):
            problems.append(name + '.board must be a public board token using letters, numbers, underscores or hyphens.')
        if company.get('provider') == 'workday':
            host, site = company.get('host'), company.get('site')
            if not isinstance(host, str) or not re.fullmatch(r'[A-Za-z0-9-]+\.wd\d+\.myworkdayjobs\.com', host):
                problems.append(name + '.host must be a public Workday jobs host.')
            if not isinstance(site, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,80}', site):
                problems.append(name + '.site must be a public Workday site token.')
            if 'newest_first' in company and not isinstance(company['newest_first'], bool):
                problems.append(name + '.newest_first must be true or false.')
    for key, field in (('exclude_titles', 'pattern'), ('exclude_companies', 'name')):
        for index, value in enumerate(items(search.get(key), 'search.' + key)):
            name = f'search.{key}[{index}]'
            exclusion = obj(value, name)
            text(exclusion.get(field), name + '.' + field)
            text(exclusion.get('reason'), name + '.reason')
    for key, default in DEFAULTS.items():
        search.setdefault(key, default)
        minimum = 1 if key in ('daily_land_limit', 'max_per_company') else 0
        if type(search[key]) is not int or search[key] < minimum:
            problems.append('search.' + key + f' must be a whole number of at least {minimum}.')
    if type(search.setdefault('ai_shadow', False)) is not bool:
        problems.append('search.ai_shadow must be true or false.')
    if type(search.setdefault('review_queue', search['ai_shadow'])) is not bool:
        problems.append('search.review_queue must be true or false.')
    landing_score = search.setdefault('landing_score', 3.0)
    if type(landing_score) not in (int, float) or not float('-inf') < landing_score < float('inf'):
        problems.append('search.landing_score must be a finite number.')
    cap = search.setdefault('daily_land_cap', 10)
    if type(cap) is not int or not 1 <= cap <= 10:
        problems.append('search.daily_land_cap must be a whole number from 1 to 10.')
    if type(search.get('wild_cards')) is int and type(search.get('daily_land_limit')) is int and search['wild_cards'] > search['daily_land_limit']:
        problems.append('search.wild_cards cannot exceed daily_land_limit.')
    for key, default in WORKDAY_DEFAULTS.items():
        value = search.setdefault(key, default)
        minimum = 0 if key == 'workday_page_pause_seconds' else 0.001
        if type(value) not in (int, float) or not minimum <= value <= 86400:
            problems.append(f'search.{key} must be a number from {minimum} to 86400 seconds.')
    review = obj(profile.get('review'), 'review')
    text(review.get('reviewed_by'), 'review.reviewed_by')
    day(review.get('reviewed_on'), 'review.reviewed_on')
    words(review.get('open_questions'), 'review.open_questions')
    if 'rules' in review:
        words(review['rules'], 'review.rules')
    if 'prioritize_eligible_locations' in review and type(review['prioritize_eligible_locations']) is not bool:
        problems.append('review.prioritize_eligible_locations must be true or false.')
    recommendations = obj(profile.get('recommendations', {}), 'recommendations')
    if 'want_weight' in recommendations:
        weight = recommendations['want_weight']
        if type(weight) not in (int, float) or not 0 <= weight <= 1:
            problems.append('recommendations.want_weight must be a number from 0 to 1.')
    if 'dream_priority_at_zero_weight' in recommendations and type(recommendations['dream_priority_at_zero_weight']) is not bool:
        problems.append('recommendations.dream_priority_at_zero_weight must be true or false.')
    if problems:
        raise ProfileError(problems)
    return profile


def main():
    parser = argparse.ArgumentParser(description='Copy a new profile with an explicit starter source list.')
    parser.add_argument('--starter', type=Path, required=True, help='Profile template to copy.')
    parser.add_argument('--output', type=Path, required=True, help='New profile path.')
    args = parser.parse_args()
    try:
        profile = starter_profile(load(args.starter))
        with args.output.open('x', encoding='utf-8') as stream:
            stream.write(json.dumps(profile, ensure_ascii=False, indent=2) + '\n')
        if args.output.name == 'profile.json':
            try:
                with args.output.with_name('settings.json').open('x', encoding='utf-8') as stream:
                    stream.write(json.dumps({'daily_run': {'times': []}}, indent=2) + '\n')
            except FileExistsError:
                pass
    except (OSError, ValueError) as error:
        parser.exit(1, str(error) + '\n')


if __name__ == '__main__':
    main()
