"""Forge foundation contracts without requiring a second forge transport."""
from types import SimpleNamespace
import sys
from pathlib import Path
import unittest
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'lib'))
from pr_review.forge import Project, adapter, restore, check_account, require
from pr_review.common import ApiError


class ForgeTest(unittest.TestCase):
    def test_github_page_read_recovers_from_one_io_timeout(self):
        from pr_review.forge_github import pages
        repo = SimpleNamespace(host='github.com', cwd='.')
        timeout = ApiError('command_failed', 'Get "https://api.github.com/": dial tcp: i/o timeout')
        with patch('pr_review.forge_github.command', side_effect=[timeout, SimpleNamespace(stdout='[[1],[2]]')]) as run:
            self.assertEqual(pages(repo, 'repos/owner/repo/pulls/7/comments'), [1, 2])
            self.assertEqual(run.call_args_list[0], run.call_args_list[1])
        for failure, count in ((timeout, 2), (ApiError('command_failed', 'HTTP 403'), 1),
                               (ApiError('cancelled', 'cancelled'), 1)):
            with patch('pr_review.forge_github.command', side_effect=failure) as run, self.assertRaises(ApiError):
                pages(repo, 'repos/owner/repo/pulls/7/comments')
            self.assertEqual(run.call_count, count)

    def test_github_compatibility(self):
        github = adapter()
        project = github.project('Enterprise.Example/Owner/Repo')
        self.assertEqual('enterprise.example/owner/repo', project.storage_key)
        self.assertEqual('7', project.resource_key('change', 7))
        self.assertEqual('https://enterprise.example/owner/repo/pull/7', github.url(project, 7))
        self.assertEqual('refs/pull/7/head', github.head_ref(7))
        self.assertEqual((project, 7), github.target(github.url(project, 7)))

    def test_nested_namespaces_and_storage_isolation(self):
        one = Project('first', 'example.com', 'group/sub/project')
        two = Project('second', 'example.com', 'group/sub/project')
        self.assertNotEqual(one.storage_key, two.storage_key)
        self.assertNotEqual(one.resource_key('issue', 7), one.resource_key('change', 7))
        self.assertEqual('group/sub/project', one.path)

    def test_saved_identity_and_legacy(self):
        state = {'repository': 'github.com/org/repo'}
        original = dict(state)
        project = restore(state)
        self.assertEqual(original, state)
        state['forge_project'] = project.saved()
        self.assertEqual(project, restore(state, 'github'))
        state['forge_project']['path'] = 'other/repo'
        with self.assertRaises(ApiError):
            restore(state)
        with self.assertRaises(ApiError):
            adapter('unknown')

    def test_accounts_are_host_scoped_and_cannot_lose_stable_identity(self):
        for forge in ('github', 'gitlab'):
            account = {'forge': forge, 'host': forge + '.com', 'username': 'User', 'id': '123'}
            check_account(None, account, 'user')
            check_account(account, dict(account), 'user')
            other_forge = 'gitlab' if forge == 'github' else 'github'
            for change in ({'host': 'enterprise.example'}, {'forge': other_forge},
                           {'id': None}, {'id': '456'}, {'username': 'other'}):
                with self.subTest(forge=forge, change=change), self.assertRaises(ApiError) as caught:
                    check_account(account, {**account, **change}, 'user')
                self.assertEqual('account_changed', caught.exception.code)

    def test_username_mismatch_has_forge_neutral_resume_guidance(self):
        for forge in ('github', 'gitlab'):
            account = {'forge': forge, 'host': forge + '.com', 'username': 'other', 'id': '123'}
            with self.subTest(forge=forge):
                with self.assertRaises(ApiError) as caught:
                    check_account(None, account, 'original')
                self.assertEqual('account_changed', caught.exception.code)
                self.assertEqual('Authenticated forge account changed; resume with the original account.',
                                 str(caught.exception))

    def test_absent_capability_blocks_operation(self):
        with patch('pr_review.forge.GitHub.capabilities', frozenset(('review',))):
            require('github', 'review')
            with self.assertRaises(ApiError):
                require('github', 'publication')

    def test_dispatch_rejects_before_resolving_or_mutating(self):
        from pr_review.application import dispatch
        with patch('pr_review.forge.GitHub.capabilities', frozenset(('review',))), patch('pr_review.application.Session', side_effect=AssertionError('Resolved before capability guard')):
            for command in ('publish', 'prepare', 'owner-publish', 'owner-thread-state', 'issue-run'):
                with self.subTest(command=command), self.assertRaises(ApiError) as caught:
                    dispatch({'command': command, 'session': '/missing'})
                self.assertEqual('unsupported_operation', caught.exception.code)

    def test_unknown_cli_forge_stops_before_settings_or_discovery(self):
        from pr_review import cli, issue_cli, owner_cli
        from contextlib import redirect_stderr
        from io import StringIO
        with patch('pr_review.cli_settings.prepare', side_effect=AssertionError('Prepared settings')), redirect_stderr(StringIO()):
            self.assertEqual(1, cli.main(['7', '--forge', 'unknown']))
            self.assertEqual(1, issue_cli.main(['--issue', '7', '--forge', 'unknown']))
            self.assertEqual(1, owner_cli.main(['7', 'open', '--forge', 'unknown']))

    def test_saved_selection_precedes_default_and_conflicts_are_rejected(self):
        import tempfile
        from pr_review.forge import GitHub, request_forge
        from pr_review.storage import write_json
        class Other(GitHub):
            def project(self, repository):
                host, path = repository.split('/', 1)
                return Project('other', host, path)
        with tempfile.TemporaryDirectory() as directory, patch.dict('pr_review.forge.ADAPTERS', {'other': Other()}):
            project = Project('other', 'example.com', 'group/sub/project')
            write_json(Path(directory) / 'session.json', {'repository': project.repository, 'forge_project': project.saved()})
            self.assertEqual('other', request_forge({'session': directory}))
            with self.assertRaises(ApiError):
                request_forge({'session': directory, 'forge': 'github'})
