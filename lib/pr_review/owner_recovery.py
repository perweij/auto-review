"""Evidence-led technical recovery of individual and combined automatic Owner fixes."""
from contextlib import contextmanager
import copy
import time
import uuid

from . import owner_experiments, owner_git, owner_providers, owner_scope, session_trace as trace
from .common import ApiError, digest, now, read_json
from .events import emit
from .storage import hash_file, write_json

TURN_SECONDS = 15 * 60
# Older controllers used this single diagnostic for all pre-replay probe validation failures.
LEGACY_PROBE_ERROR = 'Each probe needs an original citation, prediction, executable and arguments.'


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
        if ep['phase'] == 'stopped' and ep.get('paused_for') == 'no_progress':
            return (remaining(settings or {}, batch) > 0
                    and bool(legacy_citation_stop(batch, target) or legacy_control_dispute(batch, target)
                             or replayable_repair(batch, target)))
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


def blocker_id(text):
    return 'blocker-' + digest(text)[:12]


def obligations(report):
    """Stable names for the independent blockers and missing case evidence on this candidate."""
    required = {blocker_id(text): text for text in report.get('blocking', [])}
    required.update({'case-' + row['id']: row['evidence'] for row in report.get('case_results', [])
                     if row['status'] in ('failed', 'unavailable')})
    return required


def regression_citations(batch, target, report):
    """Bind the independent reviewer's comparison evidence to the exact obligations it authorized."""
    if report.get('assessment') not in ('changes_requested', 'incomplete'):
        return {}
    rows = [r for r in report.get('repair_basis', []) if r.get('kind') == 'regression']
    if not rows:
        return {}
    blocking = report.get('blocking', [])
    identifiers = {text: blocker_id(text) for text in blocking}
    if target is batch and 'finding_coverage' in report:
        identifiers = report['finding_coverage']
    elif target is batch:
        # Older combined reviews retained finding IDs and projected texts separately, in order.
        rounds = batch.get('final_review_rounds', [])
        if not rounds or rounds[-1]['tree'] != report.get('case_tree') or rounds[-1]['assessment'] != report['assessment']:
            return {}
        findings = [f for f in rounds[-1]['findings'] if f['blocking']]
        texts = blocking[1:] if report['assessment'] == 'incomplete' else blocking
        if len(findings) != len(texts):
            return {}
        identifiers = {f['id']: blocker_id(text) for f, text in zip(findings, texts)
                       if text.startswith(f"[{f['severity']}] {f['title']}: ")
                       and '\nEvidence: ' + f['evidence'] in text}
    scope = owner_scope.contract(batch)
    revisions = {scope.get(field) for field in ('baseline', 'head', 'base')}
    if target is batch and batch.get('review_assignment'):
        revisions.update(r['tree'] for r in batch.get('final_review_rounds', []))
    citations = {}
    for row in rows:
        ref = row['reference']
        coverage = identifiers.get(row['blocker'])
        if not coverage or not ref or ref not in revisions:
            continue
        quotes = [row['source']]
        for entry in report.get('requirement_history', {}).values():
            if entry.get('status') != 'open' or row not in entry['sources']:
                continue
            # A requirement can group several findings. Its wording is a revision citation
            # only when every contributing basis established the behavior on that revision.
            for version in (entry, entry.get('original', {})):
                sources = version.get('sources')
                if sources and all(r['kind'] == 'regression' and r['reference'] == ref for r in sources):
                    quotes.append(version['expected'])
        citations[coverage] = dict(reference=ref, quotes=list(dict.fromkeys(quotes)))
    return citations


def first_combined_regression(batch, report):
    """Use early supervision only for an independently attributed, pinned regression."""
    return (batch['repairs'] == 0 and eligible(batch, report)
            and bool(regression_citations(batch, batch, report)))


def cites_protected_comparison(probe, value, required, controls, protected):
    """A replacement measurement can retain a protected citation after that blocker leaves review."""
    pairs = value.get('comparisons')
    if value['patch'] or not isinstance(pairs, list):
        return False
    for pair in pairs:
        if not isinstance(pair, dict) or pair.get('alternative') != probe['name']:
            continue
        key = pair.get('original')
        if not isinstance(key, str) or key not in protected:
            continue
        original = controls[key]
        if (probe.get('reference') == original['reference'] and probe.get('quote') == original['quote']
                and set(probe['covers']) == (required.keys() & original['covers'])):
            return True
    return False


def validate(value, data, required, strategy=None, controls=None, *, regressions=None, protected=(), allow_scope=False):
    actions = ('stop', 'experiment', 'scope_review') if allow_scope else ('stop', 'experiment')
    if not isinstance(value, dict) or value.get('action') not in actions:
        raise ApiError('invalid_experiment', 'Choose a recovery experiment or explain the stop.')
    for field in ('focus', 'hypothesis', 'patch'):
        if not isinstance(value.get(field), str) or len(value[field]) > (256000 if field == 'patch' else 8000):
            raise ApiError('invalid_experiment', 'Invalid recovery ' + field)
    if not value['focus'].strip() or not value['hypothesis'].strip():
        raise ApiError('invalid_experiment', 'Describe the hypothesis and the next decision.')
    probes = value.get('probes')
    if not isinstance(probes, list) or len(probes) > 4:
        raise ApiError('invalid_experiment', 'Register at most four focused probes per investigation.')
    if value['action'] == 'scope_review' and (probes or value['patch'] or value.get('comparisons') or value.get('strategy_change')):
        raise ApiError('invalid_experiment', 'Request independent scope review separately from repair experiments.')
    refs = owner_scope.sources(data)
    scope = data.get('repair_scope', {})
    pinned = {scope[k] for k in ('baseline', 'head', 'base') if scope.get(k)}
    regressions = regressions or {}
    for index, probe in enumerate(probes, 1):
        label = f'Probe {index}'
        if not isinstance(probe, dict) or not isinstance(probe.get('name'), str) or not probe['name'].strip():
            raise ApiError('invalid_experiment', f'{label} needs a name.')
        label += f" ({probe['name'][:120]})"
        covers = probe.get('covers')
        if not isinstance(covers, list) or not all(isinstance(k, str) and k in required for k in covers):
            raise ApiError('invalid_experiment', f'{label}: covers must list IDs from required_coverage.')
        ref, quote = probe.get('reference'), probe.get('quote')
        if not isinstance(ref, str) or not owner_scope.cited(ref, quote, refs):
            cited = covers and all(k in regressions and ref == regressions[k]['reference']
                                   and quote in regressions[k]['quotes'] for k in covers)
            if not cited and not (isinstance(ref, str) and ref in pinned
                                  and cites_protected_comparison(probe, value, required, controls, protected)):
                raise ApiError('invalid_experiment', f'{label}: reference and quote need an original citation from '
                               'selected feedback, pr or plan, or a listed regression citation for every covered ID.')
        if type(probe.get('predicts_pass')) is not bool:
            raise ApiError('invalid_experiment', f'{label}: predicts_pass must be true or false.')
        if not isinstance(probe.get('stdin'), str) or len(probe['stdin']) > 64000:
            raise ApiError('invalid_experiment', f'{label}: stdin must be a string of at most 64000 characters.')
        argv = probe.get('argv')
        if (not isinstance(argv, list) or not 1 <= len(argv) <= 128
                or not all(isinstance(a, str) and '\0' not in a and len(a) < 16000 for a in argv)
                or not argv[0] or '/' in argv[0]):
            raise ApiError('invalid_experiment', f'{label}: argv needs an executable name followed by its arguments '
                           '(1 to 128 strings, each under 16000 characters and free of NUL bytes).')
    if strategy and value['action'] == 'experiment':
        strategy_controls(value, strategy, controls or {})
    elif value.get('strategy_change'):
        raise ApiError('invalid_experiment', 'Strategy checks belong to the requested recurring requirements.')
    return value


def controls_key(probe):
    return digest([probe['argv'], probe['stdin']])


def strategy_controls(value, strategy, controls):
    """Resolve each proposed discriminator against a cited, replayable control."""
    rows = value.get('strategy_change')
    if not isinstance(rows, list) or not rows or len(rows) > len(strategy):
        raise ApiError('invalid_experiment', 'Identify the recurring requirements tested by this experiment.')
    resolved = {}
    boundaries = {}
    for row in rows:
        if (not isinstance(row, dict) or not all(isinstance(row.get(k), str) and row[k].strip()
                for k in ('requirement', 'common_cause', 'different_approach', 'discriminator'))
                or row['requirement'] not in strategy or row['requirement'] in resolved):
            raise ApiError('invalid_experiment', 'Identify the recurring requirement, common cause and different repair.')
        key = row['requirement']
        fields = [('discriminator', resolved)]
        if strategy[key].get('check_nearby_case'):
            fields.append(('boundary_check', boundaries))
        for field, selected in fields:
            name = row.get(field)
            if not isinstance(name, str) or not name.strip():
                raise ApiError('invalid_experiment', f'Identify the {field} probe for {key}.')
            matches = [p for p in value['probes'] if p['name'] == name]
            probe = controls.get(name)
            if matches:
                probe = matches[0] if len(matches) == 1 else None
            if probe:
                probe = controls.get(controls_key(probe), probe)
            if not probe or not set(strategy[key]['coverage']).intersection(probe['covers']):
                raise ApiError('invalid_experiment', f'Register the {field} probe against the recurring requirement.')
            selected[key] = controls_key(probe)
        if boundaries.get(key) == resolved[key]:
            raise ApiError('invalid_experiment', 'Use a distinct probe for the nearby case and valid input.')
    return resolved, boundaries


def protected_controls(ep):
    return set(ep.get('protected_pass', [])).union(ep.get('required_pass', []))


def reassessed(ep, tree):
    return ep.get('reverified_tree') == tree or any(
        (t['tree'] == tree and t.get('independent_reassessment')) or t.get('gate_dispute', {}).get('tree') == tree
        for t in ep.get('turns', []))


def legacy_control_dispute(batch, target):
    """Offer the new investigation once for a saved, unchanged post-fixer measurement failure."""
    ep = target['supervision']
    tree = batch['checkpoint']['tree']
    if (not ep.get('required_pass') or ep.get('control_investigation_tree') == tree or reassessed(ep, tree)
            or (target.get('held_checkpoint') or {}).get('tree', tree) != tree):
        return []
    unresolved = []
    for key in sorted(protected_controls(ep)):
        obs = ep.get('observations', {}).get(key, {})
        if (obs.get('tree') != tree or obs.get('patch') != digest('') or obs.get('unavailable_project')
                or obs.get('status') not in ('pass', 'inconclusive')):
            return []
        if obs['status'] == 'inconclusive':
            unresolved.append(key)
    offered = {k for turn in ep['turns'] if turn['tree'] == tree for k in turn.get('inconclusive_protected_controls', [])}
    return sorted(set(unresolved) - offered)


def alternative_controls(ep, proposal, required):
    """Bind the proposed comparisons to the original commands' recorded citations and coverage."""
    protected = protected_controls(ep)
    alternatives = {}
    comparisons = proposal.get('comparisons', [])  # Proposals sealed before control disputes have no links.
    if not isinstance(comparisons, list) or (comparisons and proposal['patch']):
        raise ApiError('invalid_experiment', 'Supply control comparisons on the unchanged candidate.')
    for pair in comparisons:
        if not isinstance(pair, dict) or not all(isinstance(pair.get(k), str) for k in ('original', 'alternative')):
            raise ApiError('invalid_experiment', 'Identify the original control and its alternative.')
        key, identity = pair['original'], pair['alternative']
        candidate = ep['controls'].get(identity)
        if candidate is None:
            matches = [p for p in proposal['probes'] if p['name'] == identity]
            if len(matches) != 1:
                raise ApiError('invalid_experiment', 'Identify the alternative by saved control ID or unique new probe name.')
            identity = controls_key(matches[0])
            candidate = ep['controls'].get(identity, matches[0])
        original = ep['controls'].get(key)
        if (key not in protected or not original or identity == key
                or (original['reference'], original['quote']) != (candidate['reference'], candidate['quote'])
                or not (required.keys() & original['covers']).issubset(candidate['covers'])):
            raise ApiError('invalid_experiment', "The alternative must independently exercise the protected control's "
                           'quoted requirement and current obligations: ' + key)
        alternatives.setdefault(key, []).append(identity)
    return alternatives


def measured_alternatives(results, unresolved, alternatives, observations):
    """Keep only pairings whose original is inconclusive and whose alternative actually passed."""
    comparisons = {}
    for key in sorted(unresolved):
        if results[key] != 'inconclusive' or observations[key].get('unavailable_project'):
            continue
        passing = {alt for alt in alternatives.get(key, []) if results.get(alt) == 'pass'}
        if passing:
            comparisons[key] = sorted(passing)
    return comparisons


def observe(session, state, batch, target, tree, control_ids, patch='', *, budget, preview=None, historical=False):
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
                    kwargs = {'fixer_snapshot': True} if preview is not None and not historical else {}
                    value = owner_experiments.replay(session, state, batch, tree, dest, probe, patch, budget, **kwargs)
                    path = dest / 'receipt.json'
                    detail = f"{probe['name']} on {tree[:12]} ({variant}): {value['status']}. "
                    detail += f"Command {probe['argv']!r}, exit {value['exit_code']}. {value['diagnostic']}"
                    ep['trace'] = trace.complete(handle, dict(status=value['status'], summary=detail), path)
                    ep['receipts'][key] = dict(artifact=str(path.relative_to(root)), hash=hash_file(path), status=value['status'])
        outcomes[identity] = value['status']
        observation = {k: value.get(k) for k in ('tree', 'patch', 'status', 'exit_code', 'diagnostic', 'stdout', 'unavailable_project')}
        if preview is None:
            ep.setdefault('observations', {})[identity] = observation
        else:
            preview[identity] = dict(observation, name=probe['name'], requirement=probe['quote'], expected_exit=0)
    return outcomes


def review_evidence(target, tree):
    ep = target.get('supervision', {})
    if ep.get('phase') not in ('reviewing', 'verified'):
        return []
    return [{**ep['controls'][key], **observation, 'control_id': key}
            for key, observation in ep.get('observations', {}).items()
            if key in ep.get('protected_pass', []) and observation['tree'] == tree and observation['patch'] == digest('')]


def dispute_on_tree(ep, tree):
    if ep.get('reverified_tree') == tree:
        for turn in reversed(ep['turns']):
            if turn.get('gate_dispute', {}).get('tree') == tree:
                return turn['gate_dispute']
            if turn['tree'] == tree and 'control_dispute' in turn:
                return turn['control_dispute']


def review_dispute(target, tree):
    ep = target.get('supervision', {})
    if ep.get('phase') in ('reviewing', 'verified'):
        if dispute := dispute_on_tree(ep, tree):
            return dict(dispute, instruction=(
                'Use the control IDs in recovery_evidence to compare each original measurement and its '
                'alternatives. Independently verify the original requirement and explain whether the '
                'alternatives exercise it. In structured assessments, record a status and concrete evidence '
                'in control_results under each original control ID. Report any observed mismatch as a defect and '
                'mark the assessment incomplete if the requirement cannot be verified.'))


def reviewed_comparisons(target, tree):
    review = target.get('review') or {}
    if review.get('case_tree') != tree or not review.get('control_results'):
        return {}
    dispute = dispute_on_tree(target['supervision'], tree) or {}
    return {k: alternatives for k, alternatives in dispute.get('comparisons', {}).items()
            if review['control_results'].get(k, {}).get('status') in ('tested', 'source_traced')}


def supported_controls(comparisons, results, observations):
    """Only inconclusive measurements can use substitutes. Replay every referenced alternative."""
    return {k: alts for k, alts in comparisons.items()
            if results.get(k) == 'inconclusive' and not observations[k].get('unavailable_project')
            and alts and all(results.get(alt) == 'pass' for alt in alts)}


def investigation_intent(ep, tree):
    return digest([tree, ep.get('investigate_tree') or ep.get('held_tree') or tree, ep['contract'], ep['evidence']])


def legacy_citation_stop(batch, target):
    """Offer one retry when the old validator rejected both submissions before measuring anything."""
    ep = target['supervision']
    tree = batch['checkpoint']['tree']
    turns = ep.get('turns', [])[-2:]
    if (len(turns) != 2 or ep.get('citation_retry_turn') == turns[-1]['id'] or not ep.get('contract')
            or any(t.get('status') != 'inconclusive' or t.get('outcome') != LEGACY_PROBE_ERROR
                   or t.get('proposal_hash') or 'control_ids' in t or t.get('tree') != tree for t in turns)):
        return False
    intent = investigation_intent(ep, tree)
    return all(t.get('intent') == intent for t in turns) and bool(regression_citations(batch, target, ep['evidence']))


def replayable_repair(batch, target):
    """Find a sealed repair the older controller rejected solely on a reviewed measurement."""
    ep = target['supervision']
    tree = batch['checkpoint']['tree']
    reviewed = reviewed_comparisons(target, tree)
    if not reviewed or (target.get('held_checkpoint') or {}).get('tree', tree) != tree:
        return None
    intent = investigation_intent(ep, tree)
    required = obligations(ep['evidence'])
    for turn in reversed(ep['turns']):
        if turn.get('intent') != intent:
            break
        if 'reviewed_comparisons' in turn or turn.get('replays'):
            break
        before, after = turn.get('before', {}), turn.get('after', {})
        if turn['status'] != 'completed' or not after or not turn.get('proposal_hash'):
            continue
        # A later investigation may have registered more controls. The new paired replay includes them.
        unresolved = {k for k in protected_controls(ep).intersection(after) if after[k] != 'pass'}
        passed = {k for k in after if after[k] == 'pass'}
        covered = {item for k in passed for item in ep['controls'][k]['covers']}
        if (unresolved and all(k in reviewed and before.get(k) == after.get(k) == 'inconclusive'
                               and passed.issuperset(reviewed[k]) for k in unresolved)
                and 'fail' not in after.values() and covered.issuperset(required)
                and any(before.get(k) == 'fail' for k in passed)):
            return turn
    return None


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
    intent = investigation_intent(ep, tree)
    if turn and turn['intent'] != intent:
        turn['status'] = 'superseded'
        turn = None
    if turn and turn.get('dispatched') and not turn.get('proposal_hash'):
        turn.update(status='interrupted', outcome='Supervisor call interrupted before a proposal was saved.')
        turn = None
    if turn and not turn.get('dispatched') and not turn.get('proposal_hash'):
        # No model has seen this turn yet; it uses the current supervisor choice.
        turn['choice'] = copy.deepcopy(choice)
    if turn is None:
        turn = dict(id=uuid.uuid4().hex, tree=tree, intent=intent, choice=copy.deepcopy(choice), status='pending')
        previous = replayable_repair(batch, target)
        turns.append(turn)
        if previous:
            turn.update(replays=previous['id'], proposal_hash=previous['proposal_hash'])
            decision(batch, ep, 'replay', 'Rechecking a saved repair with the independently verified alternatives.')
            session.save(state)
    required = obligations(ep['evidence'])
    strategy = ep['evidence'].get('strategy_change')
    regressions = regression_citations(batch, target, ep['evidence'])
    protected = protected_controls(ep)
    evidence = ep['evidence']
    allow_scope = (target is batch and evidence.get('assessment') == 'changes_requested'
                   and bool(evidence.get('repair_basis')) and evidence.get('case_tree') == tree
                   and all(c['status'] in ('tested', 'source_traced') for c in evidence.get('case_results', []))
                   and ep.get('scope_review_tree') != tree)
    dest = directory(session, batch, target) / turn.get('replays', turn['id'])
    seal = dest / 'proposal.json'
    budget.active_deadline -= turn.get('active_seconds', 0) - turn.get('replay_offset_seconds', 0)
    if turn.get('proposal_hash'):
        value = sealed_proposal(session, batch, target, turn)
        ep['trace'] = trace.reuse('recovery/investigation', seal, {'status': 'proposal'}, inputs=[ep.get('trace')])
        return validate(value, data, required, strategy, ep['controls'], regressions=regressions, protected=protected, allow_scope=allow_scope), turn
    budget.check()
    history = [{k: t[k] for k in ('id', 'tree', 'hypothesis', 'outcome', 'before', 'after', 'candidate_comparison', 'measured_alternatives', 'discriminators') if k in t}
               for t in turns[:-1]]
    previous = [entry for group in target.get('previous_recoveries', []) for entry in group] + target.get('recovery_attempts', [])
    recent, comparisons = recent_attempts(batch, tree, {i['key'] for i in data['feedback']})
    if strategy:
        compared_repairs = [r['tree'] for entry in strategy.values() for r in entry['previous_repairs']
                            if r.get('tree') and r['tree'] != tree]
        comparisons = list(dict.fromkeys([*compared_repairs, *comparisons]))
    if held_tree and held_tree != tree:
        comparisons = [held_tree, *(c for c in comparisons if c != held_tree)]
        if not strategy:
            comparisons = comparisons[:2]
    inputs = dict(required_coverage=required, recent_attempts=recent, comparison_trees=comparisons,
                  feedback=data['feedback'], repair_scope=data.get('repair_scope', {}),
                  retained_cases=data['verification_cases'], current_findings=ep['evidence'],
                  prior_plans=[e.get('plan', {}).get('basis', 'Direct repair') for e in previous],
                  history=history, controls=ep['controls'], results=ep.get('observations', {}), latest_observation=ep.get('last_observation'),
                  current_candidate=tree, prior_candidate=held_tree, elapsed_seconds=int(ep['elapsed']))
    if target is batch:
        inputs['allow_scope_review'] = allow_scope
        from . import owner_convergence
        if comparisons and owner_convergence.compare_repairs(ep['evidence'].get('requirement_history', {})):
            turn['comparison_tree'] = comparisons[0]
    if regressions:
        inputs['regression_citations'] = regressions
    if data.get('approved_issue_plan') and data['approved_issue_plan'] != inputs['repair_scope'].get('plan'):
        inputs['approved_issue_plan'] = data['approved_issue_plan']
    if len(turns) >= 2:
        prior = turns[-2]
        if prior.get('intent') == intent and (ep.get('citation_retry_turn') == prior['id'] or prior['status'] == 'invalid_proposal'):
            # Rejected submissions are unsealed. Use one only as context for a fresh decision.
            try:
                inputs['unverified_previous_submission'] = owner_experiments.read_submission(dest.parent / prior['id'])
            except (OSError, ValueError, RecursionError):
                pass  # The diagnostic and authorized citations suffice when the draft is unavailable.
    if strategy:
        inputs['strategy_change'] = strategy
    inputs['inconclusive_protected_controls'] = sorted(k for k in protected
        if (obs := inputs['results'].get(k, {})).get('tree') == tree
        and obs.get('patch') == digest('') and obs.get('status') == 'inconclusive')
    if comparisons_on_tree := reviewed_comparisons(target, tree):
        inputs['independently_reviewed_comparisons'] = comparisons_on_tree
    if inputs['inconclusive_protected_controls']:
        turn['inconclusive_protected_controls'] = inputs['inconclusive_protected_controls']
    if partial := ep.get('partial_proposal'):
        previous_turn = next(t for t in turns if t['id'] == partial)
        if previous_turn.get('intent') == intent:
            inputs['previous_experiment_patch'] = sealed_proposal(session, batch, target, previous_turn)['patch']
    if held_tree and held_tree != tree:
        inputs['held_to_current_diff'] = owner_git.diff(session, held_tree, tree)
    context = dict(input=inputs, tree=tree, directory=str(dest), budget=budget, choice=turn['choice'])
    dest.mkdir(parents=True, mode=0o700, exist_ok=True)
    turn.update(dispatched=True, started_at=now())
    session.save(state)
    if strategy:
        decision(batch, ep, 'strategy_change', 'Investigating a different repair for ' + ', '.join(strategy))
    stage = trace.stage('recovery/investigation', choice=turn['choice'], key=turn['id'], artifact=seal,
                        inputs=[ep.get('trace'), batch.get('trace_candidate')], context={'batch': batch['id']})
    try:
        with account(session, state, batch, ep, budget), stage as handle:
            subject = 'combined patch' if target is batch else f"task {target['id']}"
            emit('progress', message=f"Owner recovery · investigating {subject} · turn {len(turns)}")
            value = validate(owner_providers.invoke(session, state, batch, 'supervisor', context),
                             data, required, strategy, ep['controls'], regressions=regressions, protected=protected, allow_scope=allow_scope)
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
        summary = report.get('summary', 'Investigate the remaining failure')
        if target is batch and first_combined_regression(batch, report):
            summary = 'Check the cited revision regression before the first combined repair. ' + summary
        decision(batch, ep, 'investigate', summary, source,
                 batch.get('trace_candidate'))
        ep['review_trace'] = batch.get('trace_candidate')
    batch['recovery_planning'] = target['id']
    while True:
        check_fresh(session, state, batch)
        try:
            budget = owner_experiments.Budget(remaining(state['settings'], batch), TURN_SECONDS)
            value, turn = investigate(session, state, batch, target, data, tree, budget)
            ep.pop('invalid_proposal_intent', None)
            turn['hypothesis'] = value['hypothesis']
            if value['action'] == 'scope_review':
                ep.update(phase='reverify', scope_review_tree=tree, scope_reassessment=value['hypothesis'] + ' ' + value['focus'])
                turn.update(status='completed', outcome='Independent review of release scope requested.')
                decision(batch, ep, 'scope_reassessment', ep['scope_reassessment'])
                session.save(state)
                return True
            if value['action'] == 'stop':
                turn.update(status='completed', outcome=value['focus'])
                return stop(session, state, batch, target, value['focus'])
            budget.check()
            required = obligations(report)
            alternatives = alternative_controls(ep, value, required)
            for probe in value['probes']:
                # A recorded command cannot earn coverage of a different blocker by relabeling its old result.
                ep['controls'].setdefault(controls_key(probe), copy.deepcopy(probe))
            proposed = {controls_key(probe) for probe in value['probes']}
            proposed.update(k for linked in alternatives.values() for k in linked)
            strategy = report.get('strategy_change') or {}
            discriminators = {}
            boundaries = {}
            if strategy:
                # A large set of independent requirements may need several partial experiments.
                # Carry checks only within the same investigation intent.
                for earlier in ep['turns']:
                    if earlier.get('intent') == turn['intent']:
                        discriminators.update(earlier.get('discriminators', {}))
                        boundaries.update(earlier.get('boundary_checks', {}))
                selected, nearby = strategy_controls(value, strategy, ep['controls'])
                discriminators.update(selected)
                boundaries.update(nearby)
                turn['boundary_checks'] = boundaries
                proposed.update(boundaries.values())
                turn['discriminators'] = discriminators
                proposed.update(discriminators.values())
            protected = protected_controls(ep)
            observations = ep.get('observations', {})
            # Keep the replay set stable if interrupted between the baseline and patched runs.
            control_ids = turn.setdefault('control_ids', [
                k for k, probe in ep['controls'].items()
                if k in proposed or k in protected or (
                    not required.keys().isdisjoint(probe['covers']) and observations.get(k, {}).get('status') != 'inconclusive')
            ])
            control_ids.extend(sorted(protected.difference(control_ids)))
            if not control_ids:
                raise ApiError('invalid_experiment', 'The experiment supplied no replayable control.')
            held_tree = ep.get('investigate_tree')
            held = {}
            if held_tree and held_tree != tree:
                held = observe(session, state, batch, target, held_tree, control_ids, budget=budget)
                turn['held'] = held
            before = observe(session, state, batch, target, tree, control_ids, budget=budget)
            comparison = turn.get('comparison_tree')
            if comparison and comparison != tree and proposed:
                selected = [k for k in control_ids if k in proposed]
                # Include one known passing neighbor even for a single proposed discriminator.
                neighbor = next((k for k in control_ids if k in protected and k not in proposed), None)
                if neighbor:
                    selected.append(neighbor)
                prior = held if comparison == held_tree else observe(
                    session, state, batch, target, comparison, selected, budget=budget, preview={}, historical=True)
                turn['candidate_comparison'] = {comparison: {k: prior[k] for k in selected},
                                                tree: {k: before[k] for k in selected}}
            reviewed = supported_controls(reviewed_comparisons(target, tree), before, ep['observations'])
            if reviewed:
                turn['reviewed_comparisons'] = reviewed
            protected.update(k for k in before if before[k] == 'pass')
            ep['protected_pass'] = sorted(protected)
            after = observe(session, state, batch, target, tree, control_ids, value['patch'], budget=budget) if value['patch'] else before
            gained = {k for k in before if before[k] == 'fail' and after[k] == 'pass'}
            carried = supported_controls(reviewed, after, ep['observations']) if value['patch'] else {}
            regressed = any(after[k] != 'pass' and k not in carried for k in protected)
            if carried and 'fail' in after.values():
                regressed = True
            claim = sorted({ep['controls'][k]['reference'] for k in gained})
            demonstrated = digest([tree, claim, digest(value['patch'])])
            covered = {item for k, result in after.items() if result == 'pass' for item in ep['controls'][k]['covers']}
            missing = required.keys() - covered
            turn.update(status='completed', before=before, after=after)
            untested = strategy.keys() - discriminators.keys()
            undistinguished = set(discriminators.values()) - gained
            unchecked_boundaries = [key for key, probe in boundaries.items() if after.get(probe) != 'pass']
            if (gained and not missing and not regressed and not untested and not undistinguished
                    and not unchecked_boundaries and demonstrated not in ep.get('handoffs', [])):
                ep.setdefault('handoffs', []).append(demonstrated)
                turn['proposed_controls'] = [controls_key(p) for p in value['probes']]
                ep.update(phase='handoff', handoff_tree=tree, inconclusive=0, required_pass=[k for k in after if after[k] == 'pass'],
                          focus=value['focus'], proposal=turn['id'])
                if carried:
                    turn['repair_dispute'] = dict(comparisons=carried, diagnosis=dispute_on_tree(ep, tree)['diagnosis'],
                                                  reviewed_tree=tree)
                turn['outcome'] = 'Improved ' + ', '.join(ep['controls'][k]['name'] for k in sorted(gained))
                decision(batch, ep, 'handoff', turn['outcome'] + '. ' + value['focus'])
                session.save(state)
                return True
            refuted_blocker = any(not p['predicts_pass'] and before[controls_key(p)] == 'pass'
                                  for p in value['probes'])
            reassess = (report.get('assessment') == 'incomplete' or 'fail' in held.values() or refuted_blocker)
            checks_passed = not missing if required else all(v == 'pass' for v in before.values())
            # A different measurement can justify review of a disputed control, never a passing verdict.
            unresolved = {k for k in protected if before[k] != 'pass'}
            comparisons = measured_alternatives(before, unresolved, alternatives, ep['observations']) if not value['patch'] else {}
            if comparisons:
                turn['measured_alternatives'] = comparisons
            conflicting = any(result == 'fail' and (k in proposed or not required.keys().isdisjoint(ep['controls'][k]['covers']))
                              for k, result in before.items())
            gate_recovered = ep.get('control_investigation_tree') == tree and not unresolved and not conflicting
            dispute_ready = bool(comparisons) and comparisons.keys() == unresolved and not conflicting
            prior_assessment_refuted = report.get('assessment') and reassess and checks_passed and not regressed
            if (not value['patch'] and not missing and not reassessed(ep, tree)
                    and (dispute_ready or gate_recovered or prior_assessment_refuted)):
                ep.pop('investigate_tree', None)
                ep.update(phase='reverify', reverified_tree=tree)
                turn['independent_reassessment'] = True
                if comparisons:
                    turn['control_dispute'] = dict(comparisons=comparisons, diagnosis=value['hypothesis'])
                    turn['outcome'] = 'Independent review requested for inconclusive controls: ' + ', '.join(
                        ep['controls'][k]['name'] for k in sorted(unresolved))
                else:
                    turn['outcome'] = 'Focused controls passed. Repeat independent verification on this candidate.'
                decision(batch, ep, 'control_dispute' if comparisons else 'reverify', turn['outcome'])
                session.save(state)
                return True
            disproved = {p['reference'] + (' expected pass' if p['predicts_pass'] else ' expected fail')
                         for p in value['probes'] if before[controls_key(p)] == ('fail' if p['predicts_pass'] else 'pass')}
            novel = disproved.difference(ep['refuted'])
            if gained and (missing or untested) and not regressed:
                previous = set(ep.get('partial_coverage', [])) if ep.get('partial_intent') == turn['intent'] else set()
                improvements = {key for key, probe in discriminators.items() if probe in gained}
                prior_improvements = {key for t in ep['turns'][:-1] if t.get('intent') == turn.get('intent')
                                      for key in t.get('verified_discriminators', [])}
                turn['verified_discriminators'] = sorted(improvements)
                ep.update(partial_coverage=sorted(previous | covered), partial_proposal=turn['id'], partial_intent=turn['intent'])
                outstanding = [required[k] for k in sorted(missing)] + sorted(untested)
                message = 'Replay still needs passing evidence for ' + ', '.join(outstanding)
                progressed = covered - previous or improvements - prior_improvements
                ep['inconclusive'] = 0 if progressed else ep['inconclusive'] + 1
            elif gained and unchecked_boundaries:
                ep['inconclusive'] += 1
                message = 'The nearby case and valid input must pass for ' + ', '.join(unchecked_boundaries)
            elif gained and undistinguished:
                ep['inconclusive'] += 1
                message = 'The distinguishing probe must fail on the rejected repair and pass on the proposed approach.'
            elif novel and not regressed and not value['patch']:
                ep['refuted'].extend(sorted(novel))
                ep['inconclusive'] = 0
                message = 'Prediction disproved: ' + ', '.join(sorted(novel))
            elif unresolved and all(before[k] == 'inconclusive' for k in unresolved) and not value['patch'] and not conflicting:
                previously_measured = {k for t in ep['turns'][:-1] if t['tree'] == tree for k in t.get('measured_alternatives', {})}
                ep['inconclusive'] = 0 if comparisons.keys() - previously_measured else ep['inconclusive'] + 1
                message = 'Independent reassessment needs a passing alternative for each inconclusive protected control.'
                if unmeasured := unresolved - comparisons.keys():
                    message += ' Still unpaired: ' + ', '.join(sorted(unmeasured)) + '. Include earlier pairs by control ID.'
                if missing:
                    message += ' Missing passing coverage: ' + ', '.join(sorted(missing)) + '.'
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
            if exc.code == 'invalid_experiment' and not turn.get('proposal_hash'):
                message = str(exc)
                turn.update(status='invalid_proposal', outcome=message)
                ep['last_observation'] = message
                decision(batch, ep, 'invalid_proposal', message)
                if ep.get('invalid_proposal_intent') == turn['intent']:
                    return stop(session, state, batch, target, 'Recovery paused after two invalid proposals. '
                                'Neither reached controller replay. ' + message, reason='invalid_proposal')
                ep['invalid_proposal_intent'] = turn['intent']
                session.save(state)
                continue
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
    seal = directory(session, batch, target) / turn.get('replays', turn['id']) / 'proposal.json'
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
    if comparison := turn.get('candidate_comparison'):
        data['candidate_comparison'] = {tree: [{'probe': ep['controls'][k]['name'], 'status': status}
                                               for k, status in results.items()]
                                        for tree, results in comparison.items()}
    focus = ep['focus']
    if turn.get('repair_dispute'):
        focus += ('\nIndependent review verified the disputed requirement on the starting candidate. '
                  'Preserve the behavior and test coverage. The controller will recheck both measurements.')
    data['repair_focus'] = focus + '\nExperimentally supported patch:\n' + proposal['patch']
    if strategy := proposal.get('strategy_change'):
        data['strategy_change'] = strategy
    data['supervision_probes'] = [ep['controls'][k] for k in ep['required_pass']]
    ep['phase'] = 'gate'
    batch.pop('recovery_planning', None)


def gate(session, state, batch, target):
    """Allow an independent review only after the actual fix preserves the demonstrated improvement."""
    ep = target.get('supervision')
    if not ep or ep['phase'] != 'gate':
        return True
    tree = batch['checkpoint']['tree']
    turn = next((t for t in reversed(ep['turns']) if t['id'] == ep.get('proposal')), {})
    dispute = turn.get('repair_dispute', {})
    comparisons = dispute.get('comparisons', {})
    controls = list(dict.fromkeys([*ep['required_pass'], *comparisons]))
    try:
        budget = owner_experiments.Budget(remaining(state['settings'], batch), TURN_SECONDS)
        results = observe(session, state, batch, target, tree, controls, budget=budget)
    except ApiError as exc:
        if exc.code not in ('recovery_timeout', 'recovery_budget', 'output_limit'):
            raise
        return stop(session, state, batch, target, str(exc), reason=exc.code)
    carried = supported_controls(comparisons, results, ep['observations'])
    missing = [k for k in controls if results[k] != 'pass' and k not in carried]
    if missing:
        names = ', '.join(ep['controls'][k]['name'] for k in missing)
        if (all(results[k] == 'inconclusive' and not ep['observations'][k].get('unavailable_project') for k in missing)
                and ep.get('control_investigation_tree') != tree):
            ep['control_investigation_tree'] = tree
            ep['inconclusive'] = 0
            decision(batch, ep, 'gate_inconclusive', 'Investigate why these controls could not measure the fixer candidate: ' + names)
        else:
            ep['inconclusive'] += 1
            decision(batch, ep, 'gate_failed', 'Fixer candidate failed the demonstrated controls: ' + names)
        ep['last_observation'] = ep['message']
        if ep['inconclusive'] >= 2:
            return stop(session, state, batch, target, ep['message'])
        ep['phase'] = 'investigating'
        session.save(state)
        return False
    ep.update(protected_pass=controls, inconclusive=0, phase='reviewing', checked_fixer_tree=tree)
    if carried:
        ep['reverified_tree'] = tree
        turn['gate_dispute'] = dict(dispute, comparisons=carried, tree=tree)
        decision(batch, ep, 'control_dispute', 'Fixer candidate passed the alternatives. Verify the disputed requirements on this tree.')
    else:
        decision(batch, ep, 'independent_check', 'Fixer candidate passed the demonstrated controls. Running independent verification.')
    session.save(state)
    return True


def investigable_stops(batch, settings):
    if (owner_scope.pending(batch) or not batch.get('recovery_stop') or batch.get('discussion_stale') or batch.get('integrity_failure')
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
        reason = ep.pop('paused_for', None)
        if reason == 'no_progress':
            if legacy_citation_stop(batch, target):
                ep['citation_retry_turn'] = ep['turns'][-1]['id']
            else:
                ep['control_investigation_tree'] = batch['checkpoint']['tree']
            ep['inconclusive'] = 0
        was_budget = reason == 'recovery_budget'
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
