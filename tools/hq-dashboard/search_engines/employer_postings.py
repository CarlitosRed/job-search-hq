"""Read a single posting from a supported employer's public JSON API."""
from http.client import HTTPException
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import re
import time
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlsplit


def load_component(name, folder=Path(__file__).resolve().parents[1]):
    spec = spec_from_file_location('employer_' + name, folder / (name + '.py'))
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


boards = load_component('job_search')
workable = load_component('workable_search')
posting_hosts = load_component('source_capabilities').EMPLOYER_POSTING_HOSTS
careers = load_component('careers_page', Path(__file__).resolve().parent)
public_boards = load_component('employer_boards', Path(__file__).resolve().parent)

LABEL = 'Employer posting APIs'
TIMEOUT_REASON = 'The employer API request timed out.'
UNREAD_REASON = 'The employer API could not read the posting.'
TOKEN = r'[\w-]{1,80}'
UUID = r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}'
WORKDAY_HOST_PATTERN = re.compile(r'([a-z0-9-]{1,80})\.wd[0-9]+\.' + re.escape(posting_hosts['workday']))
ASHBY_HOSTS = posting_hosts['ashby']
LEVER_HOSTS = posting_hosts['lever']
WORKABLE_HOST = posting_hosts['workable']


def target(url, body=''):
    if not boards.safe_link(url):
        return None
    parsed = urlsplit(url)
    host, path = parsed.hostname, parsed.path
    public_board = careers.board_for(url, body)
    if public_board and public_board['provider'] in ('oracle', 'cornerstone', 'amazon', 'successfactors'):
        provider = public_board['provider']
        paths = {'oracle': r'/job/(\d+)/?$', 'cornerstone': r'/requisition/(\d+)/?$',
                 'amazon': r'/jobs/(\d+)(?:/[\w-]+)?/?$', 'successfactors': r'/job/(?:[^/]+/)?(\d+)/?$'}
        if match := re.search(paths[provider], path):
            api_url = url
            if provider == 'amazon':
                api_url = 'https://' + posting_hosts['amazon'][0] + '/en/search.json?' + urlencode(
                    dict(base_query=match[1], result_limit=10))
            return dict(public_board, api_url=api_url, posting_id=match[1])
    if re.fullmatch(r'/job/[^/]+/(\d+)/?', path):
        # Custom RMK domains are confirmed against a page marker before using their data.
        return dict(provider='successfactors', board=host.split('.')[0], host=host, api_url=url,
                    posting_id=path.rstrip('/').split('/')[-1])
    workday = WORKDAY_HOST_PATTERN.fullmatch(host)
    if workday:
        match = re.fullmatch(rf'/(?:(?i:[a-z]{{2}}(?:-[a-z]{{2}})?)/)?({TOKEN})(/job(?:/{TOKEN})+)',
                             path, re.ASCII)
        if match:
            site, job_path = match.groups()
            board = workday[1]
            return dict(provider='workday', board=board, posting_id=job_path.rsplit('/', 1)[1],
                        api_url=f'https://{host}/wday/cxs/{board}/{site}{job_path}')
    elif host == ASHBY_HOSTS['posting']:
        match = re.fullmatch(rf'/({TOKEN})/({UUID})(?:/application)?', path, re.ASCII | re.I)
        if match:
            board, posting_id = match.groups()
            return dict(provider='ashby', board=board, posting_id=posting_id,
                        api_url=f'https://{ASHBY_HOSTS["api"]}/posting-api/job-board/{board}')
    elif host in LEVER_HOSTS:
        match = re.fullmatch(rf'/({TOKEN})/({TOKEN})(?:/apply)?', path, re.ASCII)
        if match:
            board, posting_id = match.groups()
            return dict(provider='lever', board=board, posting_id=posting_id,
                        api_url=f'https://{LEVER_HOSTS[host]}/v0/postings/{board}/{posting_id}')
    elif host == WORKABLE_HOST:
        match = re.fullmatch(rf'/({TOKEN})/j/({TOKEN})(?:/apply)?/?', path, re.ASCII)
        if match:
            board, posting_id = match.groups()
            return dict(provider='workable', board=board, posting_id=posting_id,
                        api_url=f'https://{host}/api/v2/accounts/{board}/jobs/{posting_id}')
        match = re.fullmatch(rf'/j/({TOKEN})/?', path, re.ASCII)
        if match:
            return dict(provider='workable', board='', posting_id=match[1], api_url=None)
    return None


def result(state, reason='', *, job=None, status=None):
    return dict(state=state, job=job, reason=reason, status=status)


def fetch_posting(fetch, url, wait):
    for attempt in range(2):
        try:
            return fetch('GET', url), None
        except HTTPError as error:
            code = error.code
            error.close()
            if code in (404, 410):
                return None, result('closed', 'The employer removed the posting.', status=code)
            reason = ('The employer API asked us to slow down.' if code == 429
                      else f'The employer API returned HTTP {code}.')
            return None, result('unread', reason, status=code)
        except (OSError, HTTPException) as error:
            cause = error.reason if isinstance(error, URLError) else error
            if isinstance(cause, TimeoutError):
                if attempt == 0:
                    wait(1)
                    continue
                return None, result('unread', TIMEOUT_REASON)
            return None, result('unread', 'The employer API could not be reached.')
        except ValueError:
            return None, result('unread', 'The employer API did not return readable posting data.')


def resolve_workable(url, posting, resolve):
    try:
        final = resolve(url) if resolve else None
    except (OSError, ValueError, HTTPException):
        final = None
    if boards.safe_link(final):
        parsed = urlsplit(final)
        if parsed.hostname == WORKABLE_HOST:
            if 'true' in parse_qs(parsed.query).get('not_found', ()):
                return None, result('closed', 'The employer removed the posting.')
            match = re.fullmatch(rf'/{TOKEN}/j/({TOKEN})/?', parsed.path, re.ASCII)
            if match and match[1] == posting['posting_id']:
                return target(final), None
    return None, result('unread', 'The Workable short link did not resolve to its posting.')


def name(value):
    if isinstance(value, dict):
        value = value.get('name')
    return boards.clean_text(value, 200) if isinstance(value, str) else ''


def normalize_posting(posting, raw, today, company, languages):
    provider, board = posting['provider'], posting['board']
    posting_id = posting['posting_id']
    company = (company or name(raw.get('company')) or name(raw.get('companyName'))
               or name(raw.get('hiringOrganization')) or board)
    if provider in ('ashby', 'lever'):
        normalized = boards.normalize(dict(provider=provider, label=company), raw, today.isoformat(),
                                      languages=languages)
        if not normalized:
            return None
        mode = normalized.get('work_mode', '')
        return dict(provider=provider, board=board, company=company, title=normalized['role'],
                    link=normalized['link'], apply_url=boards.safe_link(raw.get('applyUrl')),
                    posting_id=normalized['posting_id'], place_text=normalized['location'],
                    remote=normalized['remote'] or mode.casefold() == 'remote',
                    posted_on=normalized['postedOn'], date_source=provider, open=True,
                    description=normalized['description'], **({'work_mode': mode} if mode else {}))

    if provider == 'workday':
        info = raw['jobPostingInfo']
        link = boards.safe_link(info.get('externalUrl'))
        apply_url = link.rstrip('/') + '/apply' if link else ''
        places = [info.get('location')]
        additional = info.get('additionalLocations')
        if isinstance(additional, list):
            places.extend(additional)
        posted = info.get('startDate')
        description = info.get('jobDescription')
        mode = info.get('workplaceType')
        posting_id = info.get('jobReqId') or posting_id
        date_source = provider
    else:
        info = raw
        link = f'https://{WORKABLE_HOST}/{board}/j/{posting_id}/'
        apply_url = link + 'apply'
        location = info.get('location')
        places = [location.get(key) for key in ('city', 'region', 'country')] if isinstance(location, dict) else []
        posted = info.get('published')
        description = info.get('description')
        mode = info.get('workplace')
        date_source = workable.SOURCE
    title = name(info.get('title'))
    if not title or not link:
        return None
    places = [boards.clean_text(value, 300) for value in places if isinstance(value, str)]
    place = ', '.join(dict.fromkeys(filter(None, places)))[:300]
    mode = mode if isinstance(mode, str) else ''
    remote = (info.get('remote') is True or mode.casefold() == 'remote'
              or any(boards.remote_location(value, languages) for value in places))
    return dict(provider=provider, board=board, company=company, title=title, link=link, apply_url=apply_url,
                posting_id=str(posting_id), place_text=place, remote=remote, posted_on=boards.iso_day(posted),
                date_source=date_source, open=True, description=boards.clean_text(description, 20000),
                **({'work_mode': mode} if mode else {}))


def read(url, fetch, today, *, company='', resolve=None, wait=time.sleep, cache=None, languages=()):
    try:
        return _read(url, fetch, today, company, resolve, wait, cache, languages)
    except Exception:
        return result('unread', UNREAD_REASON)


def _read(url, fetch, today, company, resolve, wait, cache, languages):
    posting = target(url)
    if not posting:
        return result('unread', 'This link does not identify a supported employer posting.')
    if posting['api_url'] is None:
        posting, error = resolve_workable(url, posting, resolve)
        if error:
            return error

    provider, api_url = posting['provider'], posting['api_url']
    if provider in ('oracle', 'cornerstone', 'amazon', 'successfactors'):
        try:
            normalized = public_boards.read_single(posting, url, fetch, today, company, careers, languages,
                                                   {} if cache is None else cache)
        except HTTPError as error:
            status = error.code
            error.close()
            if status in (404, 410):
                return result('closed', 'The employer removed the posting.', status=status)
            return result('unread', f'The employer API returned HTTP {status}.', status=status)
        except ValueError as error:
            # The search transport reports the status without an HTTPError. Only these two
            # providers answer the first request for the posting itself.
            status = getattr(error, 'status', None)
            if provider in ('oracle', 'successfactors') and status in (404, 410):
                return result('closed', 'The employer removed the posting.', status=status)
            return result('unread', UNREAD_REASON, status=status)
        if normalized is False or normalized and normalized.get('open') is False:
            return result('closed', 'The employer is no longer accepting applications.')
        return result('open', job=normalized) if normalized else result('unread', UNREAD_REASON)
    if provider == 'ashby' and cache is not None:
        if api_url not in cache:
            cache[api_url] = fetch_posting(fetch, api_url, wait)
        raw, error = cache[api_url]
    else:
        raw, error = fetch_posting(fetch, api_url, wait)
    if error:
        return error

    invalid = result('unread', 'The employer API returned an unexpected posting format.')
    if not isinstance(raw, dict):
        return invalid
    if provider == 'ashby':
        rows = raw.get('jobs')
        if not isinstance(rows, list) or any(not isinstance(row, dict) or not isinstance(row.get('id'), str)
                                              or not row['id'] for row in rows):
            return invalid
        posting_id = posting['posting_id'].casefold()
        row = next((item for item in rows if item['id'].casefold() == posting_id), None)
        if row is None:
            return result('unread', 'The posting was missing from the public Ashby job list.')
        raw = row
    elif provider == 'workday':
        info = raw.get('jobPostingInfo')
        if not isinstance(info, dict):
            return invalid
        if info.get('canApply') is False or info.get('posted') is False:
            return result('closed', 'The employer is no longer accepting applications.')
    elif provider == 'workable':
        state = raw.get('state')
        if not isinstance(state, str) or not state:
            return invalid
        if state != 'published':
            return result('closed', 'The employer is no longer accepting applications.')

    job = normalize_posting(posting, raw, today, company, languages)
    return result('open', job=job) if job else invalid
