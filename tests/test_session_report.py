import json
import tempfile
import unittest
from pathlib import Path
from pr_review.session_report import generate, render, report_data, saved_summary, write_report


class ReportTest(unittest.TestCase):
    def test_parallel_reviews_count_once_in_elapsed_time(self):
        journal = dict(version=2, coverage='complete', waiting_seconds=3600, executions=[], transitions=[],
                       invocations=[dict(id='first', status='completed', seconds=600)], stages=[])
        for i, (role, seconds) in enumerate([('reviewer-1', 480), ('reviewer-2', 420), ('acceptance', 120)], 1):
            journal['stages'].append(dict(id=str(i), role=role, key=role, sequence=i, invocation='first',
                                          choice={}, context={}, inputs=[], call_ids=[], status='completed',
                                          outcome='passed', seconds=seconds))
        data = report_data(journal, {})
        self.assertEqual(600, data['processing_seconds'])
        self.assertEqual('complete', data['processing_coverage'])
        self.assertEqual(1020, sum(r['seconds'] for r in data['activities']))
        with tempfile.TemporaryDirectory() as directory:
            fields, bounded = write_report(directory, data)
            self.assertEqual(600, fields['processing_seconds'])
            self.assertEqual(600, saved_summary({'report_data_path': fields['report_data_path']})['processing_seconds'])
            for body in (bounded, Path(fields['report_path']).read_text()):
                self.assertIn('Active elapsed time: **10.0 minutes**', body)
                self.assertIn('Recorded user waiting: 60.0 minutes', body)
                self.assertIn('Cumulative activity minutes', body)
                self.assertIn('17.0 min combined', body)
                self.assertIn('| Review | 15.0 |', body)
                self.assertIn('parallel', body)
                self.assertNotIn('execution is sequential', body)
        journal['invocations'].append(dict(id='resume', status='completed', seconds=90))
        self.assertEqual(690, report_data(journal, {})['processing_seconds'])

    def test_incomplete_invocation_timing_is_explicit(self):
        journal = dict(version=2, coverage='complete', executions=[], transitions=[], stages=[],
                       invocations=[dict(id='first', status='interrupted'),
                                    dict(id='second', status='interrupted', seconds=300, timing_coverage='unknown')])
        data = report_data(journal, {})
        self.assertIsNone(data['processing_seconds'])
        self.assertEqual('unknown', data['processing_coverage'])
        self.assertEqual('partial', data['coverage'])
        self.assertIn('Active elapsed time: **unknown**', render(data))
        self.assertEqual([], data['activities'])
        journal['invocations'].append(dict(id='third', status='completed', seconds=120))
        data = report_data(journal, {})
        self.assertEqual('partial', data['processing_coverage'])
        self.assertEqual(120, data['processing_seconds'])
        self.assertIn('Active elapsed time: **2.0 minutes (partial)**', render(data))
        journal['invocations'] = [dict(id='new', status='completed', seconds=0)]
        measured_zero = report_data(journal, {})
        self.assertEqual(0, measured_zero['processing_seconds'])
        self.assertEqual('complete', measured_zero['processing_coverage'])

    def test_unknown_activity_time_is_not_counted_as_overhead(self):
        journal = dict(version=2, coverage='complete', transitions=[],
                       invocations=[dict(id='first', status='completed', seconds=60)],
                       executions=[dict(id='probe', invocation='first', role='probe', status='interrupted', call_id='1')],
                       stages=[dict(id='stage', invocation='first', role='reviewer-1', key='reviewer-1', sequence=1,
                                    choice={}, context={}, inputs=[], call_ids=[], status='completed', outcome='passed',
                                    seconds=100, timing_coverage='unknown')])
        data = report_data(journal, {})
        self.assertEqual('complete', data['processing_coverage'])
        self.assertEqual(60, data['processing_seconds'])
        self.assertEqual('partial', data['coverage'])
        body = render(data)
        self.assertNotIn('Orchestration overhead', body)
        self.assertIn('Acceptance review · unknown', body)
        self.assertIn('| Review | unknown |', body)
        self.assertIn('| Other | unknown |', body)

    def test_old_summaries_do_not_present_activity_totals_as_elapsed(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'session.json'
            path.write_text(json.dumps(dict(activities=[dict(seconds=1020)], review={'generation': 'selected'})))
            original = path.read_bytes()
            fields = dict(report_data_path=str(path), processing_seconds=1020)
            result = saved_summary(fields)
            self.assertIsNone(result['processing_seconds'])
            self.assertEqual('unknown', result['processing_coverage'])
            self.assertEqual('Reviewer', result['report_kind'])
            self.assertEqual(1020, fields['processing_seconds'])
            self.assertEqual(original, path.read_bytes())

    def test_token_labels_distinguish_measurements_reuse_and_non_model_work(self):
        from types import SimpleNamespace
        from pr_review import session_trace as trace
        for tokens, partial in ((None, False), (0, False), (17, False), (17, True)):
            with self.subTest(tokens=tokens, partial=partial), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                trace.initialize(root, 'session')
                artifact = root / 'review.md'
                with trace.operation(root, True, 'session'):
                    with trace.stage('reviewer-1', choice={'provider': 'codex', 'model': 'test', 'effort': 'low'}) as handle:
                        handle[1]['call_ids'] = ['model'] + (['unrecorded'] if partial else [])
                        artifact.write_text('Checked result')
                        trace.complete(handle, {'status': 'evidence_available'}, artifact)
                    probe = trace.begin('claude_auth_probe', SimpleNamespace(record={'id': 'probe'}))
                    trace.end(probe, SimpleNamespace(returncode=0))
                    trace.decision('boundary/complete')
                with trace.operation(root, True, 'session'):
                    trace.reuse('reviewer-1', artifact, {'status': 'evidence_available'})
                journal = json.loads((root / 'execution-trace.json').read_text())
                # Deterministic overhead, independent of clock resolution.
                for invocation in journal['invocations']:
                    invocation['seconds'] = 60
                calls = {'model': {'usage': None if tokens is None else {'total_tokens': tokens}, 'coverage': 'reported' if tokens is not None else 'unavailable'},
                         'probe': {'usage': None, 'coverage': 'unavailable', 'provider': 'claude', 'model': 'haiku', 'effort': 'low'}}
                data = report_data(journal, calls)
                original, controller, reused = [r for r in data['activities'] if r['stage']]
                self.assertEqual(tokens, original['tokens'])
                self.assertEqual(0, reused['tokens'])
                self.assertEqual('reused', reused['token_status'])
                self.assertEqual('not_applicable', controller['token_status'])
                self.assertEqual('unknown', next(r for r in data['activities'] if r['role'] == 'claude_auth_probe')['token_status'])
                self.assertTrue(all(r['token_status'] == 'not_applicable' for r in data['activities'] if r['role'] == 'Orchestration overhead'))
                body = render(data)
                expected = 'unknown' if tokens is None else str(tokens) + (' (partial)' if partial else '')
                self.assertIn(f'codex / test / low; {original["seconds"]/60:.2f} minutes; tokens: {expected}.', body)
                self.assertIn('tokens: 0 additional.', body)
                self.assertIn('controller / none / none; 0.00 minutes; tokens: not applicable.', body)
                self.assertIn('claude / haiku / low;', body)
                self.assertIn(f'| Review | {original["seconds"]/60:.1f} | {expected} |', body)
                self.assertIn('tokens: unknown.', body)  # Probe measurements are genuinely absent.
                self.assertEqual(tokens or 0, sum(r['tokens'] or 0 for r in data['activities']))
                self.assertEqual(3 if partial else 2, data['total_calls'])

    def test_token_summary_does_not_turn_unknown_categories_into_zero(self):
        from pr_review.session_report import token_text
        known = dict(tokens=7, token_status='reported')
        unknown = dict(tokens=None, token_status='unknown')
        reused = dict(tokens=0, token_status='reused')
        control = dict(tokens=None, token_status='not_applicable')
        self.assertEqual('unknown', token_text([unknown, reused, control]))
        self.assertEqual('0 additional', token_text([reused, control]))
        self.assertEqual('not applicable', token_text([control]))
        self.assertEqual('7', token_text([known, reused, control]))
        self.assertEqual('7 (partial)', token_text([known, unknown, reused, control]))

    def test_remote_urls_remain_intact_and_generated_references_are_inert(self):
        from pr_review.session_report import safe
        for url in ('https://gitlab.com/g/p/-/merge_requests/7', 'https://github.com/g/p/pull/7'):
            data = dict(activities=[], transitions=[], outcome='complete', coverage='complete',
                        reported_calls=0, total_calls=0, repairs=0, stage_numbers={},
                        review=dict(generation='selected', url=url, scope='full'))
            self.assertIn(url, render(data))
        self.assertEqual('@\u200buser #\u200b1 !\u200b1 ~\u200blabel', safe('@user #1 !1 ~label'))
        self.assertNotIn('/close', safe('/close'))
        self.assertNotIn('/home/private', safe('/home/private'))

    def test_historical_session_is_unsupported_and_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'session.json'
            path.write_text(json.dumps({'kind': 'issue', 'phase': 'ready'}))
            before = path.read_bytes()
            with self.assertRaisesRegex(ValueError, 'new issue sessions'):
                generate(directory)
            self.assertEqual(before, path.read_bytes())
            self.assertFalse((Path(directory) / 'reports').exists())

    def test_report_renders_explicit_edges_and_excludes_waits(self):
        from pr_review import session_trace as trace
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'session.json').write_text(json.dumps({'kind': 'issue', 'id': 'id', 'execution_trace_version': 2, 'phase': 'ready'}))
            trace.initialize(root, 'id')
            with trace.operation(root, True, 'id'):
                with trace.stage('planning', choice={'model': '<bad>|model'}) as handle:
                    first = trace.complete(handle, {'decision': 'plan', 'summary': 'Plan is ready'})
                trace.decision('approved', sources=[first])
            fields, body = generate(root)
            data = json.loads(Path(fields['report_data_path']).read_text())
            self.assertEqual(1, len(data['transitions']))
            self.assertIn('Plan is ready', body)
            self.assertNotIn('<bad>', body)
            self.assertIn('approved', body)
            self.assertNotIn('historical', body.lower())

    def test_shared_ledger_isolates_batch_usage_and_coverage(self):
        from pr_review import session_trace as trace
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            trace.initialize(root, 'batch')
            with trace.operation(root, True, 'batch'):
                with trace.stage('implementation') as handle:
                    handle[1]['call_ids'] = ['own-call']
                    trace.complete(handle, {'status': 'ready'})
            journal = json.loads((root / 'execution-trace.json').read_text())
            calls = {'own-call': {'usage': {'total_tokens': 12}, 'coverage': 'reported'},
                     'another-batch': {'usage': {'total_tokens': 900}, 'coverage': 'reported'}}
            data = report_data(journal, calls, shared_ledger=True)
            self.assertEqual('complete', data['coverage'])
            self.assertEqual(1, data['total_calls'])
            self.assertEqual(12, sum(row['tokens'] or 0 for row in data['activities']))
            self.assertEqual('partial', report_data(journal, calls)['coverage'])
            del calls['own-call']
            missing = report_data(journal, calls, shared_ledger=True)
            self.assertEqual('partial', missing['coverage'])
            self.assertEqual(0, missing['reported_calls'])

    def test_publication_failure_does_not_change_task_result(self):
        from pr_review.session_report import finish
        from unittest.mock import Mock, patch
        flow = Mock()
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        flow.path = temporary.name
        flow.state = {'session_report': True, 'phase': 'ready'}
        flow.writes.comment.side_effect = ValueError('lost response')
        with patch('pr_review.session_report.generate', return_value=({'report_path': '/local'}, 'body')):
            result = finish(flow, {'outcome': 'ready', 'exit_code': 0})
        self.assertEqual(0, result['exit_code'])
        self.assertEqual('ready', result['outcome'])
        self.assertEqual('incomplete', result['report_publication'])
        flow.writes.comment.assert_called_once()

    def test_issue_workflow_opt_in_persists_and_generates_at_approval(self):
        import test_issues
        from pr_review.issues import dispatch
        fixture = test_issues.IssueIntegrationTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        result = dispatch(fixture.terminal_request())
        trace_path = Path(result['session']) / 'execution-trace.json'
        self.assertEqual(2, json.loads(trace_path.read_text())['version'])
        result = dispatch(fixture.terminal_request('--session-report'))
        self.assertEqual('approval', result['outcome'])
        self.assertEqual('local-only', result['report_publication'])
        self.assertTrue(Path(result['report_path']).is_file())
        state = json.loads((Path(result['session']) / 'session.json').read_text())
        self.assertTrue(state['session_report'])
        result = dispatch(fixture.terminal_request('--no-session-report'))
        self.assertNotIn('report_path', result)
        state = json.loads((Path(result['session']) / 'session.json').read_text())
        self.assertFalse(state['session_report'])

    def test_completion_resume_uses_frozen_publication_body(self):
        from pr_review.session_report import finish
        from unittest.mock import Mock, patch
        from pr_review.common import digest
        with tempfile.TemporaryDirectory() as directory:
            flow = Mock(path=directory)
            key = 'session-report:' + digest([None, None])
            flow.state = {'session_report': True, 'phase': 'ready', 'actions': {
                key: {'body': 'frozen', 'source_body': 'frozen', 'status': 'submitting'}}}
            with patch('pr_review.session_report.generate', return_value=({}, 'changed')):
                result = finish(flow, {'outcome': 'ready', 'exit_code': 0})
            flow.writes.comment.assert_called_once_with('frozen', key)
            self.assertEqual('complete', result['report_publication'])

    def test_bounded_report_remains_below_comment_limit(self):
        rows = [dict(id=str(i), sequence=i, stage=True, context={}, category='Implementation', role='implementation',
                     provider='codex', model='x'*500, effort='high', seconds=1, tokens=None,
                     status='ready', summary='x'*4000) for i in range(500)]
        body = render(dict(activities=rows, outcome='ready', transitions=[], coverage='partial',
                           reported_calls=0, total_calls=500, repairs=0, stage_numbers={}), bounded=True)
        self.assertLess(len(body), 30000)
        self.assertIn('omitted', body)
