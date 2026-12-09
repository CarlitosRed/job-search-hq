"""Public board and posting adapters for Oracle, Cornerstone and SuccessFactors."""
from datetime import datetime
from email.utils import parsedate_to_datetime
import json
import re
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from xml.etree import ElementTree

from lxml import etree, html


HTML = {'Accept': 'text/html'}
ORACLE_REST = '/hcmRestApi/resources/latest/'
CORNERSTONE_REST = '/services/x/career-site/v1/'


def endpoint(board):
    return 'https://' + board['host']


def cornerstone_site(board):
    return endpoint(board) + f"/ux/ats/careersite/{board['site']}/home"


def cornerstone_context(board, fetch, careers, cache):
    url = cornerstone_site(board)
    if url not in cache:
        body = fetch('GET', url, headers=HTML).decode('utf-8', 'replace')
        match = re.search(r'csod\.context\s*=\s*(\{[^\r\n]+?\});', body)
        context = json.loads(match[1]) if match else {}
        cloud = urlsplit(context.get('endpoints', {}).get('cloud', ''))
        suffix = careers.capabilities.CORNERSTONE_CLOUD_SUFFIX
        if (not context.get('token') or cloud.scheme != 'https' or not cloud.hostname
                or not cloud.hostname.endswith('.' + suffix) or cloud.netloc != cloud.hostname
                or cloud.path != '/' or cloud.query or cloud.fragment):
            raise ValueError('The public career site did not supply a readable search context.')
        cache[url] = context
    return cache[url]


def cornerstone_headers(context):
    return {'Authorization': 'Bearer ' + context['token']}


def labels(values):
    return ', '.join(dict.fromkeys(value.strip() for value in values if isinstance(value, str) and value.strip()))


def job(board, values, careers, languages):
    title, company, url, identifier, place, posted, description, mode = values
    if not title or not identifier:
        return None
    provider = board['provider']
    place = careers.field(place)
    if isinstance(description, str) and '<' in description:
        try:
            description = html.fragment_fromstring(description, create_parent=True).text_content()
        except etree.ParserError:
            description = ''
    return dict(provider=provider, board=board['board'], company=careers.field(company), title=careers.field(title),
                link=url, posting_id=str(identifier), place_text=place, posted_on=posted, date_source=provider,
                remote=careers.posting_text.remote_location(place + ' ' + (mode or ''), languages),
                work_mode=mode or '', open=True, description=careers.field(description, 20000))


def oracle_url(board, resource, finder, **options):
    params = urlencode(dict(finder=finder, onlyData='true', **options))
    return endpoint(board) + ORACLE_REST + resource + '?' + params


def oracle_job(board, raw, careers, today, languages):
    iso = careers.posting_text.absolute_day
    if (end := iso(raw.get('PostingEndDate') or raw.get('ExternalPostedEndDate') or '')) and end < today.isoformat():
        return None
    identifier = raw.get('Id') or raw.get('RequisitionId')
    url = (endpoint(board) + f"/hcmUI/CandidateExperience/{board.get('locale', 'en')}/sites/"
           f"{board['site']}/job/{identifier}")
    country = raw.get('PrimaryLocationCountry')
    place = labels([raw.get('PrimaryLocation'), country])
    result = job(board, (raw.get('Title'), raw.get('LegalEmployer') or board.get('label') or board['host'].split('.')[0],
                        url, identifier, place, iso(raw.get('PostedDate') or raw.get('ExternalPostedStartDate') or ''),
                        raw.get('ExternalDescriptionStr') or raw.get('ShortDescriptionStr'),
                        raw.get('WorkplaceType')), careers, languages)
    if result and country and not result['remote']:
        result['location_countries'] = [country]
    return result


def cornerstone_date(value):
    try:
        return datetime.strptime(value, '%m/%d/%Y').date().isoformat()
    except (TypeError, ValueError):
        return ''


def cornerstone_job(board, raw, careers, languages):
    identifier = raw.get('requisitionId')
    positions = raw.get('locations') or []
    place = labels(labels(location.get(key) for key in ('locationDisplayTitle', 'city', 'state', 'country'))
                   for location in positions)
    result = job(board, (raw.get('displayJobTitle'), board.get('label') or board['board'],
                        cornerstone_site(board) + f'/requisition/{identifier}', identifier,
                        place, cornerstone_date(raw.get('postingEffectiveDate')),
                        raw.get('externalDescription'), raw.get('workplaceType')), careers, languages)
    if result and positions and not result['remote'] and all(location.get('country') for location in positions):
        result['location_countries'] = list(dict.fromkeys(location['country'] for location in positions))
    return result


def successfactors_job(board, url, payload, careers, today, languages):
    page = careers.Page()
    body = payload.decode('utf-8', 'replace')
    detected = careers.board_for(url, body)
    if not detected or detected['provider'] != 'successfactors':
        return None
    page.feed(body)
    visible = ' '.join(page.visible)
    if careers.posting_text.closed_notice(visible, languages):
        return False
    page_date = careers.publication_day(page, languages)
    for value in page.structured:
        for raw in careers.records(value):
            normalized = careers.posting(raw, url, today, languages, page_date=page_date)
            if normalized:
                return dict(normalized, provider='successfactors', date_source='successfactors')
    root = html.fromstring(body)

    def prop(name):
        return labels(node.get('content') or node.text_content()
                      for node in root.xpath('//*[@itemprop=$name]', name=name))

    company = prop('hiringOrganization') or labels(root.xpath('//meta[@property="og:site_name"]/@content'))
    if not company:
        company = board.get('label') or board['board']
    date = page_date or careers.posting_text.absolute_day(prop('datePosted') or prop('date'), languages)
    return job(board, (prop('title'), company, url, urlsplit(url).path.rstrip('/').split('/')[-1],
                       prop('jobLocation'), date, prop('description'), ''), careers, languages)


def rss_day(value):
    try:
        return parsedate_to_datetime(value).date().isoformat()
    except (TypeError, ValueError, OverflowError):
        return ''


def amazon_job(board, raw, careers, languages):
    origin = 'https://' + careers.capabilities.EMPLOYER_POSTING_HOSTS['amazon'][0]
    path = raw.get('job_path') or ''
    if not re.fullmatch(r'/(?:[a-z]{2}(?:-[a-z]{2})?/)?jobs/\d+(?:/[\w-]+)?/?', path, re.I):
        return None
    country = raw.get('country_code')
    place = labels([raw.get('location'), country])
    description = raw.get('description') or raw.get('description_short')
    row = job(board, (raw.get('title'), raw.get('company_name') or board['label'], origin + path,
                     raw.get('id_icims') or raw.get('id'), place,
                     careers.posting_text.absolute_day(raw.get('posted_date') or '', ('en',)),
                     description, ''), careers, languages)
    if row and country:
        row['location_countries'] = [country]
    return row


def read_board(board, queries, fetch, today, languages, careers, cache):
    provider = board['provider']
    words = list(dict.fromkeys(row['words'] for row in queries))[:4] or ['']
    jobs, seen = [], set()
    for query in words:
        if provider == 'oracle':
            finder = f"findReqs;siteNumber={board['site']},limit=25"
            if query and not any(char in query for char in ',;='):
                finder += ',keyword=' + query
            url = oracle_url(board, 'recruitingCEJobRequisitions', finder, expand='requisitionList')
            groups = fetch('GET', url)['items']
            rows = (oracle_job(board, raw, careers, today, languages) for group in groups
                    for raw in group.get('requisitionList', []))
        elif provider == 'cornerstone':
            context = cornerstone_context(board, fetch, careers, cache)
            site = int(board['site'])
            url = context['endpoints']['cloud'] + 'rec-job-search/external/jobs'
            body = dict(careerSiteId=site, careerSitePageId=site, pageNumber=1, pageSize=25,
                        cultureId=context['cultureID'], cultureName=context['cultureName'], searchText=query,
                        states=[], countryCodes=[], cities=[], customFieldCheckboxKeys=[],
                        customFieldDropdowns=[], customFieldRadios=[])
            items = fetch('POST', url, body, headers=cornerstone_headers(context))['data']['requisitions']
            rows = (cornerstone_job(board, raw, careers, languages) for raw in items
                    if not (end := cornerstone_date(raw.get('postingExpirationDate'))) or end >= today.isoformat())
        else:
            url = endpoint(board) + '/services/rss/job/?' + urlencode(dict(keywords=query))
            rss = fetch('GET', url, headers={'Accept': 'application/rss+xml'})
            if b'<!DOCTYPE' in rss.upper() or b'<!ENTITY' in rss.upper():
                raise ValueError('Unexpected document type in employer feed.')
            try:
                channel = ElementTree.fromstring(rss).find('channel')
            except ElementTree.ParseError as error:
                raise ValueError('The employer feed was not readable.') from error
            if channel is None:
                raise ValueError('The employer feed had no channel.')
            company = (channel.findtext('title') or '').partition(' - ')[0]
            details = dict(board, label=company or board['label'])
            rows = successfactors_rows(details, channel, fetch, today, languages, careers, seen)
        for row in rows:
            if row and row['link'] not in seen:
                seen.add(row['link'])
                jobs.append(row)
    return jobs, len(jobs)


def successfactors_rows(board, channel, fetch, today, languages, careers, seen):
    for item in channel.findall('item')[:12]:
        url = (item.findtext('link') or '').split('?', 1)[0]
        if url in seen or not url.startswith(endpoint(board) + '/'):
            continue
        try:
            payload = fetch('GET', url, headers=HTML)
        except HTTPError as error:
            if error.code not in (404, 410):
                raise
            error.close()
            continue
        row = successfactors_job(board, url, payload, careers, today, languages)
        if row:
            row['posted_on'] = row['posted_on'] or rss_day(item.findtext('pubDate'))
            yield row


def read_single(posting, url, fetch, today, company, careers, languages, cache):
    provider = posting['provider']
    board = dict(posting, label=company or posting['board'])
    identifier = posting['posting_id']
    if provider == 'successfactors':
        return successfactors_job(board, url, fetch('GET', url, headers=HTML), careers, today, languages)
    if provider == 'oracle':
        api = oracle_url(board, 'recruitingCEJobRequisitionDetails', f"ById;Id={identifier},siteNumber={board['site']}")
        matches = fetch('GET', api)['items']
        if not matches:
            return False
        return oracle_job(board, matches[0], careers, today, languages) or False
    if provider == 'amazon':
        data = fetch('GET', posting['api_url'])
        for raw in data['jobs']:
            if str(raw.get('id_icims')) == identifier:
                return amazon_job(board, raw, careers, languages)
        body = fetch('GET', url, headers=HTML).decode('utf-8', 'replace')
        page = careers.Page()
        page.feed(body)
        return False if careers.posting_text.closed_notice(' '.join(page.visible), languages) else None
    ctx = cornerstone_context(board, fetch, careers, cache)
    headers = cornerstone_headers(ctx)
    base = endpoint(board)
    api = base + CORNERSTONE_REST + 'requisition/' + identifier
    postings = fetch('GET', api, headers=headers)['data']['postings']
    match = next((row for row in postings if str(row.get('careerSiteId')) == board['site']), None)
    if match is None:
        return False
    iso = careers.posting_text.absolute_day
    if (end := iso(match.get('endDate') or '')) and end < today.isoformat():
        return False
    api = base + '/services/x/job-requisition/v2/requisitions/' + identifier + '/jobDetails?' + urlencode(
        dict(cultureId=ctx['cultureID']))
    raw = fetch('GET', api, headers=headers)['data']
    if raw.get('allowApply') is False:
        return False
    raw = dict(raw, requisitionId=identifier, displayJobTitle=raw.get('displayTitle'),
               locations=[raw.get('primaryLocation') or {}, *(raw.get('additionalLocations') or [])])
    row = cornerstone_job(board, raw, careers, languages)
    return dict(row, posted_on=iso(match.get('startDate') or '')) if row else None
