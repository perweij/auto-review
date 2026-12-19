"""Interactive Owner final verification through the real shared engine.

Per-task checks stay one lightweight ``owner_providers.invoke(role='review')`` call;
final verification is the engine with scripted providers, real Git and the unchanged guards.
"""
import copy
import io
from contextlib import redirect_stdout
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

import test_issue_steps
from engine_fixture import ScriptedProviders, finding
from pr_review import owner_commit, owner_contracts, owner_git, owner_providers, owner_state
from pr_review.common import ApiError


INTEGRATION_PATCH = """diff --git a/integration.txt b/integration.txt
new file mode 100644
--- /dev/null
+++ b/integration.txt
@@ -0,0 +1 @@
+integration repair
"""


class OwnerEngineTest(ScriptedProviders, unittest.TestCase):
    workspace_name = 'owner-final'

    def setUp(self):
        self.f = test_issue_steps.IssueStepsTest()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.base = self.f.fixture
        self.keys = [self.f.key]
        self.session = self.f.owner
        self.install_providers()
        self.use(final_review={'reviewer_slots': [{'id': 'reviewer-1', **self.SYNTHESIS}],
                               'synthesis': dict(self.SYNTHESIS), 'synthesis_tests': 'focused'})
        self.verdict()
        real = self.f.model

        def model(session, state, batch, role, context):
            os.environ['OWNER_WORKTREE'] = state['worktree']
            if role == 'fix' and context.get('scope'):         # the one integration repair
                self.repairs.append(context.get('review_findings'))
                (Path(state['worktree']) / 'integration.txt').write_text('integration repair\n')
                batch['checkpoint'] = owner_git.checkpoint(session, state, 'integration repair')
                return {'summary': 'Integrated', 'complete': True, 'checks': [], 'blocking': [],
                        'outcomes': [{'item': self.f.key, 'status': 'fixed', 'evidence': 'repaired'}], 'case_results': []}
            return real(session, state, batch, role, context)
        self.repairs = []
        patcher = patch('pr_review.owner_providers.invoke', side_effect=model)
        patcher.start()
        self.addCleanup(patcher.stop)

    def use(self, **changes):
        state = self.session.load()
        state['settings'].update(changes)
        self.session.save(state)

    def sync(self):
        self.state = self.session.load()
        self.batch = self.state['batches'][-1]
        return self.batch

    def candidate_sha(self):
        batch = self.sync()
        return owner_git.review_commit(self.session, batch['checkpoint']['tree'], batch['baseline'])['sha']

    def synthesis_runs(self):
        """Every synthesis run for every candidate of this session."""
        total = 0
        for path in (self.session.path / 'review-engine').glob('*/owner-final/logs/commands.json'):
            total += sum(entry['stage'] == 'synthesis' for entry in json.loads(path.read_text()))
        return total

    # ---- the real engine is the final review -----------------------------------------------------------
    def release_question(self):
        self.verdict('needs_input', findings=[finding(source='reviewer-1')], questions=['Support nested groups?'])
        value = json.loads(self.result_file.read_text())
        value['release_question'] = dict(finding='F1', behavior='Preserve nested groups in the export.',
            reference=self.f.key, quote='Implement config then pipeline.', scope_evidence='Nested exports lack a caller.',
            fix_effect='Add a nested export mode.', defer_effect='The nested export remains flat.',
            boundary='Defer nested exports without an established caller.')
        self.result_file.write_text(json.dumps(value))
        view = self.f.start(auto_commit=True)
        return view['batches'][-1]

    def test_final_scope_question_needs_no_invented_release_finding(self):
        question = 'Approve the new persistent cache with migration and backup requirements?'
        self.verdict('needs_input', questions=[question])
        batch = self.f.start(auto_commit=True)['batches'][-1]
        self.assertEqual('paused', batch['status'])
        self.assertIn(question, batch['error'])
        self.assertFalse(batch.get('release_question'))
        self.assertNotIn('commit_execution', batch)
        self.assertEqual([], self.repairs)
        runs = self.synthesis_runs()
        key = batch['scope_question']['id']
        self.assertFalse(batch['can_retry_final_recovery'])
        self.assertFalse(batch['can_investigate_recovery'])
        self.base.request('owner-fix', batch=batch['id'])
        self.assertEqual(runs, self.synthesis_runs())
        self.verdict()
        decision = 'Use the shared cache already configured by this service.'
        resumed = self.base.request('owner-fix', batch=batch['id'], question_id=key, scope_answer=decision)['batches'][-1]
        self.assertEqual('ready', resumed['status'])
        self.assertEqual(runs + 1, self.synthesis_runs())
        scope = json.loads((self.workspace() / 'context/repair_scope.json').read_text())
        self.assertEqual(decision, scope['scope_answers'][0]['answer'])
        self.assertFalse(self.base.posts)

    def test_answered_release_question_resumes_independent_review(self):
        batch = self.release_question()
        question = batch['release_question']
        self.assertEqual('paused', batch['status'])
        runs = self.synthesis_runs()
        resume = lambda **fields: self.base.request('owner-fix', batch=batch['id'], **fields)['batches'][-1]
        self.assertEqual(question, resume()['release_question'])
        self.assertEqual(runs, self.synthesis_runs())
        self.verdict(findings=[finding(source='reviewer-1')])
        value = json.loads(self.result_file.read_text())
        value['release_dispositions'] = [dict(decision=question['id'], status='deferred', finding='F1',
                                               evidence='The optional nested export remains flat.')]
        self.result_file.write_text(json.dumps(value))
        answer = dict(question_id=question['id'], release_choice='boundary', release_boundary=question['boundary'])
        batch = resume(**answer)
        self.assertEqual('complete', batch['commit_execution']['status'])
        self.assertEqual(runs + 1, self.synthesis_runs())
        self.assertEqual(question['boundary'], batch['release_answers'][0]['release_boundary'])
        self.assertEqual(batch['release_answers'], resume(**answer)['release_answers'])
        with self.assertRaisesRegex(ApiError, 'current batch'):
            resume(question_id=question['id'], release_choice='defer')
        self.assertEqual('ready', self.sync()['status'])
        from pr_review.owner_reports import root
        body = (root(self.session, batch) / 'reports/session.md').read_text()
        self.assertIn(question['defer_effect'], body)
        self.assertIn('Release decision · boundary', body)

    def test_local_task_boundary_rechecks_only_rejected_task_and_reaches_combined_review(self):
        blocker = 'Optional group metadata is missing.'
        boundary = 'Group metadata is optional. Established exports must preserve record order.'
        reviewed = []
        pending = []

        def verify(session, state, batch, role, context):
            report = self.f.model(session, state, batch, role, context)
            if role != 'review' or context['task']['rationale'] != 'pipeline':
                return report
            reviewed.append(context)
            if context['repair_scope'].get('decisions') and not pending:
                return report
            failure = pending[0] if pending else blocker
            basis = dict(blocker=failure, kind='feedback', reference=self.f.key,
                         source='Implement config then pipeline.', scenario='Export records with groups.',
                         impact=failure, reproducer='Run the grouped export fixture.')
            return dict(report, assessment='changes_requested', blocking=[failure], repair_basis=[basis])

        with patch.object(owner_providers, 'invoke', side_effect=verify):
            batch = self.f.start()['batches'][-1]
            first, target = batch['tasks']
            self.assertEqual(['complete', 'needs_attention'], [first['status'], target['status']])
            fields = dict(batch=batch['id'], task=target['id'], operation='task-boundary', body=boundary)
            with self.assertRaises(ApiError):
                self.base.request('owner-mutate', **fields, blocker='invented finding')
            before = len(self.f.calls)
            decision_file = self.base.root / 'maintainer decision.txt'
            decision_file.write_text(boundary)
            from pr_review.owner_cli import main
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(0, main(['7', 'task-boundary', '--session', self.base.path, '--batch', batch['id'],
                                          '--task', target['id'], '--body-file', str(decision_file)]))
            submitted = json.loads(output.getvalue())
            repeated = self.base.request('owner-mutate', **fields, blocker=blocker)
            self.assertEqual(submitted['revision'], repeated['revision'])
            for view in (submitted, repeated):
                saved = view['batches'][-1]
                self.assertEqual(batch['checkpoint'], saved['checkpoint'])
                self.assertEqual(first, saved['tasks'][0])
                self.assertEqual(target['review'], saved['tasks'][1]['review'])
                self.assertEqual(target['repairs'], saved['tasks'][1]['repairs'])
                self.assertEqual(1, len(saved['release_answers']))
                self.assertEqual(before, len(self.f.calls))
            answer = saved['release_answers'][0]
            self.assertEqual(target['review']['repair_basis'][0], answer['repair_basis'])
            self.assertEqual(boundary, answer['release_boundary'])
            self.assertFalse(self.base.posts)
            dirty = Path(self.session.load()['worktree']) / 'manual-edit'
            dirty.write_text('Unadopted change')
            with self.assertRaisesRegex(ApiError, 'adopt'):
                self.base.request('owner-fix', batch=batch['id'])
            dirty.unlink()
            pending.append('Previously supported export loses records.')
            rejected = self.base.request('owner-fix', batch=batch['id'])['batches'][-1]
            self.assertEqual([answer], reviewed[-1]['repair_scope']['decisions'])
            self.assertEqual([blocker], [row['blocker'] for row in reviewed[-1]['previous_blockers']])
            self.assertEqual(first, rejected['tasks'][0])
            self.assertEqual([('review', target['id'])], [(role, c['task']['id'])
                for role, c in self.f.calls[before:]])
            self.assertEqual(pending, rejected['tasks'][1]['review']['blocking'])
            self.assertEqual('needs_attention', rejected['tasks'][1]['status'])

            # The next independent finding requires its own maintainer input. A
            # separate adoption below verifies the combined-review handoff as well.
            pending.clear()
            self.verdict(findings=[finding(source='reviewer-1')])
            value = json.loads(self.result_file.read_text())
            value['release_dispositions'] = [dict(decision=answer['id'], status='deferred', finding='F1',
                                                  failed_case=None, evidence='Optional groups lack metadata.')]
            self.result_file.write_text(json.dumps(value))
            dirty.write_text('Repair supported export order.')
            result = self.base.request('owner-fix', batch=batch['id'], adopt=True)['batches'][-1]
            self.assertEqual('ready', result['status'])
            scope = json.loads((self.workspace() / 'context/repair_scope.json').read_text())
            self.assertEqual([answer], scope['decisions'])
            self.assertEqual('deferred', result['review']['release_dispositions'][0]['status'])

    def test_new_supported_regression_survives_named_deferral_and_reaches_fixer(self):
        batch = self.release_question()
        key = batch['release_question']['id']
        regression = finding('F2', source='reviewer-1', blocking=True)
        regression.update(title='Chunk boundaries reorder exported records',
                          evidence='The established consumer reads a different record order on chunked input.')
        self.verdict('changes_requested', findings=[regression])
        value = json.loads(self.result_file.read_text())
        value['release_dispositions'] = [dict(decision=key, status='reopened', finding='F2', evidence=regression['evidence'])]
        value['repair_basis'] = [dict(kind='regression', blocker='F2', reference=batch['baseline'],
            source='The existing export reader.', scenario='Export identical records split at a different boundary.',
            impact=regression['evidence'], reproducer='Compare record IDs read from flat and chunked exports.')]
        self.result_file.write_text(json.dumps(value))
        invoke = owner_providers.invoke
        supervisors = []
        def model(session, state, batch, role, context):
            if role == 'supervisor':
                # A pinned regression is checked before the first combined repair.
                supervisors.append(context)
                covers, citation = next(iter(context['input']['regression_citations'].items()))
                return dict(action='experiment', hypothesis='Chunked exports lose the integration step.',
                            focus='Restore the established record order across chunk boundaries.', patch=INTEGRATION_PATCH,
                            probes=[dict(name='chunked record order', covers=[covers], reference=citation['reference'],
                                         quote=citation['quotes'][0], predicts_pass=False, argv=['python3', '-B', '-'],
                                         stdin="from pathlib import Path\n"
                                               "raise SystemExit(0 if Path('integration.txt').is_file() else 1)\n")])
            result = invoke(session, state, batch, role, context)
            if role == 'fix' and context.get('scope'):
                self.verdict()
                accepted = json.loads(self.result_file.read_text())
                accepted['release_dispositions'] = [dict(decision=key, status='resolved', finding=None,
                                                         evidence='Checked identical ordering across chunk boundaries.')]
                self.result_file.write_text(json.dumps(accepted))
            return result
        with patch('pr_review.owner_providers.invoke', side_effect=model):
            result = self.base.request('owner-fix', batch=batch['id'], question_id=key, release_choice='defer')
        batch = result['batches'][-1]
        self.assertEqual('ready', batch['status'])
        self.assertEqual(1, batch['repairs'])
        self.assertIn('Chunk boundaries', self.repairs[-1]['blocking'][0])
        self.assertEqual(1, len(supervisors))
        self.assertEqual('verified', batch['supervision']['phase'])

    def test_retry_after_interrupted_answer_preserves_the_decision(self):
        batch = self.release_question()
        key = batch['release_question']['id']
        request = dict(batch=batch['id'], question_id=key, release_choice='require')
        with patch.object(owner_providers, 'preflight', side_effect=ApiError('model_failed', 'Preflight interrupted')):
            with self.assertRaisesRegex(ApiError, 'Preflight interrupted'):
                self.base.request('owner-fix', **request)
        self.assertEqual([key], [row['id'] for row in self.sync()['release_answers']])
        self.verdict(cases=[dict(id='release/' + key, status='tested', evidence='Confirmed nested export')])
        batch = self.base.request('owner-fix', **request)['batches'][-1]
        self.assertEqual('ready', batch['status'])
        self.assertEqual(1, len(batch['release_answers']))

    def test_required_release_behavior_gets_independent_case(self):
        batch = self.release_question()
        key = batch['release_question']['id']
        self.verdict(cases=[dict(id='release/' + key, status='tested', evidence='Confirmed nested export')])
        from pr_review.owner_cli import main
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(0, main(['answer', '--session', str(self.session.path), '--batch', batch['id'],
                                      '--question-id', key, '--release-choice', 'require']))
        batch = json.loads(output.getvalue())['batches'][-1]
        self.assertEqual('ready', batch['status'])
        self.assertTrue(owner_contracts.current(batch))
        self.assertEqual(key, batch['release_answers'][0]['id'])

    def test_task_checks_stay_single_lightweight_calls_and_final_verification_uses_the_engine(self):
        self.use(final_review={'reviewer_slots': [{'id': 'reviewer-1', **self.SYNTHESIS},
                                                  {'id': 'reviewer-2', **self.SYNTHESIS}],
                               'synthesis': dict(self.SYNTHESIS), 'synthesis_tests': 'focused'})
        view = self.f.start(auto_commit=True)
        batch = view['batches'][-1]
        self.sync()
        task_checks = [c for role, c in self.f.calls if role == 'review']
        self.assertEqual(['config', 'pipeline'], [c['task']['rationale'] for c in task_checks])
        self.assertFalse(any(c.get('scope') for c in task_checks))      # the final review is not an invoke() call
        self.assertEqual(1, self.counts()['synthesis'])
        prompt = self.stdin_copy.read_text()
        self.assertIn('claims to assess, not\nevidence', prompt)
        self.assertNotIn('implementation_test_evidence', prompt)
        self.assertEqual(1, batch['review_engine'])
        self.assertTrue(owner_contracts.current(batch))
        self.assertEqual(['p1-config', 'p1-pipeline'], [t['id'] for t in batch['tasks']])
        self.assertEqual(2, len(batch['commit_progress']['commits']))
        from pr_review.owner_reports import root
        trace = json.loads((root(self.session, batch) / 'execution-trace.json').read_text())
        roles = {stage['id']: stage['role'] for stage in trace['stages']}
        acceptance = next(stage for stage in trace['stages'] if stage['role'] == 'acceptance')
        self.assertIn('reviewer-1', [roles[key] for key in acceptance['inputs']])
        self.assertIn('reviewer-2', [roles[key] for key in acceptance['inputs']])
        self.assertEqual(2, sum(stage['role'] == 'task-check' for stage in trace['stages']))

        attempt = next(a for a in batch['attempts'] if a.get('kind') == 'review_engine')
        self.assertEqual(('final_review', 'complete'), (attempt['role'], attempt['status']))
        # The approved plan reached the engine as a context file.
        context = json.loads((self.workspace() / 'context/approved_issue_plan.json').read_text())
        self.assertEqual(['Both work together'], context['plan']['acceptance'])

    def test_automatic_incomplete_final_retries_synthesis_on_same_tree(self):
        self.use(final_review={'reviewer_slots': [{'id': slot, **self.SYNTHESIS}
                                                  for slot in ('reviewer-1', 'reviewer-2')],
                               'synthesis': dict(self.SYNTHESIS), 'synthesis_tests': 'focused'})
        self.verdict('incomplete', summary='Required check could not run')
        batch = self.f.start(auto_commit=True)['batches'][-1]
        self.assertEqual(batch['status'], 'paused')
        self.assertIn('Required check could not run', batch['recovery_stop'])
        self.assertEqual(2, self.counts()['synthesis'])
        self.assertEqual(1, self.counts()['reviewer-1'])
        self.assertNotIn('commit_execution', batch)

        self.verdict()
        calls = len(self.f.calls)
        resumed = self.base.request('owner-fix', batch=batch['id'], retry_final_recovery=True)['batches'][-1]
        self.assertEqual('ready', resumed['status'])
        self.assertEqual(batch['checkpoint']['tree'], resumed['checkpoint']['tree'])
        self.assertEqual(3, self.counts()['synthesis'])
        self.assertEqual(calls, len(self.f.calls))

    def test_unrelated_description_reuses_completed_engine_results(self):
        batch = self.f.start()['batches'][-1]
        counts = self.counts()
        calls = len(self.f.calls)
        self.session.repo.git('config', 'branch.unrelated.description', 'Another task')
        result = self.f.start(batch=batch['id'])
        self.assertEqual('ready', result['batches'][-1]['status'])
        self.assertEqual(counts, self.counts())
        self.assertEqual(calls, len(self.f.calls))

    def test_non_blocking_observations_do_not_stop_an_owner_pass(self):
        self.verdict(findings=[finding('F1', blocking=False, source='new')])
        batch = self.f.start(auto_commit=True)['batches'][-1]
        self.assertEqual([], batch['review']['blocking'])
        self.assertEqual(batch['review']['observations'], batch['scope_observations'])
        self.assertIn('Finding F1', batch['scope_observations'][0])
        self.assertEqual(0, batch['repairs'])
        self.assertTrue(owner_contracts.current(batch))
        artifact = json.loads((self.workspace() / 'reviews/synthesis.json').read_text())
        self.assertEqual(['F1'], [f['id'] for f in artifact['findings']])

    def test_final_verification_enforces_outcome_coverage(self):
        self.verdict(outcomes=[])
        with self.assertRaises(ApiError) as caught:
            self.f.start()
        self.assertEqual('invalid_result', caught.exception.code)
        batch = self.sync()
        self.assertEqual('paused', batch['status'])
        self.assertNotIn('final_tree', batch)

    def test_final_verification_enforces_case_coverage_for_every_combined_case(self):
        real = self.f.model
        case = {'id': 'explicit', 'scenario': 'Scenario', 'expected': 'Expected', 'basis': 'Basis', 'intent': 'change'}
        def model(session, state, batch, role, context):
            report = real(session, state, batch, role, context)
            required = context.get('verification_cases', [])
            if role == 'plan':
                for task in report['tasks']:
                    task['verification_cases'] = [case]
            elif role in ('fix', 'review'):
                report['case_results'] = [{'id': c['id'], 'status': 'tested', 'evidence': 'task-level evidence'} for c in required]
                if role == 'fix':
                    report['verification_cases'] = []
            return report
        with patch('pr_review.owner_providers.invoke', side_effect=model):
            self.verdict(cases=[{'id': 'p1-config/explicit', 'status': 'tested', 'evidence': 'ran'}])   # p1-pipeline is missing
            with self.assertRaises(ApiError) as caught:
                self.f.start()
            self.assertEqual('invalid_result', caught.exception.code)
            self.assertNotIn('final_tree', self.sync())
            self.verdict(cases=[{'id': f'p1-{t}/explicit', 'status': 'unavailable', 'evidence': 'no tool'} for t in ('config', 'pipeline')])
            with self.assertRaises(ApiError):
                self.f.start(batch=self.sync()['id'])                    # unavailable evidence cannot support a pass
            self.verdict(cases=[{'id': f'p1-{t}/explicit', 'status': 'tested', 'evidence': 'ran'} for t in ('config', 'pipeline')])
            view = self.f.start(batch=self.sync()['id'])
        batch = view['batches'][-1]
        self.assertEqual('ready', batch['status'])
        self.assertTrue(owner_contracts.current(batch))
        self.assertEqual(['p1-config/explicit', 'p1-pipeline/explicit'], [r['id'] for r in batch['review']['case_results']])

    # ---- bounded repair and read-only verification ----------------------------------------------------------
    def test_one_bounded_repair_follows_a_rejection_and_a_second_rejection_pauses(self):
        self.verdict('changes_requested', findings=[finding('F1', blocking=True, source='new', severity='High')])
        view = self.f.start()
        batch = view['batches'][-1]
        self.assertEqual('paused', batch['status'])
        self.assertEqual(1, batch['repairs'])
        self.assertEqual(1, len(self.repairs))
        self.assertIn('Finding F1', ' '.join(self.repairs[0]['blocking']))
        self.assertEqual(2, self.synthesis_runs())                       # the original and the repaired candidate
        self.assertNotIn('final_tree', batch)
        self.assertEqual('changes_requested', batch['review']['assessment'])
        from pr_review.owner_reports import root
        trace = json.loads((root(self.session, batch) / 'execution-trace.json').read_text())
        stages = {stage['id']: stage for stage in trace['stages']}
        repair = next(stage for stage in trace['stages'] if stage['role'] == 'control/repair_allocated')
        self.assertEqual('changes_requested', stages[repair['inputs'][0]]['outcome'])


    def test_a_repair_that_passes_makes_the_new_candidate_current(self):
        self.verdict('changes_requested', findings=[finding('F1', blocking=True, source='new')])
        original = self.repairs

        class Repairs(list):
            """The repair turn itself switches the scripted verdict to a pass."""
            def append(inner, value):
                super().append(value)
                self.verdict('passed')
        self.repairs = Repairs()
        view = self.f.start()
        batch = view['batches'][-1]
        self.assertEqual('ready', batch['status'])
        self.assertEqual(1, len(self.repairs))
        self.assertTrue(owner_contracts.current(batch))
        self.assertEqual(batch['final_tree'], batch['review_tree'])
        self.assertEqual(2, self.synthesis_runs())
        self.assertTrue((Path(batch_path(self)) / 'integration.txt').exists())

    def test_medium_freezes_once_and_completes_with_an_incidental_defect(self):
        from pr_review.owner_reports import root
        from pr_review.session_report import render
        self.verdict('changes_requested', findings=[finding('F1', blocking=True, source='new')])

        class Repairs(list):
            def append(inner, value):
                super().append(value)
                self.assertIn('up to 3 optional', self.stdin_copy.read_text())
                self.verdict(findings=[finding('F2', source='new'),
                                       finding('F3', source='new', validity='UNVERIFIED')])
                raw = json.loads(self.result_file.read_text())
                extra = dict(finding='F2', expected='Read earlier files', observed='Skipped the first record',
                             locations='reader.py:42', reproducer='Run the archived record fixture.')
                raw['deferred_findings'] = [extra, extra, dict(extra, finding='F3')]
                self.result_file.write_text(json.dumps(raw))

        self.repairs = Repairs()
        batch = self.f.start(auto_commit=True)['batches'][-1]
        self.assertEqual('complete', batch['commit_execution']['status'])
        self.assertEqual(('medium', 'verification'), (batch['review_depth'], batch['review_phase']))
        self.assertEqual(2, self.synthesis_runs())
        self.assertEqual(['R1-F1'], list(batch['review_assignment']['defects']))
        self.assertEqual('resolved', batch['review']['requirement_history']['R1-F1']['status'])
        self.assertIn('Verification only', self.stdin_copy.read_text())
        deferred, = batch['deferred_findings']
        self.assertEqual('Finding F2', deferred['title'])
        self.assertEqual(batch['final_tree'], deferred['tree'])
        self.assertEqual([], self.base.posts)
        report = (root(self.session, batch) / 'reports/session.md').read_text()
        self.assertIn('Deferred findings', report)
        self.assertIn(deferred['reproducer'], report)
        local = json.loads((root(self.session, batch) / 'reports/session.json').read_text())
        self.assertEqual([deferred], local['owner']['deferred_findings'])
        self.assertNotIn(deferred['reproducer'], render(local, bounded=True))
        self.assertTrue(owner_contracts.current(batch))

    def test_review_depth_is_pinned_across_resume_and_only_affects_new_fixes(self):
        settings = self.change_settings(lambda s: s['final_review'].update(depth='low'))
        self.assertEqual('low', settings['final_review']['depth'])
        self.verdict('incomplete')
        batch = self.f.start()['batches'][-1]
        self.assertNotIn('review_assignment', batch)
        self.assertIn('Do not invent additional', self.stdin_copy.read_text())
        self.change_settings(lambda s: s['final_review'].update(depth='max'))
        self.assertFalse(self.session.view()['batches'][-1].get('settings_pending'))
        self.verdict()
        resumed = self.f.start(batch=batch['id'])['batches'][-1]
        self.assertEqual('low', resumed['effective_settings']['final_review']['depth'])
        self.assertEqual('ready', resumed['status'])
        self.assertNotIn('settings_transitions', resumed)
        with self.assertRaisesRegex(ApiError, 'depth'):
            self.change_settings(lambda s: s['final_review'].update(depth='unbounded'))

    def test_final_formatter_repair_reaches_review_and_auto_commit(self):
        from pr_review.processes import Result
        self.verdict('changes_requested', findings=[finding('F1', blocking=True, source='new')])
        class Repairs(list):
            def append(inner, value):
                super().append(value)
                root = Path(batch_path(self))
                workflows = root / '.github/workflows'
                workflows.mkdir(parents=True)
                (workflows / 'ci.yml').write_text('jobs:\n  test:\n    steps:\n      - run: uv run --no-sync ruff format --check .\n')
                (root / 'uv.lock').write_text('[[package]]\nname = "ruff"\nversion = "0.16.6"\n')
                (root / 'pyproject.toml').touch()
                (root / 'repair.py').write_text('value=1\n')
                self.verdict('passed')
        self.repairs = Repairs()

        def format_file(argv, *, cwd, **kwargs):
            path = cwd / 'repair.py'
            if '--check' in argv:
                return Result(int(path.read_text() != 'value = 1\n'), 'repair.py', '')
            self.assertEqual(argv[-1], 'repair.py')
            path.write_text('value = 1\n')
            return Result(0, '', '')
        with patch('pr_review.owner_format.run', side_effect=FileNotFoundError('uv unavailable')):
            with self.assertRaisesRegex(ApiError, 'uv unavailable'):
                self.f.start(auto_commit=True)
        paused = self.sync()
        self.assertEqual('paused', paused['status'])
        self.assertNotIn('commit_execution', paused)
        with patch('pr_review.owner_format.run', side_effect=format_file):
            batch = self.f.start(batch=paused['id'])['batches'][-1]
        tree = self.session.repo.git('rev-parse', 'HEAD^{tree}', cwd=batch_path(self)).stdout.strip()
        constraint = json.loads((self.workspace() / 'context/formatting_requirement.json').read_text())
        self.assertEqual(constraint['last_controller_edit']['paths'], ['repair.py'])
        self.assertEqual(constraint['last_passed']['tree'], tree)
        self.assertEqual(tree, batch['ruff_check']['tree'])
        self.assertEqual(tree, batch['review_tree'])
        self.assertEqual('value = 1', self.session.repo.git('show', tree + ':repair.py').stdout.strip())

    def test_verify_only_uses_the_engine_but_never_repairs(self):
        self.verdict('changes_requested', findings=[finding('F1', blocking=True, source='new')])
        view = self.f.start(verify_only=True)
        batch = view['batches'][-1]
        self.assertTrue(batch['verify_only'])
        self.assertNotIn('review_depth', batch)
        self.assertIn('repair_scope', batch)
        self.assertEqual('paused', batch['status'])
        self.assertEqual([], self.repairs)
        self.assertEqual(1, self.counts()['synthesis'])

    def test_verify_only_can_pass(self):
        batch = self.f.start(verify_only=True)['batches'][-1]
        self.assertEqual('ready', batch['status'])
        self.assertEqual(1, self.counts()['synthesis'])

    # ---- settings changes, markers and orphaned stages ----------------------------------------------------------
    def change_settings(self, change):
        changed = copy.deepcopy(self.session.load()['settings'])
        change(changed)
        self.base.request('owner-mutate', operation='settings', settings=changed)
        return changed

    def test_a_changed_synthesis_choice_reruns_only_synthesis_for_a_started_batch(self):
        # An independent reviewer (unlike the single-reviewer direct path, where the
        # synthesis choice is also the reviewer and changing it adds a reviewer stage).
        self.use(final_review={'reviewer_slots': [{'id': 'reviewer-1', **self.SYNTHESIS, 'effort': 'medium'}],
                               'synthesis': dict(self.SYNTHESIS), 'synthesis_tests': 'focused'})
        self.verdict('changes_requested', findings=[finding('F1', blocking=True, source='new')])
        batch = self.f.start(verify_only=True)['batches'][-1]
        self.assertEqual('paused', batch['status'])
        self.sync()
        changed = self.change_settings(lambda s: s['final_review']['synthesis'].update(model='another-model'))
        self.assertTrue(self.base.request('owner-read')['batches'][-1]['settings_pending'])
        self.verdict()
        self.assertEqual({'synthesis'}, self.reran(lambda: self.base.request('owner-fix', batch=batch['id'])))
        resumed = self.sync()
        self.assertEqual('ready', resumed['status'])
        self.assertEqual(changed['final_review'], resumed['settings']['final_review'])
        self.assertEqual(1, len(resumed['settings_transitions']))
        reviews = [a for a in resumed['attempts'] if a['role'] == 'final_review']
        self.assertEqual(self.SYNTHESIS, reviews[0]['choice']['synthesis'])       # completed work keeps its attribution
        self.assertEqual('another-model', reviews[-1]['choice']['synthesis']['model'])
        self.assertIn('--model=another-model', self.commands()[-1]['argv'])

    def test_a_changed_reviewer_slot_reruns_that_slot_and_synthesis_and_keeps_its_peer(self):
        self.use(final_review={'reviewer_slots': [{'id': slot, **self.SYNTHESIS} for slot in ('reviewer-1', 'reviewer-2')],
                               'synthesis': dict(self.SYNTHESIS), 'synthesis_tests': 'focused'})
        self.verdict('changes_requested', findings=[finding('F1', blocking=True, source='new')])
        batch = self.f.start(verify_only=True)['batches'][-1]
        self.sync()
        self.change_settings(lambda s: s['final_review']['reviewer_slots'][1].update(model='another-model'))
        self.verdict()
        self.assertEqual({'reviewer-2', 'synthesis'}, self.reran(lambda: self.base.request('owner-fix', batch=batch['id'])))
        self.assertEqual('ready', self.sync()['status'])
        self.assertTrue(list((self.workspace() / 'restart-history').glob('slots-*')))   # replaced evidence is archived

    def test_changed_settings_neither_answer_nor_rerun_a_pending_release_question(self):
        batch = self.release_question()
        question = batch['release_question']
        runs = self.synthesis_runs()
        self.change_settings(lambda s: s['final_review']['synthesis'].update(model='another-model'))
        resumed = self.base.request('owner-fix', batch=batch['id'])['batches'][-1]
        self.assertEqual(question, resumed['release_question'])
        self.assertEqual(runs, self.synthesis_runs())
        saved = self.sync()
        self.assertEqual(batch['settings'], saved['settings'])   # applied when model work next runs
        self.assertNotIn('settings_transitions', saved)
        self.assertNotIn('release_answers', saved)
        self.assertTrue(self.base.request('owner-read')['batches'][-1]['settings_pending'])

    def test_a_verified_batch_commits_with_its_saved_settings_after_a_change(self):
        batch = self.f.start()['batches'][-1]
        self.assertEqual('ready', batch['status'])
        self.sync()
        counts = self.counts()
        self.change_settings(lambda s: s['final_review']['synthesis'].update(model='another-model'))
        with self.assertRaisesRegex(ApiError, 'already verified') as caught:
            self.base.request('owner-fix', batch=batch['id'])
        self.assertEqual('settings_changed', caught.exception.code)
        self.assertEqual('ready', self.sync()['status'])
        committed = self.base.request('owner-fix', batch=batch['id'], auto_commit=True)['batches'][-1]
        self.assertEqual('complete', committed['commit_execution']['status'])
        self.assertEqual(batch['settings'], committed['settings'])
        self.assertNotIn('settings_transitions', committed)
        self.assertEqual(counts, self.counts())

    def test_an_implicit_final_review_generation_follows_its_task_check_choice(self):
        from pr_review import acceptance
        self.f.start(auto_commit=True)
        state = self.session.load()
        explicit = copy.deepcopy(state['batches'][-1])
        generation = lambda batch: acceptance.OwnerAdapter(self.session, state, batch, self.keys, {}).generation
        legacy = copy.deepcopy(explicit)
        legacy['settings'].pop('final_review')
        legacy['settings']['review'] = dict(self.SYNTHESIS)          # derives the same single-reviewer configuration
        self.assertEqual(generation(explicit), generation(legacy))
        saved = generation(legacy)
        legacy['settings']['review']['model'] = 'another-model'
        self.assertNotEqual(saved, generation(legacy))
        # A same-tree rejection recorded under the earlier configuration must now be answered.
        legacy['final_review_rounds'] = [dict(round=1, tree=legacy['checkpoint']['tree'], assessment='changes_requested',
                                              findings=[], requirements=[], generation=saved)]
        prior = acceptance.OwnerAdapter(self.session, state, legacy, self.keys, {}).prior
        self.assertEqual(legacy['final_review_rounds'], prior)

    def test_a_started_batch_keeps_the_final_review_settings_it_started_with(self):
        self.f.start(verify_only=True)
        batch = self.sync()
        self.assertEqual(self.SYNTHESIS, batch['settings']['final_review']['synthesis'])

    def test_an_orphaned_engine_stage_resumes_without_adoption_when_the_source_is_unchanged(self):
        self.verdict('changes_requested', findings=[finding('F1', blocking=True, source='new')])
        batch = self.f.start(verify_only=True)['batches'][-1]
        self.verdict('passed')
        state = self.session.load()
        saved = state['batches'][-1]
        saved['status'] = 'reviewing'                      # a crash left the stage running
        saved['attempts'].append({'role': 'final_review', 'kind': 'review_engine', 'status': 'running', 'path': 'x'})
        self.session.save(state)
        view = self.base.request('owner-fix', batch=batch['id'])
        resumed = view['batches'][-1]
        self.assertEqual('ready', resumed['status'])
        self.assertTrue(any(a['kind'] == 'review_engine' and a['status'] == 'interrupted' for a in resumed['attempts']))
        self.assertTrue(owner_contracts.current(resumed))

    def test_source_changes_after_an_orphaned_engine_stage_still_require_adoption(self):
        self.verdict('changes_requested', findings=[finding('F1', blocking=True, source='new')])
        batch = self.f.start(verify_only=True)['batches'][-1]
        state = self.session.load()
        state['batches'][-1]['attempts'].append({'role': 'final_review', 'kind': 'review_engine', 'status': 'running', 'path': 'x'})
        self.session.save(state)
        (Path(state['worktree']) / 'manual.txt').write_text('manual edit\n')
        with self.assertRaises(ApiError) as caught:
            self.base.request('owner-fix', batch=batch['id'])
        self.assertEqual('worktree_changed', caught.exception.code)

    def test_an_unfinished_batch_from_before_the_engine_stops_with_its_artifacts_kept(self):
        self.verdict('changes_requested', findings=[finding('F1', blocking=True, source='new')])
        batch = self.f.start(verify_only=True)['batches'][-1]
        state = self.session.load()
        state['batches'][-1].pop('review_engine')
        self.session.save(state)
        before = self.session.load()['batches'][-1]
        with self.assertRaises(ApiError) as caught:
            self.base.request('owner-fix', batch=batch['id'])
        self.assertEqual('unsupported_session', caught.exception.code)
        self.assertEqual(before, self.session.load()['batches'][-1])
        self.assertTrue(Path(self.session.load()['worktree']).is_dir())
        self.assertTrue(self.workspace().is_dir())

    def test_a_ready_batch_from_before_the_engine_can_still_commit(self):
        batch = self.f.start()['batches'][-1]
        self.assertEqual('ready', batch['status'])
        state = self.session.load()
        state['batches'][-1].pop('review_engine')
        self.session.save(state)
        prepared = self.base.request('owner-prepare-commit')
        self.assertTrue(prepared['ready'], prepared)

    def test_an_untouched_batch_adopts_current_settings_and_the_marker(self):
        state = self.session.load()
        state['batches'].append({'id': 'untouched', 'status': 'paused', 'attempts': [], 'tasks': [], 'plans': [],
                                 'items': [self.f.key]})
        from pr_review import issue_harness
        issue_harness.require_engine(state['batches'][-1])
        self.assertEqual(1, state['batches'][-1]['review_engine'])

    # ---- legacy settings -----------------------------------------------------------------------------------
    def test_a_session_without_final_review_stays_valid_and_reviews_with_its_single_task_check_choice(self):
        state = self.session.load()
        state['settings'].pop('final_review')
        state['settings']['review'] = dict(self.SYNTHESIS, model='legacy-review-model')
        self.session.save(state)
        batch = self.f.start()['batches'][-1]
        self.assertEqual('ready', batch['status'])
        self.assertNotIn('final_review', self.session.load()['settings'])          # never written back
        self.assertNotIn('final_review', batch['settings'])
        self.assertEqual({'synthesis': 1}, self.counts())
        phase = json.loads((self.workspace() / 'manifest.json').read_text())['phases']['synthesis']
        self.assertEqual('legacy-review-model', phase['model'])
        view = self.session.view()
        self.assertEqual('legacy-review-model', view['effective_settings']['final_review']['synthesis']['model'])
        self.assertEqual('legacy-review-model', view['batches'][-1]['effective_settings']['final_review']['reviewer_slots'][0]['model'])


if __name__ == '__main__':
    unittest.main()


def batch_path(case):
    return case.session.load()['worktree']
