"""Provider capabilities from docs/sources.md and dispatch defaults."""

ADZUNA_MARKETS = frozenset('at au be br ca ch de es fr gb in it mx nl nz pl sg us za'.split())

EMPLOYER_POSTING_HOSTS = {
    'workday': 'myworkdayjobs.com',
    'ashby': {'posting': 'jobs.ashbyhq.com', 'api': 'api.ashbyhq.com'},
    'lever': {'jobs.lever.co': 'api.lever.co', 'jobs.eu.lever.co': 'api.eu.lever.co'},
    'workable': 'apply.workable.com',
    'successfactors': ('successfactors.com', 'successfactors.eu'),
    'oracle': 'oraclecloud.com',
    'cornerstone': 'csod.com',
    'amazon': ('www.amazon.jobs', 'amazon.jobs'),
}

SHORT_LINK_HOSTS = ('bit.ly', 'tinyurl.com', 't.co', 'goo.gl', 'ow.ly', 'is.gd', 'buff.ly', 'shorturl.at')
FREE_SITE_HOSTS = ('forms.gle', 'sites.google.com', 'wixsite.com', 'blogspot.com',
                   'weebly.com', 'typeform.com', 'jotform.com', 'jotform.io')
# Job platforms many employers share: a matching domain here proves nothing about who wrote an email.
SHARED_JOB_HOSTS = ('myworkdayjobs.com', 'greenhouse.io', 'lever.co', 'ashbyhq.com', 'workable.com', 'smartrecruiters.com',
                    'icims.com', 'successfactors.com', 'successfactors.eu', 'oraclecloud.com', 'csod.com', 'bamboohr.com',
                    'recruitee.com', 'teamtailor.com', 'jobvite.com', 'breezy.hr', 'personio.com', 'personio.de',
                    'indeed.com', 'linkedin.com', 'glassdoor.com', 'ziprecruiter.com', 'monster.com', 'wellfound.com',
                    'getonbrd.com', 'elempleo.com', 'computrabajo.com', 'remoteok.com', 'weworkremotely.com')
MESSAGING_LINK_HOSTS = ('wa.me', 'api.whatsapp.com', 'chat.whatsapp.com', 't.me', 'telegram.me', 'signal.me', 'signal.group')
FORM_BUILDERS_BY_PATH = {'docs.google.com': '/forms'}
PERSONAL_EMAIL_DOMAINS = (
    'yahoo.com', 'ymail.com', 'outlook.com', 'live.com', 'msn.com', 'aol.com', 'me.com', 'mail.com',
    'gmx.com', 'gmx.net', 'yandex.com', 'zoho.com', 'proton.me', 'protonmail.com', 'pm.me',
)

LINKEDIN_GUEST_ORIGIN = 'https://www.linkedin.com'
GETONBRD_ORIGIN = 'https://www.getonbrd.com'
ELEMPLEO_ORIGIN = 'https://www.elempleo.com'
ELEMPLEO_SITES = {'CO': 'co', 'CR': 'cr'}
REMOTEOK_API = 'https://remoteok.com/api'
GETONBRD_MARKETS = frozenset('AR BO BR CL CO CR DO EC GT HN MX NI PA PE PR PY SV UY VE'.split())
CORNERSTONE_CLOUD_SUFFIX = 'api.csod.com'
PUBLIC_DATED_LEADS = {'linkedin_guest': 'linkedin', 'linkedin': 'linkedin',
                      'getonbrd': 'getonbrd', 'elempleo': 'elempleo'}
PUBLIC_DATE_LABELS = {'linkedin': 'LinkedIn', 'getonbrd': 'Get on Board', 'elempleo': 'Elempleo'}
NEW_EMPLOYER_DATES = ('successfactors', 'oracle', 'cornerstone', 'amazon', 'careers_page')
EXTRA_EMPLOYER_DATES = ('workable', 'smartrecruiters', *NEW_EMPLOYER_DATES)
UNCONFIRMED_DATE_NOTE = 'Date not confirmed by employer'
EXPLICIT_SOURCES = ('linkedin_guest', 'getonbrd', 'elempleo')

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
    'linkedin_guest': dict(markets='location text', age_filter=True),
    'getonbrd': dict(markets=GETONBRD_MARKETS, age_filter=False),
    'elempleo': dict(markets=ELEMPLEO_SITES, age_filter=False),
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
    'linkedin_guest': (3, 25, 12), 'getonbrd': (1, 25, 12), 'elempleo': (1, 25, 12),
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
