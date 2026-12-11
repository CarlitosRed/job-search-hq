"""Remote OK remote job leads."""

from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

spec = spec_from_file_location('source_capabilities', Path(__file__).resolve().parents[1] / 'source_capabilities.py')
capabilities = module_from_spec(spec)
spec.loader.exec_module(capabilities)

LABEL = 'Remote OK'


def enabled(settings):
    return True


def read(fetch, queries, settings):
    return [dict(url=row.get('apply_url') or row.get('url', ''), title=row.get('position', ''),
                 company=row.get('company', ''), **({'posted_on': row['date']} if row.get('date') else {}))
            for row in fetch('GET', capabilities.REMOTEOK_API) if row.get('position')]
