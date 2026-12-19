"""Owner recovery from technical stops, using real detached Git checkouts."""
import os
import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

import test_owner as fixtures
from pr_review import owner_candidate, owner_experiments, owner_git, owner_recovery, session_trace
from pr_review.common import ApiError
from pr_review.owner_state import OwnerSession
from pr_review.storage import write_json

PATCH = """diff --git a/source.txt b/source.txt
--- a/source.txt
+++ b/source.txt
@@ -1 +1 @@
-fixed
+recovered
"""

LABEL_PATCH = """diff --git a/label.txt b/label.txt
new file mode 100644
--- /dev/null
+++ b/label.txt
@@ -0,0 +1 @@
+label
"""


def proposal(patch_text=PATCH):
    return dict(action='experiment', hypothesis='The output still has the old value.',
                focus='Correct the returned value and retain the other behavior.', patch=patch_text, probes=[
                    dict(name='selected output', covers=list(owner_recovery.obligations({'blocking': ['Wrong output']})), reference='thread:T1', quote='Please fix this', predicts_pass=False,
                         argv=['python3', '-B', '-'], stdin="from pathlib import Path\n"
                         "import subprocess\nassert not subprocess.check_output(['git', 'remote'])\n"
                         "raise SystemExit(0 if Path('source.txt').read_text() == 'recovered\\n' else 1)\n")])


class SupervisionTest(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.OwnerTest()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.supervisors = []
        self.review_trees = []

    def drive(self, *, combined=False, answer=proposal, implement=True, blockers=None, batch_id=None, regression=False):
        def model(session, state, batch, role, data):
            if role == 'supervisor':
                self.supervisors.append(data)
                return answer() if answer else owner_experiments.investigate(session, state, batch, data)
            result = self.f.model(session, state, batch, role, data)
            if role == 'fix' and data.get('supervision_probes') and implement:
                self.assertTrue(any(p in data['repair_focus'] for p in (PATCH, LABEL_PATCH)))
                Path(state['worktree'], 'source.txt').write_text('recovered\n')
                batch['checkpoint'] = owner_git.checkpoint(session, state, 'focused repair')
            if role == 'review' and combined == bool(data.get('scope')):
                self.review_trees.append(batch['checkpoint']['tree'])
                if Path(state['worktree'], 'source.txt').read_text() == 'fixed\n':
                    result.update(assessment='changes_requested', blocking=blockers or ['Wrong output'], case_results=[],
                                  repair_basis=[dict(kind='feedback', blocker=b, reference='thread:T1',
                                                     source='Please fix this', scenario='Read output', impact='Wrong value',
                                                     reproducer='Check selected output') for b in blockers or ['Wrong output']])
                    if regression:
                        for row in result['repair_basis']:
                            row.update(kind='regression', reference=batch['baseline'], source='The existing reader returns the value.')
            return result
        with patch('pr_review.owner_providers.invoke', side_effect=model):
            view = self.f.request('owner-fix', batch=batch_id) if batch_id else self.f.fix(auto_commit=True)
            return view['batches'][-1]

    def test_pinned_combined_regression_checks_first_repair(self):
        from engine_stub import owner_review

        def reviewed(*args):
            result, review = owner_review(*args)
            review['finding_coverage'] = {text: owner_recovery.blocker_id(text) for text in review['blocking']}
            return result, review

        def experiment():
            value = proposal()
            probe = value['probes'][0]
            citation = self.supervisors[-1]['input']['regression_citations'][probe['covers'][0]]
            probe.update(reference=citation['reference'], quote=citation['quotes'][0])
            return value

        with patch('pr_review.acceptance.review_owner', side_effect=reviewed):
            batch = self.drive(combined=True, regression=True, answer=experiment)
        self.assertEqual('ready', batch['status'])
        self.assertEqual(1, batch['repairs'])
        self.assertEqual(1, len(self.supervisors))
        self.assertEqual(2, len(self.review_trees))
        self.assertNotEqual(*self.review_trees)
        self.assertEqual('verified', batch['supervision']['phase'])

    def test_cross_finding_comparison_replays_same_probes_on_both_candidates(self):
        from engine_stub import owner_review
        baseline = self.f.git('rev-parse', self.f.head + '^{tree}')
        def independently_review(*args):
            result, review = owner_review(*args)
            review['requirement_history'] = {
                'R1-F1': dict(status='resolved', sources=[{'reference': 'thread:T1'}]),
                'R2-F3': dict(status='open', sources=[{'reference': 'thread:T1'}])}
            return result, review

        def paired():
            value = proposal()
            new = dict(value['probes'][0], name='Preserve changed output', covers=[], predicts_pass=True,
                       stdin="from pathlib import Path\nraise SystemExit(Path('source.txt').read_text() not in "
                             "('fixed\\n', 'recovered\\n'))")
            value['probes'].append(new)
            return value
        with patch('pr_review.acceptance.review_owner', side_effect=independently_review), patch(
                'pr_review.owner_recovery.recent_attempts', return_value=([], [baseline])):
            batch = self.drive(combined=True, answer=paired)
        self.assertEqual('ready', batch['status'])
        turn = batch['supervision']['turns'][0]
        matrix = turn['candidate_comparison']
        self.assertEqual(set(matrix[baseline]), set(matrix[turn['tree']]))
        guard = owner_recovery.controls_key(paired()['probes'][1])
        self.assertEqual('fail', matrix[baseline][guard])
        self.assertEqual('pass', matrix[turn['tree']][guard])

    def test_scope_reassessment_returns_to_independent_review_once_on_same_tree(self):
        def answer():
            inputs = self.supervisors[-1]['input']
            if len(self.supervisors) == 1:
                self.assertTrue(inputs['allow_scope_review'])
                return dict(action='scope_review', patch='', probes=[], comparisons=[],
                            hypothesis='The observations leave two supported release interpretations.',
                            focus='Independently assess the consequence against the selected requirement.')
            self.assertFalse(inputs['allow_scope_review'])
            return proposal()
        batch = self.drive(combined=True, answer=answer)
        self.assertEqual('ready', batch['status'])
        self.assertEqual(2, len(self.supervisors))
        self.assertGreaterEqual(self.review_trees.count(self.supervisors[0]['tree']), 2)
        self.assertNotIn('release_question', batch)
        self.assertNotIn('release_answers', batch)

    def test_successful_round_never_starts_an_investigation(self):
        batch = self.f.fix(auto_commit=True)['batches'][-1]
        self.assertEqual('ready', batch['status'])
        self.assertNotIn('supervisor', [role for role, _ in self.f.calls])
        self.assertFalse(any('supervision' in t for t in [batch, *batch['tasks']]))
        report = json.loads(Path(batch['execution_report']['report_data_path']).read_text())
        self.assertFalse(any('recovery/' in row['role'] for row in report['activities']))

    def test_invalid_final_review_marks_acceptance_and_its_stop_edge(self):
        from pr_review.review_engine import Result
        def malformed(session, state, batch, keys, data):
            artifact = session.path / 'invalid-acceptance.json'
            write_json(artifact, {'outcomes': []})
            with session_trace.stage('acceptance', inputs=[batch['trace_candidate']]) as handle:
                session_trace.complete(handle, {'assessment': 'passed'}, artifact)
            return Result({'assessment': 'passed'}, 'completed', artifact), {'outcomes': []}
        with patch('pr_review.acceptance.review_owner', side_effect=malformed), self.assertRaises(ApiError):
            self.f.fix(auto_commit=True)
        batch = self.f.request('owner-read')['batches'][-1]
        journal = json.loads((Path(self.f.path) / 'batch-reports' / batch['id'] / 'execution-trace.json').read_text())
        stages = {s['role']: s for s in journal['stages']}
        self.assertEqual('completed', stages['control/candidate_review']['status'])
        self.assertEqual('invalid_result', stages['acceptance']['outcome'])
        self.assertEqual([stages['acceptance']['id']], stages['control/stopped/invalid_result']['inputs'])

    def incomplete_fix(self, *, clarify=False, answer=None):
        roles = []
        def model(session, state, batch, role, data):
            roles.append(role)
            if role == 'supervisor':
                self.assertEqual(1, roles.count(role))
                return answer(data) if answer else proposal()
            result = self.f.model(session, state, batch, role, data)
            if role == 'fix':
                result.update(complete=False, case_results=[], blocking=['Wrong output'])
                if data.get('supervision_probes'):
                    Path(state['worktree'], 'source.txt').write_text('recovered\n')
                    batch['checkpoint'] = owner_git.checkpoint(session, state, 'repair awaiting replay')
                    result.update(blocking=[], summary='Could not run verification')
                    if clarify:
                        result['outcomes'][0].update(status='clarify', evidence='Which output is required?')
                        if clarify == 'technical':
                            result['maintainer_question'] = None
            elif role == 'review' and 'task' in data:
                self.assertEqual('reviewing', batch['tasks'][0]['supervision']['phase'])
                self.assertEqual(['pass'], [r['status'] for r in data['recovery_evidence']])
            return result
        with patch('pr_review.owner_providers.invoke', side_effect=model):
            return self.f.fix(auto_commit=True)['batches'][-1], roles

    def test_incomplete_supervised_fixer_is_replayed_before_review(self):
        batch, roles = self.incomplete_fix()
        self.assertEqual('ready', batch['status'])
        self.assertEqual(['plan', 'fix', 'supervisor', 'fix', 'review', 'review'], roles)

    def test_supervised_fixer_clarification_reaches_operator(self):
        batch, roles = self.incomplete_fix(clarify=True)
        self.assertEqual(['plan', 'fix', 'supervisor', 'fix'], roles)
        self.assertEqual('paused', batch['status'])
        self.assertIn('Which output is required?', batch['recovery_stop'])

    def test_technical_clarification_allows_supervised_replay(self):
        batch, roles = self.incomplete_fix(clarify='technical')
        self.assertEqual('ready', batch['status'])
        self.assertEqual(['plan', 'fix', 'supervisor', 'fix', 'review', 'review'], roles)

    def test_answered_fixer_question_does_not_skip_supervised_replay(self):
        batch, _ = self.incomplete_fix(clarify=True)
        def model(session, state, batch, role, data):
            self.assertNotEqual('supervisor', role)
            report = self.f.model(session, state, batch, role, data)
            if role == 'fix':
                Path(state['worktree'], 'source.txt').write_text('recovered\n')
                batch['checkpoint'] = owner_git.checkpoint(session, state, 'answered fix')
            if role == 'review' and 'task' in data:
                self.assertEqual(['pass'], [r['status'] for r in data['recovery_evidence']])
            return report
        with patch('pr_review.owner_providers.invoke', side_effect=model):
            resumed = self.f.request('owner-fix', batch=batch['id'], question_id=batch['scope_question']['id'],
                                     scope_answer='Use recovered output.')['batches'][-1]
        self.assertEqual('ready', resumed['status'])
        self.assertEqual('verified', resumed['tasks'][0]['supervision']['phase'])

    def test_deadline_saves_implementation_proposal_and_resume_keeps_its_evidence(self):
        def at_deadline(data):
            data['budget'].deadline = 0
            return proposal()
        batch, _ = self.incomplete_fix(answer=at_deadline)
        task = batch['tasks'][0]
        ep = task['supervision']
        self.assertEqual('recovery_budget', ep['paused_for'])
        self.assertTrue(ep['turns'][0]['proposal_hash'])
        self.assertFalse(ep['receipts'])
        session = OwnerSession({'session': self.f.path})
        state = session.load()
        saved = state['batches'][-1]['tasks'][0]
        saved['review'] = dict(saved['implementation'], blocking=['Earlier review blocker'])
        session.save(state)
        resumed = self.drive(batch_id=batch['id'], answer=lambda: self.fail('Repeated a completed supervisor call'))
        self.assertEqual('ready', resumed['status'])
        after = resumed['tasks'][0]['supervision']
        self.assertEqual(ep['evidence'], after['evidence'])
        self.assertEqual(1, len(after['turns']))

    def test_active_deadline_replays_valid_proposal_without_another_model_call(self):
        def at_deadline():
            self.supervisors[-1]['budget'].active_deadline = owner_recovery.time.monotonic()
            return proposal()
        batch = self.drive(answer=at_deadline)
        self.assertEqual('ready', batch['status'])
        self.assertEqual(1, len(self.supervisors))
        turn, = batch['tasks'][0]['supervision']['turns']
        self.assertIn('replay_offset_seconds', turn)

    def test_interrupted_supervisor_does_not_consume_a_no_progress_attempt(self):
        def interrupted():
            raise ApiError('cancelled', 'Cancelled before a response')
        with self.assertRaises(ApiError):
            self.drive(answer=interrupted)
        batch = self.f.request('owner-read')['batches'][-1]
        self.assertEqual('interrupted', batch['tasks'][0]['supervision']['turns'][0]['status'])
        # A hard process exit would have left only the pre-dispatch record on disk.
        session = OwnerSession({'session': self.f.path})
        state = session.load()
        turn = state['batches'][-1]['tasks'][0]['supervision']['turns'][0]
        turn.update(status='pending')
        turn.pop('outcome')
        session.save(state)
        resumed = self.drive(batch_id=batch['id'], answer=lambda: proposal(''))
        ep = resumed['tasks'][0]['supervision']
        self.assertEqual(['interrupted', 'completed', 'completed'], [turn['status'] for turn in ep['turns']])
        self.assertEqual(2, ep['inconclusive'])

    def test_an_undispatched_supervisor_turn_uses_the_current_choice(self):
        real, seeded = owner_recovery.investigate, []

        def investigate(session, state, batch, target, data, tree, budget):
            ep = target['supervision']
            if not seeded:      # saved before a crash, never sent to a model
                seeded.append(dict(id='seeded', tree=tree, intent=owner_recovery.investigation_intent(ep, tree),
                                   choice=dict(provider='codex', model='old-model', effort='low'), status='pending'))
                ep['turns'].append(seeded[0])
            return real(session, state, batch, target, data, tree, budget)
        with patch('pr_review.owner_recovery.investigate', side_effect=investigate):
            batch = self.drive()
        self.assertEqual('ready', batch['status'])
        current = batch['settings']['review']          # the inherited supervisor choice
        self.assertEqual(current, self.supervisors[0]['choice'])
        turn = next(t for t in batch['tasks'][0]['supervision']['turns'] if t['id'] == 'seeded')
        self.assertEqual((current, True), (turn['choice'], turn['dispatched']))

    def test_individual_recovery_gate_and_report(self):
        batch = self.drive()
        self.assertEqual('ready', batch['status'])
        target = batch['tasks'][0]
        self.assertEqual('verified', target['supervision']['phase'])
        self.assertEqual(1, len(self.supervisors))
        self.assertEqual(3, len(self.review_trees))
        report = json.loads(Path(batch['execution_report']['report_data_path']).read_text())
        rows = [r for r in report['activities'] if r['role'].startswith('recovery/')]
        self.assertEqual(['experiment', 'fail', 'pass', 'pass'], [r['status'] for r in rows])
        self.assertTrue(all(Path(r['recovery_artifact']).is_file() for r in rows))
        edges = [(e['source'], e['target']) for e in report['transitions']]
        self.assertIn((rows[0]['id'], rows[1]['id']), edges)
        diagram = Path(batch['execution_report']['report_path']).read_text()
        self.assertIn('Recovery investigation', diagram)
        self.assertIn('Recovery handoff', diagram)
        self.assertIn('Recovery independent check', diagram)

    def test_changed_strategy_must_distinguish_the_repair(self):
        key = owner_recovery.blocker_id('Wrong output')
        redirect = {'R1-F1': dict(expected='Read selected output', coverage=[key],
                    previous_repairs=[dict(approach='First repair'), dict(approach='Second repair')])}
        original = self.f.model

        def model(session, state, batch, role, data):
            report = original(session, state, batch, role, data)
            if role == 'review' and data.get('scope'):
                report['strategy_change'] = redirect
            if role == 'fix' and data.get('supervision_probes'):
                Path(state['worktree'], 'source.txt').write_text('recovered\n')
                tree = owner_git.checkpoint(session, state, 'working repair')['tree']
                checker = owner_candidate.CandidateCheck(session, state, batch, batch, self.f.root)
                self.assertEqual('pass', checker.check(tree, 60)['status'])
            return report

        def answer():
            inputs = self.supervisors[-1]['input']
            self.assertEqual(redirect, inputs['strategy_change'])
            value = proposal()
            reader = value['probes'][0]
            value['probes'].append(dict(reader, name='unchanged neighbor', stdin='print("ok")', predicts_pass=True))
            name = 'unchanged neighbor' if len(self.supervisors) == 1 else 'selected output'
            value['strategy_change'] = [dict(requirement='R1-F1', common_cause='Earlier repairs only fixed one reader.',
                different_approach='Fix the shared output.', discriminator=name)]
            return value

        with patch.object(self.f, 'model', side_effect=model):
            batch = self.drive(combined=True, answer=answer)
        self.assertEqual('ready', batch['status'])
        self.assertEqual(2, len(self.supervisors))
        self.assertIn('distinguishing probe', self.supervisors[1]['input']['latest_observation'])
        diagram = Path(batch['execution_report']['report_path']).read_text()
        self.assertIn('Recovery strategy change', diagram)
        self.assertIn('Recovery candidate check', diagram)
        self.assertEqual(1, len(batch['supervision']['handoffs']))

    def test_recurring_examples_require_passing_boundary_before_handoff(self):
        key = owner_recovery.blocker_id('Wrong output')
        redirect = {'R1-F1': dict(expected='Read selected output', coverage=[key], check_nearby_case=True,
                    previous_repairs=[dict(approach='First repair'), dict(approach='Second repair')])}
        original = self.f.model

        def model(session, state, batch, role, data):
            report = original(session, state, batch, role, data)
            if role == 'review' and data.get('scope'):
                report['strategy_change'] = redirect
            return report

        def answer():
            value = proposal()
            reader = value['probes'][0]
            if len(self.supervisors) > 2:
                return dict(action='stop', hypothesis='Fixer omitted the label.', focus='Inspect incomplete edit.', patch='', probes=[])
            boundary = dict(reader, name='nearby and valid input', predicts_pass=False,
                            stdin="from pathlib import Path\nassert Path('source.txt').read_text().strip()\n"
                                  "assert Path('label.txt').is_file() and Path('label.txt').read_text().strip() == 'label'\n")
            value['probes'].append(boundary)
            if len(self.supervisors) == 2:
                self.assertIn('nearby case', self.supervisors[-1]['input']['latest_observation'])
                value['patch'] += LABEL_PATCH
            value['strategy_change'] = [dict(requirement='R1-F1', common_cause='Missing shared state',
                different_approach='Update shared state', discriminator=reader['name'], boundary_check=boundary['name'])]
            return value

        with patch.object(self.f, 'model', side_effect=model):
            # The fixture fixer only writes source.txt. The actual-candidate gate must catch the missing label.
            batch = self.drive(combined=True, answer=answer)
        ep = batch['supervision']
        self.assertTrue(any(t.get('boundary_checks') for t in ep['turns']))
        self.assertEqual('paused', batch['status'])
        self.assertEqual(1, len(ep['handoffs']))
        self.assertEqual(2, len(self.review_trees))  # No independent review of the incomplete edit.

    def test_combined_recovery_verifies_again(self):
        batch = self.drive(combined=True)
        self.assertEqual('ready', batch['status'])
        self.assertEqual('verified', batch['supervision']['phase'])
        self.assertEqual(1, len(self.supervisors))
        self.assertEqual(3, len(self.review_trees))
        self.assertEqual(batch['final_tree'], self.review_trees[-1])

    def failed_handoff(self, partial=False):
        """Fail the first supervised combined fixer call like a provider usage limit."""
        real, focus = self.f.model, []

        def model(session, state, batch, role, data):
            if role == 'fix' and data.get('supervision_probes') and not focus:
                focus.append(data['repair_focus'])
                before = batch['checkpoint']
                if partial:
                    Path(state['worktree'], 'source.txt').write_text('partial\n')
                batch['checkpoint'] = owner_git.checkpoint(session, state, 'fix after')
                batch['attempts'].append(dict(role='fix', status='failed', before=before, after=batch['checkpoint'],
                                              git_admin_before=batch['git_admin'], error='Claude usage limit reached'))
                raise ApiError('model_failed', 'Claude usage limit reached: resets 11:10am (UTC).')
            return real(session, state, batch, role, data)
        self.f.model = model
        with self.assertRaises(ApiError):
            self.drive(combined=True)
        self.f.model = real
        batch = self.f.request('owner-read')['batches'][-1]
        self.assertEqual(('paused', 'gate'), (batch['status'], batch['supervision']['phase']))
        self.assertTrue(batch['combined_repair_pending'])
        return batch, focus

    def test_unchanged_failed_handoff_is_sent_to_the_fixer_again_on_plain_resume(self):
        batch, focus = self.failed_handoff()
        fixes = []
        real = self.f.model

        def model(session, state, batch, role, data):
            if role == 'fix':
                fixes.append(data['repair_focus'])
            return real(session, state, batch, role, data)
        self.f.model = model
        resumed = self.drive(combined=True, batch_id=batch['id'])
        self.assertEqual('ready', resumed['status'])
        self.assertEqual(1, len(self.supervisors))          # the sealed proposal is reused
        self.assertEqual(focus, fixes)                      # by one fixer call, before any further review
        self.assertEqual(batch['repairs'] + 1, resumed['repairs'])
        self.assertEqual(3, len(self.review_trees))
        self.assertNotIn('combined_repair_pending', resumed)
        retried = next(a for a in resumed['attempts'] if a.get('status') == 'failed')
        self.assertIn('unchanged_on_resume', retried)
        self.assertNotIn('adopted_at', retried)
        self.assertNotIn('gate_failed', json.dumps(resumed['supervision']))

    def test_failed_handoff_that_changed_files_still_requires_adoption(self):
        batch, _ = self.failed_handoff(partial=True)
        with patch('pr_review.owner_providers.invoke') as paid, self.assertRaises(ApiError) as caught:
            self.f.request('owner-fix', batch=batch['id'])
        paid.assert_not_called()
        self.assertEqual('interrupted_task', caught.exception.code)
        saved = self.f.request('owner-read')['batches'][-1]
        self.assertEqual('gate', saved['supervision']['phase'])
        self.assertNotIn('unchanged_on_resume', saved['attempts'][-1])

    def test_two_inconclusive_turns_reuse_evidence_and_resume_without_cost(self):
        batch = self.drive(answer=lambda: proposal(''))
        ep = batch['tasks'][0]['supervision']
        self.assertEqual(('stopped', 2, 1), (ep['phase'], len(ep['turns']), len(ep['receipts'])))
        self.assertEqual(2, len(self.supervisors))
        with patch('pr_review.owner_providers.invoke') as paid, patch('pr_review.owner_providers.preflight') as auth:
            self.f.request('owner-read')
            resumed = self.f.request('owner-fix', batch=batch['id'])['batches'][-1]
            paid.assert_not_called()
            auth.assert_not_called()
        self.assertEqual(batch['recovery_stop'], resumed['recovery_stop'])

    def test_changed_settings_return_a_saved_recovery_stop_without_resetting_it(self):
        batch = self.drive(answer=lambda: proposal(''))
        ep = batch['tasks'][0]['supervision']
        settings = self.f.change_settings(lambda s: s['fix'].update(model='different'))
        with patch('pr_review.owner_providers.invoke') as paid, patch('pr_review.owner_providers.preflight') as auth:
            resumed = self.f.request('owner-fix', batch=batch['id'])['batches'][-1]
            paid.assert_not_called()
            auth.assert_not_called()
        self.assertEqual(batch['recovery_stop'], resumed['recovery_stop'])
        saved = OwnerSession({'session': self.f.path}).load()['batches'][-1]
        self.assertEqual(ep, saved['tasks'][0]['supervision'])           # turns, receipts and budgets are unchanged
        self.assertEqual(batch['settings'], saved['settings'])           # applied when model work next runs
        self.assertNotIn('settings_transitions', saved)
        self.assertNotEqual(settings, saved['settings'])

    def test_fixer_must_produce_the_demonstrated_change_before_review(self):
        batch = self.drive(implement=False)
        self.assertEqual('paused', batch['status'])
        self.assertEqual(2, len(self.review_trees))
        self.assertEqual(2, len(self.supervisors))
        self.assertIn('failed the demonstrated controls', self.supervisors[-1]['input']['latest_observation'])

    def test_failed_exploratory_probe_does_not_block_independent_review(self):
        exploratory = dict(proposal()['probes'][0], name='Discarded hypothesis', covers=[],
                           argv=['python3', '-c', 'raise SystemExit(1)'], stdin='')
        def answer():
            if len(self.supervisors) == 1:
                return dict(proposal(''), probes=[exploratory])
            return proposal()
        batch = self.drive(answer=answer)
        ep = batch['tasks'][0]['supervision']
        identity = owner_recovery.controls_key(exploratory)
        self.assertEqual('ready', batch['status'])
        first, second = ep['turns']
        self.assertEqual('fail', first['after'][identity])
        self.assertNotIn(identity, second['before'])
        self.assertEqual([owner_recovery.controls_key(proposal()['probes'][0])], ep['required_pass'])

    def test_inconclusive_probe_can_be_superseded_by_passing_coverage(self):
        def answer():
            value = proposal()
            value['probes'].append(dict(value['probes'][0], name='Unavailable harness',
                                        argv=['python3', '-c', 'raise SystemExit(2)'], stdin=''))
            return value
        batch = self.drive(answer=answer)
        ep = batch['tasks'][0]['supervision']
        self.assertEqual('ready', batch['status'])
        turn, = ep['turns']
        self.assertCountEqual(['inconclusive', 'pass'], turn['after'].values())
        fixer, = [data for role, data in self.f.calls if role == 'fix' and data.get('supervision_probes')]
        self.assertEqual(['selected output'], [p['name'] for p in fixer['supervision_probes']])

    def test_earlier_passing_exploratory_control_must_still_pass(self):
        guard = dict(proposal()['probes'][0], name='Old behavior', covers=[],
                     stdin="from pathlib import Path\nraise SystemExit(Path('source.txt').read_text() != 'fixed\\n')")
        def answer():
            if len(self.supervisors) == 1:
                return dict(proposal(''), probes=[guard])
            return proposal()
        batch = self.drive(answer=answer)
        ep = batch['tasks'][0]['supervision']
        self.assertEqual('paused', batch['status'])
        self.assertNotIn('handoffs', ep)
        self.assertEqual('fail', ep['turns'][-1]['after'][owner_recovery.controls_key(guard)])

    def measurement_change(self, *, combined=False, original_exit=2, link=True, batch_id=None, second_guard=False,
                           followup=False):
        guard = dict(proposal()['probes'][0], name='Original reader', covers=[], predicts_pass=True,
                     stdin="from pathlib import Path\nrows = Path('new.txt').read_text().splitlines()\n"
                           f"raise SystemExit({original_exit} if len(rows) != 1 else int(not all(rows)))")
        key = owner_recovery.controls_key(guard)
        alternative = dict(guard, name='Read each record',
                           stdin="from pathlib import Path\nrows = Path('new.txt').read_text().splitlines()\n"
                                 "print(rows)\nraise SystemExit(int(not rows or not all(rows)))")
        other = dict(guard, name='Original byte reader', stdin=guard['stdin'].replace('read_text()', 'read_bytes()'))
        other_key = owner_recovery.controls_key(other)
        def answer():
            context = self.supervisors[-1]['input']
            if followup and context['current_findings'].get('control_results'):
                if any(c['name'] == 'Required label' for c in context['controls'].values()):
                    return dict(proposal(''), probes=[dict(guard, name='Additional reader', stdin=alternative['stdin'] + '\n')])
                value = proposal(LABEL_PATCH)
                value['probes'] = [dict(guard, name='Required label', covers=list(context['required_coverage']),
                                        stdin="from pathlib import Path\nraise SystemExit(int(not Path('label.txt').exists()))")]
                return value
            if key not in context['controls']:
                value = proposal()
                value['probes'].append(guard)
                if second_guard:
                    value['probes'].append(other)
                return value
            if original_exit == 2:
                self.assertIn(key, context['inconclusive_protected_controls'])
            identity = owner_recovery.controls_key(alternative)
            saved = identity in context['controls']
            links = [dict(original=key, alternative=identity if saved else alternative['name'])] if link else []
            if second_guard and saved:
                self.assertIn(other_key, context['latest_observation'])
                links.append(dict(original=other_key, alternative=identity))
            return dict(proposal(''), probes=[] if saved else [alternative],
                        comparisons=links,
                        hypothesis='The old reader only understands one record.')
        original_model = self.f.model
        def model(session, state, batch, role, data):
            report = original_model(session, state, batch, role, data)
            if role == 'fix' and data.get('supervision_probes'):
                Path(state['worktree'], 'new.txt').write_text('first\nsecond\n')
                if LABEL_PATCH in data['repair_focus']:
                    Path(state['worktree'], 'label.txt').write_text('label\n')
            if role == 'review' and data.get('control_dispute'):
                pairs = {k: [owner_recovery.controls_key(alternative)] for k in ([key, other_key] if second_guard else [key])}
                self.assertEqual(pairs, data['control_dispute']['comparisons'])
                observed = {r['control_id']: r for r in data['recovery_evidence']}
                self.assertEqual(('inconclusive', 2), (observed[key]['status'], observed[key]['exit_code']))
                self.assertIn('second', observed[owner_recovery.controls_key(alternative)]['stdout'])
                report['control_results'] = {k: dict(status='tested', evidence='Checked both records.') for k in pairs}
                if followup and not Path(state['worktree'], 'label.txt').exists():
                    report.update(assessment='changes_requested', blocking=['Missing label'], case_results=[],
                                  repair_basis=[dict(kind='feedback', blocker='Missing label', reference='thread:T1',
                                                     source='Please fix this', scenario='Read label', impact='Missing value',
                                                     reproducer='Open label.txt')])
            return report
        with patch.object(self.f, 'model', side_effect=model):
            return self.drive(combined=combined, answer=answer, batch_id=batch_id)

    def test_inconclusive_guard_and_passing_alternative_reach_independent_task_review(self):
        batch = self.measurement_change()
        self.assertEqual('ready', batch['status'])
        ep = batch['tasks'][0]['supervision']
        self.assertEqual(2, len(self.supervisors))
        self.assertEqual('verified', ep['phase'])
        self.assertEqual(ep['reverified_tree'], self.review_trees[-1])
        self.assertIn('control_results', batch['tasks'][0]['review'])
        diagram = Path(batch['execution_report']['report_path']).read_text()
        self.assertIn('Recovery gate inconclusive', diagram)
        self.assertIn('Recovery control dispute', diagram)

    def test_legacy_measurement_stop_resumes_once_and_preserves_history_on_combined_patch(self):
        batch = self.measurement_change(combined=True, link=False)
        self.assertEqual('paused', batch['status'])
        session = OwnerSession({'session': self.f.path})
        state = session.load()
        saved = state['batches'][-1]
        self.assertFalse(owner_recovery.investigable_stops(saved, state['settings']))
        # Older episodes stored the observations and receipts, but no opportunity to dispute a control.
        del saved['supervision']['control_investigation_tree']
        for turn in saved['supervision']['turns']:
            turn.pop('inconclusive_protected_controls', None)
        session.save(state)
        self.assertTrue(self.f.request('owner-read')['batches'][-1]['can_investigate_recovery'])
        count = len(self.supervisors)
        resumed = self.measurement_change(combined=True, batch_id=batch['id'])
        self.assertEqual('ready', resumed['status'])
        self.assertEqual(count + 1, len(self.supervisors))
        self.assertEqual(saved['supervision']['turns'], resumed['supervision']['turns'][:-1])
        self.assertEqual(batch['checkpoint']['tree'], resumed['final_tree'])
        self.assertIn('control_results', resumed['review'])

    def test_passing_alternative_cannot_override_a_protected_failure(self):
        batch = self.measurement_change(combined=True, original_exit=1)
        self.assertEqual('paused', batch['status'])
        self.assertNotIn('reverified_tree', batch['supervision'])
        self.assertFalse(batch['can_investigate_recovery'])
        self.assertEqual(2, len(self.review_trees))

    def test_partial_pairing_earns_a_turn_and_full_pairing_is_required_for_review(self):
        batch = self.measurement_change(second_guard=True)
        self.assertEqual('ready', batch['status'])
        self.assertEqual(3, len(self.supervisors))
        turns = batch['tasks'][0]['supervision']['turns']
        self.assertEqual(1, len(turns[1]['measured_alternatives']))
        self.assertEqual(2, len(turns[2]['control_dispute']['comparisons']))

    def test_control_links_preserve_the_recorded_authority_and_coverage(self):
        old = proposal()['probes'][0]
        key = owner_recovery.controls_key(old)
        alternative = dict(old, stdin="print('alternate')")
        identity = owner_recovery.controls_key(alternative)
        required = dict.fromkeys(old['covers'])
        ep = dict(controls={key: old}, required_pass=[key])
        value = dict(proposal(''), comparisons=[dict(original=key, alternative=alternative['name'])], probes=[alternative])
        self.assertEqual({key: [identity]}, owner_recovery.alternative_controls(ep, value, required))
        for changes in (dict(covers=[]), dict(reference='thread:T2'), dict(quote='different'), dict(stdin=old['stdin'])):
            with self.subTest(changes=changes), self.assertRaises(ApiError):
                owner_recovery.alternative_controls(ep, dict(value, probes=[dict(alternative, **changes)]), required)
        ep['controls'][identity] = dict(alternative, covers=[])
        with self.assertRaises(ApiError):
            owner_recovery.alternative_controls(ep, value, required)
        self.assertEqual({key: [identity]}, owner_recovery.measured_alternatives(
            {key: 'inconclusive', identity: 'pass', 'other': 'inconclusive'},
            {key, 'other'}, {key: [identity]}, {key: {}, 'other': {}}))

    def test_followup_repair_replays_reviewed_controls_and_requires_fresh_verdict(self):
        batch = self.measurement_change(followup=True)
        task = batch['tasks'][0]
        self.assertEqual('ready', batch['status'])
        self.assertEqual(3, len(self.supervisors))
        checks = [data for role, data in self.f.calls if role == 'review' and data.get('control_dispute')]
        self.assertEqual(2, len(checks))
        trees = [next(iter({row['tree'] for row in data['recovery_evidence']})) for data in checks]
        self.assertNotEqual(*trees)
        self.assertEqual(task['after']['tree'], trees[-1])
        self.assertIn('control_results', task['review'])

    def test_resume_reuses_paid_patch_blocked_by_previously_reviewed_control(self):
        with patch.object(owner_recovery, 'supported_controls', return_value={}), \
                patch.object(owner_recovery, 'replayable_repair', return_value=None):
            batch = self.measurement_change(combined=True, followup=True)
        self.assertEqual('paused', batch['status'])
        paid = len(self.supervisors)
        self.assertTrue(self.f.request('owner-read')['batches'][-1]['can_investigate_recovery'])
        resumed = self.measurement_change(combined=True, followup=True, batch_id=batch['id'])
        self.assertEqual('ready', resumed['status'])
        self.assertEqual(paid, len(self.supervisors))
        self.assertIn('replays', resumed['supervision']['turns'][-1])
        latest = resumed['supervision']['turns'][-1]
        extra, = [k for k, c in resumed['supervision']['controls'].items() if c['name'] == 'Additional reader']
        self.assertEqual('pass', latest['after'][extra])
        self.assertIn('control_results', resumed['review'])

    def test_reviewed_measurement_still_blocks_failures_and_unavailable_projects(self):
        pairs = {'old': ['a', 'b']}
        results = dict(old='inconclusive', a='pass', b='pass')
        self.assertEqual(pairs, owner_recovery.supported_controls(pairs, results, {'old': {}}))
        for key in results:
            with self.subTest(key=key):
                self.assertFalse(owner_recovery.supported_controls(pairs, {**results, key: 'fail'}, {'old': {}}))
        self.assertFalse(owner_recovery.supported_controls(pairs, results, {'old': {'unavailable_project': 'project'}}))

    def test_frozen_legacy_combined_stop_is_investigated_on_plain_resume(self):
        batch = self.drive(combined=True, answer=lambda: proposal(''))
        session = OwnerSession({'session': self.f.path})
        state = session.load()
        target = state['batches'][-1]
        target.pop('supervision')
        target['attempts'].append(dict(role='plan', status='complete', after=target['checkpoint'], result=dict(
            decision='repeated_failure', tasks=[dict(items=target['items'])])))
        session.save(state)
        self.assertTrue(self.f.request('owner-read')['batches'][-1]['can_investigate_recovery'])
        def investigate(session, state, batch, role, data):
            self.assertEqual('supervisor', role)
            return dict(action='stop', hypothesis='Both earlier candidates failed.', focus='Need a discriminating sample.',
                        probes=[], patch='')
        with patch('pr_review.owner_providers.invoke', side_effect=investigate) as model:
            resumed = self.f.request('owner-fix', batch=batch['id'])['batches'][-1]
            model.assert_called_once()
        self.assertEqual('Need a discriminating sample.', resumed['recovery_stop'])
        self.assertEqual(batch['checkpoint']['tree'], resumed['checkpoint']['tree'])

    def test_plain_resume_repairs_live_tree_with_held_tree_available_for_comparison(self):
        session = OwnerSession({'session': self.f.path})
        resumed = False
        investigations = []
        def model(session, state, batch, role, data):
            root = Path(state['worktree'])
            if role == 'plan':
                return dict(tasks=[dict(id=str(n), items=[item['key']], depends_on=[], rationale='Independent',
                                        expected=[dict(item=item['key'], outcome='fixed')])
                                   for n, item in enumerate(data['feedback'], 1)])
            if role == 'supervisor':
                if not resumed:
                    return dict(proposal(''), action='stop', focus='Hold failed task for investigation.')
                held = batch['tasks'][0]['held_checkpoint']['tree']
                self.assertEqual(batch['checkpoint']['tree'], data['tree'])
                self.assertNotEqual(held, data['tree'])
                with owner_experiments.workspace(session, state, batch, data['tree'], Path(data['directory']),
                                                 data['budget'], comparisons=data['input']['comparison_trees']) as (cwd, *_):
                    self.assertEqual('held', self.f.git('show', held + ':source.txt', cwd=cwd))
                    self.assertEqual('sibling\n', (cwd / 'source.txt').read_text())
                    (cwd / 'source.txt').write_text('sibling\nrecovered\n')
                    diff = self.f.git('diff', cwd=cwd) + '\n'
                investigations.append(diff)
                value = proposal(diff)
                value['probes'][0]['stdin'] = ("from pathlib import Path\n"
                    "raise SystemExit(Path('source.txt').read_text() != 'sibling\\nrecovered\\n')\n")
                return value
            result = dict(summary='Checked selected output', complete=True, blocking=[], checks=['read source.txt'],
                          outcomes=[dict(item=i['key'], status='fixed', evidence='Read the output')
                                    for i in data['feedback']])
            first = data.get('task') and data['feedback'][0]['key'] == 'thread:T1'
            if role == 'fix':
                if resumed:
                    self.assertIn(investigations[-1], data['repair_focus'])
                    subprocess.run(['git', 'apply', '-'], cwd=root, input=investigations[-1], text=True, check=True)
                else:
                    (root / 'source.txt').write_text('held\n' if first else 'sibling\n')
                batch['checkpoint'] = owner_git.checkpoint(session, state, 'task fix')
            elif first and not resumed:
                result.update(assessment='changes_requested', blocking=['Wrong output'], case_results=[],
                              repair_basis=[dict(kind='feedback', blocker='Wrong output', reference='thread:T1',
                                                 source='Please fix this', scenario='Read output', impact='Wrong value',
                                                 reproducer='Check selected output')])
            return result
        with patch('pr_review.owner_providers.invoke', side_effect=model):
            self.f.fix(auto_commit=True)
            state = session.load()
            batch = state['batches'][-1]
            task, sibling = batch['tasks']
            self.assertEqual('complete', sibling['status'])
            # A pre-supervisor batch persisted the planner decision at the held checkpoint.
            task.pop('supervision')
            batch['attempts'].append(dict(role='plan', after=task['held_checkpoint'], status='complete', result=dict(
                decision='repeated_failure', tasks=[dict(items=task['items'])])))
            session.save(state)
            resumed = True
            batch = self.f.request('owner-fix', batch=batch['id'])['batches'][-1]
        self.assertEqual(1, len(investigations))
        self.assertEqual('ready', batch['status'])
        self.assertEqual('sibling\nrecovered', self.f.git('show', batch['final_tree'] + ':source.txt'))
        ep = batch['tasks'][0]['supervision']
        self.assertEqual('verified', ep['phase'])
        turn, = ep['turns']
        self.assertEqual(['fail'], list(turn['held'].values()))
        self.assertEqual(['fail'], list(turn['before'].values()))
        self.assertEqual(['pass'], list(turn['after'].values()))

    def test_configured_claude_supervisor_runs_in_detached_checkout(self):
        session = OwnerSession({'session': self.f.path})
        state = session.load()
        state['settings']['recovery'] = dict(provider='claude', model='opus', effort='high')
        session.save(state)
        binary = self.f.root / 'claude'
        binary.write_text("""#!/usr/bin/env python3
import json, os, subprocess, sys
assert '--json-schema' in sys.argv and 'opus' in sys.argv
assert subprocess.run(['git', 'symbolic-ref', '-q', 'HEAD']).returncode == 1
assert not subprocess.check_output(['git', 'remote'])
assert 'retained_cases' in sys.stdin.read()
print(json.dumps(dict(type='result', subtype='success', structured_output=dict(
    action='stop', focus='No supported repair.', hypothesis='Missing original example.', patch='', probes=[]))))
""")
        binary.chmod(0o700)
        with patch('pr_review.owner_providers.discover', return_value={'models': [dict(value=state['settings']['recovery']['model'], efforts=['high'])]}), patch.dict(os.environ, {'PATH': str(self.f.root) + os.pathsep + os.environ['PATH'],
                                     'HOME': str(self.f.root), 'CLAUDE_CONFIG_DIR': str(self.f.root / 'claude-home')}):
            batch = self.drive(answer=None)
        ep = batch['tasks'][0]['supervision']
        self.assertEqual('No supported repair.', ep['message'])
        self.assertEqual('opus', ep['turns'][0]['choice']['model'])

    def test_codex_supervisor_and_controller_use_captured_profile(self):
        session = OwnerSession({'session': self.f.path})
        state = session.load()
        state['settings']['recovery'] = dict(provider='codex', model='test-model', effort='high')
        session.save(state)
        from pr_review import environment
        profile = dict(version=1, projects=dict(unit=dict(directory='.', environment=dict(RECOVERY_PROFILE='ready'))))
        write_json(environment.location(session.repo.project), {'profile': profile})
        value = proposal()
        probe = value['probes'][0]
        probe['argv'] = ['pr-review-check', 'unit', *probe['argv']]
        probe['stdin'] = "import os\nassert os.environ['RECOVERY_PROFILE'] == 'ready'\n" + probe['stdin']
        binary = self.f.root / 'codex'
        binary.write_text("""#!/usr/bin/env python3
import json, os, subprocess, sys
from pathlib import Path
assert '--output-schema' in sys.argv and 'test-model' in sys.argv
assert subprocess.check_output(['pr-review-check', 'unit', 'printenv', 'RECOVERY_PROFILE']).strip() == b'ready'
assert 'pr-review-check PROJECT' in sys.stdin.read()
Path(sys.argv[sys.argv.index('-o') + 1]).write_text(%r)
print(json.dumps({'type': 'turn.completed'}))
""" % json.dumps(value))
        binary.chmod(0o700)
        with patch('pr_review.owner_providers.discover', return_value={'models': [dict(value=state['settings']['recovery']['model'], efforts=['high'])]}), patch.dict(os.environ, {'PATH': str(self.f.root) + os.pathsep + os.environ['PATH'],
                                     'HOME': str(self.f.root), 'CODEX_HOME': str(self.f.root / 'codex-home')}):
            batch = self.drive(answer=None)
        self.assertEqual('ready', batch['status'])
        self.assertEqual(1, len(self.supervisors))
        self.assertEqual('test-model', batch['tasks'][0]['supervision']['turns'][0]['choice']['model'])

    def submit_during_call(self, provider, value):
        session = OwnerSession({'session': self.f.path})
        state = session.load()
        choice = dict(provider=provider, model='test-model', effort='high')
        state['settings']['recovery'] = choice
        session.save(state)
        binary = self.f.root / provider
        finished = self.f.root / 'continued-after-submission'
        binary.write_text("""#!/usr/bin/env python3
import ast, re, sys, time
from pathlib import Path
prompt = sys.stdin.read()
path = Path(ast.literal_eval(re.search(r'^    destination = Path\\((.*)\\)$', prompt, re.M)[1]))
tmp = path.with_suffix('.tmp')
tmp.write_text('{')
time.sleep(0.2)
tmp.write_text(%r)
tmp.replace(path)
time.sleep(6)
Path(%r).touch()
""" % (json.dumps(value), str(finished)))
        binary.chmod(0o700)
        with patch('pr_review.owner_providers.discover', return_value={'models': [dict(value='test-model', efforts=['high'])]}), patch.dict(
                os.environ, {'PATH': str(self.f.root) + os.pathsep + os.environ['PATH'],
                             'HOME': str(self.f.root), 'CODEX_HOME': str(self.f.root / 'codex-home'),
                             'CLAUDE_CONFIG_DIR': str(self.f.root / 'claude-home')}):
            batch = self.drive(answer=None)
        self.assertFalse(finished.exists())
        return batch

    def test_codex_early_submission_is_sealed_and_replayed_before_provider_exit(self):
        batch = self.submit_during_call('codex', proposal())
        self.assertEqual('ready', batch['status'])
        ep = batch['tasks'][0]['supervision']
        turn, = ep['turns']
        self.assertTrue(turn['proposal_hash'])
        self.assertEqual(['fail'], list(turn['before'].values()))
        self.assertEqual(['pass'], list(turn['after'].values()))
        self.assertEqual('verified', ep['phase'])

    def test_claude_early_submission_cannot_bypass_citation_check(self):
        value = proposal()
        value['probes'][0]['quote'] = 'Unrelated to the selected feedback.'
        batch = self.submit_during_call('claude', value)
        ep = batch['tasks'][0]['supervision']
        self.assertEqual('paused', batch['status'])
        self.assertIn('original citation', ep['last_observation'])
        self.assertIn('Probe 1 (selected output)', ep['last_observation'])
        self.assertEqual('invalid_proposal', ep['paused_for'])
        self.assertEqual((0, ['invalid_proposal'] * 2), (ep['inconclusive'], [t['status'] for t in ep['turns']]))
        self.assertFalse(ep['receipts'])

    def test_resume_rejected_legacy_regression_proposals_and_recheck_fix(self):
        wrong = proposal()
        wrong['probes'][0]['quote'] = 'Unrelated.'
        batch = self.drive(answer=lambda: wrong, regression=True)
        session = OwnerSession({'session': self.f.path})
        state = session.load()
        batch = state['batches'][-1]
        task = batch['tasks'][0]
        ep = task['supervision']
        ep.pop('invalid_proposal_intent')
        ep.update(paused_for='no_progress', inconclusive=2, last_observation=owner_recovery.LEGACY_PROBE_ERROR)
        for turn in ep['turns']:
            turn.update(status='inconclusive', outcome=ep['last_observation'])
        last = ep['turns'][-1]
        args = (batch, task, state['settings'])
        last['proposal_hash'] = 'already measured or sealed'
        self.assertFalse(owner_recovery.resumable(*args))
        del last['proposal_hash']
        last['intent'] = 'different evidence'
        self.assertFalse(owner_recovery.resumable(*args))
        last['intent'] = owner_recovery.investigation_intent(ep, batch['checkpoint']['tree'])
        draft = proposal()
        folder = owner_recovery.directory(session, batch, task) / last['id'] / 'scratch'
        folder.mkdir(exist_ok=True)
        write_json(folder / 'submitted-proposal.json', draft)
        session.save(state)
        self.assertTrue(self.f.request('owner-read')['batches'][-1]['can_investigate_recovery'])
        def confirm():
            inputs = self.supervisors[-1]['input']
            value = inputs['unverified_previous_submission']
            self.assertEqual(draft, value)
            probe, = value['probes']
            basis = inputs['regression_citations'][probe['covers'][0]]
            probe.update(reference=basis['reference'], quote=basis['quotes'][0])
            return value
        resumed = self.drive(batch_id=batch['id'], regression=True, answer=confirm)
        ep = resumed['tasks'][0]['supervision']
        self.assertEqual(('ready', 'verified', last['id']), (resumed['status'], ep['phase'], ep['citation_retry_turn']))
        self.assertEqual(3, len(self.supervisors))
        self.assertEqual(['fail'], list(ep['turns'][-1]['before'].values()))
        self.assertEqual(['pass'], list(ep['turns'][-1]['after'].values()))
        self.assertNotIn('control_investigation_tree', ep)

    def test_reworded_negative_prediction_cannot_earn_unlimited_attempts(self):
        def answer():
            value = proposal('')
            probe = value['probes'][0]
            probe['predicts_pass'] = True
            probe['stdin'] += '# alternative wording ' + str(len(self.supervisors))
            return value
        batch = self.drive(answer=answer)
        ep = batch['tasks'][0]['supervision']
        self.assertEqual(3, len(self.supervisors))
        self.assertEqual(1, len(ep['refuted']))
        self.assertEqual(2, ep['inconclusive'])

    def test_elapsed_limit_includes_archived_episodes_and_subsequent_resume(self):
        ep = dict(phase='stopped', paused_for='recovery_budget', elapsed=2, evidence=dict(assessment='changes_requested'))
        batch = dict(auto_commit=True, supervision=ep, archived_recovery_seconds=3,
                     tasks=[dict(previous_supervision=[dict(elapsed=4)], supervision=dict(elapsed=1))])
        self.assertEqual(0, owner_recovery.remaining({'recovery_limit_seconds': 10}, batch))
        self.assertFalse(owner_recovery.resumable(batch, batch, {'recovery_limit_seconds': 10}))
        self.assertTrue(owner_recovery.resumable(batch, batch, {'recovery_limit_seconds': 11}))

    def test_missing_profile_project_is_inconclusive(self):
        def answer():
            value = proposal()
            value['probes'][0]['argv'] = ['pr-review-check', 'missing', 'python3', '-']
            return value
        batch = self.drive(answer=answer)
        ep = batch['tasks'][0]['supervision']
        self.assertEqual('stopped', ep['phase'])
        self.assertEqual(2, len(self.review_trees))
        self.assertTrue(all(r['status'] == 'inconclusive' for r in ep['receipts'].values()))
        self.assertEqual('environment', ep['paused_for'])
        self.f.request('environment-save', profile=dict(version=1, projects=dict(missing=dict(directory='.'))))
        self.f.request('environment-apply', batch=batch['id'])
        resumed = self.drive(answer=answer, batch_id=batch['id'])
        self.assertEqual('ready', resumed['status'])
        self.assertEqual(ep['id'], resumed['tasks'][0]['previous_supervision'][0]['id'])

    def test_partial_experiment_cannot_dispatch_combined_fixer(self):
        other = 'Second independent regression'
        def answer():
            value = proposal()
            value['probes'].append(dict(value['probes'][0], name='Second check', argv=['python3', '-c', 'exit(2)'],
                                        stdin='', covers=list(owner_recovery.obligations({'blocking': [other]}))))
            return value
        batch = self.drive(combined=True, answer=answer, blockers=['Wrong output', other])
        self.assertEqual('paused', batch['status'])
        self.assertEqual(1, batch['repairs'])  # Only the ordinary combined repair.
        self.assertEqual(2, len(self.review_trees))
        self.assertIn('passing evidence', batch['recovery_stop'])
        self.assertIn('previous_experiment_patch', self.supervisors[-1]['input'])

    def test_interrupted_replay_reuses_sealed_proposal_and_baseline(self):
        real = owner_experiments.replay
        def replay(session, state, batch, tree, directory, probe, patch_text, budget):
            if patch_text:
                raise ApiError('cancelled', 'Interrupt paired replay')
            return real(session, state, batch, tree, directory, probe, patch_text, budget)
        with patch.object(owner_experiments, 'replay', side_effect=replay), self.assertRaises(ApiError):
            self.drive()
        batch = self.f.request('owner-read')['batches'][-1]
        ep = batch['tasks'][0]['supervision']
        self.assertEqual('pending', ep['turns'][0]['status'])
        self.assertTrue(ep['turns'][0]['proposal_hash'])
        self.assertEqual(1, len(ep['receipts']))
        def model(session, state, batch, role, data):
            self.assertNotEqual('supervisor', role)
            result = self.f.model(session, state, batch, role, data)
            if role == 'fix':
                self.assertIn('supervision_probes', data)
                Path(state['worktree'], 'source.txt').write_text('recovered\n')
                batch['checkpoint'] = owner_git.checkpoint(session, state, 'resumed handoff')
            return result
        with patch('pr_review.owner_providers.invoke', side_effect=model):
            resumed = self.f.request('owner-fix', batch=batch['id'])['batches'][-1]
        self.assertEqual('ready', resumed['status'])
        report = json.loads(Path(resumed['execution_report']['report_data_path']).read_text())
        reused = [r for r in report['activities'] if r.get('reused_from')]
        self.assertTrue({'recovery/investigation', 'recovery/probe'} <= {r['role'] for r in reused})

    def test_bound_receipt_is_checked_before_reuse(self):
        def answer():
            if len(self.supervisors) == 2:
                root = Path(self.supervisors[-1]['directory']).parent
                receipt, = root.glob('probe-*/receipt.json')
                receipt.write_text('{}')
            return proposal('')
        with self.assertRaises(ApiError) as caught:
            self.drive(answer=answer)
        self.assertEqual('integrity_failed', caught.exception.code)
        self.assertEqual(2, len(self.review_trees))

    def test_proposal_requires_a_selected_requirement(self):
        value = proposal()
        value['probes'][0]['quote'] = 'unrelated'
        with self.assertRaises(ApiError):
            owner_recovery.validate(value, {'feedback': self.f.feedback}, owner_recovery.obligations({'blocking': ['Wrong output']}))

    def test_replacement_for_resolved_regression_retains_only_its_protected_citation(self):
        value = proposal('')
        old = dict(value['probes'][0], reference=self.f.head, quote='Established reader behavior.')
        key = owner_recovery.controls_key(old)
        value['probes'] = [dict(old, name='Replacement reader', argv=['true'], covers=[])]
        value['comparisons'] = [dict(original=key, alternative='Replacement reader')]
        data = dict(feedback=self.f.feedback, repair_scope=dict(head=self.f.head))
        required = owner_recovery.obligations({'blocking': ['Different outstanding blocker']})
        def validate(protected):
            return owner_recovery.validate(value, data, required, controls={key: old}, protected=protected)
        self.assertTrue(validate({key}))
        with self.assertRaisesRegex(ApiError, 'original citation'):
            validate(set())
        value['probes'][0]['covers'] = list(required)
        with self.assertRaisesRegex(ApiError, 'original citation'):
            validate({key})
