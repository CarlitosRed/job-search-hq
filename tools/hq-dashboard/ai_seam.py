"""One shared way to ask the AI for a checked JSON answer: complete(prompt, schema).

Codex runs in a read-only sandbox and Claude Code runs with tools disabled for judging.
Both use local CLI sign-in. Tests can pass their own runner.
"""
# Card 04a: qualification judge.
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile


class AiUnavailable(Exception):
    """The AI could not be reached or did not finish."""


class AiBadAnswer(Exception):
    """The AI answered, but not in the agreed shape."""


# CHQ-5
class UsageLimitError(RuntimeError):
    usage_limit = True


def _raise_usage_limit(provider, *details):
    if re.search(r'usage limit|rate limit|too many requests|quota exceeded', '\n'.join(details), re.I):
        raise UsageLimitError(f'{provider} reached its usage limit. HQ will try again later.')


def _is(value, name):
    if name == 'object':
        return isinstance(value, dict)
    if name == 'array':
        return isinstance(value, list)
    if name == 'string':
        return isinstance(value, str)
    if name == 'boolean':
        return isinstance(value, bool)
    if name == 'null':
        return value is None
    if name == 'integer':
        return isinstance(value, int) and not isinstance(value, bool)
    if name == 'number':
        return isinstance(value, (int, float)) and not isinstance(value, bool) and value == value \
            and value not in (float('inf'), float('-inf'))
    raise AiBadAnswer(f'The schema uses an unknown type: {name}.')


def validate(answer, schema, where='answer'):
    """Return the answer when it fits the schema; raise AiBadAnswer otherwise."""
    kinds = schema.get('type')
    if kinds is not None:
        kinds = kinds if isinstance(kinds, list) else [kinds]
        if not any(_is(answer, kind) for kind in kinds):
            raise AiBadAnswer(f'{where} must be {" or ".join(kinds)}.')
    if 'enum' in schema and answer not in schema['enum']:
        raise AiBadAnswer(f'{where} is not one of the allowed values.')
    if isinstance(answer, dict):
        properties = schema.get('properties', {})
        for key in schema.get('required', []):
            if key not in answer:
                raise AiBadAnswer(f'{where} is missing {key}.')
        if schema.get('additionalProperties') is False:
            for key in answer:
                if key not in properties:
                    raise AiBadAnswer(f'{where} has an unexpected field.')
        for key, value in answer.items():
            if key in properties:
                validate(value, properties[key], f'{where}.{key}')
    if isinstance(answer, list) and isinstance(schema.get('items'), dict):
        for index, item in enumerate(answer):
            validate(item, schema['items'], f'{where}[{index}]')
    return answer


def run_cli(prompt, schema, folder=None, images=(), timeout=600):
    """Run the Codex CLI once and return its JSON answer; a temporary folder is used when none is given."""
    if folder is None:
        with tempfile.TemporaryDirectory(prefix='hq-ai-') as temporary:
            return run_cli(prompt, schema, temporary, images, timeout)
    executable = shutil.which('codex')
    if not executable:
        raise RuntimeError('Codex CLI is not installed.')
    folder = Path(folder)
    output = folder / 'answer.json'
    output.unlink(missing_ok=True)
    schema_path = folder / 'schema.json'
    schema_path.write_text(json.dumps(schema), encoding='utf-8')
    args = [executable, 'exec', '--ignore-user-config', '--sandbox', 'read-only', '--disable', 'shell_tool',
            '--disable', 'plugins', '--disable', 'hooks', '--ephemeral', '--skip-git-repo-check', '-C', str(folder),
            '-c', 'approval_policy="never"', '-c', 'web_search="disabled"',
            '--output-schema', str(schema_path), '--output-last-message', str(output), '--color', 'never']
    for path in images:
        args.extend(['--image', str(path)])
    args.append('-')
    # Never inherit API-key routing from a parent terminal; auth remains CLI ChatGPT auth.
    completed = subprocess.run(args, input=prompt, text=True, encoding='utf-8', env=cli_environment(), capture_output=True,
                               timeout=timeout,
                               creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
    if completed.returncode or not output.exists():
        errors = (line for stream in (completed.stderr, completed.stdout)
                  for line in (stream or '').splitlines() if line.startswith('ERROR:'))
        _raise_usage_limit('Codex', *errors)
        raise RuntimeError('Codex could not finish. Check its login, usage limit or local permissions. '
                           'No permission bypass was used.')
    if output.stat().st_size > 262144:
        raise ValueError('The generated answer is too large.')
    return json.loads(output.read_text(encoding='utf-8'))


# Card 04c: Claude as a judge option.
ENGINES = {'codex': 'codex-cli', 'claude': 'claude-cli'}
CHOOSE_PROVIDER = ('Choose Codex or Claude in AI provider setup. '
                   'Automatic uses one connected provider, including a saved OpenAI search key.')
API_ENV = {'OPENAI_API_KEY', 'CODEX_API_KEY', 'ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN',
           'CLAUDE_CODE_OAUTH_TOKEN'}


def cli_environment():
    return {key: value for key, value in os.environ.items() if key not in API_ENV}


def connected_accounts(*, agent_connected=False):
    """Check CLI sign-in without displaying or reading the credential files."""
    accounts = {'codex'} if agent_connected else set()
    for name, args in (('codex', ['login', 'status']), ('claude', ['auth', 'status'])):
        executable = shutil.which(name)
        if name in accounts or not executable:
            continue
        try:
            result = subprocess.run([executable, *args], env=cli_environment(), timeout=5,
                                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if result.returncode == 0:
            accounts.add(name)
    return accounts


def model_label(engine):
    """The model name saved with each answer, so a switch of engine is never mistaken for the same answer."""
    if engine is None:
        return 'unresolved'
    if engine not in ENGINES:
        raise ValueError('The AI must be codex or claude.')
    return ENGINES[engine]


def claude_envelope(prompt, schema, timeout=600, *, model=None, max_turns=None, budget=None):
    """Run Claude Code in a temporary folder, enabling only WebSearch for the search adapter."""
    executable = shutil.which('claude')
    if not executable:
        raise RuntimeError('Claude CLI is not installed.')
    text = json.dumps(schema)
    # A .cmd shim passes its arguments through cmd.exe, where these characters would be read as commands.
    if executable.lower().endswith(('.cmd', '.bat')) and any(c in text for c in '&|<>^%!'):
        raise ValueError('The answer format cannot be passed to the Claude CLI safely.')
    # Safe mode turns off CLAUDE.md, plugins, hooks, MCP servers, skills and agents but keeps the sign-in.
    args = [executable, '-p', '--safe-mode', '--output-format', 'json', '--json-schema', text,
            '--tools', 'WebSearch' if model else '',
            '--strict-mcp-config', '--disable-slash-commands', '--no-session-persistence']
    if model:
        args.extend(['--allowedTools', 'WebSearch', '--permission-mode', 'dontAsk',
                     '--max-turns', str(max_turns), '--model', model, '--max-budget-usd', str(budget)])
    # Never inherit API-key routing from a parent terminal; auth remains the owner's Claude sign-in.
    with tempfile.TemporaryDirectory(prefix='hq-ai-') as folder:
        completed = subprocess.run(args, input=prompt, text=True, encoding='utf-8', env=cli_environment(), cwd=folder,
                                   capture_output=True, timeout=timeout,
                                   creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
    if len(completed.stdout or '') > 1048576:
        raise ValueError('The generated answer is too large.')
    try:
        envelope = json.loads(completed.stdout or '')
    except ValueError:
        envelope = None
    if isinstance(envelope, dict) and envelope.get('api_error_status') == 429:
        raise UsageLimitError('Claude reached its usage limit. HQ will try again later.')
    if completed.returncode or (isinstance(envelope, dict) and envelope.get('is_error')):
        if isinstance(envelope, dict):
            details = (str(envelope.get('result', '')), str(envelope.get('errors', [])))
            if re.search(r'session limit', '\n'.join(details), re.I):
                raise UsageLimitError('Claude reached its usage limit. HQ will try again later.')
        else:
            details = (completed.stdout or '',)
        _raise_usage_limit('Claude', completed.stderr or '', *details)
    if isinstance(envelope, dict) and envelope.get('subtype') == 'error_max_structured_output_retries':
        raise ValueError('Claude answered, but not in the agreed shape.')
    if completed.returncode and (not model or not isinstance(envelope, dict)):
        raise RuntimeError('Claude could not finish. Check its sign-in (claude auth login) or usage limit.')
    if not isinstance(envelope, dict):
        raise ValueError('Claude gave no structured answer.')
    return envelope


def run_claude_cli(prompt, schema, timeout=600):
    """Run Claude without tools for judgment and planning."""
    envelope = claude_envelope(prompt, schema, timeout)
    if envelope.get('is_error'):
        raise RuntimeError('Claude could not finish. Check its sign-in (claude auth login) or usage limit.')
    if envelope.get('structured_output') is None:
        raise ValueError('Claude gave no structured answer.')
    return envelope['structured_output']


def complete(prompt, schema, *, runner=None, engine=None, timeout=600):
    """Ask once and return an answer that fits the schema.

    `engine` picks the CLI (codex or claude) when no runner is given.
    Raises AiUnavailable when the runner is missing or fails, AiBadAnswer when the answer does not fit.
    """
    if runner is None:
        if engine is None:
            raise AiUnavailable(CHOOSE_PROVIDER)
        model_label(engine)  # An unknown engine is a setup error, not an outage.
    try:
        if runner is not None:
            answer = runner(prompt, schema)
        else:
            try:
                cli = run_claude_cli if engine == 'claude' else run_cli
                answer = cli(prompt, schema, timeout=timeout)
            except ValueError as error:
                # Unreadable or oversized output is an answer problem, not an outage.
                raise AiBadAnswer(str(error)[:200] or 'The answer could not be read.') from None
    except AiBadAnswer:
        raise
    except Exception as error:
        raise AiUnavailable(str(error)[:200] or 'The AI could not be reached.') from None
    return validate(answer, schema)
