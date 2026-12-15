"""Bounded investigation of adjudicated issue blockers before an allocated repair."""
import time

from . import issue_recovery_checks as checks, owner_git

from . import owner_experiments as experiments, owner_recovery, session_trace
from .common import ApiError, digest
from .events import emit


def evidenced_blockers(record):
    value = record['raw']
    if value['assessment'] not in ('changes_requested', 'incomplete') or value.get('questions'):
        return set()
    return {record['lineage'][f['id']] for f in value['findings']
            if f['blocking'] and f.get('evidence', '').strip()}


def episode_for(batch, blockers, record, binding=None):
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
    strategy = {}
    protected = []
    previous = batch.get('issue_supervision', {}).get(str(record['cycle']), {})
    verified = previous.get('verified_fixer', {})
    if (binding and verified.get('contract') == binding and verified.get('tree') == record['candidate']['tree']
            and verified.get('attempt') and previous['handoff']['contract'] == binding and previous['tree'] != verified['tree']):
        handoff = previous['handoff']
        checks.verify_handoff(handoff)
        related = {record['lineage'][row['blocker']]: row for row in record['raw'].get('related_examples', [])}
        for key in evidenced_blockers(record).intersection(blockers):
            row = related.get(key)
            prior = row['prior_id'] if row else key
            if prior not in previous['blockers']:
                continue
            if row:
                # A new ID must cite the requirement the previous probes covered.
                quotes = [source['quote'] for group in handoff['sources'].values() for source in group
                          if prior in source['covers'] and source['reference'] == 'plan']
                if not any(row['quote'] in quote or quote in row['quote'] for quote in quotes):
                    continue
            candidates.add(key)
            strategy[key] = dict(coverage=[key], check_nearby_case=True, prior_finding=prior,
                                 previous_tree=previous['tree'], checked_tree=verified['tree'],
                                 previous_patch=handoff['patch_hash'], attempt=verified['attempt'],
                                 requirement_quote=row['quote'] if row else None)
        if strategy:
            for control in handoff['controls']:
                for source in handoff['sources'][owner_recovery.controls_key(control)]:
                    covered = set(source['covers'])
                    covered.update(k for k, item in strategy.items() if item['prior_finding'] in source['covers'])
                    protected.append({**control, **source, 'covers': sorted(covered)})
    disputed = sorted(candidates.intersection(blockers))
    if disputed:
        episode = dict(blockers=disputed, tree=batch['checkpoint']['tree'], turns=[], status='pending')
        if strategy:
            approach = digest([binding, verified['tree'], handoff['patch_hash'], sorted(
                (k, item['prior_finding']) for k, item in strategy.items())])
            episode.update(strategy=strategy, protected=protected, approach=approach)
        return episode
    return None


def schedule(batch, cycle, record, binding=None):
    if not batch.get('issue_recovery_version'):
        return
    episodes = batch.get('issue_supervision', {})
    number = str(cycle['id'])
    if number in episodes:
        return
    episode = episode_for(batch, cycle['blockers'], record, binding)
    if not episode:
        return
    if episode.get('approach'):
        diagnoses = batch.get('issue_diagnoses', {})
        diagnosis = diagnoses.get(digest([record['id'], binding]))
        if diagnosis is None:
            diagnosis = next((e for e in diagnoses.values() if e.get('approach') == episode['approach']
                              and e['blockers'] == episode['blockers']), None)
        if diagnosis and not diagnosis.get('allocated_to'):
            # Continue submitted work in the original directory. Its reservation
            # now belongs to the allocated cycle and must only be charged once.
            episode = dict(diagnosis, diagnosis=diagnosis['round'])
            diagnosis['allocated_to'] = cycle['id']
        else:
            previous = next((e for e in episodes.values() if e.get('approach') == episode['approach']
                             and e['blockers'] == episode['blockers'] and e['status'] == 'complete'), None)
            if previous:
                episode.update(status='complete', guidance=previous['guidance'])
                if previous.get('handoff'):
                    episode['handoff'] = previous['handoff']
    batch.setdefault('issue_supervision', {})[number] = episode


def guidance(session, state, batch, approved):
    cycles = batch.get('review_history', {}).get('cycles', [])
    episode = batch.get('issue_supervision', {}).get(str(cycles[-1]['id'])) if cycles else None
    if not episode:
        return []
    if batch.get('issue_recovery_version') == 3:
        binding = checks.contract(state, batch, approved)
        prior = (episode.get('handoff', {}).get('contract') or
                 next((t['contract'] for t in episode['turns'] if 'contract' in t), binding))
        if prior != binding:
            if episode['tree'] != batch['checkpoint']['tree']:
                return []  # Recheck the submitted tree in the current environment.
            episode['archived_seconds'] = episode.get('archived_seconds', 0) + sum(
                t.get('seconds', 0) + t.get('reserved', 0) for t in episode['turns'])
            episode.setdefault('archived_investigations', []).append(dict(
                directory=episode.get('directory', str(cycles[-1]['id'])), contract=prior,
                turns=episode['turns'], guidance=episode.get('guidance')))
            episode.update(status='pending', turns=[], directory=f"{cycles[-1]['id']}-revision-{len(episode['archived_investigations'])}")
            for field in ('strategy', 'protected', 'approach', 'handoff', 'verified_fixer', 'guidance'):
                episode.pop(field, None)
            session.save(state)
    if episode['status'] != 'complete':
        investigate(session, state, batch, approved, episode, cycles[-1]['id'])
    if episode.get('diagnosis') and episode['contract'] == binding:
        key = digest([episode['diagnosis'], binding])
        diagnosis = batch['issue_diagnoses'][key]
        if diagnosis['status'] == 'pending':
            diagnosis.update(status=episode['status'], guidance=episode['guidance'], turns=episode['turns'])
            if episode.get('handoff'):
                diagnosis['handoff'] = episode['handoff']
            session.save(state)
    if 'handoff' in episode:
        checks.verify_handoff(episode['handoff'])
    return [episode['guidance']]


def retained_cases(batch, cycle, blockers, *, scope=None):
    """Select previously measured controls, preferring prior failures and recent turns."""
    candidates = []
    for number, ep in sorted(batch['issue_supervision'].items(), key=lambda item: int(item[0]), reverse=True):
        if int(number) >= cycle:
            continue
        for turn in reversed(ep.get('turns', [])):
            if scope and turn.get('scope', scope) != scope:
                continue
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


def measured_comparisons(turn, tree):
    """Resolve the supervisor's comparison against the two unpatched measurements."""
    proposal = turn.get('proposal', {})
    pairs = proposal.get('comparisons')
    if not isinstance(pairs, list) or not pairs or proposal.get('patch') or not turn.get('measurements'):
        return
    by_name = {}
    measured = {}
    before = {r['control_key']: r['status'] for r in turn.get('receipts', []) if r['variant'] == 'before'}
    for probe in turn['controls']:
        key = owner_recovery.controls_key(probe)
        name = probe['name']
        if by_name.setdefault(name, key) != key:
            by_name[name] = None
        receipt = turn['measurements'].get(checks.receipt_key(turn['contract'], tree, probe, '', 'before'))
        if receipt and key in before:
            measured[key] = dict(control=key, name=name, status=before[key], receipt=receipt)
    for pair in pairs:
        if not isinstance(pair, dict) or not all(isinstance(pair.get(k), str) for k in ('original', 'alternative')):
            continue
        original, alternative = (identity if identity in measured else by_name.get(identity)
                                 for identity in (pair['original'], pair['alternative']))
        if original == alternative or original not in measured or alternative not in measured:
            continue
        for source in turn['sources'][original]:
            citation = (source['reference'], source['quote'])
            for other in turn['sources'][alternative]:
                covers = set(source['covers']).intersection(other['covers'])
                if covers and citation == (other['reference'], other['quote']):
                    diagnosis = dict(hypothesis=proposal['hypothesis'], original=measured[original],
                                     alternative=measured[alternative])
                    yield (original, *citation), covers, diagnosis


def prior_probe_diagnoses(batch, cycle, retained, binding):
    """Attach the latest measured diagnosis to each matching retained assertion."""
    wanted = {}
    for probe in retained:
        key = (owner_recovery.controls_key(probe), probe['reference'], probe['quote'])
        wanted.setdefault(key, set()).update(probe['covers'])
    result = []
    for number, ep in sorted(batch['issue_supervision'].items(), key=lambda item: int(item[0]), reverse=True):
        if not wanted:
            break
        if int(number) >= cycle:
            continue
        for turn in reversed(ep['turns']):
            if turn.get('contract') != binding:
                continue
            matches = {}
            for key, covers, diagnosis in measured_comparisons(turn, ep['tree']):
                overlap = covers & wanted.get(key, set())
                if overlap:
                    pair = (key, diagnosis['alternative']['control'])
                    match = matches.setdefault(pair, dict(diagnosis, tree=ep['tree'], cycle=int(number),
                                                          reference=key[1], quote=key[2], covers=set()))
                    match['covers'].update(overlap)
            # Keep all alternatives from this investigation, including ones that failed.
            for (key, _), match in matches.items():
                wanted[key].difference_update(match['covers'])
                result.append(dict(match, covers=sorted(match['covers'])))
            wanted = {k: v for k, v in wanted.items() if v}
    return result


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
            if 'contract' in turn:
                # The receipt file authenticates the result even on a resumed turn.
                receipt = checks.measurement(session, state, batch, turn.setdefault('measurements', {}),
                    directory, candidate_tree, probe, patch, variant, turn['contract'], budget, turn.get('trace'))
                row = dict(probe=i, variant=variant, control_key=key, **receipt)
                if completed and row not in evidence:
                    raise ApiError('integrity_failed', 'Saved issue probe outcome differs from its receipt.')
                if not completed:
                    evidence.append(row)
                    session.save(state)
                continue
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
    for key in turn.get('discriminators', {}).values():
        if results.get((key, 'before')) != 'fail':
            return False
    for key in turn.get('boundaries', {}).values():
        if results.get((key, 'before')) != 'pass':
            return False
    return set(blockers) <= proven


def evidence_handoff(directory, turn, observations, carried, omitted, blockers, *, previous_evidence):
    from .storage import write_json
    evidence_path = directory / 'probe-evidence.json'
    cases = turn.get('controls', carried)
    saved = turn.get('receipts', [])
    evidence = dict(findings=observations, probes=cases, sources=turn.get('sources', {}), receipts=saved, omitted=omitted)
    if 'prior_probe_diagnoses' in turn:
        evidence['prior_probe_diagnoses'] = turn['prior_probe_diagnoses']
    write_json(evidence_path, evidence)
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
    versioned = batch.get('issue_recovery_version') == 3
    scope = digest([batch.get('fingerprints'), approved]) if versioned else None
    carried, omitted = retained_cases(batch, cycle, episode['blockers'], scope=scope)
    binding = checks.contract(state, batch, approved) if versioned else None
    if versioned:
        inputs['probe_comparison_instructions'] = (
            'When a retained check may depend on an invalid fixture, state the disputed assumption and cite '
            'the requirement or producer evidence in hypothesis. Use comparisons to link the original and '
            'alternative by control ID or unique probe name on the unpatched tree. Keep the original assertion. '
            'Prior probe diagnoses are advisory. Before reusing one, compare its cited evidence and receipts '
            'with the current requirement and producer on this tree. If the evidence still holds, cite the '
            'earlier comparison and focus on the outstanding defect. Reassess a changed assumption. '
            'The controller replays retained checks. Deployment still requires its own evidence.')
        diagnoses = prior_probe_diagnoses(batch, cycle, [*carried, *episode.get('protected', [])], binding)
        if diagnoses:
            inputs['prior_probe_diagnoses'] = diagnoses
            inputs['current_tree'] = tree
    if episode.get('strategy'):
        inputs['strategy_change'] = episode['strategy']
        prior = next(iter(episode['strategy'].values()))
        inputs['comparison_trees'] = list(dict.fromkeys([prior['previous_tree'], *inputs['comparison_trees']]))
        omitted = sorted(set(omitted) - {p['name'] for p in episode['protected']})
        inputs['attempted_change'] = owner_git.diff(session, prior['previous_tree'], tree)[:65536]
        inputs['protected_controls'] = episode['protected']
        inputs['strategy_instructions'] = ('The actual previous repair passed its registered checks and review '
            'observed the supplied counterexample. Cover every strategy ID. Name a proposed failing discriminator '
            'and a distinct nearby control that passes before and after the patch.')
    while True:
        number = len(turns) or 1
        if not turns:
            turns.append({})
        turn = turns[-1]
        directory = session.path / 'issue-supervision' / batch['id'] / episode.get('directory', str(cycle)) / str(number)
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        if versioned:
            turn.update(contract=binding, scope=scope)
        if number == 2:
            inputs['previous_experiment'] = {k: v for k, v in turns[0].items() if k != 'prior_probe_diagnoses'}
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
        available = checks.remaining(batch)
        budget = experiments.Budget(available, available)
        turn['seconds'] = turn.get('seconds', 0) + turn.pop('reserved', 0)
        turn['reserved'] = available
        session.save(state)
        message = f"Issue recovery · cycle {cycle} · {', '.join(episode['blockers'])} · investigation {number}"
        emit('progress', message=message)
        start = time.monotonic()
        improved = False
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
                    if 'prior_probe_diagnoses' in inputs:
                        turn['prior_probe_diagnoses'] = inputs['prior_probe_diagnoses']
                    session.save(state)
                    with session_trace.stage('recovery/investigation', choice=choice, inputs=[batch.get('trace_next')],
                                             key=str(directory)) as handle:
                        proposal = experiments.investigate(session, state, batch, dict(choice=choice, budget=budget,
                            directory=directory, tree=tree, input=inputs,
                            usage_role=('issue/limit-diagnosis' if episode.get('terminal') else 'issue/supervisor')
                            if versioned else 'owner/supervisor'))
                        turn['trace'] = session_trace.complete(handle, proposal)

                turn['proposal'] = proposal
                session.save(state)
            proposal = owner_recovery.validate(turn['proposal'], inputs, episode['blockers'], strategy=episode.get('strategy'), regressions=inputs['regression_citations'])
            if episode.get('strategy') and proposal['action'] == 'experiment':
                turn['discriminators'], turn['boundaries'] = owner_recovery.strategy_controls(
                    proposal, episode['strategy'], {})
                if set(turn['discriminators']) != set(episode['strategy']):
                    raise ApiError('invalid_experiment', 'Cover every recurring requirement with a distinguishing probe.')
            controls = list(proposal['probes'])
            if number == 2 and proposal['action'] == 'experiment' and proposal['patch']:
                # A second hypothesis must preserve behavior already measured by the first experiment.
                for probe in turns[0]['proposal']['probes']:
                    if probe not in controls:
                        controls.append(probe)
            if modern:
                if 'controls' not in turn:
                    freeze_controls(turn, proposal['probes'], controls[len(proposal['probes']):] + episode.get('protected', []) + carried)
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
            follow = not episode.get('terminal') and not improved and number == 1 and any(r['status'] in ('pass', 'fail') for r in evidence)
        except (ApiError, ValueError, OSError) as exc:
            if isinstance(exc, ApiError) and exc.code not in ('invalid_experiment', 'recovery_budget', 'recovery_timeout',
                                                               'model_failed', 'independence_failed', 'output_limit'):
                raise
            summary = f'Recovery diagnostic unavailable: {exc}.'
            if not episode.get('terminal'):
                summary += ' Continue the allocated repair.'
            follow = False
        if modern:
            summary += evidence_handoff(directory, turn, observations, carried, omitted, episode['blockers'],
                                        previous_evidence=number > 1 and 'citations' in turns[0])
        if versioned and modern and improved:
            checks.seal(episode, turn, directory, binding, scope, omitted)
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


def diagnose_limit(session, state, batch, approved, record, binding):
    """Diagnose a verified recurring failure once, before returning the durable limit stop."""
    key = digest([record['id'], binding])
    diagnoses = batch.setdefault('issue_diagnoses', {})
    if key in diagnoses:
        return
    value = record.get('projected', record['raw'])
    blockers = [record['lineage'][f['id']] for f in value['findings'] if f['blocking']]
    episode = episode_for(batch, blockers, record, binding)
    if not episode or not episode.get('strategy'):
        return
    previous = next((e for e in [*diagnoses.values(), *batch.get('issue_supervision', {}).values()]
                     if e.get('approach') == episode['approach'] and e['blockers'] == episode['blockers']), None)
    if previous:
        batch['review_stop']['details']['diagnosis'] = dict(status=previous['status'], summary=previous.get('guidance'))
        session.save(state)
        return
    if checks.remaining(batch) <= 0:
        batch['review_stop']['details']['diagnosis'] = dict(status='budget_exhausted',
            summary='The remaining recovery budget could not cover a diagnosis.')
        session.save(state)
        return
    episode.update(directory='limit-' + key, round=record['id'], contract=binding, terminal=True)
    diagnoses[key] = episode
    details = batch['review_stop']['details']
    details['diagnosis'] = dict(key=key, status='pending')
    session.save(state)
    investigate(session, state, batch, approved, episode, len(batch['review_history']['cycles']) + 1)
    details['diagnosis'].update(status=episode['status'], summary=episode['guidance'])
    if any(r.get('unavailable_project') for turn in episode['turns'] for r in turn.get('receipts', [])):
        details['next_action'] = 'verify_environment'
    session.save(state)
