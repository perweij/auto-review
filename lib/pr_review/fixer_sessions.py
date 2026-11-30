"""Provider conversation identity and Owner task continuity."""
import json
import os
from pathlib import Path
import re
import shutil
from functools import lru_cache

from .common import command, digest
from .providers import Runtime


def persistent_args(args, provider, session_id, *, resume):
    args = list(args)
    if provider == 'codex':
        args.remove('--ephemeral')
        if resume:
            args.insert(2, 'resume')
            args.insert(-1, session_id)
    else:
        args.remove('--no-session-persistence')
        args.extend(['--resume' if resume else '--session-id', session_id])
    return args


def init_identity(event):
    if event.get('type') == 'thread.started':
        return event.get('thread_id')
    if event.get('type') == 'system' and event.get('subtype') == 'init':
        return event.get('session_id')
    return None


def executable(provider):
    path = shutil.which(provider)
    if not path:
        return None
    binary = Path(path).resolve()
    return str(binary), binary.stat().st_mtime_ns


@lru_cache(maxsize=8)
def supports_resume(provider, binary):
    """Probe once per installed CLI in this process."""
    argv = ['codex', 'exec', 'resume', '--help'] if provider == 'codex' else ['claude', '--help']
    if not binary:
        return False
    help_result = command(argv, check=False, capture_files=True)
    flags = ('--output-schema', '--json', '--output-last-message', '--strict-config') if provider == 'codex' else ('--session-id', '--resume')
    return help_result.returncode == 0 and all(flag in help_result.stdout for flag in flags)


def binding(state, batch, task, choice):
    return digest([state['worktree'], batch['id'], task['id'], task['items'], task['expected'],
                   choice, executable(choice['provider']), Runtime.environment().permission,
                   os.environ.get('HOME'), batch.get('repair_scope'), state.get('trusted_snapshot'),
                   batch.get('environment_profile'), os.environ.get('CODEX_HOME'), os.environ.get('CLAUDE_CONFIG_DIR')])


def missing_session(provider, identity, result, directory):
    """Recognize only the pre-turn errors produced by the two provider CLIs."""
    allowed_reason = 'model_result_error' if provider == 'claude' else ''
    if result.returncode != 1 or result.reason not in ('', allowed_reason):
        return False
    err, out = (Path(directory) / name for name in ('stderr.log', 'events.jsonl'))
    if err.stat().st_size > 2048 or out.stat().st_size > 8192:
        return False
    message = err.read_text(errors='replace').strip()
    if provider == 'codex':
        return out.stat().st_size == 0 and re.fullmatch(
            r'Error: thread/resume: thread/resume failed: no rollout found for thread id '
            + re.escape(identity) + r' \(code -32600\)', message) is not None
    if message != 'No conversation found with session ID: ' + identity:
        return False
    try:
        event = json.loads(out.read_bytes())
    except (ValueError, UnicodeDecodeError):
        return False
    return (isinstance(event, dict) and event.get('type') == 'result' and event.get('is_error') is True
            and event.get('num_turns') == 0 and event.get('session_id') == identity)
