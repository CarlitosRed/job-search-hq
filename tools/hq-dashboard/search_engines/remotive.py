"""Remotive remote job leads."""
from urllib.parse import urlencode

LABEL = 'Remotive'


def enabled(settings):
    return True


def read(fetch, queries, settings):
    data = fetch('GET', 'https://remotive.com/api/remote-jobs?' + urlencode(dict(limit=100)))
    return [dict(url=row.get('url', ''), title=row.get('title', ''), company=row.get('company_name', ''),
                 **({'posted_on': row['publication_date']} if row.get('publication_date') else {}))
            for row in data.get('jobs', [])]
