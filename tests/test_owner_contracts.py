"""Contract coverage must never substitute for independent verification."""
import copy
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import test_issue_steps
from test_owner import REAL_INVOKE
from pr_review import owner_contracts as contracts, owner_providers, owner_completion, owner_git, owner_publication
from pr_review.common import ApiError


def case(identity='explicit', intent='preserve'):
    return {'id': identity, 'scenario': 'Explicit choice competes with a default',
            'expected': 'Explicit choice wins', 'basis': 'Approved precedence requirement', 'intent': intent}


def result(required, status='tested', complete=True):
    return {'complete': complete, 'blocking': [] if complete else ['Evidence unavailable'],
            'case_results': [{'id': c['id'], 'status': status, 'evidence': 'Focused test command passed'} for c in required]}


class ContractTest(unittest.TestCase):
    def test_recovery_requires_a_compatible_behavior_for_each_retained_case(self):
        retained = {'resume': case('resume')}
        for checked in ({}, {'unknown': {}}, {'resume': {'effect': 'preserved', 'behavior': ''}}):
            with self.subTest(checked=checked), self.assertRaises(ApiError):
                contracts.check_recovery_compatibility({'case_compatibility': checked}, retained)
        with self.assertRaises(ApiError) as error:
            contracts.check_recovery_compatibility({'case_compatibility': {
                'resume': {'effect': 'conflicts', 'behavior': 'Show a neutral notice'}}}, retained)
        self.assertTrue(error.exception.details['contract_conflict'])
        self.assertIn('Show a neutral notice', str(error.exception))

    def test_cases_distinguish_preserved_and_intentional_changes(self):
        self.assertEqual(2, len(contracts.cases([case(),case('new','change')])))
        for invalid in ([case(),case()], [{**case(),'basis':''}], [case(str(i)) for i in range(9)]):
            with self.assertRaises(ApiError): contracts.cases(invalid)

    def test_missing_duplicate_and_unknown_evidence_cannot_pass(self):
        cases = [case()]
        for rows in (None, [], [result(cases)['case_results'][0]]*2,
                     [{'id':'other','status':'tested','evidence':'pass'}], [{'id':None}]):
            with self.subTest(rows=rows), self.assertRaises(ApiError):
                contracts.bind({'complete': True,'blocking': [],'case_results':rows}, cases, 'tree')

    def test_failed_and_unavailable_evidence_are_not_success(self):
        for status in ('failed','unavailable'):
            with self.assertRaises(ApiError): contracts.bind(result([case()],status), [case()], 'tree')
            value = contracts.bind(result([case()],status,False), [case()], 'tree')
            self.assertFalse(contracts.verified(value,[case()],'tree'))
        mixed = contracts.bind({**result([case()],'unavailable',False),
                                'assessment':'changes_requested'},[case()],'tree')
        self.assertFalse(contracts.verified(mixed, [case()], 'tree'))

    def test_confirmed_defects_survive_unavailable_coverage(self):
        required = [case(), case('pending')]
        report = result(required, complete=False)
        report.update(assessment='changes_requested', blocking=['Wrong provider selected'])
        report['case_results'][0]['status'] = 'failed'
        report['case_results'][1]['status'] = 'unavailable'
        bound = contracts.bind(report, required, 'tree')
        self.assertEqual(['Wrong provider selected'], bound['blocking'])
        self.assertTrue(contracts.matches(bound, required, 'tree'))
        self.assertFalse(contracts.verified(bound, required, 'tree'))

    def test_identity_binds_case_expectations_and_source(self):
        value = contracts.bind(result([case()]),[case()],'tree')
        self.assertTrue(contracts.matches(value,[case()],'tree'))
        self.assertFalse(contracts.matches(value,[{**case(),'expected':'default wins'}],'tree'))
        self.assertFalse(contracts.matches(value,[case()],'changed-tree'))
        self.assertFalse(contracts.matches(value,[],'tree'))

    def test_only_failed_case_with_applicable_original_authority_can_be_revised(self):
        from pr_review import owner_fixes
        original = case('t/default')
        data = dict(verification_cases=[original], completed_tasks=[dict(id='t', items=['a'])],
                    feedback=[dict(key='a', comments=[dict(body='Keep existing defaults.')]),
                              dict(key='b', comments=[dict(body='Add logging.')])])
        citation = dict(reference='a', quote='Keep existing defaults.')
        correction = dict(id=original['id'], expected='Keep the existing default', rationale='The PR retains it',
                          citations=[citation])
        report = dict(result([original], 'failed', False), case_corrections=[correction], outcomes=[])
        for edits in ([dict(reference='b', quote='Add logging.')], [dict(reference='a', quote='invented')],
                      [dict(reference='t/default', quote=original['basis'])], []):
            with self.subTest(citations=edits), self.assertRaises(ApiError):
                contracts.corrections(dict(report, case_corrections=[dict(correction, citations=edits)]), data)
        with self.assertRaises(ApiError):
            contracts.corrections(dict(report, case_corrections=[correction, correction]), data)
        with self.assertRaises(ApiError):
            contracts.corrections(dict(report, case_results=result([original])['case_results']), data)
        batch = dict(checkpoint={'tree': 'tree'})
        self.assertFalse(owner_fixes.reconcile_cases(batch, batch, dict(report, outcomes=[dict(status='clarify')]), data))
        self.assertNotIn('case_reconciliations', batch)
        self.assertTrue(owner_fixes.reconcile_cases(batch, batch, report, data))
        data['verification_cases'] = [batch['case_reconciliations'][0]['after']]
        report['case_corrections'] = [dict(correction, expected=original['expected'])]
        self.assertFalse(owner_fixes.reconcile_cases(batch, batch, report, data))
        self.assertIn('t/default', batch['recovery_stop'])
        self.assertEqual(len(batch['case_reconciliations']), 1)

    def test_fixer_can_add_but_cannot_rewrite_cases(self):
        task = {'verification_cases':[case()]}
        added = case('other','change')
        report = {**result([case(),added]),'verification_cases':[added]}
        contracts.implementation(task,report,'tree')
        self.assertEqual(2,len(task['verification_cases']))
        with self.assertRaises(ApiError):
            contracts.implementation(task,{**report,'verification_cases':[{**case(),'expected':'changed'}]},'tree')

    def test_task_recovery_preserves_cases_and_requires_evidence_for_plan_additions(self):
        original, added = case(), case('new', 'change')
        task = {'verification_cases': [original]}
        plan = {'tasks': [{'verification_cases': [{**original, 'scenario': 'Reworded'}, added]}]}
        task['verification_cases'] = contracts.recovery_cases(task, plan)
        self.assertEqual([original, added], task['verification_cases'])
        with self.assertRaises(ApiError):
            contracts.implementation(task, result([original]), 'tree')
        report = contracts.implementation(task, result([original, added]), 'tree')
        self.assertTrue(contracts.matches(report, task['verification_cases'], 'tree'))

    def test_legacy_proofs_remain_readable_without_fabricated_evidence(self):
        report = {'complete':True,'blocking':[]}
        self.assertTrue(contracts.matches(report,[],'tree'))
        self.assertNotIn('case_contract',contracts.bind(report,[],'tree'))
        self.assertFalse(contracts.matches(report,[case()],'tree'))

    def test_combined_case_ids_disambiguate_tasks(self):
        tasks = [{'id':t,'status':'complete','verification_cases':[case()]} for t in ['p1-a','p1-b']]
        self.assertEqual(['p1-a/explicit','p1-b/explicit'],[c['id'] for c in contracts.combined(tasks)])

    def test_progress_plan_inherits_combined_cases_without_redeclaring_them(self):
        from pr_review import owner_fixes
        retained = [case('first/explicit'), case('second/explicit')]
        recovery = dict(verification_cases=retained, progress_review={'stopping_reason': 'Repair limit'})
        schema = owner_providers.output_schema('plan', ['a'], recovery=recovery)['properties']
        task_schema = schema['tasks']['items']
        self.assertNotIn('verification_cases', task_schema['properties'])
        self.assertNotIn('verification_cases', task_schema['required'])
        self.assertFalse(task_schema['additionalProperties'])
        self.assertEqual(['first/explicit', 'second/explicit'], schema['case_compatibility']['required'])
        ordinary = owner_providers.output_schema('plan', ['a'], recovery=dict(verification_cases=retained))
        self.assertIn('additional_verification_cases', ordinary['properties']['tasks']['items']['required'])
        self.assertNotIn('verification_cases', ordinary['properties']['tasks']['items']['properties'])
        for mode in (recovery, dict(verification_cases=retained, combined=True)):
            fields = owner_providers.output_schema('plan', ['a'], recovery=mode)['properties']['tasks']['items']['properties']
            self.assertNotIn('additional_verification_cases', fields)
            self.assertNotIn('verification_cases', fields)

        task = dict(id='repair', rationale='Replay the failed check', depends_on=[], items=['a'],
                    expected=[dict(item='a', outcome='Explicit choice wins')])
        plan = dict(decision='repair', basis='A new focused replay isolates the cause', tasks=[task],
                    case_compatibility={c['id']: dict(effect='preserved', behavior=c['expected']) for c in retained})
        items = [dict(key='a')]
        self.assertEqual('repair', owner_fixes.validate_plan(plan, items, recovery=recovery)[0]['id'])
        with self.assertRaises(ApiError):
            owner_fixes.validate_plan(dict(plan, case_compatibility={}), items, recovery=recovery)
        with self.assertRaises(ApiError) as err:
            owner_fixes.validate_plan(dict(plan, tasks=[dict(task, verification_cases=[case('extra')])]),
                                      items, recovery=recovery)
        self.assertTrue(err.exception.details['contract_conflict'])

    def test_recovery_additions_are_checked_across_steps_before_dispatch(self):
        from pr_review import owner_fixes
        retained, new = case('existing'), case('extra')
        recovery = dict(verification_cases=[retained])
        items = [dict(key=k) for k in ('a', 'b')]
        steps = [dict(id=k, items=[k], depends_on=[], rationale='Replay the check',
                      expected=[dict(item=k, outcome='fixed')], additional_verification_cases=[new]) for k in ('a', 'b')]
        plan = dict(decision='repair', basis='New check', tasks=steps,
                    case_compatibility={'existing': dict(effect='preserved', behavior=retained['expected'])})
        steps[0]['additional_verification_cases'].append(retained)
        owner_fixes.validate_plan(plan, items, recovery=recovery)
        self.assertEqual([retained, new], contracts.recovery_cases(recovery, plan))
        for conflict in (dict(new, expected='Different'), dict(retained, intent='change')):
            steps[1]['additional_verification_cases'] = [conflict]
            with self.assertRaises(ApiError) as err:
                owner_fixes.validate_plan(plan, items, recovery=recovery)
            self.assertTrue(err.exception.details['contract_conflict'])
        for step in steps:
            step['additional_verification_cases'] = []
        for mode in ({'combined': True}, {'progress_review': {}}):
            owner_fixes.validate_plan(plan, items, recovery={**recovery, **mode})
            steps[1]['additional_verification_cases'] = [new]
            with self.assertRaises(ApiError):
                owner_fixes.validate_plan(plan, items, recovery={**recovery, **mode})
            steps[1]['additional_verification_cases'] = []
        old = copy.deepcopy(plan)
        for step in old['tasks']:
            del step['additional_verification_cases']
            step['verification_cases'] = [retained, new]
        self.assertEqual([retained, new], contracts.recovery_cases(recovery, old))

    def test_provider_schemas_use_same_cases_and_evidence(self):
        for role in ('plan','fix','review'):
            schema = owner_providers.output_schema(role,['issue:key'])
            self.assertFalse(schema['additionalProperties'])
            if role == 'plan':
                self.assertIn('verification_cases',schema['properties']['tasks']['items']['required'])
            else:
                self.assertIn('case_results',schema['required'])
        keys = ['thread:one', 'thread:two']
        for role in ('fix', 'review'):
            outcomes = owner_providers.output_schema(role, keys)['properties']['outcomes']
            self.assertEqual(keys, outcomes['required'])
            self.assertFalse(outcomes['additionalProperties'])
            self.assertEqual(set(keys), set(outcomes['properties']))
        values = {k: dict(status='fixed', evidence=k) for k in reversed(keys)}
        rows = owner_providers.normalize_outcomes({'outcomes': values}, keys)['outcomes']
        self.assertEqual([(row['item'], row['evidence']) for row in rows], [(k, k) for k in keys])
        with self.assertRaises(ApiError):
            owner_providers.normalize_outcomes({'outcomes': {keys[0]: values[keys[0]]}}, keys)


class ContractWorkflowTest(unittest.TestCase):
    def setUp(self):
        self.fixture = test_issue_steps.IssueStepsTest()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        original = self.fixture.model
        def model(session,state,batch,role,context):
            report = original(session,state,batch,role,context)
            if role == 'plan':
                for task in report['tasks']:task['verification_cases']=[case()]
            else:
                required = context.get('verification_cases',[])
                report.update(result(required,complete=report['complete']))
                if role == 'fix': report['verification_cases']=[]
            return report
        p=patch('pr_review.owner_providers.invoke',side_effect=model)
        self.provider=p.start();self.addCleanup(p.stop)

    def test_resume_rechecks_ninth_case_without_repeating_the_completed_repair(self):
        original = self.provider.side_effect
        eight = [case(f'case-{i}') for i in range(8)]
        extra = case('invalid-page-retry')
        repairs = []
        checks = []

        def model(session, state, batch, role, context):
            before = batch['checkpoint']
            report = original(session, state, batch, role, context)
            if role == 'plan':
                report['tasks'][0]['verification_cases'] = eight
            elif role == 'review' and context.get('verification_cases') == eight:
                report['blocking'] = ['Invalid page retry fails']
            elif role == 'fix' and context.get('review_findings'):
                repairs.append(True)
                report.update(result(eight + [extra]), verification_cases=[extra])
                batch['attempts'].append(dict(role='fix', status='complete', before=before,
                                              after=batch['checkpoint'], git_admin_before=batch['git_admin'],
                                              result=copy.deepcopy(report)))
            elif role == 'review':
                checks.append(context['verification_cases'])
            return report

        self.provider.side_effect = model
        implementation = contracts.implementation
        def old_limit(task, report, tree):
            if report.get('verification_cases') == [extra]:
                raise ApiError('invalid_result', 'Supply at most eight focused verification cases per task.')
            return implementation(task, report, tree)

        with patch.object(contracts, 'implementation', side_effect=old_limit), self.assertRaises(ApiError):
            self.fixture.start(auto_commit=True)
        batch = self.fixture.owner.load()['batches'][-1]
        self.assertEqual('repairing', batch['tasks'][0]['status'])
        resumed = self.fixture.start(batch=batch['id'])['batches'][-1]
        self.assertEqual('ready', resumed['status'])
        self.assertEqual([True], repairs)
        self.assertIn(eight + [extra], checks)
        self.assertTrue(contracts.current(resumed))
        self.assertEqual(10, len(resumed['review']['case_results']))

    def test_evidence_flows_to_final_verification_and_changed_cases_block_commit(self):
        view=self.fixture.start()
        batch=view['batches'][-1]
        self.assertTrue(contracts.current(batch))
        self.assertEqual(2,len(batch['review']['case_results']))
        data=self.fixture.owner.load()
        data['batches'][-1]['tasks'][0]['verification_cases'][0]['expected']='A changed requirement'
        self.fixture.owner.save(data)
        prepared=self.fixture.fixture.request('owner-prepare-commit')
        self.assertFalse(prepared['ready'])
        self.assertIn('Verification cases',prepared['reason'])
        self.assertFalse(owner_completion.execution_complete(data['batches'][-1]))
        invalid=data['batches'][-1]
        reply={'batch':invalid['id'],'source':'thread','fingerprint':'same','body':'Fixed'}
        item={'kind':'thread','fingerprint':'same'}
        session=SimpleNamespace(items=lambda state,keys:[item])
        with self.assertRaisesRegex(ApiError,'Verification cases'):
            owner_publication.blockers(session,data,reply,'remote-head')
        self.assertFalse(owner_publication.automatic_proof(session,data,reply))

    def test_paused_step_retains_case_contract_and_resume_verifies_it(self):
        self.fixture.blocked_task='pipeline'
        view=self.fixture.start()
        batch=view['batches'][-1]
        self.assertEqual('paused',batch['status'])
        self.assertEqual([case()],batch['tasks'][1]['verification_cases'])
        before=copy.deepcopy(batch['tasks'][0])
        self.fixture.blocked_task=None
        view=self.fixture.fixture.request('owner-fix',batch=batch['id'])
        self.assertEqual(before['review'],view['batches'][-1]['tasks'][0]['review'])
        self.assertEqual(before['after'],view['batches'][-1]['tasks'][0]['after'])
        self.assertTrue(contracts.current(view['batches'][-1]))

    def test_incomplete_case_coverage_cannot_reach_commit(self):
        original=self.provider.side_effect
        def missing(*args):
            value=original(*args)
            if args[3]=='review':value['case_results']=[]
            return value
        self.provider.side_effect=missing
        with self.assertRaises(ApiError):self.fixture.start(auto_commit=True)
        data=self.fixture.owner.load();batch=data['batches'][-1]
        self.assertEqual(batch['baseline'],self.fixture.fixture.git('rev-parse','HEAD',cwd=data['worktree']))
        self.assertFalse(self.fixture.fixture.posts)

    def test_repair_preserves_cases_and_consumed_budget_on_rejection(self):
        original=self.provider.side_effect
        seen=[]
        def rejection(session,state,batch,role,context):
            value=original(session,state,batch,role,context)
            if role == 'plan' and 'automatic_recovery' in context:
                value.update(decision='repair', basis='Check the failed scenario independently')
            if role=='review':
                value['blocking']=['Concrete regression remains']
                value['case_results'][0]['status']='failed'
            if role=='fix' and 'review_findings' in context:
                seen.append(copy.deepcopy(context))
            return value
        self.provider.side_effect=rejection
        view=self.fixture.start(auto_commit=True)
        batch=view['batches'][-1]
        self.assertEqual('paused',batch['status'])
        self.assertEqual(2,batch['tasks'][0]['repairs'])
        self.assertIn('Repair loop', batch['error'])
        self.assertEqual(2,len(seen))
        self.assertIn('recovery_plan', seen[-1])
        self.assertEqual([case()], seen[-1]['verification_cases'])
        self.assertEqual([case()],seen[0]['verification_cases'])
        self.assertEqual('failed',seen[0]['review_findings']['case_results'][0]['status'])
        self.assertEqual(batch['baseline'],self.fixture.fixture.git('rev-parse','HEAD',cwd=view['worktree']))


    def test_integration_repair_keeps_task_proofs_and_verifies_final_tree(self):
        original=self.provider.side_effect
        repaired=False
        def integration(session,state,batch,role,context):
            nonlocal repaired
            if role=='fix' and context.get('scope'):
                repaired=True
                (Path(state['worktree'])/'config.txt').write_text('Integrated configuration\n')
                batch['checkpoint']=owner_git.checkpoint(session,state,'integration repair')
                return {**result(context['verification_cases']), 'verification_cases':[],
                        'summary':'Repaired interaction','checks':['Focused regression passed'],
                        'outcomes':[{'item':self.fixture.key,'status':'fixed','evidence':'Interaction corrected'}]}
            value=original(session,state,batch,role,context)
            if role=='review' and context.get('scope') and not repaired:
                value['blocking']=['Interaction needs correction']
                value['case_results'][0]['status']='failed'
            return value
        self.provider.side_effect=integration
        view=self.fixture.start(auto_commit=True)
        batch=view['batches'][-1]
        self.assertTrue(repaired)
        self.assertTrue(contracts.current(batch))
        self.assertEqual(3,len(batch['commit_progress']['commits']))
        self.assertEqual(batch['final_tree'],batch['review']['case_tree'])
        self.assertNotEqual(batch['final_tree'],batch['tasks'][0]['review']['case_tree'])
        batch['review']['case_tree']='different tree'
        self.assertFalse(contracts.current(batch))

    def combined_repair_proposing(self, propose):
        """Run an auto-commit batch whose combined repair proposes ``propose(retained cases)``."""
        original=self.provider.side_effect
        repairs=[]
        def integration(session,state,batch,role,context):
            if role=='fix' and context.get('scope'):
                repairs.append(context)
                proposal=propose(context['verification_cases'])
                before=batch['checkpoint']
                (Path(state['worktree'])/'config.txt').write_text('Integrated configuration\n')
                batch['checkpoint']=owner_git.checkpoint(session,state,'integration repair')
                retained=[c for c in context['verification_cases'] if c['id'] not in {p['id'] for p in proposal}]
                report={**result(retained+proposal),'verification_cases':proposal,
                        'summary':'Repaired interaction','checks':['Focused regression passed'],
                        'outcomes':[{'item':self.fixture.key,'status':'fixed','evidence':'Interaction corrected'}]}
                batch['attempts'].append(dict(role='fix',status='complete',before=before,after=batch['checkpoint'],
                                              git_admin_before=batch['git_admin'],result=copy.deepcopy(report)))
                return report
            value=original(session,state,batch,role,context)
            if role=='review' and context.get('scope') and not repairs:
                value['blocking']=['Interaction needs correction']
                value['case_results'][0]['status']='failed'
            return value
        self.provider.side_effect=integration
        with self.assertRaises(ApiError):
            self.fixture.start(auto_commit=True)
        batch=self.fixture.owner.load()['batches'][-1]
        self.assertTrue(batch['combined_repair_pending'])
        return batch, repairs

    def test_resume_keeps_a_combined_repair_that_only_proposed_new_cases(self):
        extra=case('r1f1/new-boundary','change')
        batch,repairs=self.combined_repair_proposing(lambda retained:[extra])
        resumed=self.fixture.start(batch=batch['id'])['batches'][-1]
        self.assertEqual(1,len(repairs))
        self.assertNotIn('combined_repair_pending',resumed)
        self.assertEqual(['r1f1/new-boundary'],resumed['attempts'][-1]['ignored_case_proposals'])
        self.assertTrue(contracts.current(resumed))
        self.assertNotIn('r1f1/new-boundary',[r['id'] for r in resumed['review']['case_results']])
        self.assertEqual(resumed['attempts'][-1]['after']['tree'],resumed['final_tree'])
        trace=json.loads((Path(self.fixture.owner.path)/'batch-reports'/batch['id']/'execution-trace.json').read_text())
        self.assertIn('control/repair_recovered',[s['role'] for s in trace['stages']])

    def test_a_combined_repair_that_rewrites_a_retained_case_still_requires_adoption(self):
        batch,repairs=self.combined_repair_proposing(
            lambda retained:[{**retained[-1],'expected':'A different requirement'}])
        with self.assertRaisesRegex(ApiError,'adopt'):
            self.fixture.start(batch=batch['id'])
        self.assertNotIn('ignored_case_proposals',self.fixture.owner.load()['batches'][-1]['attempts'][-1])
        self.assertEqual(1,len(repairs))

    def test_combined_repair_schema_requires_each_retained_case_and_no_additions(self):
        self.fixture.start()
        state=self.fixture.owner.load();batch=state['batches'][-1]
        required=contracts.combined(batch['tasks'])
        schemas=[]
        def provider(args,**kwargs):
            schemas.append(json.loads((Path(kwargs['env']['TMPDIR']).parent/'schema.json').read_text()))
            report={**result(required),'verification_cases':[],'summary':'Verified','outcomes':[],'checks':[]}
            return SimpleNamespace(returncode=0,events=[{'type':'result','subtype':'success','structured_output':report}])
        batch['settings']['fix']=dict(provider='claude',model='opus',effort='high')
        with patch('pr_review.owner_providers.run',side_effect=provider):
            REAL_INVOKE(self.fixture.owner,state,batch,'fix',{'feedback':[],'verification_cases':required})
        combined=schemas[-1]['properties']
        self.assertEqual(0,combined['verification_cases']['maxItems'])
        self.assertEqual([c['id'] for c in required],combined['case_results']['items']['properties']['id']['enum'])
        self.assertEqual((len(required),len(required)),
                         (combined['case_results']['minItems'],combined['case_results']['maxItems']))
        task=owner_providers.output_schema('fix',[])['properties']
        self.assertEqual(contracts.MAX_CASES,task['verification_cases']['maxItems'])
        self.assertEqual({'type':'string'},task['case_results']['items']['properties']['id'])
        self.assertNotIn('maxItems',task['case_results'])

    def test_interrupted_repair_retains_cases_and_cannot_reset_allowance(self):
        original=self.provider.side_effect
        repair_calls=[]
        def interrupted(session,state,batch,role,context):
            value=original(session,state,batch,role,context)
            if role=='review':
                value['blocking']=['Concrete regression']
                value['case_results'][0]['status']='failed'
            if role=='fix' and 'review_findings' in context:
                repair_calls.append(context)
                raise ApiError('provider_failed','Interrupted repair')
            return value
        self.provider.side_effect=interrupted
        with self.assertRaises(ApiError):self.fixture.start()
        data=self.fixture.owner.load();batch=data['batches'][-1]
        self.assertEqual(1,batch['tasks'][0]['repairs'])
        self.assertEqual([case()],batch['tasks'][0]['verification_cases'])
        with self.assertRaisesRegex(ApiError,'adopt'):
            self.fixture.fixture.request('owner-fix',batch=batch['id'])
        view=self.fixture.fixture.request('owner-fix',batch=batch['id'],adopt=True)
        self.assertEqual('paused',view['batches'][-1]['status'])
        self.assertEqual(1,len(repair_calls))
        self.assertEqual(1,view['batches'][-1]['tasks'][0]['repairs'])

    def test_both_provider_response_paths_preserve_case_evidence(self):
        self.fixture.start()
        state=self.fixture.owner.load();batch=state['batches'][-1]
        required=contracts.combined(batch['tasks'])
        report={**result(required),'summary':'Verified','outcomes':[], 'checks':[]}
        def provider(args,**kwargs):
            directory=Path(kwargs['env']['TMPDIR']).parent
            schema=json.loads((directory/'schema.json').read_text())
            self.assertIn('case_results',schema['required'])
            self.assertIn(required[0]['id'],kwargs['input_bytes'].decode())
            if args[0]=='codex':
                Path(args[args.index('-o')+1]).write_text(json.dumps(report))
                events=[{'type':'turn.completed'}]
            else:
                events=[{'type':'result','subtype':'success','structured_output':report}]
            return SimpleNamespace(returncode=0,events=events)
        for name in ('claude','codex'):
            batch['settings']['review']['provider']=name
            with self.subTest(provider=name),patch('pr_review.owner_providers.run',side_effect=provider):
                response=REAL_INVOKE(self.fixture.owner,state,batch,'review',{'feedback':[], 'verification_cases':required})
            contracts.bind(response,required,batch['checkpoint']['tree'])
            self.assertTrue(contracts.verified(response,required,batch['checkpoint']['tree']))
