"""Repository-scoped sync choices shared by the CLI and protocol."""
import os
from ..common import digest, read_json, state_root


def directory(repository):
    return state_root() / 'branch-sync' / digest(repository.lower())


def effective(repository, reviewers=None, fixer=None, *, cli=True):
    saved = read_json(directory(repository) / 'settings.json', {})
    pairs = saved.get('reviewers') or ['', '']
    env = [os.getenv(f'SYNC_PR_REVIEWER_{i}') for i in (1, 2)]
    if cli or not any(pairs):
        pairs = [override or value for override, value in zip(env, pairs)]
    return dict(reviewers=reviewers or pairs, fixer=fixer or saved.get('fixer'))
