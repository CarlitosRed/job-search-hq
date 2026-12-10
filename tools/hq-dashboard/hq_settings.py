"""Owner configuration."""
from functools import cache
import json
import os
import re
import tempfile
from pathlib import Path
import importlib.util


SEARCH_KEYS_FILE = 'work/search-keys.json'
DEFAULT_WANT_WEIGHT = 0
DEFAULT_STRETCH_GAP_YEARS = 2
SEARCH_KEY_FIELDS = {
    'web_search': ('key',),
    'adzuna': ('id', 'key'),
    'jooble': ('key',),
    'careerjet': ('key',),
}


def app_root():
    """Return the folder containing the bundled settings and tools."""
    return Path(__file__).resolve().parents[2]


def data_root():
    """Resolve the data folder using the current environment and marker."""
    override = os.environ.get('JOB_SEARCH_HQ_DATA')
    if override is not None:
        return Path(override).resolve()
    app = app_root()
    if (app.parent / '.job-search-hq-data').is_file():
        return app.parent
    return app


def load_search_keys(root=None):
    """Read credentials only for the search runner and return a safe diagnostic on failure."""
    def reject_constant(_):
        raise ValueError

    path = (Path(root) if root is not None else data_root()) / SEARCH_KEYS_FILE
    try:
        values = json.loads(path.read_text(encoding='utf-8'), parse_constant=reject_constant)
    except FileNotFoundError:
        return {}, ''
    except OSError:
        return {}, f'Could not read {SEARCH_KEYS_FILE}.'
    except (ValueError, RecursionError):
        return {}, f'Use valid JSON in {SEARCH_KEYS_FILE}.'
    if not isinstance(values, dict):
        return {}, f'Use a JSON object in {SEARCH_KEYS_FILE}.'
    credentials = {}
    for name, fields in SEARCH_KEY_FIELDS.items():
        options = values.get(name, {})
        if not isinstance(options, dict) or any(
                field in options and not isinstance(options[field], str) for field in fields):
            return {}, f'Use an object with string credentials for {name} in {SEARCH_KEYS_FILE}.'
        credentials[name] = {field: options[field] for field in fields if options.get(field, '').strip()}
    return credentials, ''


@cache
def preference_module():
    spec = importlib.util.spec_from_file_location('settings_user_prefs', Path(__file__).with_name('user_prefs.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def automatic_read_hosts(root=None, *, legacy=None):
    root = Path(root) if root is not None else data_root()
    if legacy is None:
        path = root / 'profile.json'
        try:
            profile = json.loads(path.read_text(encoding='utf-8')) if path.is_file() else {}
            legacy = 'sources' not in profile.get('search', {})
        except (OSError, ValueError, AttributeError, TypeError):
            legacy = True
    module = preference_module()
    settings = load(root, defaults_root=app_root(), merge_search_engines=True, legacy_read_hosts=legacy)
    return (*module.PLATFORM_NO_READ_HOSTS, *settings['no_automatic_read_hosts'])


def load(root=None, defaults_root=None, *, merge_search_engines=False, legacy_read_hosts=None):
    """Read neutral defaults and optional private overrides on every call."""
    defaults = Path(defaults_root) if defaults_root is not None else Path(root) if root is not None else app_root()
    root = Path(root) if root is not None else data_root()
    values = json.loads((defaults / 'settings.example.json').read_text(encoding='utf-8'))
    legacy_hosts = values.get('_legacy_no_automatic_read_hosts', values.get('no_automatic_read_hosts', []))
    values = {key: value for key, value in values.items() if not key.startswith('_')}
    # Only a new settings file copied from the example opts in to manual scheduling.
    values['daily_run'].pop('times', None)
    private = root / 'settings.json'
    if legacy_read_hosts is None:
        legacy_read_hosts = not merge_search_engines
    values['no_automatic_read_hosts'] = legacy_hosts if legacy_read_hosts else []
    if private.is_file():
        overrides = json.loads(private.read_text(encoding='utf-8'))
        for key, value in overrides.items():
            if key.startswith('_'):
                continue
            if key not in values and key not in ('ai', 'tracker', 'ui', 'timezone_offset'):
                raise ValueError(f'Unknown setting: {key}')
            if key == 'search_engines' and merge_search_engines and isinstance(value, dict):
                value = preference_module().merge_engines(values[key], value)
            values[key] = value
    if 'ai_max_parallel' in values:
        parallel = values['ai_max_parallel']
        if type(parallel) is not int or not 1 <= parallel <= 4:
            raise ValueError('ai_max_parallel must be a whole number from 1 to 4.')
    links = values['owner_links']
    if not isinstance(links, list) or any(
            not isinstance(link, dict) or set(link) != {'label', 'text', 'url'}
            or any(not isinstance(link[k], str) for k in ('label', 'text', 'url'))
            or not re.fullmatch(r'[\w +./-]{1,80}', link['label'])
            or not re.fullmatch(r'[\w +@.:/()-]{0,200}', link['text'])
            or not re.fullmatch(r'https?://[^\s<>\[\]()"\x00-\x1f]{1,2000}', link['url'])
            for link in links):
        raise ValueError('owner_links needs label, text and an http(s) URL for each link.')
    if values['cv_skills_placement'] not in ('tools_tested', 'end'):
        raise ValueError('cv_skills_placement must be tools_tested or end.')
    if type(values['cv_tools_tested_min']) is not int or values['cv_tools_tested_min'] < 1:
        raise ValueError('cv_tools_tested_min must be a positive integer.')
    if not isinstance(values['cv_tool_groups'], list) or any(
            not isinstance(name, str) or not name.strip() for name in values['cv_tool_groups']):
        raise ValueError('cv_tool_groups must be a list of skill group names.')
    engines = values.setdefault('search_engines', {})
    if not isinstance(engines, dict) or any(
            not isinstance(options, dict) or type(options.get('enabled', True)) is not bool
            for options in engines.values()):
        raise ValueError('Search engine settings must be objects with a true or false enabled setting.')
    for name, options in engines.items():
        for key in ('markets', 'locales'):
            mapping = options.get(key, {})
            if not isinstance(mapping, dict) or any(
                    not isinstance(v, str) or not k.strip() or not v.strip()
                    for k, v in mapping.items()):
                raise ValueError(f'search_engines.{name}.{key} must map places to nonempty text.')
    for key in ('ai', 'tracker', 'ui', 'daily_run'):
        if not isinstance(values.get(key, {}), dict):
            raise ValueError(f'{key} must be an object.')
    if values.get('ai', {}).get('provider') not in (None, 'codex', 'claude'):
        raise ValueError('ai.provider must be null, codex or claude.')
    if (language := values.get('ui', {}).get('language')) is not None and (
            not isinstance(language, str) or not re.fullmatch(r'[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8})*', language)):
        raise ValueError('ui.language must be null or a language tag.')
    archive_age = values.get('tracker', {}).get('archive_after_days', 60)
    if type(archive_age) is not int or archive_age < 1:
        raise ValueError('tracker.archive_after_days must be a positive integer.')
    _validate_weekly_target(weekly_target(values))
    daily = values.get('daily_run', {})
    if daily.get('judge_ai') not in (None, 'codex', 'claude'):
        raise ValueError('The daily judge AI setting must be null, codex or claude.')
    if daily.keys() & {'at', 'times', 'timezone', 'catch_up'} or 'timezone_offset' in values:
        preference_module().DailyClock(daily, values.get('timezone_offset'))
    hosts = values['no_automatic_read_hosts']
    label = r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?'
    if not isinstance(hosts, list) or any(
            not isinstance(host, str) or len(host.rstrip('.')) > 253
            or not re.fullmatch(rf'{label}(?:\.{label})*\.?', host, re.ASCII | re.IGNORECASE)
            for host in hosts):
        raise ValueError('no_automatic_read_hosts must be a list of host names.')
    values['no_automatic_read_hosts'] = [host.lower().rstrip('.') for host in hosts]
    sections = values['cv_fixed_sections']
    if not isinstance(sections, list):
        raise ValueError('cv_fixed_sections must be a list.')
    names = {'skills', 'technical skills', 'summary', 'experience', 'projects', 'selected projects'}
    for section in sections:
        if (not isinstance(section, dict) or set(section) not in ({'name', 'entries', 'from'}, {'name', 'lines'})
                or not isinstance(section['name'], str)
                or not re.fullmatch(r'\w[\w ()/&+.\-]*:?', section['name'].strip())):
            raise ValueError('cv_fixed_sections items need a plain name, an entries list of E-### IDs, and from text or skills.')
        lines = section.get('lines', [section])
        if not isinstance(lines, list):
            raise ValueError('cv_fixed_sections lines must be a list.')
        for line in lines:
            if (not isinstance(line, dict)
                    or ('lines' in section and set(line) != {'entries', 'from', 'join'})
                    or line.get('from') not in ('text', 'skills')
                    or not isinstance(line.get('entries'), list)
                    or any(not isinstance(key, str) or not re.fullmatch(r'E-\d{3}', key) for key in line['entries'])
                    or ('lines' in section and (not isinstance(line['join'], str)
                        or not re.fullmatch(r'[ |,;/+\-]{1,20}', line['join'])))):
                raise ValueError('cv_fixed_sections lines need entries, from text or skills, and a plain join separator.')
        name = section['name'].strip().rstrip(':').strip().casefold()
        if name in names:
            raise ValueError('cv_fixed_sections names must be unique and cannot replace Skills.')
        names.add(name)
    return values


def browser(root=None):
    """Only page-facing configuration crosses into generated HTML."""
    values = load(root)
    return {key: values[key] for key in (
        'owner_name', 'owner_short_name', 'document_prefix', 'home_places_pattern', 'home_country_label',
        'home_country_icon', 'home_place_example', 'documented_relevant_years',
        'prompt_sources', 'prompt_evidence', 'browser_bank_rule', 'browser_role_rule',
        'page_text', 'recommendation_hold_reason', 'analysis_role', 'documented_years_labels')}


def save_ai_provider(root, provider):
    if provider not in (None, *preference_module().AI_PROVIDERS):
        raise ValueError('Choose Automatic, Codex or Claude.')
    path = Path(root) / 'settings.json'
    settings = json.loads(path.read_text(encoding='utf-8')) if path.is_file() else {}
    settings.setdefault('ai', {})['provider'] = provider
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as output:
        temporary = Path(output.name)
        try:
            json.dump(settings, output, ensure_ascii=False, indent=2)
            output.write('\n')
            output.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def weekly_target(values):
    return values.get('tracker', {}).get('weekly_applications_target', 5)


def _validate_weekly_target(target):
    if type(target) is not int or not 1 <= target <= 50:
        raise ValueError('tracker.weekly_applications_target must be a whole number from 1 to 50.')


def save_weekly_target(root, target):
    _validate_weekly_target(target)
    path = Path(root) / 'settings.json'
    settings = json.loads(path.read_text(encoding='utf-8')) if path.is_file() else {}
    settings.setdefault('tracker', {})['weekly_applications_target'] = target
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as output:
        temporary = Path(output.name)
        try:
            json.dump(settings, output, ensure_ascii=False, indent=2)
            output.write('\n')
            output.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def render_page(text, root=None):
    """Resolve trusted text tokens and inject script-safe page settings."""
    values = load(root)
    values['page_text'] = dict(values['page_text'], SCAN_TIME=values['scan_time_label'])
    import html
    import re
    parts = re.split(r'(<script\b[^>]*>.*?</script>)', text, flags=re.S | re.I)
    for index, part in enumerate(parts):
        script = part.lower().startswith('<script')
        for token, value in values['page_text'].items():
            if script:
                value = ''.join(f'\\u{ord(c):04x}' if c in "\\\"'`$<>&\n\r" else c for c in value)
            else:
                value = html.escape(value, quote=True)
            part = part.replace('{{' + token + '}}', value)
        parts[index] = part
    text = ''.join(parts)
    payload = json.dumps(browser(root), ensure_ascii=True).replace('<', '\\u003c').replace('>', '\\u003e').replace('&', '\\u0026')
    return text.replace('/*HQ_SETTINGS*/{}', payload)
