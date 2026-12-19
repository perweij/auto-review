"""Dependency-aware owner batches with explicit, recoverable task transitions."""
import copy
from datetime import datetime
import re
import uuid

from . import owner_depth, owner_recovery, owner_release, owner_scope
from .forge_context import owner_change

from . import usage, owner_reports, session_trace
from .common import ApiError, digest, now
from .events import emit
from .operations import operation
from . import owner_format, acceptance, owner_git as workspace, owner_providers as models, owner_commit_plan, owner_auto_commit, owner_contracts, review_history
from .owner_state import (refresh, superseded_batches, active_feedback_keys, issue_settings, can_retry_final_recovery,
                          update_recovery_settings, settings_differ, settings_change)


def validate_plan(value, items, *, recovery=None):
    retained = {}
    if recovery:
        decision = value.get('decision') if isinstance(value, dict) else None
        if (decision not in ('repair', 'clarify', 'repeated_failure')
                or not isinstance(value.get('basis'), str) or not value['basis'].strip()):
            raise ApiError('invalid_plan', 'Recovery needs a decision and its supporting evidence.')
        if decision != 'repair' and value.get('tasks') == []:
            return []
        if decision == 'repair':
            retained = {c['id']: c for c in recovery['verification_cases']}
            owner_contracts.check_recovery_compatibility(value, retained)

    tasks = value.get("tasks") if isinstance(value, dict) else None
    keys = [i["key"] for i in items]
    if not isinstance(tasks, list) or not tasks:
        raise ApiError("invalid_plan", "Planner returned no tasks.")
    issue_keys = {i["key"] for i in items if i.get("kind") == "issue_plan"}
    definitions = retained.copy()
    found, covered = {}, []
    for task in tasks:
        if (not isinstance(task, dict) or not isinstance(task.get("id"), str)
                or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", task["id"]) or task["id"] in found
                or not isinstance(task.get("items"), list) or not task["items"]
                or any(not isinstance(k, str) for k in task["items"])
                or len(set(task["items"])) != len(task["items"])
                or not isinstance(task.get("depends_on"), list)
                or any(not isinstance(k, str) for k in task["depends_on"])
                or len(set(task["depends_on"])) != len(task["depends_on"])
                or not isinstance(task.get("rationale"), str) or not task["rationale"].strip()
                or not isinstance(task.get("expected"), list)
                or any(not isinstance(e, dict) or not isinstance(e.get("item"), str)
                       or not isinstance(e.get("outcome"), str) or not e["outcome"].strip() for e in task["expected"])):
            raise ApiError("invalid_plan", "Invalid or duplicate task in owner plan.")
        if sorted(e["item"] for e in task["expected"]) != sorted(task["items"]):
            raise ApiError("invalid_plan", "Each task requires an expected outcome for every original item exactly once.")
        field = 'additional_verification_cases' if 'additional_verification_cases' in task else 'verification_cases'
        if field == 'additional_verification_cases' and (not recovery or 'verification_cases' in task):
            raise ApiError('invalid_plan', 'Use additional_verification_cases only for a recovery proposal.')
        if field in task:
            for case in owner_contracts.cases(task[field], code='invalid_plan'):
                if not recovery:
                    continue
                cid = case['id']
                if cid in definitions and definitions[cid] != case:
                    raise ApiError('invalid_plan', 'Recovery plan gives conflicting definitions for ' + cid,
                                   contract_conflict=True)
                # Legacy combined plans carried unqualified sibling checks in
                # verification_cases. They never enter the combined contract.
                frozen = 'progress_review' in recovery or (recovery.get('combined') and field == 'additional_verification_cases')
                if frozen and cid not in retained:
                    raise ApiError('invalid_plan', 'This repair must use the retained verification cases.',
                                   contract_conflict=True)
                definitions[cid] = case
        found[task["id"]] = copy.deepcopy(task)
        covered.extend(task["items"])
    if set(covered) != set(keys) or any(covered.count(k) != 1 for k in keys if k not in issue_keys):
        raise ApiError("invalid_plan", "Plan must cover every selected item; ordinary feedback must occur exactly once.")
    unknown = [f"{task['id']} -> {dep}" for task in tasks for dep in task["depends_on"] if dep not in found]
    if unknown:
        raise ApiError("invalid_plan", "Unknown task prerequisites: " + "; ".join(unknown)
                       + ". depends_on must use task IDs from this plan: " + ", ".join(found) + ".")
    ordered, done = [], set()
    while len(done) < len(found):
        ready = [t for t in found.values() if t["id"] not in done and set(t["depends_on"]) <= done]
        if not ready:
            raise ApiError("invalid_plan", "Task dependencies contain a cycle.")
        task = min(ready, key=lambda t: min(keys.index(k) for k in t["items"]))
        task.update(status="queued", repairs=0)
        ordered.append(task)
        done.add(task["id"])
    # Repeated issue outcomes are ordered implementation steps, not independent
    # claims that the whole issue is fixed. Require an explicit dependency chain.
    previous = {}
    for task in ordered:
        for key in set(task['items']) & issue_keys:
            if key in previous and previous[key] not in task['depends_on']:
                raise ApiError('invalid_plan', 'Successive steps for an issue must depend on its previous task ID.')
            previous[key] = task['id']
    return ordered


def validate_result(value, keys):
    # Review models classify the assessment, not whether the implementation is
    # finished. Keep the derived legacy field for saved-state/API consumers.
    # Old reports remain readable; never guess their intent from prose.
    if isinstance(value, dict) and 'assessment' in value:
        assessment = value['assessment']
        if assessment not in ('passed', 'changes_requested', 'incomplete'):
            raise ApiError('invalid_result', 'Unknown owner review assessment.')
        complete = assessment != 'incomplete'
        if 'complete' in value and (type(value['complete']) is not bool or value['complete'] != complete):
            raise ApiError('invalid_result', 'Owner review assessment contradicts its completion field.')
        value = {**value, 'complete': complete}
    if (not isinstance(value, dict) or not isinstance(value.get("summary"), str)
            or type(value.get("complete")) is not bool
            or any(not isinstance(value.get(k), list) or any(not isinstance(x, str) for x in value[k]) for k in ("checks", "blocking"))
            or not isinstance(value.get("outcomes"), list)):
        raise ApiError("invalid_result", "Incomplete owner verification result.")
    outcomes = value["outcomes"]
    if any(not isinstance(o, dict) or not isinstance(o.get("item"), str)
           or o.get("status") not in ("fixed", "already_addressed", "clarify", "no_change")
           or not isinstance(o.get("evidence"), str) or not o["evidence"].strip() for o in outcomes):
        raise ApiError("invalid_result", "Every feedback outcome requires a status and evidence.")
    if value.get('maintainer_question') is not None and (
            'assessment' in value or value['complete'] or not has_clarification(value)
            or not isinstance(value['maintainer_question'], str) or not value['maintainer_question'].strip()):
        raise ApiError('invalid_result', 'A maintainer question requires an incomplete fix and a clarify outcome.')
    if sorted(o["item"] for o in outcomes) != sorted(keys):
        reported = [o["item"] for o in outcomes]
        raise ApiError("invalid_result", f"Expected one outcome for each of {keys}; received {reported}.",
                       outcome_coverage=True)
    if value.get('assessment') == 'passed' and (value['blocking'] or any(o['status'] == 'clarify' for o in outcomes)):
        raise ApiError('invalid_result', 'A passed owner review cannot contain blockers or unanswered questions.')
    if value.get('assessment') == 'changes_requested' and (not value['blocking'] or any(o['status'] == 'clarify' for o in outcomes)):
        raise ApiError('invalid_result', 'Changes requested requires concrete defects, not unanswered questions.')
    return value


def successful(value):
    return value["complete"] and not value["blocking"] and all(o["status"] != "clarify" for o in value["outcomes"])


def repairable(value):
    return value['complete'] and value['blocking'] and all(o['status'] != 'clarify' for o in value['outcomes'])


MAX_TASK_REPAIRS = 2
# Alternative plans after the repair allowance. Reviewers describe each new
# blocker in fresh prose, so the signature check alone never ends a loop that
# keeps finding new states of the same behavior. After the budget the target
# converges on its verification cases instead of pausing (see converge()).
# Adopt, replan, or skip resets it.
MAX_RECOVERY_PLANS = 3
# Direct repairs before further work requires a fresh progress assessment.
MAX_CONVERGING_REPAIRS = 3
CONVERGENCE = ('The alternative-plan budget is used. Repair the failing required verification cases and '
               'defects backed by original requirements or regressions of supported behavior. Propose no new cases. Record other '
               'findings as observations.')
# validate_plan rejects a combined recovery plan that omits a selected item; say so upfront.
COMBINED_COVERAGE = (' This replans the combined repair: list every selected item in exactly one task. '
                     'Group items with no remaining defect into one task that verifies them.')


def repair_evidence(review, tree):
    """Comparable independent review evidence at the candidate before a repair."""
    return {
        'tree': tree,
        'blockers': len(set(review['blocking'])),
        'addressed': sorted(o['item'] for o in review['outcomes']
                            if o['status'] in ('fixed', 'already_addressed')),
        'unverified_cases': sorted(r['id'] for r in review.get('case_results', [])
                                   if r['status'] in ('failed', 'unavailable')),
    }


def legacy_repair_evidence(batch, task, review, tree):
    """Recover the baseline only from a matching review/fix/review sequence."""
    attempts = batch.get('attempts', [])[-3:]
    if ([a.get('role') for a in attempts] != ['review', 'fix', 'review']
            or any(a.get('status') != 'complete' for a in attempts)):
        return None
    first, fix, last = attempts
    before = first.get('after', {}).get('tree')
    prior = first.get('result') or {}
    latest = last.get('result') or {}
    if (not before or before != first.get('before', {}).get('tree') or before != fix.get('before', {}).get('tree')
            or tree != fix.get('after', {}).get('tree') or tree != last.get('before', {}).get('tree')
            or tree != last.get('after', {}).get('tree')
            or not prior.get('blocking') or {o['item'] for o in prior.get('outcomes', [])} != set(task['items'])
            or any(latest.get(k) != review.get(k) for k in ('blocking', 'outcomes', 'case_results'))):
        return None
    return repair_evidence(prior, before)


def repair_stop_reason(batch, task, review, tree):
    if task['repairs'] == 0:
        return None
    if task['repairs'] >= MAX_TASK_REPAIRS:
        return f'Automatic task repair limit reached ({MAX_TASK_REPAIRS} repairs).'
    prior = task.get('repair_evidence') or legacy_repair_evidence(batch, task, review, tree)
    if verified_repair_progress(prior, review, tree):
        return None
    return 'The last repair showed no verified progress on the remaining defects.'


def verified_repair_progress(prior, review, tree):
    passing_cases = {r['id'] for r in review.get('case_results', [])
                     if r['status'] in ('tested', 'source_traced')}
    current = repair_evidence(review, tree)
    return bool(prior and tree != prior['tree'] and (
        current['blockers'] < prior['blockers']
        or set(current['addressed']) > set(prior['addressed'])
        or passing_cases.intersection(prior['unverified_cases'])))


def recover_completed_repair(batch, snapshot, last):
    """Resume independent review of a completed repair whose case contract can now be validated."""
    active = [t for t in batch['tasks'] if t['status'] in ('repairing', 'fixing')]
    if (batch.get('error') not in ('Case evidence must cover each required case exactly once.',
                                   'Supply at most eight focused verification cases per task.',
                                   'Inspect retained changes, then adopt and reverify; task skips must cover every interrupted task. A failed combined repair requires adoption.')
            or len(active) != 1 or active[0]['status'] != 'repairing' or last.get('role') != 'fix'
            or last.get('status') != 'complete' or last.get('after') != batch['checkpoint']
            or last.get('git_admin_before') != batch.get('git_admin')
            or snapshot['tree'] != batch['checkpoint']['tree'] or batch.get('combined_repair_pending')):
        return
    task = active[0]
    if last.get('before', {}).get('tree') != task.get('after', {}).get('tree'):
        return
    # A unique checkpoint ref also distinguishes a fresh attempt that happened
    # to produce the same tree. Match both ends to this task's reviewed repair.
    if not last['after'].get('ref') or not isinstance(last.get('result'), dict):
        return
    candidate = copy.deepcopy(task)
    try:
        report = validate_result(copy.deepcopy(last['result']), task['items'])
        if not successful(report):
            return
        history = task.get('recovery_attempts', [])
        if history and len(batch['attempts']) >= 2:
            recovery = history[-1]
            planner = batch['attempts'][-2]
            if (planner.get('role') == 'plan' and planner.get('status') == 'complete'
                    and recovery['tree'] == last['before']['tree'] and not recovery['pending']
                    and 'plan' in recovery and planner.get('result') == recovery['plan']):
                candidate['verification_cases'] = owner_contracts.recovery_cases(task, recovery['plan'])
        planned_additions = owner_contracts.task_cases(candidate) != owner_contracts.task_cases(task)
        owner_contracts.implementation(candidate, report, snapshot['tree'])
    except ApiError:
        return
    if not planned_additions and not (len(owner_contracts.task_cases(task)) <= owner_contracts.MAX_CASES
            < len(owner_contracts.task_cases(candidate))):
        return
    task.update(verification_cases=candidate['verification_cases'], case_contract_version=1,
                implementation=report, status='reviewing')
    emit('progress', message=f"Owner task {task['id']}: recovered completed repair; verifying all saved cases.")


COMBINED_CONTRACT_ERRORS = (
    'Case evidence must cover each required case exactly once.',
    'Integration repair must preserve completed task contracts.',
    'Integration repair must preserve the completed task contracts; explicitly replan new requirements.',
    'Combined repair must retain its verification contract.')


def recover_combined_repair(batch, snapshot, last):
    """Keep a completed combined repair whose only contract defect was proposing new cases.

    Combined repairs never extend the completed task contracts. Ignoring the
    proposals leaves the retained cases, which final review verifies anyway."""
    if (not batch.get('combined_repair_pending') or batch.get('error') not in COMBINED_CONTRACT_ERRORS
            or any(t['status'] not in ('complete', 'skipped') for t in batch['tasks'])
            or last.get('role') != 'fix' or last.get('status') != 'complete'
            or last.get('after') != batch['checkpoint'] or not last['after'].get('ref')
            or last.get('git_admin_before') != batch.get('git_admin')
            or snapshot['tree'] != batch['checkpoint']['tree']
            or last.get('before', {}).get('tree') != batch.get('review_tree')
            or not isinstance(last.get('result'), dict)):
        return
    keys = list(dict.fromkeys(k for t in batch['tasks'] if t['status'] == 'complete' for k in t['items']))
    required = owner_contracts.final_cases(batch)
    try:
        report = validate_result(copy.deepcopy(last['result']), keys)
        proposed = {c['id'] for c in report.get('verification_cases') or []}
        if not proposed or proposed & {c['id'] for c in required}:
            return  # Rewriting a retained case is a requirement change, not extra evidence.
        report['case_results'] = [r for r in report.get('case_results') or []
                                  if not (isinstance(r, dict) and r.get('id') in proposed)]
        report['verification_cases'] = []
        owner_contracts.bind(report, required, snapshot['tree'])
    except (ApiError, KeyError, TypeError):
        return
    if not successful(report):
        return
    batch.pop('combined_repair_pending', None)
    last['ignored_case_proposals'] = sorted(proposed)
    message = ('Recovered the completed combined repair. Its proposed verification cases (' + ', '.join(sorted(proposed))
               + ') were ignored; combined repairs keep the completed task contracts.')
    recorded = session_trace.decision('repair_recovered', sources=[batch.get('trace_candidate')],
                                      summary=message, key=last['after']['ref'])
    batch['trace_candidate'] = recorded or batch.get('trace_candidate')
    emit('progress', message=message)


def retry_unchanged_repair(batch, snapshot, identity, last):
    """Retry a combined repair call that failed without changing anything.

    A provider failure such as a usage limit can end the call before any edit.
    When the worktree, ignored files and Git admin all match the state before
    the call, nothing needs adoption. An unanswered supervisor hand-off goes
    back to the fixer, because the gate would measure the unchanged candidate."""
    before = last.get('before') or {}
    if (last.get('role') != 'fix' or last.get('status') not in ('failed', 'interrupted') or last.get('adopted_at')
            or not batch['tasks'] or any(t['status'] not in ('complete', 'skipped') for t in batch['tasks'])
            or not before.get('tree') or not before.get('ignored_digest')
            or snapshot['tree'] != before['tree'] or snapshot['tree'] != batch['checkpoint']['tree']
            or snapshot.get('ignored_digest') != before['ignored_digest']
            or not last.get('git_admin_before') or last['git_admin_before'] != identity):
        return False
    batch.pop('combined_repair_pending', None)
    last['unchanged_on_resume'] = now()
    ep = batch.get('supervision') or {}
    if ep.get('phase') in ('gate', 'handoff') and ep.get('handoff_tree') == snapshot['tree']:
        ep['phase'] = 'handoff'
        message = "The failed combined repair changed nothing; sending the supervisor's proposal to the fixer again."
    else:
        message = 'The failed combined repair changed nothing; continuing from the saved review.'
    recorded = session_trace.decision('repair_retried', sources=[batch.get('trace_candidate')],
                                      summary=message, key=before.get('ref') or before['tree'])
    batch['trace_candidate'] = recorded or batch.get('trace_candidate')
    emit('progress', message=message)
    return True


def has_clarification(report):
    return any(o['status'] == 'clarify' for o in report.get('outcomes', []))


def disputed_expectation(report):
    needs_decision = report.get('complete') is False or has_clarification(report)
    return needs_decision and any(r['status'] == 'failed' for r in report.get('case_results', []))


def review_scope(batch, target, data):
    if not automatic(batch):
        return
    if evidence := owner_recovery.review_evidence(target, batch['checkpoint']['tree']):
        data['recovery_evidence'] = evidence
        if dispute := owner_recovery.review_dispute(target, batch['checkpoint']['tree']):
            data['control_dispute'] = dispute
    # Reuse the scheduled independent check. No extra model call to inspect cost.
    last = next((a for a in reversed(batch.get('attempts', [])) if a['role'] == 'fix' and a.get('status') == 'complete'
                 and a.get('after', {}).get('tree') == batch['checkpoint']['tree']), {})
    elapsed = 0
    if last.get('finished_at') and last.get('started_at'):
        elapsed = (datetime.fromisoformat(last['finished_at']) - datetime.fromisoformat(last['started_at'])).total_seconds()
    if target.get('repairs') or elapsed >= 300:
        data['scope_check'] = ('Before allocating another repair, identify the supported operating scenario, '
                               'quote its authority, and state the smallest check that decides it. '
                               'Move unsupported edge cases to observations. Reconcile mistaken generated cases.')
    if direct_repair_slot(batch, target):
        data['request_fix_location'] = True
    history = list(target.get('case_reconciliations', []))
    if target is batch:
        for task in data.get('completed_tasks', []):
            for change in task.get('case_reconciliations', []):
                history.append({**change, 'id': task['id'] + '/' + change['id']})
    if history:
        data['case_reconciliations'] = history


def reconcile_cases(batch, target, report, data):
    changes = owner_contracts.corrections(report, data)
    if not changes or any(o['status'] == 'clarify' for o in report['outcomes']):
        return False
    history = target.setdefault('case_reconciliations', [])
    for change in changes:
        if any(old['id'] == change['id'] for old in data.get('case_reconciliations', history)):
            target['recovery_stop'] = 'Conflicting corrections to the same case require a decision: ' + change['id']
            return False
    tree = batch['checkpoint']['tree']
    history.extend(dict(change, tree=tree, evidence=next(r['evidence'] for r in report['case_results']
                                                         if r['id'] == change['id'])) for change in changes)
    if target is not batch:
        replacements = {c['id']: c['after'] for c in changes}
        target['verification_cases'] = [replacements.get(c['id'], c) for c in data['verification_cases']]
        target.pop('fixer_session', None)
    if ep := target.pop('supervision', None):
        ep['phase'] = 'superseded'
        owner_recovery.decision(batch, ep, 'corrected_contract', 'Independent review corrected the retained cases.')
        target.setdefault('previous_supervision', []).append(ep)
    emit('progress', message='Corrected generated expectations from original requirements. Independently '
                             'rechecking the same candidate: ' + ', '.join(c['id'] for c in changes))
    return True


def fixer_question(target, report):
    if 'maintainer_question' in report:
        return report['maintainer_question']
    # Older supervised handoffs used clarify alone to stop before replay.
    if (target.get('supervision', {}).get('phase') == 'gate'
            and has_clarification(report) and not disputed_expectation(report)):
        return diagnosis(report)


def implementation_ready(session, state, batch, task):
    report = task["implementation"]
    # Explicit maintainer questions take precedence over technical recovery,
    # even when a retained case also failed.
    while automatic(batch) and not fixer_question(task, report):
        if task.get('supervision', {}).get('phase') == 'gate':
            # Replay the demonstrated controls even when the fixer could not verify its own change.
            return True
        if report['complete'] and not has_clarification(report):
            break
        data = context(session, state, batch, task['items'], task['before']['tree'], task['id'])
        data.update(task={k: task[k] for k in ('id', 'rationale', 'expected')},
                    verification_cases=owner_contracts.task_cases(task), implementation_report=report)
        if disputed_expectation(report):
            # An independent checker decides whether the implementation or the generated case is wrong.
            return True
        if not recovery_plan(session, state, batch, task, data, report, implementation=True):
            break
        task['status'] = 'repairing'
        session.save(state)
        report = validate_result(dispatch_repair(session, state, batch, task, data), task['items'])
        owner_contracts.implementation(task, report, batch['checkpoint']['tree'])
        task['implementation'] = report
    if question := fixer_question(task, report):
        return owner_scope.pause(batch, task, question, implementation=True)
    if not report["complete"] or has_clarification(report):
        task["status"] = "needs_attention"
        session.save(state)
        return False
    last = batch['attempts'][-1] if batch['attempts'] else {}
    if (last.get('fixer_task') == task['id'] and last.get('status') == 'complete'
            and last.get('session_id') and last['after']['tree'] == batch['checkpoint']['tree']):
        task['fixer_session'] = dict(id=last['session_id'], binding=last['session_binding'],
                                     tree=last['after']['tree'], pre_format_tree=last['pre_format_tree'],
                                     admin=last['git_admin_before'], cases=digest(owner_contracts.task_cases(task)))
    return True


def context(session, state, batch, keys, before, task_id=None):
    batch_diff = workspace.diff(session, batch["baseline"], batch["checkpoint"]["tree"])
    task_diff = workspace.diff(session, before, batch["checkpoint"]["tree"])
    completed = copy.deepcopy([t for t in batch['tasks'] if t['status'] == 'complete'])
    # Older saved tasks can contain an unbounded inventory of ignored files.
    for task in completed:
        task.pop('fixer_session', None)
        for name in ('supervision', 'previous_supervision'):
            task.pop(name, None)
        for field in ('before', 'after'):
            snapshot = task.get(field, {})
            if 'ignored' in snapshot:
                snapshot.setdefault('ignored_count', len(snapshot['ignored']))
                snapshot['ignored'] = snapshot['ignored'][:20]
    approved = next((i["source"] for i in state["feedback"] if i["kind"] == "issue_plan" and not i.get("missing")), None)
    return {**({"approved_issue_plan": approved} if approved and state.get("issue_workflow") else {}),
            **({'repair_scope': owner_scope.contract(batch, task_id)} if batch.get('execution_kind') != 'issue_harness' else {}),
            **({'prior_combined_review': batch['prior_combined_review']} if batch.get('prior_combined_review') else {}),
            "feedback": session.items(state, keys), "baseline": batch["baseline"],
            "batch_diff": batch_diff, **({'task_diff': task_diff} if task_diff != batch_diff else {}),
            "completed_tasks": completed, **owner_format.review_context(batch)}


def automatic(batch):
    return batch.get('auto_commit') and not batch.get('verify_only')


def diagnosis(report):
    questions = [o['evidence'] for o in report['outcomes'] if o['status'] == 'clarify']
    return ' · '.join(dict.fromkeys([*report['blocking'], *questions, report['summary']]))


def converging(target):
    return len(target.get('recovery_attempts', [])) >= MAX_RECOVERY_PLANS


def converge(target, review, data):
    """After the alternative-plan budget, only the established contract blocks.

    Keep defects backed by original authority or a regression comparison blocking.
    """
    rows = review.get('repair_basis') or []
    if (not converging(target) or not review['complete'] or not review['blocking']
            or any(o['status'] == 'clarify' for o in review['outcomes'])
            or any(r['status'] not in ('tested', 'source_traced') for r in review.get('case_results', []))
            or any(row.get('kind') in ('regression', 'requirement') for row in rows)):
        return review
    refs = owner_scope.sources(data)
    if any(owner_scope.cited(row['reference'], row.get('source'), refs) for row in rows):
        return review
    deferred = list(review['blocking'])
    emit('progress', message='Required verification passed after the alternative-plan budget; '
                             'recording remaining findings as observations: ' + ' · '.join(deferred))
    return {**review, 'assessment': 'passed', 'blocking': [], 'repair_basis': [],
            'observations': list(dict.fromkeys([*review.get('observations', []), *deferred])),
            'deferred_after_plan_budget': deferred}


def progress_evidence(report):
    return dict(
        probes=[dict(reference=row['reference'], reproducer=row['reproducer'])
                for row in report.get('repair_basis', []) if row.get('reproducer')],
        diagnoses=[dict(reference=row['reference'], scenario=row['scenario'], impact=row['impact'])
                   for row in report.get('repair_basis', []) if row['impact'] != row['blocker']],
        checks=report.get('checks', []),
        failed_checks=[[r['id'], r['evidence']] for r in report.get('case_results', []) if r['status'] == 'failed'],
        passed_cases=sorted(r['id'] for r in report.get('case_results', []) if r['status'] in ('tested', 'source_traced')),
        addressed=sorted(o['item'] for o in report['outcomes'] if o['status'] in ('fixed', 'already_addressed')),
        blocker_count=len(set(report['blocking'])),
    )


def progress_to_assess(report, previous):
    """Filter exact repeats before asking the planner to judge substantive novelty."""
    current = progress_evidence(report)
    for field in ('probes', 'diagnoses', 'checks', 'failed_checks'):
        if any(all(item not in old[field] for old in previous) for item in current[field]):
            return True
    if previous and current['blocker_count'] < min(old['blocker_count'] for old in previous):
        return True
    for field in ('passed_cases', 'addressed'):
        gained = set(current[field])
        if any(gained > set(old[field]) for old in previous) and all(gained - set(old[field]) for old in previous):
            return True
    return False


def converging_repair(target, data, report, signature):
    count = target.get('converging_repairs', 0)
    target.setdefault('converging_evidence', []).append(progress_evidence(report))
    target.update(converging_repairs=count + 1, converging_signature=signature)
    data['convergence'] = CONVERGENCE
    emit('progress', message=f'Converging on the verification cases (repair {count + 1} of {MAX_CONVERGING_REPAIRS}): '
                             + diagnosis(report))
    return True


def reset_recovery(target):
    if old := target.pop('supervision', None):
        target.setdefault('previous_supervision', []).append(old)
    target.pop('fixer_session', None)
    target.pop('recovery_stop', None)
    target.pop('converging_repairs', None)
    target.pop('converging_signature', None)
    target.pop('converging_evidence', None)
    target.pop('verification_blocked', None)
    target.pop('verification_retry_tree', None)
    attempts = target.pop('recovery_attempts', None)
    if attempts:
        target.setdefault('previous_recoveries', []).append(attempts)


def blocker_ids(report):
    """Fingerprint both the reported symptoms and the checks used to establish them."""
    ids = {digest(b.split()) for b in report['blocking']}
    for row in report.get('repair_basis', []):
        if row.get('reproducer'):
            ids.add(digest(row['reproducer'].split()))
    return ids


def direct_repair_slot(batch, task):
    return (task is not batch and automatic(batch) and task.get('repairs') == MAX_TASK_REPAIRS
            and not any(task.get(k) for k in ('previous_recoveries', 'recovery_attempts', 'prior_probes'))
            and not batch.get('recovery_planning') and 'seen_blockers' in task.get('repair_evidence', {}))


def direct_review_repair(session, batch, task, data, report):
    if not direct_repair_slot(batch, task):
        return False
    tree = batch['checkpoint']['tree']
    prior = task['repair_evidence']
    if (report.get('assessment') != 'changes_requested' or not repairable(report) or report.get('case_corrections')
            or 'case_contract' not in report or not owner_contracts.matches(report, data['verification_cases'], tree)
            or any(r['status'] == 'unavailable' for r in report['case_results'])
            or not verified_repair_progress(prior, report, tree)):
        return False
    if (blocker_ids(report).intersection(prior['seen_blockers'])
            or any(r['status'] == 'failed' and r['id'] in prior['unverified_cases'] for r in report['case_results'])):
        return False
    return owner_scope.located_repair(session, tree, report.get('repair_basis'), report['blocking'], data)


def recovery_plan(session, state, batch, target, data, report, *, independent=False, implementation=False):
    """Persist alternate approaches against the original contract across resume."""
    cases = sorted((r['id'], r['status']) for r in report.get('case_results', []))
    questions = [o for o in report['outcomes'] if o['status'] == 'clarify']
    failures = sorted(set(report['blocking']))
    signature = digest([sorted((o['item'], o['status']) for o in report['outcomes']), cases, failures,
                        sorted(o['evidence'] for o in questions)])
    history = target.setdefault('recovery_attempts', [])
    prior = next((entry for entry in reversed(history) if entry['signature'] == signature), None)
    if prior and prior.get('pending') and prior['tree'] == batch['checkpoint']['tree']:
        data['recovery_plan'] = prior.get('plan')
        if prior.get('review_directed'):
            data['review_directed'] = True
        return True
    if owner_recovery.eligible(batch, report, implementation=implementation) or target.get('supervision'):
        check_fresh(session, state, batch)
        if not (independent and not target.get('supervision') and direct_review_repair(session, batch, target, data, report)):
            return owner_recovery.supervise(session, state, batch, target, data, report)
    count = target.get('converging_repairs', 0)
    stop = None
    if prior and not prior.get('review_directed'):
        approach = ' / '.join(t['rationale'] for t in prior['plan']['tasks'])
        reason = 'Human decision required' if questions else 'Repair loop after alternative plan'
        stop = f'{reason}: {diagnosis(report)}. Attempted: {approach}'
    elif converging(target):
        if questions:
            stop = 'Human decision required: ' + diagnosis(report)
        elif count >= MAX_CONVERGING_REPAIRS or target.get('converging_signature') == signature:
            reason = ('the same failure repeated' if target.get('converging_signature') == signature
                      else f'{count} converging repairs')
            stop = f'Required verification still failing after {reason}: {diagnosis(report)}'
        else:
            return converging_repair(target, data, report, signature)
    if stop:
        previous = [progress_evidence(entry['evidence']) for entry in history]
        previous.extend(target.get('converging_evidence', []))
        if questions or not repairable(report) or not progress_to_assess(report, previous):
            target['recovery_stop'] = stop
            return False
    check_fresh(session, state, batch)
    if independent and direct_review_repair(session, batch, target, data, report):
        history.append(dict(signature=signature, evidence={k: v for k, v in report.items() if k != 'observations'},
                            tree=batch['checkpoint']['tree'], review_directed=True, pending=True))
        batch['recovery_planning'] = target['id']
        data['review_directed'] = True
        emit('progress', message='Sending independently located blockers directly to the fixer: ' + diagnosis(report))
        return True
    action = 'Assessing new verification evidence' if stop else 'Automatically replanning'
    emit('progress', message=f'{action}: {diagnosis(report)}')
    earlier = [entry for group in target.get('previous_recoveries', []) for entry in group]
    recovery = dict(combined=target is batch, findings={k: v for k, v in report.items() if k != 'observations'},
                    verification_cases=data['verification_cases'], previous_approaches=history, earlier_replanned_approaches=earlier,
                    plan_budget=dict(this_plan=len(history) + 1, limit=MAX_RECOVERY_PLANS),
                    instruction='Choose a different approach within the original contract. If the blockers report '
                                'new states of a behavior already covered, trace the supported scenario to its original '
                                'authority and target the smallest decisive check. Avoid hypothetical variants. '
                                'Prefer a simpler behavior that covers the supported scenarios. For repair, explain '
                                'the approach and cite the source that answers any clarification. Consider simplifying '
                                'a previous repair that introduced a new obligation. Choose clarify '
                                'if a human decision is needed. Choose repeated_failure only if earlier attempts '
                                'show the same failing behavior without a lasting gain. Cite those attempts.'
                                + (COMBINED_COVERAGE if target is batch else ''))
    if stop:
        recovery.pop('plan_budget')
        recovery['progress_review'] = dict(stopping_reason=stop, earlier_evidence=previous)
        recovery['instruction'] = (
            'Decide whether independent verification establishes real progress since the previous repairs. '
            'Compare the current reproducer and case results with earlier evidence and attempted approaches. '
            'Choose repair only for a newly isolated cause with actionable evidence, or a verified gain that '
            'makes a specific remaining repair promising. In basis cite the prior result, the new observation, '
            'and the focused check that will distinguish success. Rewording, equivalent probes and cycling '
            'between failures are repeated_failure. Keep the repair within the retained contract. '
            'Choose clarify for a product decision.' + (COMBINED_COVERAGE if target is batch else ''))
    batch['recovery_planning'] = target.get('id')
    session.save(state)
    try:
        plan, _ = plan_tasks(session, state, batch, [i['key'] for i in data['feedback']], recovery)
    except ApiError as exc:
        if not exc.details.get('contract_conflict'):
            raise
        target['recovery_stop'] = f'Recovery plan conflicts with the retained contract. {exc}'
        return False
    decision = plan['decision']
    basis = plan['basis']
    if decision == 'clarify':
        question = 'Human decision required: ' + diagnosis(report) + ' · ' + basis
        return owner_scope.pause(batch, target, question, implementation=implementation)
    if decision == 'repeated_failure':
        target['recovery_stop'] = 'Repair loop: ' + diagnosis(report) + ' · ' + basis
        return False
    entry = dict(signature=signature, plan=plan, evidence=report, tree=batch['checkpoint']['tree'], pending=True)
    if stop:
        entry['overridden_stop'] = stop
        emit('progress', message='Continuing automatic repair on new verification evidence: ' + basis)
    history.append(entry)
    data['recovery_plan'] = plan
    session.save(state)
    return True


def prior_probes(tasks, keys):
    """Carry failed-check evidence across an explicit replan of the affected items."""
    probes = []
    for task in tasks:
        if task['status'] in ('complete', 'skipped') or not set(keys).intersection(task['items']):
            continue
        candidate = task.get('held_checkpoint') or task.get('after') or {}
        evidence = (task.get('review') or {}).get('repair_basis') or []
        entries = [dict(task=task['id'], tree=candidate.get('tree'), evidence=row) for row in evidence]
        for entry in entries or task.get('prior_probes', []):
            row = entry['evidence']
            if row.get('kind') == 'feedback' and row['reference'] not in keys:
                continue
            if entry not in probes:
                probes.append(entry)
    return probes


def dispatch_repair(session, state, batch, target, data):
    if target.get('prior_probes'):
        data['prior_probes'] = target['prior_probes']
    if target.get('supervision', {}).get('phase') == 'handoff':
        check_fresh(session, state, batch)
        owner_recovery.handoff(session, batch, target, data)
        session.save(state)
    elif data.pop('review_directed', False):
        data.pop('recovery_plan', None)
        data['repair_focus'] = ('Use the independent review_findings, direct_fix_path and reproducer for each blocker. '
                                'Repair the supported failure and recheck all retained cases.')
        target['recovery_attempts'][-1]['pending'] = False
        batch.pop('recovery_planning', None)
        session.save(state)
    elif data.get('recovery_plan'):
        if target is not batch:
            target.pop('fixer_session', None)
            required = owner_contracts.recovery_cases(target, data['recovery_plan'])
            target['verification_cases'] = required
            data['verification_cases'] = required
        batch.pop('recovery_planning', None)
        attempt = target['recovery_attempts'][-1]
        if attempt.get('overridden_stop'):
            data['repair_focus'] = (
                'Apply the approved targeted repair on this candidate. Replay the decisive probe in review_findings '
                'and its passing control when available. Preserve the retained verification cases.')
        attempt['pending'] = False
        session.save(state)
    return owner_reports.invoke(session, state, batch, 'fix', data)


def retry_verification(session, state, batch, target, report):
    tree = batch['checkpoint']['tree']
    if target.get('verification_retry_tree') == tree:
        target['verification_blocked'] = True
        target['recovery_stop'] = 'Verification still unavailable after retry: ' + diagnosis(report)
        return False
    check_fresh(session, state, batch)
    target['verification_retry_tree'] = tree
    if target is batch:
        batch.setdefault('review_reruns', {})['synthesis'] = uuid.uuid4().hex
    session.save(state)
    emit('progress', message='Retrying verification on the saved candidate: ' + diagnosis(report))
    return True


def begin_verification_recovery(session, state, batch, target, review):
    if not owner_recovery.eligible(batch, review):
        return False
    ep = owner_recovery.episode(session, state, batch, target, review)
    if owner_recovery.reassessed(ep, batch['checkpoint']['tree']) or ep['phase'] == 'stopped':
        return owner_recovery.stop(session, state, batch, target, target['recovery_stop'])
    target.pop('recovery_stop', None)
    ep['phase'] = 'investigating'
    session.save(state)
    return True


def supervised_review_ready(session, state, batch, target, data):
    """Resume a pending investigation or verify the actual fix before buying another review."""
    ep = target.get('supervision')
    if not ep or not automatic(batch):
        return True
    if ep['phase'] == 'stopped':
        return False
    if ep['phase'] == 'gate':
        if owner_recovery.gate(session, state, batch, target):
            return True
        if ep['phase'] == 'stopped':
            return False
    if ep['phase'] in ('reviewing', 'verified'):
        return True
    if ep['phase'] != 'reverify' and not owner_recovery.supervise(session, state, batch, target, data, ep['evidence']):
        return False
    if ep['phase'] == 'reverify':
        ep['phase'] = 'reviewing'
        batch.pop('recovery_planning', None)
        if target is batch:
            batch.setdefault('review_reruns', {})['synthesis'] = uuid.uuid4().hex
        session.save(state)
        return True
    batch['trace_candidate'] = session_trace.decision('repair_allocated', sources=[ep.get('trace')], key=ep['proposal'])
    target['repairs'] += 1
    if target is batch:
        batch['combined_repair_pending'] = True
    else:
        target['status'] = 'repairing'
    session.save(state)
    data['review_findings'] = ep['evidence']
    keys = [item['key'] for item in data['feedback']]
    report = validate_result(dispatch_repair(session, state, batch, target, data), keys)
    tree = batch['checkpoint']['tree']
    if target is batch:
        if report.get('verification_cases'):
            raise ApiError('invalid_result', 'Combined repair must retain its verification contract.')
        owner_contracts.bind(report, data['verification_cases'], tree)
        batch.pop('combined_repair_pending', None)
    else:
        owner_contracts.implementation(target, report, tree)
        target.update(implementation=report, status='reviewing')
    if question := fixer_question(target, report):
        return owner_scope.pause(batch, target, question, implementation=True)
    session.save(state)
    # Rebuild the caller's context after the source or implementation changed.
    return None


def task_review(session, state, batch, task, data):
    if task.get('prior_probes'):
        data = dict(data, prior_probes=task['prior_probes'])
    prior = (task.get('review') or {}).get('repair_basis')
    if prior:
        data = dict(data, previous_blockers=prior)
    for attempt in range(2):
        try:
            report = validate_result(owner_reports.invoke(session, state, batch, 'review', data), task['items'])
            owner_contracts.check_control_results(report, data.get('control_dispute'))
            return report
        except ApiError as exc:
            correctable = exc.details.get('repair_scope') or (automatic(batch) and exc.details.get('outcome_coverage'))
            if attempt or not correctable:
                raise
            check_fresh(session, state, batch)
            data['report_correction'] = str(exc)
            emit('progress', message=f"Retrying task {task['id']} verification: {exc}")


def run_task(session, state, batch, task):
    # execute() has already checked source, Git state and feedback, and applied current settings.
    # An unfinished assessment retries review. A completed rejection instead
    # supplies the existing findings to the bounded repair path below.
    saved_review = None
    if automatic(batch) and task.get('supervision') and task.get('before') and task['status'] != 'queued':
        task['status'] = 'reviewing'
    task.pop('repair_stop_reason', None)
    resuming_plan = automatic(batch) and batch.get('recovery_planning') == task['id']
    if ((task["status"] == 'needs_attention' or (resuming_plan and task['status'] == 'reviewing'))
            and task.get('review')
            and task.get("implementation", {}).get("complete") is True
            and task.get("after", {}).get("tree") == batch["checkpoint"]["tree"]
            and owner_contracts.matches(task["review"], owner_contracts.task_cases(task), batch["checkpoint"]["tree"])):
        task["status"] = "reviewing"
        prior = task['review']
        if prior['complete'] and prior['blocking'] and 'repair_basis' in prior:
            owner_scope.validate(prior['repair_basis'], prior['blocking'], owner_scope.contract(batch), task['items'])
            saved_review = prior
    if batch.get("verify_only") and task["status"] != "reviewing":
        task.update(before=batch["checkpoint"], status="reviewing", implementation={"summary": "Read-only verification requested"})
    if resuming_plan and task['status'] in ('fixing', 'repairing'):
        pending = next((e for e in task.get('recovery_attempts', []) if e.get('pending')), None)
        if pending and pending['evidence'].get('assessment') == 'changes_requested' and 'repair_basis' not in pending['evidence']:
            # Reclassify a pre-upgrade review before dispatching its old plan.
            reset_recovery(task)
            batch.pop('recovery_planning', None)
        elif pending:
            data = context(session, state, batch, task['items'], task['before']['tree'], task['id'])
            data.update(task={k: task[k] for k in ('id', 'rationale', 'expected')},
                        verification_cases=owner_contracts.task_cases(task), recovery_plan=pending.get('plan'),
                        review_directed=pending.get('review_directed', False),
                        review_findings=pending['evidence'], implementation_report=task['implementation'])
            task['implementation'] = validate_result(dispatch_repair(session, state, batch, task, data), task['items'])
            owner_contracts.implementation(task, task['implementation'], batch['checkpoint']['tree'])
        if not implementation_ready(session, state, batch, task):
            return False
        task['status'] = 'reviewing'
        session.save(state)
    if task["status"] != "reviewing":
        task["before"] = batch["checkpoint"]
        task["status"] = "fixing"
        session.save(state)
        data = context(session, state, batch, task["items"], task["before"]["tree"], task["id"])
        data["task"] = {k: task[k] for k in ("id", "rationale", "expected")}
        data["verification_cases"] = owner_contracts.task_cases(task)
        task["implementation"] = validate_result(dispatch_repair(session, state, batch, task, data), task["items"])
        owner_contracts.implementation(task, task["implementation"], batch["checkpoint"]["tree"])
        if not implementation_ready(session, state, batch, task):
            return False
        task["status"] = "reviewing"
        session.save(state)
    while True:
        data = context(session, state, batch, task["items"], task["before"]["tree"], task["id"])
        data["task"] = {k: task[k] for k in ("id", "rationale", "expected")}
        data["verification_cases"] = owner_contracts.task_cases(task)
        data["implementation_report"] = task["implementation"]
        if task.get("review", {}).get("complete") is False:
            data["previous_incomplete_review"] = task["review"]
        ready = supervised_review_ready(session, state, batch, task, data)
        if ready is None:
            saved_review = None
            continue
        if not ready:
            task['status'] = 'needs_attention'
            return False
        review_scope(batch, task, data)
        if data.get('control_dispute'):
            saved_review = None
        if saved_review is not None and data.get('scope_check'):
            try:
                owner_scope.validate(saved_review['repair_basis'], saved_review['blocking'], data['repair_scope'],
                                     task['items'], require_reproducer=True)
                owner_scope.check_repeat_scope(saved_review['repair_basis'], data)
            except ApiError:
                # An older rejection may predate source quotes and replayable checks.
                saved_review = None
        review = saved_review if saved_review is not None else task_review(session, state, batch, task, data)
        saved_review = None
        owner_contracts.bind(review, owner_contracts.task_cases(task), batch["checkpoint"]["tree"])
        if automatic(batch) and review.get('case_corrections') and not has_clarification(review):
            if reconcile_cases(batch, task, review, data):
                task.update(review=review, after=batch['checkpoint'], status='reviewing')
                session.save(state)
                continue
            if task.get('recovery_stop'):
                task.update(review=review, after=batch['checkpoint'], status='needs_attention')
                session.save(state)
                return False
        if automatic(batch) and not task.get('supervision'):
            review = converge(task, review, data)
        owner_scope.remember_observations(batch, review)
        task["review"] = review
        task["after"] = batch["checkpoint"]
        session.save(state)
        if successful(review):
            task.pop('verification_blocked', None)
            if task.get('supervision'):
                task['supervision']['phase'] = 'verified'
            task["status"] = "complete"
            session.save(state)
            return True
        can_repair = not batch.get('verify_only') and repairable(review)
        tree = batch['checkpoint']['tree']
        stop_reason = repair_stop_reason(batch, task, review, tree) if can_repair else None
        alternate = False
        if review.get('repair_basis') is not None and has_clarification(review):
            return owner_scope.pause(batch, task, diagnosis(review))
        if automatic(batch):
            clarify = any(o['status'] == 'clarify' for o in review['outcomes'])
            if clarify or stop_reason or (can_repair and task.get('supervision')):
                alternate = recovery_plan(session, state, batch, task, data, review, independent=True)
            elif not review['complete']:
                if retry_verification(session, state, batch, task, review):
                    continue
                if begin_verification_recovery(session, state, batch, task, review):
                    continue
        if alternate and task.get('supervision', {}).get('phase') == 'reverify':
            continue
        if alternate or (can_repair and not stop_reason and not task.get('supervision')):
            evidence = repair_evidence(review, tree)
            prior_seen = task.get('repair_evidence', {}).get('seen_blockers', [] if not task['repairs'] else None)
            rows = review.get('repair_basis') or []
            if (automatic(batch) and task['repairs'] < MAX_TASK_REPAIRS and prior_seen is not None
                    and len(rows) == len(review['blocking']) and all(row.get('reproducer') for row in rows)):
                evidence['seen_blockers'] = sorted(blocker_ids(review).union(prior_seen))
            task['repair_evidence'] = evidence
            emit('progress', message=f"Owner task {task['id']}: automatic repair {task['repairs'] + 1}.")
            task['trace_result'] = session_trace.decision('repair_allocated', sources=[task.get('trace_result'), task.get('supervision', {}).get('trace')], key=f"{batch['id']}:{task['id']}:{task['repairs']}")
            task["repairs"] += 1  # Persist before launching; crashes do not grant extra repairs.
            task["status"] = "repairing"
            session.save(state)
            data["review_findings"] = {k: v for k, v in review.items() if k != "observations"}
            data["verification_cases"] = owner_contracts.task_cases(task)
            task["implementation"] = validate_result(dispatch_repair(session, state, batch, task, data), task["items"])
            owner_contracts.implementation(task, task["implementation"], batch["checkpoint"]["tree"])
            if not implementation_ready(session, state, batch, task):
                return False
            task["status"] = "reviewing"
            session.save(state)
            continue
        if stop_reason and not automatic(batch):
            task['repair_stop_reason'] = stop_reason
            emit('progress', message=stop_reason + ' Inspect and adopt corrections, or replan unfinished work.')
        task["status"] = "needs_attention"
        session.save(state)
        return False


def final_review(session, state, batch):
    issue_keys = {i['key'] for i in state['feedback'] if i['kind'] == 'issue_plan'}
    if any(set(t['items']) & issue_keys and t['status'] != 'complete' for t in batch['tasks']):
        batch['status'] = 'paused'
        batch['error'] = 'Every approved issue step must complete before final verification; replan unfinished work.'
        return
    keys = list(dict.fromkeys(k for t in batch["tasks"] if t["status"] == "complete" for k in t["items"]))
    if not keys:
        batch["status"] = "paused"
        return
    while True:
        batch["status"] = "reviewing"
        session.save(state)
        batch["checkpoint"] = owner_format.gate(session, state, batch, batch["baseline"], batch["checkpoint"], final=True)
        data = context(session, state, batch, keys, batch["baseline"])
        data["verification_cases"] = owner_contracts.final_cases(batch)
        data['scope'] = 'Verify the combined patch.'
        ready = supervised_review_ready(session, state, batch, batch, data)
        if ready is None:
            continue
        if not ready:
            batch.update(status='paused', error=batch.get('recovery_stop'))
            return
        review_scope(batch, batch, data)
        ep = batch.get('supervision', {})
        if ep.get('scope_review_tree') == batch['checkpoint']['tree']:
            data['scope_reassessment'] = ep['scope_reassessment']
        last_fix = next((a for a in reversed(batch.get('attempts', [])) if a['role'] == 'fix'), {})
        if (last_fix.get('after', {}).get('tree') == batch['checkpoint']['tree']
                and last_fix.get('status') == 'complete' and isinstance(last_fix.get('result'), dict)
                and disputed_expectation(last_fix['result'])):
            report = last_fix['result']
            data['disputed_implementation'] = dict(summary=report['summary'], blocking=report.get('blocking', []),
                failed_cases=[r for r in report['case_results'] if r['status'] == 'failed'])
        data["scope"] = "Review the combined diff and all completed outcomes, including interactions between tasks. For approved issues, verify the entire approved plan and every acceptance criterion, not just individual step outcomes."
        if owner_depth.bounded(batch):
            data["scope"] = owner_depth.scope(batch.get('review_assignment'))
        if batch.get("review", {}).get("complete") is False:
            data["previous_incomplete_review"] = batch["review"]
        # Final verification runs the shared review engine; per-task checks above
        # stay a single lightweight call. A repair changes the tree, which is a new candidate.
        if batch.get('execution_trace_version') == 2:
            batch['trace_candidate'] = session_trace.decision('candidate_review',
                sources=[batch.get('trace_candidate'), *[t.get('trace_result') for t in batch['tasks'] if t['status'] == 'complete']],
                key=batch['checkpoint']['tree'])
        result, review = acceptance.review_owner(session, state, batch, keys, data)
        try:
            review = validate_result(review, keys)
            owner_contracts.bind(review, data["verification_cases"], batch["checkpoint"]["tree"])
            if automatic(batch) and review.get('case_corrections') and not has_clarification(review):
                batch.update(review=review, review_tree=batch['checkpoint']['tree'])
                if reconcile_cases(batch, batch, review, data):
                    session.save(state)
                    continue
                if batch.get('recovery_stop'):
                    batch.update(status='paused', error=batch['recovery_stop'])
                    return
        except ApiError as exc:
            session_trace.invalidate(session_trace.reference(result.artifact), exc)
            raise
        # A combined review has independent evidence. Exhausting a planning
        # budget cannot reclassify one of its blockers as optional.
        owner_scope.remember_observations(batch, review)
        batch["review"] = review
        batch['review_tree'] = batch['checkpoint']['tree']
        if question := review.get('release_question'):
            owner_release.pause(batch, question, review)
            session.save(state)
            return
        if successful(review):
            batch.pop('verification_blocked', None)
            batch.pop('combined_continuation', None)
            if batch.get('supervision'):
                batch['supervision']['phase'] = 'verified'
            batch.update(status="ready", final_tree=batch["checkpoint"]["tree"], completed_at=now(),
                         verified_items=keys, verified_fingerprints={i["key"]: i["fingerprint"] for i in session.items(state, keys)},
                         verified_base=owner_change(state)['target']['head'])
            for task in batch["tasks"]:
                if task.get("after") and task["after"]["tree"] != batch["final_tree"]:
                    task["verification_superseded"] = True
            owner_commit_plan.update(session, batch, batch["baseline"])
            return
        if 'repair_basis' in review and has_clarification(review):
            return owner_scope.pause(batch, batch, diagnosis(review))
        if batch.get('combined_continuation') != batch['checkpoint']['tree']:
            batch.pop('combined_continuation', None)
        continuation = bool(batch.get('combined_continuation'))
        repair = not batch.get("verify_only") and repairable(review) and (batch["repairs"] < 1 or continuation)
        if automatic(batch) and (not repair or owner_recovery.first_combined_regression(batch, review)):
            if repairable(review) or any(o['status'] == 'clarify' for o in review['outcomes']):
                repair = recovery_plan(session, state, batch, batch, data, review)
            elif not review['complete']:
                if retry_verification(session, state, batch, batch, review):
                    continue
                if begin_verification_recovery(session, state, batch, batch, review):
                    continue
            if batch.get('recovery_stop'):
                batch.pop('recovery_planning', None)
                batch['error'] = batch['recovery_stop']
        if repair and batch.get('supervision', {}).get('phase') == 'reverify':
            continue
        if repair:
            batch['trace_candidate'] = session_trace.decision('repair_allocated', sources=[session_trace.marked('acceptance_result'), batch.get('supervision', {}).get('trace')], key=f"{batch['id']}:combined:{batch['repairs']}")
            batch.pop('combined_continuation', None)
            if continuation:
                batch['continuation_used'] = True
            else:
                batch["repairs"] += 1
            batch['combined_repair_pending'] = True
            session.save(state)
            data["review_findings"] = {k: v for k, v in review.items() if k != "observations"}
            result = validate_result(dispatch_repair(session, state, batch, batch, data), keys)
            if result.get('verification_cases'):
                raise ApiError('invalid_result', 'Integration repair must preserve the completed task contracts; explicitly replan new requirements.')
            owner_contracts.bind(result, data["verification_cases"], batch["checkpoint"]["tree"])
            if batch.get('supervision', {}).get('phase') == 'gate' and not fixer_question(batch, result):
                batch.pop('combined_repair_pending', None)
                session.save(state)
                continue
            while (automatic(batch) and not fixer_question(batch, result) and not disputed_expectation(result)
                   and (not result['complete'] or has_clarification(result))):
                if not recovery_plan(session, state, batch, batch, data, result, implementation=True):
                    batch['error'] = batch['recovery_stop']
                    batch.pop('combined_repair_pending', None)
                    break
                data['implementation_report'] = result
                result = validate_result(dispatch_repair(session, state, batch, batch, data), keys)
                if result.get('verification_cases'):
                    raise ApiError('invalid_result', 'Integration repair must preserve completed task contracts.')
                owner_contracts.bind(result, data['verification_cases'], batch['checkpoint']['tree'])
            if question := fixer_question(batch, result):
                return owner_scope.pause(batch, batch, question, implementation=True)
            if automatic(batch) and disputed_expectation(result):
                batch.pop('combined_repair_pending', None)
                session.save(state)
                continue
            if not result["complete"] or has_clarification(result):
                batch["status"] = "paused"
                return
            batch.pop('combined_repair_pending', None)
            session.save(state)
            continue
        batch["status"] = "paused"
        return


def check_fresh(session, state, batch):
    refresh(session, state)
    from .owner_state import require_fixing
    require_fixing(session, state)
    if owner_change(state)['source']['head'] != batch["remote_head"]:
        raise ApiError("stale_source", "GitHub head changed during the batch; reconcile in Magit before continuing.")
    if batch.get("discussion_stale"):
        message = ("Selected feedback changed during execution; resume the issue to reassess it."
                   if batch.get('execution_kind') == 'issue_harness' else
                   "Selected feedback changed during the batch; inspect and replan unfinished work.")
        raise ApiError("stale_discussion", message)


def plan_tasks(session, state, batch, keys, recovery=None):
    items = session.items(state, keys)
    correction = None
    if recovery is None:
        rejected = next(reversed(batch.get("plan_rejections", [])), None)
        if rejected and not rejected.get('recovery') and not (isinstance(rejected['plan'], dict) and 'decision' in rejected['plan']):
            correction = {k: rejected[k] for k in ("plan", "error")}
        # Resume also explains a previous rejected plan, including pre-upgrade runs.
        for attempt in reversed(batch["attempts"]):
            if attempt.get("role") == "plan" and isinstance(attempt.get("result"), dict):
                if "decision" in attempt["result"]:
                    break  # A recovery proposal answered a different planning question.
                try:
                    validate_plan(attempt["result"], items)
                except ApiError as exc:
                    correction = {"plan": attempt["result"], "error": str(exc)}
                break
    fingerprints = {i["key"]: i["fingerprint"] for i in items}
    for number in range(3):
        # Re-fetch context before every call; a correction cannot bypass freshness.
        refresh(session, state)
        if owner_change(state)['source']['head'] != batch["remote_head"]:
            raise ApiError("stale_source", "GitHub head changed during planning; reconcile before continuing.")
        if any(i["fingerprint"] != fingerprints[i["key"]] for i in session.items(state, keys)):
            raise ApiError("stale_discussion", "Selected feedback changed during planning; inspect and replan.")
        target = next((t for t in batch['tasks'] if recovery and t['id'] == batch.get('recovery_planning')), {})
        data = context(session, state, batch, keys, target.get('before', {}).get('tree', batch['baseline']), target.get('id'))
        # An explicit replan must retain known failures, not just the resulting
        # diff. Omit checkpoint inventories and local attempt paths.
        data['unfinished_tasks'] = [
            {field: copy.deepcopy(task[field]) for field in
             ('id', 'rationale', 'expected', 'status', 'verification_cases', 'implementation', 'review', 'prior_probes')
             if field in task}
            for task in batch.get('tasks', [])
            if task['status'] not in ('complete', 'skipped') and set(task['items']) & set(keys)]
        if recovery:
            data['automatic_recovery'] = recovery
            if target:
                data['task'] = {k: target[k] for k in ('id', 'rationale', 'expected')}
        if correction:
            data["plan_correction"] = correction
        try:
            plan = owner_reports.invoke(session, state, batch, "plan", data)
            tasks = validate_plan(plan, items, recovery=recovery)
            if (recovery and plan['decision'] == 'repeated_failure'
                    and not any('plan' in entry for entry in recovery['previous_approaches'])):
                raise ApiError('invalid_plan', 'Try an alternative plan before declaring a repeated failure.')
            return plan, tasks
        except ApiError as exc:
            if exc.code != "invalid_plan":
                raise
            repeated_conflict = exc.details.get('contract_conflict') and correction and correction['error'] == str(exc)
            plan = getattr(exc, "rejected_plan", locals().get("plan", {}))
            correction = {"plan": plan, "error": str(exc)}
            if batch.get('execution_trace_version') == 2:
                session_trace.decision('format_correction', sources=[session_trace.marked('last_failed')], summary=str(exc), key=f"{batch['id']}:{len(batch.get('plan_rejections', []))}")
            batch.setdefault("plan_rejections", []).append({**copy.deepcopy(correction), "at": now(), "recovery": bool(recovery)})
            session.save(state)
            if repeated_conflict:
                raise
            if number == 2:
                raise ApiError("invalid_plan", "Planning stopped after 3 invalid plans. " + str(exc), **exc.details) from exc
            emit("progress", message=f"Plan rejected: {exc} Requesting correction {number + 1}/2.")


def finding_label(batch, keys):
    positions = [str(i) for i, key in enumerate(batch['items'], 1) if key in keys]
    noun = 'finding' if len(positions) == 1 else 'findings'
    return noun + ' ' + ', '.join(positions)


def hold_task(session, state, batch, task, remaining):
    """Keep the rejected candidate pinned; run independent work from accepted edits."""
    task.pop('fixer_session', None)
    if task.get('held_checkpoint'):
        return
    batch.pop('recovery_planning', None)
    unavailable = {t['id'] for t in batch['tasks'] if t.get('recovery_stop') or t['status'] == 'skipped'}
    for later in remaining:
        if unavailable.intersection(later['depends_on']):
            unavailable.add(later['id'])
    rejected = batch['checkpoint']
    if any(t['id'] not in unavailable and t['status'] != 'complete' for t in remaining):
        workspace.restore_checkpoint(session, state, batch, task['before'])
    task['held_checkpoint'] = rejected
    task['after'] = rejected
    session.save(state)
    basis = (task.get('review') or {}).get('repair_basis') or []
    keys = ({r['reference'] for r in basis} if basis and all(r['kind'] == 'feedback' for r in basis)
            else task['items'])
    emit('progress', message=f"Holding task {task['id']} ({finding_label(batch, keys)}): {task['recovery_stop']}")


def apply_settings(state, batch):
    """Use the session's current choices for unfinished work of a stopped batch.

    Completed attempts, reviews and traces keep their recorded choices. The caller
    saves the batch together with its next state change; an early return without
    model work leaves the transition to be applied by the next resume.
    """
    before, after = batch['settings'], copy.deepcopy(state['settings'])
    lines, fix_changed, final_changed = settings_change(before, after)
    batch.setdefault('settings_transitions', []).append({
        'id': uuid.uuid4().hex, 'at': now(), 'before': copy.deepcopy(before),
        'after': copy.deepcopy(after), 'checkpoint': copy.deepcopy(batch['checkpoint'])})
    batch['settings'] = after  # Replace, never edit in place: attempt records may share the old choices.
    if batch['status'] == 'ready':
        # Only reachable when adopt/replan/skip reopens it. Never persist it as verified again.
        batch['status'] = 'paused'
    notes = ['Completed work keeps its original attribution']
    if fix_changed:
        notes.append('task repairs start a fresh fixer conversation')
    if final_changed:
        notes.append('final-review stages using changed choices run again for the current candidate')
    emit('progress', message="Using current settings for this batch's unfinished work: "
         + '; '.join(lines) + '. ' + '; '.join(notes) + '.')


def execute(session, state, request):
    from . import owner_reports
    return owner_reports.execute(_execute, session, state, request)


def _execute(session, state, request):
    """Caller holds only the owner execution lock throughout inference."""
    answering = any(k in request for k in ('question_id', 'release_choice', 'release_boundary', 'scope_answer'))
    if answering and (not request.get('batch') or 'auto_commit' in request or any(request.get(k) for k in
            ('adopt', 'replan', 'skip', 'retry_final_recovery', 'verify_only', 'items', 'rerun_review', 'issue_harness'))):
        raise ApiError('invalid_request', 'Answer a pending question on its existing batch.')
    retry_final = request.get('retry_final_recovery', False)
    if type(retry_final) is not bool:
        raise ApiError('invalid_request', 'retry_final_recovery must be a Boolean.')
    if retry_final and (not request.get('batch') or any(request.get(k) for k in
            ('adopt', 'replan', 'skip', 'items', 'verify_only', 'issue_harness', 'rerun_review'))):
        raise ApiError('invalid_request', 'Retry final recovery on an existing batch as a separate operation.')
    review_history.controls(request)
    if "auto_commit" in request and type(request["auto_commit"]) is not bool:
        raise ApiError("invalid_request", "auto_commit must be a Boolean.")
    if request.get("auto_commit"):
        owner_auto_commit.timeout()
        if request.get("verify_only"):
            raise ApiError("invalid_request", "Read-only verification cannot automatically commit.")
    with operation({"common": str(session.repo.common), "pr": str(session.repo.pr), "forge_project": session.repo.project.saved(), "session": str(session.path), "kind": "owner-fix"}), \
            usage.operation(usage.owner_root(session, state), legacy=bool(state.get("batches"))):
        from .checkouts import announce
        announce(state.get("worktree"), session.path, "owner")
        batch = None
        completing = False
        preserve_ready = False
        is_harness = bool(request.get("issue_harness"))
        try:
            # Refresh before creating a worktree; failure leaves existing source untouched.
            refresh(session, state)
            from .owner_state import require_fixing
            require_fixing(session, state)
            remote = workspace.prepare(session, state)
            if request.get("batch"):
                batch = next((b for b in state["batches"] if b["id"] == request["batch"]), None)
                if not batch:
                    raise ApiError("invalid_request", "Choose an existing owner batch.")
                is_harness = is_harness or batch.get("execution_kind") == "issue_harness"
                from . import issue_harness
                try:
                    if is_harness:
                        issue_harness.require_supported(batch)
                    else:
                        issue_harness.require_engine(batch)
                except ApiError:
                    batch = None  # Reject without rewriting the retired record.
                    raise
                if is_harness and ((not review_history.enabled(batch) and
                                    ('max_repair_cycles' in request or request.get('retry_review_adjudication')))
                                   or request.get('retry_review_adjudication') and batch['status'] == 'ready'):
                    raise ApiError('invalid_request', 'Review controls require a versioned batch with a retryable saved conflict.')
                from . import owner_reports
                replacements = superseded_batches(state).get(batch["id"])
                if replacements:
                    batch = None  # Preserve the original stop reason and artifacts.
                    raise ApiError("superseded_batch", "This unused batch was superseded by newer verified fixes; no resume is needed.",
                                   superseded_by=replacements)
                if retry_final:
                    if batch.get('discussion_stale'):
                        batch = None  # Refresh saved the change. Keep the original recovery diagnosis.
                        raise ApiError('stale_discussion', 'Feedback changed; inspect it and explicitly replan unfinished work.')
                    if not can_retry_final_recovery(batch):
                        batch = None  # A rejected retry must preserve the saved batch.
                        raise ApiError('invalid_request', 'Choose a batch with stopped final recovery.')
                if request.get("auto_commit") and batch.get("verify_only"):
                    raise ApiError("invalid_request", "Read-only verification cannot automatically commit.")
                if "auto_commit" in request:
                    batch["auto_commit"] = request["auto_commit"]
                    session.save(state)
                controls = retry_final or any(request.get(k) for k in ("adopt", "replan", "skip", "rerun_review"))
                if batch.get("commit_execution") and controls:
                    head = session.repo.git("rev-parse", "HEAD", cwd=state["worktree"]).stdout.strip()
                    if head != batch["baseline"]:
                        completing = True
                        raise ApiError("stale_source", "This batch has entered committing; reconcile and start a new batch before replanning or adopting changes.")
                if answering:
                    try:
                        if batch.get('discussion_stale'):
                            raise ApiError('stale_decision', 'Read the changed feedback before answering.')
                        if 'scope_answer' in request:
                            record = owner_scope.prepare_answer(batch, request)
                            if record is None:
                                return session.view(state)
                        else:
                            record = owner_release.prepare_answer(batch, request)
                    except ApiError:
                        batch = None  # Invalid input must preserve an already verified batch.
                        raise
                    if record is None:
                        # An interrupted answer can finish on the ordinary resume path.
                        if batch.get('release_question') or batch['status'] == 'ready':
                            return session.view(state)
                        answering = False
                if batch["status"] == "ready" and not controls and (batch.get("auto_commit") or "auto_commit" in request or batch.get("commit_execution")):
                    if batch.get("auto_commit"):
                        owner_reports.attach(session, state, batch)
                        completing = True
                        return owner_auto_commit.execute(session, state, batch, remote)
                    return session.view(state)
                started = batch.get("attempts") or batch.get("plans") or batch.get("tasks")
                if not is_harness and started and settings_differ(batch["settings"], state["settings"]):
                    # Refuse before orphan marking and report attachment, so the batch stays exactly as saved.
                    if batch["status"] == "ready" and not controls:
                        batch = None
                        raise ApiError("settings_changed", "This batch is already verified with its saved settings; changed "
                                       "settings apply to new batches. Adopt or replan it to reverify with the current settings.")
                    if batch.get("commit_execution"):
                        batch = None
                        raise ApiError("settings_changed", "Finish the saved commit transaction before changing its execution settings.")
                orphaned = [a for a in batch["attempts"] if a["status"] == "running"]
                for attempt in orphaned:
                    attempt.update(status="interrupted", finished_at=now(), error="Owning operation ended before recording completion.")
                local_head = session.repo.git("rev-parse", "HEAD", cwd=state["worktree"]).stdout.strip()
                published_baseline = (not is_harness and remote == local_head == batch["baseline"]
                                      and batch["remote_head"] != remote
                                      and batch.get('environment_applied_at_remote') == batch["remote_head"]
                                      and workspace.ancestor(session, batch["remote_head"], remote))
                if local_head != batch["baseline"] or (batch["remote_head"] != remote and not published_baseline):
                    # A human commit ends execution of this batch, but its accepted
                    # tree remains eligible for subsequent commit association.
                    if batch["status"] == "ready":
                        batch = None
                    raise ApiError("stale_source", "HEAD changed; reconcile in Magit and start a new batch.")
                owner_reports.attach(session, state, batch)
                workspace.unstaged_index(session, state)
                identity = workspace.admin(session, state, None if request.get("adopt") else batch.get("git_admin"))
                if (batch.get("integrity_failure") or batch.get("git_admin", identity) != identity) and not request.get("adopt"):
                    raise ApiError("integrity_failed", "Protected state changed; inspect Git and source changes, then explicitly adopt and reverify.")
                snapshot = workspace.checkpoint(session, state, "resume")
                if is_harness:
                    from . import issue_harness
                    issue_harness.resume(batch, request, snapshot, identity)
                else:
                    skip = request.get('skip', [])
                    if not isinstance(skip, list) or any(t not in {x['id'] for x in batch['tasks']} for t in skip):
                        raise ApiError('invalid_request', 'Choose existing tasks to skip.')
                    # Older versions did not persist a combined-repair marker.
                    last = batch['attempts'][-1] if batch['attempts'] else {}
                    unchanged = False
                    if not orphaned and not controls and not batch.get('integrity_failure'):
                        recover_completed_repair(batch, snapshot, last)
                        if not request.get('adopt'):
                            recover_combined_repair(batch, snapshot, last)
                        unchanged = retry_unchanged_repair(batch, snapshot, identity, last)
                    interrupted = {t['id'] for t in batch['tasks'] if t['status'] in ('fixing', 'repairing')}
                    if (not unchanged and last.get('role') == 'fix' and last.get('status') in ('failed', 'interrupted') and not last.get('adopted_at')
                            and batch['tasks'] and all(t['status'] in ('complete', 'skipped') for t in batch['tasks'])):
                        batch['combined_repair_pending'] = True
                    # An orphaned engine stage never forces adoption: the tree and Git
                    # admin checks above and below still require it after source changes.
                    safe_plan = (automatic(batch) and batch.get('recovery_planning')
                                 and all(a['role'] == 'plan' for a in orphaned)
                                 and snapshot['tree'] == batch['checkpoint']['tree'])
                    safe_review = (automatic(batch) and not interrupted and not batch.get('combined_repair_pending')
                                   and all(a['role'] in ('review', 'final_review') for a in orphaned)
                                   and snapshot['tree'] == batch['checkpoint']['tree']
                                   and any(t['status'] == 'reviewing' or
                                           any(e.get('pending') for e in t.get('recovery_attempts', []))
                                           for t in batch['tasks']))
                    if not (safe_plan or safe_review) and ([a for a in orphaned if a.get('kind') != 'review_engine'] or batch.get('combined_repair_pending')
                            or batch.get("status") == "running" or interrupted):
                        batch["status"] = "interrupted"
                        if not request.get('adopt') and (batch.get('combined_repair_pending') or not interrupted or not interrupted <= set(skip)):
                            raise ApiError('interrupted_task', 'Inspect retained changes, then adopt and reverify; task skips must cover every interrupted task. A failed combined repair requires adoption.')
                    if snapshot["tree"] != batch["checkpoint"]["tree"] and not request.get("adopt"):
                        raise ApiError("worktree_changed", "Inspect partial/manual changes, then explicitly adopt and reverify.")
                    if request.get("adopt"):
                        if not batch.get("verify_only"):
                            previous = batch["baseline"] if batch.get("formatter_error") else batch["checkpoint"]["tree"]
                            snapshot = owner_format.gate(session, state, batch, previous, snapshot)
                        batch["checkpoint"] = snapshot
                        batch["git_admin"] = identity
                        batch.pop("integrity_failure", None)
                        batch.pop('combined_repair_pending', None)
                        for attempt in batch['attempts']:
                            if attempt.get('role') == 'fix' and attempt.get('status') in ('failed', 'interrupted'):
                                attempt.setdefault('adopted_at', now())
                        for task in batch["tasks"]:
                            if task["status"] not in ("queued", "skipped", "blocked"):
                                task.setdefault("before", {"tree": batch["baseline"]})
                                task.setdefault("implementation", {"summary": "Manually adopted changes"})
                                task.update(status="reviewing", verification_superseded=True)
                    for task in batch["tasks"]:
                        if task["id"] in skip:
                            task["status"] = "skipped"
                    if batch.get("discussion_stale"):
                        if not request.get("replan"):
                            raise ApiError("stale_discussion", "Feedback changed; inspect it and explicitly replan unfinished work.")
                        # Completed outcomes with changed source feedback must also be reconsidered.
                        current = {i["key"]: i["fingerprint"] for i in state["feedback"] if not i.get('missing')}
                        for task in batch["tasks"]:
                            if task['status'] != 'skipped' and any(current.get(k) != batch["fingerprints"].get(k) for k in task["items"]):
                                task["status"] = "queued"
                if published_baseline:
                    # The remote now contains the exact local baseline already used for these tasks.
                    batch["remote_head"] = remote
                if is_harness:
                    if issue_settings(batch['settings']) != issue_settings(state['settings']):
                        from .issue_settings import change_batch
                        change_batch(session, state, batch)
                else:
                    # Supervisor choices and the optional time limit always follow the session.
                    update_recovery_settings(batch['settings'], state['settings'])
                    if batch['settings'] != state['settings'] and not started:
                        # Untouched interactive batches can correct preflight choices.
                        batch["settings"] = copy.deepcopy(state["settings"])
                        session.save(state)
                    elif settings_differ(batch['settings'], state['settings']):
                        apply_settings(state, batch)
                    # A difference only in representation (an implicit final review saved
                    # explicitly) changes no model; the batch keeps its equivalent value.
            else:
                items = session.items(state, request.get("items"))
                if any(not i["actionable"] for i in items):
                    raise ApiError("invalid_target", "Choose feedback with an actionable discussion, not an empty verdict.")
                baseline = workspace.new_batch_head(session, state, remote)
                snapshot = workspace.checkpoint(session, state, "batch baseline")
                batch = {"id": uuid.uuid4().hex, "created_at": now(), "baseline": baseline, "remote_head": remote,
                         "baseline_ref": workspace.pin_commit(session, baseline),
                         "items": [i["key"] for i in items], "fingerprints": {i["key"]: i["fingerprint"] for i in items},
                         "settings": copy.deepcopy(state["settings"]), "checkpoint": snapshot, "tasks": [],
                         "git_admin": workspace.admin(session, state), "review_engine": 1,
                         "verify_only": bool(request.get("verify_only")),
                         "auto_commit": request.get("auto_commit", False),
                         "plans": [], "attempts": [], "repairs": 0, "status": "planning"}
                if not is_harness:
                    batch['reuse_fixer'] = state.get('reuse_fixer', True)
                    if not batch['verify_only']:
                        batch['review_depth'] = batch['settings'].get('final_review', {}).get('depth', 'medium')
                    change = owner_change(state)
                    batch['repair_scope'] = dict(version=1, baseline=baseline, head=remote,
                        base=change['target']['head'], pr=state.get('metadata', {}).get('body', ''),
                        feedback=dict(batch['fingerprints']),
                        plan=next((i.get('source') for i in items if i['kind'] == 'issue_plan'), None))
                if is_harness:
                    batch.update(execution_kind='issue_harness', harness_phase='implement',
                                 harness_before=copy.deepcopy(snapshot))
                    review_history.initialize(batch, request)
                    choice = batch["settings"].get("recovery", {})
                    batch.update(issue_recovery_version=3, repeat_repair_scope_version=1, supervisor_choice=copy.deepcopy(
                        choice if choice and not choice.get("inherited") else batch["settings"]["fix"]))
                from .environment import capture
                capture(batch, session.repo.project)
                state["batches"].append(batch)
                session.save(state)
                if not is_harness:
                    from . import owner_reports
                    owner_reports.attach(session, state, batch, new=True)
            workspace.trust(session, state, batch["checkpoint"]["tree"], approval=request.get("trusted_snapshot"))
            if (request.get('replan') or 'scope_answer' in request) and (previous := batch.get('review')) and previous.get('blocking'):
                batch['prior_combined_review'] = {k: previous[k] for k in ('summary', 'blocking', 'repair_basis') if k in previous}
            if owner_scope.pending(batch):
                if answering:
                    owner_scope.resolve(batch, *record)
                    session.save(state)
                elif batch.get('discussion_stale') or request.get('adopt') or request.get('skip'):
                    for target in [batch, *batch['tasks']]:
                        question = target.get('scope_question')
                        if question and (batch.get('discussion_stale') or target.get('status') == 'skipped'
                                         or (request.get('adopt') and question['tree'] != batch['checkpoint']['tree'])):
                            owner_scope.resolve(batch, target)
                if question := owner_scope.pending(batch):
                    if batch['status'] != 'paused':
                        batch.update(status='paused', error=question['question'])
                        session.save(state)
                    emit('progress', message=question['question'])
                    return session.view(state)
            if batch.get('release_question'):
                question = batch['release_question']
                if (batch.get('discussion_stale') or question['binding'] != owner_release.binding(batch)
                        or question['tree'] != batch['checkpoint']['tree']):
                    if answering:
                        batch = None
                        raise ApiError('stale_decision', 'The release evidence changed. Resume to reassess.')
                    batch.pop('release_question')
                    reset_recovery(batch)
                elif answering:
                    owner_release.apply_answer(batch, record)
                    session.save(state)
                else:
                    emit('progress', message=batch['release_question']['question'])
                    return session.view(state)
            if is_harness and request.get('batch') and not request.get('rerun_review') and any(
                    r.get('environment_setup_failed') and r['tree'] == batch['checkpoint']['tree']
                    and r.get('epoch') == batch.get('review_reruns', {}).get('synthesis')
                    for r in batch.get('verification_runs', [])):
                from .issue_settings import request_rerun
                request_rerun(session, state, batch, ['synthesis'], uuid.uuid4().hex)
            if is_harness and request.get('rerun_review'):
                from .issue_settings import request_rerun
                request_rerun(session, state, batch, request['rerun_review'], request.get('review_rerun_id'))
            # Only an unchanged, already verified batch survives a failed auth
            # probe. Source/feedback/settings/trust guards above still invalidate.
            preserve_ready = batch['status'] == 'ready' and not any(request.get(k) for k in ('adopt', 'replan', 'skip'))
            if is_harness:
                if review_history.resume_guard(session, state, batch, request) == 'await_answers':
                    return session.view(state)
            if any(request.get(k) for k in ('adopt', 'replan', 'skip')):
                batch.pop('recovery_planning', None)
                targets = batch['tasks'] if request.get('adopt') or request.get('replan') else [
                    t for t in batch['tasks'] if t['id'] in request['skip']]
                for target in [batch, *targets]:
                    if request.get('adopt'):
                        target.pop('held_checkpoint', None)
                    reset_recovery(target)
            elif batch.get('recovery_stop') and automatic(batch) and owner_recovery.resume_stops(session, state, batch):
                retry_final = False
            elif batch.get('recovery_stop') and (not retry_final or batch.get('supervision')):
                emit('progress', message='Returned the saved recovery stop. No new repair ran. '
                     'Inspect the recovery diagnosis before retrying or replanning.')
                return session.view(state)
            if batch.get('harness_phase') != 'adjudication':
                models.preflight(session, state, issue_harness=is_harness)
            if retry_final:
                batch.pop('recovery_planning', None)
                reset_recovery(batch)
            preserve_ready = False
            batch.pop('preflight_error', None)
            if is_harness:
                from . import issue_harness
                try:
                    return issue_harness.execute(session, state, batch, remote, clarification=request.get('clarification'))
                finally:
                    completing = bool(batch.get('commit_execution'))
            for control in ('adopt', 'replan', 'skip', 'retry_final_recovery'):
                if request.get(control) and batch.get('execution_trace_version') == 2:
                    batch['trace_candidate'] = session_trace.decision(control, sources=[batch.get('trace_candidate')],
                        summary=str(request[control]), key=batch['checkpoint']['tree'])
            if not batch["tasks"] or request.get("replan"):
                retained = [t for t in batch["tasks"] if t["status"] in ('complete', 'skipped')]
                unfinished = {k for t in batch['tasks'] if t['status'] not in ('complete', 'skipped') for k in t['items']}
                skipped_issues = {k for t in retained if t['status'] == 'skipped' for k in t['items']
                                  if any(i['key'] == k and i['kind'] == 'issue_plan' for i in state['feedback'])}
                # An issue cannot be completed by skipping an implementation step.
                retained = [t for t in retained if not (t['status'] == 'skipped' and set(t['items']) & skipped_issues)]
                unfinished |= skipped_issues
                covered = {k for t in retained for k in t["items"]} - unfinished
                keys = [k for k in batch["items"] if k not in covered]
                if keys:
                    plan, tasks = plan_tasks(session, state, batch, keys)
                    prefix = f"p{len(batch['plans']) + 1}-"
                    for task in tasks:
                        task["id"] = prefix + task["id"]
                        task["depends_on"] = [prefix + dep for dep in task["depends_on"]]
                        probes = prior_probes(batch['tasks'], task['items'])
                        if probes:
                            task['prior_probes'] = probes
                    batch['archived_recovery_seconds'] = batch.get('archived_recovery_seconds', 0) + sum(
                        ep.get('elapsed', 0) for t in batch['tasks'] if t not in retained
                        for ep in t.get('previous_supervision', []))
                    batch["plans"].append({"at": now(), "previous_tasks": copy.deepcopy(batch["tasks"]), "plan": plan})
                    retained_ids = {t['id'] for t in retained}
                    for task in retained:
                        task['depends_on'] = [dep for dep in task['depends_on'] if dep in retained_ids]
                    predecessors = {k: t['id'] for t in retained for k in t['items']}
                    for task in tasks:
                        for key in task['items']:
                            if key in predecessors and predecessors[key] not in task['depends_on']:
                                task['depends_on'].append(predecessors[key])
                            predecessors[key] = task['id']
                    batch["tasks"] = retained + tasks
                batch["discussion_stale"] = False
                active = active_feedback_keys(batch)
                batch["fingerprints"] = {i["key"]: i["fingerprint"] for i in session.items(state, active)} if active else {}
            batch["status"] = "running"
            batch.pop("formatter_error", None)
            batch.pop("error", None)
            session.save(state)
            held = None
            for index, task in enumerate(batch["tasks"]):
                if task["status"] in ("complete", "skipped"):
                    continue
                statuses = {t["id"]: t["status"] for t in batch["tasks"]}
                if any(statuses[d] != "complete" for d in task["depends_on"]):
                    task["status"] = "blocked"
                    session.save(state)
                    continue
                check_fresh(session, state, batch)
                if task.get('recovery_stop'):
                    hold_task(session, state, batch, task, batch['tasks'][index + 1:])
                    held = task
                    continue
                if held:
                    emit('progress', message=f"Continuing independent task {task['id']} "
                         f"({finding_label(batch, task['items'])}) after holding {held['id']}.")
                    held = None
                emit("progress", message=f"Owner task {task['id']}: {task['rationale']}")
                if not run_task(session, state, batch, task):
                    if automatic(batch):
                        task.setdefault('recovery_stop', 'Implementation needs attention: ' + diagnosis(task['implementation']))
                        hold_task(session, state, batch, task, batch['tasks'][index + 1:])
                        held = task
                        continue
                    batch["status"] = "paused"
                    session.save(state)
                    return session.view(state)
            check_fresh(session, state, batch)
            stops = [t['id'] + ' · ' + t['recovery_stop'] for t in batch['tasks'] if t.get('recovery_stop')]
            if stops:
                batch.update(status='paused', recovery_stop='\n'.join(stops), error='\n'.join(stops))
                session.save(state)
                return session.view(state)
            final_review(session, state, batch)
            check_fresh(session, state, batch)
            session.save(state)
            if batch["status"] == "ready" and batch.get("auto_commit"):
                completing = True
                return owner_auto_commit.execute(session, state, batch, remote)
            return session.view(state)
        except BaseException as exc:
            if batch is not None and not completing:
                if preserve_ready:
                    batch['preflight_error'] = str(exc)
                else:
                    code = getattr(exc, "code", None)
                    message = str(exc)
                    if code == "formatter_failed":
                        batch["formatter_error"] = message
                    if automatic(batch) and not is_harness and (code == 'invalid_state' or
                            isinstance(exc, (AssertionError, KeyError, TypeError, ValueError))):
                        message = f'Internal Owner error ({type(exc).__name__}): {exc}. Inspect the operation log.'
                        emit('progress', message=message)
                    batch.update(status="interrupted" if code == "cancelled" else "paused", error=message)
                session.save(state)
            raise
