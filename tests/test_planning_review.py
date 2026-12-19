import copy
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from pr_review import planning_review as planning, cli_settings, issue_planning
from pr_review.common import ApiError, git


class PlanningReviewTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.repo = self.root/'repo'
        self.repo.mkdir()
        git(['init', '-q'], cwd=self.repo)
        git(['config', 'user.email', 'test@example.com'], cwd=self.repo)
        git(['config', 'user.name', 'Test'], cwd=self.repo)
        (self.repo/'source.txt').write_text('source\n')
        git(['add', '.'], cwd=self.repo)
        git(['commit', '-qm', 'base'], cwd=self.repo)
        self.home = self.root/'home'
        self.home.mkdir()
        env = patch.dict(os.environ, {'HOME': str(self.home), 'CODEX_HOME': str(self.home/'.codex'), 'CLAUDE_CONFIG_DIR': str(self.home/'.claude'), 'XDG_CONFIG_HOME': str(self.home/'.config')})
        env.start(); self.addCleanup(env.stop)
        self.config = cli_settings.resolve({}, issue=True)
        self.calls = []
        self.fail_stage = None
        self.assessment = {'decision': 'no_change', 'summary': 'Existing behavior is correct', 'plan': '', 'acceptance': [], 'questions': [], 'inspected': [{'path': 'source.txt', 'finding': 'Meets requirements'}], 'decisions': []}
        p = patch('pr_review.planning_review.run', side_effect=self.run_model)
        p.start(); self.addCleanup(p.stop)
        p = patch('pr_review.planning_review.response', side_effect=lambda choice, result, directory, **kwargs: copy.deepcopy(result.value))
        p.start(); self.addCleanup(p.stop)

    def run_model(self, args, **kwargs):
        stage = kwargs['stage'].removeprefix('planning-')
        self.calls.append((stage, args, kwargs))
        if self.fail_stage == stage:
            raise ApiError('model_failed', 'Stopped')
        if stage == 'draft':
            kwargs['on_line']('stderr', json.dumps({'type': 'thread.started', 'thread_id': 'ignored-stderr'}))
            kwargs['on_line']('stdout', json.dumps({'type': 'thread.started', 'thread_id': 'planner-session'}))
        value = {'summary': 'Checked', 'points': []} if stage == 'review' else copy.deepcopy(self.assessment)
        if stage == 'synthesis':
            value['review_dispositions'] = []
        return SimpleNamespace(value=value)

    def assess(self, **kwargs):
        return planning.assess({'issue': 'Verify source'}, self.config, self.root/'assessments', self.repo, **kwargs)

    def test_three_stages_resume_planner_and_reuse_completed_results(self):
        result = self.assess()
        self.assertEqual('no_change', result['decision'])
        self.assertEqual(['draft', 'review', 'synthesis'], [c[0] for c in self.calls])
        self.assertIn('resume', self.calls[-1][1])
        self.assertIn('planner-session', self.calls[-1][1])
        self.assertNotEqual(self.calls[0][2]['env']['HOME'], self.calls[1][2]['env']['HOME'])
        self.assertEqual(['planning-draft', 'planning-review', 'planning-synthesis'],
                         [c[2]['usage_call']['role'] for c in self.calls])
        self.config['planning']['effort'] = 'medium'
        self.assess()
        self.assertEqual(3, len(self.calls))

    def test_execution_scope_question_does_not_repeat_delivery_check(self):
        self.config.update(_planning_review_version=3, _initial_planning=False)
        context = dict(issue='Verify source', execution_blockers=['Approve a new storage service?'])
        planning.assess(context, self.config, self.root/'assessments', self.repo)
        self.assertEqual(['draft', 'review', 'synthesis'], [stage for stage, _, _ in self.calls])
        for _, _, call in self.calls:
            prompt = call['input_bytes'].decode()
            self.assertIn(issue_planning.EXECUTION_SCOPE, prompt)
            self.assertNotIn(issue_planning.DELIVERY_REVIEW, prompt)

    def test_versioned_review_challenges_false_confidence_without_extra_call(self):
        self.config['_planning_review_version'] = 2
        self.assess()
        self.assertEqual(['draft', 'review', 'synthesis'], [stage for stage, _, _ in self.calls])
        prompts = [p.read_text() for p in (self.root/'assessments').rglob('prompt.txt')]
        self.assertEqual(1, sum('How could the proposed checks pass' in p for p in prompts))
        self.assertEqual(1, sum('Incorporate accepted verification gaps' in p for p in prompts))
        self.assertEqual(planning.policy_digest(), planning.policy_digest(1))
        self.assertNotEqual(planning.policy_digest(), planning.policy_digest(2))

    def test_accepted_false_confidence_point_reaches_verification(self):
        self.config['_planning_review_version'] = 2
        self.assessment.update(decision='plan', acceptance=['The fixture returns a search hit.'],
            plan='## Outcome\nRetrieve the full rule.\n## Scope\nThe local index.\n'
                 '## Approach\nRead the indexed text.\n## Acceptance scenarios\nQuery the example.\n'
                 '## Verification\nCheck that the fixture returns a hit.')
        point = dict(id='R1', kind='technical', concern='A hit can omit the rule',
                     evidence='The full rule must be searchable', consequence='Readers lose the threshold',
                     recommendation='Assert the complete rule in the stored passage')
        def respond(args, **kwargs):
            result = self.run_model(args, **kwargs)
            if kwargs['stage'] == 'planning-review':
                result.value['points'] = [point]
            elif kwargs['stage'] == 'planning-synthesis':
                self.assertIn(point['recommendation'], kwargs['input_bytes'].decode())
                result.value['acceptance'] = [point['recommendation']]
                result.value['review_dispositions'] = [dict(id='R1', status='accepted', reason='Check stored text')]
            return result
        with patch('pr_review.planning_review.run', side_effect=respond):
            result = self.assess()
        self.assertEqual([point['recommendation']], result['acceptance'])
        self.assertEqual(3, len(self.calls))

    def test_delivery_scope_review_uses_existing_question_and_stage_cache(self):
        self.config['_planning_review_version'] = 2
        self.assess()
        self.config.update(_planning_review_version=3, _initial_planning=True)
        question = ('Keep export and retention together, or deliver export first (round-trip a record), '
                    'then retention (expire an exported record)? Separate releases let operators use export sooner.')
        point = dict(id='P1', kind='product', concern='Two separate operator outcomes',
                     evidence='Export works before retention is enabled.', consequence='Export can ship earlier.',
                     recommendation=question)
        def respond(args, **kwargs):
            result = self.run_model(args, **kwargs)
            prompt = kwargs['input_bytes'].decode()
            if kwargs['stage'] == 'planning-review':
                self.assertIn(issue_planning.DELIVERY_REVIEW, prompt)
                result.value['points'] = [point]
            elif kwargs['stage'] == 'planning-synthesis':
                self.assertIn(issue_planning.DELIVERY_CHOICE, prompt)
                self.assertIn(question, prompt)
                result.value.update(decision='questions', questions=[question],
                    decisions=[dict(topic='Delivery scope', kind='product', status='unresolved', detail=question)],
                    review_dispositions=[dict(id='P1', status='unresolved', reason='Owner selects release scope.')])
            return result
        with patch('pr_review.planning_review.run', side_effect=respond):
            result = self.assess()
            self.assertEqual(result, self.assess())
        self.assertEqual(['draft', 'review', 'synthesis', 'review', 'synthesis'], [c[0] for c in self.calls])
        self.assertEqual([question], result['questions'])
        self.assertEqual('', result['plan'])

        self.config['_initial_planning'] = False
        self.calls.clear()
        self.assess(previous_assessment=result, rerun={'id': 'after-intake', 'stages': ['synthesis']})
        self.assertEqual(['review', 'synthesis'], [stage for stage, _, _ in self.calls])
        for _, _, kwargs in self.calls:
            prompt = kwargs['input_bytes'].decode()
            self.assertNotIn(issue_planning.DELIVERY_REVIEW, prompt)
            self.assertNotIn(issue_planning.DELIVERY_CHOICE, prompt)
            self.assertNotIn(point['recommendation'], prompt)
        self.assertNotIn('resume', self.calls[-1][1])

    def test_single_planner_delivery_prompt_and_legacy_policy(self):
        self.config.update(planning_review=None, _planning_review_version=3)
        for initial in (True, False):
            self.config['_initial_planning'] = initial
            with patch.object(issue_planning, 'run') as run, patch.object(issue_planning, 'response',
                    return_value=copy.deepcopy(self.assessment)):
                issue_planning.assess_issue({}, self.config, self.root, self.repo)
            prompt = run.call_args.kwargs['input_bytes'].decode()
            self.assertEqual(initial, issue_planning.DELIVERY_REVIEW in prompt)
            self.assertEqual(initial, issue_planning.DELIVERY_CHOICE in prompt)
        self.assertEqual(issue_planning.planning_policy_digest(1), issue_planning.planning_policy_digest(2))
        self.assertNotEqual(issue_planning.planning_policy_digest(2), issue_planning.planning_policy_digest(3))

    def test_economical_stage_choices_and_inherited_synthesis(self):
        self.config = cli_settings.resolve({'economical': True}, issue=True)
        result = self.assess()
        expected = {
            'draft': {'provider': 'codex', 'model': 'gpt-6.1-terra', 'effort': 'high'},
            'review': {'provider': 'claude', 'model': 'haiku', 'effort': 'high'},
            'synthesis': {'provider': 'codex', 'model': 'gpt-6.1-terra', 'effort': 'high'}}
        self.assertEqual(expected, result['planning_choices'])
        for stage, args, kwargs in self.calls:
            self.assertIn(expected[stage]['model'], args)
            self.assertEqual(expected[stage]['model'], kwargs['usage_call']['model'])
        self.assertIn('resume', self.calls[-1][1])
        # A preset-only resume keeps both the choices and completed stage evidence.
        self.config = cli_settings.resolve({'economical': True}, self.config, issue=True)
        self.assertEqual(result, self.assess())
        self.assertEqual(3, len(self.calls))

    def test_planner_session_paths_survive_workspace_cleanup_and_retry(self):
        # Model the observed provider contract: the session index contains an
        # absolute transcript path, which must still work on a later invocation.
        self.config['planning_review'] = copy.deepcopy(self.config['planning'])
        self.config.update(_planning_review_version=3, _initial_planning=True)
        real = self.run_model
        transcript_paths = []
        checkouts = []
        def persistent(args, **kwargs):
            home = Path(kwargs['env']['CODEX_HOME'])
            index = home / 'session-index.json'
            stage = kwargs['stage']
            if stage == 'planning-draft':
                home.mkdir(parents=True, exist_ok=True)
                transcript = home / 'sessions' / 'planner.jsonl'
                transcript.parent.mkdir(exist_ok=True)
                transcript.write_text('planner history\n')
                index.write_text(json.dumps({'rollout_path': str(transcript)}))
                transcript_paths.append(transcript)
                checkouts.append(Path(kwargs['cwd']))
            elif stage == 'planning-synthesis':
                self.assertIn('resume', args)
                transcript = Path(json.loads(index.read_text())['rollout_path'])
                self.assertEqual('planner history\n', transcript.read_text())
                self.assertEqual(transcript_paths[0], transcript)
                self.assertFalse(checkouts[0].exists())
            elif stage == 'planning-review':
                self.assertFalse(index.exists(), 'Critic must not inherit planner storage')
                self.assertIn(issue_planning.DELIVERY_REVIEW, kwargs['input_bytes'].decode())
            return real(args, **kwargs)
        with patch('pr_review.planning_review.run', side_effect=persistent):
            self.fail_stage = 'review'
            with self.assertRaises(ApiError):
                self.assess()
            self.fail_stage = None
            self.assess()
        self.assertTrue(transcript_paths[0].exists())

    def test_legacy_storage_handoff_retains_completed_evidence(self):
        self.fail_stage = 'review'
        with self.assertRaises(ApiError):
            self.assess()
        journal = next((self.root / 'assessments').glob('*/stages.json'))
        state = json.loads(journal.read_text())
        old = state['conversations']['active']
        state['conversations'][old].pop('storage')
        journal.write_text(json.dumps(state))
        self.fail_stage = None
        self.assess()
        self.assertEqual(['draft', 'review', 'review', 'synthesis'], [c[0] for c in self.calls])
        self.assertNotIn('resume', self.calls[-1][1])
        current = json.loads(journal.read_text())
        self.assertNotEqual(old, current['conversations']['active'])
        self.assertIn(old, current['conversations'])

    def test_partial_failure_and_regeneration_keep_upstream_work(self):
        self.fail_stage = 'review'
        with self.assertRaises(ApiError): self.assess()
        self.fail_stage = None
        self.assess()
        self.assertEqual(['draft', 'review', 'review', 'synthesis'], [c[0] for c in self.calls])
        self.assess(rerun={'id': 'rerun', 'stages': ['synthesis']})
        self.assertEqual('synthesis', self.calls[-1][0])
        count = len(self.calls)
        self.assess(rerun={'id': 'rerun', 'stages': ['synthesis']})
        self.assertEqual(count, len(self.calls))

    def test_dispositions_require_every_point(self):
        with self.assertRaises(ApiError):
            planning.validate('synthesis', {**self.assessment, 'review_dispositions': []}, self.repo, [{'id': 'P1'}])

    def test_old_complete_configuration_stays_single(self):
        old = cli_settings.defaults(issue=True)
        old.pop('planning_review'); old.pop('planning_synthesis')
        old['model_configs'].pop('claude-2')
        normalized = cli_settings.validate(old, issue=True)
        self.assertIsNone(normalized['planning_review'])
        self.assertEqual('claude', self.config['planning_review']['provider'])

    def test_source_change_runs_all_stages_again(self):
        self.assess()
        (self.repo/'source.txt').write_text('new source\n')
        git(['add', '.'], cwd=self.repo); git(['commit', '-qm', 'new'], cwd=self.repo)
        self.assess()
        self.assertEqual(6, len(self.calls))

    def test_review_policy_change_retains_draft(self):
        self.assess()
        with patch.dict(planning.INSTRUCTIONS, {'review': planning.INSTRUCTIONS['review'] + ' Check compatibility.'}):
            self.assess()
        self.assertEqual(['draft', 'review', 'synthesis', 'review', 'synthesis'], [c[0] for c in self.calls])

    def test_partial_settings_change_preserves_original_attribution(self):
        self.fail_stage = 'review'
        with self.assertRaises(ApiError): self.assess()
        self.config['planning']['effort'] = 'medium'
        self.config['planning_review']['effort'] = 'medium'
        self.fail_stage = None
        result = self.assess()
        self.assertEqual('high', result['planning_choices']['draft']['effort'])
        self.assertEqual('medium', result['planning_choices']['review']['effort'])
        self.assertEqual('medium', result['planning_choices']['synthesis']['effort'])

    def test_explicit_settings_and_synthesis_following_planner(self):
        config = cli_settings.resolve({'cli_planning': 'codex-7', 'named_codex-7-effort': 'medium'}, issue=True)
        self.assertEqual('medium', config['planning']['effort'])
        self.assertIsNone(config['planning_synthesis'])
        single = cli_settings.resolve({'cli_planning_review': 'none'}, config, issue=True)
        self.assertIsNone(single['planning_review'])
        resumed = cli_settings.resolve({}, single, issue=True)
        self.assertIsNone(resumed['planning_review'])

    def test_provider_handoff_starts_fresh_synthesis(self):
        self.config['planning_synthesis'] = {'provider': 'claude', 'model': 'opus', 'effort': 'high'}
        self.assess()
        self.assertIn('--session-id', self.calls[-1][1])
        self.assertNotIn('--resume', self.calls[-1][1])

    def test_invalid_review_gets_only_one_correction_across_resumes(self):
        real = self.run_model
        def invalid(args, **kwargs):
            result = real(args, **kwargs)
            if kwargs['stage'] == 'planning-review':
                result.value = {'summary': 'Invalid', 'points': [{'id': 42}]}
            return result
        with patch('pr_review.planning_review.run', side_effect=invalid):
            with self.assertRaises(ApiError): self.assess()
            count = len(self.calls)
            with self.assertRaises(ApiError): self.assess()
            self.assertEqual(count, len(self.calls))
        self.assess(rerun={'id': 'repair', 'stages': ['review']})
        self.assertEqual(['draft', 'review', 'review', 'review', 'synthesis'], [c[0] for c in self.calls])

    def test_missing_review_provider_fails_before_draft(self):
        def missing(name, path):
            if name == 'claude':
                raise ApiError('independence_failed', 'Missing Claude')
            return '/usr/bin/' + name
        with patch('pr_review.planning_review.isolation._executable', side_effect=missing):
            with self.assertRaisesRegex(ApiError, 'Missing Claude'): self.assess()
        self.assertEqual([], self.calls)

    def test_damaged_draft_invalidates_downstream_even_with_identical_output(self):
        result = self.assess()
        journal = Path(result['planning_artifacts'])/'stages.json'
        state = json.loads(journal.read_text())
        (Path(state['stages']['draft']['directory'])/'validated.json').write_text('{}')
        self.assess()
        self.assertEqual(['draft', 'review', 'synthesis', 'draft', 'review', 'synthesis'], [c[0] for c in self.calls])

    def test_incomplete_configuration_is_not_migrated(self):
        value = cli_settings.defaults(issue=True)
        value.pop('planning_synthesis')
        with self.assertRaisesRegex(ApiError, 'Missing fields'): cli_settings.validate(value, issue=True)

    def test_product_and_technical_unresolved_dispositions(self):
        value = {**self.assessment, 'review_dispositions': [{'id': 'R1', 'status': 'unresolved', 'reason': 'Needs a decision'}]}
        for kind in ('product', 'technical'):
            with self.assertRaises(ApiError):
                planning.validate('synthesis', value, self.repo, [{'id': 'R1', 'kind': kind}])
        value['review_dispositions'][0]['id'] = 1
        with self.assertRaises(ApiError): planning.validate('synthesis', value, self.repo, [{'id': 'R1'}])

    def test_validated_result_recovers_without_repeating_model_call(self):
        result = self.assess()
        journal = Path(result['planning_artifacts'])/'stages.json'
        state = json.loads(journal.read_text())
        state['stages']['synthesis']['status'] = 'pending'
        journal.write_text(json.dumps(state))
        self.config['planning']['effort'] = 'medium'
        recovered = self.assess()
        self.assertEqual(3, len(self.calls))
        self.assertEqual('high', recovered['planning_choices']['synthesis']['effort'])

    def test_same_provider_critic_starts_fresh_without_planner_transcript(self):
        self.config['planning_review'] = copy.deepcopy(self.config['planning'])
        self.assess()
        stage, args, call = self.calls[1]
        self.assertEqual('review', stage)
        self.assertIn('--ephemeral', args)
        self.assertNotIn('resume', args)
        self.assertNotIn('planner-session', call['input_bytes'].decode())
        self.assertNotEqual(self.calls[0][2]['env']['CODEX_HOME'], call['env']['CODEX_HOME'])

    def test_malformed_successful_response_is_correctable_but_provider_failure_is_not(self):
        from pr_review.structured import response
        result = SimpleNamespace(returncode=0, events=[{'type': 'result', 'subtype': 'success', 'result': 'not JSON'}])
        with self.assertRaises(ApiError) as caught:
            response({'provider': 'claude'}, result, self.root, invalid_code='invalid_result')
        self.assertEqual('invalid_result', caught.exception.code)
        result.returncode = 1
        with self.assertRaises(ApiError) as caught:
            response({'provider': 'claude'}, result, self.root, invalid_code='invalid_result')
        self.assertEqual('model_failed', caught.exception.code)
