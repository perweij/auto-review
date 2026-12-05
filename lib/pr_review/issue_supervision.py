"""Bounded investigation of adjudicated issue blockers before an allocated repair."""
import time

from . import owner_experiments as experiments, owner_recovery, session_trace
from .common import ApiError, digest
from .events import emit


def evidenced_blockers(record):
    value = record['raw']
    if value['assessment'] not in ('changes_requested', 'incomplete') or value.get('questions'):
        return set()
    return {record['lineage'][f['id']] for f in value['findings']
            if f['blocking'] and f.get('evidence', '').strip()}


def schedule(batch, cycle, record):
    if not batch.get('issue_recovery_version'):
        return
    candidates = set(record.get('supervisor_candidates', []))
    # Compare the repair with its own origin, including saved pre-upgrade rounds.
    # A missing deployment receipt can leave both rounds incomplete even when
    # the same defect was observed before and after the targeted repair.
    history = batch['review_history']
    repaired = next((c for c in history['cycles'] if c['id'] == record['cycle']), None)
    if repaired:
        origin = next(r for r in history['rounds'] if r['id'] == repaired['origin'])
        if ((record['raw'].get('verification_blockers') or origin['raw'].get('verification_blockers'))
                and origin['candidate']['tree'] != record['candidate']['tree']):
            candidates.update(evidenced_blockers(record) & evidenced_blockers(origin) & set(repaired['blockers']))
    disputed = sorted(candidates.intersection(cycle['blockers']))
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


def retained_cases(batch, cycle, blockers):
    """Select previously measured controls, preferring prior failures and recent turns."""
    candidates = []
    for number, ep in sorted(batch['issue_supervision'].items(), key=lambda item: int(item[0]), reverse=True):
        if int(number) >= cycle:
            continue
        for turn in reversed(ep.get('turns', [])):
            if not turn.get('receipts'):
                continue
            for i, probe in enumerate(turn.get('controls', turn.get('proposal', {}).get('probes', []))):
                receipts = [r for r in turn.get('receipts', []) if r['probe'] == i and r['variant'] == 'before']
                if receipts:
                    key = owner_recovery.controls_key(probe)
                    sources = turn.get('sources', {}).get(key, [probe])
                    candidates.append((receipts[0]['status'] != 'fail', key, probe, sources))
    selected = {}
    omitted = set()
    candidates.sort(key=lambda row: row[0])
    for finding in blockers:
        keys = set()
        for _, key, probe, sources in candidates:
            if finding not in probe['covers'] or key in keys:
                continue
            keys.add(key)
            if len(keys) > 4:
                omitted.add(probe['name'])
                continue
            for source in sources:
                if finding in source['covers']:
                    identity = (key, source['reference'], source['quote'])
                    case = selected.setdefault(identity, dict(probe, reference=source['reference'],
                                                              quote=source['quote'], covers=[]))
                    case['covers'].append(finding)
    return list(selected.values()), sorted(omitted)


def freeze_controls(turn, proposed, carried):
    controls = {}
    targets = {}
    sources = {}
    historical = {}
    for probe in proposed:
        key = owner_recovery.controls_key(probe)
        if not probe['predicts_pass']:
            targets.setdefault(key, []).append(dict(reference=probe['reference'], covers=probe['covers']))
        if probe['reference'] != 'plan' and any(
                citation['reference'] == probe['reference'] for citation in turn['citations'].values()):
            historical[key] = probe['reference']
    for probe in [*proposed, *carried]:
        key = owner_recovery.controls_key(probe)
        origin = {field: probe[field] for field in ('reference', 'quote', 'covers')}
        origins = sources.setdefault(key, [])
        if origin not in origins:
            origins.append(origin)
        case = controls.setdefault(key, dict(probe, covers=[]))
        case['covers'] = sorted(set(case['covers']).union(probe['covers']))
    turn.update(controls=list(controls.values()), targets=targets, historical=historical, sources=sources)


def replay(session, state, batch, turn, directory, tree, baseline_tree, proposal, budget):
    evidence = turn.setdefault('receipts', [])
    for i, probe in enumerate(proposal['probes'] if proposal['action'] == 'experiment' else []):
        if not probe['covers']:
            raise ApiError('invalid_experiment', 'Diagnostic must identify the blocker it exercises.')
        variants = [('before', tree, ''), ('after', tree, proposal['patch'])]
        key = owner_recovery.controls_key(probe)
        modern = 'controls' in turn
        historical = key in turn['historical'] if modern else probe['reference'] == batch['baseline']
        if historical:
            variants.insert(0, ('baseline', baseline_tree, ''))
        for variant, candidate_tree, patch in variants:
            if variant == 'after' and not patch:
                continue
            identity = (key, candidate_tree, digest(patch), variant)
            if modern:
                completed = any((r['control_key'], r['tree'], r['patch'], r['variant']) == identity for r in evidence)
            else:
                completed = any(r['probe'] == i and r['variant'] == variant for r in evidence)
            if completed:
                continue
            path = directory / f'{i}-{variant}'
            with session_trace.stage('recovery/probe', inputs=[turn.get('trace')], key=str(path)) as handle:
                receipt = experiments.replay(session, state, batch, candidate_tree, path, probe, patch, budget)
                session_trace.complete(handle, receipt, path / 'receipt.json')
            evidence.append(dict(probe=i, variant=variant, control_key=key, **receipt))
            session.save(state)
        if not modern and any(r['probe'] == i and r['variant'] == 'baseline' and r['status'] != 'pass' for r in evidence):
            raise ApiError('invalid_experiment', 'The cited baseline behavior could not be reproduced.')
    return evidence


def demonstrates_repair(receipts):
    before = [r['status'] for r in receipts if r['variant'] == 'before']
    after = [r['status'] for r in receipts if r['variant'] == 'after']
    return ('fail' in before and 'inconclusive' not in before
            and len(after) == len(before) and all(status == 'pass' for status in after))


def demonstrated(turn, blockers):
    results = {(r['control_key'], r['variant']): r['status'] for r in turn['receipts']}
    proven = set()
    for probe in turn['controls']:
        key = owner_recovery.controls_key(probe)
        before = results.get((key, 'before'))
        if before not in ('pass', 'fail') or results.get((key, 'after')) != 'pass':
            return False
        if before == 'fail':
            for target in turn['targets'].get(key, []):
                for finding in target['covers']:
                    citation = turn['citations'].get(finding)
                    if not citation or (target['reference'] == citation['reference']
                                        and results.get((key, 'baseline')) == 'pass'):
                        proven.add(finding)
    return set(blockers) <= proven


def evidence_handoff(directory, turn, observations, carried, omitted, blockers, *, previous_evidence):
    from .storage import write_json
    evidence_path = directory / 'probe-evidence.json'
    cases = turn.get('controls', carried)
    saved = turn.get('receipts', [])
    write_json(evidence_path, dict(findings=observations, probes=cases, sources=turn.get('sources', {}), receipts=saved, omitted=omitted))
    status = {(r['probe'], r['variant']): r['status'] for r in saved}
    detail = ', '.join(f"{p['name']} before={status.get((i, 'before'), 'unexecuted')} "
                       f"after={status.get((i, 'after'), 'unexecuted')}" for i, p in enumerate(cases))
    summary = f' Findings: {", ".join(blockers)}. Cases: {detail}. Evidence: {evidence_path}.'
    if any(r['variant'] == 'baseline' and r['status'] != 'pass' for r in saved):
        summary += ' Historical claim unsupported by baseline replay.'
    if omitted:
        summary += ' Omitted by retention limit: ' + ', '.join(omitted)
    if previous_evidence:
        summary += f' First investigation evidence: {directory.parent / "1/probe-evidence.json"}.'
    return summary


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
    legacy_citations = {key: dict(reference=batch['baseline'], quotes=[finding['evidence']])
                   for key, finding in inputs['required_coverage'].items() if finding.get('evidence')}
    observations = {k: findings[k]['observations'] for k in episode['blockers']}
    carried, omitted = retained_cases(batch, cycle, episode['blockers'])
    while True:
        number = len(turns) or 1
        if not turns:
            turns.append({})
        turn = turns[-1]
        directory = session.path / 'issue-supervision' / batch['id'] / str(cycle) / str(number)
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        if number == 2:
            inputs['previous_experiment'] = turns[0]
        if 'citations' not in turn and not turn.get('dispatched') and 'proposal' not in turn:
            turn['citations'] = {k: dict(reference=b['reference'], quotes=[b['source']])
                                 for k, rows in observations.items() if (b := rows[-1].get('regression_basis'))}
        modern = 'citations' in turn
        inputs['regression_citations'] = turn.get('citations', legacy_citations)
        if modern:
            inputs.update(observations=observations, retained_probes=carried,
                          probe_instructions='Cite the approved plan for requirement failures. For each current blocker '
                          'designate a reproducer by setting predicts_pass=false (expected candidate failure); '
                          'set predicts_pass=true for passing controls. Controller retains earlier probes.')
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
            if tree != batch['checkpoint']['tree']:
                raise ApiError('invalid_experiment', 'Candidate changed before the recovery handoff.')
            if 'proposal' not in turn:
                if (directory / 'scratch/submitted-proposal.json').exists():
                    proposal = experiments.read_submission(directory)
                elif turn.get('dispatched'):
                    raise ApiError('invalid_experiment', 'Investigation interrupted before submitting a proposal.')
                else:
                    budget.check()
                    turn['dispatched'] = True
                    session.save(state)
                    with session_trace.stage('recovery/investigation', choice=choice, inputs=[batch.get('trace_next')],
                                             key=str(directory)) as handle:
                        proposal = experiments.investigate(session, state, batch, dict(choice=choice, budget=budget,
                            directory=directory, tree=tree, input=inputs))
                        turn['trace'] = session_trace.complete(handle, proposal)

                turn['proposal'] = proposal
                session.save(state)
            proposal = owner_recovery.validate(turn['proposal'], inputs, episode['blockers'], regressions=inputs['regression_citations'])
            controls = list(proposal['probes'])
            if number == 2 and proposal['action'] == 'experiment' and proposal['patch']:
                # A second hypothesis must preserve behavior already measured by the first experiment.
                for probe in turns[0]['proposal']['probes']:
                    if probe not in controls:
                        controls.append(probe)
            if modern:
                if 'controls' not in turn:
                    freeze_controls(turn, proposal['probes'], controls[len(proposal['probes']):] + carried)
                    session.save(state)
                controls = turn['controls']
            evidence = replay(session, state, batch, turn, directory, tree, baseline_tree,
                              dict(proposal, probes=controls), budget)
            improved = demonstrated(turn, episode['blockers']) if modern else demonstrates_repair(evidence)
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
        if modern:
            summary += evidence_handoff(directory, turn, observations, carried, omitted, episode['blockers'],
                                        previous_evidence=number > 1 and 'citations' in turns[0])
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
