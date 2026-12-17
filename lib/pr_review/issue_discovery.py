"""Explicit, bounded GitHub reads for the issue inbox."""
from datetime import datetime, timezone
from email.parser import Parser
import json
import time

from .common import ApiError, atomic_json, command, digest, locked, now, read_json, state_root

FIELDS = 'number title body state updatedAt author { login }'
PAGE = ('issues(first:50, after:$after, states:[OPEN], orderBy:{field:UPDATED_AT, direction:DESC})'
        ' { totalCount nodes { ' + FIELDS + ' } pageInfo { hasNextPage endCursor } }')
SINGLE = 'issue(number:$number) { ' + FIELDS + ' }'


def query(project, cwd, *, number=None, after=None):
    """Serialize browser requests per host across clones. No implicit retries."""
    root = state_root() / 'issue-discovery-v1' / digest(project.host)
    with locked(root / 'request.lock'):
        throttle = root / 'cooldown.json'
        previous = read_json(throttle, {})
        if previous.get('until', 0) > time.time():
            limited(previous['until'])
        owner, name = project.path.split('/')
        variables = dict(owner=owner, name=name)
        if number:
            variables.update(number=number)
            arg, selection = '$number:Int!', SINGLE
        else:
            variables.update(after=after)
            arg, selection = '$after:String', PAGE
        document = ('query($owner:String!, $name:String!, ' + arg + ') {'
                    ' repository(owner:$owner, name:$name) { nameWithOwner ' + selection + ' } }')
        result = command(['gh', 'api', '--hostname', project.host, 'graphql', '--include', '--input', '-'],
                         input_text=json.dumps(dict(query=document, variables=variables)), cwd=cwd, check=False)
        headers, _, body = result.stdout.replace('\r\n', '\n').partition('\n\n')
        status, _, fields = headers.partition('\n')
        headers = Parser().parsestr(fields)
        try:
            payload = json.loads(body)
        except ValueError:
            payload = None
        errors = payload.get('errors') if isinstance(payload, dict) else None
        message = ' '.join(filter(None, (result.stderr, str(errors or ''),
                            str(payload.get('message', '')) if isinstance(payload, dict) else '')))
        exhausted = headers.get('X-RateLimit-Remaining') == '0'
        retry = headers.get('Retry-After', '')
        reset = headers.get('X-RateLimit-Reset', '')
        throttled = (' 429' in status or 'rate limit' in message.lower() or 'rate_limited' in message.lower()
                     or bool(retry))
        if exhausted or throttled:
            failures = min(previous.get('failures', 0) + 1, 7)
            until = max(int(reset) if exhausted and reset.isdecimal() else 0,
                        time.time() + int(retry) if retry.isdecimal() else 0)
            if until <= time.time():
                until = time.time() + 60 * 2 ** (failures - 1)
            atomic_json(throttle, dict(until=until, failures=failures))
            if throttled or errors or result.returncode:
                limited(until)
        elif previous:
            throttle.unlink(missing_ok=True)
        if result.returncode or errors or not status.startswith('HTTP/') or ' 200' not in status:
            raise ApiError('github_error', message.strip() or 'GitHub issue discovery failed.')
        data = payload.get('data') if isinstance(payload, dict) else None
        repo = data.get('repository') if isinstance(data, dict) else None
        if not isinstance(repo, dict) or str(repo.get('nameWithOwner')).lower() != project.path:
            raise ApiError('invalid_response', 'Missing or mismatched GitHub repository.')
        return repo


def limited(until):
    when = datetime.fromtimestamp(until, timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')
    raise ApiError('rate_limited', 'GitHub rate limit reached. Retry after ' + when, retry_at=until)


def issue(node):
    if (not isinstance(node, dict) or type(node.get('number')) is not int or node['number'] <= 0
            or node.get('state') != 'OPEN' or not isinstance(node.get('title'), str)
            or not isinstance(node.get('body'), str) or not isinstance(node.get('updatedAt'), str)):
        raise ApiError('invalid_response', 'Incomplete GitHub issue data.')
    author = node.get('author')
    if author is not None and (not isinstance(author, dict) or not isinstance(author.get('login'), str)):
        raise ApiError('invalid_response', 'Invalid GitHub issue author.')
    return dict(issue=node['number'], title=node['title'], body=node['body'],
                updated_at=node['updatedAt'], author=author and author['login'])


def valid_row(row):
    return (isinstance(row, dict) and type(row.get('issue')) is int and row['issue'] > 0
            and all(isinstance(row.get(key), str) for key in ('title', 'body', 'updated_at'))
            and 'author' in row and (row['author'] is None or isinstance(row['author'], str)))


def cached(base):
    try:
        value = read_json(base / 'open.json')
        if (isinstance(value, dict) and isinstance(value.get('issues'), list)
                and isinstance(value.get('checked_at'), str) and type(value.get('total')) is int
                and 'after' in value and (value['after'] is None or isinstance(value['after'], str))
                and all(valid_row(row) for row in value['issues'])):
            return value
    except ApiError:
        pass
    return dict(issues=[], after=None, checked_at=None, total=None)


def page(base, project, cwd, after):
    with locked(base / 'open.lock'):
        saved = cached(base)
        if after is not None and (not after or after != saved['after']):
            raise ApiError('stale_revision', 'The issue list changed. Reopen it before loading more.')
        connection = query(project, cwd, after=after).get('issues')
        if not isinstance(connection, dict):
            raise ApiError('invalid_response', 'Missing GitHub issues.')
        info = connection.get('pageInfo')
        nodes = connection.get('nodes')
        if (not isinstance(nodes, list) or len(nodes) > 50 or type(connection.get('totalCount')) is not int
                or connection['totalCount'] < len(nodes) or not isinstance(info, dict)
                or type(info.get('hasNextPage')) is not bool):
            raise ApiError('invalid_response', 'Invalid GitHub issue pagination.')
        cursor = info.get('endCursor') if info['hasNextPage'] else None
        if info['hasNextPage'] and (not nodes or not isinstance(cursor, str) or not cursor or cursor == after):
            raise ApiError('invalid_response', 'Invalid GitHub issue pagination.')
        rows = {r['issue']: r for r in saved['issues']} if after else {}
        for node in nodes:
            row = issue(node)
            rows[row['issue']] = row
        data = dict(issues=list(rows.values()), total=connection['totalCount'], after=cursor, checked_at=now())
        atomic_json(base / 'open.json', data)
        return data


def detail(base, project, cwd, number, lookup):
    row = next((r for r in cached(base)['issues'] if r['issue'] == number), None)
    if row is None:
        file = base / 'lookups' / f'{number}.json'
        if lookup:
            node = query(project, cwd, number=number).get('issue')
            if not isinstance(node, dict) or node.get('state') != 'OPEN' or node.get('number') != number:
                raise ApiError('invalid_request', f'#{number} is not an open GitHub issue in {project.repository}.')
            row = issue(node)
            atomic_json(file, row)
        else:
            row = read_json(file)
    if not valid_row(row) or row['issue'] != number:
        raise ApiError('invalid_session', f'Issue #{number} is no longer cached. Refresh the inbox.')
    return dict(row, repository=project.repository, group='open', status='Open on GitHub',
                next_action='start_planning', issue_url=f'https://{project.repository}/issues/{number}')
