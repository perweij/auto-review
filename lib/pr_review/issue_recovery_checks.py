"""Evidence shared by issue investigations, verified fixer handoffs and limit diagnoses."""
from pathlib import Path
import time

from . import owner_experiments, owner_recovery, session_trace
from .common import ApiError, digest, read_json
from .storage import hash_file


def contract(state, batch, approved):
    return digest([batch['baseline'], batch.get('fingerprints'), approved,
                   batch.get('environment_profile'), state.get('trusted_snapshot'), state.get('trusted_configuration')])


def spent_seconds(episode):
    accounts = [*episode['turns'], *episode.get('gate_accounts', {}).values()]
    return episode.get('archived_seconds', 0) + sum(a.get('reserved', 0) + a.get('seconds', 0) for a in accounts)


def remaining(batch):
    spent = 0
    for episodes in (batch.get('issue_supervision', {}), batch.get('issue_diagnoses', {})):
        for episode in episodes.values():
            if episode.get('allocated_to'):
                continue
            spent += spent_seconds(episode)
    return max(0, min(owner_recovery.TURN_SECONDS, batch['settings'].get('recovery_limit_seconds', float('inf')) - spent))


def read_receipt(saved):
    path = Path(saved['path'])
    if not path.is_file() or hash_file(path) != saved['hash']:
        raise ApiError('integrity_failed', 'Saved issue recovery measurement changed.')
    return read_json(path)


def receipt_key(binding, tree, probe, patch, mode):
    return digest([binding, tree, owner_recovery.controls_key(probe), digest(patch), mode])


def measurement(session, state, batch, receipts, directory, tree, probe, patch, mode, binding, budget, trace):
    key = receipt_key(binding, tree, probe, patch, mode)
    saved = receipts.get(key)
    if saved:
        return read_receipt(saved)
    path = directory / key
    with session_trace.stage('recovery/probe', inputs=[trace], key=str(path)) as handle:
        receipt = owner_experiments.replay(session, state, batch, tree, path, probe, patch, budget)
        artifact = path / 'receipt.json'
        session_trace.complete(handle, receipt, artifact)
        receipts[key] = dict(path=str(artifact), hash=hash_file(artifact))
        session.save(state)
    return receipt


def seal(episode, turn, directory, binding, scope, omitted):
    path = directory / 'candidate.patch'
    episode['handoff'] = dict(origin_tree=episode['tree'], contract=binding, scope=scope,
                              patch_path=str(path), patch_hash=hash_file(path), omitted=omitted,
                              controls=turn['controls'], sources=turn['sources'], targets=turn['targets'],
                              evidence=dict(path=str(directory / 'probe-evidence.json'),
                                            hash=hash_file(directory / 'probe-evidence.json')))


def verify_handoff(handoff):
    for path, expected in [(handoff['patch_path'], handoff['patch_hash']),
                           (handoff['evidence']['path'], handoff['evidence']['hash'])]:
        if not Path(path).is_file() or hash_file(path) != expected:
            raise ApiError('integrity_failed', 'Saved supervised issue repair evidence changed.')


def implementing_attempt(batch, cycle, origin, tree):
    """Trace this cycle's fixer edits; adoption or a base change breaks the chain."""
    current = origin
    last = None
    for attempt in batch['attempts']:
        if attempt.get('kind') != 'issue_harness' or attempt.get('recovery_cycle') != cycle:
            continue
        if attempt.get('status') != 'complete' or attempt['before']['tree'] != current:
            return None
        current = attempt['after']['tree']
        last = attempt['path']
    return last if tree == current and origin != tree else None


def gate(session, state, batch, approved):
    cycles = batch.get('review_history', {}).get('cycles', [])
    episode = batch.get('issue_supervision', {}).get(str(cycles[-1]['id'])) if cycles else None
    if not episode or 'handoff' not in episode:
        return None
    handoff = episode['handoff']
    if handoff['scope'] != digest([batch.get('fingerprints'), approved]):
        if episode.pop('verified_fixer', None):
            session.save(state)
        return None  # The old executable controls belong to a superseded specification.
    verify_handoff(handoff)
    tree = batch['checkpoint']['tree']
    binding = contract(state, batch, approved)
    key = digest([binding, digest(handoff), tree, batch.get('review_reruns', {}).get('synthesis')])
    account = episode.setdefault('gate_accounts', {}).setdefault(key, {})
    available = remaining(batch)
    account['seconds'] = account.get('seconds', 0) + account.pop('reserved', 0)
    account['reserved'] = available
    session.save(state)
    start = time.monotonic()
    budget = owner_experiments.Budget(available, available)
    directory = session.path / 'issue-supervision' / batch['id'] / str(cycles[-1]['id']) / 'gate'
    try:
        episode.pop('verified_fixer', None)
        for index, probe in enumerate(handoff['controls']):
            receipt = measurement(session, state, batch, account.setdefault('receipts', {}),
                                  directory / str(len(account.get('inconclusive', []))), tree,
                                  probe, '', 'fixer', key, budget, batch.get('trace_candidate'))
            if receipt['status'] != 'pass':
                details = receipt.get('diagnostic') or receipt.get('stdout') or receipt['status']
                if receipt['status'] == 'inconclusive':
                    # A repaired external prerequisite can succeed on the same
                    # tree. Preserve the old receipt and retry only this check.
                    measurement_key = receipt_key(key, tree, probe, '', 'fixer')
                    account.setdefault('inconclusive', []).append(account['receipts'].pop(measurement_key))
                return dict(status=receipt['status'], summary=f"{probe['name']}: {details}",
                            next_action='verify_environment' if receipt.get('unavailable_project') else 'inspect_recovery')
        attempt = implementing_attempt(batch, cycles[-1]['id'], episode['tree'], tree)
        episode['verified_fixer'] = dict(tree=tree, contract=binding, gate=key, attempt=attempt)
    except ApiError as exc:
        if exc.code not in ('recovery_timeout', 'recovery_budget', 'output_limit'):
            raise
        pending = ', '.join(p['name'] for p in handoff['controls'][index:])
        return dict(status='inconclusive', summary=f'{exc}. Unverified controls: {pending}', next_action='inspect_recovery')
    finally:
        account['seconds'] += time.monotonic() - start
        account.pop('reserved')
        session.save(state)
    return None


def review_evidence(batch):
    cycles = batch.get('review_history', {}).get('cycles', [])
    ep = batch.get('issue_supervision', {}).get(str(cycles[-1]['id']), {}) if cycles else {}
    passed = ep.get('verified_fixer')
    if not passed or passed['tree'] != batch['checkpoint']['tree']:
        return None
    handoff = ep['handoff']
    verify_handoff(handoff)
    rows = []
    for saved in ep['gate_accounts'][passed['gate']]['receipts'].values():
        receipt = read_receipt(saved)
        rows.append({k: receipt.get(k) for k in ('command', 'exit_code', 'status', 'stdout', 'diagnostic')})
    return dict(tree=passed['tree'], checks=rows, sources=handoff['sources'], omitted=handoff['omitted'])
