"""Controller verification fills evidence gaps without another implementation turn."""
import json
import os
import sys
from contextlib import nullcontext
from pathlib import Path
import unittest
from unittest.mock import patch

from engine_fixture import ScriptedProviders, finding
import test_issue_engine
from pr_review import owner_git, issue_verification, test_evidence
from pr_review.common import ApiError


class VerificationRecoveryTest(ScriptedProviders, unittest.TestCase):
    workspace_name = test_issue_engine.IssueEngineTest.workspace_name
    setUp = test_issue_engine.IssueEngineTest.setUp
    last = test_issue_engine.IssueEngineTest.last
    command_text = 'PYTHONDONTWRITEBYTECODE=1 python3 -m unittest test_verification_case'

    def fix(self, session, state, batch, specification, feedback):
        report = test_issue_engine.IssueEngineTest.fix(self, session, state, batch, specification, feedback)
        (Path(state['worktree']) / 'test_verification_case.py').write_text(
            getattr(self, 'test_source', 'import unittest\nclass Check(unittest.TestCase):\n'
                    '    def test_candidate(self):\n        self.assertTrue(True)\n'))
        batch['checkpoint'] = owner_git.checkpoint(session, state, 'verification fixture')
        self.verdict('incomplete')
        value = json.loads(self.result_file.read_text())
        value['verification_blockers'] = [{'command': self.command_text, 'category': 'evidence',
            'reason': 'Command-time source identity unknown', 'manual_command': self.command_text}]
        self.result_file.write_text(json.dumps(value))
        return report

    def test_missing_source_identity_collects_candidate_evidence_and_resumes_synthesis(self):
        from pr_review import issue_verification
        collect = issue_verification.collect
        def recover(session, state, batch, blockers):
            result = collect(session, state, batch, blockers)
            if result:
                records = issue_verification.index(batch)
                self.assertEqual(1, len(records))
                record = records[0]
                self.assertEqual(0, record['exit_code'])
                self.assertEqual(batch['checkpoint']['tree'], record['candidate']['tree'])
                self.assertNotEqual(state['worktree'], record['cwd'])
                self.assertEqual('verified', record['source_check'])
                self.assertIn('Ran 1 test', Path(record['stderr']['path']).read_text())
                self.verdict('passed')
            return result
        with patch('pr_review.issue_harness.invoke', side_effect=self.fix), \
                (nullcontext() if getattr(self, 'real_approval', False) else
                 patch('pr_review.issue_verification.approved_commands', return_value={self.command_text})), \
                patch('pr_review.issue_verification.collect', side_effect=recover):
            result = self.f.start(issue_harness=True)
        self.assertEqual('ready', result['batches'][-1]['status'])
        self.assertEqual(1, len(self.turns))
        self.assertEqual(2, sum(line.startswith('synthesis cwd=') for line in self.marks.read_text().splitlines()))
        self.assertIn('controller_verification', self.stdin_copy.read_text())
        self.assertEqual([], self.last()['review_history']['cycles'])

    def test_profile_routes_approved_check_and_records_environment(self):
        from pr_review.environment_commands import dispatch
        dispatch({'command': 'environment-save', 'session': str(self.session.path),
                  'profile': {'version': 1, 'projects': {'checks': {
                      'directory': '.', 'readiness': [['python3', '-c', 'import unittest']]}}}})
        self.command_text = 'pr-review-check checks python3 -m unittest test_verification_case'
        self.test_missing_source_identity_collects_candidate_evidence_and_resumes_synthesis()
        batch = self.last()
        receipt = issue_verification.index(batch)[0]
        self.assertEqual(receipt['project'], 'checks')
        self.assertEqual(receipt['expanded_argv'], ['python3', '-m', 'unittest', 'test_verification_case'])
        self.assertEqual(len(receipt['environment_profile_hash']), 64)

    def test_persistent_missing_command_points_to_receipt_without_another_run(self):
        with patch('pr_review.issue_harness.invoke', side_effect=self.fix), \
                patch('pr_review.issue_verification.approved_commands', return_value={self.command_text}), \
                self.assertRaises(ApiError) as caught:
            self.f.start(issue_harness=True)
        error = caught.exception
        self.assertEqual('review_incomplete', error.code)
        self.assertEqual('inspect_verification_receipts', error.details['next_action'])
        batch = self.last()
        receipt, = issue_verification.index(batch)
        self.assertEqual({self.command_text: receipt['sha256']}, error.details['matching_receipts'])
        context = Path(error.details['artifact']).parent.parent / 'context/controller_verification.json'
        match = json.loads(context.read_text())['current_commands'][self.command_text]
        self.assertEqual(receipt['sha256'], match['sha256'])
        self.assertIn('Ran 1 test', match['output_tail']['stderr'])
        self.assertEqual([], batch['review_history']['cycles'])
        self.assertEqual(1, len(self.turns))
        self.assertEqual(2, sum(line.startswith('synthesis cwd=') for line in self.marks.read_text().splitlines()))

    def test_command_receipt_requires_the_original_verification_context(self):
        state, batch = self.pending()
        self.collect(state, batch)
        locator = issue_verification.specification.handoff(self.session, state)['locator']
        def commands(b, loc):
            scope = issue_verification.receipt_scope(b, loc)
            return issue_verification.read_receipts(batch, scope)[1]
        self.assertIn(self.command_text, commands(batch, locator))
        for field, value in [('revision', locator['revision'] + 1), ('sha256', 'other-content')]:
            with self.subTest(field=field):
                self.assertFalse(commands(batch, {**locator, field: value}))
        for field, value in [('checkpoint', {'tree': 'other-tree'}), ('baseline', 'other-base'),
                             ('review_reruns', {'synthesis': 'retry'}),
                             ('environment_profile', {'version': 1, 'projects': {'root': {'directory': '.'}}})]:
            with self.subTest(field=field):
                self.assertFalse(commands({**batch, field: value}, locator))

        # A newly approved revision on the identical tree can require the same command.
        from pr_review import owner_import
        owner_import.from_issue(self.session,
            {'revision': locator['revision'] + 1, 'body': f'## Tests\nRun `{self.command_text}`.', 'acceptance': ['Pass']},
            {'title': 'Updated plan', 'html_url': 'https://github.com/org/repo/issues/12'}, 'workflow')
        state = self.session.load()
        batch = state['batches'][-1]
        self.assertTrue(self.collect(state, batch))
        self.assertFalse(self.collect(state, batch))
        self.assertEqual(2, len(issue_verification.index(batch)))

    def test_outstanding_approved_check_is_collected_before_repairing_a_defect(self):
        defect = finding('F1', blocking=True, source='new')
        collect = issue_verification.collect

        def implement(session, state, batch, specification, feedback):
            report = self.fix(session, state, batch, specification, feedback)
            if len(self.turns) == 1:
                value = json.loads(self.result_file.read_text())
                value.update(assessment='changes_requested', findings=[defect])
                self.result_file.write_text(json.dumps(value))
            else:
                self.assertEqual(1, len(feedback))
                self.assertIn('Finding F1', feedback[0])
                self.verdict('passed')
            return report

        def verify(session, state, batch, blockers, **kwargs):
            changed = collect(session, state, batch, blockers, **kwargs)
            if not kwargs:
                self.assertTrue(changed)
                self.assertEqual([], batch['review_history']['cycles'])
                receipt, = issue_verification.index(batch)
                self.assertEqual(batch['checkpoint']['tree'], receipt['candidate']['tree'])
                self.assertEqual(0, receipt['exit_code'])
                self.verdict('changes_requested', findings=[defect])
            return changed

        with patch('pr_review.issue_harness.invoke', side_effect=implement), \
                patch('pr_review.issue_verification.approved_commands', return_value={self.command_text}), \
                patch('pr_review.issue_verification.collect', side_effect=verify):
            result = self.f.start(issue_harness=True)
        self.assertEqual('ready', result['batches'][-1]['status'])
        self.assertEqual(2, len(self.turns))
        self.assertEqual(1, len(self.last()['review_history']['cycles']))

    def fake_uv(self):
        bindir = self.session.path / 'test-tools'
        bindir.mkdir()
        executable = bindir / 'uv'
        executable.write_text(f'#!{sys.executable}\nimport json, os, sys\n'
                              'assert "UV_WORKING_DIR" not in os.environ and "UV_PROJECT" not in os.environ\n'
                              'print(json.dumps([os.getcwd(), sys.argv[1:]]))\n'
                              'sys.exit(17 if sys.argv[-2:] == ["ty", "check"] else 0)\n')
        executable.chmod(0o755)
        return patch.dict(os.environ, PATH=str(bindir) + os.pathsep + os.environ['PATH'])

    def test_approved_uv_blockers_run_in_their_candidate_projects(self):
        from pr_review import owner_import
        commands = ['uv run --directory tools/quality --no-sync pytest', 'uv run ruff check',
                    'uv run ruff format --check', 'uv run ty check']
        owner_import.from_issue(self.session,
            {'revision': 2, 'body': '## Verification\nRun ' + ', '.join(f'`{cmd}`' for cmd in commands) + '.',
             'acceptance': ['Both work together']},
            {'title': 'Checks', 'html_url': 'https://github.com/org/repo/issues/12'}, 'workflow')
        state, batch = self.pending()
        projects = {'athena': {'directory': '.', 'uv_sync': {}},
                    'quality': {'directory': 'tools/quality', 'uv_sync': {}},
                    'unused': {'directory': 'missing'}}
        for name in ('athena', 'quality'):
            directory = Path(state['worktree']) / projects[name]['directory']
            directory.mkdir(parents=True, exist_ok=True)
            for filename in ('pyproject.toml', 'uv.lock'):
                (directory / filename).touch()
        batch['checkpoint'] = owner_git.checkpoint(self.session, state, 'uv projects')
        batch['environment_profile'] = {'version': 1, 'projects': projects}
        blockers = [{'command': cmd, 'category': 'evidence'} for cmd in commands]
        with self.fake_uv():
            self.assertTrue(issue_verification.collect(self.session, state, batch, blockers))
            self.assertFalse(issue_verification.collect(self.session, state, batch, blockers))
        receipts = issue_verification.index(batch)
        self.assertEqual(commands, [r['command'] for r in receipts])
        self.assertEqual([0, 0, 0, 17], [r['exit_code'] for r in receipts])
        self.assertEqual('failed', receipts[-1]['status'])
        expected = [('quality', ['pytest']), ('athena', ['ruff', 'check']),
                    ('athena', ['ruff', 'format', '--check']), ('athena', ['ty', 'check'])]
        for receipt, (name, tool) in zip(receipts, expected):
            self.assertEqual(receipt['project'], name)
            self.assertEqual(receipt['project_directory'], projects[name]['directory'])
            self.assertEqual(receipt['candidate']['tree'], batch['checkpoint']['tree'])
            self.assertEqual(receipt['source_check'], 'verified')
            self.assertEqual(receipt['expanded_argv'], ['uv', 'run', '--no-sync', *tool])
            cwd, argv = json.loads(Path(receipt['stdout']['path']).read_text())
            self.assertEqual(cwd, receipt['cwd'])
            self.assertEqual(argv, receipt['expanded_argv'][1:])
            artifacts = Path(receipt['manifest']).parent
            self.assertEqual(Path(cwd), artifacts / 'stages/check/checkout' / projects[name]['directory'])
            report = json.loads((artifacts / 'environment/report.json').read_text())
            self.assertEqual({'athena', 'quality'} if tool == ['pytest'] else {name}, set(report['projects']))

    def test_unprofiled_uv_uses_the_declared_directory_and_skips_sync(self):
        self.command_text = 'uv run --directory subproject ty check'
        state, batch = self.pending()
        directory = Path(state['worktree']) / 'subproject'
        directory.mkdir()
        (directory / 'pyproject.toml').touch()
        batch['checkpoint'] = owner_git.checkpoint(self.session, state, 'with subproject')
        with self.fake_uv(), patch.dict(os.environ, UV_WORKING_DIR=state['worktree'], UV_PROJECT=state['worktree']):
            self.assertTrue(self.collect(state, batch))
        receipt, = issue_verification.index(batch)
        cwd, argv = json.loads(Path(receipt['stdout']['path']).read_text())
        self.assertEqual(Path(cwd), Path(receipt['manifest']).parent / 'stages/check/checkout/subproject')
        self.assertEqual(receipt['cwd'], cwd)
        self.assertEqual(['run', '--no-sync', '--no-python-downloads', 'ty', 'check'], argv)
        self.assertEqual(('failed', 17), (receipt['status'], receipt['exit_code']))

    def test_repair_snapshot_reuses_exact_result_and_preserves_make_exit_two(self):
        from pr_review import issue_candidate
        state, batch = self.pending()
        root = Path(state['worktree'])
        makefile = root / 'Makefile'
        makefile.write_text('check:\n\t@test -f marker.txt\n')
        with patch.object(issue_verification, 'approved_commands', return_value={'make check'}):
            tree = owner_git.checkpoint(self.session, state, 'unreturned candidate')['tree']
            reply = issue_candidate.check(self.session, state, batch, ['make check'], tree, mutable=True)
            self.assertEqual(['make check'], reply['failed'])
            self.assertEqual([], issue_verification.references(batch))
            (root / 'marker.txt').touch()
            batch['checkpoint'] = owner_git.checkpoint(self.session, state, 'returned candidate')
            for _ in range(2):
                reply = issue_candidate.check(self.session, state, batch, ['make check'], batch['checkpoint']['tree'])
                self.assertEqual('pass', reply['status'])
                issue_candidate.promote(batch, reply)
        self.assertEqual(2, len(batch['candidate_checks']))
        self.assertEqual(1, len(issue_verification.references(batch)))

    def test_saved_supervisor_proposal_replays_and_resumes_without_another_model_call(self):
        from pr_review import issue_supervision
        state, batch = self.pending()
        tree = batch['checkpoint']['tree']
        spec = {'body': 'The marker file must exist.'}
        probe = dict(name='marker', covers=['R1'], reference='plan', quote=spec['body'],
                     argv=['test', '-f', 'marker'], stdin='', predicts_pass=True)
        proposal = dict(action='experiment', hypothesis='Missing marker', focus='Add marker',
                        comparisons=[], probes=[probe], patch='diff --git a/marker b/marker\nnew file mode 100644\n'
                        '--- /dev/null\n+++ b/marker\n@@ -0,0 +1 @@\n+done\n')
        batch.update(issue_supervision={'1': dict(tree=tree, blockers=['R1'], status='pending',
                     turns=[dict(dispatched=True, proposal=proposal)])}, supervisor_choice=batch['settings']['fix'])
        batch['review_history'].update(cycles=[{'id': 1}], findings={
            'R1': {'observations': [{'finding': {'evidence': 'Missing marker'}}]}})
        with patch('pr_review.owner_experiments.investigate', side_effect=AssertionError('duplicate investigation')):
            first = issue_supervision.guidance(self.session, state, batch, spec)
            self.assertIn('Controller replay improved', first[0])
            self.assertEqual(first, issue_supervision.guidance(self.session, state, batch, spec))
        self.assertEqual(['fail', 'pass'], [r['status'] for r in batch['issue_supervision']['1']['turns'][0]['receipts']])
        self.assertFalse((Path(state['worktree']) / 'marker').exists())
        self.assertFalse(batch.get('verification_runs'))

    def test_requirement_reproduction_uses_candidate_and_replays_earlier_control(self):
        from pr_review import issue_supervision
        state, batch = self.pending()
        spec = {'body': 'The marker file must exist.'}
        probe = dict(name='marker', covers=['R1'], reference='plan', quote=spec['body'],
                     argv=['test', '-f', 'marker'], stdin='', predicts_pass=False)
        prior = dict(probe, name='existing repository', argv=['test', '-d', '.git'])
        proposal = dict(action='experiment', hypothesis='Missing marker', focus='Add marker',
                        comparisons=[], probes=[probe], patch='diff --git a/marker b/marker\nnew file mode 100644\n'
                        '--- /dev/null\n+++ b/marker\n@@ -0,0 +1 @@\n+done\n')
        tree = batch['checkpoint']['tree']
        episode = dict(tree=tree, blockers=['R1'], status='pending', turns=[])
        batch.update(issue_supervision={'1': dict(turns=[dict(proposal={'probes': [prior]},
                     receipts=[dict(probe=0, variant='before', status='pass')])]), '2': episode},
                     supervisor_choice=batch['settings']['fix'])
        batch['review_history'].update(cycles=[{'id': 2}], findings={
            'R1': {'observations': [{'finding': {'evidence': 'Missing marker'}}]}})
        with patch('pr_review.owner_experiments.investigate', return_value=proposal) as model:
            guidance = issue_supervision.guidance(self.session, state, batch, spec)
            self.assertIn('Controller replay improved', guidance[0])
            self.assertEqual(guidance, issue_supervision.guidance(self.session, state, batch, spec))
            self.assertEqual(1, model.call_count)
        turn, = episode['turns']
        self.assertEqual({}, turn['citations'])
        self.assertEqual(['fail', 'pass', 'pass', 'pass'], [r['status'] for r in turn['receipts']])
        turn['receipts'][0]['status'] = 'pass'
        turn['receipts'][2]['status'] = 'fail'
        self.assertFalse(issue_supervision.demonstrated(turn, ['R1']))

    def test_recurring_lookup_receives_prior_comparison_after_resume_but_still_blocks(self):
        from pr_review import issue_recovery_checks as checks, issue_supervision, owner_recovery
        state, batch = self.pending()
        spec = {'body': 'Look up the requested ID for both wrapped and unwrapped rows.'}
        root = Path(state['worktree'])
        (root / 'lookup.py').write_text('def lookup(packet, key):\n    return packet["rows"][key]\n')
        batch['checkpoint'] = owner_git.checkpoint(self.session, state, 'lookup')
        tree = batch['checkpoint']['tree']
        def case(name, arg, passes):
            return dict(name=name, reference='plan', quote=spec['body'], covers=['R1'], predicts_pass=passes,
                        argv=['python3', '-c', f'from lookup import lookup; assert lookup({arg}, "a") == 1'],
                        stdin='')
        original = case('unwrapped', '{"a": 1}', False)
        alternative = case('wrapped', '{"rows": {"a": 1}}', True)
        comparison = dict(action='experiment', hypothesis='The producer wraps rows. The bare fixture may be stale.',
                          focus='Inspect compatibility', patch='', probes=[original, alternative],
                          comparisons=[dict(original=owner_recovery.controls_key(original), alternative='wrapped')])
        stop = dict(action='stop', hypothesis='Check the contract', focus='Inspect callers', comparisons=[],
                    probes=[], patch='')
        ep = dict(tree=tree, blockers=['R1'], status='pending', turns=[])
        batch.update(issue_supervision={'1': ep}, supervisor_choice=batch['settings']['fix'])
        batch['review_history'].update(cycles=[dict(id=1)], findings={'R1': {
            'observations': [{'finding': {'evidence': 'Lookup fails for unwrapped rows.'}}]}})
        with patch('pr_review.owner_experiments.investigate', side_effect=[comparison, stop]):
            issue_supervision.guidance(self.session, state, batch, spec)

        # A new process and candidate inherit the receipt, then independently measure the defect.
        state = self.session.load()
        batch = state['batches'][-1]
        (root / 'unrelated').touch()
        batch['checkpoint'] = owner_git.checkpoint(self.session, state, 'following candidate')
        batch['issue_supervision']['2'] = dict(blockers=['R1'], tree=batch['checkpoint']['tree'], turns=[], status='pending')
        batch['review_history']['cycles'].append(dict(id=2))
        repair = dict(comparison, comparisons=[], probes=[original], patch=(
            '--- a/lookup.py\n+++ b/lookup.py\n@@ -1,2 +1,2 @@\n def lookup(packet, key):\n'
            '-    return packet["rows"][key]\n+    return packet.get("rows", packet)[key]\n'))
        with patch('pr_review.owner_experiments.investigate', return_value=repair) as model:
            issue_supervision.guidance(self.session, state, batch, spec)
            self.assertEqual(1, model.call_count)
            inputs = model.call_args.args[-1]['input']
            diagnosis, = inputs['prior_probe_diagnoses']
            self.assertEqual((1, tree, spec['body'], comparison['hypothesis']),
                             (diagnosis['cycle'], diagnosis['tree'], diagnosis['quote'], diagnosis['hypothesis']))
            self.assertNotEqual(tree, inputs['current_tree'])
            for role, status in [('original', 'fail'), ('alternative', 'pass')]:
                row = diagnosis[role]
                self.assertEqual(status, row['status'])
                self.assertEqual(status, checks.read_receipt(row['receipt'])['status'])
            evidence = self.session.path / 'issue-supervision' / batch['id'] / '2/1/probe-evidence.json'
            self.assertEqual([diagnosis], json.loads(evidence.read_text())['prior_probe_diagnoses'])
        gate = checks.gate(self.session, state, batch, spec)
        self.assertEqual('fail', gate['status'])
        self.assertIn('unwrapped', gate['summary'])
        # The same command and finding ID under a revised requirement need a fresh assessment.
        revised = {'body': 'Look up the requested ID for wrapped rows.'}
        with patch('pr_review.owner_experiments.investigate', return_value=stop) as model:
            issue_supervision.guidance(self.session, state, batch, revised)
            self.assertEqual(1, model.call_count)
            self.assertNotIn('prior_probe_diagnoses', model.call_args.args[-1]['input'])

    def test_version_two_batch_retains_regression_schema(self):
        def implement(session, state, batch, specification, feedback):
            batch['issue_recovery_version'] = 2
            return test_issue_engine.IssueEngineTest.fix(self, session, state, batch, specification, feedback)
        with patch('pr_review.issue_harness.invoke', side_effect=implement):
            result = self.f.start(issue_harness=True)
        self.assertEqual('ready', result['batches'][-1]['status'])
        self.last()
        schema = json.loads((self.workspace() / 'prompts/synthesis.schema.json').read_text())
        self.assertIn('regression_basis', schema['required'])
        self.assertNotIn('related_examples', schema['properties'])

    def test_persistent_recovery_failure_returns_to_fixer_only_once(self):
        from pr_review import issue_harness
        state, batch = self.pending()
        batch['review_history']['cycles'] = [dict(id=1)]
        batch['harness_phase'] = 'review'
        failure = dict(status='fail', summary='marker is missing', next_action='inspect_recovery')
        with patch('pr_review.issue_recovery_checks.gate', return_value=failure), \
                patch('pr_review.issue_harness.invoke', side_effect=self.fix) as fixer, \
                patch('pr_review.issue_candidate.selection', return_value=[]):
            for _ in range(2):
                with self.assertRaises(ApiError) as caught:
                    issue_harness.execute(self.session, state, batch, batch['remote_head'])
                self.assertEqual('blocked_external', caught.exception.code)
                self.assertIn('marker is missing', str(caught.exception))
            self.assertEqual(1, fixer.call_count)
        self.assertEqual(1, batch['check_return_cycle'])
        self.assertEqual('review', batch['harness_phase'])

    def test_actual_fixer_tree_gate_and_terminal_diagnosis_reuse(self):
        self.run_recurring_repair(interrupt=False)

    def test_interrupted_limit_diagnosis_uses_submitted_proposal_on_allocation(self):
        self.run_recurring_repair(interrupt=True)

    def run_recurring_repair(self, *, interrupt):
        from pr_review import issue_supervision, issue_recovery_checks as checks
        state, batch = self.pending()
        self.assertEqual(3, batch['issue_recovery_version'])
        spec = {'body': 'The marker file must exist.'}
        case = dict(name='marker', covers=['R1'], reference='plan', quote=spec['body'],
                    argv=['test', '-f', 'marker'], stdin='', predicts_pass=False)
        proposal = dict(action='experiment', hypothesis='Missing marker', focus='Create marker',
                        comparisons=[], probes=[case], patch='diff --git a/marker b/marker\nnew file mode 100644\n'
                        '--- /dev/null\n+++ b/marker\n@@ -0,0 +1 @@\n+done\n')
        tree = batch['checkpoint']['tree']
        ep = dict(tree=tree, blockers=['R1'], status='pending', turns=[])
        batch.update(issue_supervision={'1': ep}, supervisor_choice=batch['settings']['fix'])
        hist = batch['review_history']
        hist.update(cycles=[dict(id=1, origin='first', blockers=['R1'])],
                    findings={'R1': {'observations': [{'finding': {'evidence': 'Missing marker'}}]}})
        with patch('pr_review.owner_experiments.investigate', return_value=proposal):
            issue_supervision.guidance(self.session, state, batch, spec)
        self.assertEqual('fail', checks.gate(self.session, state, batch, spec)['status'])
        self.assertNotIn('verified_fixer', ep)
        (Path(state['worktree']) / 'marker').write_text('equivalent implementation\n')
        batch['checkpoint'] = owner_git.checkpoint(self.session, state, 'actual fixer')
        actual = batch['checkpoint']['tree']
        batch['attempts'].append(dict(kind='issue_harness', recovery_cycle=1, status='complete', path='attempt-1',
                                      before={'tree': tree}, after={'tree': actual}))
        self.assertIsNone(checks.gate(self.session, state, batch, spec))
        with patch('pr_review.owner_experiments.replay', side_effect=AssertionError('duplicate replay')):
            self.assertIsNone(checks.gate(self.session, state, batch, spec))
        self.assertEqual(actual, ep['verified_fixer']['tree'])
        record = dict(id='rejected', cycle=1, candidate=dict(tree=actual), lineage={'F1': 'R2'}, raw=dict(
            assessment='changes_requested', findings=[dict(id='F1', blocking=True, evidence='File is empty')],
            related_examples=[dict(blocker='F1', prior_id='R1', quote=spec['body'])]))
        hist['rounds'] = [dict(id='first', candidate=dict(tree=tree), raw={}), record]
        hist['findings']['R2'] = {'observations': [{'finding': record['raw']['findings'][0]}]}
        binding = checks.contract(state, batch, spec)
        batch['review_stop'] = dict(details={})
        unrelated = dict(record, raw=dict(record['raw'], related_examples=[]))
        self.assertIsNone(issue_supervision.episode_for(batch, ['R2'], unrelated, binding))
        batch['settings']['recovery_limit_seconds'] = 0
        with patch('pr_review.owner_experiments.investigate', side_effect=AssertionError('budget exhausted')):
            issue_supervision.diagnose_limit(self.session, state, batch, spec, record, binding)
        self.assertEqual('budget_exhausted', batch['review_stop']['details']['diagnosis']['status'])
        batch['settings'].pop('recovery_limit_seconds')
        discriminating = dict(case, name='content', covers=['R2'], argv=['test', '-f', 'content'])
        boundary = dict(case, covers=['R2'], predicts_pass=True)
        changed = dict(proposal, probes=[discriminating, boundary], patch=proposal['patch'].replace('marker', 'content'),
                       strategy_change=[dict(requirement='R2', common_cause='Existence alone is insufficient',
                             different_approach='Preserve both files', discriminator='content', boundary_check='marker')])
        if interrupt:
            def submit_then_interrupt(session, state, batch, context):
                scratch = context['directory'] / 'scratch'
                scratch.mkdir()
                (scratch / 'submitted-proposal.json').write_text(json.dumps(changed))
                raise KeyboardInterrupt
            with patch('pr_review.owner_experiments.investigate', side_effect=submit_then_interrupt):
                with self.assertRaises(KeyboardInterrupt):
                    issue_supervision.diagnose_limit(self.session, state, batch, spec, record, binding)
            state = self.session.load()
            batch = state['batches'][-1]
            diag, = batch['issue_diagnoses'].values()
            self.assertEqual('pending', diag['status'])
            with patch('pr_review.owner_experiments.investigate', side_effect=AssertionError('duplicate dispatch')):
                issue_supervision.diagnose_limit(self.session, state, batch, spec, record, binding)
                cycle = dict(id=2, blockers=['R2'], origin=record['id'])
                batch['review_history']['cycles'].append(cycle)
                issue_supervision.schedule(batch, cycle, record, binding)
                issue_supervision.guidance(self.session, state, batch, spec)
            self.assertEqual('complete', diag['status'])
            self.assertEqual(diag['handoff'], batch['issue_supervision']['2']['handoff'])
            return
        with patch('pr_review.owner_experiments.investigate', return_value=changed) as model:
            issue_supervision.diagnose_limit(self.session, state, batch, spec, record, binding)
            issue_supervision.diagnose_limit(self.session, state, batch, spec, record, binding)
            self.assertEqual(1, model.call_count)
        self.assertEqual(1, len(hist['cycles']))
        diag, = batch['issue_diagnoses'].values()
        self.assertIn('handoff', diag)
        self.assertEqual(['R2'], list(diag['strategy']))
        self.assertEqual(1, len(diag['turns']))
        issue_supervision.schedule(batch, dict(id=2, blockers=['R2']), record, binding)
        self.assertEqual(diag['handoff'], batch['issue_supervision']['2']['handoff'])
        self.assertEqual(2, diag['allocated_to'])
        with patch('pr_review.owner_experiments.replay', side_effect=AssertionError('tampered receipt reused')):
            gate_account = ep['gate_accounts'][ep['verified_fixer']['gate']]
            receipt, = gate_account['receipts'].values()
            Path(receipt['path']).write_text('{}')
            with self.assertRaisesRegex(ApiError, 'measurement changed'):
                checks.gate(self.session, state, batch, spec)

    def test_exhausted_investigation_hands_unexecuted_case_to_fixer(self):
        from pr_review import issue_supervision
        state, batch = self.pending()
        spec = {'body': 'Keep the earlier case working.'}
        probe = dict(name='earlier case', covers=['R1'], reference='plan', quote=spec['body'],
                     argv=['test', '-f', 'marker'], stdin='', predicts_pass=False)
        episode = dict(tree=batch['checkpoint']['tree'], blockers=['R1'], turns=[], status='pending')
        batch.update(issue_supervision={'1': dict(turns=[dict(controls=[probe],
                     receipts=[dict(probe=0, variant='before', status='fail')])]), '2': episode},
                     supervisor_choice=batch['settings']['fix'])
        batch['settings']['recovery_limit_seconds'] = 0
        batch['review_history'].update(cycles=[{'id': 2}], findings={
            'R1': {'observations': [{'finding': {'evidence': 'Earlier input lost'}}]}})
        with patch('pr_review.owner_experiments.investigate', side_effect=AssertionError('budget expired')):
            guidance, = issue_supervision.guidance(self.session, state, batch, spec)
        self.assertIn('earlier case before=unexecuted after=unexecuted', guidance)
        self.assertIn('Continue the allocated repair', guidance)
        path = self.session.path / 'issue-supervision' / batch['id'] / '2/1/probe-evidence.json'
        self.assertEqual([probe], json.loads(path.read_text())['probes'])

    def test_concurrent_source_edit_during_preview_discards_result_without_adoption(self):
        from pr_review import issue_candidate
        state, batch = self.pending()
        tree = batch['checkpoint']['tree']
        verify = issue_verification.verify_live
        def edit_before_validation(run, when, **kwargs):
            if when == 'after':
                (Path(state['worktree']) / 'new.py').write_text('value = 1\n')
            return verify(run, when, **kwargs)
        with patch.object(issue_verification, 'verify_live', side_effect=edit_before_validation), \
                patch.object(issue_verification, 'approved_commands', return_value={self.command_text}):
            reply = issue_candidate.check(self.session, state, batch, [self.command_text], tree, mutable=True)
        self.assertEqual('inconclusive', reply['status'])
        self.assertNotIn('integrity_failure', batch)
        self.assertFalse(issue_verification.references(batch))

    def test_real_approved_paragraph_collects_without_a_selection_mock(self):
        from pr_review import owner_import
        owner_import.from_issue(self.session,
            {'revision': 2, 'body': '## Verification\nRun `' + self.command_text + '`. '
             'Paid providers and live forge smoke tests are not required.', 'acceptance': ['Both work together']},
            {'title': 'Provider slots', 'html_url': 'https://github.com/org/repo/issues/12'}, 'workflow')
        self.real_approval = True
        self.test_missing_source_identity_collects_candidate_evidence_and_resumes_synthesis()

    def test_independent_reports_are_reused_after_controller_verification(self):
        state = self.session.load()
        state['settings']['final_review']['reviewer_slots'] = self.SLOTS
        self.session.save(state)
        self.test_missing_source_identity_collects_candidate_evidence_and_resumes_synthesis()
        commands = self.commands()
        for slot in ('reviewer-1', 'reviewer-2'):
            self.assertEqual(1, sum(c['stage'] == slot for c in commands), commands)

    def pending(self):
        with patch('pr_review.issue_harness.invoke', side_effect=self.fix), \
                patch('pr_review.issue_verification.collect', return_value=False), self.assertRaises(ApiError) as caught:
            self.f.start(issue_harness=True)
        self.assertEqual('review_incomplete', caught.exception.code)
        state = self.session.load()
        return state, state['batches'][-1]

    def collect(self, state, batch):
        with patch('pr_review.issue_verification.approved_commands', return_value={self.command_text}):
            return issue_verification.collect(self.session, state, batch,
                [{'command': self.command_text, 'category': 'evidence'}])

    def test_failed_command_does_not_repeat_or_allow_acceptance(self):
        self.test_source = 'import unittest\nclass Check(unittest.TestCase):\n    def test_bad(self): self.fail("broken")\n'
        state, batch = self.pending()
        self.assertTrue(self.collect(state, batch))
        record = issue_verification.index(batch)[0]
        self.assertEqual(('failed', 1, 'verified'), (record['status'], record['exit_code'], record['source_check']))
        self.assertEqual({}, issue_verification.matching_blockers(self.session, state, batch,
                         [{'command': self.command_text, 'category': 'evidence'}]))
        self.assertFalse(self.collect(state, batch))
        extra = self.command_text + ' -v'
        with patch('pr_review.issue_verification.approved_commands', return_value={self.command_text, extra}):
            self.assertFalse(issue_verification.collect(self.session, state, batch,
                [{'command': extra, 'category': 'evidence'}]))
        self.assertEqual(1, len(batch['verification_runs']))
        self.verdict('passed')
        with self.assertRaises(ApiError) as caught:
            self.f.start(batch=batch['id'])
        self.assertEqual('invalid_result', caught.exception.code)
        self.assertNotIn('final_tree', self.last())

    def test_output_limit_stops_and_retains_nonpassing_receipt(self):
        self.test_source = 'print("x" * 200000)\n'
        state, batch = self.pending()
        with patch.object(issue_verification, 'MAX_LOG_BYTES', 100000):
            self.assertTrue(self.collect(state, batch))
            record = issue_verification.index(batch)[0]
        self.assertEqual('unavailable', record['status'])
        self.assertIn('output byte limit', record['error'])
        self.assertIsNone(record['exit_code'])
        self.assertLessEqual(record['stdout']['bytes'], 100000)
        self.assertFalse(self.collect(state, batch))

    def test_timeout_is_durable_and_not_retried(self):
        self.test_source = 'import time\ntime.sleep(5)\n'
        state, batch = self.pending()
        with patch.object(issue_verification, 'MAX_SECONDS', 0.3):
            self.assertTrue(self.collect(state, batch))
        record = issue_verification.index(batch)[0]
        self.assertEqual('timeout', record['status'])
        self.assertEqual(124, record['exit_code'])
        self.assertFalse(self.collect(state, batch))

    def test_modified_snapshot_is_rejected_without_modifying_live_checkout(self):
        self.test_source = 'from pathlib import Path\nPath("source.txt").write_text("changed")\n'
        state, batch = self.pending()
        original = (Path(state['worktree']) / 'source.txt').read_bytes()
        self.assertTrue(self.collect(state, batch))
        record = issue_verification.index(batch)[0]
        self.assertEqual('failed', record['source_check'])
        self.assertNotEqual('completed', record['status'])
        self.assertEqual(original, (Path(state['worktree']) / 'source.txt').read_bytes())
        self.assertNotIn('integrity_failure', batch)

    def test_log_tampering_invalidates_receipt_and_acceptance_proof(self):
        state, batch = self.pending()
        self.collect(state, batch)
        batch.update(final_tree=batch['checkpoint']['tree'], harness_evidence_proof={
            'tree': batch['checkpoint']['tree'], 'bundles': [],
            'controller_verification': issue_verification.references(batch)})
        self.assertTrue(test_evidence.proof_current(batch))
        record = issue_verification.index(batch)[0]
        Path(record['stderr']['path']).write_text('forged success')
        with self.assertRaises(ApiError) as caught:
            issue_verification.index(batch)
        self.assertEqual('test_evidence_integrity', caught.exception.code)
        self.assertFalse(test_evidence.proof_current(batch))

    def test_running_intent_recovers_unknown_outcome_without_reexecution(self):
        state, batch = self.pending()
        self.collect(state, batch)
        record = batch['verification_runs'][0]
        record['status'] = 'running'
        record.pop('reference')
        self.session.save(state)
        with patch('pr_review.issue_verification.processes.run', side_effect=AssertionError('must not execute')):
            self.assertTrue(self.collect(state, batch))
        result = issue_verification.index(batch)[0]
        self.assertEqual('interrupted', result['status'])
        self.assertIsNone(result['exit_code'])
        self.assertEqual('unknown', result['source_check'])
        self.assertFalse(self.collect(state, batch))

    def test_explicit_synthesis_rerun_allows_one_new_attempt(self):
        state, batch = self.pending()
        self.collect(state, batch)
        self.assertFalse(self.collect(state, batch))
        batch['review_reruns'] = {'synthesis': 'explicit-retry'}
        self.session.save(state)
        self.assertTrue(self.collect(state, batch))
        self.assertFalse(self.collect(state, batch))
        self.assertEqual([None, 'explicit-retry'], [r['epoch'] for r in issue_verification.index(batch)])

    def test_changed_candidate_requires_new_verification(self):
        state, batch = self.pending()
        self.collect(state, batch)
        old_tree = batch['checkpoint']['tree']
        (Path(state['worktree']) / 'source.txt').write_text('new candidate\n')
        batch['checkpoint'] = owner_git.checkpoint(self.session, state, 'next candidate')
        self.session.save(state)
        self.assertTrue(self.collect(state, batch))
        self.assertEqual([old_tree, batch['checkpoint']['tree']],
                         [r['candidate']['tree'] for r in issue_verification.index(batch)])

    def test_command_count_bound_is_preserved_on_resume(self):
        state, batch = self.pending()
        commands = [self.command_text, self.command_text + ' -v']
        with patch.object(issue_verification, 'MAX_COMMANDS', 1), \
                patch('pr_review.issue_verification.approved_commands', return_value=set(commands)):
            blockers = [{'command': c, 'category': 'evidence'} for c in commands]
            self.assertTrue(issue_verification.collect(self.session, state, batch, blockers))
            self.assertFalse(issue_verification.collect(self.session, state, batch, blockers))
        self.assertEqual(1, len(issue_verification.index(batch)))

    def test_unapproved_commands_and_environment_blockers_are_not_executed(self):
        state, batch = self.pending()
        with patch('pr_review.issue_verification.processes.run', side_effect=AssertionError('must not execute')):
            self.assertFalse(issue_verification.collect(self.session, state, batch,
                [{'command': self.command_text, 'category': 'evidence'}]))
            with patch('pr_review.issue_verification.approved_commands', return_value={self.command_text}):
                self.assertFalse(issue_verification.collect(self.session, state, batch,
                    [{'command': self.command_text, 'category': 'environment'}]))
        self.assertEqual([], batch['verification_runs'])


class CommandSelectionTest(unittest.TestCase):
    def test_explicit_project_lint_and_pg_format_checks(self):
        prefix = 'uv run --no-sync '
        checks = ['ruff check .', 'ruff format --check .', 'pre-commit run pg_format --all-files --show-diff-on-failure']
        for check in checks:
            self.assertEqual(check.split(), issue_verification.parse_command(prefix + check).tool_argv)
        for check in ['ruff check . --fix', 'ruff format .', 'pre-commit run --all-files', 'pre-commit install']:
            self.assertIsNone(issue_verification.parse_command(prefix + check))

    def test_required_checks_survive_unrelated_negative_sentence_in_same_paragraph(self):
        unittest_command = ('PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=lib:tests python3 -m unittest '
                            'test_slot_settings test_planning_review test_issues test_issue_settings test_api')
        paragraph = (f'Run `{unittest_command}`, followed by `make check-backend`. '
                     'Check help and documentation against the tested economical/expensive distinction, '
                     'Owner precedence and API scope. Paid providers and live forge smoke tests are not required.')
        with patch('pr_review.issue_verification.specification.handoff',
                   return_value={'text': '## Verification\n' + paragraph}):
            self.assertEqual({unittest_command, 'make check-backend'}, issue_verification.approved_commands(None, None))

    def test_sentence_selection_preserves_code_and_excludes_actual_prohibitions(self):
        text = ('## Verification\nDo not run `make test-integration`. Run `make check-backend`. '
                'Optional: `make lint`.\n'
                'Run `python3 -m unittest package.test_case`. '
                'Run `pytest -k "not slow"`.\n'
                'Do not run `make check-unit` or `make check-all`.\n')
        with patch('pr_review.issue_verification.specification.handoff', return_value={'text': text}):
            self.assertEqual({'make check-backend', 'python3 -m unittest package.test_case', 'pytest -k "not slow"'},
                             issue_verification.approved_commands(None, None))

    def test_uv_requires_an_unambiguous_project_directory(self):
        command = issue_verification.parse_command('uv run --no-sync --directory ./tools/quality pytest')
        projects = {'root': {'directory': '.'}}
        with self.assertRaisesRegex(ApiError, 'tools/quality'):
            command.profile_project({'projects': projects})
        projects.update(a={'directory': 'tools/quality'}, b={'directory': './tools/quality'})
        with self.assertRaisesRegex(ApiError, 'tools/quality'):
            command.profile_project({'projects': projects})

    def test_only_literal_supported_approved_checks_are_selected(self):
        document = {'text': '## Verification\nRun `make check-backend` and `PYTHONPATH=lib:tests python3 -m unittest test_api`.\n'
                           '```sh\npytest tests\nmake smoke\nmake check; echo extra\n```\n'
                           'Do not run `make test-integration`.\n'
                           'Optional: `make lint`.\n'
                           '## Implementation\nExample: `make verify`.\n'
                           'Plain prose: make test\n'}
        with patch('pr_review.issue_verification.specification.handoff', return_value=document):
            self.assertEqual({'make check-backend', 'PYTHONPATH=lib:tests python3 -m unittest test_api', 'pytest tests'},
                             issue_verification.approved_commands(None, None))
        for command in ('make smoke', 'make check; echo bad', 'make check | tee log', 'make check && true',
                        'HOME=/tmp make check', 'PATH=/tmp make check', 'PYTHONPATH=/tmp python3 -m unittest',
                        'python3 -c "print(1)"', 'make -f /tmp/Makefile check', 'make check$(touch bad)',
                        '/tmp/pytest', 'npm install', 'pytest `pwd`', 'uv sync', 'uv run', 'uv run --script test.py',
                        'uv run --with ruff ruff check', 'uv run --directory ../elsewhere pytest',
                        'uv run --directory /tmp pytest', 'uv run --directory', 'uv run python -c "print(1)"',
                        'uv run ruff check --fix', 'uv run ruff format', 'uv run ty check | tail -8'):
            with self.subTest(command=command):
                self.assertIsNone(issue_verification.parse_command(command))
