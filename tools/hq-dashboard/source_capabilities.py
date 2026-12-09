"""Provider capabilities from docs/sources.md and dispatch defaults."""

ADZUNA_MARKETS = frozenset('at au be br ca ch de es fr gb in it mx nl nz pl sg us za'.split())

EMPLOYER_POSTING_HOSTS = {
    'workday': 'myworkdayjobs.com',
    'ashby': {'posting': 'jobs.ashbyhq.com', 'api': 'api.ashbyhq.com'},
    'lever': {'jobs.lever.co': 'api.lever.co', 'jobs.eu.lever.co': 'api.eu.lever.co'},
    'workable': 'apply.workable.com',
}

CAPABILITIES = {
    'adzuna': dict(markets=ADZUNA_MARKETS, age_filter=True),
    'careerjet': dict(locales=None, age_filter=False, page_size=100, max_pages=10),
    'jooble': dict(markets=None, age_filter=False, daily_limit=100),
    'himalayas': dict(markets='ISO alpha-2', remote_only=True, age_filter=False, page_size=20),
    'jobicy': dict(markets='provider geography list', remote_only=True, age_filter=False, page_size=100,
                   history_days=7, minimum_interval_seconds=1),
    'workable_search': dict(markets='location text', age_filter=None),
    'remotive': dict(remote_only=True, age_filter=False, polls_per_day=4),
    'remoteok': dict(remote_only=True, age_filter=False),
    'arbeitnow': dict(age_filter=False),
    'configured_boards': dict(markets='employer board', age_filter=False),
    'workday': dict(markets='employer facets', age_filter=False),
    'rss_feeds': dict(markets='configured feeds', age_filter=False),
    'jobsdato': dict(age_filter=False),
    'linkedin': dict(markets='configured alerts', age_filter=False),
    'careers_page': dict(markets='employer pages', age_filter=False),
    'agent_search': dict(markets='prompt', age_filter=False),
    'web_search': dict(markets='query', age_filter=False),
}

# Engine request limits and pacing, independent of provider limits.
TRANSPORT = {
    'adzuna': (1, 12, 10), 'careerjet': (1, 12, 10), 'jooble': (1, 12, 10),
    'remotive': (2, 1, 12), 'remoteok': (2, 1, 12), 'arbeitnow': (2, 1, 12),
    'rss_feeds': (2, 6, 12), 'jobsdato': (2, 6, 12), 'web_search': (1.1, 53, 10),
    'linkedin': (0, 100, 5), 'configured_boards': (0.3, 300, 10), 'workday': (1.5, 150, 12),
    'careers_page': (0.35, 140, 10),
}
DISCOVERY_BUDGETS = {'himalayas': (12, 2), 'jobicy': (3, 2)}
WORKABLE_BUDGET = (25, 40, 1.5, 180)

# No platform-wide host restrictions have been verified here. Endpoint
# safeguards and provider responses (such as a CAPTCHA) still apply.
PLATFORM_NO_READ_HOSTS = ()
STARTER_SOURCES = ('configured_boards', 'workday', 'careers_page', 'workable_search',
                   'himalayas', 'jobicy', 'remotive', 'remoteok', 'arbeitnow', 'rss_feeds')

# Candidate locale languages are hints, never verified Careerjet coverage.
SPANISH_LOCALE_COUNTRIES = frozenset('AR BO CL CO CR CU DO EC ES GQ GT HN MX NI PA PE PR PY SV UY VE'.split())
LOCALE_LANGUAGE_HINTS = {
    'AT': 'de', 'DE': 'de', 'BR': 'pt', 'PT': 'pt', 'FR': 'fr', 'IT': 'it', 'NL': 'nl',
    'PL': 'pl', 'JP': 'ja', 'KR': 'ko',
}
