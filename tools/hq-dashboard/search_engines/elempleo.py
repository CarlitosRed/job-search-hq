"""Read Elempleo results and their public posting pages."""
from urllib.parse import quote, urljoin, urlsplit

from lxml import html

LABEL = 'Elempleo'


def enabled(settings):
    return True


def legacy_posting(payload, url, country, careers, languages):
    root = html.fromstring(payload)

    def field(nodes):
        return careers.field(nodes[0].text_content(), 20000) if nodes else ''

    title = field(root.xpath('//h1[contains(concat(" ",normalize-space(@class)," ")," js-offer-title ")]'))
    company = field(root.find_class('ee-offer-company-title'))
    location = field(root.find_class('js-joboffer-city'))
    date = careers.posting_text.labelled_posted_day(field(root.find_class('js-publish-date')), languages)
    if not (title and company):
        return None
    return dict(title=title, company=company, link=url, place_text=location or country,
                location_countries=[country], posted_on=date, open=True,
                remote=careers.posting_text.remote_location(location, languages),
                description=field(root.find_class('description-block')))


def read(fetch, queries, settings, *, origin, sites, prefs, day, careers, left):
    seen = set()
    languages = prefs.search['posting_languages']
    for query in queries:
        country = prefs.market_key(query['place'])
        site = sites.get(country)
        if not site or not left():
            continue
        slug = quote('-'.join(query['words'].casefold().split()), safe='')
        listing = f'{origin}/{site}/ofertas-empleo/trabajo-{slug}'
        headers = {'Accept': 'text/html'}
        page = careers.Page()
        page.feed(fetch('GET', listing, headers=headers).decode('utf-8', 'replace'))
        for href in page.links:
            url = urljoin(origin, href).split('?', 1)[0].split('#', 1)[0]
            if (not url.startswith(f'{origin}/{site}/ofertas-trabajo/') or url in seen
                    or not urlsplit(url).path.rsplit('/', 1)[-1]):
                continue
            if not left():
                return
            seen.add(url)
            try:
                payload = fetch('GET', url, headers=headers).decode('utf-8', 'replace')
            except ValueError as error:
                if getattr(error, 'status', None) in (404, 410):
                    continue
                raise
            detail = careers.Page()
            detail.feed(payload)
            if careers.posting_text.closed_notice(' '.join(detail.visible), languages):
                continue
            structured = [raw for value in detail.structured for raw in careers.records(value)]
            if structured:
                jobs = [careers.posting(raw, url, day, languages,
                                        page_date=careers.publication_day(detail, languages)) for raw in structured]
            else:
                jobs = [legacy_posting(payload, url, country, careers, languages)]
            for job in jobs:
                if job and job['open']:
                    yield dict(job, url=job['link'], query_place=query['place'])
