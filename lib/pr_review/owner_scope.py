"""Evidence required before a standalone Owner review can authorize more work."""
import json
from pathlib import PurePosixPath

from .common import ApiError, digest, require_text
from .owner_state import feedback_body

POLICY = (
    "Use repair_scope as the original authority. Authorize a repair only for selected feedback, "
    "an explicit original PR or approved-plan requirement, or a regression in established supported use. "
    "For each actionable blocker supply exactly one repair_basis entry. In task checks, use an empty "
    "array for incomplete verification, including environmental limitations. Use blocker (finding ID in synthesis, exact "
    "blocking string in task review), kind, reference (feedback key, pr, plan, or full comparison revision), "
    "source (quote the original PR/plan for a requirement, or identify the specific caller or feedback), "
    "scenario and observed or source-traced impact. "
    "A new test, implementation choice or documentation promise made during repair cannot authorize itself. "
    "Report optional improvements as nonblocking observations. Use a clarification when a material consequence "
    "requires a product decision. If a necessary original reference is unavailable, identify the gap. "
    "Consider simplifying the repair that created the obligation. "
    "For each blocker, put self-contained reproduction steps in repair_basis.reproducer: include "
    "setup, the exact focused command and fixture name or literal minimal scratch script, expected and observed "
    "results. For a source-traced blocker, name the files, symbols and steps to trace instead. "
    "Avoid references that require a temporary scratch file after this call. "
    "At each review, check the supported operating scenario against the selected feedback, including subsequent "
    "owner clarifications. Before authorizing more edits, name the smallest decisive check. An unsupported "
    "hypothetical edge case belongs in observations. For feedback blockers, use one verbatim excerpt from the "
    "referenced comment as the entire source field. Put explanations and other references in scenario or impact. "
    "If a generated case expectation conflicts with those sources, report the case as failed under its old definition "
    "and propose a case_corrections entry with the case ID, corrected expected behavior, rationale and verbatim "
    "citations (reference is a selected feedback key, pr or plan). Preserve the scenario and intent. "
    "Cite all relevant sides of the conflict. Use [] when no correction is needed. Never rewrite an expectation "
    "just because the implementation fails it. For a correction alone use incomplete with no clarification. "
    "On recheck, independently compare the revised expectation with the cited sources and verify the candidate. "
    "Apply repair_scope.scope_answers only to the stated questions. Cite the answer ID and verbatim text "
    "as a requirement when relevant. An answer cannot waive established requirements or regressions. "
    "Resolve technical choices using the original requirements and established behavior. When those allow a "
    "conservative choice, preserve user data and recoverability, state the choice and verify it. Ask for a decision "
    "only when product outcomes or consequential changes to operational scope remain unresolved.\n"
)


DIRECT_FIX_POLICY = (
    "For direct_fix_path, give the repository-relative source file for a local repair only if the probe "
    "establishes a new, actionable defect and a fix can preserve the retained expectations. Use null when "
    "a previous repair failed the same probe, evidence is incomplete, or choosing an approach needs planning. "
)


def pending(batch):
    return next((t['scope_question'] for t in [batch, *batch.get('tasks', [])] if t.get('scope_question')), None)


def _authority(batch, target):
    keys = batch['fingerprints'] if target is batch else target['items']
    return digest([batch['id'], target.get('id'), target.get('expected'), batch.get('repair_scope'),
                   {k: batch['fingerprints'].get(k) for k in keys}])


def pause(batch, target, question, *, implementation=False):
    """Pin the decision to the candidate before independent siblings can advance."""
    tree = batch['checkpoint']['tree']
    record = dict(question=question, tree=tree, binding=_authority(batch, target),
                  task=None if target is batch else target['id'], implementation=implementation)
    # Only the original combined allocation can continue, and only on its rejected tree.
    if (implementation and target is batch and tree == batch.get('review_tree')
            and batch.get('repairs') == 1 and not batch.get('continuation_used')):
        record['continuable'] = True
    record['id'] = digest([record, len(batch.get('scope_answers', []))])
    target.update(scope_question=record, recovery_stop=question)
    batch.pop('recovery_planning', None)
    if target is batch:
        batch.pop('combined_repair_pending', None)
        batch.update(status='paused', error=question)
    else:
        target['status'] = 'needs_attention'
    return False


def prepare_answer(batch, request):
    if 'release_choice' in request or 'release_boundary' in request:
        raise ApiError('invalid_request', 'Answer only one kind of question at a time.')
    answer = require_text(request['scope_answer'], 'scope_answer').strip()
    key = request.get('question_id')
    old = next((a for a in batch.get('scope_answers', []) if a['id'] == key), None)
    if old and old['answer'] == answer:
        return None
    target = next((t for t in [batch, *batch['tasks']] if t.get('scope_question', {}).get('id') == key), None)
    if not key or not target or batch['status'] not in ('paused', 'interrupted'):
        raise ApiError('stale_decision', 'Read the pending scope question before answering.')
    question = target['scope_question']
    candidate = target.get('held_checkpoint') or batch['checkpoint']
    if question['binding'] != _authority(batch, target) or question['tree'] != candidate['tree']:
        raise ApiError('stale_decision', 'The scope question or its candidate changed.')
    return target, dict(question, answer=answer)


def resolve(batch, target, answer=None):
    from .owner_release import reopen_review
    question = target.pop('scope_question')
    if answer:
        batch.setdefault('scope_answers', []).append(answer)
        # A decision is not evidence that the actual edit passed the supervisor's controls.
        if target.get('supervision', {}).get('phase') != 'gate':
            reopen_review(target)
        if target is not batch:
            target['status'] = ('queued' if question['implementation'] or question['tree'] != batch['checkpoint']['tree']
                                else 'reviewing')
            target.pop('held_checkpoint', None)
            target.pop('fixer_session', None)
    if question.get('continuable') and question['tree'] == batch['checkpoint']['tree']:
        batch['combined_continuation'] = question['tree']
    target.pop('recovery_stop', None)
    batch.pop('recovery_stop', None)
    batch.pop('error', None)


def active_answers(batch, task_id=None):
    if not batch.get('scope_answers') or batch.get('discussion_stale'):
        return []
    targets = {t['id']: t for t in batch.get('tasks', []) if t['status'] != 'skipped'}
    targets[None] = batch
    return [a for a in batch['scope_answers'] if a['task'] in targets
            and (task_id is None or a['task'] in (None, task_id))
            and a['binding'] == _authority(batch, targets[a['task']])]


def contract(batch, task_id=None):
    from .owner_release import decisions
    scope = batch.get('repair_scope', {'version': 1, 'baseline': batch['baseline']})
    answers = decisions(batch, task_id)
    if answers:
        scope = dict(scope, decisions=answers)
    if local := active_answers(batch, task_id):
        scope = dict(scope, scope_answers=local)
    return scope


def remember_observations(batch, report):
    # A subsequent passing review need not repeat an earlier optional finding.
    if report.get('observations'):
        earlier = batch.get('scope_observations', [])
        batch['scope_observations'] = list(dict.fromkeys([*earlier, *report['observations']]))


def extend_schema(schema, *, task_check=False):
    text = {'type': 'string'}
    fields = {k: text for k in ('blocker', 'reference', 'source', 'scenario', 'impact', 'reproducer')}
    if task_check:
        fields['direct_fix_path'] = {'type': ['string', 'null']}
    fields['kind'] = {'type': 'string', 'enum': ['feedback', 'requirement', 'regression']}
    schema['properties']['repair_basis'] = {'type': 'array', 'items': {
        'type': 'object', 'properties': fields, 'required': list(fields), 'additionalProperties': False}}
    schema['required'].append('repair_basis')
    citation = {'reference': text, 'quote': text}
    correction = {'id': text, 'expected': text, 'rationale': text, 'citations': {'type': 'array', 'items': {
        'type': 'object', 'properties': citation, 'required': list(citation), 'additionalProperties': False}}}
    schema['properties']['case_corrections'] = {'type': 'array', 'items': {
        'type': 'object', 'properties': correction, 'required': list(correction), 'additionalProperties': False}}
    schema['required'].append('case_corrections')
    return schema


def validate(rows, blockers, scope, keys, *, require_reproducer=False):
    def invalid(message):
        raise ApiError('invalid_result', 'Invalid repair_basis: ' + message, repair_scope=True)

    if not isinstance(blockers, list) or not all(isinstance(b, str) for b in blockers):
        invalid('expected a list of blocker identifiers')
    if not isinstance(rows, list) or len(rows) != len(blockers):
        invalid('supply one entry for each blocker')
    references = {'feedback': set(keys),
                  'regression': {scope.get(k) for k in ('baseline', 'base', 'head')},
                  'requirement': {k for k in ('pr', 'plan') if scope.get(k)}}
    references['regression'].update(scope.get('comparison_trees', []))
    required = {a['id']: a['behavior'] for a in scope.get('decisions', []) if a['choice'] == 'require'}
    required.update({a['id']: a['answer'] for a in scope.get('scope_answers', [])})
    references['requirement'].update(required)
    seen = set()
    for row in rows:
        fields = ('kind', 'blocker', 'reference', 'source', 'scenario', 'impact')
        if not isinstance(row, dict) or any(not isinstance(row.get(k), str) or not row[k].strip() for k in fields):
            invalid('include the basis kind, blocker, reference, source, scenario and impact')
        if require_reproducer and (not isinstance(row.get('reproducer'), str) or not row['reproducer'].strip()):
            invalid('supply replayable steps or a source trace for each blocker')
        if row['reference'] not in references.get(row['kind'], set()) or row['blocker'] in seen:
            invalid(f"unknown reference or duplicate blocker for {row['blocker']}")
        if row['kind'] == 'requirement':
            original = required.get(row['reference']) or scope[row['reference']]
            text = original if isinstance(original, str) else json.dumps(original, ensure_ascii=False)
            if row['source'] not in text:
                invalid('quote the original requirement in source')
        seen.add(row['blocker'])
    if seen != set(blockers):
        invalid('entries must identify exactly the blocking findings')


def sources(data):
    """Only original requirement text is eligible to authorize a correction."""
    refs = {item['key']: [feedback_body(c['body']) for c in item.get('comments', [])
                          if c.get('body') and not c.get('system')]
            for item in data['feedback']}
    scope = data.get('repair_scope', {})
    refs.update({a['id']: [a['behavior']] for a in scope.get('decisions', []) if a['choice'] == 'require'})
    refs.update({a['id']: [a['answer']] for a in scope.get('scope_answers', [])})
    if isinstance(scope.get('pr'), str):
        refs['pr'] = [scope['pr']]
    plan = data.get('approved_issue_plan') or scope.get('plan')
    if isinstance(plan, str):
        refs['plan'] = [plan]
    elif isinstance(plan, dict):
        # Use the approved document, excluding run metadata and implementation reports.
        spec = plan.get('plan', plan)
        if isinstance(spec, dict):
            refs['plan'] = [v for k, v in spec.items() if k in ('document', 'markdown', 'body') and isinstance(v, str)]
    return refs


def cited(reference, quote, refs):
    return isinstance(quote, str) and bool(quote.strip()) and any(quote in body for body in refs.get(reference, []))


def check_repeat_scope(rows, data):
    if data.get('scope_check'):
        refs = sources(data)
        invalid = [row['blocker'] for row in rows or [] if row['kind'] == 'feedback'
                   and not cited(row['reference'], row['source'], refs)]
        if invalid:
            raise ApiError('invalid_result', 'Repeated repair needs a verbatim supporting feedback quote for '
                           + ', '.join(invalid) + '. Record unsupported concerns as observations.',
                           repair_scope=True, invalid_feedback_citations=invalid)


def located_repair(session, tree, rows, blockers, data):
    """Use only fully attributed, independently replayable blockers on tracked source."""
    try:
        validate(rows, blockers, data['repair_scope'], [item['key'] for item in data['feedback']], require_reproducer=True)
    except ApiError:
        return False
    refs = sources(data)
    for row in rows:
        if not cited(row['reference'], row['source'], refs):
            return False
        name = row.get('direct_fix_path')
        if not isinstance(name, str) or not name.strip() or '\0' in name:
            return False
        path = PurePosixPath(name)
        if path.is_absolute() or '..' in path.parts or str(path) != name:
            return False
        result = session.repo.git('--literal-pathspecs', 'ls-tree', '--full-tree', '-z', tree, '--', name, check=False)
        metadata, _, listed = result.stdout.partition('\t')
        if result.returncode or listed != name + '\0' or not metadata.startswith(('100644 blob ', '100755 blob ')):
            return False
    return True
