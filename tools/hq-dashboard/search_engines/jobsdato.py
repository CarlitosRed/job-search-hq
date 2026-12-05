"""Read recent leads from the jobsdato agent search endpoint."""
from datetime import date, timedelta
import re
from unicodedata import normalize
from urllib.parse import urlencode

LABEL, PACE, CAP, TIMEOUT = 'jobsdato', 2, 6, 12
ENDPOINT = 'https://jobsdato.com/.well-known/search'
HEADING = re.compile(r'^#{1,6}[ \t]+', re.M)
JOB = re.compile(r'\[(.+)\]\((https://jobsdato\.com/job/([a-z0-9-]+)/?)\)', re.I)
AGE = re.compile(r'(?:today|(\d{1,3}) (day|hour)s? ago)', re.I)


def enabled(settings):
    return True


def company_from_slug(title, slug):
    slug = re.sub(r'-[a-f0-9]{8,40}$', '', slug.lower())
    ascii_title = normalize('NFKD', title).encode('ascii', 'ignore').decode().lower()
    role = re.sub(r'[^a-z0-9]+', '-', ascii_title).strip('-')
    prefix = role + '-at-'
    company = slug[len(prefix):] if slug.startswith(prefix) else slug.split('-at-')[-1]
    return company.replace('-', ' ').strip() if '-at-' in slug else ''


def read(fetch, queries, settings, *, day=None):
    day = day or date.today()
    terms = dict.fromkeys(' '.join(part for part in (query['words'], query.get('place')) if part)
                         for query in queries)
    seen = set()
    for term in list(terms)[:CAP]:
        markdown = fetch('GET', ENDPOINT + '?' + urlencode({'q': term}), headers={'Accept': 'text/markdown'})
        if isinstance(markdown, bytes):
            markdown = markdown.decode('utf-8-sig', 'replace')
        if not isinstance(markdown, str):
            continue
        for block in HEADING.split(markdown)[1:]:
            heading, _, details = block.partition('\n')
            match = JOB.fullmatch(heading.strip())
            if not match:
                continue
            title, url, slug = match.groups()
            age = next((age for line in details.splitlines() if (age := AGE.fullmatch(line.strip()))), None)
            company = company_from_slug(title, slug)
            if not age or not company or url in seen:
                continue
            days = int(age[1] or 0)
            if age[2] and age[2].lower() == 'hour':
                days //= 24
            if days <= 14:
                seen.add(url)
                yield dict(url=url, title=title.strip(), company=company,
                           posted_on=(day - timedelta(days=days)).isoformat())
