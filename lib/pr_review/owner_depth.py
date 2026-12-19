"""Owner discovery and verification policy, separate from model reasoning effort."""
from .common import ApiError, digest


FROZEN_SCOPE = (
    "Respect settled decisions and accepted design choices. Ask only about new obligations "
    "introduced by repairs since repair_comparison.previous_tree (otherwise review_assignment.tree). "
    "Verify frozen defects and actual regressions. Unrelated improvements are advisory.\n"
)


VERIFICATION = """The assignment in review_assignment is closed. Use repair_basis.target as follows.
For an original failing input use its exact defect ID, cite its original reference and link its
requirement as continued (regression if previously resolved). For a newly failed supplied case use
case/ followed by its exact ID. Use repository_check only for a check required before the repair.
Identify where the repository requires it in the finding evidence. Put the same command, setup
and failure result in reproducer and one entry of checks. A reviewer-created probe or new test
cannot establish this obligation. Follow the configured testing limits. For a demonstrated
repair regression use regression, kind regression and the full repair_comparison.previous_tree as
reference. Show the same supported input passing before and failing now, using the repair diff or
compared results. For an unresolved earlier repair regression retain its comparison and prior ID.
A shared quote or requirement ID alone never brings a different input into the assignment.

Record confirmed defects outside this assignment as nonblocking findings. In deferred_findings
link each such finding by its ID and give expected and observed behavior, self-contained reproduction
steps or source trace, and source locations. Use [] when none apply. Keep suggestions and speculative
risks in ordinary observations. Assess outcomes and readiness against the assignment alone.
"""


def bounded(batch):
    return batch.get('review_depth') in ('low', 'medium')


def phase(batch):
    if not bounded(batch):
        return 'exploration'
    return 'verification' if 'review_assignment' in batch else 'discovery'


def scope(assignment):
    if assignment:
        return 'Independently verify the frozen assignment and inspect the repair for regressions.'
    return 'Check the selected feedback, approved criteria and supplied cases together. Consolidate supported defects.'


def guidance(depth, assignment, allowance):
    if assignment:
        return (
            'Verification only. Check each frozen defect on this candidate using its original input or '
            'equivalent evidence, even if previously resolved. Check all retained cases and required repository '
            'checks. Inspect the repair diff for regressions. Do not search for additional inputs. A different '
            'input under the same requirement is a separate example. Report incidental pre-existing defects '
            'outside the assignment as nonblocking follow-ups, without asking a release question. '
            'Only an actual failed assigned check or a demonstrated repair regression can block.'
        )
    if depth == 'low':
        return 'Stay within the supplied assignment and required checks. Do not invent additional input scenarios.'
    if not allowance:
        return ('Adjudicate the supplied reports. Reproduce relevant findings without exploring additional '
                'inputs. Skipped or inconclusive discretionary probes never block required verification.')
    return (
        f'Discovery. Try up to {allowance} optional input scenario(s) testing distinct material risks '
        'within the selected requirements. Report related failures together. Optional probes need no '
        'case results. Skipped or inconclusive optional exploration never blocks required verification.'
    )


def freeze(batch, cases, keys, value):
    """The first substantive independent assessment fixes the scope across all later trees."""
    if (not bounded(batch) or 'review_assignment' in batch
            or value['assessment'] not in ('passed', 'changes_requested')):
        return
    review = batch['final_review_rounds'][-1]
    defects = {}
    for requirement in review['requirements']:
        for source in requirement['sources']:
            key = f"R{review['round']}-{source['blocker']}"
            # The full reproduction stays in the requirement history. Do not send
            # another copy of each scratch script to every reviewer and synthesis.
            defects[key] = dict(requirement=requirement['id'], expected=requirement['expected'],
                                reference=source['reference'], scenario=source['scenario'])
    batch['review_assignment'] = dict(tree=review['tree'], round=review['round'], items=list(keys),
                                      cases=cases, defects=defects)


def extend_schema(schema, assignment, cases):
    """Give each actionable blocker an exact target. Observations never need a target."""
    basis = schema['properties']['repair_basis']['items']
    targets = [*assignment['defects'], *('case/' + case['id'] for case in cases), 'regression', 'repository_check']
    basis['properties']['target'] = {'type': 'string', 'enum': targets}
    basis['required'].append('target')
    fields = ('finding', 'expected', 'observed', 'reproducer', 'locations')
    schema['properties']['deferred_findings'] = {'type': 'array', 'items': {
        'type': 'object', 'additionalProperties': False, 'required': list(fields),
        'properties': {key: {'type': 'string'} for key in fields}}}
    schema['required'].append('deferred_findings')


def check_targets(value, assignment, comparison, prior):
    """Never infer success from a rejected assessment or match a defect by title."""
    groups = {key: row for row in value['requirements'] for key in row['blockers']}
    failed = {'case/' + row['id'] for row in value['case_results'] if row['status'] == 'failed'}
    for basis in value['repair_basis']:
        group = groups[basis['blocker']]
        target = basis.get('target')
        if isinstance(target, str) and target in failed:
            continue
        if target == 'regression' and basis['kind'] == 'regression':
            previous = prior.get(group['prior_id'], {})
            if basis['reference'] == comparison or (group['relationship'] == 'continued' and any(
                    row.get('target') == 'regression' and row['reference'] == basis['reference']
                    for row in previous.get('sources', []))):
                continue
        if target == 'repository_check' and basis.get('reproducer') in value['checks']:
            continue
        defect = assignment['defects'].get(target) if isinstance(target, str) else None
        if (defect and group['prior_id'] == defect['requirement']
                and group['relationship'] in ('continued', 'regression')
                and basis['reference'] == defect['reference']):
            continue
        raise ApiError('invalid_result', 'Verify the exact frozen defect, failed case, failed required check '
                       'or regression against the pre-repair tree. Report a different pre-existing example '
                       'as a nonblocking deferred finding. Reassess the candidate against the assignment.')


def remember_deferred(batch, state, value):
    """Keep local issue material separate from free-form suggestions and repair inputs."""
    findings = {row['id']: row for row in value['findings'] if not row['blocking']
                and row['validity'] in ('CONFIRMED', 'MODIFIED', 'NEW')}
    saved = {item['id'] for item in batch.get('deferred_findings', [])}
    linked = set()
    details_list = value.get('deferred_findings')
    if not isinstance(details_list, list):
        return linked
    for details in details_list:
        if not isinstance(details, dict) or not isinstance(details.get('finding'), str):
            continue
        finding = findings.get(details['finding'])
        if not finding:
            continue
        fields = {k: details[k] for k in ('expected', 'observed', 'reproducer', 'locations')
                  if isinstance(details.get(k), str) and details[k].strip()}
        linked.add(finding['id'])
        identity = digest([batch['id'], fields.get('locations'), fields.get('expected'),
                           fields.get('observed'), fields.get('reproducer') or finding['evidence']])[:16]
        if identity in saved:
            continue
        saved.add(identity)
        batch.setdefault('deferred_findings', []).append(dict(
            id=identity, batch=batch['id'], url=state.get('url'), tree=batch['checkpoint']['tree'],
            title=finding['title'], severity=finding['severity'], evidence=finding['evidence'],
            description=finding['body_md'], reason='Outside the frozen assignment', **fields))
    return linked
