"""Approved issue checks available from the active repair conversation."""
from pathlib import Path
import re

from . import issue_verification as verification, specification
from .common import ApiError, digest
from .owner_candidate import CheckService


def selection(session, state, batch):
    if not batch.get('issue_recovery_version') or not batch.get('review_history', {}).get('cycles'):
        return []
    cycle = batch['review_history']['cycles'][-1]['id']
    key = digest([cycle, batch['fingerprints'], specification.handoff(session, state)['locator']])
    saved = batch.get('candidate_check_selection', {})
    if saved.get('key') == key:
        return saved['commands']
    eligible = verification.approved_commands(session, state)
    feedback = str(batch.get('harness_feedback', []))
    history = [*batch.get('verification_runs', []), *batch.get('candidate_checks', [])]
    failed = {r['command'] for r in history if r['status'] == 'failed'}
    passing = {r['command'] for r in history if r['status'] == 'completed'}
    def terms(text):
        return set(re.findall(r'[a-z0-9]+', text.lower())) - {'run', 'python', 'test', 'tests', 'check'}
    context = terms(feedback)
    ranked = sorted(eligible, key=lambda cmd: (cmd not in feedback, cmd not in failed,
                                               -len(terms(cmd) & context), cmd))
    if not ranked:
        return []
    primary = ranked[0]
    neighbors = sorted((cmd for cmd in ranked[1:] if cmd in passing),
                       key=lambda cmd: -len(terms(cmd) & terms(primary)))
    regressions = [cmd for cmd in ranked[1:] if cmd in failed]
    commands = list(dict.fromkeys([primary, *neighbors[:1], *regressions, *ranked]))[:3]
    batch['candidate_check_selection'] = dict(key=key, commands=commands)
    session.save(state)
    return commands


def check(session, state, batch, commands, tree, seconds=None, *, mutable=False):
    identity = digest([specification.handoff(session, state)['locator'], batch.get('environment_profile'),
                       batch['fingerprints'], commands])
    epoch = batch.get('review_reruns', {}).get('synthesis')
    requests = [dict(category='evidence', command=c) for c in commands]
    allowance = verification.MAX_SECONDS if seconds is None else max(0, seconds / 3)
    try:
        verification.collect(session, state, batch, requests, snapshot=tree, identity=identity, allowance=allowance, mutable=mutable)
    except ApiError as exc:
        if exc.code != 'snapshot_changed':
            raise
        return dict(tree=tree, status='inconclusive', failed=[], reason=str(exc), retry=True)
    records = [r for r in batch.get('candidate_checks', []) if r['tree'] == tree
               and not r.get('snapshot_changed') and r.get('epoch') == epoch and r['identity'] == identity and r['command'] in commands]
    details = {}
    failed = []
    references = []
    for record, value in zip(records, verification.index({'verification_runs': records})):
        cmd = record['command']
        details[cmd] = dict(status=value['status'], diagnostic=value.get('error', ''))
        verified = value['source_check'] == 'verified' and value['status'] in ('completed', 'failed')
        if verified and value['status'] == 'failed':
            failed.append(cmd)
            details[cmd]['diagnostic'] = '\n'.join(verification._read(Path(value[k]['path'])).decode(
                errors='replace')[-1500:] for k in ('stdout', 'stderr') if k in value)
        if verified:
            references.append(record['reference'])
    passed = len(details) == len(commands) and all(v['status'] == 'completed' for v in details.values())
    return dict(tree=tree, status='fail' if failed else 'pass' if passed else 'inconclusive', failed=failed, checks=details, references=references)


def promote(batch, reply):
    formal = batch.setdefault('verification_runs', [])
    for record in batch.get('candidate_checks', []):
        if record.get('reference') in reply.get('references', []) and record not in formal:
            formal.append(record.copy())


class IssueCheck(CheckService):
    def __init__(self, session, state, batch, scratch, commands):
        super().__init__(session, state, batch, scratch)
        self.commands = commands

    def check(self, tree, seconds_left):
        return check(self.session, self.state, self.batch, self.commands, tree, seconds_left, mutable=True)
