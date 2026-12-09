"""Arbeitnow job leads."""

from datetime import datetime, timezone

LABEL = 'Arbeitnow'


def enabled(settings):
    return True


def publication(row):
    try:
        value = datetime.fromtimestamp(row['created_at'], timezone.utc).date()
    except (KeyError, OSError, TypeError, ValueError, OverflowError):
        return {}
    return {'posted_on': value.isoformat()}


def read(fetch, queries, settings):
    data = fetch('GET', 'https://www.arbeitnow.com/api/job-board-api')
    return [dict(url=row.get('url', ''), title=row.get('title', ''), company=row.get('company_name', ''), **publication(row))
            for row in data.get('data', [])]
