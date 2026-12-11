"""Read exported job-alert messages from a local folder or mailbox."""
from email import policy
from email.parser import BytesParser
from html import unescape
from importlib.util import module_from_spec, spec_from_file_location
import mailbox
from pathlib import Path
import re

_spec = spec_from_file_location('source_preferences', Path(__file__).resolve().parents[1] / 'user_prefs.py')
_preferences = module_from_spec(_spec)
_spec.loader.exec_module(_preferences)

posting_text = _preferences._component('posting_text')

LABEL = 'LinkedIn job alerts'
PACE, CAP, TIMEOUT = _preferences.TRANSPORT['linkedin']
LINK = re.compile(r'https://(?:www\.)?linkedin\.com/jobs/view/(?:([a-z0-9-]+)-)?(\d+)', re.I)


def enabled(settings):
    return bool(settings.get('path'))


def messages(path):
    if path.is_dir():
        for file in sorted(path.glob('*.eml'), reverse=True)[:CAP]:
            if file.stat().st_size <= 1024 * 1024:
                yield BytesParser(policy=policy.default).parsebytes(file.read_bytes())
    elif path.suffix.lower() == '.eml':
        if path.stat().st_size <= 1024 * 1024:
            yield BytesParser(policy=policy.default).parsebytes(path.read_bytes())
    elif path.is_file():
        box = mailbox.mbox(path, factory=BytesParser(policy=policy.default).parse, create=False)
        try:
            for key in list(box.keys())[-CAP:]:
                yield box[key]
        finally:
            box.close()
    else:
        raise OSError('The alert export is unavailable.')


def read(fetch, queries, settings, *, languages=()):
    hits = {}
    for message in messages(Path(settings['path'])):
        subject = str(message.get('Subject', ''))
        if not posting_text.phrase('alert', subject, languages):
            continue
        for part in message.walk():
            if part.get_content_type() in ('text/plain', 'text/html') and not part.is_attachment():
                content = unescape(part.get_content()[:1024 * 1024])
                matches = list(LINK.finditer(content))[:CAP]
                for index, match in enumerate(matches):
                    url = 'https://www.linkedin.com/jobs/view/' + match[2]
                    before = matches[index - 1].end() if index else 0
                    context = content[max(before, match.start() - 500):match.start()]
                    visible = re.sub(r'<[^>]+>', '\n', context)
                    details = posting_text.alert_details(visible, languages)
                    title = details.get('title') or (match[1] or '').replace('-', ' ')
                    company = details.get('company', '')
                    if url not in hits or company and title:
                        row = dict(url=url, title=title.strip(), company=company.strip())
                        stamps = re.findall(r'<time\b[^>]*\bdatetime=["\']([^"\']+)', context, re.I)
                        date = posting_text.labelled_posted_day(visible, languages)
                        dates = {stamp for value in stamps if (stamp := posting_text.absolute_day(value, languages))}
                        if date or len(dates) == 1:
                            row['posted_on'] = date or dates.pop()
                            place = posting_text.alert_place(visible, languages)
                            row.update(place_text=place, remote=posting_text.remote_location(place, languages))
                        if url not in hits or row.get('posted_on') or not hits[url].get('posted_on'):
                            hits[url] = row
    return list(hits.values())[:CAP]
