"""Read-only selection and presentation of issue acceptance evidence."""
import copy
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'lib'))
from pr_review import issue_evidence, owner_state, review_history, specification
from pr_review.common import atomic_json, digest
from engine_fixture import finding
from test_review_history import disposition, verdict


class EvidenceTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        env = patch.dict(os.environ, XDG_STATE_HOME=temp.name)
        env.start()
        self.addCleanup(env.stop)
        self.root = owner_state.root() / 'owner'
        self.root.mkdir(parents=True)
        self.plan = dict(revision=2, body='Approved', digest=digest('Approved'))
        identity = dict(repository='github.com/org/repo', git_common_dir='/checkout/.git', pr=7)
        self.state = dict(identity, id='workflow', issue_item='item', owner=str(self.root), plan=self.plan,
                          approval=dict(revision=2, digest=self.plan['digest']))
        item = dict(kind='issue_plan', key='item', fingerprint='saved',
                    source=dict(workflow='workflow', plan=copy.deepcopy(self.plan)))
        self.batch = dict(id='original', execution_kind='issue_harness', items=['item'], attempts=[],
                          fingerprints=dict(item='saved'), baseline='base')
        review_history.initialize(self.batch, dict(max_repair_cycles=5))
        self.owner = dict(identity, kind='owner', format_version=1, issue_workflow='workflow',
                          feedback=[item], batches=[self.batch])
        self.first = self.review('a', [('F1', None), ('F2', None)], [])

    def review(self, tree, links, decisions, gaps=()):
        key, frozen = review_history.snapshot(self.batch, tree)
        value = verdict([finding(local, blocking=True) for local, _ in links],
                        lineage=[dict(local_id=local, prior_id=prior) for local, prior in links],
                        dispositions=decisions, assessment='incomplete' if gaps else 'changes_requested')
        if gaps:
            value['verification_blockers'] = gaps
        file = self.root / (tree + '.json')
        atomic_json(file, value)
        candidate = dict(tree=tree, sha='sha-' + tree, baseline='base')
        record = review_history.ingest(self.batch, value, frozen, candidate, file, key)
        self.batch.update(checkpoint=dict(tree=tree), harness_candidate_tree=tree, review_round=record['id'])
        self.batch['attempts'].append(dict(kind='review_engine', candidate=candidate, result=str(file),
                                           status='complete'))
        self.state['review_binding'] = issue_evidence.binding(self.batch, self.plan)
        return record

    def inspect(self):
        file = self.root / 'session.json'
        atomic_json(file, self.owner)
        before = file.read_bytes()
        result = issue_evidence.inspect(self.state, self.plan)
        self.assertEqual(before, file.read_bytes())
        return result

    def test_findings_use_stable_ids_and_preserve_original_observations_and_adjudication(self):
        review_history.allocate(self.batch, self.first, ['repair'])
        second = self.review('b', [('F3', 'R1'), ('F4', None)],
                             [disposition(), disposition('R2', 'resolved')])
        view = self.inspect()
        self.assertEqual('current', view['status'], view)
        self.assertEqual([('R1', 'persistent'), ('R3', 'new'), ('R2', 'resolved')],
                         [(f['id'], f['status']) for f in view['findings']])
        self.assertEqual(['R1', 'R2'], view['cycles'][0]['blockers'])
        self.assertEqual('complete', view['cycles'][0]['status'])
        self.assertEqual(5, view['max_repair_cycles'])
        events = view['findings'][0]['events']
        self.assertEqual(['observation', 'observation', 'disposition'], [e['kind'] for e in events])
        self.assertEqual(['F1', 'F3'], [e['id'] for e in events[:2]])
        self.assertEqual('Inspected current source', events[-1]['reason'])
        review_history.allocate(self.batch, second, ['repair'])
        third = self.review('c', [('F5', 'R2')],
                            [disposition('R1', 'resolved'), disposition('R2'), disposition('R3', 'resolved')])
        self.adjudicate(third, R2='unresolved')
        view = self.inspect()
        first = view['findings'][0]
        self.assertEqual(('R2', 'reopened', True), (first['id'], first['status'], first['disputed']))
        self.assertEqual('unresolved', first['events'][-1]['result'])
        self.assertNotIn('Private input', str(view))

    def adjudicate(self, record, **outcomes):
        request = dict(candidate=record['candidate'], round=record['id'], raw_artifact=record['artifact_hash'],
                       model_input='Private input')
        decisions = []
        key = digest(request)
        record['adjudications'] = {key: dict(applied=True, request=request, response=dict(decisions=decisions))}
        for finding_id, result in outcomes.items():
            decision = dict(finding_id=finding_id, decision=result, evidence='See logs', reason='Conflicting checks')
            decisions.append(decision)
            entry = self.batch['review_history']['findings'][finding_id]
            entry['dispositions'].append(dict(decision, adjudication=key))

    def test_only_unsettled_findings_remain_disputed(self):
        self.first['disputes'] = ['R1', 'R2']
        self.adjudicate(self.first, R1='uphold', R2='unresolved')
        view = self.inspect()
        self.assertEqual('incomplete', view['status'])
        self.assertEqual([('R2', True), ('R1', False)], [(f['id'], f['disputed']) for f in view['findings']])
        self.batch['review_history']['findings']['R1']['dispositions'][0]['decision'] = 'reject'
        self.assertEqual('stale', self.inspect()['status'])

    def test_missing_ledger_entry_cannot_hide_a_finding(self):
        del self.batch['review_history']['findings']['R1']
        view = self.inspect()
        self.assertEqual('incomplete', view['status'])
        self.assertNotIn('findings', view)

    def test_missing_owner_is_incomplete(self):
        view = issue_evidence.inspect(self.state, self.plan)
        self.assertEqual('incomplete', view['status'])
        self.assertNotIn('findings', view)

    def test_incomplete_review_explains_verification_and_consumed_repairs(self):
        review_history.allocate(self.batch, self.first, ['repair'])
        gap = dict(category='environment', command='check', reason='Offline', manual_command='make check')
        self.review('b', [('F4', 'R1')], [disposition(), disposition('R2', 'resolved')], [gap])
        view = self.inspect()
        self.assertEqual('incomplete', view['status'])
        self.assertEqual([dict(gap, round=2)], view['verification_gaps'])
        self.assertEqual('allocated', view['cycles'][0]['status'])
        self.assertEqual('persistent', view['findings'][0]['status'])

    def test_mismatches_never_show_findings(self):
        for target, key, wrong in [
                (self.owner, 'issue_workflow', 'different'), (self.owner, 'pr', 9),
                (self.state['approval'], 'revision', 3), (self.state['review_binding'], 'batch', 'unknown'),
                (self.owner['feedback'][0]['source']['plan'], 'digest', 'different'),
                (self.batch, 'discussion_stale', True), (self.batch, 'review_round', 'other'),
                (self.batch, 'baseline', 'different'), (self.batch['checkpoint'], 'tree', 'new'),
                (self.first['candidate'], 'sha', 'other'), (self.first, 'artifact_hash', 'modified')]:
            with self.subTest(key=key), patch.dict(target, {key: wrong}):
                view = self.inspect()
                self.assertEqual('stale', view['status'], view)
                self.assertNotIn('findings', view)

    def test_legacy_requires_unique_batch_and_failed_rerun_cannot_expose_an_old_result(self):
        self.owner['batches'].append(dict(self.batch, id='another'))
        self.assertEqual('original', self.inspect()['batch'])
        self.state.pop('review_binding')
        self.owner['feedback'][0]['source']['plan'].pop('digest')
        self.assertEqual('incomplete', self.inspect()['status'])
        self.owner['batches'].pop()
        self.assertEqual('original', self.inspect()['batch'])
        self.batch['attempts'][-1]['status'] = 'failed'
        self.assertNotIn('findings', self.inspect())
        self.batch['attempts'][-1]['status'] = 'complete'
        Path(self.first['artifact']).unlink()
        self.assertEqual('incomplete', self.inspect()['status'])
