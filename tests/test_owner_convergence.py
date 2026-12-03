"""Owner repair convergence across independent reviews and inside a running fixer."""
import json
from pathlib import Path
import sys
from unittest.mock import patch

from engine_fixture import EngineFixture, finding
from pr_review import acceptance, owner_candidate, owner_convergence, owner_experiments, owner_git, owner_providers, owner_recovery
from pr_review.common import ApiError, read_json


class RequirementHistoryTest(EngineFixture):
    def test_boundary_check_requires_two_successive_repaired_examples_of_the_same_requirement(self):
        def review(tree, key='R1', relation='another_example'):
            row = dict(id=key, relationship=relation, sources=[dict(blocker='F1')])
            return dict(tree=tree, checked_repair=dict(tree=tree), requirements=[row])
        def strategy(*rounds):
            entries = {'R1': dict(expected='Read existing records', repairs=[{}, {}])}
            return owner_convergence.strategy(entries, rounds, {'F1': 'blocker'})['R1']
        self.assertTrue(strategy(review('a'), review('b'))['check_nearby_case'])
        for previous in (review('b'), review('a', 'R2'), review('a', relation='continued'),
                         dict(review('a'), checked_repair={})):
            self.assertNotIn('check_nearby_case', strategy(previous, review('b')))

    def test_renaming_a_discriminator_does_not_make_it_a_boundary_check(self):
        strategy = {'R1': {'coverage': ['a'], 'check_nearby_case': True}}
        probe = dict(name='reported', covers=['a'], argv=['test'], stdin='')
        row = dict(requirement='R1', common_cause='shared', different_approach='general rule',
                   discriminator='reported', boundary_check='nearby')
        value = dict(strategy_change=[row], probes=[probe, dict(probe, name='nearby')])
        with self.assertRaisesRegex(ApiError, 'distinct probe'):
            owner_recovery.strategy_controls(value, strategy, {})

    def test_opposite_failures_under_different_ids_prompt_a_comparison(self):
        older = dict(status='resolved', sources=[dict(reference='export-order')])
        new = dict(status='open', sources=[dict(reference='export-order')])
        self.assertTrue(owner_convergence.compare_repairs({'R1-F1': older, 'R2-F3': new}))
        self.assertFalse(owner_convergence.compare_repairs({'R2-F3': new}))
        self.assertFalse(owner_convergence.compare_repairs({'R1-F1': older, 'R2-F3': dict(new, sources=[])}))

    def test_revision_citation_is_bound_to_its_reviewed_regression(self):
        batch = self.batch
        batch['auto_commit'] = True
        self.single_reviewer()
        feedback, regression = finding('F3', blocking=True), finding('F7', blocking=True)
        self.verdict('changes_requested', findings=[feedback, regression])
        raw = read_json(self.result_file)
        base = batch['baseline']
        row = dict(kind='regression', blocker='F7', reference=base, source='The existing reader preserves ordering.',
                   scenario='Read saved records', impact='The caller loses ordering.', reproducer='Compare both readers.')
        raw['repair_basis'] = [row, dict(row, kind='feedback', blocker='F3', reference=self.keys[0],
                                        source=self.data['feedback'][0]['comments'][0]['body'])]
        self.result_file.write_text(json.dumps(raw))
        _, review = acceptance.review_owner(self.session, self.state, batch, self.keys, self.data)
        review['case_tree'] = batch['checkpoint']['tree']
        entry = review['requirement_history']['R1-F7']
        entry['original']['expected'] = 'The reader preserves the order of earlier records.'
        covers = owner_recovery.blocker_id(acceptance.finding_text(regression))
        other = owner_recovery.blocker_id(acceptance.finding_text(feedback))
        required = owner_recovery.obligations(review)
        citations = owner_recovery.regression_citations(batch, batch, review)
        self.assertEqual({covers: dict(reference=base, quotes=[row['source'], entry['expected'], entry['original']['expected']])},
                         citations)
        self.assertTrue(owner_recovery.first_combined_regression(dict(batch, repairs=0), review))
        for changes in (dict(repairs=1), dict(repairs=0, verify_only=True)):
            self.assertFalse(owner_recovery.first_combined_regression(dict(batch, **changes), review))
        for basis in ([raw['repair_basis'][1]], [dict(row, reference='unverified')]):
            self.assertFalse(owner_recovery.first_combined_regression(dict(batch, repairs=0), dict(review, repair_basis=basis)))
        # A saved final review predating finding_coverage reconstructs the same bindings.
        del review['finding_coverage']
        self.assertEqual(citations, owner_recovery.regression_citations(batch, batch, review))
        self.assertFalse(owner_recovery.regression_citations(batch, batch, dict(review, case_tree='unrelated')))
        probe = dict(name='Original reader', reference=base, quote=entry['original']['expected'], covers=[covers],
                     argv=['true'], stdin='', predicts_pass=True)
        def validate(**update):
            proposal = dict(action='experiment', hypothesis='Reader changed.', focus='Check saved order.',
                            patch='', probes=[dict(probe, **update)])
            return owner_recovery.validate(proposal, self.data, required, regressions=citations)
        self.assertTrue(validate())
        for update in (dict(reference='f' * 40), dict(covers=[]), dict(covers=[covers, other]), dict(covers=[other]),
                       dict(quote='Untested assumption.')):
            with self.subTest(update=update), self.assertRaisesRegex(ApiError, 'Probe 1 .*original citation'):
                validate(**update)
        entry['original']['sources'] = [dict(row, reference='another revision')]
        self.assertNotIn(entry['original']['expected'], owner_recovery.regression_citations(batch, batch, review)[covers]['quotes'])
        entry['status'] = 'resolved'
        self.assertEqual([row['source']], owner_recovery.regression_citations(batch, batch, review)[covers]['quotes'])

    def test_followup_links_variants_and_allows_late_regressions(self):
        self.batch['auto_commit'] = True
        self.single_reviewer()

        def assess(blockers, requirements, dispositions):
            self.verdict('changes_requested' if blockers else 'passed', findings=blockers)
            raw = read_json(self.result_file)
            raw.update(requirements=requirements, previous_dispositions=dispositions)
            self.result_file.write_text(json.dumps(raw))
            result, review = acceptance.review_owner(self.session, self.state, self.batch, self.keys, self.data)
            self.assertEqual('completed', result.status)
            return review

        def repair(content):
            before = self.batch['checkpoint']
            (self.worktree / 'source.txt').write_text(content)
            after = owner_git.checkpoint(self.session, self.state, 'fix after')
            self.batch.update(checkpoint=after)
            self.batch['attempts'].append(dict(role='fix', status='complete', before=before, after=after,
                result=dict(complete=True, checks=['ran fixture'], blocking=[], summary=content)))

        def group(ids, previous=None, relation='new', expected='Reads existing records'):
            return dict(blockers=ids, expected=expected, prior_id=previous, relationship=relation)

        def disposition(key, status):
            return dict(finding_id=key, status=status, evidence='Exercised the caller', reason='Observed output')

        def defect(number):
            return finding('F' + str(number), blocking=True, source='new')

        first = assess([defect(1)], [group(['F1'])], [])
        key, = first['requirement_history']
        repair('First approach')
        second = assess([defect(8), defect(9)], [group(['F8', 'F9'], key, 'another_example')], [disposition(key, 'open')])
        self.assertNotIn('strategy_change', second)
        # Re-evaluating the very same candidate cannot consume another attempted repair.
        again = assess([defect(8)], [group(['F8'], key, 'continued')], [disposition(key, 'open')])
        self.assertEqual(1, len(again['requirement_history'][key]['repairs']))
        repair('Second approach')
        both = assess([defect(2), defect(3)], [group(['F2'], key, 'continued'), group(['F3'], None, 'regression', 'Writes new records atomically')],
                      [disposition(key, 'open')])
        self.assertEqual([key], list(both['strategy_change']))
        self.assertEqual(['First approach', 'Second approach'], [r['approach'] for r in both['strategy_change'][key]['previous_repairs']])
        late, = set(both['requirement_history']) - {key}
        self.assertEqual([], both['requirement_history'][late]['repairs'])
        repair('Preserve old records and fix the newly introduced failure')
        brief = self.adapter().reviewer_context()
        self.assertIn('Second approach', brief['repair_comparison']['diff'])
        self.assertEqual({key, late}, set(brief['requirement_history']))
        final = assess([], [], [disposition(k, 'resolved') for k in (key, late)])
        self.assertEqual('passed', final['assessment'])
        self.assertNotIn('strategy_change', final)

    def test_repair_that_returns_to_an_old_tree_counts_but_duplicate_review_does_not(self):
        batch = dict(attempts=[], checkpoint=dict(tree='first'))
        key = 'R1-F1'
        def review(tree, previous):
            batch['checkpoint'] = dict(tree=tree)
            value = dict(assessment='changes_requested', case_results=[], findings=[finding('F1', blocking=True)],
                         repair_basis=[dict(blocker='F1')], requirements=[dict(blockers=['F1'], prior_id=previous,
                             relationship='continued' if previous else 'new', expected='Works for both inputs')],
                         previous_dispositions=([dict(finding_id=key, status='open', evidence='Confirmed failure')]
                                                if previous else []))
            acceptance.record_final_round(batch, value)
        review('first', None)
        for before, after in [('first', 'second'), ('second', 'first')]:
            batch['attempts'].append(dict(role='fix', status='complete', before=dict(tree=before), after=dict(tree=after),
                 result=dict(summary='Changed reader', complete=True, blocking=[], checks=['ran both readers'])))
            review(after, key)
        review('first', key)
        history = owner_convergence.history(batch['final_review_rounds'])
        self.assertEqual(['second', 'first'], [r['tree'] for r in history[key]['repairs']])
        self.assertEqual(3, len(batch['final_review_rounds']))

    def test_upgrade_keeps_the_open_legacy_blocker_on_the_same_tree(self):
        tree = self.batch['checkpoint']['tree']
        self.batch.update(auto_commit=True, final_review_rounds=[dict(round=1, tree=tree, assessment='changes_requested',
                              findings=[finding('F1', blocking=True)], escalations=[])])
        history = self.adapter().reviewer_context()['requirement_history']
        self.assertEqual('open', history['R1-F1']['status'])
        self.assertEqual([], history['R1-F1']['repairs'])
        self.verdict('passed')
        result, reviewed = acceptance.review_owner(self.session, self.state, self.batch, self.keys, self.data)
        self.assertEqual('completed', result.status)
        self.assertEqual('resolved', reviewed['requirement_history']['R1-F1']['status'])
        self.assertEqual(2, len(self.batch['final_review_rounds']))
        # Reopening the cached result keeps its frozen input. An explicit new
        # investigation on this tree sees the conclusion reached by that result.
        self.assertEqual('open', self.adapter().reviewer_context()['requirement_history']['R1-F1']['status'])
        self.batch['review_reruns'] = {'synthesis': 'new investigation'}
        self.assertEqual('resolved', self.adapter().synthesis_context()['requirement_history']['R1-F1']['status'])
        self.assertEqual('open', self.adapter().reviewer_context()['requirement_history']['R1-F1']['status'])

    def test_incomplete_measurement_preserves_open_requirement(self):
        prior = {'R1': dict(status='open', blocking=True, observations=[], repairs=[])}
        value = dict(assessment='incomplete', findings=[], requirements=[], previous_dispositions=[
            dict(status='unverified', finding_id='R1', reason='Fixture missing', evidence='File not found')])
        owner_convergence.validate(value, prior)
        for override in (dict(assessment='passed'), dict(previous_dispositions=[]),
                         dict(previous_dispositions=value['previous_dispositions'] * 2)):
            with self.assertRaises(ApiError):
                owner_convergence.validate(dict(value, **override), prior)


# The CLI double asks the real controller to check a failing working tree, fixes an
# untracked file, reruns the same helper and only then finishes the provider call.
FIXER = """
import json, os, subprocess, sys
from pathlib import Path
directory = Path(os.environ['TMPDIR'])
helper = directory / 'candidate-check/check.py'
assert str(helper) in sys.stdin.read()
for content, expected in [('wrong', 1), ('correct', 0), ('correct', 0)]:
    Path('untracked-output').write_text(content)
    result = subprocess.run([sys.executable, '-I', str(helper)], capture_output=True, text=True, timeout=40)
    assert result.returncode == expected, (result.stderr, result.stdout)
    reply = json.loads(result.stdout)
    primary = next(v for v in reply['checks'].values() if v['name'] == 'reader')
    assert primary['stdout'].strip() == content, primary
value = dict(complete=True, summary='Fixed reader', outcomes={'thread:T1': dict(status='fixed', evidence='Read output')},
             verification_cases=[], case_results=[], checks=['ran candidate check'], blocking=[])
if sys.argv[1] == 'codex':
    (directory.parent / 'result.json').write_text(json.dumps(value))
    print(json.dumps(dict(type='turn.completed')))
else:
    print(json.dumps(dict(type='result', subtype='success', structured_output=value)))
"""


class CandidateCheckTest(EngineFixture):
    def check_fixer(self, provider):
        batch, state, session = self.batch, self.state, self.session
        probes = {}
        for name, script in [('reader', "from pathlib import Path\nv=Path('untracked-output').read_text()\nprint(v)\nexit(v!='correct')"),
                             ('empty input', 'print("empty accepted")'), ('existing record', 'print("preserved")'),
                             ('fourth retained case', 'print("also preserved")')]:
            probe = dict(name=name, reference='thread:T1', quote='Please fix this', covers=[], stdin=script,
                         argv=['pr-review-check', 'unit', 'python3', '-'])
            probes[owner_recovery.controls_key(probe)] = probe
        controls = list(probes)
        turn = dict(id='trial', status='completed', before={k: 'fail' if k == controls[0] else 'pass' for k in controls})
        ep = owner_recovery.new_episode()
        ep.update(phase='gate', proposal='trial', turns=[turn], controls=probes, required_pass=controls)
        batch.update(auto_commit=True, supervision=ep, environment_profile=dict(version=1, projects=dict(unit=dict(directory='.'))))
        batch['settings']['fix'] = dict(provider=provider, model='fixture', effort='high')
        data = dict(feedback=[{'key': 'thread:T1'}], scope='combined patch', supervision_probes=list(probes.values()))
        def argv(choice, runtime, role, directory, schema):
            return [sys.executable, '-c', FIXER, choice['provider']]
        with patch.object(owner_providers, 'argv', side_effect=argv), patch.object(
                owner_experiments, 'replay', wraps=owner_experiments.replay) as replay:
            owner_providers._invoke(session, state, batch, 'fix', data)
            self.assertEqual(6, replay.call_count)
            self.assertNotIn('observations', ep)
            self.assertTrue(owner_recovery.gate(session, state, batch, batch))
            self.assertEqual(7, replay.call_count, 'only the fourth registered control needs a fresh result')
            # Simulate the formatter changing source after a preview. Every control is tree-bound.
            (self.worktree / 'source.txt').write_text('formatted')
            batch['checkpoint'] = owner_git.checkpoint(session, state, 'post-format')
            ep['phase'] = 'gate'
            self.assertTrue(owner_recovery.gate(session, state, batch, batch))
            self.assertEqual(11, replay.call_count)
        self.assertEqual('reviewing', ep['phase'])

    def test_profile_failure_returns_inconclusive_and_invalidates_the_receipt(self):
        batch = self.batch
        probe = dict(name='project check', argv=['pr-review-check', 'unit', 'python3', '-c', 'print("ok")'],
                     stdin='', quote='Please fix this', reference='thread:T1')
        identity = owner_recovery.controls_key(probe)
        ep = owner_recovery.new_episode()
        ep.update(required_pass=[identity], controls={identity: probe})
        batch.update(supervision=ep, environment_profile=dict(version=1, projects=dict(unit=dict(directory='.'))))
        service = owner_candidate.CandidateCheck(self.session, self.state, batch, batch, self.root)
        tree = batch['checkpoint']['tree']
        self.assertEqual('pass', service.check(tree, 60)['status'])
        batch['environment_profile']['projects']['unit']['directory'] = 'missing'
        result = service.check(tree, 60)
        self.assertEqual('inconclusive', result['status'])
        self.assertEqual('unit', result['checks'][identity]['unavailable_project'])
        self.assertEqual(2, len(ep['receipts']))
        self.assertNotIn('observations', ep)

    def test_fixer_starts_with_current_reproducer_and_guard(self):
        ep = dict(proposal='new', required_pass=['old', 'unrelated', 'guard', 'new', 'sibling'],
                  controls={k: dict(reference='other' if k == 'unrelated' else 'selected')
                            for k in ('old', 'unrelated', 'guard', 'new', 'sibling')},
                  turns=[dict(id='new', before=dict(old='pass', unrelated='pass', guard='pass', new='fail', sibling='fail'),
                              proposed_controls=['new', 'guard', 'sibling'])])
        self.assertEqual(['new', 'guard', 'sibling'], owner_candidate.selection(ep))

    def test_codex_fixer_checks_before_return(self):
        self.check_fixer('codex')

    def test_claude_fixer_checks_before_return(self):
        self.check_fixer('claude')
