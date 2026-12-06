"""Read and check the portable, version-one search profile.

Daily Workday searches use the profile's home and authorized countries.
Set newest_first to false on a Workday company to read past the date cutoff.
"""
from datetime import date
import importlib.util
import json
from pathlib import Path
import re


DEFAULTS = {'daily_land_limit': 30, 'judge_budget': 20,
            'max_per_company': 3, 'wild_cards': 3, 'landing_max_age_days': 14}
WORKDAY_DEFAULTS = {'workday_page_pause_seconds': 1.5,
                    'workday_board_budget_seconds': 360,
                    'workday_run_budget_seconds': 1500}
PROVIDERS = ('greenhouse', 'lever', 'ashby', 'workday')
SEARCH_SOURCES = ('workable_search', 'himalayas', 'jobicy')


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
    for key in ('relocation_wish', 'sponsorship_needed'):
        if not isinstance(rules.get(key), bool):
            problems.append('work_rules.' + key + ' must be true or false.')
    if 'show_unconfirmed_places' in rules and not isinstance(rules['show_unconfirmed_places'], bool):
        problems.append('work_rules.show_unconfirmed_places must be true or false.')
    search = obj(profile.get('search'), 'search')
    sources = items(search.setdefault('search_sources', []), 'search.search_sources')
    if any(source not in SEARCH_SOURCES for source in sources):
        problems.append('search.search_sources may only include ' + ', '.join(SEARCH_SOURCES) + '.')
    review_enabled = search.get('review_queue', search.get('ai_shadow')) is True
    companies = items(search.get('companies', [] if sources or review_enabled else None),
                      'search.companies', not sources and not review_enabled)
    if sources or review_enabled:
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
        minimum = 1 if key in ('daily_land_limit', 'max_per_company', 'landing_max_age_days') else 0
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
    if problems:
        raise ProfileError(problems)
    return profile
