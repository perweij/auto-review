"""Issue recovery compares the right case and keeps replay identities stable."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from pr_review import issue_supervision as recovery, review_history
from pr_review.common import ApiError, digest


def probe(name, **changes):
    return dict(dict(name=name, covers=['R1'], reference='plan', quote='required',
                     argv=['test', '-f', name], stdin='', predicts_pass=False), **changes)


class IssueReplayTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.turn = dict(citations={'R1': dict(reference='base', quotes=['worked'])})
        self.proposal = dict(action='experiment', patch='fix')
        self.outcomes = {}
        self.calls = []

    def run_checks(self, current, retained=()):
        if 'controls' not in self.turn:
            recovery.freeze_controls(self.turn, current, retained)
        def run(session, state, batch, tree, path, case, patch, budget):
            self.calls.append((case['name'], tree, patch))
            outcome = self.outcomes.get(self.calls[-1], 'pass')
            if isinstance(outcome, Exception):
                raise outcome
            return dict(tree=tree, patch=digest(patch), status=outcome)
        with patch.object(recovery.experiments, 'replay', side_effect=run):
            recovery.replay(Mock(), {}, {'baseline': 'base'}, self.turn, self.directory, 'candidate',
                            'original', dict(self.proposal, probes=self.turn['controls']), None)
        return recovery.demonstrated(self.turn, ['R1'])

    def test_explicit_historical_claim_requires_baseline_to_pass(self):
        current = [probe('case', reference='base', quote='worked')]
        self.outcomes['case', 'candidate', ''] = 'fail'
        self.assertTrue(self.run_checks(current))
        self.turn.pop('receipts')
        self.outcomes['case', 'original', ''] = 'inconclusive'
        self.assertFalse(self.run_checks(current))
        self.assertEqual(3, len(self.turn['receipts']))

    def test_invalid_baseline_citation(self):
        claim = dict(reference='wrong', source='worked', scenario='read', impact='loss',
                     reproducer='check', blocker='F1')
        with self.assertRaises(ApiError):
            review_history.validate_regressions(dict(findings=[dict(id='F1', blocking=True)],
                                                     regression_basis=[claim]), 'base')

    def test_plan_probe_alone_cannot_establish_an_explicit_regression(self):
        self.outcomes['case', 'candidate', ''] = 'fail'
        self.assertFalse(self.run_checks([probe('case')]))

    def test_partial_run_resumes_frozen_controls_and_protects_prior_case(self):
        self.outcomes['new', 'candidate', ''] = 'fail'
        key = ('old', 'candidate', 'fix')
        self.outcomes[key] = ApiError('recovery_budget', 'expired')
        with self.assertRaises(ApiError):
            self.run_checks([probe('new')], [probe('old', reference='base')])
        self.assertEqual(3, len(self.turn['receipts']))
        self.calls.clear()
        self.outcomes[key] = 'fail'
        self.assertFalse(self.run_checks([probe('different')]))
        self.assertEqual([key], self.calls)

    def test_retention_prefers_real_failures_then_recent_controls(self):
        def episode(name, result):
            return dict(turns=[dict(controls=[probe(name)], receipts=[
                dict(probe=0, variant='before', status=result)])])
        batch = dict(issue_supervision={str(i): episode(str(i), 'fail' if i == 1 else 'pass')
                                        for i in range(1, 7)})
        cases, omitted = recovery.retained_cases(batch, 7, ['R1'])
        self.assertEqual(['1', '6', '5', '4'], [p['name'] for p in cases])
        self.assertEqual(['2', '3'], omitted)

    def test_retention_preserves_distinct_citations_for_one_command(self):
        recovery.freeze_controls(self.turn, [probe('case')], [
            probe('case', covers=['R2'], quote='second requirement')])
        self.turn['receipts'] = [dict(probe=0, variant='before', status='pass')]
        batch = dict(issue_supervision={'1': dict(turns=[self.turn])})
        cases, omitted = recovery.retained_cases(batch, 2, ['R1', 'R2'])
        following = dict(citations={})
        recovery.freeze_controls(following, [], cases)
        self.assertEqual([], omitted)
        self.assertEqual(1, len(following['controls']))
        self.assertEqual(self.turn['sources'], following['sources'])
