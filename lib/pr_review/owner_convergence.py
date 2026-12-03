"""Track the supported behavior behind Owner final-review blockers across repairs."""
from . import review_history
from .common import ApiError
from .owner_providers import STRINGS, TEXT, obj


def enabled(batch):
    return batch.get('auto_commit') and not batch.get('verify_only') and batch.get('execution_kind') != 'issue_harness'


def schema_fields():
    dispositions = review_history.schema_fields()['previous_dispositions']
    dispositions['items']['properties']['status']['enum'].append('unverified')
    return {
        'requirements': {'type': 'array', 'items': obj({
            'blockers': STRINGS, 'prior_id': {'type': ['string', 'null']},
            'relationship': {'type': 'string', 'enum': ['new', 'continued', 'another_example', 'regression']},
            'expected': TEXT})},
        'previous_dispositions': dispositions,
    }


def prior_rounds(batch, *, tracking, generation=None):
    rounds = batch.get('final_review_rounds', [])
    if rounds and rounds[-1]['tree'] == batch['checkpoint']['tree']:
        if tracking and ('requirements' not in rounds[-1] or rounds[-1].get('generation') != generation):
            # A requested reassessment, changed contract or upgraded session must answer the saved rejection.
            return rounds
        return rounds[:-1]
    return rounds


def history(rounds):
    entries = {}
    examples = {}
    for review in rounds:
        if 'requirements' not in review:
            # Older reviews did not classify relationships. Seed from the last such review.
            entries = {}
            examples = {}
            rows = [dict(id=f"R{review['round']}-{f['id']}", expected=f['title'], relationship='new',
                         evidence=f['evidence'], sources=[]) for f in review['findings'] if f['blocking']]
        else:
            rows = review['requirements']
        open_before = {key for key, entry in entries.items() if entry['status'] == 'open'}
        for decision in review.get('previous_dispositions', []):
            entry = entries[decision['finding_id']]
            if decision['status'] == 'unverified':
                entry['disposition'] = decision['evidence']
                continue
            entry.update(status=decision['status'], disposition=decision['evidence'])
            if decision['status'] != 'open':
                entry['repairs'] = []
        for row in rows:
            key = row['id']
            entry = entries.setdefault(key, dict(blocking=True, observations=[], repairs=[]))
            entry.update(status='open', expected=row['expected'], sources=row['sources'],
                         relationship=row['relationship'])
            # Retain earlier reproducers even after several more variants arrive.
            # Exact command/trace equality only deduplicates entries within the same requirement.
            seen = examples.setdefault(key, {})
            for basis in row['sources']:
                if reproducer := basis.get('reproducer'):
                    identity = (basis['reference'], reproducer)
                    seen.setdefault(identity, dict(reference=basis['reference'], scenario=basis['scenario'],
                                                   reproducer=reproducer, tree=review['tree']))
            entry['counterexamples'] = list(seen.values())
            observation = dict(tree=review['tree'], finding={'evidence': row['evidence']})
            if not entry['observations']:
                entry['original'] = dict(expected=row['expected'], sources=row['sources'], example=observation)
            entry['observations'] = [*entry['observations'][-1:], observation]
            repair = review.get('checked_repair')
            if repair and key in open_before:
                entry['repairs'] = [*entry['repairs'][-1:], repair]
    return entries


def validate(value, prior):
    rows = value.get('requirements')
    if not isinstance(rows, list):
        raise ApiError('invalid_result', 'Group the blocking findings by supported requirement.')
    findings = {f['id']: f for f in value['findings'] if f['blocking']}
    used, groups, links = set(), [], []
    for row in rows:
        if (not isinstance(row, dict) or set(row) != {'blockers', 'prior_id', 'relationship', 'expected'}
                or not isinstance(row['expected'], str) or not row['expected'].strip()):
            raise ApiError('invalid_result', 'Each requirement needs its expected observable behavior and lineage.')
        ids = row['blockers']
        if (not isinstance(ids, list) or not ids or any(not isinstance(i, str) or i not in findings for i in ids)
                or len(set(ids)) != len(ids) or used.intersection(ids)):
            raise ApiError('invalid_result', 'Assign each blocking finding to one requirement.')
        used.update(ids)
        previous, relation = row['prior_id'], row['relationship']
        if (relation not in ('new', 'continued', 'another_example', 'regression')
                or (relation == 'new' and previous is not None)
                or (relation in ('continued', 'another_example') and
                    (not isinstance(previous, str) or prior.get(previous, {}).get('status') != 'open'))):
            raise ApiError('invalid_result', 'Link recurring requirements to an open ID and identify regressions explicitly.')
        evidence = '\n'.join(findings[i]['evidence'] for i in ids)[:2000]
        groups.append(dict(id=ids[0], blocking=True, evidence=evidence))
        links.append(dict(local_id=ids[0], prior_id=previous))
    if used != findings.keys():
        raise ApiError('invalid_result', 'Assign every blocker to a supported requirement.')
    decisions = value.get('previous_dispositions')
    if not isinstance(decisions, list):
        raise ApiError('invalid_result', 'Record the disposition of each previously open requirement.')
    pending = set()
    checked = []
    for decision in decisions:
        if not isinstance(decision, dict) or decision.get('status') != 'unverified':
            checked.append(decision)
            continue
        key = decision.get('finding_id')
        if (value.get('assessment') not in ('incomplete', 'needs_input') or not isinstance(key, str)
                or key in pending or key not in prior or prior[key]['status'] != 'open'
                or set(decision) != {'finding_id', 'status', 'reason', 'evidence'}
                or not all(isinstance(decision[k], str) and decision[k].strip() for k in ('reason', 'evidence'))):
            raise ApiError('invalid_result', 'Only an incomplete review can leave a named open requirement unverified.')
        pending.add(key)
    review_history.validate(dict(findings=groups, finding_lineage=links, previous_dispositions=checked),
                            {'findings': {k: v for k, v in prior.items() if k not in pending}})


def record(batch, review, value, previous):
    findings = {f['id']: f for f in value['findings']}
    basis = {row['blocker']: row for row in value['repair_basis']}
    review['requirements'] = [dict(
        id=row['prior_id'] or f"R{review['round']}-{row['blockers'][0]}",
        expected=row['expected'], relationship=row['relationship'],
        evidence='\n'.join(findings[i]['evidence'] for i in row['blockers'])[:2000],
        sources=[basis[i] for i in row['blockers']]) for row in value['requirements']]
    review['previous_dispositions'] = value['previous_dispositions']
    if not previous or previous['tree'] == review['tree']:
        return
    attempts = batch.get('attempts', [])
    for index in range(len(attempts) - 1, previous.get('attempt_count', 0) - 1, -1):
        attempt = attempts[index]
        if attempt.get('role') != 'fix' or attempt.get('after', {}).get('tree') != review['tree']:
            continue
        if 'attempt_count' not in previous and attempt.get('before', {}).get('tree') != previous['tree']:
            break
        result = attempt.get('result')
        if (attempt.get('status') != 'complete' or not isinstance(result, dict)
                or attempt.get('before', {}).get('tree') == review['tree']
                or any(row['status'] == 'clarify' for row in result.get('outcomes', []))):
            break
        ep = batch.get('supervision', {})
        cases = result.get('case_results', [])
        checks = result.get('checks', [])
        checked = result.get('complete') and not result.get('blocking') and (
            checks or any(row['status'] == 'tested' for row in cases)) and all(
            row['status'] in ('tested', 'source_traced') for row in cases)
        if ep.get('checked_fixer_tree') == review['tree']:
            checks = [ep['controls'][k]['name'] for k in ep['required_pass']]
            checked = bool(checks)
        if checked:
            review['checked_repair'] = dict(attempt=index + 1, tree=review['tree'], approach=result['summary'], checks=checks)
        break


def compare_repairs(entries):
    """Select paired checks when repeated repairs or related obligations could trade failures."""
    active = [entry for entry in entries.values() if entry['status'] == 'open']
    if any(entry.get('repairs') or len(entry.get('counterexamples', [])) > 1 for entry in active):
        return True
    # A new ID may expose the opposite failure under the same source. The
    # shared reference justifies a comparison, never a shared disposition.
    references = set()
    for entry in sorted(entries.values(), key=lambda e: e['status'] == 'open'):
        current = {row['reference'] for row in entry.get('sources', [])}
        if entry['status'] == 'open' and current.intersection(references):
            return True
        references.update(current)
    return False


def strategy(entries, rounds, blockers):
    redirect = {}
    recent = rounds[-2:]
    recurring_examples = set()
    if (len(recent) == 2 and recent[0]['tree'] != recent[1]['tree']
            and all(r.get('checked_repair', {}).get('tree') == r['tree'] for r in recent)):
        previous, current = ({row['id'] for row in r.get('requirements', [])
                              if row['relationship'] == 'another_example'} for r in recent)
        recurring_examples = previous & current
    for requirement in rounds[-1]['requirements']:
        key = requirement['id']
        entry = entries[key]
        if len(entry['repairs']) >= 2:
            redirect[key] = dict(expected=entry['expected'], previous_repairs=entry['repairs'][-2:],
                                 coverage=[blockers[row['blocker']] for row in requirement['sources']])
            if key in recurring_examples:
                redirect[key]['check_nearby_case'] = True
    return redirect
