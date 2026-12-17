"""Read-only, clone-local views of issue workflows. Never acquire execution locks."""
import re
import time

from . import operations, review_target, session_report, session_trace, usage
from .common import ApiError, digest, git, read_json, state_root
from .forge import adapter, restore


GROUPS = ('attention', 'running', 'ready', 'complete')
INVALID = (ApiError, OSError, KeyError, TypeError, ValueError, AttributeError, OverflowError)


def directory(root, project, common):
    return root / 'issues-v1' / digest([project.storage_key, common])[:32]


def repositories(root, common, cwd):
    projects = review_target.remote_projects(cwd, 'github')
    # Identify projects without remotes from a single intact session per directory.
    known = {directory(root, project, common) for project in projects}
    for base in (root / 'issues-v1').glob('*'):
        if base in known:
            continue
        for file in base.glob('issue-*/session.json'):
            try:
                state = read_json(file)
                project = restore(state, 'github')
                if base != directory(root, project, state['git_common_dir']):
                    continue
                if state['git_common_dir'] == common:
                    projects.add(project)
                break
            except INVALID:
                continue
    return sorted(p.repository for p in projects)


def operation_status(path, state):
    identity = state.get('operation_id')
    if not identity:
        return None
    if not isinstance(identity, str) or not re.fullmatch('[a-f0-9]{32}', identity):
        return 'unknown'
    try:
        record = read_json(state_root() / 'operations' / (identity + '.json'))
        if (record.get('operation_id') != identity or record.get('kind') != 'issue-run'
                or record.get('session') != str(path) or record.get('session_id') != state['id']
                or record.get('issue') != state['issue'] or record.get('common') != state['git_common_dir']
                or record.get('forge_project') != restore(state).saved()):
            return 'unknown'
        status = record.get('status')
        if status != 'running':
            return status if status in ('stopped', 'failed', 'cancelled') else 'unknown'
        pid = record.get('pid')
        if type(pid) is not int or pid <= 0 or not record.get('start'):
            return 'unknown'
        return 'running' if operations.process_start(pid) == record['start'] else 'interrupted'
    except INVALID:
        return 'unknown'


def activity(path, state, operation):
    try:
        trace = session_trace.validate(read_json(path / 'execution-trace.json'), state['id'])
    except INVALID:
        return None, 'unknown', None, {}
    invocation = trace['invocations'][-1] if trace['invocations'] else {}
    if operation == 'running':
        # The operation may already be visible while the trace still describes a prior run.
        if invocation.get('operation_id') != state['operation_id']:
            seconds, _ = session_report.processing_time(trace['invocations'])
            return seconds, 'partial' if seconds is not None else 'unknown', None, {}
        start = invocation.get('started_monotonic')
        if invocation.get('status') == 'running' and type(start) in (float, int):
            # This trace is a local copy. Never persist an in-flight estimate.
            elapsed = time.monotonic() - start
            if elapsed >= 0:
                invocation['seconds'] = elapsed
    seconds, coverage = session_report.processing_time(trace['invocations'])
    stages = [stage for stage in trace['stages'] if stage['invocation'] == invocation.get('id')
              and not stage['role'].startswith('control/')]
    stage = next((s for s in reversed(stages) if s['status'] == 'running'), stages[-1] if stages else {})
    return seconds, coverage, stage.get('role'), invocation


def disposition(state, operation, invocation, stage):
    """Use verified activity before old wait/error fields retained across a resume."""
    if operation == 'running':
        label = re.sub(r'[-_/]', ' ', stage).capitalize() if stage else 'Running'
        return 'running', label, 'monitor'
    if operation == 'unknown' or (operation is None and invocation == 'running'):
        return 'attention', 'Activity unverified', 'inspect'
    if any(a.get('status') == 'submitting' and ('body' in a or key == 'create-pr')
           for key, a in state.get('actions', {}).items()):
        return 'attention', 'Uncertain write', 'inspect_writes'
    if operation in ('interrupted', 'cancelled', 'failed'):
        return 'attention', operation.capitalize(), 'inspect'
    error = state.get('error') or {}
    if error:
        code = error['code']
        if code == 'uncertain':
            return 'attention', 'Uncertain write', 'inspect_writes'
        return 'attention', code.replace('_', ' ').capitalize(), error.get('next_action') or 'inspect'
    if invocation in ('interrupted', 'running'):
        return 'attention', 'Interrupted', 'inspect'
    phase = state['phase']
    if phase == 'complete':
        return 'complete', 'No change needed' if state.get('waiting') == 'no_change' else 'Complete', 'none'
    if phase == 'ready':
        return 'ready', 'Ready for review', 'review_pr'
    if phase == 'waiting':
        if state.get('waiting') == 'answers':
            return 'attention', 'Answer questions', 'await_answers'
        if state.get('waiting') == 'approval':
            return 'attention', f"Approve plan v{state['plan']['revision']}", 'await_approval'
    if phase == 'blocked':
        return 'attention', 'Blocked', 'inspect'
    return 'attention', 'Paused' if operation else 'Activity unverified', 'inspect'


def read_issue(path, project, common, number, detail=False):
    state = read_json(path / 'session.json')
    if (not isinstance(state, dict) or state.get('kind') != 'issue' or state.get('format_version') != 1
            or state.get('git_common_dir') != common or restore(state, 'github') != project
            or type(state.get('issue')) is not int or state['issue'] != number
            or not all(isinstance(state.get(key), str) and state[key] for key in ('id', 'phase', 'title'))):
        raise ApiError('invalid_session', 'Issue workflow identity or format is invalid.')
    operation = operation_status(path, state)
    seconds, coverage, stage, invocation = activity(path, state, operation)
    group, status, action = disposition(state, operation, invocation.get('status'), stage)
    progress = state.get('review_progress') or {}
    error = state.get('error') or {}
    if operation == 'running':
        progress, error = invocation, {}
    forge = adapter('github')
    row = dict(issue=number, title=state['title'], pr=state.get('pr'), phase=state['phase'],
               group=group, status=status, next_action=action, stage=stage or progress.get('stage'),
               processing_seconds=seconds, processing_coverage=coverage,
               repair_cycles_used=error.get('repair_cycles_used', progress.get('repair_cycles_used')),
               max_repair_cycles=error.get('max_repair_cycles', progress.get('max_repair_cycles')))
    if detail:
        row.update(session_id=state['id'], sequence=state['sequence'], repository=project.repository,
                   issue_url=forge.url(project, number, 'issue'),
                   pr_url=forge.url(project, state['pr']) if state.get('pr') else None,
                   worktree=state.get('worktree'), viewer=state.get('viewer'),
                   error=error.get('message'), usage=usage.summary(path))
    return row


def dispatch(request):
    detail = request['command'] == 'issue-status'
    number = request.get('issue')
    if (request.get('pr') is not None or (detail and (type(number) is not int or number < 1))
            or (not detail and number is not None)):
        raise ApiError('invalid_request', 'Use a positive issue number for issue-status only.')
    cwd = request.get('cwd', '.')
    common = git(['rev-parse', '--path-format=absolute', '--git-common-dir'], cwd=cwd).stdout.strip()
    root = state_root()
    repository = request.get('repository')
    if not repository:
        choices = repositories(root, common, cwd)
        if len(choices) != 1:
            if detail:
                raise ApiError('invalid_request', 'Choose a GitHub repository.')
            return dict(repository=None, repositories=choices, issues=[])
        repository = choices[0]
    project = review_target.project_for(repository, 'github')
    base = directory(root, project, common)
    if detail:
        try:
            return read_issue(base / f'issue-{number}', project, common, number, detail=True)
        except INVALID as exc:
            raise ApiError('invalid_session', f'Cannot read saved workflow for issue #{number}.') from exc
    rows = []
    for path in base.glob('issue-*'):
        if not re.fullmatch(r'issue-[1-9][0-9]*', path.name) or not (path / 'session.json').is_file():
            continue
        number = int(path.name[6:])
        try:
            rows.append(read_issue(path, project, common, number))
        except INVALID:
            rows.append(dict(issue=number, title='Unreadable workflow', group='attention',
                             status='Invalid saved state', next_action='inspect'))
    rows.sort(key=lambda row: (GROUPS.index(row['group']), -row['issue']))
    return dict(repository=project.repository, issues=rows)
