"""Evidence-led technical recovery of individual and combined automatic Owner fixes."""
from contextlib import contextmanager
import copy
import time
import uuid

from . import owner_experiments, owner_git, owner_providers, owner_scope, session_trace as trace
from .common import ApiError, digest, now, read_json
from .events import emit
from .storage import hash_file, write_json

TURN_SECONDS = 300


def eligible(batch, report, *, implementation=False):
    # Old unstructured reports do not establish which work was independently assessed.
    return (batch.get('auto_commit') and not batch.get('verify_only') and batch.get('execution_kind') != 'issue_harness'
            and isinstance(report, dict) and ('assessment' in report or (implementation and 'case_results' in report))
            and (report.get('assessment') != 'incomplete' or report.get('repair_basis')
                 or any(c['status'] in ('failed', 'unavailable') for c in report.get('case_results', [])))
            and not any(o.get('status') == 'clarify' for o in report.get('outcomes', [])))


def resumable(batch, target, settings=None):
    ep = target.get('supervision')
    if ep:
        if not eligible(batch, ep['evidence'], implementation=True):
            return False
        if ep.get('paused_for') == 'recovery_budget' and settings is not None:
            return remaining(settings, batch) > 0
        return ep['phase'] in ('investigating', 'handoff', 'gate', 'reverify')
    report = target.get('review') or target.get('implementation')
    if not target.get('recovery_stop') or not eligible(batch, report, implementation=report is target.get('implementation')):
        return False
    tree = (target.get('held_checkpoint') or target.get('after') or batch['checkpoint'])['tree']
    if (report.get('case_tree') or (batch.get('review_tree') if target is batch else None) or tree) != tree:
        return False
    if target.get('verification_blocked'):
        return True
    # Match the saved planner decision to this target's rejected candidate.
    keys = set(target.get('items', []))
    for attempt in reversed(batch.get('attempts', [])):
        result = attempt.get('result') or {}
        if (attempt.get('role') == 'plan' and attempt.get('after', {}).get('tree') == tree
                and isinstance(result, dict) and 'decision' in result):
            covered = {key for step in result.get('tasks', []) for key in step['items']}
            return result['decision'] == 'repeated_failure' and covered == keys
    return False


def new_episode():
    return dict(id=uuid.uuid4().hex, phase='investigating', controls={}, receipts={}, turns=[],
                inconclusive=0, elapsed=0, refuted=[], started_at=now())


def episode(session, state, batch, target, report):
    ep = target.get('supervision')
    if ep is None:
        ep = target['supervision'] = new_episode()
    ep['evidence'] = report
    session.save(state)
    return ep


def profile_changed(target):
    """Retain the old evidence and cost while invalidating outcomes tied to the previous profile."""
    old = target.get('supervision')
    if not old or old['phase'] == 'verified':
        return
    if old['phase'] == 'stopped' and not (target.get('verification_blocked') or old.get('paused_for') == 'environment'):
        return
    target.setdefault('previous_supervision', []).append(old)
    ep = target['supervision'] = new_episode()
    ep.update(controls=copy.deepcopy(old['controls']), protected_pass=list(old.get('protected_pass', [])),
              evidence=old['evidence'], trace=old.get('trace'))
    if held := target.get('held_checkpoint'):
        ep.update(held_tree=held['tree'], investigate_tree=held['tree'])
    return True


def remaining(settings, batch):
    limit = settings.get('recovery_limit_seconds')
    if limit is None:
        return float('inf')
    return limit - batch.get('archived_recovery_seconds', 0) - sum(
        (ep.get('elapsed', 0) + ep.get('reserved_seconds', 0)) for t in [batch, *batch['tasks']]
        for ep in [t.get('supervision', {}), *t.get('previous_supervision', [])])


@contextmanager
def account(session, state, batch, ep, budget):
    # A hard kill cannot make already allocated subscription or setup time available again.
    # On a normal exit, replace the reservation with actual elapsed time.
    started = time.monotonic()
    original_deadline = budget.active_deadline
    if 'recovery_limit_seconds' in state['settings']:
        setup = (batch.get('environment_profile') or {}).get('timeout', 600) if batch.get('environment_profile') else 0
        ep['reserved_seconds'] = max(0, min(budget.deadline - started, budget.active_deadline - started + setup))
    session.save(state)
    try:
        yield
    finally:
        ep.pop('reserved_seconds', None)
        elapsed = time.monotonic() - started
        ep['elapsed'] += elapsed
        if ep['turns'] and ep['turns'][-1]['status'] == 'pending':
            turn = ep['turns'][-1]
            turn['active_seconds'] = turn.get('active_seconds', 0) + max(0, elapsed - (budget.active_deadline - original_deadline))
        session.save(state)


def contract(batch, data):
    return digest([batch['baseline'], batch.get('fingerprints'), data['verification_cases'],
                   owner_scope.sources(data), batch.get('environment_profile')])


def directory(session, batch, target):
    return session.path / 'recovery' / batch['id'] / target['supervision']['id']


def decision(batch, ep, label, message, *sources):
    ep['message'] = message
    ep['trace'] = trace.decision('recovery_' + label, sources=[ep.get('trace'), *sources],
                                 summary=message, key=f"{ep['id']}:{len(ep['turns'])}:{label}")
    batch['trace_candidate'] = ep['trace']
    emit('progress', message='Owner recovery · ' + message)


def stop(session, state, batch, target, message, *, reason=None):
    ep = target['supervision']
    ep.update(resume_phase=ep['phase'], phase='stopped', paused_for=reason)
    batch.pop('recovery_planning', None)
    target['recovery_stop'] = message
    decision(batch, ep, 'paused', message)
    session.save(state)
    return False


def obligations(report):
    """Stable names for the independent blockers and missing case evidence on this candidate."""
    required = {'blocker-' + digest(text)[:12]: text for text in report.get('blocking', [])}
    required.update({'case-' + row['id']: row['evidence'] for row in report.get('case_results', [])
                     if row['status'] in ('failed', 'unavailable')})
    return required


def validate(value, data, required):
    if not isinstance(value, dict) or value.get('action') not in ('stop', 'experiment'):
        raise ApiError('invalid_experiment', 'Choose a recovery experiment or explain the stop.')
    for field in ('focus', 'hypothesis', 'patch'):
        if not isinstance(value.get(field), str) or len(value[field]) > (256000 if field == 'patch' else 8000):
            raise ApiError('invalid_experiment', 'Invalid recovery ' + field)
    if not value['focus'].strip() or not value['hypothesis'].strip():
        raise ApiError('invalid_experiment', 'Describe the hypothesis and the next decision.')
    probes = value.get('probes')
    if not isinstance(probes, list) or len(probes) > 4:
        raise ApiError('invalid_experiment', 'Register at most four focused probes per investigation.')
    refs = owner_scope.sources(data)
    for probe in probes:
        if (not isinstance(probe, dict) or not isinstance(probe.get('reference'), str)
                or not owner_scope.cited(probe['reference'], probe.get('quote'), refs)
                or not isinstance(probe.get('covers'), list)
                or not all(isinstance(k, str) and k in required for k in probe['covers'])
                or not isinstance(probe.get('name'), str) or not probe['name'].strip()
                or type(probe.get('predicts_pass')) is not bool
                or not isinstance(probe.get('stdin'), str) or len(probe['stdin']) > 64000
                or not isinstance(probe.get('argv'), list) or not 1 <= len(probe['argv']) <= 128
                or not all(isinstance(a, str) and '\0' not in a and len(a) < 16000 for a in probe['argv'])
                or not probe['argv'][0] or '/' in probe['argv'][0]):
            raise ApiError('invalid_experiment', 'Each probe needs an original citation, prediction, executable and arguments.')
    return value


def controls_key(probe):
    return digest([probe['argv'], probe['stdin']])


def observe(session, state, batch, target, tree, control_ids, patch='', *, budget):
    ep = target['supervision']
    root = directory(session, batch, target)
    outcomes = {}
    for identity in control_ids:
        probe = ep['controls'][identity]
        key = digest([tree, batch['baseline'], batch.get('environment_profile'), batch.get('fingerprints'),
                      identity, digest(patch)])
        saved = ep['receipts'].get(key)
        sources = [ep.get('trace'), batch.get('trace_candidate')]
        if saved and saved.get('status') != 'inconclusive':
            path = root / saved['artifact']
            if not path.is_file() or hash_file(path) != saved['hash']:
                raise ApiError('integrity_failed', 'Saved recovery receipt changed.')
            value = read_json(path)
            ep['trace'] = trace.reuse('recovery/probe', path, {'status': 'observed'}, inputs=sources)
        else:
            dest = root / ('probe-' + uuid.uuid4().hex)
            with account(session, state, batch, ep, budget):
                with trace.stage('recovery/probe', inputs=sources, key=key, context={'batch': batch['id']}) as handle:
                    variant = 'with patch' if patch else 'unchanged'
                    emit('progress', message=f"Owner recovery · checking {probe['name']} on {tree[:12]} ({variant})")
                    value = owner_experiments.replay(session, state, batch, tree, dest, probe, patch, budget)
                    path = dest / 'receipt.json'
                    detail = f"{probe['name']} on {tree[:12]} ({variant}): {value['status']}. "
                    detail += f"Command {probe['argv']!r}, exit {value['exit_code']}. {value['diagnostic']}"
                    ep['trace'] = trace.complete(handle, dict(status=value['status'], summary=detail), path)
                    ep['receipts'][key] = dict(artifact=str(path.relative_to(root)), hash=hash_file(path), status=value['status'])
        outcomes[identity] = value['status']
        ep.setdefault('observations', {})[identity] = {k: value.get(k) for k in ('tree', 'patch', 'status', 'exit_code', 'diagnostic', 'stdout', 'unavailable_project')}
    return outcomes


def review_evidence(target, tree):
    ep = target.get('supervision', {})
    if ep.get('phase') not in ('reviewing', 'verified'):
        return []
    return [{**ep['controls'][key], **observation}
            for key, observation in ep.get('observations', {}).items()
            if key in ep.get('protected_pass', []) and observation['tree'] == tree and observation['patch'] == digest('')]


def recent_attempts(batch, tree, keys):
    history, comparisons = [], []
    for attempt in reversed(batch.get('attempts', [])):
        result = attempt.get('result')
        if not isinstance(result, dict):
            continue
        affected = {o['item'] for o in result.get('outcomes', [])}
        if affected and affected.isdisjoint(keys):
            continue
        snapshot = attempt.get('after', {}).get('tree')
        if not snapshot:
            continue
        summary = result.get('basis') or result.get('summary')
        if summary:
            history.append(dict(role=attempt['role'], tree=snapshot, result=summary, blockers=result.get('blocking', [])))
        if snapshot != tree and snapshot not in comparisons and len(comparisons) < 2:
            comparisons.append(snapshot)
        if len(history) >= 6:
            break
    return history, comparisons


def investigate(session, state, batch, target, data, tree, budget):
    ep = target['supervision']
    turns = ep['turns']
    choice = state['settings'].get('recovery', batch['settings']['review'])
    turn = turns[-1] if turns and turns[-1]['status'] == 'pending' else None
    held_tree = ep.get('investigate_tree') or ep.get('held_tree')
    intent = digest([tree, held_tree or tree, ep['contract'], ep['evidence']])
    if turn and turn['intent'] != intent:
        turn['status'] = 'superseded'
        turn = None
    if turn and turn.get('dispatched') and not turn.get('proposal_hash'):
        turn.update(status='interrupted', outcome='Supervisor call interrupted before a proposal was saved.')
        turn = None
    if turn is None:
        turn = dict(id=uuid.uuid4().hex, tree=tree, intent=intent, choice=copy.deepcopy(choice), status='pending')
        turns.append(turn)
    required = obligations(ep['evidence'])
    dest = directory(session, batch, target) / turn['id']
    seal = dest / 'proposal.json'
    budget.active_deadline -= turn.get('active_seconds', 0) - turn.get('replay_offset_seconds', 0)
    if turn.get('proposal_hash'):
        value = sealed_proposal(session, batch, target, turn)
        ep['trace'] = trace.reuse('recovery/investigation', seal, {'status': 'proposal'}, inputs=[ep.get('trace')])
        return validate(value, data, required), turn
    budget.check()
    history = [{k: t[k] for k in ('id', 'tree', 'hypothesis', 'outcome', 'before', 'after') if k in t} for t in turns[:-1]]
    previous = [entry for group in target.get('previous_recoveries', []) for entry in group] + target.get('recovery_attempts', [])
    recent, comparisons = recent_attempts(batch, tree, {i['key'] for i in data['feedback']})
    if held_tree and held_tree != tree:
        comparisons = [held_tree, *(c for c in comparisons if c != held_tree)][:2]
    inputs = dict(required_coverage=required, recent_attempts=recent, comparison_trees=comparisons,
                  feedback=data['feedback'], repair_scope=data.get('repair_scope', {}),
                  retained_cases=data['verification_cases'], current_findings=ep['evidence'],
                  prior_plans=[e.get('plan', {}).get('basis', 'Direct repair') for e in previous],
                  history=history, controls=ep['controls'], results=ep.get('observations', {}), latest_observation=ep.get('last_observation'),
                  current_candidate=tree, prior_candidate=held_tree, elapsed_seconds=int(ep['elapsed']))
    if partial := ep.get('partial_proposal'):
        previous_turn = next(t for t in turns if t['id'] == partial)
        inputs['previous_experiment_patch'] = sealed_proposal(session, batch, target, previous_turn)['patch']
    if held_tree and held_tree != tree:
        inputs['held_to_current_diff'] = owner_git.diff(session, held_tree, tree)
    context = dict(input=inputs, tree=tree, directory=str(dest), budget=budget, choice=turn['choice'])
    dest.mkdir(parents=True, mode=0o700, exist_ok=True)
    turn.update(dispatched=True, started_at=now())
    session.save(state)
    stage = trace.stage('recovery/investigation', choice=turn['choice'], key=turn['id'], artifact=seal,
                        inputs=[ep.get('trace'), batch.get('trace_candidate')], context={'batch': batch['id']})
    try:
        with account(session, state, batch, ep, budget), stage as handle:
            subject = 'combined patch' if target is batch else f"task {target['id']}"
            emit('progress', message=f"Owner recovery · investigating {subject} · turn {len(turns)}")
            value = validate(owner_providers.invoke(session, state, batch, 'supervisor', context), data, required)
            write_json(seal, value)
            turn['proposal_hash'] = hash_file(seal)
            session.save(state)
            ep['trace'] = trace.complete(handle, dict(status=value['action'], summary=value['hypothesis']), seal)
            return value, turn
    except ApiError as exc:
        if exc.code == 'cancelled' and not turn.get('proposal_hash'):
            turn.update(status='interrupted', outcome=str(exc))
        elif exc.code in ('model_failed', 'unsupported_model', 'command_failed'):
            # No technical conclusion was reached. An explicit resume may use corrected provider settings.
            turn.update(status='provider_failed', outcome=str(exc))
        raise
    finally:
        session.save(state)


def supervise(session, state, batch, target, data, report):
    from .owner_fixes import check_fresh
    ep = episode(session, state, batch, target, report)
    if ep['phase'] == 'stopped':
        return False
    if reservation := ep.pop('reserved_seconds', 0):
        ep['elapsed'] += reservation
        session.save(state)
    tree = batch['checkpoint']['tree']
    binding = contract(batch, data)
    if ep.get('contract', binding) != binding:
        return stop(session, state, batch, target, 'Recovery evidence belongs to a different verification contract. Replan the changed cases.')
    ep['contract'] = binding
    if ep['phase'] == 'handoff' and ep.get('handoff_tree') == tree:
        return True
    ep['phase'] = 'investigating'
    if not ep.get('trace') or ep.get('review_trace') != batch.get('trace_candidate'):
        source = target.get('trace_result') if target is not batch else trace.marked('acceptance_result')
        decision(batch, ep, 'investigate', report.get('summary', 'Investigate the remaining failure'), source,
                 batch.get('trace_candidate'))
        ep['review_trace'] = batch.get('trace_candidate')
    batch['recovery_planning'] = target['id']
    while True:
        check_fresh(session, state, batch)
        try:
            budget = owner_experiments.Budget(remaining(state['settings'], batch), TURN_SECONDS)
            value, turn = investigate(session, state, batch, target, data, tree, budget)
            turn['hypothesis'] = value['hypothesis']
            if value['action'] == 'stop':
                turn.update(status='completed', outcome=value['focus'])
                return stop(session, state, batch, target, value['focus'])
            budget.check()
            for probe in value['probes']:
                # A recorded command cannot earn coverage of a different blocker by relabeling its old result.
                ep['controls'].setdefault(controls_key(probe), copy.deepcopy(probe))
            required = obligations(report)
            proposed = {controls_key(probe) for probe in value['probes']}
            protected = set(ep.get('protected_pass', []))
            observations = ep.get('observations', {})
            # Keep the replay set stable if interrupted between the baseline and patched runs.
            control_ids = turn.setdefault('control_ids', [
                k for k, probe in ep['controls'].items()
                if k in proposed or k in protected or (
                    not required.keys().isdisjoint(probe['covers']) and observations.get(k, {}).get('status') != 'inconclusive')
            ])
            if not control_ids:
                raise ApiError('invalid_experiment', 'The experiment supplied no replayable control.')
            held_tree = ep.get('investigate_tree')
            held = {}
            if held_tree and held_tree != tree:
                held = observe(session, state, batch, target, held_tree, control_ids, budget=budget)
                turn['held'] = held
            before = observe(session, state, batch, target, tree, control_ids, budget=budget)
            protected.update(k for k in before if before[k] == 'pass')
            ep['protected_pass'] = sorted(protected)
            after = observe(session, state, batch, target, tree, control_ids, value['patch'], budget=budget) if value['patch'] else before
            gained = {k for k in before if before[k] == 'fail' and after[k] == 'pass'}
            regressed = any(after[k] != 'pass' for k in protected)
            claim = sorted({ep['controls'][k]['reference'] for k in gained})
            demonstrated = digest([tree, claim, digest(value['patch'])])
            covered = {item for k, result in after.items() if result == 'pass' for item in ep['controls'][k]['covers']}
            missing = required.keys() - covered
            turn.update(status='completed', before=before, after=after)
            if (gained and not missing and not regressed
                    and demonstrated not in ep.get('handoffs', [])):
                ep.setdefault('handoffs', []).append(demonstrated)
                ep.update(phase='handoff', handoff_tree=tree, required_pass=[k for k in after if after[k] == 'pass'],
                          focus=value['focus'], proposal=turn['id'])
                turn['outcome'] = 'Improved ' + ', '.join(ep['controls'][k]['name'] for k in sorted(gained))
                decision(batch, ep, 'handoff', turn['outcome'] + '. ' + value['focus'])
                session.save(state)
                return True
            refuted_blocker = any(not p['predicts_pass'] and before[controls_key(p)] == 'pass'
                                  for p in value['probes'])
            reassess = (report.get('assessment') == 'incomplete' or 'fail' in held.values() or refuted_blocker)
            checks_passed = not missing if required else all(v == 'pass' for v in before.values())
            if (report.get('assessment') and not value['patch'] and reassess and checks_passed and not regressed
                    and ep.get('reverified_tree') != tree):
                ep.pop('investigate_tree', None)
                ep.update(phase='reverify', reverified_tree=tree)
                turn['outcome'] = 'Focused replay supports independent reassessment on the unchanged tree.'
                decision(batch, ep, 'reverify', 'Focused controls passed. Repeat independent verification on this candidate.')
                session.save(state)
                return True
            disproved = {p['reference'] + (' expected pass' if p['predicts_pass'] else ' expected fail')
                         for p in value['probes'] if before[controls_key(p)] == ('fail' if p['predicts_pass'] else 'pass')}
            novel = disproved.difference(ep['refuted'])
            if gained and missing and not regressed:
                previous = set(ep.get('partial_coverage', []))
                ep.update(partial_coverage=sorted(previous | covered), partial_proposal=turn['id'])
                message = 'Replay still needs passing evidence for ' + ', '.join(required[k] for k in sorted(missing))
                ep['inconclusive'] = 0 if covered - previous else ep['inconclusive'] + 1
            elif novel and not regressed and not value['patch']:
                ep['refuted'].extend(sorted(novel))
                ep['inconclusive'] = 0
                message = 'Prediction disproved: ' + ', '.join(sorted(novel))
            else:
                ep['inconclusive'] += 1
                message = 'No verified gain. ' + ', '.join(f"{ep['controls'][k]['name']}: {before[k]} to {after[k]}" for k in after)
            turn['outcome'] = message
        except ApiError as exc:
            if exc.code == 'recovery_budget':
                return stop(session, state, batch, target, str(exc), reason=exc.code)
            if exc.code not in ('invalid_experiment', 'recovery_timeout', 'output_limit'):
                raise
            turn = ep['turns'][-1]
            if (exc.code == 'recovery_timeout' and turn.get('proposal_hash')
                    and 'control_ids' not in turn and 'replay_offset_seconds' not in turn):
                # Spend the next allowance on the sealed proposal, without another supervisor call.
                turn['replay_offset_seconds'] = turn.get('active_seconds', 0)
                decision(batch, ep, 'replay', 'Continuing controller checks from the saved proposal.')
                session.save(state)
                continue
            turn.update(status='inconclusive', outcome=str(exc))
            ep['inconclusive'] += 1
            message = str(exc)
        ep['last_observation'] = message
        decision(batch, ep, 'observation', message)
        if ep['inconclusive'] >= 2:
            environment_failure = any(v.get('unavailable_project') for v in ep.get('observations', {}).values())
            return stop(session, state, batch, target, 'Recovery paused after two inconclusive investigations. ' + message,
                        reason='environment' if environment_failure else 'no_progress')
        session.save(state)


def sealed_proposal(session, batch, target, turn):
    seal = directory(session, batch, target) / turn['id'] / 'proposal.json'
    if not seal.is_file() or hash_file(seal) != turn['proposal_hash']:
        raise ApiError('integrity_failed', 'Saved recovery proposal changed.')
    return read_json(seal)


def handoff(session, batch, target, data):
    ep = target['supervision']
    if ep['handoff_tree'] != batch['checkpoint']['tree'] or ep['contract'] != contract(batch, data):
        raise ApiError('stale_candidate', 'The live candidate or retained contract changed after the recovery experiment.')
    turn = next(t for t in ep['turns'] if t['id'] == ep['proposal'])
    proposal = sealed_proposal(session, batch, target, turn)
    if ep.pop('investigate_tree', None):
        held = target.pop('held_checkpoint', None)
        if held and held['tree'] != batch['checkpoint']['tree']:
            target['before'] = copy.deepcopy(batch['checkpoint'])
            data['task_diff'] = ''
    data['repair_focus'] = ep['focus'] + '\nExperimentally supported patch:\n' + proposal['patch']
    data['supervision_probes'] = [ep['controls'][k] for k in ep['required_pass']]
    ep['phase'] = 'gate'
    batch.pop('recovery_planning', None)


def gate(session, state, batch, target):
    """Allow an independent review only after the actual fix preserves the demonstrated improvement."""
    ep = target.get('supervision')
    if not ep or ep['phase'] != 'gate':
        return True
    tree = batch['checkpoint']['tree']
    try:
        budget = owner_experiments.Budget(remaining(state['settings'], batch), TURN_SECONDS)
        results = observe(session, state, batch, target, tree, ep['required_pass'], budget=budget)
    except ApiError as exc:
        if exc.code not in ('recovery_timeout', 'recovery_budget', 'output_limit'):
            raise
        return stop(session, state, batch, target, str(exc), reason=exc.code)
    missing = [ep['controls'][k]['name'] for k in ep['required_pass'] if results[k] != 'pass']
    if missing:
        ep['inconclusive'] += 1
        decision(batch, ep, 'gate_failed', 'Fixer candidate failed the demonstrated controls: ' + ', '.join(missing))
        ep['last_observation'] = ep['message']
        if ep['inconclusive'] >= 2:
            return stop(session, state, batch, target, ep['message'])
        ep['phase'] = 'investigating'
        session.save(state)
        return False
    ep.update(protected_pass=list(ep['required_pass']), inconclusive=0, phase='reviewing')
    decision(batch, ep, 'independent_check', 'Fixer candidate passed the demonstrated controls. Running independent verification.')
    session.save(state)
    return True


def investigable_stops(batch, settings):
    if (not batch.get('recovery_stop') or batch.get('discussion_stale') or batch.get('integrity_failure')
            or not batch.get('auto_commit') or batch.get('verify_only') or batch.get('execution_kind') == 'issue_harness'):
        return []
    held = [t for t in batch.get('tasks', []) if t.get('recovery_stop')]
    return [t for t in held or [batch] if resumable(batch, t, settings)]


def resume_stops(session, state, batch):
    targets = investigable_stops(batch, state['settings'])
    for target in targets:
        ep = target.get('supervision')
        if ep is None:
            ep = episode(session, state, batch, target, target.get('review') or target.get('implementation'))
        was_budget = ep.pop('paused_for', None) == 'recovery_budget'
        ep['phase'] = ep.pop('resume_phase', 'investigating') if was_budget else 'investigating'
        if held_candidate := target.get('held_checkpoint'):
            ep['held_tree'] = ep['investigate_tree'] = held_candidate['tree']
            if held_candidate['tree'] != batch['checkpoint']['tree']:
                ep['phase'] = 'investigating'
        if target is not batch:
            target['status'] = 'reviewing'
        target.pop('recovery_stop', None)
    if targets:
        batch.pop('recovery_stop', None)
        batch.pop('recovery_planning', None)
        session.save(state)
    return bool(targets)
