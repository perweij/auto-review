"""Snapshot validation must retain race checks when PR base metadata is stale."""
import copy
from pathlib import Path
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'lib'))
from pr_review.common import ApiError
from pr_review.reviews import Review


class SnapshotTest(unittest.TestCase):
    def test_changed_or_missing_refs_fail_before_worktree_creation(self):
        for mismatch in ('head', 'base', 'branch', 'missing-base', 'source-renamed', 'source-advanced'):
            with self.subTest(mismatch=mismatch):
                pr = {'id': 7, 'url': 'https://example.com/7', 'title': 'Title', 'body': '', 'author': 'person',
                      'draft': False, 'state': 'open',
                      'target': {'branch': 'main', 'head': 'old-base', 'project': {'forge': 'github', 'host': 'github.com', 'path': 'org/repo'}},
                      'source': {'head': 'head'}}
                repo = Mock(remote='origin', pr=7, head_ref='local-head', base_ref='local-base')
                retry_branch = mismatch.startswith('source-')
                if retry_branch:
                    repo.project.forge = 'github'
                    repo.project.saved.return_value = pr['target']['project']
                    pr['source'].update(project=pr['target']['project'], branch='feature')
                latest = copy.deepcopy(pr)
                if mismatch == 'branch':
                    latest['target']['branch'] = 'other'
                elif mismatch == 'source-renamed':
                    latest['source']['branch'] = 'renamed'
                elif mismatch == 'source-advanced':
                    latest['source']['head'] = 'new-head'
                repo.forge.change.side_effect = [pr, latest] if retry_branch else [latest, pr]

                def git(*args):
                    value = ''
                    if args[0] == 'rev-parse':
                        value = ('wrong-head' if mismatch == 'head' else 'head') if args[1] == 'local-head' else 'base'
                        if retry_branch and args[1] == 'local-head':
                            # The second fetch agrees with the latest SHA but
                            # the source changed after the retry was selected.
                            value = 'old-head' if repo.forge.change.call_count == 1 else latest['source']['head']
                    elif args[0] == 'ls-remote':
                        value = '' if mismatch == 'missing-base' else f'{"new-base" if mismatch == "base" else "base"}\t{args[-1]}\n'
                    return SimpleNamespace(stdout=value)

                repo.git.side_effect = git
                review = SimpleNamespace(manifest={}, repo=repo)
                with patch('pr_review.reviews.say'), self.assertRaises(ApiError) as error:
                    Review.snapshot(review, pr)
                self.assertEqual(error.exception.code, 'snapshot_changed')
                self.assertEqual(repo.forge.change.call_count, 2)
                if retry_branch:
                    self.assertIn('+refs/heads/feature:local-head',
                                  [c.args[-2] for c in repo.git.call_args_list if c.args[0] == 'fetch'])
                self.assertFalse(any(call.args[0] == 'worktree' for call in repo.git.call_args_list))
