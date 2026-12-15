import copy
import json
from pathlib import Path
import tempfile
import unittest

import shadow


class ShadowTrialTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        (root / 'context').mkdir()
        (root / 'reviews').mkdir()
        self.owner_file = root / 'owner.json'
        spec = 'Recover a failed item. Record the PR checks. Verify after deployment.'
        identity = shadow.specification.description(spec)
        self.context_file = root / 'context/approved_specification.json'
        self.context_file.write_text(json.dumps({'document': spec, 'sha256': identity['sha256'], 'revision': 1}))
        (root / 'context/selected_feedback.json').write_text(json.dumps([{'kind': 'issue_plan', 'source': {
            'plan': {'revision': 1, 'digest': identity['digest']}}}]))
        candidate = {'sha': 'head', 'tree': 'tree', 'baseline': 'base'}
        (root / 'manifest.json').write_text(json.dumps({'candidate': candidate}))
        raw = {'assessment': 'changes_requested', 'checks': [], 'findings': [
            {'id': 'F1', 'title': 'Missing item', 'blocking': True, 'source': 'source.py', 'body_md': 'Observed loss',
             'evidence': 'Running the worker dropped a record'}], 'verification_blockers': [
            {'command': 'check', 'reason': 'No receipt', 'manual_command': 'check'}], 'outcomes': []}
        artifact = root / 'reviews/synthesis.json'
        artifact.write_text(json.dumps(raw))
        self.record = {'id': 'round', 'raw': raw, 'artifact': str(artifact),
                       'artifact_hash': shadow.digest(artifact.read_bytes()), 'candidate': candidate, 'completed': False}
        self.batch = {'execution_kind': 'issue_harness', 'review_history': {
            'rounds': [self.record], 'cycles': [{'origin': 'a-different-round', 'id': 2}]}}
        self.owner_file.write_text(json.dumps({'batches': [self.batch]}))
        self.packet = shadow.review_packet(self.record)
        self.assessment = {'binding': self.packet['binding'], 'implementation_evidence': 'missing',
                           'coverage_reason': 'The required check lacks a receipt.', 'observations': {
            'finding/F1': {'route': 'requirement', 'clause': 'Recover a failed item.', 'reason': 'Explicit promise',
                           'scenario': 'Recovery following failure', 'expected': 'item restored',
                           'observed': 'worker dropped item', 'witness': 'worker reproduction'},
            'verification/1': {'route': 'verify', 'reason': 'Required check still open'}}}

    def compare(self):
        return shadow.compare(self.packet, self.assessment, self.batch, self.record)

    def test_compare_does_not_spend_a_cycle_or_modify_state(self):
        original = self.owner_file.read_bytes()
        batch_copy = copy.deepcopy(self.batch)
        self.assertEqual('round', shadow.read_round(self.owner_file, None)[2]['id'])
        first = self.compare()
        self.assertEqual('repair', first['proposed_action'])
        self.assertEqual(['verification/1'], first['routes']['verify'])
        self.assertEqual([], first['allocated_cycles'])
        self.assertEqual(first, self.compare())
        self.assertEqual(batch_copy, self.batch)
        self.assertEqual(original, self.owner_file.read_bytes())
        self.batch['review_history']['cycles'].append({'origin': 'round', 'id': 3})
        self.assertEqual([3], self.compare()['allocated_cycles'])

    def test_coverage_and_stages(self):
        self.assessment['observations']['finding/F1'] = {'route': 'follow_up', 'reason': 'outside scope'}
        self.assertEqual('verify', self.compare()['proposed_action'])
        self.assessment['observations']['verification/1'] = {
            'route': 'deployment', 'clause': 'Verify after deployment.', 'reason': 'later'}
        self.assertEqual('verify', self.compare()['proposed_action'])
        self.assessment['implementation_evidence'] = 'sufficient'
        self.assertEqual('end_repairs', self.compare()['proposed_action'])
        self.assessment['observations']['finding/F1'] = {
            'route': 'handoff', 'reason': 'missing PR record', 'clause': 'Record the PR checks.'}
        self.assertEqual('prepare_handoff', self.compare()['proposed_action'])

    def test_scope_and_regression(self):
        rows = self.assessment['observations']
        rows['verification/1'] = {'route': 'scope', 'reason': 'undefined support', 'question': 'Which input is supported?'}
        rows['finding/F1']['depends_on'] = 'verification/1'
        self.assertEqual('owner_decision', self.compare()['proposed_action'])
        rows['finding/F1'].update(route='regression', baseline='wrong', base_evidence='passed there')
        with self.assertRaisesRegex(ValueError, 'pinned baseline'):
            self.compare()
        rows['finding/F1'].update(baseline='base', depends_on=None)
        self.assertEqual('repair', self.compare()['proposed_action'])

    def test_reject_stale_incomplete_or_ungrounded_comparisons(self):
        for mutation in ('binding', 'remove', 'clause', 'witness', 'dependency'):
            with self.subTest(mutation=mutation):
                changed = copy.deepcopy(self.assessment)
                rows = changed['observations']
                if mutation == 'binding':
                    changed['binding'] = 'old'
                elif mutation == 'remove':
                    del rows['verification/1']
                elif mutation == 'dependency':
                    rows['finding/F1']['depends_on'] = 'absent'
                else:
                    rows['finding/F1'][mutation] = '' if mutation == 'witness' else 'invented obligation'
                with self.assertRaises(ValueError):
                    shadow.compare(self.packet, changed, self.batch, self.record)
        with self.assertRaisesRegex(ValueError, 'Duplicate'):
            json.loads('{"key":1,"key":2}', object_pairs_hook=shadow.unique_fields)

    def test_changed_evidence_changes_binding(self):
        augmented = shadow.review_packet(self.record, contract=b'criteria', sources={'sample.md': {'text': 'one'}})
        self.assertNotEqual(self.packet['binding'], augmented['binding'])
        projected = {**self.record, 'projected': {**self.record['raw'], 'assessment': 'passed'}}
        self.assertNotEqual(self.packet['binding'], shadow.review_packet(projected)['binding'])
        with self.assertRaisesRegex(ValueError, 'candidate'):
            shadow.review_packet({**self.record, 'candidate': {**self.record['candidate'], 'tree': 'different'}})
        # Internally consistent text and SHA alone cannot replace the original approval.
        data = json.loads(self.context_file.read_bytes())
        data.update(document='changed', sha256=shadow.digest(b'changed'))
        self.context_file.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, 'approved plan'):
            shadow.review_packet(self.record)
        Path(self.record['artifact']).write_text('{}')
        with self.assertRaisesRegex(ValueError, 'artifact'):
            shadow.review_packet(self.record)
