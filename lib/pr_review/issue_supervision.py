"""Bounded investigation of adjudicated issue blockers before an allocated repair."""
import time

from . import owner_experiments as experiments, owner_recovery, session_trace
from .common import ApiError
from .events import emit


def schedule(batch, cycle, record):
    if not batch.get('issue_recovery_version'):
        return
    disputed = sorted(set(record.get('supervisor_candidates', [])).intersection(cycle['blockers']))
    if disputed:
        batch.setdefault('issue_supervision', {}).setdefault(str(cycle['id']), dict(
            blockers=disputed, tree=batch['checkpoint']['tree'], turns=[], status='pending'))


def guidance(session, state, batch, approved):
    cycles = batch.get('review_history', {}).get('cycles', [])
    episode = batch.get('issue_supervision', {}).get(str(cycles[-1]['id'])) if cycles else None
    if not episode:
        return []
    if episode['status'] != 'complete':
        investigate(session, state, batch, approved, episode, cycles[-1]['id'])
    return [episode['guidance']]


def replay(session, state, batch, turn, directory, tree, baseline_tree, proposal, budget):
    evidence = turn.setdefault('receipts', [])
    for i, probe in enumerate(proposal['probes'] if proposal['action'] == 'experiment' else []):
        if not probe['covers']:
            raise ApiError('invalid_experiment', 'Diagnostic must identify the blocker it exercises.')
        variants = [('before', tree, ''), ('after', tree, proposal['patch'])]
        if probe['reference'] == batch['baseline']:
            variants.insert(0, ('baseline', baseline_tree, ''))
        for variant, candidate_tree, patch in variants:
            if variant == 'after' and not patch:
                continue
            if any(r['probe'] == i and r['variant'] == variant for r in evidence):
                continue
            path = directory / f'{i}-{variant}'
            with session_trace.stage('recovery/probe', inputs=[turn.get('trace')], key=str(path)) as handle:
                receipt = experiments.replay(session, state, batch, candidate_tree, path, probe, patch, budget)
                session_trace.complete(handle, receipt, path / 'receipt.json')
            evidence.append(dict(probe=i, variant=variant, **receipt))
            session.save(state)
        if any(r['probe'] == i and r['variant'] == 'baseline' and r['status'] != 'pass' for r in evidence):
            raise ApiError('invalid_experiment', 'The cited baseline behavior could not be reproduced.')
    return evidence


def demonstrates_repair(receipts):
    before = [r['status'] for r in receipts if r['variant'] == 'before']
    after = [r['status'] for r in receipts if r['variant'] == 'after']
    return ('fail' in before and 'inconclusive' not in before
            and len(after) == len(before) and all(status == 'pass' for status in after))


def investigate(session, state, batch, approved, episode, cycle):
    tree = episode['tree']
    choice = batch['supervisor_choice']
    turns = episode['turns']
    findings = batch['review_history']['findings']
    implementations = [a for a in batch['attempts'] if a.get('kind') == 'issue_harness']
    inputs = dict(required_coverage={k: findings[k]['observations'][-1]['finding'] for k in episode['blockers']},
                  approved_issue_plan=approved['body'], feedback=[], comparison_trees=list(dict.fromkeys(
                      a['before']['tree'] for a in implementations if a.get('before', {}).get('tree')))[-4:],
                  recent_attempts=[a['result']['summary'] for a in implementations if a.get('result', {}).get('summary')][-4:],
                  approved_check_results=[(r['tree'], r['command'], r['status']) for r in batch.get('candidate_checks', [])[-12:]])
    baseline_tree = session.repo.git('rev-parse', batch['baseline'] + '^{tree}').stdout.strip()
    regressions = {key: dict(reference=batch['baseline'], quotes=[finding['evidence']])
                   for key, finding in inputs['required_coverage'].items() if finding.get('evidence')}
    inputs['regression_citations'] = regressions
    while True:
        number = len(turns) or 1
        if not turns:
            turns.append({})
        turn = turns[-1]
        directory = session.path / 'issue-supervision' / batch['id'] / str(cycle) / str(number)
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        if number == 2:
            inputs['previous_experiment'] = turns[0]
        limit = batch['settings'].get('recovery_limit_seconds', float('inf'))
        spent = sum(t.get('seconds', 0) + t.get('reserved', 0)
                    for ep in batch['issue_supervision'].values() for t in ep['turns'])
        available = max(0, min(owner_recovery.TURN_SECONDS, limit - spent))
        budget = experiments.Budget(available, available)
        turn['seconds'] = turn.get('seconds', 0) + turn.pop('reserved', 0)
        turn['reserved'] = available
        session.save(state)
        message = f"Issue recovery · cycle {cycle} · {', '.join(episode['blockers'])} · investigation {number}"
        emit('progress', message=message)
        start = time.monotonic()
        try:
            budget.check()
            if tree != batch['checkpoint']['tree']:
                raise ApiError('invalid_experiment', 'Candidate changed before the recovery handoff.')
            if 'proposal' not in turn:
                if (directory / 'scratch/submitted-proposal.json').exists():
                    proposal = experiments.read_submission(directory)
                elif turn.get('dispatched'):
                    raise ApiError('invalid_experiment', 'Investigation interrupted before submitting a proposal.')
                else:
                    turn['dispatched'] = True
                    session.save(state)
                    with session_trace.stage('recovery/investigation', choice=choice, inputs=[batch.get('trace_next')],
                                             key=str(directory)) as handle:
                        proposal = experiments.investigate(session, state, batch, dict(choice=choice, budget=budget,
                            directory=directory, tree=tree, input=inputs))
                        turn['trace'] = session_trace.complete(handle, proposal)

                turn['proposal'] = proposal
                session.save(state)
            proposal = owner_recovery.validate(turn['proposal'], inputs, episode['blockers'], regressions=regressions)
            controls = list(proposal['probes'])
            if number == 2 and proposal['action'] == 'experiment' and proposal['patch']:
                # A second hypothesis must preserve behavior already measured by the first experiment.
                for probe in turns[0]['proposal']['probes']:
                    if probe not in controls:
                        controls.append(probe)
            evidence = replay(session, state, batch, turn, directory, tree, baseline_tree,
                              dict(proposal, probes=controls), budget)
            improved = demonstrates_repair(evidence)
            if improved:
                from .storage import atomic_bytes
                path = directory / 'candidate.patch'
                atomic_bytes(path, proposal['patch'].encode())
                summary = f"Controller replay improved the cited behavior. Inspect {path}. {proposal['focus']}"
            else:
                summary = f"Supervisor observation: {proposal['hypothesis']} {proposal['focus']}"
            if evidence:
                outcomes = ', '.join(f"{controls[r['probe']]['name']} ({r['variant']}): {r['status']}" for r in evidence)
                summary += ' Diagnostic results: ' + outcomes
            follow = not improved and number == 1 and any(r['status'] in ('pass', 'fail') for r in evidence)
        except (ApiError, ValueError, OSError) as exc:
            if isinstance(exc, ApiError) and exc.code not in ('invalid_experiment', 'recovery_budget', 'recovery_timeout',
                                                               'model_failed', 'independence_failed', 'output_limit'):
                raise
            summary = f'Recovery diagnostic unavailable: {exc}. Continue the allocated repair.'
            follow = False
        turn.pop('reserved', None)
        turn['seconds'] = turn.get('seconds', 0) + time.monotonic() - start
        batch['trace_next'] = session_trace.decision('recovery_issue_handoff', sources=[turn.get('trace') or batch.get('trace_next')], summary=summary, key=str(directory))
        emit('progress', message=summary)
        if follow:
            turns.append({})
        else:
            episode.update(status='complete', guidance=summary)
        session.save(state)
        if not follow:
            return
