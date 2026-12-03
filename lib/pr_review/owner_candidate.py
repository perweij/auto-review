"""Fixer-side access to a bounded selection of the controller's registered probes."""
from contextlib import contextmanager
import fcntl
import os
import re
import shlex

from . import owner_experiments, owner_git, owner_recovery, test_evidence
from .common import ApiError
from .storage import atomic_bytes, write_json


# Runs as a standalone command inside either provider. Requests carry no executable input.
CLIENT = """import fcntl
import json
import time
import uuid
from pathlib import Path
root = Path(__file__).parent
with (root / 'client.lock').open('a') as lock, (root / 'service.lock').open() as service:
    fcntl.flock(lock, fcntl.LOCK_EX)
    token = uuid.uuid4().hex
    temporary = root / token
    temporary.write_text(token)
    temporary.replace(root / 'request')
    result = root / ('result-' + token + '.json')
    while not result.exists():
        try:
            fcntl.flock(service, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            time.sleep(0.1)
        else:
            print('This fixer call has ended. Use the command from the current attempt.')
            raise SystemExit(2)
    reply = json.loads(result.read_text())
    print(json.dumps(reply, indent=2))
    raise SystemExit({'pass': 0, 'fail': 1, 'inconclusive': 2}[reply['status']])
"""


def selection(ep):
    turn = next((t for t in reversed(ep['turns']) if t['id'] == ep.get('proposal')), {})
    before = turn.get('before', {})
    required = ep['required_pass']
    priority = dict.fromkeys([*turn.get('discriminators', {}).values(), *turn.get('proposed_controls', []), *required])
    ordered = [k for k in priority if k in required]
    failed = [k for k in ordered if before.get(k) == 'fail']
    boundaries = [k for k in turn.get('boundary_checks', {}).values() if k in required]
    if boundaries:
        return list(dict.fromkeys([*failed[:1], *boundaries, *ordered]))[:3]
    if not failed:
        return ordered[:3]
    primary = failed[0]
    reference = ep['controls'][primary]['reference']
    passing = sorted((k for k in ordered if before.get(k) == 'pass'),
                     key=lambda k: ep['controls'][k]['reference'] != reference)
    # First the reported path, then a passing neighbor, then a distinct retained example.
    return list(dict.fromkeys([primary, *passing[:1], *failed[1:], *passing[1:], *required]))[:3]


class CheckService:
    def __init__(self, session, state, batch, scratch):
        self.session, self.state, self.batch = session, state, batch
        self.directory = scratch / 'candidate-check'
        self.directory.mkdir(mode=0o700)
        helper = self.directory / 'check.py'
        atomic_bytes(helper, CLIENT.encode())
        self.instruction = (f"Before returning your repair run python3 -I {shlex.quote(str(helper))}. "
            "Wait for the result before editing again. It checks a snapshot including new source files using the "
            "prepared profile. Read the actual outputs, correct a demonstrated failure here and rerun after editing. "
            "When the same behavior still fails across changed candidates, reconsider the approach. "
            "Report any unavailable check explicitly. Independent verification follows.\n")
        self.previous = None

    @contextmanager
    def serve(self):
        with (self.directory / 'service.lock').open('x') as service:
            fcntl.flock(service, fcntl.LOCK_EX)
            yield self.poll

    def poll(self, seconds_left):
        request = self.directory / 'request'
        if not os.path.lexists(request):
            return
        try:
            token = test_evidence._read(self.directory, 'request', 32).decode('ascii')
            if not re.fullmatch('[a-f0-9]{32}', token):
                raise ValueError('invalid identifier')
        except (ValueError, OSError) as exc:
            raise ApiError('invalid_result', 'Malformed fixer candidate check request.') from exc
        request.unlink()
        tree = owner_git.checkpoint(self.session, self.state, 'fixer candidate check')['tree']
        if self.previous and self.previous['tree'] == tree:
            reply = self.previous
        else:
            reply = self.check(tree, seconds_left)
            if (self.previous and reply['status'] == self.previous['status'] == 'fail'
                    and reply['failed'] == self.previous['failed']):
                reply['guidance'] = 'The same behaviors still fail after editing. Revisit their common cause before another edit.'
            self.previous = None if reply.get('retry') else reply
        write_json(self.directory / ('result-' + token + '.json'), reply)


class CandidateCheck(CheckService):
    def __init__(self, session, state, batch, target, scratch):
        super().__init__(session, state, batch, scratch)
        self.target = target
        self.ep = target['supervision']
        self.keys = selection(self.ep)

    def check(self, tree, seconds_left):
        batch, ep = self.batch, self.ep
        total = owner_recovery.remaining(self.state['settings'], batch)
        if seconds_left is not None:
            total = min(total, seconds_left)
        budget = owner_experiments.Budget(total, owner_recovery.TURN_SECONDS)
        details = {}
        try:
            results = owner_recovery.observe(self.session, self.state, batch, self.target, tree, self.keys,
                                             budget=budget, preview=details)
        except ApiError as exc:
            if exc.code not in ('recovery_timeout', 'recovery_budget', 'output_limit'):
                raise
            reply = dict(tree=tree, status='inconclusive', checks=details, reason=str(exc))
            message = str(exc)
        else:
            failed = [k for k in results if results[k] == 'fail']
            status = 'inconclusive' if 'inconclusive' in results.values() else 'pass'
            reply = dict(tree=tree, status='fail' if failed else status, failed=failed, checks=details)
            message = ', '.join(ep['controls'][k]['name'] + ' ' + outcome for k, outcome in results.items())
        owner_recovery.decision(batch, ep, 'candidate_check', f'Fixer candidate {tree[:12]} · {message}')
        self.session.save(self.state)
        return reply
