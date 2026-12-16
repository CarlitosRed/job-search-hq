"""Read public employer pages and identify supported applicant tracking boards."""
from datetime import date
from html import unescape
from html.parser import HTMLParser
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
import re
from urllib.parse import parse_qs, urljoin, urlsplit
import unicodedata

from lxml import etree, html

_spec = spec_from_file_location('source_preferences', Path(__file__).resolve().parents[1] / 'user_prefs.py')
_preferences = module_from_spec(_spec)
_spec.loader.exec_module(_preferences)

posting_text = _preferences._component('posting_text')
capabilities = _preferences._sources

LABEL = 'Employer careers pages'
PACE, CAP, TIMEOUT = _preferences.TRANSPORT['careers_page']
ATS = {'boards.greenhouse.io': 'greenhouse', 'job-boards.greenhouse.io': 'greenhouse',
       'boards-api.greenhouse.io': 'greenhouse', 'jobs.lever.co': 'lever', 'api.lever.co': 'lever',
       'jobs.ashbyhq.com': 'ashby', 'api.ashbyhq.com': 'ashby', 'apply.workable.com': 'workable',
       'jobs.smartrecruiters.com': 'smartrecruiters', 'careers.smartrecruiters.com': 'smartrecruiters'}
LEAD_HOSTS = ('adzuna.com', 'jooble.org', 'careerjet.com', 'jobviewtrack.com', 'remotive.com', 'remoteok.com',
              'arbeitnow.com', 'caferemote.com', 'jobsdato.com', 'linkedin.com', 'himalayas.app', 'jobicy.com',
              'jobs.workable.com',
              'indeed.com', 'glassdoor.com', 'ziprecruiter.com', 'talent.com')



def host(url):
    try:
        return (urlsplit(url).hostname or '').lower().rstrip('.')
    except (ValueError, TypeError):
        return ''


def is_lead(url, additional_hosts=()):
    domain = host(url)
    names = (*LEAD_HOSTS, *(name.strip().lower().rstrip('.') for name in additional_hosts))
    return (any(domain == name or domain.endswith('.' + name) for name in names)
            or bool(re.search(r'(^|\.)(?:adzuna|careerjet|indeed|glassdoor)\.(?:co\.)?[a-z]{2}$', domain)))


def board_for(url, body=''):
    domain = host(url)
    if not domain:
        return None
    parsed = urlsplit(url)
    parts = parsed.path.strip('/').split('/')
    hosts = capabilities.EMPLOYER_POSTING_HOSTS
    if (domain.endswith('.' + hosts['oracle']) and '.fa.' in domain
            and (match := re.fullmatch(r'/hcmUI/CandidateExperience/([\w-]+)/sites/([\w-]+)(?:/.*)?', parsed.path))):
        return dict(provider='oracle', board=match[2], host=domain, site=match[2], locale=match[1])
    if (domain.endswith('.' + hosts['cornerstone'])
            and (match := re.match(r'/ux/ats/careersite/(\d+)(?:/|$)', parsed.path))):
        return dict(provider='cornerstone', board=domain.split('.')[0], host=domain, site=match[1])
    if domain in hosts['amazon']:
        return dict(provider='amazon', board='amazon')
    if (any(domain.endswith('.' + suffix) for suffix in hosts['successfactors'])
            or any('rmkcdn.' + suffix in body.casefold() for suffix in hosts['successfactors'])):
        return dict(provider='successfactors', board=domain.split('.')[0], host=domain, site='')
    if re.fullmatch(r'[a-z0-9-]+\.wd\d+\.myworkdayjobs\.com', domain):
        if re.fullmatch(r'[a-z]{2}-[a-z]{2}', parts[0], re.I):
            parts = parts[1:]
        if parts and re.fullmatch(r'[\w-]{1,80}', parts[0], re.ASCII):
            return dict(provider='workday', board=domain.split('.')[0], host=domain, site=parts[0])
    provider = ATS.get(domain)
    token = parts[0]
    if provider == 'greenhouse' and token == 'embed':
        token = parse_qs(parsed.query).get('for', [''])[0]
    elif domain == 'boards-api.greenhouse.io' and parts[:2] == ['v1', 'boards']:
        token = parts[2] if len(parts) > 2 else ''
    elif domain == 'api.lever.co' and parts[:2] == ['v0', 'postings']:
        token = parts[2] if len(parts) > 2 else ''
    elif domain == 'api.ashbyhq.com' and parts[:2] == ['posting-api', 'job-board']:
        token = parts[2] if len(parts) > 2 else ''
    elif provider == 'workable' and token in ('j', 'view', 'api'):
        token = ''
    if provider and re.fullmatch(r'[\w-]{1,80}', token, re.ASCII):
        return dict(provider=provider, board=token)
    return None


COMPANY_SUFFIXES = {'inc', 'incorporated', 'ltd', 'limited', 'llc', 'corp', 'corporation', 'gmbh'}


def company_key(value):
    normalized = unicodedata.normalize('NFKD', value.casefold())
    plain = ''.join(c for c in normalized if not unicodedata.combining(c))
    words = re.findall(r'[^\W_]+', plain)
    while len(words) > 1 and words[-1] in COMPANY_SUFFIXES:
        words.pop()
    return ''.join(words)


def employer_provenance(url, company):
    domain = host(url)
    if domain in ATS or board_for(url):
        return True
    if not domain:
        return False
    # Strip only common two-part public suffixes. The company must match
    # the registrant label, never a subdomain controlled by a listing site.
    labels = domain.split('.')
    if len(labels) < 2:
        return False
    index = -3 if len(labels[-1]) == 2 and labels[-2] in ('co', 'com', 'net', 'org') else -2
    if len(labels) < -index:
        return False
    label, name = company_key(labels[index]), company_key(company)
    first = company_key((re.findall(r'[^\W\d_]{4,}', company) or [''])[0])
    # Legal names often add a country or entity ("Example Uruguay S.R.L." on example.com),
    # so the registrant label may appear inside the company name, or its first word in the label.
    return bool(label) and (label == name or (len(label) >= 4 and label in name)
                            or (len(first) >= 4 and first in label))


class Page(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.structured, self.links, self.visible = [], [], []
        self.script = None
        self.quiet = False
        self.password_field = False
        self.times = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag in ('a', 'iframe', 'script'):
            link = attrs.get('href') or attrs.get('src')
            if link:
                self.links.append(link)
        if tag == 'input' and (attrs.get('type') or '').lower() == 'password':
            self.password_field = True
        if tag == 'time' and attrs.get('datetime'):
            prop = (attrs.get('itemprop') or '').casefold()
            if prop in ('', 'dateposted'):
                self.times.append((prop, attrs['datetime']))
        if tag in ('script', 'style'):
            self.quiet = True
        if tag == 'script' and (attrs.get('type') or '').lower() == 'application/ld+json':
            self.script = []

    def handle_endtag(self, tag):
        if tag == 'script' and self.script is not None:
            try:
                self.structured.append(json.loads(''.join(self.script)))
            except (ValueError, RecursionError):
                pass
            self.script = None
        if tag in ('script', 'style'):
            self.quiet = False

    def handle_data(self, text):
        if self.script is not None:
            self.script.append(text)
        elif not self.quiet and len(self.visible) < 120:
            self.visible.append(text.strip())


def records(value):
    if isinstance(value, list):
        for item in value:
            yield from records(item)
    elif isinstance(value, dict):
        kinds = value.get('@type', [])
        if kinds == 'JobPosting' or isinstance(kinds, list) and 'JobPosting' in kinds:
            yield value
        yield from records(value.get('@graph'))


def values(value):
    return value if isinstance(value, list) else [value]


def field(value, limit=300):
    return ' '.join(value.split())[:limit] if isinstance(value, str) else ''


def publication_day(page, languages=()):
    explicit = [value for prop, value in page.times if prop == 'dateposted']
    dates = {day for value in explicit or [value for _, value in page.times]
             if (day := posting_text.absolute_day(value, languages))}
    labelled = posting_text.labelled_posted_day(' '.join(page.visible), languages)
    return labelled or (next(iter(dates)) if len(dates) == 1 else '')


def plain_posting(body, url, today, page, languages):
    """Use explicit job metadata on employer pages without JSON-LD."""
    if not careers_path(urlsplit(url).path, languages):
        return None
    try:
        root = html.fromstring(body)
    except etree.ParserError:
        return None

    def prop(name):
        matches = root.xpath('//*[@itemprop=$name]', name=name)
        return field(matches[0].get('content') or matches[0].text_content()) if matches else ''

    title = prop('title')
    company = prop('hiringOrganization')
    if not (title and company and employer_provenance(url, company)):
        return None
    place = prop('jobLocation')
    raw = dict(title=title, hiringOrganization=dict(name=company), description=prop('description'),
               datePosted=prop('datePosted'), jobLocation=dict(address=dict(addressLocality=place)))
    return posting(raw, url, today, languages, page_date=publication_day(page, languages))


def careers_path(path, languages):
    return posting_text.careers_path(path, languages) or 'job' in path.casefold().split('/')


def posting(raw, url, today, languages=(), *, page_date=''):
    organization = raw.get('hiringOrganization')
    company = field(organization.get('name')) if isinstance(organization, dict) else ''
    title = field(raw.get('title'))
    if not (company and title):
        return None
    locations, address_countries = [], []
    for location in values(raw.get('jobLocation')):
        address = location.get('address') if isinstance(location, dict) else None
        if isinstance(address, dict):
            country = address.get('addressCountry')
            if isinstance(country, dict):
                country = country.get('identifier') or country.get('name')
            if field(country):
                address_countries.append(field(country))
            locations += [field(address.get('addressLocality')), field(address.get('addressRegion')), field(country)]
    remote = raw.get('jobLocationType') == 'TELECOMMUTE' or any(
        isinstance(part, str) and posting_text.remote_location(part, languages) for part in locations)
    applicant_places = []
    if remote:
        locations.append('Remote')
        for region in values(raw.get('applicantLocationRequirements')):
            if isinstance(region, dict):
                label = field(region.get('identifier') or region.get('name'))
                if label:
                    locations.append(label)
                    applicant_places.append((label, region.get('@type') == 'Country'))
    canonical = field(raw.get('url'), 2000)
    if canonical:
        try:
            proposed = urljoin(url, canonical)
            if host(proposed) == host(url) and urlsplit(proposed).scheme == 'https':
                url = proposed
        except ValueError:
            pass
    expiry = posting_text.absolute_day(field(raw.get('validThrough')), languages)
    posted = posting_text.absolute_day(field(raw.get('datePosted')), languages) or page_date
    job = dict(provider='careers_page', date_source='careers_page', company=company, title=title,
                link=url, posting_id=url, place_text=', '.join(dict.fromkeys(filter(None, locations))),
                posted_on=posted, remote=remote, open=not expiry or expiry >= today.isoformat(),
                description=field(re.sub(r'<[^>]*>', ' ', unescape(field(raw.get('description'), 24000))), 20000))
    if remote and applicant_places and all(is_country for _, is_country in applicant_places):
        job['applicant_countries'] = [label for label, _ in applicant_places]
    elif not remote and address_countries:
        job['location_countries'] = address_countries
    return job


def read(fetch, urls, today=None, blocked=None, closed=None, *, lead_hosts=(), languages=(), on_posting=None, on_gone=None):
    today = today or date.today()
    if closed is None:
        closed = lambda text: posting_text.closed_notice(text, languages)
    blocked = {} if blocked is None else blocked
    jobs, boards, errors, visited = [], [], [], set()
    pending = list(dict.fromkeys(urls))
    while pending and len(visited) < CAP:
        link = pending.pop(0)
        domain = host(link)
        if (not domain or link in visited or domain in blocked or is_lead(link, lead_hosts)
                or urlsplit(link).scheme != 'https'):
            continue
        visited.add(link)
        try:
            response = fetch(link)
        except OSError:
            errors.append('An employer page could not be read.')
            continue
        if not response:
            errors.append('An employer page did not return a readable response.')
            continue
        status, kind, body = response[:3]
        final = response[3] if len(response) > 3 else link
        if not isinstance(status, int) or status in (401, 403, 429):
            blocked[domain] = (f'The site blocked access (HTTP {status}).' if isinstance(status, int)
                               else 'The site requires a bot check or disallows automatic reading.')
            blocked[host(final)] = blocked[domain]
            continue
        if status in (404, 410) and on_gone is not None:
            on_gone(link)
        if status != 200 or is_lead(final, lead_hosts):
            continue
        page = Page()
        try:
            page.feed(body)
            structured = [row for item in page.structured for row in records(item)]
        except (ValueError, RecursionError):
            errors.append('An employer page returned invalid structured data.')
            continue
        visible = '\n'.join(filter(None, page.visible))[:2000]
        if (posting_text.blocked_page(visible, languages)
                or page.password_field and not structured):
            blocked[domain] = 'The site requires a CAPTCHA, bot check or sign-in.'
            blocked[host(final)] = blocked[domain]
            continue
        board = board_for(final, body)
        if board:
            boards.append(board)
        page_date = publication_day(page, languages) if len(structured) == 1 else ''
        for raw in structured:
            job = posting(raw, final, today, languages, page_date=page_date)
            if job:
                if board and board['provider'] in capabilities.NEW_EMPLOYER_DATES:
                    job.update(provider=board['provider'], date_source=board['provider'])
                if not board and not employer_provenance(final, job['company']):
                    job.update(open=False, lead=True)
                elif closed(visible):
                    job['open'] = False
                jobs.append(job)
                if on_posting is not None and not job.get('lead'):
                    on_posting(link)
        if not structured and body.strip() and (job := plain_posting(body, final, today, page, languages)):
            if closed(visible):
                job['open'] = False
            jobs.append(job)
            if on_posting is not None:
                on_posting(link)
        for href in page.links[:300]:
            try:
                child = urljoin(final, href)
                candidate = board_for(child)
            except ValueError:
                continue
            if candidate and host(child) not in blocked:
                boards.append(candidate)
            elif (host(child) == host(final) and posting_text.careers_path(urlsplit(child).path, languages)
                  and child not in visited and len(pending) < CAP):
                pending.append(child)
    return jobs, blocked, boards, errors
