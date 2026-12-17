"""Terminal adapter for issue coordination services."""
import argparse
import contextlib
import json
import os
import sys
from .application import dispatch
from .common import ApiError, local_sessions
from .events import event_sink
from .processes import cancellation_scope
from . import cli_settings


def parser():
    result = cli_settings.Parser(prog='fix-issue', description='Plan GitHub issues and delegate approved implementation to a coding harness.')
    target = result.add_mutually_exclusive_group(required=False)
    target.add_argument('--list', action='store_true', help='list saved issue workflows locally without contacting GitHub')
    target.add_argument('-i', '--issue', type=int)
    target.add_argument('-p', '--pr', type=int)
    result.add_argument('--forge', default=None, help='forge implementation (default: github)')
    result.add_argument('-R', '--repo', dest='repository')
    result.add_argument('-f', '--force', action='store_true', help='override issue/PR assignment checks only')
    approval = result.add_mutually_exclusive_group()
    approval.add_argument('--yolo', action='store_true', help='skip plan approval for this invocation; questions still block')
    approval.add_argument('--approve', type=int, metavar='REV', help='record approval of this exact published plan revision')
    result.add_argument('--max-repair-cycles', type=int, default=argparse.SUPPRESS, help='positive repair-cycle allowance; new batches default to 3')
    result.add_argument('--retry-review-adjudication', action='store_true', help='retry only the saved unresolved adjudication once')
    result.add_argument('--rerun-planning', action='append', choices=('draft', 'review', 'synthesis'), default=argparse.SUPPRESS,
                        help='regenerate a planning stage and its dependents before implementation; repeat for multiple stages')
    result.add_argument('--rerun-review', action='append', choices=('reviewer-1', 'reviewer-2', 'synthesis'),
                        default=argparse.SUPPRESS, help='regenerate this saved review stage before committing; synthesis also permits a new bounded verification attempt; repeat for multiple stages')
    result.add_argument('--adopt', action='store_true', help='adopt inspected partial Owner workspace changes and reverify')
    recovery = result.add_mutually_exclusive_group()
    recovery.add_argument('--inspect-writes', action='store_true', help='show saved comment/PR intents and fresh read-back; do not send')
    recovery.add_argument('--retry-absent', metavar='ACTION', help='confirm after inspection that this uncertain action was not sent; allow a later retry')
    result.add_argument('--min-weekly-quota-remaining', type=lambda v: None if v == 'none' else float(v), default=argparse.SUPPRESS, help='none disables; stop at this remaining account weekly percentage')
    result.add_argument('--max-weekly-quota-use', type=lambda v: None if v == 'none' else float(v), default=argparse.SUPPRESS, help='none disables; maximum observed weekly percentage-point increase during active work')
    result.add_argument('--max-runtime', type=lambda v: None if v == 'none' else v, default=argparse.SUPPRESS, help='cumulative active planning and execution for new jobs; saved jobs retain their scope; e.g. 30m or 2h, none disables')
    result.add_argument('--report-session', metavar='PATH', help='generate an offline report for a version-2 issue session without resuming or publishing')
    result.add_argument('--session-report', action=argparse.BooleanOptionalAction, default=argparse.SUPPRESS, help='save execution reports and publish on completion')
    result.add_argument('--json', action='store_true')
    result.add_argument('--trust-agent-config', dest='trusted_snapshot')
    presets = result.add_mutually_exclusive_group()
    presets.add_argument('--economical', action='store_true',
                         help='Haiku/high or Terra/high defaults for every terminal issue role and new name; saved/Owner settings, files and flags take precedence')
    presets.add_argument('--expensive', action='store_true',
                         help='Fable/high or Astra/high reviewer/processing defaults; independent issue-only roles keep ordinary defaults')
    cli_settings.add_arguments(result, issue=True)
    return result


def list_issues(args):
    try:
        result = dispatch(dict(command='issue-discover', forge=args['forge'], repository=args['repository']))
        if not result['repository']:
            raise ApiError('invalid_request', 'Choose a GitHub repository with -R. ' + ', '.join(result['repositories']))
    except ApiError as exc:
        if args['json']:
            print(json.dumps(dict(outcome='failed', reason_code=exc.code, error=str(exc))))
        else:
            print('Error: ' + str(exc), file=sys.stderr)
        return 1
    if args['json']:
        print(json.dumps(result))
        return 0
    print(result['repository'])
    if not result['issues']:
        print('No saved issue workflows.')
    headings = {'attention': 'Needs your attention', 'running': 'Running',
                'ready': 'Ready for review', 'complete': 'Completed'}
    previous = None
    for row in result['issues']:
        if row['group'] != previous:
            previous = row['group']
            print('\n' + headings[previous])
        fields = [f"#{row['issue']}", ' '.join(row['title'].split()), row['status']]
        if row.get('max_repair_cycles'):
            fields.append(f"repairs {row['repair_cycles_used']}/{row['max_repair_cycles']}")
        if row.get('pr'):
            fields.append(f"PR #{row['pr']}")
        seconds = row.get('processing_seconds')
        if seconds is not None:
            minutes = int(seconds) // 60
            fields.append(f"{minutes // 60}h {minutes % 60:02}m" +
                          (' (partial)' if row['processing_coverage'] == 'partial' else ''))
        else:
            fields.append('time unknown')
        print('  ' + ' · '.join(fields))
    return 0


def main(argv=None):
    os.umask(0o077)
    cli = parser()
    args = vars(cli.parse_args(argv))
    if args.pop('list'):
        defaults = vars(cli.parse_args([]))
        if any(key not in ('forge', 'repository', 'json') and (key not in defaults or value != defaults[key])
               for key, value in args.items()):
            cli.error('--list accepts only --repo, --forge and --json')
        return list_issues(args)
    if args.get('report_session'):
        from .session_report import generate
        try:
            result, _ = generate(args['report_session'])
        except (OSError, ValueError) as exc:
            print('Error: ' + str(exc), file=sys.stderr)
            return 1
        print(json.dumps(result) if args['json'] else result['report_path'])
        return 0
    from .forge import adapter
    try:
        adapter(args.get("forge"))
    except ApiError as exc:
        print("Error: " + str(exc), file=sys.stderr)
        return 1
    if args.get('generate_json_config') is not None:
        try:
            cli_settings.generate(args['generate_json_config'], issue=True, request=args)
            return 0
        except ApiError as exc:
            print('Error: ' + str(exc), file=sys.stderr)
            return 1
    if not args.get('issue') and not args.get('pr'):
        parser().error('An issue or PR target is required unless --generate-json-config is used.')
    if any(args.get(k) is not None and args[k] < 1 for k in ('issue', 'pr', 'approve', 'max_repair_cycles')):
        parser().error('Issue, PR, revision and repair allowance must be positive integers.')
    announced_checkouts = set()
    def progress(kind, **fields):
        if fields.get("checkout"):
            if fields["checkout"] in announced_checkouts:
                return
            announced_checkouts.add(fields["checkout"])
        if kind == 'progress':
            print(fields['message'], file=sys.stderr, flush=True)
    try:
        cli_settings.prepare(args, issue=True)
        with local_sessions(), cancellation_scope(), event_sink(progress), contextlib.redirect_stdout(sys.stderr):
            operation = 'issue-recover' if args['inspect_writes'] or args['retry_absent'] is not None else 'issue-run'
            result = dispatch({'command': operation, **args})
    except (ApiError, OSError, ValueError) as exc:
        result = {'outcome': 'failed', 'error': str(exc), 'exit_code': 130 if isinstance(exc, KeyboardInterrupt) else 1}
        if getattr(exc, 'usage', None):
            result['usage'] = exc.usage
        if isinstance(exc, ApiError):
            result.update(reason_code=exc.code, details=exc.details)
            if exc.details.get('usage'):
                result['usage'] = exc.details['usage']
            result['exit_code'] = 130 if exc.code == 'cancelled' else 3 if exc.code == 'busy' else exc.details.get('exit_code', 1)
    except KeyboardInterrupt as exc:
        result = {'outcome': 'interrupted', 'exit_code': 130}
        if getattr(exc, 'usage', None):
            result['usage'] = exc.usage
    if args['json']:
        print(json.dumps(result))
    else:
        print(result['outcome'])
        for key in ('issue_url', 'pr_url', 'session', 'worktree', 'next_action', 'error', 'report_path', 'report_publication', 'report_warning'):
            if result.get(key):
                print(f'{key}: {result[key]}')
        if 'actions' in result:
            print(json.dumps(result['actions'], indent=2))
    return result['exit_code']
