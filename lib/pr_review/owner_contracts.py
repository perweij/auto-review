"""Bounded behavioral cases and evidence identities for Owner verification.

Evidence is a provider report, not a backend attestation that commands ran.
The backend enforces coverage, consistency and identity; review stays independent.
"""
import copy
import re
from .common import ApiError, digest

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
        for case in cases(step.get('verification_cases', [])):
            if case['id'] in existing:
                continue
            if additions.setdefault(case['id'], case) != case:
                raise ApiError('invalid_plan', 'Recovery plan gives conflicting definitions for ' + case['id'])
    return original + list(additions.values())


def combined(tasks):
    return [{**case, 'id': task['id'] + '/' + case['id']} for task in tasks
            if task['status'] == 'complete' for case in task_cases(task)]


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
    return verified(batch.get('review', {}), combined(batch.get('tasks', [])), batch.get('final_tree'))


def require_current(batch):
    if not current(batch):
        raise ApiError('stale_verification', 'Verification cases or source changed; reverify before committing or publishing.')
