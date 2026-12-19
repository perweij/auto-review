"""Thin approved-specification execution over persistent provider CLI sessions.

The harness owns implementation, testing, debugging and decomposition. This
module owns source identity, session attribution and handoff to the existing
verified commit/publication transaction. Acceptance review of a completed local
candidate belongs to the shared review engine (see ``acceptance``).
"""
from contextlib import nullcontext
import copy
import json
import uuid
from pathlib import Path

from .forge_context import owner_change

from . import issue_candidate, issue_supervision, issue_recovery_checks
from . import fixer_sessions, issue_report, usage
from .common import ApiError, digest, now
from .events import emit
from . import acceptance, specification as canonical, owner_git, owner_providers, owner_commit_plan, owner_auto_commit, test_evidence, review_history, issue_verification
from .providers import Runtime, environment
from .processes import run
from .storage import write_json, atomic_bytes
from .structured import response

SCHEMA = owner_providers.obj({
    'status': {'type': 'string', 'enum': ['ready', 'working', 'changes_requested', 'needs_input', 'blocked_external']},
    'summary': owner_providers.TEXT,
    'checks': owner_providers.STRINGS,
    'findings': owner_providers.STRINGS,
    'questions': owner_providers.STRINGS,
})


# Historical reports keep SCHEMA/validate unchanged. Only newly stamped attempts
# receive this schema; an empty evidence array is a valid declaration.
EVIDENCE_SCHEMA = copy.deepcopy(SCHEMA)
EVIDENCE_SCHEMA['properties']['test_evidence'] = {'type': 'array', 'maxItems': test_evidence.MAX_DECLARATIONS,
    'items': owner_providers.obj({
        'command': owner_providers.TEXT, 'cwd': owner_providers.TEXT,
        'log_paths': {**owner_providers.STRINGS, 'maxItems': test_evidence.MAX_LOGS}, 'tested_tree': owner_providers.TEXT,
        'summary': owner_providers.TEXT, 'tool_id': {'type': ['string', 'null']},
        'event_id': {'type': ['string', 'null']}})}
EVIDENCE_SCHEMA['required'].append('test_evidence')


def validate_evidence(value):
    validate(value)
    test_evidence.declarations(value.get('test_evidence'))
    return value


def finish_capture(session, state, record):
    """A saved validated completion can finish capture without provider execution."""
    if record.get('test_evidence_version') != test_evidence.VERSION:
        return
    if record.get('provider_completion') != 'completed' or not isinstance(record.get('result'), dict):
        return
    validate_evidence(record['result'])
    directory = Path(record['path'])
    if not record.get('test_evidence_bundle') and not (directory / 'test-evidence-seal.json').exists():
        # The controller result is durable before this file; recreating it is
        # allowed only while there is no frozen seal/reference to invalidate.
        write_json(directory / 'result.json', record['result'])
    record['test_evidence_bundle'] = test_evidence.capture(record)
    record.update(status='complete', capture_status='complete')
    session.save(state)


def finish_report_correction(session, state, batch, record):
    """Keep the original turn, command stream and scratch logs bound to its candidate."""
    from . import session_trace
    session_trace.decision('format_correction', summary=record['report_error'], key=record['path'])
    value = validate_evidence(issue_report.correct(record, SCHEMA['properties']['status']))
    if owner_git.checkpoint(session, state, 'after report correction')['tree'] != record['after']['tree']:
        raise ApiError('worktree_changed', 'Candidate changed during completion report correction.')
    if owner_git.admin(session, state, batch.get('git_admin')) != record['git_admin_after']:
        batch['integrity_failure'] = record['path']
        raise ApiError('integrity_failed', 'Protected Git state changed during completion report correction.')
    handoff(session, state, batch)
    record.update(status='capturing', result=value, capture_status='pending')
    del record['pending_report']
    record.pop('error', None)
    session.save(state)


def recover_capture(session, state, batch):
    """Finish pending completed turns before the execute loop can launch a model."""
    recovered = None
    for record in batch.get('attempts', []):
        if record.get('kind') != 'issue_harness' or record.get('test_evidence_version') != test_evidence.VERSION:
            continue
        pending = not record.get('implementation_consumed')
        if 'pending_report' in record:
            if (record['after']['tree'] != batch['checkpoint']['tree'] or batch.get('discussion_stale')
                    or batch.get('git_admin') and record['git_admin_after'] != batch['git_admin']):
                record['candidate_recovery'] = 'stale_candidate'
                del record['pending_report']
                session.save(state)
                continue
            from . import session_trace
            with session_trace.stage('fix/report-correction', choice=record['choice'], key=record['path']) as handle:
                finish_report_correction(session, state, batch, record)
                identity = session_trace.complete(handle, record['result'])
                if identity:
                    batch['trace_candidate'] = identity
        finish_capture(session, state, record)
        if pending and record.get('status') == 'complete':
            if record.get('after', {}).get('tree') != batch['checkpoint']['tree']:
                record.update(implementation_consumed=True, candidate_recovery='stale_candidate')
                session.save(state)
                continue
            recovered = record
    if recovered is not None and batch.get('harness_phase') != 'review':
        batch['harness_candidate'] = recovered['result']
        batch['harness_candidate_tree'] = recovered['after']['tree']
        # Execute still owns non-ready continuation and question handling.
        batch['harness_recovered_result'] = recovered['result']
        session.save(state)


def validate(value):
    if (not isinstance(value, dict) or value.get('status') not in SCHEMA['properties']['status']['enum']
            or not isinstance(value.get('summary'), str) or not value['summary'].strip()
            or any(not isinstance(value.get(k), list) or any(not isinstance(v, str) or not v.strip() for v in value[k])
                   for k in ('checks', 'findings', 'questions'))):
        raise ApiError('invalid_result', 'Harness did not return a usable completion report.')
    if value['status'] == 'ready' and (value['findings'] or value['questions']):
        raise ApiError('invalid_result', 'A ready candidate cannot contain blocking findings or questions.', status_conflict=True)
    if value['status'] == 'needs_input' and not value['questions']:
        raise ApiError('invalid_result', 'A product question requires question text.')
    if value['status'] == 'changes_requested' and not value['findings']:
        raise ApiError('invalid_result', 'Changes requested requires actionable findings.')
    return value


def arguments(choice, directory, schema, conversation, *, role='fix'):
    args = owner_providers.argv(choice, Runtime.environment(), role, directory, schema)
    resume = bool(conversation.get('session_id') if choice['provider'] == 'codex' else conversation.get('started'))
    return fixer_sessions.persistent_args(args, choice['provider'], conversation.get('session_id'), resume=resume)


def handoff(session, state, batch=None):
    """The verified approved document, kept outside the worktree and Git directory."""
    document = canonical.handoff(session, state)
    roots = [Path(state['worktree']).resolve(), Path(session.repo.common).resolve()]
    if any(Path(document['path']).resolve().is_relative_to(root) for root in roots):
        raise ApiError('invalid_session', 'The approved specification must be outside the worktree and Git directory.')
    return document


def invoke(session, state, batch, specification, feedback):
    from . import session_trace as trace
    source = batch.get('trace_next') or batch.get('trace_candidate')
    with trace.stage('implementation', choice=batch['settings']['fix'], inputs=[source],
                     key='implementation:' + batch['id'],
                     context={'batch': batch['id'], 'cycle': len(batch.get('review_history', {}).get('cycles', []))}) as handle:
        value = _invoke(session, state, batch, specification, feedback)
        artifact = Path(batch['attempts'][-1]['path']) / 'result.json'
        identity = trace.complete(handle, value, artifact)
        trace.mark('implementation_result', identity)
        if identity:
            batch['trace_candidate'] = identity
            batch.pop('trace_next', None)
            session.save(state)
        return value


def _invoke(session, state, batch, specification, feedback):
    """One implementation turn of the persistent ``fix`` session."""
    choice = batch['settings']['fix']
    from .issue_settings import select_conversation
    key, conversation, continuation = select_conversation(state, specification, choice)
    if choice['provider'] == 'claude':
        conversation.setdefault('session_id', str(uuid.uuid4()))
    directory = session.path / 'attempts' / uuid.uuid4().hex
    if any(directory.resolve().is_relative_to(Path(root).resolve())
           for root in (state['worktree'], session.repo.common)):
        raise ApiError('invalid_session', 'Harness artifacts must be outside the worktree and Git directory.')
    directory.mkdir(parents=True)
    (directory / 'scratch').mkdir()
    schema = directory / 'schema.json'
    write_json(schema, copy.deepcopy(EVIDENCE_SCHEMA))
    before = owner_git.checkpoint(session, state, 'harness before')
    if before['tree'] != batch['checkpoint']['tree']:
        raise ApiError('worktree_changed', 'Source changed between harness turns; inspect before continuing.')
    owner_git.trust(session, state, before['tree'])
    admin = owner_git.admin(session, state, batch.get("git_admin"))
    if batch.get('integrity_failure') or batch.get('git_admin', admin) != admin:
        raise ApiError('integrity_failed', 'Protected Git state changed; inspect before continuing.')
    prompt = acceptance.prompt('issue-implement.txt') + '\n' + acceptance.prompt('architecture-scope.txt')
    # Re-verify the approved document immediately before each turn (including resumption).
    document = handoff(session, state, batch)
    latest = next((a for a in reversed(batch.get('attempts', []))
                   if a.get('kind') == 'issue_harness' and a.get('result')), {})
    previous = latest.get('result') or batch.get('harness_candidate') or {}
    continuation_report = {'status': previous.get('status'), 'summary': previous.get('summary', '')[:4000],
                           'directory': latest.get('path')}
    for field in ('checks', 'findings', 'questions'):
        continuation_report[field] = [v[:2000] for v in previous.get(field, [])[:10]]
    continuation_report['truncated'] = any(continuation_report[k] != previous.get(k, [] if k != 'summary' else '')
                                           for k in ('summary', 'checks', 'findings', 'questions'))
    commands = issue_candidate.selection(session, state, batch)
    service = issue_candidate.IssueCheck(session, state, batch, directory / 'scratch', commands) if commands else None
    if service:
        prompt += '\n' + service.instruction
    prompt, _ = owner_providers.context_prompt(prompt + '\n', {
        'approved_specification': {'format': 'markdown', 'file': document['path'], 'revision': document['plan']['revision'],
                                   'sha256': document['locator']['sha256'], 'bytes': document['locator']['bytes']},
        'feedback': feedback, 'worktree': state['worktree'],
        'selected_feedback': [canonical.provenance(i) for i in session.items(state, batch['items'])],
        'issue_context': next((i['source'].get('context', {}) for i in state['feedback']
                               if i['kind'] == 'issue_plan' and not i.get('missing')), {}),
        'scratch': str(directory / 'scratch'), 'baseline': batch['baseline'],
        'prior_checks': batch.get('harness_candidate', {}).get('checks', []),
        'continuation': {'handoff': conversation.get('handoff'),
                         'checkpoint': before, 'previous_report': continuation_report},
        'previous_attempts': [a['path'] for a in batch.get('attempts', [])[-4:]]}, directory)
    atomic_bytes(directory / 'prompt.txt', prompt.encode())
    args = arguments(choice, directory, schema, conversation)
    if service and choice['provider'] == 'claude':
        args += ['--add-dir', str(service.directory)]
    record = {'role': 'fix', 'kind': 'issue_harness', 'choice': copy.deepcopy(choice),
              'conversation': key, 'session_resumed': bool(conversation.get('started')),
              'path': str(directory), 'argv': args, 'before': before, 'git_admin_before': admin,
              'status': 'running', 'started_at': now(), 'test_evidence_version': test_evidence.VERSION}
    if batch.get('issue_recovery_version') == 3:
        record['recovery_cycle'] = len(batch.get('review_history', {}).get('cycles', []))
    batch.setdefault('attempts', []).append(record)
    session.save(state)
    def event_line(stream, line):
        if stream != 'stdout':
            return
        try:
            event = json.loads(line)
        except ValueError:
            return
        if not isinstance(event, dict):
            return
        identity = fixer_sessions.init_identity(event)
        if identity:
            # Persist the exact session immediately, including when interrupted.
            if conversation.get('session_id') and conversation['session_id'] != identity:
                raise ApiError('invalid_state', 'Provider resumed a different implementation session.')
            conversation.update(session_id=identity, started=True)
            session.save(state)
    env, _ = environment(choice['provider'])
    env.update(TMPDIR=str(directory / 'scratch'), PYTHONDONTWRITEBYTECODE='1', GIT_OPTIONAL_LOCKS='0')
    turn = sum(a.get('kind') == 'issue_harness' and a.get('role') == 'fix' for a in batch['attempts'])
    cycles = f", repair cycle {len(review_history.ledger(batch)['cycles'])}/{batch['max_repair_cycles']}" if review_history.enabled(batch) else ''
    emit('progress', message=f"Issue implementation turn {turn}{cycles}: {choice['provider']} / {choice['model']} ({choice['effort']})")
    emit('progress', message=('Starting a fresh provider session from the approved specification and saved work.'
                             if continuation else 'Continuing the saved provider session.'
                             if conversation.get('started') else 'Starting the implementation session.'))
    try:
        with service.serve() if service else nullcontext() as poll:
            result = run(args, cwd=state['worktree'], env=env, input_bytes=prompt.encode(),
                         timeout=Runtime.environment().model_timeout, stdout_path=directory / 'events.jsonl',
                         stderr_path=directory / 'stderr.log', model_events=True, on_line=event_line, on_poll=poll,
                         stage='issue-implementation', usage_call={**usage.choice('fix', choice), 'persistent_fixer': True,
                                                                   'resumed': record['session_resumed']})
        after = owner_git.checkpoint(session, state, 'harness after')
        record['after'] = after
        batch['checkpoint'] = after
        if owner_git.admin(session, state, batch.get("git_admin")) != admin:
            batch['integrity_failure'] = str(directory)
            raise ApiError('integrity_failed', 'Harness changed protected source or Git state.')
        # The provider could write anywhere; the approved document must be what it was handed.
        handoff(session, state, batch)
        try:
            value = response(choice, result, directory)
            if not conversation.get('session_id'):
                raise ApiError('model_failed', 'Provider did not identify its implementation session; inspect the saved events.')
            validate_evidence(value)
        except ApiError as exc:
            if exc.details.get('status_conflict'):
                test_evidence.declarations(value.get('test_evidence'))
                record.update(status='correcting_report', pending_report=value, report_error=str(exc),
                              protected_state='unchanged', git_admin_after=admin, provider_completion='completed')
                session.save(state)
                finish_report_correction(session, state, batch, record)
            elif exc.code == 'invalid_result' or (exc.code == 'invalid_artifact' and isinstance(exc.__cause__, ValueError)) or (exc.code == 'model_failed' and
                    str(exc) in ('Provider returned invalid structured output.', 'Provider returned no structured object.')):
                raise ApiError('invalid_result', str(exc)) from exc
            else:
                raise
        else:
            record.update(status='capturing', result=value, provider_completion='completed',
                          protected_state='unchanged', git_admin_after=admin, capture_status='pending')
            session.save(state)
        finish_capture(session, state, record)
        conversation['started'] = True
        return record['result']
    except BaseException as exc:
        record['error'] = str(exc)
        if 'pending_report' not in record:
            record['status'] = 'capture_failed' if record.get('capture_status') == 'pending' else 'failed'
        raise
    finally:
        if 'after' not in record:
            # The subprocess runner has reaped its child group. Capture retained
            # source even after cancellation, without launching more model work.
            from .processes import _cancellation
            from .issue_resources import _current
            cancellation_token = _cancellation.set(None)
            resource_token = _current.set(None)
            try:
                after = owner_git.checkpoint(session, state, 'interrupted harness')
                record['after'] = after
                if owner_git.admin(session, state, batch.get("git_admin")) == admin:
                    batch['checkpoint'] = after
                else:
                    batch['integrity_failure'] = str(directory)
            except BaseException as checkpoint_error:
                record['checkpoint_error'] = str(checkpoint_error)
            finally:
                _current.reset(resource_token)
                _cancellation.reset(cancellation_token)
        record['finished_at'] = now()
        session.save(state)


def report(session, state, batch, specification, feedback):
    """One format correction; source work stays in the implementation session."""
    try:
        return invoke(session, state, batch, specification, feedback)
    except ApiError as exc:
        if exc.code != 'invalid_result' or any('pending_report' in a for a in batch['attempts']):
            raise
        from . import session_trace
        session_trace.decision('format_correction', summary=str(exc), key=str(len(batch.get('attempts', []))))
        emit('progress', message='Correcting harness completion report format')
        return invoke(session, state, batch, specification,
                      list(feedback) + ['Correct the completion report to the supplied schema: ' + str(exc)])


def require_supported(batch):
    if batch.get('repeat_repair_scope_version') not in (None, 1):
        raise ApiError('unsupported_session', 'Unsupported issue repeat-repair scope version.')
    if batch.get('issue_recovery_version') not in (None, 1, 2, 3):
        raise ApiError('unsupported_session', 'Unsupported issue recovery version.')
    if (batch.get('execution_kind') != 'issue_harness'
            or any(t.get('status') != 'complete' for t in batch.get('tasks', []))):
        raise ApiError('unsupported_session',
                       'This unfinished issue session uses the retired task pipeline. '
                       'Automatic migration is no longer supported; preserve its worktree '
                       'and artifacts for manual recovery.')
    require_engine(batch)


def require_engine(batch):
    """Unfinished batches that began before the shared review engine are not migrated.

    New batches record ``review_engine: 1``. An untouched batch adopts the marker;
    a ready batch can still commit and publish because its guards are unchanged.
    """
    if batch.get('review_engine') == 1 or batch.get('status') == 'ready':
        return
    if batch.get('attempts'):
        raise ApiError('unsupported_session',
                       'This unfinished session started before the shared review engine. '
                       'Automatic migration is not supported; its worktree and artifacts are kept '
                       'for manual recovery.')
    batch['review_engine'] = 1


def incomplete_review_of_checkpoint(batch, tree):
    """Recognize a previously submitted tree without disturbing a saved repair decision."""
    history = batch.get('review_history', {})
    rounds = history.get('rounds', [])
    if not rounds or batch.get('review_stop') or batch.get('review_decision'):
        return False
    latest = rounds[-1]
    candidate = latest.get('candidate', {})
    return (latest.get('completed') is False and latest.get('id') == batch.get('review_round')
            and latest.get('cycle') == len(history.get('cycles', []))
            and candidate.get('tree') == tree and candidate.get('baseline') == batch['baseline'])


def resume(batch, request, snapshot, identity):
    """Shared guards checked HEAD, index and Git identity; retain the saved phase."""
    if request.get('skip') or request.get('replan') or request.get('verify_only'):
        raise ApiError('invalid_request', 'Harness execution has no task skip/replan/verify controls; resume the issue normally.')
    changed = snapshot['tree'] != batch['checkpoint']['tree']
    if changed and not request.get('adopt'):
        raise ApiError('worktree_changed', 'Inspect partial/manual changes, then explicitly adopt and reverify.')
    integrity_changed = batch.get('integrity_failure') or batch.get('git_admin', identity) != identity
    if changed or integrity_changed:
        batch['harness_phase'] = 'implement'
    if request.get('adopt'):
        batch.update(checkpoint=snapshot, git_admin=identity)
        batch.pop('integrity_failure', None)
        for attempt in batch['attempts']:
            if attempt.get('status') in ('failed', 'interrupted'):
                attempt.setdefault('adopted_at', now())
    tree = snapshot['tree']
    if batch.get('harness_candidate_tree') == tree:
        return
    # An operator can submit a manual repair at the allowance boundary. Older
    # batches retained the previous implementer's report even after reviewing
    # the adopted tree. Never attribute that report's checks to the new tree.
    submitted = (changed and request.get('adopt')
                 and batch.get('review_stop', {}).get('code') == 'repair_limit')
    phase = batch.get('harness_phase')
    historical = (not changed and (phase == 'review' or (request.get('adopt') and phase == 'implement'))
                  and incomplete_review_of_checkpoint(batch, tree))
    if (not integrity_changed and batch.get('harness_candidate', {}).get('status') == 'ready'
            and (submitted or historical)):
        batch.update(harness_phase='review', harness_candidate_tree=tree, harness_candidate={
            'status': 'ready', 'summary': 'Operator-adopted source submitted for independent review.',
            'checks': [], 'findings': [], 'questions': []})
    elif batch.get('harness_phase') == 'review':
        batch['harness_phase'] = 'implement'


def execution_failure(batch):
    """Public stops are product questions or commit failures, not task policy."""
    if batch.get('harness_questions'):
        if batch.get('repeat_scope_context'):
            history = review_history.ledger(batch)
            record = next(r for r in history['rounds'] if r['id'] == batch['review_round'])
            return {'stage': 'review', 'stop_reason': 'scope_decision', 'summary': 'Review needs a decision on supported behavior.',
                    'blocking': batch['harness_questions'], 'next_action': 'await_answers', 'artifact': record['artifact'],
                    'repair_cycles_used': len(history['cycles']), 'max_repair_cycles': batch['max_repair_cycles'],
                    'verification_blockers': record['raw'].get('verification_blockers', [])}
        return {'stage': 'implementation', 'summary': 'A product or scope decision needs your answer.',
                'blocking': batch['harness_questions'], 'next_action': 'await_answers'}
    execution = batch.get('commit_execution', {})
    reason = execution.get('error') or batch.get('error') or 'Commit execution needs attention.'
    return {'stage': 'commit', 'summary': reason, 'blocking': [reason], 'next_action': 'inspect_owner'}


def consume_result(batch, candidate):
    # Persist consumption together with execute's phase/continuation transition.
    for record in reversed(batch.get('attempts', [])):
        if (record.get('kind') == 'issue_harness' and record.get('test_evidence_version') == test_evidence.VERSION
                and record.get('status') == 'complete' and record.get('result') == candidate):
            record['implementation_consumed'] = True
            return


def verification_action(blockers):
    if not blockers:
        return 'retry'
    categories = {b.get('category') for b in blockers}
    return ({'environment': 'verify_environment', 'evidence': 'verify_evidence', 'policy': 'review_policy'}
            .get(next(iter(categories)), 'resolve_verification_blockers') if len(categories) == 1 and None not in categories
            else 'resolve_verification_blockers')


def execute(session, state, batch, remote, *, clarification=None):
    """Use the existing batch only as a publication/commit compatibility record."""
    approved = next((i['source']['plan'] for i in state['feedback']
                     if i['kind'] == 'issue_plan' and not i.get('missing')), None)
    if not approved:
        raise ApiError('invalid_state', 'Issue execution requires its approved specification.')
    require_supported(batch)
    # Fresh start or resumption: the exact approved document must still be intact.
    document = handoff(session, state)
    batch.pop('implementation_scope_context', None)
    repeat_scope = batch.pop('repeat_scope_context', None)
    if batch.pop('harness_questions', None):
        batch['harness_phase'] = 'implement'
    batch.pop('error', None)
    batch['status'] = 'running'
    recover_capture(session, state, batch)
    if batch.get('discussion_stale'):
        batch.update(harness_phase='implement', discussion_stale=False)
        for field in ('harness_feedback', 'harness_unchanged', 'harness_repeated_rejection', 'harness_rejected_tree'):
            batch.pop(field, None)
        batch['fingerprints'] = {i['key']: i['fingerprint'] for i in session.items(state, batch['items'])}
    if repeat_scope and batch.get('harness_candidate_tree') == batch['checkpoint']['tree']:
        # Reassess the existing candidate against the clarification before
        # authorizing any implementation. An allowance increase is not an answer.
        batch['harness_phase'] = 'review'
    feedback = batch.get('harness_feedback', []) or [
        {'title': i.get('title'), 'comments': i.get('comments', [])}
        for i in session.items(state, batch['items']) if i['kind'] != 'issue_plan']
    if clarification:
        prior = batch.get('harness_review' if repeat_scope else 'harness_candidate', {})
        feedback.append({**clarification, 'prior_findings': prior.get('findings', [])})
        batch['harness_feedback'] = feedback
    implementation_feedback = feedback
    from .owner_fixes import check_fresh
    from . import session_trace
    while True:
        check_fresh(session, state, batch)
        session.save(state)
        if review_history.enabled(batch):
            session_trace.review_progress(len(review_history.ledger(batch)['cycles']), batch['max_repair_cycles'])
        if batch.get('harness_phase') not in ('review', 'adjudication', 'review_decision'):
            before = batch['checkpoint']['tree']
            guidance = issue_supervision.guidance(session, state, batch, approved)
            candidate = batch.pop('harness_recovered_result', None) or report(session, state, batch, approved, implementation_feedback + guidance)
            batch['harness_candidate'] = candidate
            batch['harness_candidate_tree'] = batch['checkpoint']['tree']
            if candidate['status'] == 'needs_input':
                consume_result(batch, candidate)
                batch.update(status='paused', harness_questions=candidate['questions'])
                if review_history.enabled(batch) and batch.get('repeat_repair_scope_version'):
                    batch['implementation_scope_context'] = review_history.context_identity(session, state, batch)
                session.save(state)
                return session.view(state)
            if candidate['status'] == 'blocked_external':
                consume_result(batch, candidate)
                session.save(state)
                raise ApiError('blocked_external', candidate['summary'])
            if candidate['status'] != 'ready':
                consume_result(batch, candidate)
                # Continue the same harness conversation. Do not review or replay
                # test commands for an implementation that says it is unfinished.
                unchanged = batch.get('harness_unchanged', 0) + 1 if before == batch['checkpoint']['tree'] else 0
                batch['harness_unchanged'] = unchanged
                if unchanged >= 3:
                    raise ApiError('automation_failed', 'Implementation repeatedly returned without a candidate or source progress.', summary=candidate['summary'])
                batch['trace_next'] = session_trace.decision('continue_implementation', sources=[batch.get('trace_candidate')], summary=candidate['summary'])
                implementation_feedback = feedback + ['Continue the approved implementation to a complete candidate; own testing and debugging.']
                continue
            commands = issue_candidate.selection(session, state, batch)
            if commands:
                cycle = batch['review_history']['cycles'][-1]['id']
                reply = issue_candidate.check(session, state, batch, commands, batch['checkpoint']['tree'])
                if reply['failed'] and batch.get('check_return_cycle') != cycle:
                    batch['check_return_cycle'] = cycle
                    implementation_feedback = feedback + ['Correct the verified failure: ' + json.dumps(reply)]
                    batch['harness_feedback'] = implementation_feedback
                    consume_result(batch, candidate)
                    session.save(state)
                    continue
                issue_candidate.promote(batch, reply)
            batch['harness_unchanged'] = 0
            batch['harness_phase'] = 'review'
            consume_result(batch, candidate)
            session.save(state)
        if batch.get('issue_recovery_version') == 3:
            failure = issue_recovery_checks.gate(session, state, batch, approved)
            if failure:
                cycle = batch['review_history']['cycles'][-1]['id']
                if failure['status'] == 'fail' and batch.get('check_return_cycle') != cycle:
                    batch['check_return_cycle'] = cycle
                    implementation_feedback = feedback + ['Correct the verified recovery check: ' + failure['summary']]
                    batch.update(harness_feedback=implementation_feedback, harness_phase='implement')
                    session.save(state)
                    continue
                raise ApiError('blocked_external', 'Supervised repair check: ' + failure['summary'],
                               next_action=failure['next_action'])
        saved_stop = batch.get('review_stop') if review_history.enabled(batch) else None
        adjudication_only = batch.get('harness_phase') == 'adjudication'
        saved_decision = batch.get('review_decision')
        if adjudication_only or saved_decision or saved_stop and saved_stop['code'] == 'repair_limit':
            from types import SimpleNamespace
            from .storage import hash_file
            record = next(r for r in review_history.ledger(batch)['rounds'] if r['id'] == (saved_stop or saved_decision or {}).get('round', batch.get('review_round')))
            if hash_file(Path(record['artifact'])) != record['artifact_hash']:
                raise ApiError('invalid_artifact', 'Saved acceptance synthesis changed.')
            value = (acceptance.adjudicate(session, state, batch, approved, record)
                     if batch.get('harness_phase') == 'adjudication' else record.get('projected', record['raw']))
            result = SimpleNamespace(value=value, artifact=record['artifact'])
            review = acceptance.project_issue(value)
        else:
            result, review = acceptance.review_issue(session, state, batch, approved)
        acceptance_trace = (session_trace.marked('acceptance_result') if adjudication_only else None) or session_trace.reference(result.artifact)
        if acceptance_trace:
            batch['trace_acceptance'] = acceptance_trace
        blockers = result.value.get('verification_blockers', [])
        if (blockers and result.value['assessment'] == 'incomplete'
                and acceptance.blocking_findings(result.value) and not result.value['questions']):
            # Partial verification can establish defects, but never acceptance.
            # Keep the original incomplete artifact/ledger and project repair only.
            review = acceptance.project_issue({**result.value, 'assessment': 'changes_requested'})
        repairable = review is not None and review['status'] == 'changes_requested' and review['findings']
        if (blockers and review_history.enabled(batch) and not result.value.get('questions')
                and (not repairable or not (adjudication_only or saved_stop or saved_decision))
                and issue_verification.collect(session, state, batch, blockers)):
            session_trace.decision('verification_evidence_available', sources=batch.get('trace_verification', []), key=batch.get('harness_candidate_tree'))
            continue  # Reassess the same tree with the receipts before allocating a repair.
        matched = issue_verification.matching_blockers(session, state, batch, blockers)
        if matched:
            session_trace.decision('verification_receipt_matched', sources=[acceptance_trace],
                                   summary=json.dumps(matched, sort_keys=True), key=batch.get('review_round'))
        if review is None or (review_history.enabled(batch) and blockers
                              and not repairable and review['status'] != 'needs_input'):
            # An incomplete review writes no proof. The phase stays 'review', so
            # resume reruns only the stages that lack valid evidence.
            failed_projects = sorted({name for stage in batch.get('attempts', [])[-1].get('stages', {}).values()
                                      for name in stage.get('environment_failures', [])}) if batch.get('attempts') else []
            for check in batch.get('verification_runs', []):
                project_name = check.get('environment_setup_failed')
                if (isinstance(project_name, str) and check.get('tree') == batch['checkpoint']['tree']
                        and check.get('epoch') == batch.get('review_reruns', {}).get('synthesis')
                        and project_name not in failed_projects):
                    failed_projects.append(project_name)
            action = ('inspect_verification_receipts' if matched and all(
                b.get('category') in ('evidence', 'policy') and b['command'] in matched for b in blockers)
                else verification_action(blockers))
            raise ApiError('review_incomplete', 'Acceptance review could not finish: ' + result.value['summary'],
                           summary=result.value['summary'], artifact=str(result.artifact), environment_failures=failed_projects,
                           verification_blockers=result.value.get('verification_blockers', []),
                           **({'matching_receipts': matched} if matched else {}), next_action=action)
        if review_history.enabled(batch):
            record = next(r for r in review_history.ledger(batch)['rounds'] if r['id'] == batch['review_round'])
            if review['status'] == 'changes_requested' and batch.get('harness_counted_rejection') != record['id']:
                repeated = batch.get('harness_rejected_tree') == batch['checkpoint']['tree']
                batch['harness_repeated_rejection'] = batch.get('harness_repeated_rejection', 0) + 1 if repeated else 1
                batch['harness_rejected_tree'] = batch['checkpoint']['tree']
                batch['harness_counted_rejection'] = record['id']
            if review['status'] == 'changes_requested' and batch.get('harness_repeated_rejection', 0) >= 3:
                raise ApiError('automation_failed', 'The same unchanged candidate was repeatedly rejected.',
                               summary='; '.join(review['findings']))
            if record['disputes'] and record['completed'] and not (adjudication_only or saved_decision or saved_stop):
                value = acceptance.adjudicate(session, state, batch, approved, record)
                review = acceptance.project_issue(value)
        if not blockers and (test_evidence.references(batch) or issue_verification.references(batch)):
            batch['harness_evidence_proof'] = {'tree': batch['checkpoint']['tree'], 'bundles': test_evidence.references(batch),
                                               'controller_verification': issue_verification.references(batch)}
        if review_history.enabled(batch) and review['status'] == 'changes_requested':
            missing = review_history.ungrounded_repeats(batch, record, document['text'])
            if missing:
                review = dict(review, status='needs_input', questions=record['raw'].get('questions') or [
                    f"Which inputs or operating conditions must be supported for {record['lineage'][f['id']]} (“{f['title']}”)?"
                    for f in missing])
        batch['harness_review'] = review
        batch['harness_review_tree'] = batch['checkpoint']['tree']
        if review['status'] == 'needs_input':
            batch.update(status='paused', harness_questions=review['questions'])
            if review_history.enabled(batch) and batch.get('repeat_repair_scope_version'):
                batch['repeat_scope_context'] = review_history.context_identity(session, state, batch)
            session.save(state)
            return session.view(state)
        if adjudication_only and review['status'] != 'ready':
            batch['review_decision'] = {'round': batch['review_round'],
                'context': review_history.context_identity(session, state, batch)}
            batch['harness_phase'] = 'review_decision'
            batch['review_adjudication_authorization']['status'] = 'complete'
            session.save(state)
            raise ApiError('needs_attention', 'Adjudication is complete; blocking findings require a normal resume for repair.',
                           stage='repair', stop_reason='adjudication_complete', next_action='resume_repair',
                           repair_cycles_used=len(review_history.ledger(batch)['cycles']),
                           max_repair_cycles=batch['max_repair_cycles'],
                           disputed_findings=record['disputes'], artifact=record['artifact'])
        if review['status'] != 'ready':
            repeated = batch.get('harness_rejected_tree') == batch['checkpoint']['tree']
            round_id = batch.get('review_round') if review_history.enabled(batch) else None
            if round_id is None or batch.get('harness_counted_rejection') != round_id:
                batch['harness_repeated_rejection'] = batch.get('harness_repeated_rejection', 0) + 1 if repeated else 1
                batch['harness_rejected_tree'] = batch['checkpoint']['tree']
                batch['harness_counted_rejection'] = round_id
            if batch['harness_repeated_rejection'] >= 3:
                raise ApiError('automation_failed', 'The same unchanged candidate was repeatedly rejected.', summary='; '.join(review['findings']))
            # Repair concrete findings while retaining outstanding verification.
            feedback = list(review['findings']) or [review['summary']]
            if repeat_scope and clarification:
                feedback.append(clarification)
                clarification = None
            if blockers:
                for blocker in blockers:
                    detail = dict(blocker)
                    if blocker.get('category') in ('evidence', 'policy') and blocker['command'] in matched:
                        detail['matching_receipt_sha256'] = matched[blocker['command']]
                    feedback.append('Verification still required (do not claim acceptance until resolved): '
                                    + json.dumps(detail, sort_keys=True))
            implementation_feedback = feedback
            if review_history.enabled(batch):
                record = next(r for r in review_history.ledger(batch)['rounds'] if r['id'] == batch['review_round'])
                binding = issue_recovery_checks.contract(state, batch, approved) if batch.get('issue_recovery_version') == 3 else None
                try:
                    cycle = review_history.allocate(batch, record, feedback)
                    issue_supervision.schedule(batch, cycle, record, binding)
                    batch['trace_next'] = session_trace.decision('repair_allocated', sources=[acceptance_trace], summary=review['summary'], key=record['id'])
                except ApiError as exc:
                    if exc.code != 'repair_limit':
                        raise
                    batch['review_stop']['context'] = review_history.context_identity(session, state, batch)
                    session.save(state)
                    if binding:
                        issue_supervision.diagnose_limit(session, state, batch, approved, record, binding)
                        review_history.raise_stop(batch)
                    raise
                session.save(state)  # Allocation and implementation transition precede the provider.
            else:
                batch.update(harness_feedback=feedback, harness_phase='implement')
            continue
        check_fresh(session, state, batch)
        tree = batch['checkpoint']['tree']
        outcomes = review['outcomes']
        proof = {'summary': review['summary'], 'checks': review['checks'], 'outcomes': outcomes,
                 'complete': True, 'blocking': []}
        # A completed boundary is a commit record, never an execution task.
        task = next((t for t in batch['tasks'] if t['id'] == 'approved-specification'), None)
        before = batch.get('harness_before', batch['checkpoint'])
        covered = {k for t in batch['tasks'] for k in t['items']}
        if task is None and (before['tree'] != tree or not set(batch['items']) <= covered):
            task = {'id': 'approved-specification', 'items': batch['items'], 'depends_on': [],
                    'before': before,
                    'rationale': 'Implement the approved specification', 'repairs': 0,
                    'expected': [{'item': k, 'outcome': 'Approved scope satisfied'} for k in batch['items']]}
            batch['tasks'].append(task)
        if task is not None:
            task.update(status='complete', after=batch['checkpoint'], review=proof)
        if adjudication_only:
            batch['review_adjudication_authorization']['status'] = 'complete'
            batch['harness_phase'] = 'review'
        batch.update(status='ready', review=proof, review_tree=tree, final_tree=tree,
                     completed_at=now(), verified_items=batch['items'],
                     verified_fingerprints={i['key']: i['fingerprint'] for i in session.items(state, batch['items'])},
                     verified_base=owner_change(state)['target']['head'])
        owner_commit_plan.update(session, batch, batch['baseline'])
        session.save(state)
        return owner_auto_commit.execute(session, state, batch, remote) if batch.get('auto_commit') else session.view(state)
