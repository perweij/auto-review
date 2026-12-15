"""Issue recovery compares the right case and keeps replay identities stable."""
from pathlib import Path
import json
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

    def test_related_example_requires_new_blocker_prior_finding_and_exact_quote(self):
        value = dict(finding_lineage=[dict(local_id='F1', prior_id=None)],
                     findings=[dict(id='F1', blocking=True)])
        link = dict(blocker='F1', prior_id='R1', quote='preserve the marker')
        history = dict(findings={'R1': {}})
        for row in [dict(link, prior_id='R9'), dict(link, quote='different'), dict(link, blocker='F2')]:
            with self.subTest(row=row), self.assertRaises(ApiError):
                review_history.validate_examples(dict(value, related_examples=[row]), history, link['quote'])
        review_history.validate_examples(dict(value, related_examples=[link]), history, link['quote'])
        value['findings'][0]['blocking'] = False
        with self.assertRaises(ApiError):
            review_history.validate_examples(dict(value, related_examples=[link]), history, link['quote'])

    def test_comparison_requires_two_measured_controls_and_the_same_citation(self):
        original, alternative = probe('array'), probe('packet')
        turn = self.turn
        turn.update(contract='binding', proposal=dict(hypothesis='Shape mismatch', patch='', comparisons=[
            dict(original='array', alternative='packet')]), measurements={}, receipts=[])
        recovery.freeze_controls(turn, [original, alternative], [])
        for case in (original, alternative):
            key = recovery.owner_recovery.controls_key(case)
            identity = recovery.checks.receipt_key('binding', 'candidate', case, '', 'before')
            turn['measurements'][identity] = dict(path=case['name'], hash='hash')
            turn['receipts'].append(dict(control_key=key, variant='before', status='fail'))
        batch = dict(issue_supervision={'1': dict(tree='candidate', turns=[turn])})
        def diagnoses():
            return recovery.prior_probe_diagnoses(batch, 2, [original], 'binding')
        self.assertEqual(1, len(diagnoses()))
        alternative_source, = turn['sources'][recovery.owner_recovery.controls_key(alternative)]
        for changes in [dict(quote='different'), dict(covers=['R2']), dict(reference='other')]:
            with self.subTest(changes=changes), patch.dict(alternative_source, changes):
                self.assertEqual([], diagnoses())
        with patch.dict(turn['controls'][1], name='array'):
            self.assertEqual([], diagnoses())
        second = probe('legacy-packet')
        recovery.freeze_controls(turn, [original, alternative, second], [])
        turn['proposal']['comparisons'].append(dict(original='array', alternative=second['name']))
        turn['receipts'].append(dict(control_key=recovery.owner_recovery.controls_key(second),
                                     variant='before', status='pass'))
        turn['measurements'][recovery.checks.receipt_key('binding', 'candidate', second, '', 'before')] = {
            'path': 'legacy-packet', 'hash': 'another-hash'}
        self.assertEqual(['fail', 'pass'], [d['alternative']['status'] for d in diagnoses()])
        del turn['receipts'][1:]
        self.assertEqual([], diagnoses())

    def test_gate_resumes_missing_check_and_rechecks_after_profile_change(self):
        from pr_review import issue_recovery_checks as checks
        from pr_review.storage import hash_file
        spec = dict(body='required')
        artifact = self.directory / 'evidence'
        artifact.write_text('evidence')
        handoff = dict(controls=[probe('marker'), probe('boundary')], scope=digest([{}, spec]),
                       patch_path=str(artifact), patch_hash=hash_file(artifact),
                       evidence=dict(path=str(artifact), hash=hash_file(artifact)))
        ep = dict(turns=[], handoff=handoff, tree='before')
        batch = dict(id='test', baseline='base', fingerprints={}, settings={}, attempts=[],
                     review_history=dict(cycles=[dict(id=1)]), issue_supervision={'1': ep},
                     checkpoint=dict(tree='after'))
        session = Mock(path=self.directory)
        outcomes = iter(['pass', KeyboardInterrupt(), 'inconclusive', 'pass', 'pass', 'pass'])
        calls = []
        def replay(session, state, batch, tree, path, case, patch, budget):
            calls.append(case['name'])
            status = next(outcomes)
            if isinstance(status, BaseException):
                raise status
            receipt = dict(status=status, unavailable_project='example' if status == 'inconclusive' else None)
            path.mkdir(parents=True, exist_ok=True)
            (path / 'receipt.json').write_text(json.dumps(receipt))
            return receipt
        with patch.object(recovery.experiments, 'replay', side_effect=replay):
            with self.assertRaises(KeyboardInterrupt):
                checks.gate(session, {}, batch, spec)
            result = checks.gate(session, {}, batch, spec)
            self.assertEqual('verify_environment', result['next_action'])
            self.assertIsNone(checks.gate(session, {}, batch, spec))
            self.assertEqual(['marker', 'boundary', 'boundary', 'boundary'], calls)
            batch['environment_profile'] = {'version': 1}
            self.assertIsNone(checks.gate(session, {}, batch, spec))
            self.assertEqual(['marker', 'boundary'], calls[4:])
            self.assertIsNone(ep['verified_fixer']['attempt'])
