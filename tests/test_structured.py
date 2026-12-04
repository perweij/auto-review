"""Provider failure messages from structured model calls."""
import unittest
from pathlib import Path
from types import SimpleNamespace

from pr_review.common import ApiError
from pr_review.structured import response

DIRECTORY = Path('/state/attempts/a1')
CLAUDE_LIMIT = {
    'type': 'result', 'subtype': 'success', 'is_error': True, 'api_error_status': 429, 'terminal_reason': 'api_error',
    'result': "You've hit your 5-hour limit · resets 11:10am (UTC) · out of usage credits"}


class ProviderFailureTest(unittest.TestCase):
    def failure(self, provider, events, returncode=1):
        with self.assertRaises(ApiError) as caught:
            response({'provider': provider}, SimpleNamespace(returncode=returncode, events=events), DIRECTORY)
        self.assertEqual('model_failed', caught.exception.code)
        return caught.exception

    def test_claude_usage_limit_names_the_limit_and_its_reset(self):
        error = self.failure('claude', [{'type': 'assistant'}, CLAUDE_LIMIT])
        self.assertEqual("Claude usage limit reached: You've hit your 5-hour limit · resets 11:10am (UTC) · "
                         f"out of usage credits. Resume after it resets; inspect {DIRECTORY}.", str(error))
        self.assertTrue(error.details['usage_limit'])

    def test_claude_error_result_with_a_successful_exit_is_explained(self):
        error = self.failure('claude', [CLAUDE_LIMIT], returncode=0)
        self.assertTrue(str(error).startswith('Claude usage limit reached: '))
        error = self.failure('claude', [{**CLAUDE_LIMIT, 'api_error_status': 500, 'result': 'API Error: 500 Internal error.'}])
        self.assertEqual(f'Claude failed: API Error: 500 Internal error. Inspect {DIRECTORY}.', str(error))
        self.assertNotIn('usage_limit', error.details)

    def test_codex_turn_failure_outranks_earlier_retried_errors(self):
        events = [{'type': 'error', 'message': 'Reconnecting... 1/5'},
                  {'type': 'turn.failed', 'error': {'message': "You've hit your usage limit. Try again at 3:04 PM."}}]
        error = self.failure('codex', events)
        self.assertEqual("Codex usage limit reached: You've hit your usage limit. Try again at 3:04 PM. "
                         f"Resume after it resets; inspect {DIRECTORY}.", str(error))
        error = self.failure('codex', [{'type': 'error', 'message': 'stream disconnected\n before completion'}])
        self.assertEqual(f'Codex failed: stream disconnected before completion. Inspect {DIRECTORY}.', str(error))

    def test_unexplained_failures_keep_the_generic_message(self):
        self.assertEqual(f'Provider failed; inspect {DIRECTORY}.', str(self.failure('claude', [])))
        self.assertEqual(f'Provider failed; inspect {DIRECTORY}.', str(self.failure('codex', [{'type': 'turn.failed'}])))
        self.assertEqual('Claude did not complete the operation.',
                         str(self.failure('claude', [{'type': 'result', 'subtype': 'error_max_turns', 'is_error': True}], 0)))

    def test_long_provider_text_is_bounded(self):
        error = self.failure('claude', [{**CLAUDE_LIMIT, 'api_error_status': 400, 'result': 'x' * 1000}])
        self.assertLess(len(str(error)), 400)


if __name__ == '__main__':
    unittest.main()
