"""Read public form questions without sending applicant data or submitting a form."""
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
import link_fetch
from source_capabilities import EMPLOYER_POSTING_HOSTS

ASHBY_QUERY = (
    'query ApiJobPosting($organizationHostedJobsPageName: String!, $jobPostingId: String!) { '
    'jobPosting(organizationHostedJobsPageName: $organizationHostedJobsPageName, jobPostingId: $jobPostingId) '
    '{ id title applicationForm { sections { title fieldEntries { ... on FormFieldEntry '
    '{ id field isRequired } } } } } }'
)
GREENHOUSE_TYPES = {'input_text': 'text', 'textarea': 'long_text', 'multi_value_single_select': 'choice',
                    'multi_value_multi_select': 'multi_choice', 'boolean': 'yes_no', 'input_file': 'file'}
ASHBY_TYPES = {'String': 'text', 'Email': 'text', 'Phone': 'text', 'LongText': 'long_text',
               'ValueSelect': 'choice', 'MultiValueSelect': 'multi_choice', 'Boolean': 'yes_no', 'File': 'file'}
LEVER_TYPES = {'text': 'text', 'textarea': 'long_text', 'multiple-choice': 'choice',
               'multiple-select': 'multi_choice', 'file': 'file'}
EEO = r'\b(?:gender|race|ethnicity|disability|disabled|veterans?|sexual orientation|pronouns?|demographics?|voluntary self[- ]identification)\b'
PAY = (r'\b(?:salar(?:y|ies)|compensation|pay|rates?|contract (?:type|preferences?|role|position|work|basis)|type of contract|'
       r'(?:open|willing|interested) (?:to|in) (?:a |an )?(?:\d+[- ]month )?contract|employment type|type of employment|'
       r'full[- ]time or part[- ]time)\b')
DETAILS = (
    r'^name\W*$|\b(?:first|last|full|legal|preferred|your) name\b|\bname you\b|\b(?:e-?mail|phone|address|linked\s?in|git\s?hub|website|portfolio url|location|countr(?:y|ies)|'
    r'city|residence|time\s*zone|authori[sz](?:ed|ation)|eligib(?:le|ility)|permits?|visas?|sponsorship|'
    r'relocat\w*|do you (?:currently )?(?:live|reside) in|(?:are|were) you (?:currently )?(?:working|employed) (?:at|for|by)|current(?:ly)? (?:employer|company|job title|title)|when (?:can|could|would) you (?:start|join)|available to start|availability|where (?:are|do) you (?:\w+ ){0,2}(?:located|live|living|based|reside)|(?:are|is) you(?:r)? (?:\w+ ){0,2}(?:located|based|living|residing) (?:in|at|out of)|notice period|start date|how did you hear|referrals?|previously (?:worked|been employed|applied|interviewed) (?:at|for|by|with)|have you (?:ever |previously )?(?:worked|been employed|interned|consulted) (?:at|for|by)|have you (?:ever |previously )?applied (?:to|for|at|with)|employed by|(?:worked|been employed|interned|consulted) (?:at|for|with) (?:us|our (?:company|team|organi[sz]ation))|former (?:employee|intern|contractor)|employment agreements?|non-?compete|restrictive covenants?|accommodations?)\b'
)
UPLOAD = r'\b(?:upload|attach)\b.*\b(?:file|resume|cv|cover letter|document)\b|^(?:resume(?:/cv)?|cv)\b'


def classify(label, type):
    if type == 'file':
        return 'file'
    label = re.sub(r'(?<=[a-z])(?=[A-Z])', ' ', label).replace('_', ' ')
    for group, pattern in (('eeo', EEO), ('pay', PAY), ('details', DETAILS), ('file', UPLOAD)):
        if re.search(pattern, label, re.I):
            return group
    return 'question'


def form_source(link):
    if not isinstance(link, str) or len(link) > 2000:
        return None
    try:
        parts = urlsplit(link)
        if parts.scheme not in ('https', 'http') or parts.port not in (None, 80, 443) or '@' in parts.netloc:
            return None
        host = parts.hostname
    except ValueError:
        return None
    if url := link_fetch.greenhouse_api(link):
        return {'provider': 'greenhouse', 'url': url + '?questions=true', 'body': None}
    if host == EMPLOYER_POSTING_HOSTS['ashby']['posting']:
        match = re.fullmatch(r'/([\w-]+)/([\w-]+)(?:/application)?/?', parts.path, re.ASCII)
        if match:
            org, job = match.groups()
            body = {'operationName': 'ApiJobPosting', 'query': ASHBY_QUERY,
                    'variables': {'organizationHostedJobsPageName': org, 'jobPostingId': job}}
            return {'provider': 'ashby', 'url': f'https://{host}/api/non-user-graphql?op=ApiJobPosting', 'body': body}
    if host in EMPLOYER_POSTING_HOSTS['lever']:
        match = re.fullmatch(r'/([\w-]+)/([\w-]+)(?:/apply)?/?', parts.path, re.ASCII)
        if match:
            org, job = match.groups()
            return {'provider': 'lever', 'url': f'https://{host}/{org}/{job}/apply', 'body': None}
    return None


def _object(value):
    return value if isinstance(value, dict) else {}


def _items(value):
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _options(values, key, kind):
    options = [item[key] for item in _items(values) if isinstance(item.get(key), str) and item[key].strip()]
    return options or (['Yes', 'No'] if kind == 'yes_no' else [])


def _question(key, label, kind, required, options, group=None):
    return {'id': str(key), 'label': label.strip(), 'type': kind, 'required': bool(required),
            'options': options, 'group': 'file' if kind == 'file' else group or classify(label, kind)}


def parse_greenhouse(data):
    data = _object(data)
    groups = [(_items(data.get(key)), None) for key in ('questions', 'location_questions')]
    groups.extend((_items(section.get('questions')), 'eeo') for section in _items(data.get('compliance')))
    demographic = data.get('demographic_questions')
    groups.append((_items(demographic.get('questions') if isinstance(demographic, dict) else demographic), 'eeo'))
    questions = []
    for group, override in groups:
        for item in group:
            label, fields = item.get('label'), _items(item.get('fields'))
            if not isinstance(label, str) or not label.strip() or not fields or not fields[0].get('name'):
                continue
            field = fields[0]
            kind = 'file' if any(f.get('type') == 'input_file' for f in fields) else GREENHOUSE_TYPES.get(field.get('type'), 'other')
            questions.append(_question(field['name'], label, kind, item.get('required'),
                                       _options(field.get('values'), 'label', kind), override))
    return questions


def parse_ashby(data):
    data = _object(data)
    if data.get('errors'):
        return []
    posting = _object(_object(data.get('data')).get('jobPosting'))
    questions = []
    for section in _items(_object(posting.get('applicationForm')).get('sections')):
        for entry in _items(section.get('fieldEntries')):
            field = _object(entry.get('field'))
            label, key = field.get('title'), entry.get('id') or field.get('id')
            if not isinstance(label, str) or not label.strip() or not key:
                continue
            kind = ASHBY_TYPES.get(field.get('type'), 'other')
            questions.append(_question(key, label, kind, entry.get('isRequired'),
                                       _options(field.get('selectableValues'), 'label', kind)))
    return questions


class _LeverTemplates(HTMLParser):
    def __init__(self):
        super().__init__()
        self.questions = []
        self.ids = set()

    def handle_starttag(self, tag, attrs):
        if tag != 'input':
            return
        attrs = dict(attrs)
        name = attrs.get('name') or ''
        match = re.fullmatch(r'(cards|surveysResponses)\[([^\]]+)\]\[baseTemplate\]', name)
        if not match or (attrs.get('type') or '').lower() != 'hidden':
            return
        try:
            card = _object(json.loads(attrs.get('value') or ''))
        except ValueError:
            return
        category, card_id = match.groups()
        for index, field in enumerate(_items(card.get('fields')), 1):
            label = field.get('text')
            if not isinstance(label, str) or not label.strip():
                continue
            kind = LEVER_TYPES.get(field.get('type'), 'other')
            options = _options(field.get('options'), 'text', kind)
            if kind == 'choice' and len(options) == 2 and {v.casefold() for v in options} == {'yes', 'no'}:
                kind = 'yes_no'
            key = str(field.get('id') or f'{card_id}:{index}')
            if key in self.ids:
                key = f'{card_id}:{key}'
            while key in self.ids:
                key += ':'
            self.ids.add(key)
            self.questions.append(_question(key, label, kind, field.get('required'), options,
                                            'eeo' if category == 'surveysResponses' else None))


def parse_lever(html):
    parser = _LeverTemplates()
    parser.feed(html or '')
    parser.close()
    return parser.questions


def parse_pasted(text):
    labels = [re.sub(r'^(?:[-*•]|\d+[.)])\s+', '', line.strip()) for line in text.splitlines()]
    return [_question(f'p{i}', label, 'long_text', False, [])
            for i, label in enumerate([label for label in labels if label.strip()][:40], 1)]


def _fetch(url, body=None):
    if body is not None:
        response = link_fetch.post_json(url, body)
    else:
        deadline = link_fetch.Deadline()
        try:
            response = link_fetch._get(url, 'application/json, text/html', deadline)
        finally:
            deadline.stop()
    return response[2] if response else None


def read_form(link, fetch=None):
    try:
        source = form_source(link)
        if not source or (fetch is None and link_fetch.automatic_read_disallowed(link)):
            return None
        provider = source['provider']
        markup = (fetch or _fetch)(source['url'], source['body'])
        if not markup:
            return None
        if provider == 'lever':
            questions = parse_lever(markup)
        else:
            parse = parse_greenhouse if provider == 'greenhouse' else parse_ashby
            questions = parse(json.loads(markup))
        return {'provider': provider, 'questions': questions} if questions else None
    except Exception:
        return None
