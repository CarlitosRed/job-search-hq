"""Check posting text and its link for common warning signs without network access."""
import ipaddress
from pathlib import Path
import re
import sys
from urllib.parse import unquote, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
from source_capabilities import MESSAGING_LINK_HOSTS, SHARED_JOB_HOSTS, FORM_BUILDERS_BY_PATH, FREE_SITE_HOSTS, PERSONAL_EMAIL_DOMAINS, SHORT_LINK_HOSTS


def _company_key(value):
    return ''.join(char for char in value.casefold() if char.isalnum())


def _host_matches(host, domains):
    return any(host == domain or host.endswith('.' + domain) for domain in domains)


SECOND_LEVEL = {'co', 'com', 'org', 'net', 'ac', 'gov', 'edu', 'ne', 'or'}


def _registrable(host):
    """The owner part of a host: its last two labels, or three after a two-letter country code with co/com/org-style labels. A rough rule, no public-suffix list."""
    labels = [label for label in host.lower().strip('.').split('.') if label]
    keep = 3 if len(labels) >= 3 and len(labels[-1]) == 2 and labels[-2] in SECOND_LEVEL else 2
    return '.'.join(labels[-keep:])


def _employer_domain(domain, link_host, name):
    """An email domain counts as the employer's only when it shares the link's owner domain (not a shared job
    platform), or its own owner label is exactly the company name with no extra hyphens or words. A lookalike
    spelled exactly like the company still passes: without a known employer domain it cannot be told apart."""
    owner = _registrable(domain)
    if (link_host and not _is_ip(link_host) and not _host_matches(owner, SHARED_JOB_HOSTS)
            and owner == _registrable(link_host)):
        return True
    return bool(name) and name != 'unknown' and owner.split('.')[0] == name


def _is_ip(host):
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


EMAIL = re.compile(r'[\w.+-]+@([a-z0-9-]+(?:\.[a-z0-9-]+)+)', re.I)
NO_EXPERIENCE = re.compile(r'\bno (?:prior )?experience (?:is )?(?:needed|required)\b', re.I)
PAY_AMOUNT = re.compile(
    r'\$\s*(\d[\d,]*(?:\.\d+)?)(\s*k\b)?'
    r'(?:\s*(?:per\s+|/\s*|an?\s+)?(hour|day|week|month|year)(?:ly)?\b)?', re.I)
HIGH_PAY = dict(zip(('hour', 'day', 'week', 'month', 'year'), (50, 500, 2000, 8000, 100000)))
TRANSACTIONS = (
    (r'\b(?:training|starter|registration|application) fees?\b', 'The posting mentions a fee for applicants.'),
    (r'\b(?:buy|purchase|pay for)\b[^.!?]{0,50}\bequipment\b', 'The posting asks you to buy equipment.'),
    (r'\b(?:deposit|cash)\b[^.!?]{0,45}\b(?:check|cheque)\b|\b(?:check|cheque)\b[^.!?]{0,45}\b(?:deposit|cash)\b',
     'The posting mentions depositing or cashing a check.'),
    (r'\b(?:gift cards?|wire transfers?)\b', 'The posting mentions gift cards or wire transfers.'),
)
# The app must be where you are sent (via/on/through it, or its number or handle), not a product you build.
CHAT = re.compile(r'\b(?:via|on|through|over|using)\s+(?:(?:the|our|a)\s+)?(?:telegram|whatsapp|(?-i:Signal))\b'
                  r'|\b(?:telegram|whatsapp|(?-i:Signal))\s+(?:number|id|handle|account|group|interview)s?\b', re.I)
URL_HOST = re.compile(r'(?:https?://|\bwww\.)([a-z0-9.-]+)', re.I)
CONTACT = re.compile(r'\b(?:interview(?:s|ed|ing)?|contact|reach|message|chat|recruiters?|hiring manager|send|submit|share|'
                     r'apply|application|resume|résumé|cv|text|add)\b', re.I)
PRIVATE_DETAILS = re.compile(
    r'\b(?:bank account (?:details|information|number)|social security number|ssn|passport cop(?:y|ies)|cop(?:y|ies) of your passport)\b', re.I)


def check_posting(link='', company='', text=''):
    flags = []

    def add(area, level, message):
        flags.append({'area': area, 'level': level, 'text': message})

    try:
        parts = urlsplit(link.strip())
        host = (parts.hostname or '').rstrip('.').lower()
        path = unquote(parts.path)
    except ValueError:
        host, path = '', ''

    name = _company_key(company)
    if not name or name == 'unknown':
        add('company', 'check', 'The employer is unnamed or unknown.')
    elif name not in _company_key(text) and name not in _company_key(host + '/' + path):
        add('company', 'check', 'The company name does not appear in the posting or its link.')

    if not host or parts.scheme not in ('http', 'https'):
        add('link', 'check', 'There is no usable link to the posting.')
    else:
        if parts.scheme == 'http':
            add('link', 'check', 'The link uses an unsecured connection.')
        if _is_ip(host):
            add('link', 'risky', 'The link uses an IP address instead of a website name.')
        if _host_matches(host, SHORT_LINK_HOSTS):
            add('link', 'check', 'Short link hides the real site.')
        form_path = FORM_BUILDERS_BY_PATH.get(host)
        if _host_matches(host, FREE_SITE_HOSTS) or (form_path and (path == form_path or path.startswith(form_path + '/'))):
            add('link', 'risky', 'The link opens a public site or form builder.')

    if NO_EXPERIENCE.search(text):
        for amount, thousands, period in PAY_AMOUNT.findall(text):
            value = float(amount.replace(',', '')) * (1000 if thousands else 1)
            if value >= HIGH_PAY.get(period.lower(), 2000):
                add('salary', 'risky', 'The posting offers unusually high pay with no experience required.')
                break
    for pattern, message in TRANSACTIONS:
        if re.search(pattern, text, re.I):
            add('salary', 'risky', message)

    domains = [domain.lower() for domain in EMAIL.findall(text)]
    if any(_host_matches(domain, PERSONAL_EMAIL_DOMAINS) for domain in domains):
        add('contact', 'risky', 'The posting uses a personal email address for contact.')
    elif domains and any(not _employer_domain(domain, host, name) for domain in domains):
        # Free-mail providers not in the list (the public repo cannot name some of them) still land here.
        add('contact', 'check', "The contact email's domain could not be matched to the company or its posting link.")
    # A chat-app link in a posting is itself the instruction; app names need a contact word in the same sentence.
    links = [host.lower() for host in URL_HOST.findall(text)]
    if (any(_host_matches(host, MESSAGING_LINK_HOSTS) for host in links)
            or any(CHAT.search(line) and CONTACT.search(line) for line in re.split(r'[.!?\n]\s', text + ' '))):
        add('contact', 'risky', 'The posting directs you to a messaging app for contact or interviews.')
    if PRIVATE_DETAILS.search(text):
        add('contact', 'risky', 'The posting mentions sensitive banking or identity details.')

    verdict = 'risky' if any(flag['level'] == 'risky' for flag in flags) else 'check' if flags else 'clear'
    labels = {'risky': 'Looks risky: check before applying', 'check': 'Check these before applying',
              'clear': 'No red flags found'}
    return {'verdict': verdict, 'label': labels[verdict], 'flags': flags}
