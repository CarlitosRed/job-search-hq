"""Phrase and field parsers for public posting text and evidence values."""
from datetime import date, timedelta
from functools import cache
import re
import unicodedata
from urllib.parse import unquote


PACKS = {
    'en': {
        'name': 'English',
        'remote': r'remote|anywhere|distributed',
        'remote_statement': r'(?:(?:this|the) (?:role|job|position) is )?fully remote',
        'mode': {'hybrid': r'hybrid', 'onsite': r'on site|onsite|in office'},
        'location_filler': r'remote|anywhere|distributed|hybrid|office|home|based',
        'worldwide': r'worldwide|anywhere|global',
        'unrestricted': r'worldwide|anywhere',
        'visa_refusal': r'no visa sponsorship|unable to sponsor|without sponsorship',
        'authorization': r'must already be authorized to work',
        'visa_offer': r'visa sponsorship|sponsor a visa|sponsor your visa|will sponsor|we sponsor',
        'sponsorship_negation': (r"no|not|none|never|unable|without|cannot|can't|won't|don't|doesn't|isn't|aren't|"
                                 r"unavailable|unless|n/a"),
        'relocation_offer': r'relocation',
        'relocation_refusal': r'no relocation|without relocation assistance|relocation is not (?:offered|available|provided)|relocation will not be provided',
        'years': r'\b(\d{1,2})\s*(?:\+|(?:-|–|to)\s*\d{1,2})?\s*years?\b',
        'relative': r'(?:posted )?(?:(?P<today>today)|(?P<yesterday>yesterday)|(?P<days>\d{1,5}) days? ago|(?P<hours>\d{1,5}) hours? ago)',
        'older_label': r'posted 30\+ days ago',
        'closed': (r'no longer accepting (?:new )?applications|'
                   r'(?:this|the) (?:position|job|role) (?:has been|is|was) filled|'
                   r'(?:this|the) (?:job|position|posting|role) (?:is |was )?no longer available|'
                   r'(?:this|the) (?:posting|job|position|role) (?:has been |has |is |was )closed|'
                   r'(?:this|the) (?:posting|job|requisition) (?:has|is) expired|job expired'),
        'closed_qualifier': (r'\b(until|once|when|after|if|will|from|starting|via|through)\b'
                             r'|\bby\s+(?:email|post)\b|\bapply\s+(?:through|on|at)\b'
                             r'|\b(?:on|by)\s+(?:\d|[A-Z][a-z]+\s+\d|'
                             r'(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)\b)'),
        'signin': r'(?:please )?(?:sign|log) in to (?:view|continue)|you don.t have permission to access',
        'signin_label': r'(?:please )?(?:sign in|log in|login)',
        'access': r'access denied|forbidden',
        'bot_heading': r'just a moment',
        'bot_label': r'captcha|human verification',
        'bot': (r"verif(?:y|ies|ying) (?:that )?you(?: are|['’]re) (?:a human|human|not a (?:bot|robot))|"
                r'checking your browser|performing (?:a )?security verification|'
                r'enable javascript and cookies to continue|complete the (?:security check|captcha)'),
        'soft_missing': r'(?:page|job|posting) (?:was )?not found|the requested page (?:could not|cannot) be found',
        'careers': r'jobs?|careers?|vacanc\w*',
        'alert': r'job alerts?',
        'alert_title': r'job title|title',
        'alert_company': r'company',
        'employer_separator': ' at ',
        'slug_separator': '-at-',
        'months': ('jan january', 'feb february', 'mar march', 'apr april', 'may', 'jun june',
                   'jul july', 'aug august', 'sep sept september', 'oct october', 'nov november', 'dec december'),
        'present': r'present',
        'role_range': r'\s+to\s+',
        'evidence_level': r'verified|stated',
        'missing': (r"\b(no|not|never|nothing|none|isn't|aren't|wasn't|doesn't|without|lacks?|lacking|missing|absent|unclear|unknown)\b"
                    r"[^.;]*\b(evidence|mention(ed|s)?|shown|shows?|found|listed|covered|present|demonstrated|documented|stated|"
                    r"information|indication|record(ed)?)\b"
                    r"|\bevidence\b[^.;]*\b(missing|absent|lacking|silent|does not say|doesn't say|does not mention|"
                    r"doesn't mention|does not show|doesn't show)\b"
                    r"|^\W*(not|none|nothing|missing|absent|unknown|n/a)\W*$"),
        'affirms': r'\b(only|instead|rather|but|limit|shows? (other|that|a|an|the)|rules? out|says|states)\b',
        'stop_words': 'the and or for with jobs job roles role to in a an'.split(),
    },
    'es': {
        'name': 'Spanish',
        'remote': r'trabajo en remoto|en remoto|(?:trabajo|puesto|empleo|modalidad) remot[oa]|(?:100\s*%|totalmente) remot[oa]',
        'remote_label': r'remot[oa]|teletrabajo',
        'remote_refusal': (r'no (?:es |se permite |se ofrece )?(?:un )?(?:trabajo )?remot[oa]|'
                           r'sin (?:opci[oó]n de )?(?:trabajo en remoto|teletrabajo)|'
                           r'trabajo remot[oa] no (?:permitid[oa]|disponible)'),
        'remote_statement': r'(?:(?:este|el) (?:trabajo|puesto|empleo) es )?(?:totalmente|100\s*%) remot[oa]',
        'mode': {'hybrid': r'modalidad h[ií]brida|trabajo h[ií]brido|h[ií]brid[oa]',
                 'onsite': r'modalidad presencial|trabajo presencial|presencial|en oficina'},
        'location_filler': r'trabajo en remoto|en remoto|(?:trabajo|puesto|empleo|modalidad) remot[oa]|(?:100\s*%|totalmente) remot[oa]|remot[oa]|teletrabajo|h[ií]brid[oa]|presencial',
        'worldwide': r'(?:desde )?(?:cualquier parte del mundo|todo el mundo)|a nivel mundial|sin restricci[oó]n geogr[aá]fica',
        'unrestricted': (r'(?:trabaj[ao]r?|puesto remot[oa]) desde (?:cualquier parte del mundo|todo el mundo)|'
                         r'(?:teletrabajo|trabajo remot[oa]) (?:desde cualquier pa[ií]s|a nivel mundial)|'
                         r'sin restricci[oó]n geogr[aá]fica'),
        'visa_refusal': (r'sin patrocinio de visados?|sin patrocinio de visas?|'
                         r'no (?:se ofrece|ofrecemos|proporcionamos|se proporciona) patrocinio de (?:visas?|visados?)'),
        'authorization': r'(?:debes|debe) contar con (?:un )?permiso de trabajo',
        'visa_offer': (r'(?:ofrecemos|se ofrece|proporcionamos|incluye|incluimos) patrocinio de (?:visas?|visados?)|'
                       r'patrocinamos (?:tu|su|la) (?:visa|visado)|(?:patrocinio de (?:visa|visado)) (?:disponible|incluido)'),
        'visa_label': r'patrocinio de (?:visas?|visados?)',
        'sponsorship_negation': r'no est[aá] disponible|no se incluye|no est[aá] incluido|no patrocinamos',
        'relocation_offer': (r'(?:apoyo|ayuda|asistencia|paquete) (?:de |para (?:la )?)reubicaci[oó]n|'
                             r'(?:ofrecemos|se ofrece|incluye|incluimos) (?:la )?reubicaci[oó]n|'
                             r'(?:ayudamos|te ayudamos|le ayudamos) a (?:reubicarte|reubicarse|mudarte|mudarse)|'
                             r'(?:ayuda|asistencia|apoyo) (?:de |(?:con|para) (?:la )?)(?:mudanza|reubicaci[oó]n)|'
                             r'cubrimos (?:los )?gastos (?:de |del )traslado|'
                             # A bare mention counts, like English "relocation": offers are never hidden.
                             r'reubicaci[oó]n'),
        'relocation_refusal': (r'(?:sin|no (?:se ofrece|ofrecemos|incluye|incluimos|est[aá] disponible)) '
                               r'(?:(?:un|una|el|la) )?(?:(?:apoyo|ayuda|asistencia|paquete) (?:de |para (?:la )?))?(?:reubicaci[oó]n|mudanza)|'
                               r'(?:reubicaci[oó]n|mudanza) no (?:incluida|disponible)|por (?:tu|su) cuenta|por cuenta propia|'
                               r'no (?:se ofrece|ofrecemos|cubrimos) (?:los )?gastos (?:de |del )traslado|'
                               r'no (?:te |le )?ayudamos a (?:reubicarte|reubicarse|mudarte|mudarse)'),
        'years': (r'\b(\d{1,2})\s*(?:\+|(?:-|–|a)\s*\d{1,2})?\s*años?\s+de experiencia\b|'
                  r'\b(?:se requieren|al menos|m[ií]nimo(?: de)?|experiencia de)\s+'
                  r'(\d{1,2})\s*(?:\+|(?:-|–|a)\s*\d{1,2})?\s*años?\b|'
                  r'^\s*(\d{1,2})\s*(?:\+|(?:-|–|a)\s*\d{1,2})?\s*años?[.!]?\s*$'),
        'relative': r'(?:publicad[oa] )?(?:(?P<today>hoy)|(?P<yesterday>ayer)|hace (?:(?P<days>\d{1,5}) d[ií]as?|(?P<hours>\d{1,5}) horas?))',
        'older_label': r'(?:publicad[oa] )?hace (?:30\+|m[aá]s de 30) d[ií]as',
        'closed': (r'ya no (?:se aceptan|aceptamos|se admiten) (?:nuevas )?(?:solicitudes|postulaciones|candidaturas)|'
                   r'no se aceptan m[aá]s (?:solicitudes|postulaciones|candidaturas)|'
                   r'(?:esta |la )(?:vacante|oferta|posici[oó]n) (?:ya no est[aá] disponible|'
                   r'(?:est[aá]|ha sido|fue) (?:cerrada|cubierta|ocupada)|ha (?:caducado|expirado))|'
                   r'(?:este |el )puesto (?:ya no est[aá] disponible|(?:est[aá]|ha sido|fue) (?:cerrado|cubierto|ocupado))|'
                   r'(?:oferta|vacante) (?:caducada|expirada)'),
        'closed_qualifier': (r'\b(?:si|cuando|hasta|una vez que|a partir de|despu[eé]s de|'
                             r'por correo|a trav[eé]s de|excepto|salvo)\b|\b(?:el|antes del)\s+\d'),
        'signin': r'inici[ae] sesi[oó]n para (?:ver|continuar|acceder)|debes iniciar sesi[oó]n|no tienes permiso para acceder',
        'signin_label': r'inici[ae] sesi[oó]n|iniciar sesi[oó]n',
        'access': r'acceso denegado',
        'bot_heading': r'un momento por favor',
        'bot_label': r'verificaci[oó]n humana',
        'bot': r'verific[ae] que (?:eres|es|sea) human[oa]|comprobando (?:tu|su) navegador|complet[ae] (?:el captcha|la verificaci[oó]n de seguridad)',
        'soft_missing': r'p[aá]gina no encontrada|no se encontr[oó] la p[aá]gina solicitada',
        'careers': r'empleos?|vacantes?|trabajos?|ofertas-de-empleo',
        'alert': r'alertas? (?:de empleo|de trabajo|de vacantes)',
        'alert_title': r't[ií]tulo(?: del (?:empleo|puesto))?|nombre del puesto|puesto',
        'alert_company': r'empresa|compa[ñn][ií]a',
        'employer_separator': ' en ',
        'employer_name': r'(?:[A-ZÁÉÍÓÚÜÑ0-9]|[a-záéíóúüñ]+[A-ZÁÉÍÓÚÜÑ]).*',
        'slug_separator': '-en-',
        'months': ('ene enero', 'feb febrero', 'mar marzo', 'abr abril', 'may mayo', 'jun junio',
                   'jul julio', 'ago agosto', 'sep sept set septiembre setiembre', 'oct octubre', 'nov noviembre', 'dic diciembre'),
        'present': r'actualidad|presente|en curso',
        'role_range': r'\s+(?:a|hasta)\s+',
        'evidence_level': r'verificad[oa]|declarad[oa]',
        'missing': (r'\b(?:no hay|no existe|falta) (?:evidencia|informaci[oó]n|constancia)\b|'
                    r'\b(?:no (?:se )?(?:menciona|documenta|indica|acredita|consta)|sin evidencia de)\b|'
                    r'\bevidencia\b[^.;]*\b(?:ausente|insuficiente|no muestra|no menciona)\b|'
                    r'^\W*(?:desconocid[oa]|sin datos|no consta)\W*$'),
        'affirms': r'\b(?:solo|solamente|en cambio|sin embargo|pero|descarta|demuestra que|afirma|indica que)\b',
        'stop_words': 'de del la las el los y o para con en un una empleo empleos puesto puestos trabajo trabajos'.split(),
    },
}


def profile_languages(profile):
    return (profile or {}).get('search', {}).get('posting_languages', ())


def language_code(value):
    return str(value or '').strip().lower().replace('_', '-').split('-', 1)[0]


def reply_language(preference=None, browser=None):
    """Resolve an explicit preference or an ordered browser language list."""
    candidates = [preference] if preference else []
    if not candidates:
        weighted = []
        for entry in str(browser or '').split(','):
            tag, _, weight = entry.strip().partition(';')
            try:
                quality = float(weight.strip()[2:]) if weight.strip().startswith('q=') else 1
            except ValueError:
                continue
            if 0 < quality <= 1:
                weighted.append((tag, quality))
        candidates = [tag for tag, _ in sorted(weighted, key=lambda item: -item[1])]
    for candidate in candidates:
        code = language_code(candidate.split(';', 1)[0])
        if code in PACKS:
            return code
    return 'en'


def selected(languages=()):
    return tuple(dict.fromkeys(map(language_code, languages))) if languages else tuple(PACKS)


def values(key, languages=()):
    return tuple(PACKS[code][key] for code in selected(languages) if key in PACKS.get(code, {}))


@cache
def compiled(pattern, flags=re.I):
    return re.compile(pattern, flags)


def phrase(key, text, languages=()):
    return any(compiled(r'(?<!\w)(?:' + pattern + r')(?!\w)').search(text)
               for pattern in values(key, languages))


def label(key, text, languages=()):
    return any(compiled(pattern).fullmatch(text) for pattern in values(key, languages))


def sentences(text):
    return [part.strip() for part in re.split(r'(?<=[.!?])\s+|[\r\n]+', text or '') if part.strip()]


def remote_location(text, languages=()):
    # A short location field can contain a standalone mode label.
    if phrase('remote_refusal', text, languages):
        return False
    return phrase('remote', text, languages) or any(
        label('remote_label', part.strip(), languages) for part in re.split(r'[·,|()/–-]', text))


def work_mode(text, languages=()):
    for modes in values('mode', languages):
        for mode, pattern in modes.items():
            if compiled(r'\b(?:' + pattern + r')\b').search(text):
                return mode
    return 'remote' if remote_location(text, languages) else None


def location_scope(text, languages=()):
    for pattern in values('location_filler', languages):
        text = compiled(r'\b(?:' + pattern + r')\b').sub(' ', text)
    return ' '.join(re.findall(r'\w+', text.casefold()))


def visa_refused(text, languages=()):
    return phrase('visa_refusal', text, languages) or phrase('authorization', text, languages)


def offers_help(text, languages=(), *, check_relocation_refusals=False, visa_only=False):
    spanish = ('es',) if 'es' in selected(languages) else ()
    for sentence in sentences(text):
        visa_refused = phrase('visa_refusal', sentence, languages)
        visa_offered = (phrase('visa_offer', sentence, languages)
                        or label('visa_label', sentence.rstrip('.'), languages))
        if visa_offered and not visa_refused and not (
                visa_only and phrase('sponsorship_negation', sentence, languages)):
            return True
        if visa_only:
            continue
        if (spanish and phrase('relocation_offer', sentence, spanish)
                and not phrase('relocation_refusal', sentence, spanish)):
            return True
        # Preserve the existing interpretation of English relocation text.
        if ('en' in selected(languages) and not visa_refused and phrase('relocation_offer', sentence, ('en',))
                and not (check_relocation_refusals and phrase('relocation_refusal', sentence, ('en',)))):
            return True
    return False


def experience_years(text, languages=()):
    return [int(value) for pattern in values('years', languages)
            for match in compiled(pattern).finditer(text) for value in match.groups() if value]


def relative_day(text, today, languages=(), *, allow_hours=False):
    for pattern in values('relative', languages):
        match = compiled(pattern).fullmatch(' '.join(str(text or '').split()))
        if match and (allow_hours or match['hours'] is None):
            days = int(match['days'] or 0) + bool(match['yesterday']) + int(match['hours'] or 0) // 24
            if days < min(36501, today.toordinal()):
                return today - timedelta(days=days)
    return None


def closed_notice(text, languages=()):
    for sentence in sentences(text):
        if phrase('closed', sentence, languages) and not any(
                compiled(pattern).search(sentence) for pattern in values('closed_qualifier', languages)):
            return sentence[:200]
    return ''


def bot_check(text, languages=()):
    sample = text[:2000].strip()
    first = sample.partition('\n')[0].rstrip('.!…').strip()
    return (label('bot_heading', first, languages) or label('bot_label', sample.rstrip('.!'), languages)
            or phrase('bot', ' '.join(sample.split()), languages))


def blocked_page(text, languages=()):
    sample = text[:2000].strip()
    return (bot_check(sample, languages) or phrase('signin', sample, languages)
            or any(label(key, line.strip().rstrip('.!…'), languages)
                   for line in sentences(sample) for key in ('signin_label', 'access')))


class StructuredPosting(str):
    """Text extracted from a structured posting record, with its presence preserved."""

    structured_posting = True


def posting_present(text, title='', languages=()):
    if getattr(type(text), 'structured_posting', False):
        return bool(text.strip())
    # The title is a literal phrase, independent of the configured posting languages.
    if title and not phrase('soft_missing', text, languages):
        text_words, title_words = (re.findall(r'\w+', unicodedata.normalize('NFKC', part).casefold())
                                   for part in (text, title))
        if title_words and (' ' + ' '.join(title_words) + ' ') in (' ' + ' '.join(text_words) + ' '):
            return True
    return False


def careers_path(path, languages=()):
    return any(label('careers', part, languages) for part in unquote(path).split('/') if part)


def alert_details(text, languages=()):
    details = {}
    for line in text.splitlines():
        key, sep, value = line.partition(':')
        if sep:
            for field in ('title', 'company'):
                if label('alert_' + field, key.strip(), languages) and value.strip():
                    details[field] = value.strip()
    return details


def absolute_day(value, languages=()):
    """Read an absolute calendar date without interpreting age labels."""
    value = value.strip()
    iso = re.fullmatch(r'(\d{4}-\d{2}-\d{2})(?:[T ].*)?', value)
    if iso:
        try:
            return date.fromisoformat(iso[1]).isoformat()
        except ValueError:
            return ''
    match = re.fullmatch(
        r'(?:(\d{1,2})\s+(?:de\s+)?([^\W\d_]+)\.?|([^\W\d_]+)\.?\s+(\d{1,2})),?\s+(?:de\s+)?(\d{4})',
        value.casefold())
    if match:
        first, month_first, month_last, last, year = match.groups()
        for months in values('months', languages):
            for month, names in enumerate(months, 1):
                if (month_first or month_last) in names.split():
                    try:
                        return date(int(year), month, int(first or last)).isoformat()
                    except ValueError:
                        return ''
    return ''


def alert_place(text, languages=()):
    for line in text.splitlines():
        key, sep, value = line.partition(':')
        if sep and key.strip().casefold() in ('location', 'place', 'ubicación', 'localização'):
            return value.strip()
    return ''


def labelled_posted_day(text, languages=()):
    label = r'posted on|date posted|publicado(?:\s+el)?'
    value = r'\d{4}-\d{2}-\d{2}|\d{1,2}\s+(?:de\s+)?[^\W\d_]+\.?(?:\s+de)?\s+\d{4}|[^\W\d_]+\.?\s+\d{1,2},?\s+\d{4}'
    for match in re.finditer(rf'\b(?:{label})\s*:?\s*({value})\b', text, re.I):
        if day := absolute_day(match[1], languages):
            return day
    return ''


def feed_title(value, languages=()):
    for code in selected(languages):
        pack = PACKS.get(code)
        if pack:
            role, found, company = value.rpartition(pack['employer_separator'])
            role, company = role.strip(), company.strip()
            name = pack.get('employer_name')
            if found and role and company and (not name or compiled(name, 0).fullmatch(company)):
                return role, company
    return value.strip(), ''


def month_day(value, languages=()):
    match = re.fullmatch(r'([^\W\d_]+)\.?\s+(?:de\s+)?([0-9]{4})', value.strip().casefold())
    if match and int(match[2]):
        for months in values('months', languages):
            for month, names in enumerate(months, 1):
                if match[1] in names.split():
                    return date(int(match[2]), month, 1)
    return None


def role_range(value, languages=()):
    for pattern in values('role_range', languages):
        parts = compiled(pattern).split(value, maxsplit=1)
        if len(parts) == 2:
            return parts
    return value, ''


def only_missing(note, languages=()):
    clauses = [clause.strip() for clause in re.split(r'[.;!?]+', str(note or '')) if clause.strip()]
    return all(any(compiled(pattern).search(clause) for pattern in values('missing', languages))
               and not any(compiled(pattern).search(clause) for pattern in values('affirms', languages))
               for clause in clauses)


def keywords(query, languages=()):
    stop = {word for words in values('stop_words', languages) for word in words}
    terms = re.findall(r'[\w+#.-]{2,}', query)
    return tuple(dict.fromkeys(term.casefold() for term in terms
                              if term.isupper() or term.casefold() not in stop))[:30]
