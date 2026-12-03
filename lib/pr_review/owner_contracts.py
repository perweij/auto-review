"""Bounded behavioral cases and evidence identities for Owner verification.

Evidence is a provider report, not a backend attestation that commands ran.
The backend enforces coverage, consistency and identity; review stays independent.
"""
import copy
import re
from .common import ApiError, digest
from . import owner_scope

MAX_CASES = 8


def cases(value, *, code='invalid_result'):
    if not isinstance(value, list) or len(value) > MAX_CASES:
        raise ApiError(code, 'Supply at most eight focused verification cases in one proposal.')
    return _definitions(value, code)


def _definitions(value, code):
    seen = set()
    for case in value:
        if (not isinstance(case, dict) or not isinstance(case.get('id'), str)
                or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', case['id']) or case['id'] in seen
                or case.get('intent') not in ('preserve', 'change')
                or any(not isinstance(case.get(k), str) or not case[k].strip()
                       for k in ('scenario', 'expected', 'basis'))):
            raise ApiError(code, 'Verification cases need unique IDs, intent, scenario, expectation and supporting basis.')
        seen.add(case['id'])
    return copy.deepcopy(value)


def task_cases(task):
    return copy.deepcopy(task.get('verification_cases', []))


def check_recovery_compatibility(plan, retained):
    """Reject a new repair plan that omits or contradicts an existing case."""
    if not retained:
        return
    checked = plan.get('case_compatibility')
    if not isinstance(checked, dict) or checked.keys() != retained.keys():
        raise ApiError('invalid_plan', 'Assess compatibility with every retained verification case.')
    conflicts = []
    for cid, row in checked.items():
        if not isinstance(row, dict) or not isinstance(row.get('behavior'), str) or not row['behavior'].strip():
            raise ApiError('invalid_plan', 'Describe the proposed behavior for retained case ' + cid)
        if row.get('effect') == 'conflicts':
            conflicts.append(f"{cid}: expected {retained[cid]['expected']} Proposed: {row['behavior']}")
        elif row.get('effect') != 'preserved':
            raise ApiError('invalid_plan', 'Classify the compatibility of retained case ' + cid)
    if conflicts:
        raise ApiError('invalid_plan', 'Repair conflicts with retained cases: ' + ' · '.join(conflicts)
                       + '. Preserve the expected behavior or return clarify with the decision needed.',
                       contract_conflict=True)


def recovery_cases(task, plan):
    """Preserve the task's original requirements and append new planned cases."""
    original = task_cases(task)
    existing = {case['id'] for case in original}
    additions = {}
    for step in plan['tasks']:
        # Pending plans from older sessions store additions alongside retained cases.
        for case in cases(step.get('additional_verification_cases', step.get('verification_cases', []))):
            if case['id'] in existing:
                continue
            if additions.setdefault(case['id'], case) != case:
                raise ApiError('invalid_plan', 'Recovery plan gives conflicting definitions for ' + case['id'])
    return original + list(additions.values())


def combined(tasks):
    return [{**case, 'id': task['id'] + '/' + case['id']} for task in tasks
            if task['status'] == 'complete' for case in task_cases(task)]


def retained_task_cases(batch):
    required = combined(batch.get('tasks', []))
    revised = {row['id']: row for row in batch.get('case_reconciliations', [])}
    return [revised[c['id']]['after'] if c['id'] in revised and revised[c['id']]['before'] == c else c
            for c in required]


def final_cases(batch):
    from .owner_release import decisions
    required = retained_task_cases(batch)
    for answer in decisions(batch):
        if answer['choice'] == 'require':
            required.append(dict(id='release/' + answer['id'], intent='change', scenario=answer['evidence'],
                                 expected=answer['behavior'], basis='Maintainer decision ' + answer['id']))
    return required


def corrections(report, data):
    proposed = report.get('case_corrections', [])
    if not isinstance(proposed, list):
        raise ApiError('invalid_result', 'Case corrections must be a list.', repair_scope=True)
    if not proposed:
        return []
    results = report.get('case_results')
    if not isinstance(results, list) or any(not isinstance(r, dict) or not isinstance(r.get('id'), str)
                                            for r in results):
        raise ApiError('invalid_result', 'Case corrections require identified failed evidence.', repair_scope=True)
    failed = {r['id'] for r in results if r.get('status') == 'failed'}
    required = {c['id']: c for c in data['verification_cases']}
    refs = owner_scope.sources(data)
    changes = []
    for row in proposed:
        if not isinstance(row, dict) or not all(isinstance(row.get(k), str) and row[k].strip()
                                                for k in ('id', 'rationale', 'expected')):
            raise ApiError('invalid_result', 'Case correction needs an ID, rationale and expectation.', repair_scope=True)
        cid = row['id']
        citations = row.get('citations')
        if (cid not in failed or cid not in required or row['expected'].strip() == required[cid]['expected'].strip()
                or not isinstance(citations, list) or not citations or any(not isinstance(r, dict)
                    or not isinstance(r.get('reference'), str) or not owner_scope.cited(r['reference'], r.get('quote'), refs)
                    for r in citations)):
            raise ApiError('invalid_result', 'Correct only a failed case once and quote its original authority.',
                           repair_scope=True)
        if '/' in cid:
            task_id = cid.split('/', 1)[0]
            owning_keys = next((t['items'] for t in data.get('completed_tasks', []) if t['id'] == task_id), [])
            if not any(r['reference'] in (*owning_keys, 'pr', 'plan') for r in citations):
                raise ApiError('invalid_result', 'Cite the affected task’s feedback or its governing PR or plan.',
                               repair_scope=True)
        failed.remove(cid)
        changes.append(dict(id=cid, before=required[cid], after={**required[cid], 'expected': row['expected'],
                            'basis': row['rationale']}, citations=citations, rationale=row['rationale']))
    return changes


def bind(report, required, tree):
    """Validate new evidence and bind it to cases and the actual source checkpoint."""
    supplied = report.get('case_results')
    if required or supplied is not None:
        if not isinstance(supplied, list) or any(not isinstance(r, dict) for r in supplied):
            raise ApiError('invalid_result', 'Report verification evidence for every required case.')
        if any(not isinstance(r.get('id'), str) for r in supplied):
            raise ApiError('invalid_result', 'Case evidence IDs must be strings.')
        if sorted(r.get('id', '') for r in supplied) != sorted(c['id'] for c in required):
            raise ApiError('invalid_result', 'Case evidence must cover each required case exactly once.')
        for row in supplied:
            if (row.get('status') not in ('tested', 'source_traced', 'failed', 'unavailable')
                    or not isinstance(row.get('evidence'), str) or not row['evidence'].strip()):
                raise ApiError('invalid_result', 'Every case requires a supported status and concrete evidence.')
        if any(r['status'] in ('failed', 'unavailable') for r in supplied) and report.get('complete') and not report.get('blocking'):
            raise ApiError('invalid_result', 'Failed or unavailable case evidence cannot support a passed outcome.')
        # Defects and unavailable checks are independent; verified() still rejects missing evidence.
    if required or supplied is not None:
        report.update(case_contract=digest(required), case_tree=tree)
    return report


def check_control_results(report, dispute):
    if not dispute:
        return
    results = report.get('control_results')
    if not isinstance(results, dict) or results.keys() != dispute['comparisons'].keys():
        raise ApiError('invalid_result', 'Record an independent verdict for every disputed control.', repair_scope=True)
    passing = report.get('assessment') == 'passed' or (report.get('complete') and not report.get('blocking'))
    for key, row in results.items():
        if (not isinstance(row, dict) or row.get('status') not in ('tested', 'source_traced', 'failed', 'unavailable')
                or not isinstance(row.get('evidence'), str) or not row['evidence'].strip()
                or (passing and row['status'] in ('failed', 'unavailable'))):
            raise ApiError('invalid_result', 'The assessment needs consistent independent evidence for control ' + key,
                           repair_scope=True)


def implementation(task, report, tree):
    """A fixer may add cases, never rewrite existing requirements during a repair."""
    previous = _definitions(task_cases(task), 'invalid_result')
    proposed = cases(report.get('verification_cases', []))
    by_id = {c['id']: c for c in previous}
    for case in proposed:
        if case['id'] in by_id and by_id[case['id']] != case:
            raise ApiError('invalid_result', 'Repair changed an existing verification case; clarify or explicitly replan.')
        by_id[case['id']] = case
    # Plans and individual proposals are bounded. The accumulated contract can
    # grow across repairs, and every retained case still requires evidence.
    required = list(by_id.values())
    bind(report, required, tree)
    if required:
        task['verification_cases'] = required
        task['case_contract_version'] = 1
    return report


def matches(report, required, tree):
    if not required and 'case_contract' not in report:
        return True  # Historical reports did not supply case-level evidence.
    if report.get('case_contract') != digest(required) or report.get('case_tree') != tree:
        return False
    try:
        bind(copy.deepcopy(report), required, tree)
        return True
    except (ApiError, TypeError):
        return False


def verified(report, required, tree):
    if not required and 'case_contract' not in report:
        return True
    return (matches(report, required, tree) and report.get('complete') is True
            and not report.get('blocking')
            and all(r['status'] in ('tested', 'source_traced') for r in report.get('case_results', [])))


def current(batch):
    if batch.get('execution_kind') == 'issue_harness':
        from .test_evidence import proof_current
        return (proof_current(batch) and batch.get('harness_candidate', {}).get('status') == 'ready'
                and batch.get('harness_candidate_tree') == batch.get('final_tree')
                and batch.get('harness_review', {}).get('status') == 'ready'
                and bool(batch.get('final_tree'))
                and batch.get('harness_review_tree') == batch['final_tree']
                and batch.get('review_tree') == batch['final_tree']
                and not batch.get('harness_review', {}).get('findings')
                and not batch.get('harness_review', {}).get('questions'))
    for task in batch.get('tasks', []):
        if task['status'] == 'complete' and not verified(task.get('review', {}), task_cases(task), task.get('after', {}).get('tree')):
            return False
    return verified(batch.get('review', {}), final_cases(batch), batch.get('final_tree'))


def require_current(batch):
    if not current(batch):
        raise ApiError('stale_verification', 'Verification cases or source changed; reverify before committing or publishing.')
