"""Owner discovery, scoped verification and durable follow-ups."""
import json
from types import SimpleNamespace
import unittest

from engine_fixture import EngineFixture, finding
from pr_review import acceptance, owner_depth, owner_git
from pr_review.common import ApiError, read_json


class VerificationTest(EngineFixture):
    def assess(self):
        return acceptance.review_owner(self.session, self.state, self.batch, self.keys, self.data)[1]

    def test_prompts_split_only_the_discovery_allowance(self):
        self.data['verification_cases'] = [self.case()]
        run = SimpleNamespace(settings={'reviewer_slots': self.SLOTS}, candidate={'baseline_ref': 'base',
                              'baseline': 'base', 'sha': 'head'})
        for depth in ('medium', 'low', 'max', None):
            if depth:
                self.batch['review_depth'] = depth
            else:
                self.batch.pop('review_depth')
            adapter = self.adapter()
            for slot, limit in zip(self.SLOTS, (2, 1)):
                prompt = adapter.reviewer_instructions(run, slot)
                self.assertIn('Compare cumulative changes since baseline', prompt)
                if depth == 'medium':
                    self.assertIn(f'up to {limit} optional', prompt)
                else:
                    self.assertNotIn('optional input scenario', prompt)
                if depth in ('medium', 'low'):
                    self.assertIn('verification_cases.json', prompt)
            for template in ('synthesis-acceptance.txt', 'synthesis-acceptance-report.txt'):
                prompt = adapter.synthesis_instructions(template)
                self.assertNotIn('optional input scenario', prompt)
                self.assertEqual(depth in ('max', None), 'omissions' in prompt)

    def test_repeated_repair_replays_the_same_assignment_until_verified(self):
        self.single_reviewer()
        self.batch.update(review_depth='medium', auto_commit=True)
        self.verdict('changes_requested', findings=[finding('F1', blocking=True, source='new')])
        self.assess()
        assignment = self.batch['review_assignment']
        self.assertIn('R1-F1', assignment['defects'])
        for index in range(1, 4):
            (self.worktree / 'source.txt').write_text(f'changed candidate {index}')
            self.batch['checkpoint'] = owner_git.checkpoint(self.session, self.state, 'repair')
            if index == 3:
                self.verdict()
            result = self.assess()
            self.assertEqual('passed' if index == 3 else 'changes_requested', result['assessment'])
            saved = self.session.load()['batches'][-1]
            self.assertEqual(assignment, saved['review_assignment'])
            self.assertIn('Verification only', self.stdin_copy.read_text())
            self.assertNotIn('Compare cumulative changes since baseline', self.stdin_copy.read_text())
            self.assertIn('Ask only about new obligations', self.stdin_copy.read_text())
            self.assertNotIn('optional input scenario', self.stdin_copy.read_text())
            context = read_json(self.workspace() / 'context/review_assignment.json')
            self.assertEqual(assignment['defects'], context['defects'])
        self.assertEqual(4, len(saved['final_review_rounds']))
        self.assertEqual('resolved', result['requirement_history']['R1-F1']['status'])

    def test_repair_introducing_operational_cost_may_still_need_a_decision(self):
        self.single_reviewer()
        self.batch.update(review_depth='medium', auto_commit=True)
        self.verdict('changes_requested', findings=[finding('F1', blocking=True, source='new')])
        self.assess()
        frozen = self.batch['review_assignment']
        (self.worktree / 'source.txt').write_text('repair with a new storage service')
        self.batch['checkpoint'] = owner_git.checkpoint(self.session, self.state, 'repair')
        self.verdict('needs_input', questions=['May this repair require a storage service?'])
        review = self.assess()
        self.assertEqual('clarify', review['outcomes'][0]['status'])
        self.assertEqual(frozen, self.batch['review_assignment'])
        self.assertIn('repair_comparison.previous_tree', self.stdin_copy.read_text())

    def test_missing_discovery_result_on_the_same_tree_does_not_restart_discovery(self):
        self.single_reviewer()
        self.batch.update(review_depth='medium')
        self.verdict('changes_requested', findings=[finding('F1', blocking=True, source='new')])
        self.assess()
        self.assertEqual(set(), self.reran(self.assess))
        (self.workspace() / 'reviews/synthesis.json').unlink()
        self.verdict()
        self.assertEqual({'synthesis'}, self.reran(self.assess))
        self.assertIn('Verification only', self.stdin_copy.read_text())
        self.assertEqual('resolved', self.batch['final_review_rounds'][-1]['previous_dispositions'][0]['status'])

    def test_repair_regression_compares_with_the_rejected_tree(self):
        self.single_reviewer()
        self.batch.update(review_depth='low')
        self.verdict('changes_requested', findings=[finding('F1', blocking=True, source='new')])
        self.assess()
        previous = self.batch['checkpoint']['tree']
        (self.worktree / 'source.txt').write_text('only the new behavior works')
        self.batch['checkpoint'] = owner_git.checkpoint(self.session, self.state, 'repair')
        self.verdict('changes_requested', findings=[finding('F2', blocking=True, source='new')])
        raw = read_json(self.result_file)
        raw['repair_basis'] = [dict(blocker='F2', target='regression', kind='regression', reference=previous,
            source='Established reader', scenario='Read an existing file', impact='Previously accepted file fails.',
            reproducer='Compare the reader on the same saved bytes before and after the edit.')]
        self.result_file.write_text(json.dumps(raw))
        result = self.assess()
        self.assertEqual('changes_requested', result['assessment'])
        self.assertEqual('resolved', result['requirement_history']['R1-F1']['status'])
        self.assertEqual('open', result['requirement_history']['R2-F2']['status'])
        self.assertEqual(previous, result['repair_basis'][0]['reference'])


class TargetTest(unittest.TestCase):
    def test_a_shared_authority_does_not_authorize_another_example(self):
        assignment = dict(defects={'R1-F1': dict(requirement='R1-F1', reference='thread:input')})
        row = dict(target='R1-F1', blocker='F2', kind='feedback', reference='thread:input')
        group = dict(blockers=['F2'], prior_id='R1-F1', relationship='another_example')
        value = dict(repair_basis=[row], requirements=[group], case_results=[], checks=[])
        def check():
            owner_depth.check_targets(value, assignment, 'before', {})
        with self.assertRaises(ApiError):
            check()
        group['relationship'] = 'continued'
        check()
        row['target'] = 'case/task/known'
        with self.assertRaises(ApiError):
            check()
        value['case_results'].append(dict(id='task/known', status='failed'))
        check()
        row.update(target='regression', kind='regression', reference='old-baseline')
        with self.assertRaises(ApiError):
            check()
        row['reference'] = 'before'
        check()
        row.update(target='repository_check', reproducer='run checks -> fails')
        with self.assertRaises(ApiError):
            check()
        value['checks'].append(row['reproducer'])
        check()
