"""Read-only projection of an issue's saved Owner acceptance review."""
from pathlib import Path

from . import issue_settings, review_history, specification, validation
from .common import ApiError, digest
from .storage import hash_file


def binding(batch, plan):
    """Pin the snapshot observed by the coordinator before releasing the Owner lock."""
    return dict(batch=batch['id'], revision=plan['revision'], digest=plan['digest'],
                baseline=batch['baseline'], tree=batch['checkpoint']['tree'],
                round=batch.get('review_round'), ledger_revision=batch['review_history']['revision'])


def reports(path, state, issue_url):
    result = []
    local = path / 'reports' / 'session.md'
    if local.is_file() and local.resolve().is_relative_to(path.resolve()):
        result.append(dict(path=str(local)))
    for key, action in state.get('actions', {}).items():
        if key.startswith('session-report:') and action.get('status') == 'complete':
            receipt = action.get('receipt')
            number = receipt.get('id') if isinstance(receipt, dict) else None
            if type(number) is int and number > 0:
                result.append(dict(url=f'{issue_url}#issuecomment-{number}'))
    return result


def stale(reason):
    raise ApiError('stale', reason)


def incomplete(reason):
    raise ApiError('incomplete', reason)


def select_batch(state, plan, owner, root):
    approval = state.get('approval') or {}
    item = specification.issue_item(owner)
    if not plan or not item or not approval:
        incomplete('The approved specification or its Owner copy is unavailable.')
    source = item['source']
    identity = (plan['revision'], specification.fingerprint(plan['body']))
    if (item['key'] != state.get('issue_item') or source['workflow'] != state['id']
            or source['plan']['body'] != plan['body']
            or (source['plan']['revision'], source['plan'].get('digest', identity[1])) != identity
            or (approval.get('revision'), approval.get('digest')) != identity):
        stale('The issue and Owner no longer agree on the approved specification.')
    # specification.handoff can materialize legacy files. Inspection must never do that.
    location = source.get('specification')
    if location:
        copy = Path(location['path']).resolve()
        if (not copy.is_relative_to(root) or (location['revision'], location['digest']) != identity
                or specification.read(copy, location) != plan['body']):
            stale('The Owner specification copy differs from the approved version.')

    pinned = state.get('review_binding')
    batches = [b for b in owner['batches'] if b.get('execution_kind') == 'issue_harness']
    if pinned:
        batches = [b for b in batches if b['id'] == pinned['batch']]
        if not batches:
            stale('The recorded Owner batch is no longer available.')
    elif len(batches) != 1 or item['key'] not in batches[0]['items']:
        incomplete('No unique Owner batch is linked to this specification.')
    if len(batches) != 1:
        incomplete('The Owner batch identity is ambiguous.')
    batch = batches[0]
    if not review_history.enabled(batch):
        incomplete('This batch predates the review ledger.')
    if pinned and binding(batch, state['plan']) != pinned:
        stale('The saved batch, specification or candidate has changed since the issue stopped.')
    feedback = {i['key']: i['fingerprint'] for i in owner['feedback'] if not i.get('missing')}
    if batch.get('discussion_stale') or any(feedback.get(k) != batch['fingerprints'][k] for k in batch['items']):
        stale('The feedback reviewed in this batch has changed.')
    return batch


def current_round(batch, history, root):
    if not history['rounds'] or not batch.get('review_round'):
        incomplete('No acceptance review has been recorded for this batch.')
    latest = history['rounds'][-1]
    candidate = latest['candidate']
    tree = batch['checkpoint']['tree']
    if (latest['id'] != batch['review_round'] or candidate['tree'] != tree
            or candidate['baseline'] != batch['baseline'] or batch.get('harness_candidate_tree', tree) != tree
            or any(batch[k].get('round') != latest['id'] for k in ('review_stop', 'review_decision') if batch.get(k))):
        stale('The last acceptance review belongs to a different candidate or round.')
    attempt = next((a for a in reversed(batch['attempts']) if a.get('kind') == 'review_engine'), None)
    if attempt:
        if attempt.get('candidate') != candidate:
            stale('The most recent review attempt targets another candidate.')
        if attempt.get('result') != latest['artifact'] or attempt['status'] in ('failed', 'running', 'interrupted'):
            incomplete('The most recent acceptance attempt has no confirmed result.')
    artifact = Path(latest['artifact']).resolve()
    if not artifact.is_relative_to(root) or not artifact.is_file():
        incomplete('The saved acceptance artifact is unavailable.')
    if hash_file(artifact) != latest['artifact_hash']:
        stale('The saved acceptance artifact has changed.')
    return latest


def finding_rows(history, latest):
    """Preserve ledger order and stable IDs, including decisions with no new observation."""
    rounds = {}
    decisions = {}
    expected = set()
    for index, record in enumerate(history['rounds'], 1):
        if record['id'] != digest([record['candidate'], record['raw'], record['input_key']]):
            stale('A review round no longer matches its saved candidate and result.')
        findings = record['raw']['findings']
        ids = validation.findings(findings, new=True, optional=('severity', 'source'), publication=False)
        if ids is None or any(not validation.text(f.get('source')) for f in findings):
            incomplete('A saved finding is unreadable.')
        expected.update((record['id'], local, record['lineage'][local]) for local in ids)
        rounds[record['id']] = (index, record)
        for row in record['raw']['previous_dispositions']:
            decisions[record['id'], row['finding_id']] = (index, dict(row, round=record['id']))
        for key, saved in record.get('adjudications', {}).items():
            if saved.get('applied'):
                request = saved['request']
                if (key != digest(request) or request['round'] != record['id']
                        or request['candidate'] != record['candidate'] or request['raw_artifact'] != record['artifact_hash']):
                    stale('An adjudication belongs to a different review.')
                for row in saved['response']['decisions']:
                    decisions[key, row['finding_id']] = (index, dict(row, adjudication=key))

    rows = []
    for key, entry in history['findings'].items():
        events = []
        disputed = key in latest['disputes'] and not latest.get('projected')
        for observation in entry['observations']:
            index, record = rounds[observation['round']]
            finding = observation['finding']
            if (observation['candidate'] != record['candidate'] or record['lineage'][finding['id']] != key
                    or finding not in record['raw']['findings']):
                stale('A finding no longer matches its recorded review round.')
            expected.remove((record['id'], finding['id'], key))
            events.append(dict(kind='observation', round=index, cycle=record['cycle'],
                               tree=record['candidate']['tree'], **finding))
        if not events or entry['observations'][0]['finding'] != entry['original']:
            incomplete('Original finding evidence is missing or inconsistent.')
        for decision in entry['dispositions']:
            source = decision.get('adjudication') or decision['round']
            index, saved = decisions.pop((source, key))
            if decision != saved:
                stale('A finding decision differs from the saved review.')
            if 'adjudication' in decision:
                kind, result = 'adjudication', decision['decision']
                if index == len(rounds) and key in latest['disputes']:
                    disputed = result == 'unresolved'
            else:
                kind, result = 'disposition', decision['status']
            events.append(dict(kind=kind, round=index, result=result,
                               reason=decision['reason'], evidence=decision['evidence']))
        events.sort(key=lambda event: event['round'])
        status = entry['status']
        if status == 'open':
            closed = any(e.get('blocking') is False or e.get('result') in ('resolved', 'rejected', 'reject')
                         for e in events)
            status = 'reopened' if closed else 'persistent' if len(entry['observations']) > 1 else 'new'
        rows.append(dict(id=key, title=entry['observations'][-1]['finding']['title'],
                         status=status, disputed=disputed, events=events))
    if expected or decisions:
        incomplete('The ledger is missing observations or decisions from a saved review.')
    rows.sort(key=lambda r: (not r['disputed'], r['status'] in ('resolved', 'rejected'), int(r['id'][1:])))
    return rows


def inspect(state, plan):
    """Never let an unavailable Owner ledger prevent reading the issue itself."""
    try:
        owner = issue_settings.linked_owner(state)
        root = Path(state['owner']).resolve()
        batch = select_batch(state, plan, owner, root)
        history = review_history.ledger(batch)
        latest = current_round(batch, history, root)
        findings = finding_rows(history, latest)
        cycles = [dict(id=c['id'], status=c['status'], blockers=c['blockers']) for c in history['cycles']]
        gaps = [dict(round=index, category=b.get('category'), command=b['command'],
                     reason=b['reason'], manual_command=b['manual_command'])
                for index, record in enumerate(history['rounds'], 1)
                for b in record['raw'].get('verification_blockers', [])]
        value = latest.get('projected', latest['raw'])
        pending = latest['disputes'] and not latest.get('projected')
        reason = ('The latest review did not finish verification.' if not latest['completed'] else
                  'Adjudication has not established a final result.' if pending else None)
        return dict(status='incomplete' if reason else 'current', reason=reason,
                    batch=batch['id'], revision=plan['revision'], candidate=latest['candidate']['sha'],
                    tree=latest['candidate']['tree'], rounds=len(history['rounds']),
                    assessment=value['assessment'], summary=value['summary'], findings=findings,
                    cycles=cycles, max_repair_cycles=batch['max_repair_cycles'], verification_gaps=gaps)
    except ApiError as exc:
        mismatch = exc.code in ('stale', 'invalid_session', 'specification_modified')
        return dict(status='stale' if mismatch else 'incomplete', reason=str(exc))
    except (OSError, KeyError, TypeError, ValueError, AttributeError, IndexError, RuntimeError):
        return dict(status='incomplete', reason='Saved review evidence is missing or unreadable.')
