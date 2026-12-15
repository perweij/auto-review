"""Read one persisted issue review. Print a shadow-review packet or compare an assessment."""
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / 'lib'))
from pr_review import specification


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read_round(owner_file, round_id):
    owner = json.loads(owner_file.read_bytes())
    for batch in reversed(owner['batches']):
        if batch.get('execution_kind') != 'issue_harness':
            continue
        history = batch.get('review_history', {})
        for record in reversed(history.get('rounds', [])):
            if round_id is None or record['id'] == round_id:
                return owner, batch, record
    raise ValueError('No matching issue review round in this Owner session.')


def review_packet(record, *, contract=None, sources=None):
    artifact = Path(record['artifact'])
    data = artifact.read_bytes()
    if digest(data) != record['artifact_hash'] or json.loads(data) != record['raw']:
        raise ValueError('Saved review and original synthesis artifact do not match.')
    # This is the specification presented to this review, including historical revisions.
    directory = artifact.parent.parent
    manifest = json.loads((directory / 'manifest.json').read_bytes())
    if any(manifest['candidate'][key] != record['candidate'][key] for key in ('sha', 'tree', 'baseline')):
        raise ValueError('The review checkout does not match the ledger candidate.')
    context = json.loads((directory / 'context/approved_specification.json').read_bytes())
    feedback = json.loads((directory / 'context/selected_feedback.json').read_bytes())
    plans = [item['source']['plan'] for item in feedback if item['kind'] == 'issue_plan']
    identity = specification.description(context['document'])
    if (len(plans) != 1 or plans[0]['revision'] != context['revision']
            or plans[0]['digest'] != identity['digest'] or identity['sha256'] != context['sha256']):
        raise ValueError('Specification does not match the approved plan in the review context.')
    review = record.get('projected', record['raw'])
    observations = {}
    for finding in review['findings']:
        observations['finding/' + finding['id']] = {
            k: finding[k] for k in ('title', 'source', 'evidence', 'body_md')}
    for kind, values in [('verification', review.get('verification_blockers', [])),
                         ('question', review.get('questions', [])),
                         ('case', [c for c in review.get('case_results', [])
                                   if c['status'] in ('failed', 'unavailable')])]:
        for index, value in enumerate(values, 1):
            observations[f'{kind}/{index}'] = value
    packet = {'version': 1, 'round': record['id'], 'candidate': record['candidate']['tree'],
              'base': record['candidate']['baseline'], 'specification': context,
              'checks': review['checks'], 'outcomes': review['outcomes'],
              'cases': review.get('case_results', []), 'observations': observations,
              'regression_basis': record['raw'].get('regression_basis', [])}
    if 'projected' in record:
        packet['projection_hash'] = digest(json.dumps(review, sort_keys=True).encode())
        packet['adjudication_evidence'] = [
            decision for request in record.get('adjudications', {}).values() if request.get('applied')
            for decision in request['response']['decisions']]
    if contract is not None:
        packet['evaluation_contract'] = {'sha256': digest(contract), 'text': contract.decode(),
                                        'provenance': 'Evaluation rubric. Check against the approved specification.'}
    if sources:
        packet['candidate_files'] = sources
    packet['binding'] = digest(json.dumps(packet, sort_keys=True, ensure_ascii=False).encode())
    return packet


ROUTES = {'requirement', 'regression', 'scope', 'follow_up', 'verify', 'handoff', 'deployment', 'resolved', 'adjudicate'}


def compare(packet, assessment, batch, record):
    if assessment['binding'] != packet['binding']:
        raise ValueError('Assessment belongs to different review inputs.')
    rows = assessment['observations']
    if not isinstance(rows, dict) or rows.keys() != packet['observations'].keys():
        raise ValueError('Assess every observation in the packet exactly once.')
    routes = {}
    for key, row in rows.items():
        route = row['route']
        if route not in ROUTES or not row['reason'].strip():
            raise ValueError(f'{key}: missing route or reason.')
        if route in {'requirement', 'handoff', 'deployment'}:
            quote = row.get('clause', '')
            if not quote.strip() or quote not in packet['specification']['document']:
                raise ValueError(f'{key}: cite an exact approved clause.')
        if route in {'requirement', 'regression'}:
            if not all(row.get(field, '').strip() for field in ('scenario', 'expected', 'observed', 'witness')):
                raise ValueError(f'{key}: a repair needs a supported scenario and an evidenced failure.')
        if route == 'regression' and (row.get('baseline') != packet['base'] or not row.get('base_evidence', '').strip()):
            raise ValueError(f'{key}: provide evidence against the pinned baseline.')
        if route == 'scope' and not row.get('question', '').strip():
            raise ValueError(f'{key}: give the owner a concrete question.')
        routes.setdefault(route, []).append(key)

    coverage = assessment['implementation_evidence']
    if coverage not in ('sufficient', 'missing') or not assessment['coverage_reason'].strip():
        raise ValueError('Assess the coverage of the available implementation evidence.')
    repairs = routes.get('requirement', []) + routes.get('regression', [])
    actionable = []
    for key in repairs:
        dependency = rows[key].get('depends_on')
        if dependency is None:
            actionable.append(key)
        elif dependency not in routes.get('scope', []):
            raise ValueError(f'{key}: repair dependency must reference an open scope question.')
    if actionable:
        proposed = 'repair'
    elif 'scope' in routes:
        proposed = 'owner_decision'
    elif 'adjudicate' in routes:
        proposed = 'adjudicate'
    elif 'verify' in routes or coverage == 'missing':
        proposed = 'verify'
    elif 'handoff' in routes:
        proposed = 'prepare_handoff'
    else:
        proposed = 'end_repairs'

    review = record.get('projected', record['raw'])
    cycles = batch['review_history']['cycles']
    allocated = [c['id'] for c in cycles if c['origin'] == record['id']]
    return {'version': 1, 'round': record['id'], 'candidate': packet['candidate'], 'binding': packet['binding'],
            'recorded_assessment': review['assessment'], 'recorded_complete': record['completed'],
            'recorded_blocking_findings': [f['id'] for f in review['findings'] if f['blocking']],
            'allocated_cycles': allocated, 'proposed_action': proposed, 'repair_now': actionable,
            'routes': routes, 'assessment': assessment}


def candidate_sources(repo, tree, paths):
    sources = {}
    for path in paths:
        relative = PurePosixPath(path)
        if relative.is_absolute() or '..' in relative.parts or str(relative) != path:
            raise ValueError(f'Expected a repository-relative candidate file: {path}')
        data = subprocess.check_output(['git', '--git-dir', repo, 'cat-file', 'blob', f'{tree}:{path}'])
        sources[path] = {'sha256': digest(data), 'text': data.decode()}
    return sources


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('owner_session', type=Path, help='Owner session.json containing issue_harness batches')
    parser.add_argument('--round', help='exact review round ID (default: latest persisted issue review)')
    parser.add_argument('--assessment', type=Path, help='compare an independent JSON assessment of this packet')
    parser.add_argument('--contract', type=Path, help='include the frozen evaluation contract alongside the approved plan')
    parser.add_argument('--source', action='append', default=[], help='include a named text fixture from the exact candidate tree')
    args = parser.parse_args()
    owner, batch, record = read_round(args.owner_session, args.round)
    sources = candidate_sources(owner['git_common_dir'], record['candidate']['tree'], args.source) if args.source else {}
    packet = review_packet(record, contract=args.contract.read_bytes() if args.contract else None, sources=sources)
    result = packet if args.assessment is None else compare(
        packet, json.loads(args.assessment.read_bytes(), object_pairs_hook=unique_fields), batch, record)
    print(json.dumps(result, indent=2, ensure_ascii=False))


def unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError('Duplicate field in shadow assessment.')
    return fields

if __name__ == '__main__':
    try:
        main()
    except (OSError, KeyError, TypeError, ValueError, AttributeError, subprocess.CalledProcessError) as error:
        sys.exit(f'Shadow comparison unavailable: {error}')
