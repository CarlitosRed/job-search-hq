"""Read Get on Board's public search and company APIs."""
from datetime import datetime, timezone
from urllib.parse import quote, urlencode

LABEL = 'Get on Board'


def enabled(settings):
    return True


def read(fetch, queries, settings, *, origin, prefs=None, left=lambda: True):
    companies, seen = {}, set()
    for words in dict.fromkeys(row['words'] for row in queries):
        if not left():
            break
        response = fetch('GET', origin + '/api/v0/search/jobs?' + urlencode(dict(query=words, per_page=10)))
        for row in response['data']:
            attrs, url = row['attributes'], row.get('links', {}).get('public_url')
            if not url or url in seen:
                continue
            seen.add(url)
            remote = attrs.get('remote') is True
            countries = [value for value in attrs.get('countries', []) if value and value.casefold() != 'remote']
            if prefs is not None:
                markets = {prefs.market_key(place) for place in prefs.profile_countries()}
                if not (remote and prefs.accepts_mode('remote') or markets.intersection(map(prefs.market_key, countries))):
                    continue
            company = (attrs.get('company') or {}).get('data') or {}
            slug = str(company.get('id') or '')
            if not slug:
                continue
            if slug not in companies:
                if not left():
                    break
                detail = fetch('GET', origin + '/api/v0/companies/' + quote(slug, safe=''))
                companies[slug] = detail['data']['attributes']
            name = companies[slug].get('name')
            try:
                posted = datetime.fromtimestamp(attrs['published_at'], timezone.utc).date().isoformat()
            except (KeyError, ValueError, OverflowError, OSError, TypeError):
                posted = ''
            cities = [item.get('attributes', {}).get('name') for item in
                      (attrs.get('location_cities') or {}).get('data', [])]
            zone = attrs.get('remote_zone')
            if isinstance(zone, dict):
                zone = zone.get('name')
            zone = zone if isinstance(zone, str) else ''
            place = ', '.join(dict.fromkeys(filter(None, [*cities, *countries, zone if remote else '',
                                                           'Remote' if remote else ''])))
            employer_url = attrs.get('external_apply_url') or row.get('links', {}).get('apply_url')
            employer_url = employer_url or companies[slug].get('web')
            yield dict(url=url, title=attrs.get('title'), company=name, place_text=place, remote=remote,
                       description=attrs.get('description'), posted_on=posted, employer_url=employer_url,
                       **({'applicant_countries' if remote else 'location_countries': countries} if countries else {}))
