"""Maintainer decisions about the release scope of independently reviewed findings."""
from . import owner_contracts, session_trace
from .common import ApiError, digest, now, require_text
from .events import emit

POLICY = """A generated example can demonstrate a real requirement or supported-caller regression.
Verify its source and observed consequence. Missing citations, inconclusive experiments, cost and
green retained cases do not make a material concern optional. Repair a demonstrated violation.
When candidate fixes trade failures, compare two approaches on the same positive and negative
controls, including related earlier examples under different finding IDs. Record what each loses.
For a reproduced material behavior whose intended release scope remains genuinely undecided,
separate evidence of current behavior from evidence of intended behavior. Rerunning the same
counterexample can confirm a failure but cannot supply a missing product requirement. State which
new result would settle the expectation, or identify the release decision if neither possible
result would settle it. Give the consequence of each choice. An operator
decision applies only to its stated behavior; any independent in-scope regression still blocks.
A batch boundary never supersedes established requirements or supported callers. Cite a require
decision as a requirement using its decision ID and verbatim behavior. Keep deferred limitations
visible as observations. Explain any newly established impact that warrants reopening one."""

FIELDS = ('finding', 'behavior', 'reference', 'quote', 'scope_evidence', 'fix_effect', 'defer_effect', 'boundary')


def binding(batch):
    return digest([batch['id'], batch.get('fingerprints'), owner_contracts.retained_task_cases(batch),
                   batch.get('repair_scope')])


def task_binding(batch, task):
    return digest([batch['id'], task['id'], task['expected'], owner_contracts.task_cases(task),
                   [(key, batch['fingerprints'][key]) for key in task['items']], batch.get('repair_scope')])


def decisions(batch, task_id=None):
    if not batch.get('release_answers'):
        return []
    current = binding(batch)
    tasks = {task['id']: task for task in batch.get('tasks', []) if task['status'] != 'skipped'}
    active = []
    for answer in batch['release_answers']:
        origin = answer.get('task')
        if origin is None:
            if answer['binding'] == current:
                active.append(answer)
        elif (origin in tasks and task_id in (None, origin) and not answer.get('superseded_by')
              and answer['binding'] == task_binding(batch, tasks[origin])):
            active.append(answer)
    return active


def record_task_boundary(batch, request):
    """Save local scope evidence and schedule a fresh check, preserving the rejection and budgets."""
    task = next((t for t in batch['tasks'] if t['id'] == request.get('task')), None)
    if (batch['status'] != 'paused' or batch.get('discussion_stale') or batch.get('integrity_failure')
            or batch.get('commit_execution') or batch.get('release_question')
            or batch.get('scope_question') or (task and task.get('scope_question'))
            or batch.get('execution_kind') == 'issue_harness' or not task):
        raise ApiError('invalid_request', 'Choose a paused Owner task with a current independent rejection.')
    report = task.get('review') or {}
    tree = batch['checkpoint']['tree']
    if (task['status'] not in ('needs_attention', 'reviewing') or report.get('assessment') != 'changes_requested'
            or task.get('after', {}).get('tree') != tree or report.get('case_tree', tree) != tree
            or (task.get('held_checkpoint') or {}).get('tree', tree) != tree
            or not owner_contracts.matches(report, owner_contracts.task_cases(task), tree)):
        raise ApiError('stale_decision', 'Choose a rejected task reviewed on the current checkpoint and contract.')
    blocker = require_text(request.get('blocker'), 'reviewed blocker')
    boundary = require_text(request.get('body'), 'maintainer boundary').strip()
    basis = next((row for row in report.get('repair_basis') or [] if row.get('blocker') == blocker), {})
    if blocker not in report.get('blocking', []) or not all(
            isinstance(basis.get(k), str) and basis[k].strip() for k in ('scenario', 'impact', 'reproducer')):
        raise ApiError('invalid_request', 'Select the exact blocking finding with saved reproduction evidence.')
    bound = task_binding(batch, task)
    previous = next((a for a in decisions(batch, task['id']) if a.get('task') == task['id']
                     and a['finding'] == blocker), None)
    if previous and previous['release_boundary'] == boundary and previous['tree'] == tree:
        if task['status'] == 'reviewing':
            return False
        raise ApiError('stale_decision', 'This boundary was already considered. Inspect the new review evidence.')
    key = digest([bound, tree, blocker, boundary, len(batch.get('release_answers', []))])
    record = dict(id=key, choice='boundary', task=task['id'], binding=bound, tree=tree, at=now(),
                  finding=blocker, behavior=basis['scenario'], defer_effect=basis['impact'], repair_basis=basis,
                  release_boundary=boundary, checks=report.get('checks', []))
    if previous:
        previous['superseded_by'] = key
    batch.setdefault('release_answers', []).append(record)
    task['status'] = 'reviewing'
    task.pop('repair_stop_reason', None)
    if task.pop('recovery_stop', None):
        # The task loop will still honor every other task's stop.
        batch.pop('recovery_stop', None)
        batch.pop('error', None)
    reopen_review(task)
    if batch.get('recovery_planning') == task['id']:
        batch.pop('recovery_planning')
    task.pop('held_checkpoint', None)  # Its reviewed tree is the current checkpoint.
    return True


def reopen_review(target):
    """Keep control evidence and charged recovery time for the independent reassessment."""
    if ep := target.get('supervision'):
        ep.update(phase='reviewing')
        ep.pop('contract', None)
        ep.pop('scope_review_tree', None)
        ep.pop('scope_reassessment', None)


def validate(question, value, data):
    from . import owner_scope
    if question is None:
        return
    if (not isinstance(question, dict) or set(question) != set(FIELDS)
            or not all(isinstance(v, str) and v.strip() for v in question.values())
            or not owner_scope.cited(question['reference'], question['quote'], owner_scope.sources(data))
            or value.get('assessment') != 'needs_input' or len(value['questions']) != 1
            or any(c.get('status') in ('fail', 'inconclusive') for c in data.get('recovery_evidence', []))
            or data.get('control_dispute')
            or value.get('verification_blockers') or value.get('case_corrections')
            or any(f['blocking'] for f in value['findings'])
            or any(r.get('finding') == question['finding'] for r in value.get('release_dispositions', []))
            or not any(f['id'] == question['finding'] and f['validity'] == 'CONFIRMED' for f in value['findings'])
            or any(c['status'] not in ('tested', 'source_traced') for c in value['case_results'])
            or any(row['status'] in ('open', 'unverified') for row in value.get('previous_dispositions', []))):
        raise ApiError('invalid_result', 'A release decision requires one reproduced observation, verified cases, '
                       'resolved earlier blockers and one concrete scope question.')


def check_dispositions(rows, value, answers):
    """Account for each explicit deferral against the independently reviewed tree."""
    expected = {a['id'] for a in answers if a['choice'] != 'require'}
    if not expected and rows is None:
        return
    if not isinstance(rows, list) or len(rows) != len(expected):
        raise ApiError('invalid_result', 'Assess every active release deferral on this candidate.')
    findings = {f['id']: f for f in value['findings']}
    for row in rows:
        if not isinstance(row, dict):
            raise ApiError('invalid_result', 'Expected a release disposition.')
        key, status = row.get('decision'), row.get('status')
        finding = findings.get(row.get('finding')) if isinstance(row.get('finding'), str) else None
        if (not isinstance(key, str) or key not in expected or not isinstance(row.get('evidence'), str)
                or not row['evidence'].strip() or status not in ('deferred', 'reopened', 'resolved', 'unverified')
                or (status == 'unverified' and value['assessment'] not in ('incomplete', 'needs_input'))
                or (status in ('deferred', 'reopened') and
                    (not finding or finding['blocking'] != (status == 'reopened')))
                or (status in ('unverified', 'resolved') and row.get('finding') is not None)):
            raise ApiError('invalid_result', 'Link a deferred limitation to an observation, a reopened defect '
                           'to an independently supported blocker, or explain its verified resolution.')
        if status == 'reopened':
            failed = {c['id'] for c in value.get('case_results', []) if c['status'] == 'failed'}
            comparison = any(isinstance(b, dict) and b.get('blocker') == row['finding'] and b.get('kind') == 'regression'
                             and b.get('reproducer') for b in value.get('repair_basis', []))
            failed_case = row.get('failed_case')
            if not (comparison or isinstance(failed_case, str) and failed_case in failed):
                raise ApiError('invalid_result', 'Reopening a maintainer deferral requires a separately reproduced '
                               'supported-caller regression against a pinned revision, or the exact ID of a '
                               'newly failing retained case in failed_case. Repeating the disclosed consequence cannot reopen it.')
        expected.remove(key)


def pause(batch, question, report):
    current = binding(batch)
    key = digest([current, batch['checkpoint']['tree'], question, len(batch.get('release_answers', []))])
    protected = [f"{c['id']} · {c['expected']}" for c in owner_contracts.final_cases(batch)]
    protected.extend(f"{key} · {entry['expected']}" for key, entry in report.get('requirement_history', {}).items())
    pending = dict(question, id=key, tree=batch['checkpoint']['tree'], binding=current, protected=protected)
    batch.update(release_question=pending, recovery_stop=question['question'], error=question['question'], status='paused')
    batch['trace_candidate'] = session_trace.decision('release_question', key=key,
        sources=[session_trace.marked('acceptance_result')], summary=question['question'] + ' ' + question['scope_evidence'])
    emit('progress', message='Owner release decision · ' + question['question'])


def prepare_answer(batch, request):
    question = batch.get('release_question')
    choice, key = request.get('release_choice'), request.get('question_id')
    boundary = request.get('release_boundary')
    if (choice not in ('require', 'defer', 'boundary') or not isinstance(key, str)
            or (choice == 'boundary' and not (isinstance(boundary, str) and boundary.strip()))
            or (choice != 'boundary' and boundary is not None)):
        raise ApiError('invalid_request', 'Choose require, defer, or boundary with explicit boundary text.')
    old = next((a for a in decisions(batch) if a['id'] == key), None)
    if old and old['choice'] == choice and old.get('release_boundary') == boundary:
        return None
    if not question or question['id'] != key or question['binding'] != binding(batch):
        raise ApiError('stale_decision', 'The release question or its requirements changed. Read the current batch.')
    record = dict(question, choice=choice)
    if boundary:
        record['release_boundary'] = boundary
    return record


def apply_answer(batch, record):
    key, choice = record['id'], record['choice']
    batch.setdefault('release_answers', []).append(record)
    del batch['release_question']
    batch.pop('recovery_stop', None)
    batch.pop('error', None)
    # Keep protected checks and charged time. A new review must establish the
    # verdict under the updated contract before another repair can be authorized.
    reopen_review(batch)
    batch['trace_candidate'] = session_trace.decision('release_' + choice, sources=[batch.get('trace_candidate')],
        key=key, summary=(record.get('release_boundary') or record['behavior']) + ' · ' +
        (record['fix_effect'] if choice == 'require' else record['defer_effect']))
