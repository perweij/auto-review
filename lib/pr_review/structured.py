"""Structured provider responses shared by Owner and standalone issue planning."""
import json
import re
from .common import ApiError, read_json

LIMIT = re.compile(r'usage limit|rate limit|hit your .*limit', re.I)


def reported_error(choice, events):
    """The provider's own explanation of a failed call, and whether it is a usage limit."""
    limit = False
    if choice['provider'] == 'claude':
        results = [e for e in events if e.get('type') == 'result' and e.get('is_error')]
        texts = [results[-1].get('result')] if results else []
        limit = bool(results) and results[-1].get('api_error_status') == 429
    else:
        # Codex can report retried, nonterminal errors before the turn fails.
        failed = [e.get('error') for e in events if e.get('type') == 'turn.failed']
        texts = [f.get('message') if isinstance(f, dict) else f for f in reversed(failed)]
        texts += [e.get('message') for e in reversed(events) if e.get('type') == 'error']
    text = next((' '.join(t.split()) for t in texts if isinstance(t, str) and t.strip()), None)
    if not text:
        return None, False
    return (text[:297] + '...' if len(text) > 300 else text).rstrip('.'), limit or bool(LIMIT.search(text))


def failure(choice, events, directory, fallback):
    text, limit = reported_error(choice, events)
    name = {'claude': 'Claude', 'codex': 'Codex'}.get(choice['provider'], 'Provider')
    if limit:
        return ApiError('model_failed', f'{name} usage limit reached: {text}. Resume after it resets; inspect {directory}.',
                        usage_limit=True)
    if text:
        return ApiError('model_failed', f'{name} failed: {text}. Inspect {directory}.')
    return ApiError('model_failed', fallback)


def response(choice, result, directory, *, invalid_code='model_failed'):
    if result.returncode:
        raise failure(choice, result.events, directory, f'Provider failed; inspect {directory}.')
    if choice['provider'] == 'codex':
        if not any(e.get('type') == 'turn.completed' for e in result.events):
            raise ApiError('model_failed', 'Codex did not complete the operation.')
        value = read_json(directory / 'result.json')
    else:
        events = [e for e in result.events if e.get('type') == 'result']
        if not events or events[-1].get('is_error') or events[-1].get('subtype') != 'success':
            raise failure(choice, result.events, directory, 'Claude did not complete the operation.')
        event = events[-1]
        try:
            value = event.get('structured_output') or json.loads(event.get('result', ''))
        except ValueError as exc:
            raise ApiError(invalid_code, 'Provider returned invalid structured output.') from exc
    if not isinstance(value, dict):
        raise ApiError(invalid_code, 'Provider returned no structured object.')
    return value
