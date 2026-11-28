"""Protocol adapter and retained checkout index for GitHub branch sync."""
import json
from pathlib import Path
import sys
from uuid import uuid4
from .. import processes
from ..common import ApiError, locked, read_json
from ..storage import write_json
from ..events import emit
from ..review_target import target
from .core import followup_comment, reviewers, Refusal
from .settings import directory, effective


def metadata(project, number):
    def gh(*args):
        result = processes.run(['gh', *args], capture_files=True, timeout=15)
        if result.returncode:
            raise ApiError('sync_unavailable', result.stderr.strip() or 'GitHub status unavailable')
        return json.loads(result.stdout)
    owner, name = project.path.split('/')
    query = """query($owner:String!, $name:String!, $number:Int!) {
      repository(owner:$owner,name:$name) { pullRequest(number:$number) {
        state mergeable baseRefName headRefName baseRefOid headRefOid author { login } viewerDidAuthor
        baseRef { target { oid } } headRef { target { oid } }
      } }
    }"""
    response = gh('api', '--hostname', project.host, 'graphql', '-f', 'query=' + query,
                  '-f', 'owner=' + owner, '-f', 'name=' + name, '-F', f'number={number}')
    pr = (response.get('data', {}).get('repository') or {}).get('pullRequest')
    if not pr:
        raise ApiError('sync_unavailable', 'GitHub did not return the selected PR.')
    # The OIDs recorded on the PR can lag the branch tips after the base moves.
    for ref in ('baseRef', 'headRef'):
        live_oid = ((pr.pop(ref, None) or {}).get('target') or {}).get('oid')
        if live_oid:
            pr[ref + 'Oid'] = live_oid
        elif pr['state'] == 'OPEN':
            raise ApiError('sync_unavailable', f"Cannot read the current tip of {pr[ref + 'Name']}.")
    if pr['state'] == 'OPEN':
        comparison = gh('api', '--hostname', project.host,
                        f"repos/{project.path}/compare/{pr['baseRefOid']}...{pr['headRefOid']}?per_page=1")
        pr['behind'] = comparison['behind_by']
    return pr


def preview(root, operation):
    checkout = root / operation / 'checkout'
    admin = checkout / '.git'
    record = read_json(admin / 'sync-pr-ready.json', {})
    retry = read_json(admin / 'sync-pr-retry.json', {})
    if not record and not retry:
        return {}
    result = dict(operation=operation, checkout=str(checkout), ready=bool(record))
    if record:
        result.update(candidate=record['candidate'], original=record['original'], base=record['base'],
                      followups=followup_comment(record['candidate'], record['base'], record['followups'])
                      if record['followups'] else '', remote=record['head_target'][0], branch=record['head_target'][1])
        result['verification'] = record.get('verification', 'Prepared candidate.')
    else:
        result.update(original=retry['initial'][1][2], base=retry['base'])
    return result


def dispatch(request):
    project, number = target(request.get('pr'), request.get('repository'), request.get('forge'))
    if not project or project.forge != 'github':
        raise ApiError('unsupported_operation', 'Branch sync requires a GitHub repository.')
    repo = project.repository
    config = directory(repo)
    action = request['command'].removeprefix('sync-')
    if action == 'settings':
        return effective(repo, cli=False)
    if action == 'configure':
        pairs = request.get('reviewers')
        fixer = request.get('fixer')
        choices = pairs if isinstance(pairs, list) else []
        if (len(choices) != 2 or any(not isinstance(x, str) or len(x.split(':')) != 2
                or not all(x.split(':')) for x in choices + ([] if fixer is None else [fixer]))):
            raise ApiError('invalid_request', 'Choose MODEL:EFFORT for each role.')
        try:
            reviewers(pairs)
        except Refusal as exc:
            raise ApiError('invalid_request', str(exc)) from exc
        with locked(config / 'settings.lock'):
            write_json(config / 'settings.json', dict(reviewers=pairs, fixer=fixer))
        return effective(repo, cli=False)
    root = config / str(number)
    index = root / 'operation.json'
    def saved(pr):
        op = read_json(index, {}).get('operation')
        result = preview(root, op) if op else {}
        if result and pr['headRefOid'] != result.get('candidate') and (
                pr['baseRefOid'] != result['base'] or pr['headRefOid'] != result['original']):
            return {}
        return result

    if action == 'status':
        pr = metadata(project, number)
        return dict(pr, retained=saved(pr))
    if action not in ('prepare', 'retry', 'publish'):
        raise ApiError('invalid_request', 'Unknown branch sync operation.')
    with locked(root / 'sync.lock'):
        pr = metadata(project, number)
        if pr['state'] != 'OPEN':
            raise ApiError('invalid_request', 'Branch sync requires an open PR.')
        force = request.get('force') is True
        if not pr['viewerDidAuthor'] and not force:
            raise ApiError('ownership', 'Confirm the other author’s PR before continuing.')
        if action == 'prepare':
            if request.get('head') != pr['headRefOid'] or request.get('base') != pr['baseRefOid']:
                raise ApiError('stale_source', 'PR changed. Check branch sync again.')
            if previous := saved(pr):
                return previous
            if not pr['behind']:
                raise ApiError('invalid_request', 'The PR already contains its base.')
            op = uuid4().hex
            checkout = root / op / 'checkout'
            checkout.mkdir(parents=True, mode=0o700)
            write_json(index, dict(operation=op))
        else:
            op = read_json(index, {}).get('operation')
            if not op or op != request.get('operation'):
                raise ApiError('stale_source', 'This sync operation is no longer current.')
            checkout = root / op / 'checkout'
        settings = effective(repo, cli=False)
        args = dict(expected_head=pr['headRefOid'], expected_base=pr['baseRefOid'],
                    pr=number, repo=repo, force=force, no_push=True, reviewer=settings['reviewers'],
                    fixer=settings['fixer'] or settings['reviewers'][0])
        log = checkout.parent / (action + '.log')
        result = processes.run([sys.executable, '-Bu', str(Path(__file__).with_name('worker.py')), action, str(checkout)],
                               cwd=request.get('cwd'), input_bytes=json.dumps(args).encode(), stage='branch-sync',
                               stderr_path=log, on_line=lambda _, line: emit('progress', message=line))
        if result.returncode:
            with log.open('rb') as stream:
                stream.seek(max(0, log.stat().st_size - 1500))
                detail = stream.read().decode(errors='replace').strip()
            raise ApiError('sync_failed', detail or 'Sync stopped. Inspect the log.',
                           log=str(log), **preview(root, op))
        if action == 'publish':
            index.unlink()
            return dict(published=True)
        return preview(root, op)
