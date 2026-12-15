import unittest

from pr_review import owner_release, owner_scope
from pr_review.common import ApiError


class OwnerScopeTest(unittest.TestCase):
    def test_task_boundary_is_bound_to_its_feedback_and_cases(self):
        basis = dict(blocker='Unsupported mode', scenario='Run in experimental mode',
                     impact='Output is empty', reproducer='Compare both saved outputs')
        task = dict(id='task', expected=[], items=['thread'], status='needs_attention', after={'tree': 'abc'},
                    review=dict(assessment='changes_requested', blocking=[basis['blocker']], repair_basis=[basis]))
        batch = dict(id='batch', status='paused', baseline='base', fingerprints={'thread': 'version1'},
                     checkpoint={'tree': 'abc'}, tasks=[task])
        request = dict(task='task', blocker=basis['blocker'], body='Support stable mode.')
        task['supervision'] = dict(phase='stopped', elapsed=90, protected_pass=['control'])
        task['held_checkpoint'] = {'tree': 'older'}
        with self.assertRaises(ApiError):
            owner_release.record_task_boundary(batch, request)
        task['held_checkpoint'] = batch['checkpoint']
        owner_release.record_task_boundary(batch, request)
        self.assertEqual(dict(phase='reviewing', elapsed=90, protected_pass=['control']), task['supervision'])
        task['status'] = 'complete'
        self.assertEqual(1, len(owner_release.decisions(batch)))
        self.assertFalse(owner_release.decisions(batch, 'sibling'))
        batch['fingerprints']['thread'] = 'version2'
        self.assertFalse(owner_release.decisions(batch))
        task['status'] = 'needs_attention'
        batch['fingerprints']['thread'] = 'version1'
        task['expected'] = [dict(item='thread', outcome='Include experimental mode')]
        self.assertFalse(owner_release.decisions(batch))
        task['after']['tree'] = 'older'
        with self.assertRaises(ApiError):
            owner_release.record_task_boundary(batch, request)

    def test_synthetic_variant_can_reopen_a_named_deferral(self):
        decisions = [dict(id='case', choice='defer')]
        row = dict(decision='case', status='reopened', finding='F9',
                   evidence='Alternate chunking reordered an existing caller’s saved records.')
        value = dict(assessment='changes_requested', findings=[dict(id='F9', blocking=True)])
        with self.assertRaisesRegex(ApiError, 'Reopening'):
            owner_release.check_dispositions([row], value, decisions)
        value['repair_basis'] = [dict(kind='regression', blocker='F9', reproducer='Compare both readers.')]
        owner_release.check_dispositions([row], value, decisions)
        with self.assertRaises(ApiError):
            owner_release.check_dispositions([dict(row, status='deferred')], value, decisions)
        with self.assertRaises(ApiError):
            owner_release.check_dispositions([], value, decisions)

    def test_failed_checks_and_technical_failures_cannot_be_deferred(self):
        content = 'Preserve the order of exported records.'
        data = dict(feedback=[dict(key='thread', comments=[dict(body=content)])])
        q = dict.fromkeys(owner_release.FIELDS, 'The same inputs can have different optional groupings.')
        q.update(reference='thread', quote=content, finding='F1')
        review = dict(assessment='needs_input', questions=['Support the optional grouping?'],
                      findings=[dict(id='F1', blocking=False, validity='CONFIRMED')], case_results=[])
        owner_release.validate(q, review, data)
        for changes in (dict(verification_blockers=['missing tool']), dict(case_results=[dict(status='failed')]),
                        dict(findings=[dict(id='F1', blocking=True, validity='CONFIRMED')]),
                        dict(case_results=[dict(status='unavailable')])):
            with self.assertRaises(ApiError):
                owner_release.validate(q, dict(review, **changes), data)
        with self.assertRaises(ApiError):
            owner_release.validate(dict(q, quote='Invented requirement'), review, data)

    def test_same_finding_changes_disposition_with_original_contract(self):
        finding = dict(blocker='F1', kind='requirement', reference='pr', source='readers follow a moved directory',
                       scenario='Rename output during verification', impact='Reader loses its input')
        scope = dict(pr='Verify stable archives')
        with self.assertRaises(ApiError):
            owner_scope.validate([finding], ['F1'], scope, [])
        owner_scope.validate([], [], scope, [])  # report as an observation
        scope['pr'] += '; readers follow a moved directory'
        owner_scope.validate([finding], ['F1'], scope, [])

    def test_mixed_api_regression_and_optional_ui_observation(self):
        scope = dict(baseline='a' * 40)
        api = dict(blocker='API', kind='regression', reference=scope['baseline'], source='client.list_users',
                   scenario='Call without a filter', impact='Existing client raises TypeError')
        for _ in range(4):
            owner_scope.validate([api], ['API'], scope, [])
        for rows, blockers in (([api], ['API', 'UI']), ([dict(api, reference='HEAD')], ['API']),
                               ([dict(api, impact='')], ['API']), ([], ['API'])):
            with self.assertRaises(ApiError):
                owner_scope.validate(rows, blockers, scope, [])

    def test_missing_legacy_reference_and_feedback_keys(self):
        scope = owner_scope.contract(dict(baseline='a' * 40))
        basis = dict(blocker='receipt', kind='feedback', reference='thread:1', source='Check artifact identity',
                     scenario='Read inconsistent saved evidence', impact='Invalid artifact receives approval')
        owner_scope.validate([basis], ['receipt'], scope, ['thread:1'])
        with self.assertRaises(ApiError):
            owner_scope.validate([basis], ['receipt'], scope, ['thread:1'], require_reproducer=True)
        owner_scope.validate([dict(basis, reproducer='Inspect the stored ID before reading the artifact.')],
                             ['receipt'], scope, ['thread:1'], require_reproducer=True)
        with self.assertRaises(ApiError):
            owner_scope.validate([basis], ['receipt'], scope, ['thread:2'])
        with self.assertRaises(ApiError):
            owner_scope.validate([dict(basis, kind='requirement', reference='plan')], ['receipt'], scope, [])

    def test_scope_check_uses_scheduled_review_after_slow_fix_or_repeat(self):
        from pr_review import owner_fixes
        batch = dict(auto_commit=True, checkpoint={'tree': 'candidate'}, attempts=[dict(role='fix', status='complete',
            after={'tree': 'candidate'}, started_at='2026-11-29T10:00:00+00:00', finished_at='2026-11-29T10:05:00+00:00')])
        data = dict(feedback=[dict(key='thread:1', comments=[dict(body='Only one process runs.')])])
        owner_fixes.review_scope(batch, {}, data)
        self.assertIn('scope_check', data)
        row = dict(blocker='Supported use still fails', kind='feedback', reference='thread:1', source='Two concurrent writers')
        with self.assertRaisesRegex(ApiError, 'verbatim') as caught:
            owner_scope.check_repeat_scope([row], data)
        self.assertEqual(caught.exception.details['invalid_feedback_citations'], [row['blocker']])
        row['source'] = 'Only one process runs.'
        owner_scope.check_repeat_scope([row], data)
        batch['checkpoint']['tree'] = 'other'
        data.pop('scope_check')
        owner_fixes.review_scope(batch, {}, data)
        self.assertNotIn('scope_check', data)
        owner_fixes.review_scope(batch, {'repairs': 1}, data)
        self.assertIn('scope_check', data)
        review = dict(complete=True, blocking=['Supported use still fails'], outcomes=[], repair_basis=[row])
        exhausted = dict(recovery_attempts=[{}] * owner_fixes.MAX_RECOVERY_PLANS)
        self.assertIs(owner_fixes.converge(exhausted, review, data), review)
