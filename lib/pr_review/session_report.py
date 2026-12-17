"""Render new-session execution traces without reconstructing workflow history."""
import html
import math
import os
import re
from pathlib import Path
from urllib.parse import quote

from .common import ApiError, atomic_json, read_json, digest
from .storage import atomic_bytes
from . import session_trace, usage


def category(role):
    if role == 'recovery/investigation':
        return 'Recovery investigation'
    if role == 'recovery/probe':
        return 'Recovery experiment'
    if role == 'contributions':
        return 'Discussion matching'
    if role == 'followup':
        return 'Focused review'
    if role.startswith('suggestion-'):
        return 'Suggestions'
    if role == 'task-check':
        return 'Task checks'
    if role == 'candidate_check':
        return 'Candidate checks'
    if role == 'verification':
        return 'Verification'
    if role in ('implementation', 'fix', 'fix/report-correction'):
        return 'Implementation'
    if role in ('acceptance', 'adjudication') or 'synthesis' in role:
        return 'Synthesis'
    if role.startswith('planning'):
        return 'Planning'
    if 'reviewer' in role:
        return 'Review'
    return 'Other'


def safe(value, limit=1200, *, remote_url=False):
    text = str(value)[:limit]
    if not remote_url:
        # Reference filters decode entities. Break reference tokens explicitly,
        # and neutralize slash commands independently of local-path redaction.
        text = re.sub(r'([@#!~])', lambda m: m[0] + '\u200b', text)
        text = re.sub(r'(?m)^(\s*)/', lambda m: m[1] + '/\u200b', text)
        text = re.sub(r'(?<![\w:/])/(?:[^\s/]+/)*[^\s/]+', '[local path]', text)
    return html.escape(text).replace('`', '&#96;').replace('|', '&#124;').replace('\n', ' ')


def recorded_seconds(record):
    seconds = record.get('seconds')
    if (record.get('timing_coverage') != 'unknown' and type(seconds) in (int, float)
            and 0 <= seconds < math.inf):
        return seconds
    return None


def processing_time(invocations):
    # Serialized monotonic durations exclude waits and count parallel work once.
    durations = [s for row in invocations if (s := recorded_seconds(row)) is not None]
    if not durations:
        return None, 'unknown'
    return sum(durations), 'partial' if len(durations) < len(invocations) else 'complete'


def activity_minutes(rows, unit=''):
    known = [r['seconds'] for r in rows if r.get('duration_known', True)]
    if not known:
        return 'unknown'
    return f'{sum(known)/60:.1f}{unit}' + (' (partial)' if len(known) < len(rows) else '')


def graph(data, *, compact, limit=None):
    groups, mapping = {}, {}
    recovery_epoch = 0
    for row in data['activities']:
        if not row.get('stage'):
            continue
        if row['role'].startswith(('control/recovery_', 'recovery/')):
            recovery_epoch += 1
        context = row.get('context', {})
        if compact and not row['role'].startswith(('control/', 'recovery/')):
            kind = ('Planning' if row['role'].startswith('planning') else
                    'Acceptance review' if row['category'] in ('Review', 'Synthesis') else row['category'])
            if data.get('review'):
                kind = row['role'] if row['category'] == 'Review' else row['category']
            key = (kind, context.get('batch'), context.get('cycle'), row.get('group_epoch', 0), recovery_epoch)
            label = kind + (f" · cycle {context['cycle']}" if context.get('cycle') is not None else '')
        else:
            key, label = row['id'], row['role']
            if label.startswith('control/recovery_'):
                label = 'Recovery ' + label[len('control/recovery_'):].replace('_', ' ')
            elif label.startswith('control/release_'):
                label = 'Release decision · ' + label.removeprefix('control/release_').replace('_', ' ')
            elif label.startswith('recovery/'):
                label = row['category']
        if key not in groups:
            groups[key] = dict(id='n' + str(len(groups)), label=label, rows=[], outcome='', sequences=[], choices=set())
        group = groups[key]
        group['rows'].append(row)
        group['outcome'] = row['status']
        group['sequences'].append(str(row['sequence']))
        if row.get('model') not in ('none', 'unknown'):
            group['choices'].add(' / '.join(row[k] for k in ('provider', 'model', 'effort')))
        mapping[row['id']] = group['id']
    selected = list(groups.values())
    if limit and len(selected) > limit:
        hidden = selected[5:-(limit-6)]
        hidden_ids = {g['id'] for g in hidden}
        collapsed = dict(id='omitted', label=f'{len(hidden)} additional groups', rows=[r for g in hidden for r in g['rows']],
                         outcome='expand local report', sequences=[], choices=set())
        selected = selected[:5] + [collapsed] + selected[-(limit-6):]
        mapping = {key: 'omitted' if value in hidden_ids else value for key, value in mapping.items()}
    lines = ['```mermaid', 'flowchart TD']
    for group in selected:
        numbers = ', '.join(group['sequences'])
        unit = ' min combined' if len(group['rows']) > 1 else ' min'
        label = f"{numbers}: {group['label']} · {activity_minutes(group['rows'], unit)} · {group['outcome']}"
        if not compact:
            label += ' · ' + ', '.join(sorted(group['choices']))
        lines.append(f' {group["id"]}["{safe(label, 360)}"]')
    edges = set()
    for number, edge in enumerate(data['transitions'], 1):
        source, target = mapping.get(edge['source']), mapping.get(edge['target'])
        signature = source, target, edge['reason']
        if source and target and source != target and signature not in edges:
            edges.add(signature)
            lines.append(f' {source} -->|"{number}: {safe(edge["reason"], 60)}"| {target}')
    if not selected:
        lines.append(' empty["No stage observations available"]')
    return lines + ['```']


def token_text(rows):
    applicable = [r for r in rows if r.get('token_status') != 'not_applicable']
    if not applicable:
        return 'not applicable'
    measured = [r for r in applicable if r.get('token_status') != 'reused']
    if not measured:
        return '0 additional'
    known = [r['tokens'] for r in measured if r['tokens'] is not None]
    if not known:
        return 'unknown'
    partial = len(known) != len(measured) or any(r.get('token_status') == 'partial' for r in measured)
    return str(sum(known)) + (' (partial)' if partial else '')


def report_title(data):
    if data.get('owner'):
        return 'Owner verification' if data['owner'].get('verify_only') else 'Owner fix'
    return 'Reviewer' if data.get('review') else 'Session'


def report_summary(data):
    return dict(report_kind=report_title(data), processing_seconds=data.get('processing_seconds'),
                processing_coverage=data.get('processing_coverage', 'unknown'))


def saved_summary(fields):
    if not fields or 'processing_coverage' in fields:
        return fields
    # Older metadata summed overlapping activities. Only a regenerated report
    # can provide measured elapsed time for these snapshots.
    if fields.get('report_data_path'):
        try:
            data = read_json(fields['report_data_path'])
            if isinstance(data, dict):
                return {**fields, **report_summary(data)}
        except (ApiError, TypeError):
            pass
    return dict(fields, processing_seconds=None, processing_coverage='unknown')


def render(data, bounded=False, directory=None):
    rows = data['activities']
    totals = {}
    for row in rows:
        total = totals.setdefault(row['category'], [0, 0])
        total[0] += row['seconds']
        total[1] += row['tokens'] or 0
    waiting = data.get('waiting_seconds')
    seconds = data.get('processing_seconds')
    elapsed = f'{seconds/60:.1f} minutes' if seconds is not None else 'unknown'
    if data.get('processing_coverage') == 'partial':
        elapsed += ' (partial)'
    text = [f'## {report_title(data)} execution report', '', f"Outcome: **{safe(data['outcome'])}**", '',
            f"Active elapsed time: **{elapsed}**. User pauses are excluded.", '',
            f"Trace coverage: {data['coverage']}. Unmeasured work remains unknown.",
            f"Reported tokens: {token_text(rows)}; observations for {data['reported_calls']}/{data['total_calls']} calls. Tokens are not monetary cost.",
            'Recorded user waiting: ' + (f'{waiting/60:.1f} minutes.' if waiting is not None else 'unknown.'),
            f"Repair cycles: {data['repairs']}.", '', *graph(data, compact=True, limit=12), '',
            'Edges show consumed results and controller decisions. Node numbers show recorded stage order. '
            'Activity times are cumulative and may exceed elapsed time when stages run in parallel.', '']
    if data.get('review'):
        review = data['review']
        text[2:2] = [f"Review generation: {safe(review['generation'])}. Change: {safe(review.get('url') or 'unknown', remote_url=True)}.",
                     f"Reviewed head: {safe(review.get('snapshot', {}).get('head', 'unknown'))}. Scope: {safe(review['scope'])}.",
                     'This execution snapshot does not establish that findings were published or the change was approved.', '']
    if data.get('owner'):
        owner = data['owner']
        text[2:2] = [f"Owner batch: {safe(owner['batch'])}. PR: {safe(owner.get('url') or 'unknown', remote_url=True)}.",
                     f"Candidate tree: {safe(owner['candidate'])}. " +
                     ('Read-only verification.' if owner.get('verify_only') else 'Fixing round.'),
                     'This is a local execution snapshot; it does not establish that changes were pushed or replies published.', '']
    measured = [r for r in rows if r.get('duration_known', True)]
    if measured:
        text += ['Longest recorded activities:', '']
        text += [f"- {safe(r['role'])}: {r['seconds']/60:.1f} minutes" for r in sorted(measured, key=lambda r: r['seconds'], reverse=True)[:3]]
    owner = data.get('owner', {})
    if owner.get('review_depth'):
        text += ['', f"Final review · {safe(owner['review_depth'])} · {safe(owner['review_phase'])}"]
    if not bounded and owner.get('deferred_findings'):
        text += ['', '## Deferred findings', '']
        for item in owner['deferred_findings']:
            text += [f"### {safe(item['title'])} · {safe(item['severity'])}", '',
                     f"Local ID {safe(item['id'])} · tree {safe(item['tree'])}", '']
            for key in ('reason', 'description', 'locations', 'expected', 'observed', 'reproducer', 'evidence'):
                if item.get(key):
                    text += [f"**{key.title()}**", '', '<pre>' + html.escape(item[key]) + '</pre>', '']
    if owner.get('release_question'):
        text += ['', 'Pending release decision', '', safe(owner['release_question'])]
    if owner.get('release_answers'):
        text += ['', 'Maintainer release decisions', '']
        for decision in owner['release_answers']:
            effect = decision['fix_effect'] if decision['choice'] == 'require' else decision['defer_effect']
            status = '' if decision['active'] else 'Earlier contract · '
            text.append('- ' + safe(f"{status}{decision['choice']} · {decision['behavior']} · {effect}"))
            if decision.get('release_boundary'):
                text.append('  ' + safe(decision['release_boundary']))
            for row in owner.get('release_dispositions', []):
                if row['decision'] == decision['id']:
                    text.append('  ' + safe(row['status'] + ' · ' + row['evidence']))
    if not bounded and data.get('owner', {}).get('observations'):
        text += ['', 'Owner review observations:', '']
        text += ['- ' + safe(item) for item in data['owner']['observations']]
    text += ['', '<details><summary>Time and token breakdown</summary>', '']
    for index, label in enumerate(('Cumulative activity minutes', 'Reported tokens')):
        values = [(name, value[index] / (60 if index == 0 else 1)) for name, value in totals.items() if value[index] > 0]
        if values:
            partial = data['coverage'] != 'complete' if index == 0 else data['reported_calls'] != data['total_calls'] or data.get('token_partial')
            text += ['```mermaid', 'pie', ' title ' + label + (' - partial coverage' if partial else '')]
            text += [f' "{name}" : {value:.6f}' for name, value in values]
            text += ['```', '']
    text += ['| Activity | Cumulative minutes | Reported tokens |', '| --- | ---: | ---: |']
    for name in totals:
        group = [r for r in rows if r['category'] == name]
        text.append(f"| {name} | {activity_minutes(group)} | {token_text(group)} |")
    text += ['', '</details>', '', '<details><summary>Execution graph</summary>', '',
             *graph(data, compact=False, limit=35 if bounded else None), '', '</details>', '',
             '<details><summary>Stage outcomes and accounting</summary>', '']
    for row in rows:
        heading = f"**{row.get('sequence', '—')}: {safe(row['role'], 80)} · {safe(row['status'], 80)}**"
        choice = ' / '.join(safe(row[k], 80) for k in ('provider', 'model', 'effort'))
        duration = f"{row['seconds']/60:.2f} minutes" if row.get('duration_known', True) else 'duration unknown'
        lines = [heading, '', f"{choice}; {duration}; tokens: {token_text([row])}.", '']
        if row.get('reused_from'):
            lines += [f"Reuses stage {data['stage_numbers'].get(row['reused_from'], 'unknown')}; no new model usage.", '']
        if not bounded and row.get('recovery_artifact'):
            path = row['recovery_artifact']
            link = quote(os.path.relpath(path, directory) if directory else path)
            lines += [f"[Local evidence]({link}) · SHA-256 `{row['artifact_hash']}`", '']
        if row.get('summary') and (not bounded or row['role'] != 'recovery/probe'):
            lines += [safe(row['summary']), '']
        if bounded and len('\n'.join(text + lines)) > 29000:
            text += ['Further details omitted; the local report retains all records.', '']
            break
        text += lines
    text += ['</details>', '']
    return '\n'.join(text)


def generate(directory):
    root = Path(directory).resolve()
    state = read_json(root / 'session.json', {})
    if state.get('kind') != 'issue' or state.get('execution_trace_version') != 2:
        raise ValueError('Reports support only new issue sessions created with version-2 tracing. Existing workflows can still resume normally.')
    trace = session_trace.validate(read_json(root / 'execution-trace.json'), state['id'])
    ledger = read_json(root / 'usage/ledger.json', {})
    calls = usage.recorded_calls(ledger)
    data = report_data(trace, calls, outcome=state.get('phase', 'unknown'))
    return write_report(root / 'reports', data)


def report_data(trace, calls, *, outcome='unknown', shared_ledger=False):
    """Build a report from explicit trace identities, optionally in a shared ledger.

    Owner batches share their session ledger. Unrelated ledger calls must not
    affect the batch's accounting or coverage; missing referenced calls still do.
    """
    session_trace.validate(trace)
    rows, claimed = [], set()
    coverage = trace.get('coverage', 'partial')
    for stage in trace['stages']:
        call_ids = [key for key in stage.get('call_ids', []) if key not in claimed]
        claimed.update(call_ids)
        observations = [calls[key] for key in call_ids if key in calls]
        known = [c['usage']['total_tokens'] for c in observations if c.get('usage') is not None]
        if len(observations) != len(call_ids) or stage['status'] in ('running', 'interrupted'):
            coverage = 'partial'
        choice = stage.get('choice') or {}
        seconds = recorded_seconds(stage)
        if seconds is None:
            coverage = 'partial'
        elif stage['status'] == 'reused' or stage['role'].startswith('control/'):
            seconds = 0
        tokens = sum(known) if known else None
        token_status = ('partial' if len(known) < len(call_ids) else 'reported') if known else 'unknown'
        if not stage.get('call_ids'):
            if stage['status'] == 'reused':
                tokens, token_status = 0, 'reused'
            elif stage['role'].startswith('control/') or stage['role'] == 'recovery/probe':
                token_status = 'not_applicable'
        rows.append(dict(id=stage['id'], sequence=stage['sequence'], stage=True, role=stage['role'],
            category=category(stage['role']), status=('reused: ' + stage['outcome']) if stage['status'] == 'reused' else stage['outcome'], context=stage.get('context', {}),
            provider=str(choice.get('provider', 'controller')), model=str(choice.get('model', 'none')), effort=str(choice.get('effort', 'none')),
            seconds=seconds or 0, duration_known=seconds is not None, tokens=tokens, token_status=token_status, invocation=stage['invocation'],
            summary=stage.get('summary', '') + ((' Reused from report ' + stage['external_source']['report'] + ', stage ' + stage['external_source']['stage'] + '.') if stage.get('external_source') else ''), reused_from=stage.get('reused_from')))
        if stage['role'].startswith('recovery/') and stage.get('artifact_hash'):
            rows[-1].update(recovery_artifact=stage['artifact'], artifact_hash=stage['artifact_hash'])
    # Unassigned calls (e.g. authentication probes) are accounting observations,
    # never inferred workflow stages or dependency edges.
    for execution in trace['executions']:
        key = execution.get('call_id')
        if not key or key in claimed:
            continue
        claimed.add(key)
        call = calls.get(key, {})
        seconds = recorded_seconds(execution)
        if seconds is None:
            coverage = 'partial'
        rows.append(dict(id=execution['id'], role=execution['role'], category='Other', stage=False,
            status=execution['status'], seconds=seconds or 0, duration_known=seconds is not None, invocation=execution['invocation'],
            provider=call.get('provider', 'unknown'), model=call.get('model', 'unknown'), effort=call.get('effort', 'unknown'),
            tokens=(call.get('usage') or {}).get('total_tokens'),
            token_status='reported' if call.get('usage') is not None else 'unknown'))
    if not shared_ledger and set(calls) - claimed:
        coverage = 'partial'  # No inference from unmatched usage to missing stages.
    for invocation in trace['invocations']:
        seconds = recorded_seconds(invocation)
        if seconds is None:
            continue
        activities = [r for r in rows if r['invocation'] == invocation['id']]
        if any(not r['duration_known'] for r in activities):
            continue
        # A lower bound when activities overlap. Never use this breakdown
        # to reconstruct the measured invocation duration.
        overhead = max(0, seconds - sum(r['seconds'] for r in activities))
        if overhead:
            rows.append(dict(id='overhead-' + invocation['id'], role='Orchestration overhead', category='Other', stage=False,
                status=invocation['status'], seconds=overhead, duration_known=True, invocation=invocation['id'], tokens=None, token_status='not_applicable',
                provider='controller', model='none', effort='none'))
    processing_seconds, processing_coverage = processing_time(trace['invocations'])
    if processing_coverage != 'complete':
        coverage = 'partial'
    observed_calls = [calls[key] for key in claimed if key in calls]
    return dict(version=2, outcome=trace.get('outcome', outcome), activities=rows, transitions=trace['transitions'],
                processing_seconds=processing_seconds, processing_coverage=processing_coverage,
                coverage=coverage, waiting_seconds=trace.get('waiting_seconds'),
                reported_calls=sum(c.get('usage') is not None for c in observed_calls), total_calls=len(claimed),
                token_partial=any(c.get('coverage') != 'reported' for c in observed_calls),
                repairs=sum(s['role'] == 'control/repair_allocated' for s in trace['stages']),
                stage_numbers={s['id']: s['sequence'] for s in trace['stages']})


def write_report(output, data):
    output = Path(output)
    output.mkdir(exist_ok=True, mode=0o700)
    atomic_json(output / 'session.json', data)
    path = output / 'session.md'
    atomic_bytes(path, render(data, directory=output).encode())
    return {**report_summary(data),
            'report_path': str(path), 'report_data_path': str(output / 'session.json')}, render(data, bounded=True)


def finish(flow, result):
    if not flow.state.get('session_report'):
        return result
    try:
        fields, body = generate(flow.path)
        result.update(fields)
        if flow.state.get('phase') in ('ready', 'complete') and result.get('exit_code', 0) == 0:
            key = 'session-report:' + digest([flow.state.get('plan'), flow.state.get('remote_head')])
            action = flow.state.get('actions', {}).get(key)
            if action:
                body = action.get('source_body', action['body'])
            flow.writes.comment(body, key)
            result['report_publication'] = 'complete'
        else:
            result['report_publication'] = 'local-only'
    except (ApiError, OSError, ValueError, KeyError, TypeError) as exc:
        result['report_warning'] = str(exc)
        result['report_publication'] = 'incomplete'
    return result
