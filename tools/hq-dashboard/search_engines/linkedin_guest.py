"""Read job cards and posting details from LinkedIn's unauthenticated guest API."""
from datetime import date, timedelta
import re
from urllib.parse import urlencode

from lxml import etree, html

LABEL = 'LinkedIn guest jobs'
BLOCKED = 'LinkedIn guest access stopped because the page requires sign-in or a bot check.'


def enabled(settings):
    return True


def text(node, class_name):
    elements = node.find_class(class_name)
    return ' '.join(elements[0].text_content().split()) if elements else ''


def read(fetch, queries, settings, *, origin, day, max_age_days, languages, posting_text, left):
    def page(path):
        payload = fetch('GET', origin + path, headers={'Accept': 'text/html'})
        try:
            root = html.fromstring(payload) if payload.strip() else html.Element('div')
        except etree.ParserError:
            raise ValueError('The LinkedIn guest endpoint returned unreadable HTML.') from None
        visible = ' '.join(root.text_content().split())
        if (root.xpath('//input[@type="password"]') or posting_text.blocked_page(visible[:2500], languages)
                or root.xpath('//form[contains(@action,"checkpoint") or contains(@action,"login")]')
                and not root.xpath('//*[@data-entity-urn]') and not root.find_class('topcard__title')):
            raise ValueError(BLOCKED)
        return root

    prefix = '/jobs-guest/jobs/api/'
    visited = set()
    for query in queries:
        if left() < 2:
            break
        params = urlencode(dict(keywords=query['words'], location=query['place'], f_TPR=f'r{max_age_days * 86400}'))
        cards = page(prefix + 'seeMoreJobPostings/search?' + params)
        for card in cards.xpath('//*[@data-entity-urn]'):
            match = re.fullmatch(r'urn:li:jobPosting:(\d+)', card.get('data-entity-urn', ''))
            if not match or match[1] in visited or not left():
                continue
            posted = next((stamp for value in card.xpath('.//time/@datetime')
                           if (stamp := posting_text.absolute_day(value, languages))), '')
            if not posted or not day - timedelta(days=max_age_days) <= date.fromisoformat(posted) <= day:
                continue
            posting_id = match[1]
            visited.add(posting_id)
            try:
                detail = page(prefix + 'jobPosting/' + posting_id)
            except ValueError as error:
                if getattr(error, 'status', None) in (404, 410):
                    continue
                raise
            title = text(detail, 'topcard__title')
            company = text(detail, 'topcard__org-name-link') or text(card, 'base-search-card__subtitle')
            place = next((value for node in detail.find_class('topcard__flavor-row')
                          for value in [text(node, 'topcard__flavor--bullet')] if value), '')
            place = place or text(card, 'job-search-card__location')
            description = text(detail, 'show-more-less-html__markup')
            if title and company and not posting_text.closed_notice(detail.text_content(), languages):
                yield dict(url=f'{origin}/jobs/view/{posting_id}', title=title, company=company, place_text=place,
                           description=description, posted_on=posted,
                           remote=posting_text.remote_location(place, languages))
