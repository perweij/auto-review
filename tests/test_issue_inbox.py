"""Read-only workflow monitoring across the CLI and API."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'lib'))
from pr_review import issue_inbox, operations, session_trace
from pr_review.application import dispatch
from pr_review.common import ApiError, atomic_json, command, digest, locked, state_root
from pr_review.events import emit, event_sink
from pr_review.forge import adapter


class InboxTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.cwd = Path(temp.name).resolve()
        env = patch.dict(os.environ, XDG_STATE_HOME=str(self.cwd / 'state'))
        env.start()
        self.addCleanup(env.stop)
        self.git('init', '-q')
        self.git('remote', 'add', 'origin', 'git@github.com:Org/Repo.git')
        self.common = str(self.cwd / '.git')
        self.project = adapter('github').project('org/repo')
        self.base = issue_inbox.directory(state_root(), self.project, self.common)
        self.request = dict(command='issue-discover', cwd=str(self.cwd))

    def git(self, *args):
        subprocess.run(['git', *args], cwd=self.cwd, check=True)

    def save(self, number, **fields):
        state = dict(kind='issue', format_version=1, issue=number, sequence=3, id=f'id-{number}',
                     git_common_dir=self.common, repository=self.project.repository,
                     forge_project=self.project.saved(), title=f'Issue {number}',
                     phase='waiting', waiting='approval', plan={'revision': 2})
        state.update(fields)
        path = self.base / f'issue-{number}'
        atomic_json(path / 'session.json', state)
        return path

    def rows(self):
        return dispatch(self.request)['issues']

    def detail(self, number):
        return dispatch(dict(self.request, command='issue-status', issue=number))

    def cli(self, *args):
        return subprocess.run([ROOT / 'bin/fix-issue', '--list', *args], cwd=self.cwd,
                              capture_output=True, text=True)

    def test_local_only_during_execution_and_no_state_changes(self):
        for number in range(1, 101):
            self.save(number)
        self.save(4, phase='ready', pr=14)
        self.save(5, phase='complete', waiting='no_change')
        self.save(6, phase='working', error={'code': 'repair_limit', 'message': 'Allowance exhausted',
                  'repair_cycles_used': 3, 'max_repair_cycles': 3, 'next_action': 'increase_repair_limit'})
        self.save(7, waiting='answers')
        self.save(8, error={'code': 'uncertain'})
        self.save(9, phase='working', error={'code': 'review_incomplete'}, worktree='/tmp/wt')
        def snapshot():
            return {f: f.stat().st_mtime_ns for f in state_root().rglob('*')}
        before = snapshot()
        with patch('pr_review.issues.collect_eligibility_facts', side_effect=AssertionError), \
                patch('pr_review.issues.Workflow', side_effect=AssertionError), \
                patch('pr_review.common.command', wraps=command) as commands, \
                locked(self.cwd / ".git/fix-issue-locks" / (digest([self.project.repository, 9]) + ".lock")):
            rows = self.rows()
            detail = self.detail(9)
            self.assertTrue(all(call.args[0][0] == 'git' and call.args[0][5] in ('rev-parse', 'config')
                                for call in commands.call_args_list))
        self.assertEqual(before, snapshot())
        self.assertEqual(100, len(rows))
        self.assertEqual(['ready', 'complete'], [row['group'] for row in rows[-2:]])
        by_number = {row['issue']: row for row in rows}
        self.assertEqual('Approve plan v2', by_number[1]['status'])
        self.assertEqual('await_answers', by_number[7]['next_action'])
        self.assertEqual('inspect_writes', by_number[8]['next_action'])
        self.assertEqual(3, by_number[6]['repair_cycles_used'])
        self.assertEqual('increase_repair_limit', by_number[6]['next_action'])
        self.assertEqual('/tmp/wt', detail['worktree'])
        self.assertEqual('unavailable', detail['usage']['coverage'])
        self.assertNotIn('usage', by_number[9])
        self.assertEqual(rows, json.loads(self.cli('--json').stdout)['issues'])
        output = self.cli().stdout
        self.assertIn('Needs your attention', output)
        self.assertIn('repairs 3/3', output)
        self.assertIn('PR #14', output)

    def test_identity_and_missing_remote(self):
        self.save(4)
        self.git('remote', 'add', 'upstream', 'https://github.com/else/repo')
        result = dispatch(self.request)
        self.assertIsNone(result['repository'])
        self.assertEqual(['github.com/else/repo', 'github.com/org/repo'], result['repositories'])
        self.assertEqual([], dispatch(dict(self.request, repository='else/repo'))['issues'])
        self.assertEqual(1, self.cli().returncode)
        self.assertIn('#4', self.cli('-R', 'org/repo').stdout)
        self.git('remote', 'remove', 'origin')
        self.git('remote', 'remove', 'upstream')
        self.assertEqual([4], [r['issue'] for r in self.rows()])
        clone = self.cwd / 'other'
        self.git('init', '-q', str(clone))
        self.assertEqual([], dispatch(dict(self.request, cwd=str(clone), repository='org/repo'))['issues'])

    def test_linked_worktree_uses_same_inbox(self):
        self.save(12)
        self.git('-c', 'user.name=Test', '-c', 'user.email=test@example.com',
                 'commit', '-q', '--allow-empty', '-m', 'Initial commit')
        checkout = self.cwd / 'linked'
        self.git('worktree', 'add', '--detach', '-q', str(checkout))
        self.assertEqual(self.rows(), dispatch(dict(self.request, cwd=str(checkout)))['issues'])

    def test_live_cli_reader_and_abrupt_exit(self):
        # Kill a separate process to leave a genuine orphaned operation record.
        path = self.save(12)
        process = subprocess.Popen([sys.executable, '-u', '-c', """
import signal, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from pr_review.common import atomic_json, read_json
from pr_review.operations import operation
path = Path(sys.argv[2])
state = read_json(path / 'session.json')
with operation(dict(kind='issue-run', session=str(path), session_id=state['id'], issue=12,
                    common=state['git_common_dir'], forge_project=state['forge_project'])) as record:
    state['operation_id'] = record['operation_id']
    atomic_json(path / 'session.json', state)
    print('ready')
    signal.pause()
""", str(ROOT / 'lib'), str(path)], stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual('ready', process.stdout.readline().strip())
            self.assertEqual('running', json.loads(self.cli('--json').stdout)['issues'][0]['group'])
        finally:
            process.kill()
            process.wait(timeout=10)
            process.stdout.close()
        self.assertEqual('Interrupted', self.detail(12)['status'])

    def test_corruption_and_legacy_work_are_isolated(self):
        path = self.save(1, phase='working')
        (path / 'execution-trace.json').write_text('broken')
        self.save(2, git_common_dir='/other')
        (self.save(3) / 'session.json').write_text('broken')
        self.save(4, phase='ready')
        rows = self.rows()
        self.assertEqual(['Invalid saved state', 'Invalid saved state', 'Activity unverified',
                          'Ready for review'], [r['status'] for r in rows])
        self.assertEqual('unknown', self.detail(1)['processing_coverage'])
        for number in (2, 3, 5, True, 0, '../1'):
            with self.assertRaises(ApiError):
                self.detail(number)

    def test_operation_liveness_and_trace_coverage(self):
        path = self.save(1)
        trace = dict(version=2, session_id='id-1', executions=[], transitions=[],
                     invocations=[dict(id='first', status='completed', seconds=99), dict(id='second', status='running')],
                     stages=[dict(id='stage', role='planning', sequence=1, invocation='second', key='key',
                                  choice={}, context={}, inputs=[], call_ids=[], status='running', outcome='')])
        atomic_json(path / 'execution-trace.json', trace)
        self.assertEqual('Activity unverified', self.rows()[0]['status'])
        with operations.operation(dict(kind='issue-run', session=str(path), session_id='id-1', common=self.common,
                                       forge_project=self.project.saved(), issue=1)) as record:
            self.save(1, operation_id=record['operation_id'], error={'code': 'old_error'})
            self.assertIsNone(self.detail(1)['stage'])
            trace['invocations'][-1]['operation_id'] = record['operation_id']
            atomic_json(path / 'execution-trace.json', trace)
            row = self.rows()[0]
            self.assertEqual('running', row['group'])
            self.assertEqual('planning', row['stage'])
            self.assertEqual(99, row['processing_seconds'])
            self.assertEqual('partial', row['processing_coverage'])
            with patch('pr_review.operations.process_start', return_value='reused'):
                self.assertEqual('Interrupted', self.rows()[0]['status'])
            self.save(2, operation_id=record['operation_id'])
            self.assertEqual('Activity unverified', self.detail(2)['status'])
        trace['invocations'][-1].update(status='completed', seconds=101)
        atomic_json(path / 'execution-trace.json', trace)
        self.save(1, operation_id=record['operation_id'])
        self.assertEqual(200, self.detail(1)['processing_seconds'])
        self.assertEqual('Approve plan v2', self.detail(1)['status'])

    def test_issue_run_registers_once_and_can_be_read_while_locked(self):
        from test_issues import facts
        events = []
        def run(flow):
            with operations.operation(dict(kind='owner-fix')):
                emit('progress', message='running')
                session_trace.review_progress(2, 5)
                live = self.detail(12)
                self.assertEqual('running', live['group'])
                self.assertEqual(2, live['repair_cycles_used'])
                self.assertEqual(5, live['max_repair_cycles'])
                self.assertGreaterEqual(live['processing_seconds'], 0)
            flow.state.update(phase='waiting', waiting='answers')
            return flow.result('answers', 2, 'await_answers')
        with patch('pr_review.issues.collect_eligibility_facts', return_value=facts()), \
                patch('pr_review.issues.Workflow.run', run), event_sink(lambda kind, **fields: events.append((kind, fields))):
            dispatch(dict(self.request, command='issue-run', issue=12))
        started = [fields for kind, fields in events if kind == 'started']
        self.assertEqual(1, len(started))
        self.assertIn('running', Path(started[0]['log_path']).read_text())
        self.assertEqual('Answer questions', self.detail(12)['status'])
        self.assertEqual('complete', self.detail(12)['processing_coverage'])

    def test_capabilities_and_invalid_combinations(self):
        capabilities = dispatch({'command': 'capabilities'})
        self.assertIn('issue-inbox', capabilities['features'])
        for command in ('issue-discover', 'issue-status'):
            self.assertIn(command, capabilities['commands'])
            with self.assertRaises(ApiError):
                dispatch(dict(self.request, command=command, forge='gitlab'))
        for args in (('-i', '1'), ('--yolo',), ('--generate-json-config', 'new.json'), ('--max-runtime', 'none')):
            self.assertEqual(2, self.cli(*args).returncode)
        self.assertFalse((self.cwd / 'new.json').exists())
