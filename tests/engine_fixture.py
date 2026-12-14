"""Disposable Git fixture and scripted providers for the shared review engine.

The engine runs real subprocesses, private workspaces and real Git. Only the provider
CLIs are replaced: ``CandidateReview.command`` returns small shell scripts that act
as reviewers and synthesis. Scenarios are selected through environment variables so a
test can change behavior between resumes.
"""
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import unittest
from unittest.mock import patch

import test_owner
from pr_review import acceptance, owner_git, providers, review_engine, review_workspace
from pr_review.common import ApiError, now, read_json
from pr_review.owner_state import OwnerSession
from pr_review.processes import Cancelled, run as real_process

REAL_REVIEW_OWNER = acceptance.review_owner
REAL_REVIEW_ISSUE = acceptance.review_issue
KEYS = ['thread:T1', 'thread:T2']

# A reviewer. The body records the checkout and explicitly supplied context.
SLOT_SCRIPT = r'''
stage=$1; out=${2:-}
if [ -n "${SLOT_TIMES:-}" ]; then echo "start $stage $(date +%s.%N)" >> "$SLOT_TIMES"; fi
case " ${SLEEP_STAGES:-} " in *" $stage "*) sleep "${SLEEP_SECONDS:-1}" ;; esac
if [ -n "${SLOT_TIMES:-}" ]; then echo "end $stage $(date +%s.%N)" >> "$SLOT_TIMES"; fi
case " ${FAIL_STAGES:-} " in *" $stage "*) exit 7 ;; esac
case " ${EDIT_STAGES:-} " in *" $stage "*) echo hacked >> source.txt ;; esac
ctx=$(cat ../context/selected_feedback.json 2>/dev/null | tr -d '"\\\n' | head -c 40)
body="stage=$stage head=$(git rev-parse HEAD 2>/dev/null | head -c 12) source=$(tr '\n' , < source.txt) new=$(tr '\n' , < new.txt 2>/dev/null) context=$ctx root=$(ls .. 2>/dev/null | tr '\n' ,) files=$(ls ../context 2>/dev/null | tr '\n' ,)"
header="Reviewed comparison: $(git rev-parse HEAD^) $(git rev-parse HEAD)"
if [ "${BAD_COMPARISON:-}" = "$stage" ]; then header="Reviewed comparison: $(git rev-parse HEAD) $(git rev-parse HEAD^)"; fi
if [ -n "$out" ]; then printf '%s\n' "$header" > "$out"; printf '%s\n' "$body" >> "$out"; printf '%s\n' '{"type":"review.completed"}'
else printf '{"type":"result","subtype":"success","is_error":false,"result":"%s\\n%s"}\n' "$header" "$body"; fi
'''

# Synthesis. It runs in a fresh checkout of the candidate on the host.
SYNTH_SCRIPT = r'''
out=$1; style=$2; review_root=$3
cat > "${STDIN_COPY:-/dev/null}"
printf 'synthesis cwd=%s tmp=%s content=%s\n' "$(pwd)" "${TMPDIR:-}" "$(cat source.txt new.txt | tr '\n' ,)" >> "$MARKS"
env | cut -d= -f1 | sort > "${ENV_NAMES:-/dev/null}"
case "${MISBEHAVE:-}" in
  fail) exit 42 ;;
  edit) echo changed >> source.txt ;;
  assume) echo changed >> source.txt; git update-index --assume-unchanged source.txt ;;
  filter) echo changed >> source.txt; git config filter.hide.clean cat; printf 'source.txt filter=hide\n' > .gitattributes ;;
  untracked) echo generated > generated.out ;;
  live) echo live >> "$OWNER_WORKTREE/source.txt" ;;
  admin) git -C "$OWNER_WORKTREE" add new.txt ;;
  head) git commit -q --allow-empty -m moved ;;
esac
# Mock issue synthesis explicitly links fixture findings to the frozen ledger.
# Real providers receive the same file; malformed explicit test values are retained.
fixture_result="$TMPDIR/fixture-result.json"
python3 - "$RESULT_FILE" "$review_root" "$fixture_result" <<'PYCODE'
import json, pathlib, sys
value = json.load(open(sys.argv[1]))
root = pathlib.Path(sys.argv[2])
schema = json.load(open(root / 'prompts/synthesis.schema.json')) if (root / 'prompts/synthesis.schema.json').exists() else {}
if 'repair_basis' in schema.get('required', []) and 'repair_basis' not in value:
    keys = [o['item'] for o in value.get('outcomes', [])]
    feedback = json.load(open(root / 'context/selected_feedback.json'))
    quote = next((c['body'] for item in feedback if keys and item['key'] == keys[0] for c in item.get('comments', [])), '')
    value['repair_basis'] = [dict(blocker=f['id'], kind='feedback', reference=keys[0], source=quote,
                                  scenario=f['title'], impact=f['evidence'], reproducer=f['evidence']) for f in value.get('findings', [])
                             if isinstance(f, dict) and f.get('blocking') and keys]
if 'case_corrections' in schema.get('required', []):
    value.setdefault('case_corrections', [])
if 'escalations' in schema.get('required', []) and 'escalations' not in value:
    value['escalations'] = []
if 'requirements' in schema.get('required', []) and 'requirements' not in value:
    prior = json.load(open(root / 'context/requirement_history.json'))
    rows, dispositions = [], []
    for finding in value['findings']:
        if not finding['blocking']:
            continue
        key = next((k for k, item in prior.items() if item['expected'] == finding['title'] and item['status'] == 'open'), None)
        rows.append(dict(blockers=[finding['id']], expected=finding['title'], prior_id=key, relationship='continued' if key else 'new'))
    for key, item in prior.items():
        if item['status'] == 'open':
            status = 'open' if any(r['prior_id'] == key for r in rows) else 'resolved'
            dispositions.append(dict(finding_id=key, status=status, evidence='Fixture observation on current candidate', reason='Replayed fixture'))
    value.update(requirements=rows, previous_dispositions=dispositions)
if 'deferred_findings' in schema.get('required', []):
    value.setdefault('deferred_findings', [])
    assignment = json.load(open(root / 'context/review_assignment.json'))
    for basis in value['repair_basis']:
        for key, defect in assignment['defects'].items():
            if basis['scenario'] == defect['scenario']:
                basis.setdefault('target', key)
if 'related_examples' in schema.get('required', []):
    value.setdefault('related_examples', [])
if 'repeat_repair_basis' in schema.get('required', []) and 'repeat_repair_basis' not in value:
    plan = json.load(open(root / 'context/approved_specification.json'))['document']
    value['repeat_repair_basis'] = [dict(blocker=f['id'], clause=plan, input_clause=plan)
                                    for f in value['findings'] if f['blocking']]
if 'regression_basis' in schema.get('required', []):
    value.setdefault('regression_basis', [])
if 'finding_lineage' in schema.get('required', []) and 'finding_lineage' not in value:
    history = json.load(open(root / 'context/review_history.json'))
    prior = history['findings']
    links = {f['id']: next((key for key, old in prior.items() if old['observations'][-1]['finding']['id'] == f['id']), None) for f in value['findings']}
    value['finding_lineage'] = [{'local_id': key, 'prior_id': previous} for key, previous in links.items()]
    value['previous_dispositions'] = []
    for key, old in prior.items():
        current = next((f for f in value['findings'] if links[f['id']] == key and f['blocking']), None)
        if old['status'] == 'open' and old['blocking'] or current:
            value['previous_dispositions'].append({'finding_id': key, 'status': 'open' if current else 'resolved', 'reason': 'Fixture checked current candidate', 'evidence': current['evidence'] if current else 'Repair verified'})
json.dump(value, open(sys.argv[3], 'w'))
PYCODE
if [ "$style" = claude ]; then
  python3 -c 'import json,sys; print(json.dumps({"type":"result","subtype":"success","is_error":False,"structured_output":json.load(open(sys.argv[1]))}))' "$fixture_result"
else
  if [ -s "$RESULT_FILE" ]; then cp "$fixture_result" "$out"; else : > "$out"; fi
  printf '%s\n' '{"type":"turn.completed"}'
fi
'''


def finding(identifier='F1', *, blocking=False, source='both', validity='CONFIRMED', severity='Medium'):
    return {'id': identifier, 'title': f'Finding {identifier}', 'severity': severity, 'validity': validity,
            'source': source, 'evidence': f'file.py:1 evidence {identifier}', 'blocking': blocking,
            'body_md': f'Details of {identifier}'}


class ScriptedProviders:
    """Mixin: scripted providers, provider-private homes and observation helpers.

    The host class supplies ``self.base`` (an ``OwnerTest`` fixture), ``self.keys``
    and ``self.workspace_name`` and calls ``install_providers()`` from ``setUp``.
    """
    SLOTS = [{'id': 'reviewer-1', 'provider': 'claude', 'model': 'opus', 'effort': 'high'},
             {'id': 'reviewer-2', 'provider': 'codex', 'model': 'gpt-6.1-sol', 'effort': 'high'}]
    SYNTHESIS = {'provider': 'codex', 'model': 'gpt-6.1-sol', 'effort': 'high'}

    def install_providers(self):
        self.root = Path(self.base.root)
        for name in ('provider-home/.claude', 'provider-home/.codex', 'provider-home/.config'):
            (self.root / name).mkdir(parents=True, exist_ok=True)
        self.marks, self.result_file = self.root / 'marks.log', self.root / 'synthesis-result.json'
        self.stdin_copy, self.env_names = self.root / 'stdin-copy.txt', self.root / 'env-names.txt'
        self.versions = {'claude': 'claude 1.0', 'codex': 'codex 1.0'}
        env = patch.dict(os.environ, {
            'HOME': str(self.root / 'provider-home'), 'CODEX_HOME': str(self.root / 'provider-home/.codex'),
            'CLAUDE_CONFIG_DIR': str(self.root / 'provider-home/.claude'),
            'XDG_CONFIG_HOME': str(self.root / 'provider-home/.config'),
            'MARKS': str(self.marks), 'RESULT_FILE': str(self.result_file), 'STDIN_COPY': str(self.stdin_copy),
            'ENV_NAMES': str(self.env_names), 'EXAMPLE_API_SECRET_TOKEN': 'must-not-reach-a-provider'})
        env.start()
        self.addCleanup(env.stop)
        patcher = patch('pr_review.review_workspace.tool_version', side_effect=lambda provider: self.versions[provider])
        patcher.start()
        self.addCleanup(patcher.stop)
        for name, real in (('review_owner', REAL_REVIEW_OWNER), ('review_issue', REAL_REVIEW_ISSUE)):
            patcher = patch(f'pr_review.acceptance.{name}', new=real)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch.object(review_workspace.CandidateReview, 'command', lambda run, stage: self.command(run, stage))
        patcher.start()
        self.addCleanup(patcher.stop)

    def configure(self, slots, synthesis, tests='focused'):
        self.batch['settings']['final_review'] = {'reviewer_slots': json.loads(json.dumps(slots)),
                                                  'synthesis': dict(synthesis), 'synthesis_tests': tests}
        self.session.save(self.state)

    def single_reviewer(self):
        """One slot matching synthesis: the direct path, with no bubblewrap."""
        self.configure([{'id': 'reviewer-1', **self.SYNTHESIS}], self.SYNTHESIS)

    def case(self, identifier='c1'):
        return {'id': identifier, 'scenario': 'Scenario', 'expected': 'Expected', 'basis': 'Basis', 'intent': 'change'}

    # ---- scripted providers ----------------------------------------------------------------------
    def command(self, run, stage):
        slot = review_engine.slot_of(run, stage)
        if slot:
            # A Codex reviewer writes its report to the output path; a Claude reviewer prints a result event.
            output = str(run.path / 'reviews' / f'{stage}.md.tmp') if providers.provider_for(run.settings, stage) == 'codex' else ''
            argv = ['/bin/sh', '-c', SLOT_SCRIPT, 'slot', stage, output]
            # Model and effort belong to the command identity, as in a real argv.
            return argv + [f'--model={slot["model"]}', f'--effort={slot["effort"]}']
        choice = run.settings['processing']
        return ['/bin/sh', '-c', SYNTH_SCRIPT, 'synthesis', str(run.stage_dir('synthesis') / 'result.json'),
                choice['provider'], str(run.path), f'--model={choice["model"]}', f'--effort={choice["effort"]}']

    def verdict(self, assessment='passed', findings=(), questions=(), outcomes=None, cases=None, summary='Assessment summary'):
        required = getattr(self, 'data', {}).get('verification_cases', [])
        self.result_file.write_text(json.dumps({
            'assessment': assessment, 'summary': summary, 'checks': ['ran a focused check'],
            'findings': list(findings), 'questions': list(questions),
            'outcomes': [{'item': k, 'status': 'fixed', 'evidence': 'verified'} for k in self.keys] if outcomes is None else outcomes,
            'case_results': [{'id': c['id'], 'status': 'tested', 'evidence': 'ran it'} for c in required] if cases is None else cases}))

    # ---- observations -------------------------------------------------------------------------------
    def candidate_sha(self):
        return owner_git.review_commit(self.session, self.batch['checkpoint']['tree'], self.batch['baseline'])['sha']

    def workspace(self):
        return self.session.path / 'review-engine' / self.candidate_sha() / self.workspace_name

    def commands(self):
        return read_json(self.workspace() / 'logs/commands.json', [])

    def counts(self):
        counted = {}
        for entry in self.commands():
            counted[entry['stage']] = counted.get(entry['stage'], 0) + 1
        return counted

    def manifest(self):
        return read_json(self.workspace() / 'manifest.json')

    def reran(self, action):
        """The stages that ran while ``action`` executed."""
        before = self.counts()
        action()
        after = self.counts()
        return {stage for stage in after if after[stage] != before.get(stage, 0)}

    def marks_text(self):
        return self.marks.read_text() if self.marks.exists() else ''

    def failing_process(self, stage, error):
        """A runner that raises ``error`` for ``stage`` and otherwise runs the real process."""
        def runner(argv, **kwargs):
            if kwargs.get('stage') == stage:
                raise error
            return real_process(argv, **kwargs)
        return patch('pr_review.review_workspace.process', side_effect=runner)


class EngineFixture(ScriptedProviders, unittest.TestCase):
    """Owner session and an uncommitted candidate reviewed through the Owner adapter."""
    keys = KEYS
    workspace_name = 'owner-final'

    def setUp(self):
        self.base = test_owner.OwnerTest()
        self.base.setUp()
        self.addCleanup(self.base.doCleanups)
        self.install_providers()
        self.session = OwnerSession({'session': self.base.path})
        self.state = self.session.load()
        owner_git.prepare(self.session, self.state)
        self.worktree = Path(self.state['worktree'])
        self.data = {'feedback': [], 'verification_cases': [], 'completed_tasks': [], 'scope': 'Review the combined diff.',
                     'approved_issue_plan': None}
        os.environ['OWNER_WORKTREE'] = str(self.worktree)
        self.candidate()
        self.configure(self.SLOTS, self.SYNTHESIS)
        self.verdict()

    def candidate(self, content='feature\nlocal edit\n', extra='new file\n'):
        """An uncommitted modification and an untracked file: a tree no commit contains."""
        (self.worktree / 'source.txt').write_text(content)
        (self.worktree / 'new.txt').write_text(extra)
        baseline = self.base.git('rev-parse', 'HEAD', cwd=self.worktree)
        state = self.session.load()
        self.batch = {'id': f'batch-{len(state["batches"])}', 'created_at': now(), 'baseline': baseline,
                      'remote_head': state['metadata']['headRefOid'], 'baseline_ref': owner_git.pin_commit(self.session, baseline),
                      'items': list(KEYS), 'fingerprints': {}, 'settings': json.loads(json.dumps(state['settings'])),
                      'checkpoint': owner_git.checkpoint(self.session, state, 'fixture'), 'tasks': [],
                      'git_admin': owner_git.admin(self.session, state), 'verify_only': False, 'plans': [],
                      'attempts': [], 'repairs': 0, 'status': 'reviewing', 'review_engine': 1}
        state['batches'].append(self.batch)
        self.session.save(state)
        self.state = self.session.load()
        self.batch = self.state['batches'][-1]
        self.data['feedback'] = self.session.items(self.state, KEYS)

    def adapter(self):
        return acceptance.OwnerAdapter(self.session, self.state, self.batch, KEYS, self.data)

    def review(self):
        self.state = self.session.load()
        self.batch = next(b for b in self.state['batches'] if b['id'] == self.batch['id'])
        self.data['feedback'] = self.session.items(self.state, KEYS)
        return acceptance.execute(self.session, self.state, self.batch, self.adapter(), role='final_review')
