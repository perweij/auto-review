"""Issue coordination around a persistent implementation harness and guarded publication."""
import copy
from contextlib import ExitStack, nullcontext
import json
from pathlib import Path
import re
import uuid

from . import issue_inbox, operations, usage
from .common import ApiError, atomic_json, command, digest, git, locked, now, read_json, state_root
from .repository import Repository, normalize_remote, repository_name
from . import settings, owner_state, owner_git, owner_fixes, owner_import, owner_publication, owner_completion, issue_harness
from .owner_completion import execution_complete
from .issue_eligibility import collect_eligibility_facts, evaluate_eligibility, EligibilityPolicy
from .issue_planning import assess_issue, planning_policy_digest
from . import issue_resources, specification, review_history, issue_settings
from .issue_writes import Writes, comment_marker
from .events import emit


def resolve(request):
    cwd = Path(request.get('cwd', '.')).resolve()
    identity = request.get('repository')
    if not identity:
        remotes = git(['config', '--get-regexp', r'^remote\..*\.url$'], cwd=cwd).stdout
        names = {normalize_remote(line.split(None, 1)[1]) for line in remotes.splitlines()}
        names.discard('')
        if len(names) != 1:
            raise ApiError('invalid_request', 'Choose a repository with -R.')
        identity = names.pop()
    return Repository.resolve(request.get('pr') or request.get('issue'), repository_name(identity), cwd, request.get("forge"))


def issue_write_adapter(state=None):
    from .forge import adapter, restore
    return adapter(restore(state).forge if state and state.get('repository') else 'github').issue_writes


def semantic_comment(comment, state=None):
    return issue_write_adapter(state).semantic_comment(comment)


def matches_receipt(comment, receipt, state=None):
    return issue_write_adapter(state).matches_receipt(comment, receipt)


def approval_revision(comment, state):
    """Parse only the initiator's standalone command; acceptance also checks time."""
    if issue_write_adapter(state).actor(comment).lower() != state['viewer'].lower():
        return None
    text = (comment.get('body') or '').strip()
    for action in state.get('actions', {}).values():
        if action.get('approval') and action.get('receipt') and matches_receipt(comment, action['receipt'], state):
            text = action['body']
            break
    match = re.fullmatch(r'/fix-issue approve ([1-9][0-9]*)', text)
    return match.group(1) if match else None


def semantic_comments(comments, state):
    # Only exact receipted publications and standalone approvals are excluded.
    receipts = {issue_write_adapter(state).receipt_id(a['receipt']): a['receipt'] for a in state.get('actions', {}).values()
                if a.get('receipt') and 'body' in a}
    return [semantic_comment(c, state) for c in comments
            if not (c.get('id') in receipts and matches_receipt(c, receipts[c['id']], state))
            and approval_revision(c, state) is None]


def input_digest(facts, state):
    return digest([facts['issue']['title'], facts['issue']['body'], semantic_comments(facts['comments'], state)])


def approval_comment(comment, state):
    return (approval_revision(comment, state) == str(state['plan']['revision'])
            and comment.get('created_at', '') >= state['plan']['published_at'])


def configuration_identity(configuration):
    """Execution choices, excluding named provenance and resource limits."""
    from .cli_settings import effective
    return effective(settings.validate(configuration))


def planning_identity(facts, state, feedback, configuration, *, legacy=False, configured=False):
    # Attaching a PR with no discussion adds empty endpoint lists, not input.
    if not legacy and not any(feedback or []):
        feedback = []
    identity = [input_digest(facts, state), feedback]
    if legacy or configured:
        identity.append(configuration if legacy else configuration_identity(configuration))
    version = state.get('planning_review_version', 1)
    identity += [facts['base'], planning_policy_digest(1 if configuration.get('planning_review') else version)]
    if configuration.get('planning_review'):
        from .planning_review import policy_digest
        identity.append(policy_digest(version))
    if state.get('planning_rerun'):
        identity.append(state['planning_rerun']['id'])
    if state.get('reassessment_generation'):
        identity.append(state['reassessment_generation'])
    return digest(identity)


def required_batches(data):
    """Keep stale execution blocking until newer work verifies every item."""
    latest = {key: batch for batch in data['batches'] for key in owner_state.active_feedback_keys(batch)}
    feedback = {i['key']: i for i in data.get('feedback', []) if not i.get('missing')}
    for batch in data['batches']:
        keys = owner_state.active_feedback_keys(batch)
        if (batch.get('discussion_stale') and keys
                and execution_complete(batch, current_discussion=False)
                and all(latest[key] is not batch and execution_complete(latest[key])
                        and key in latest[key].get('verified_items', [])
                        and key in feedback
                        and latest[key].get('verified_fingerprints', {}).get(key) == feedback[key]['fingerprint']
                        and latest[key].get('verified_base')
                        and latest[key].get('verified_base') == data.get('metadata', {}).get('baseRefOid')
                        for key in keys)):
            continue
        yield batch


def check_owner_execution(owner, data):
    """Caller holds execution_lock; commit progress alone cannot authorize writes."""
    if any(not execution_complete(batch) for batch in required_batches(data)):
        raise ApiError('needs_attention', 'Owner verification or commit execution needs attention.', owner=str(owner.path))
    owner_git.validate(owner, data)
    owner_git.clean(owner, data)


def check_owner_publication(data, *, allow_staged=False):
    """Required replies survive retries; old absent attempts remain history."""
    published = {r['id'] for r in data['replies'] if r['status'] == 'published'}
    if any(a['status'] in ('submitting', 'ambiguous') for a in data['actions']):
        raise ApiError('needs_attention', 'Uncertain replies require recovery in Owner.')
    if any(a['status'] == 'unsent' and a['reply'] not in published for a in data['actions']):
        raise ApiError('needs_attention', 'Recovered unsent replies require inspection in Owner.')
    completed = {(r.get('batch'), r['source']) for r in data['replies'] if r['status'] == 'published'}
    for batch in data['batches']:
        for issue in batch.get('reply_issues', []):
            if (batch['id'], issue['item']) not in completed:
                raise ApiError('needs_attention', issue['reason'])
    for reply in data['replies']:
        if reply['status'] == 'published':
            continue
        if reply.get('needs_attention'):
            raise ApiError('needs_attention', reply['needs_attention'])
        if reply['status'] == 'staged' and not reply.get('automatic'):
            raise ApiError('needs_attention', 'Manual staged replies require explicit Owner publication.')
        if reply.get('automatic') and (reply['status'] != 'staged' or not allow_staged):
            raise ApiError('needs_attention', 'Automatic replies require publication or inspection in Owner.')


class Workflow:
    def __init__(self, request, repo, facts):
        self.request, self.repo = request, repo
        number = facts['issue']['number']
        self.path = issue_inbox.directory(state_root(), repo.project, str(repo.common)) / f'issue-{number}'
        self.file = self.path / 'session.json'
        self.state = read_json(self.file)
        self.new_session = not self.state
        if not self.state:
            self.state = {'kind': 'issue', 'format_version': 1, 'sequence': 0, 'id': uuid.uuid4().hex,
                          'issue': number, 'repository': repo.identity, 'forge_project': repo.project.saved(), 'git_common_dir': str(repo.common),
                          'forge_account': facts.get('forge_account'), 'viewer': facts['viewer'], 'phase': 'intake', 'actions': {}, 'allowed_heads': [],
                          'title': facts['issue']['title'], 'created_at': now(), 'budget_scope': 'planning-and-execution', 'execution_trace_version': 2,
                          'planning_review_version': 3}
        from .forge import restore, check_account
        if facts.get('forge_account'):
            check_account(self.state.get('forge_account'), facts['forge_account'], self.state['viewer'])
        elif (self.state.get('forge_account') or {}).get('id'):
            raise ApiError('account_changed', 'Stable account identity is unavailable.')
        restore(self.state, request.get('forge'))
        if self.state.get('format_version') != 1 or self.state.get('git_common_dir') != str(repo.common):
            raise ApiError('invalid_session', 'Unsupported issue state or repository identity.')
        if self.state['viewer'].lower() != facts['viewer'].lower():
            raise ApiError('wrong_user', 'Resume using the GitHub account that initiated this workflow.')
        if request.get('pr') and not self.state.get('pr'):
            self.state['pr'] = request['pr']
        self.facts = facts
        self.writes = Writes(repo, self.state, self.save, self.guard, self.check_account)
        if request.get("command") == "issue-run":
            self.writes.ensure_supported()

    def save(self):
        self.state['sequence'] += 1
        atomic_json(self.file, self.state)

    def result(self, outcome, code=0, next_action='none', **extra):
        self.state['next_action'] = next_action
        self.save()
        return {'outcome': outcome, 'exit_code': code, 'phase': self.state['phase'],
                'issue_url': self.repo.forge.url(self.repo.project, self.state['issue'], 'issue'),
                'pr_url': self.repo.forge.url(self.repo.project, self.state['pr']) if self.state.get('pr') else None,
                'session': str(self.path), 'worktree': self.state.get('worktree'), 'next_action': next_action,
                # Keep the checked facts/snapshot intact, but report the current
                # action rather than the action saved before this invocation.
                'eligibility': {**self.eligibility, 'next_action': next_action},
                'usage': usage.summary(self.path),
                'execution': {'version': 1, 'engine': self.state.get('execution_engine'), 'resources': self.state.get('resources', {})}, **self.state.get('review_progress', {}), **extra}

    def check_account(self):
        from .forge import check_account
        current = self.repo.forge.issues.account(self.repo)
        check_account(self.state.get('forge_account'), current, self.state['viewer'])

    def guard(self):
        target = {'issue': self.state['issue']}
        if self.state.get('pr'):
            target['pr'] = self.state['pr']
        facts = collect_eligibility_facts(target, self.repo)
        from .forge import check_account
        if facts.get('forge_account'):
            check_account(self.state.get('forge_account'), facts['forge_account'], self.state['viewer'])
        elif facts.get('complete') and ((self.state.get('forge_account') or {}).get('id') is not None
                or (facts.get('viewer') or '').lower() != self.state['viewer'].lower()):
            raise ApiError('account_changed', 'Issue workflow account changed.')
        facts['workflow'] = self.state if self.file.exists() else None
        eligibility = evaluate_eligibility(facts, EligibilityPolicy(self.request.get('force', False)))
        self.eligibility = eligibility
        if eligibility['eligibility'] != 'eligible':
            raise ApiError('preflight_failed', 'Eligibility changed; inspect checks.', checks=eligibility['checks'])
        self.facts = facts
        if self.state.get('phase') in ('approved', 'working') and facts['base'] != self.state.get('assessed_base'):
            self.state['base_movement'] = {'assessed': self.state.get('assessed_base'), 'observed': facts['base']}
            self.save()
        if self.state.get('phase') in ('approved', 'working') and self.state.get('approved_input'):
            if input_digest(facts, self.state) != self.state['approved_input']:
                raise ApiError('stale_discussion', 'Issue requirements changed during execution; resume to reassess them before publication.')
            if not self.request.get('yolo') and not any(approval_comment(c, self.state) for c in facts['comments']):
                raise ApiError('stale_approval', 'Approval was removed or changed; approve the current plan again.')
        return facts

    def base_movement_notice(self):
        movement = self.state.get('base_movement')
        if not movement:
            return ''
        return (f"The base branch advanced from {movement['assessed']} to {movement['observed']} during execution. "
                "Work was retained against its recorded snapshot; this run does not establish integration "
                "with the newer base. Check current CI and mergeability before merging.")

    def notify_owner_pause(self, batch, failure):
        """Publish an actionable status, not a new requirement or approval request."""
        if failure['next_action'] == 'retry':
            guidance = 'Automation could not complete execution. A later invocation can retry after the reported limitation is resolved.'
        else:
            guidance = ('Automation needs maintainer attention for the reported technical failure. '
                        'This is not a requirement question; automatic continuation is blocked.')
        body = (f'## fix-issue paused: {failure["stage"]}\n\n'
                + (f'Task: `{failure["task"]}`\n\n' if failure.get('task') else '')
                + failure['summary'] + '\n\n'
                + '\n'.join('- ' + reason for reason in failure['blocking'])
                + '\n\n' + guidance
                + '\n\nThis is an execution stop, not a request for plan approval.')
        # Attempt paths are local diagnostics, not public identifiers. A retry of
        # the same saved stop must reconcile its receipt instead of posting again.
        key = 'owner-pause:' + digest([batch['id'], body])
        try:
            self.writes.comment(body, key)
        except ApiError as exc:
            raise ApiError(exc.code, str(exc), **{**exc.details, 'owner_failure': failure}) from exc

    def clean(self, path, expected):
        if self.repo.git('status', '--porcelain', '--untracked-files=all', cwd=path).stdout or self.repo.git('rev-parse', 'HEAD', cwd=path).stdout.strip() != expected:
            raise ApiError('workspace_changed', 'Managed planning/bootstrap worktree changed; inspect retained files.')

    def workspace(self):
        state = self.state
        if not state.get('planning_worktree'):
            state['planning_worktree'] = str(self.path.parent / ('worktree-' + state['id']))
            state['planning_base'] = self.facts['head'] or self.facts['base']
            self.save()
        path = Path(state['planning_worktree'])
        if not path.exists():
            self.repo.git('worktree', 'add', '--detach', str(path), state['planning_base'])
        common = self.repo.git('rev-parse', '--path-format=absolute', '--git-common-dir', cwd=path).stdout.strip()
        if common != str(self.repo.common):
            raise ApiError('workspace_changed', 'Planning worktree belongs to another repository.')
        if state.get('bootstrap_intent') and not state.get('bootstrap_sha'):
            head = self.repo.git('rev-parse', 'HEAD', cwd=path).stdout.strip()
            parent = state['bootstrap_intent']['parent']
            if head != parent:
                if (self.repo.git('show', '-s', '--format=%P', head).stdout.strip() != parent
                        or self.repo.git('rev-parse', head + '^{tree}').stdout != self.repo.git('rev-parse', parent + '^{tree}').stdout
                        or self.repo.git('show', '-s', '--format=%B', head).stdout.strip() != state['bootstrap_intent']['message']):
                    raise ApiError('workspace_changed', 'Interrupted bootstrap commit needs inspection.')
                state['bootstrap_sha'] = head
                state['planning_head'] = head
                if head not in state['allowed_heads']:
                    state['allowed_heads'].append(head)
                self.save()
        self.clean(path, state.get('planning_head', state.get('bootstrap_sha', state['planning_base'])))
        return path

    def specification_path(self, revision):
        return self.path / 'specifications' / f'revision-{revision}.md'

    def plan_comment(self, revision, document, published=False):
        """Approval comment. With ``published`` return only the text added around the document."""
        body = (f'## Plan revision {revision}\n\n{document}\n\nApprove with `/fix-issue approve {revision}` '
                f'or `fix-issue -i {self.state["issue"]} --approve {revision}`.')
        if published:
            return '@' + self.state['viewer'] + '\n\n' + body + '\n\n' + comment_marker(self.state['id'], 'plan:' + str(revision))
        return body

    def document(self, plan=None):
        """The verified canonical document and locator of a plan revision.

        Plans saved before canonical documents existed are materialized from their
        exact approved ``body``; nothing is strengthened or rewritten.
        """
        plan = plan or self.state['plan']
        key = str(plan['revision'])
        records = self.state.setdefault('specifications', {})
        current = specification.description(plan['body'])
        if current['digest'] != plan.get('digest', current['digest']):
            raise ApiError('specification_modified', 'The saved plan no longer matches its approved digest; approve a new revision.')
        record = records.get(key)
        if record is None:
            path = self.specification_path(plan['revision'])
            specification.write(path, plan['body'])
            record = records[key] = specification.locator(plan['revision'], path, current, origin='saved-plan')
            self.save()
        elif record['digest'] != current['digest']:
            raise ApiError('specification_modified', 'The saved plan differs from its canonical document; approve a new revision.')
        return specification.read(record['path'], record), record

    def plan(self):
        self.writes.reconcile()
        state, facts = self.state, self.facts
        feedback = self.feedback_context() if state.get('pr') else []
        rerun = state.get('review_rerun')
        if rerun and rerun['status'] == 'pending' and rerun.get('input') != input_digest(facts, state):
            rerun.update(status='superseded', reason='Issue requirements changed; normal assessment and verification apply.')
            self.save()
        # Adopt pending blockers from sessions created before generations existed.
        if state.get('execution_blockers') and 'reassessment_generation' not in state:
            state['reassessment_generation'] = 1
            self.save()
        current = planning_identity(facts, state, feedback, state['configuration'])
        changed = current != state.get('input_digest') or facts['base'] != state.get('assessed_base')
        if changed or not state.get('assessment'):
            self.prepare_terminal_models()
            path = self.workspace()
            desired = facts['head'] or facts['base']
            if self.repo.git('rev-parse', 'HEAD', cwd=path).stdout.strip() != desired:
                # Implementation uses Owner's separate worktree. This clean,
                # read-only planning checkout follows the current recorded head.
                if state.get('pr') or not state.get('bootstrap_intent'):
                    self.repo.git('checkout', '--detach', desired, cwd=path)
                    state['planning_head'] = desired
                    if not state.get('bootstrap_intent'):
                        state['planning_base'] = desired
                    self.save()
            context = {'issue': facts['issue'], 'comments': semantic_comments(facts['comments'], state), 'previous_plan': state.get('plan'),
                       'execution_blockers': state.get('execution_blockers', []), 'pr_feedback': feedback}
            previous = state.get('assessment') or {}
            if state.get('planning_review_version', 1) >= 3 and previous.get('decision') == 'questions':
                # Our published questions are excluded from semantic comments. Keep their meaning for replies.
                context['previous_questions'] = previous['questions']
            scope_identity = digest([input_digest(facts, state), feedback, facts['base']])
            intent = state.get('planning_rerun')
            if intent and intent.get('status') == 'pending':
                if intent.get('scope') != scope_identity:
                    intent['status'] = 'superseded'
                elif state.get('assessment_scope') == scope_identity and state.get('assessment_context'):
                    context = copy.deepcopy(state['assessment_context'])
            before = self.repo.git('rev-parse', 'HEAD', cwd=path).stdout.strip()
            configuration = {**state['configuration']}
            configuration['_planning_review_version'] = state.get('planning_review_version', 1)
            # Use durable intake evidence so an interrupted first assessment can resume.
            # Keep this flag out of planning_identity: saving an assessment must not trigger another.
            configuration['_initial_planning'] = not (previous or state.get('plan') or state.get('pr')
                or facts.get('pr') or state.get('owner') or state.get('execution_blockers'))
            rerun = state.get('planning_rerun')
            if rerun and rerun['status'] == 'pending':
                configuration['_planning_rerun'] = rerun
            choices = [configuration.get('planning') or configuration.get('processing') or
                       {'provider': configuration.get('processing_provider', 'claude')}]
            if configuration.get('planning_review'):
                choices += [configuration['planning_review'], configuration.get('planning_synthesis') or choices[0]]
            scope = (issue_resources.execution(state, self.save, self.request,
                       provider_scope=sorted({c['provider'] for c in choices}))
                     if state.get('budget_scope') == 'planning-and-execution' else nullcontext())
            with scope:
                assessment = assess_issue(context, configuration, self.path / 'assessments', path,
                                          state.get('assessment'), self.request.get('trusted_snapshot'))
            if rerun and rerun['status'] == 'pending':
                rerun['status'] = 'complete'
            self.clean(path, before)
            state.pop('base_movement', None)
            state.update(assessment=assessment, assessment_context=copy.deepcopy(context), assessment_scope=scope_identity,
                         assessment_configuration=copy.deepcopy(state['configuration']),
                         input_digest=current, assessed_base=facts['base'])
            self.save()
        from . import session_trace
        planning_trace = session_trace.marked('planning_result')
        if planning_trace:
            state['trace_assessment'] = planning_trace
        assessment = state['assessment']
        if state.get('applied_assessment') != current:
            # Replacement assessments may publish before selecting their next
            # phase. Leave execution first so its old approval cannot block them.
            state['phase'] = 'intake'
            self.save()
            decision = assessment['decision']
            if decision == 'questions':
                round_nr = state.get('question_round', 0) + 1
                body = '\n\n'.join(f'**Q{round_nr}.{i + 1}** {q}' for i, q in enumerate(assessment['questions']))
                self.writes.comment(body, 'questions:' + current)
                state.update(question_round=round_nr, phase='waiting', waiting='answers')
                state.pop('approval', None)
            elif decision == 'plan':
                revision = state.get('plan', {}).get('revision', 0) + 1
                body = specification.render(assessment['plan'], assessment['acceptance'])
                # Never truncate: refuse before any state or document is written.
                specification.check_size(body, wrapper=self.plan_comment(revision, '', published=True))
                stored = specification.write(self.specification_path(revision), body)
                state.setdefault('specifications', {})[str(revision)] = specification.locator(
                    revision, self.specification_path(revision), stored, origin='planner')
                state['plan'] = {'revision': revision, 'body': body, 'text': assessment['plan'], 'acceptance': assessment['acceptance'],
                                 'digest': stored['digest'], 'published_at': now()}
                state.update(phase='waiting', waiting='approval')
                state.pop('approval', None)
                self.save()
            elif decision in ('no_change', 'unsuitable'):
                self.writes.comment(assessment['summary'], decision + ':' + current)
                state.update(phase='complete' if decision == 'no_change' else 'blocked', waiting=decision)
            elif not state.get('plan'):
                raise ApiError('invalid_result', 'Cannot continue without a plan.')
            else:
                state.update(phase='waiting', waiting='approval')
            state['applied_assessment'] = current
            self.save()
        if assessment['decision'] in ('no_change', 'unsuitable'):
            # Restore terminal decisions in sessions whose phase was overwritten
            # by the former error handler. An older plan must not resume.
            decision = assessment['decision']
            state.update(phase='complete' if decision == 'no_change' else 'blocked', waiting=decision)
            self.save()
            return False
        if state.get('plan'):
            plan = state['plan']
            # The approval comment shows the verified canonical document, never a second copy.
            document, _ = self.document()
            receipt = self.writes.comment(self.plan_comment(plan['revision'], document), 'plan:' + str(plan['revision']))
            plan['published_at'] = receipt['created_at']
            self.save()
        if state['phase'] in ('complete', 'blocked'):
            return False
        if state.get('waiting') == 'answers':
            return False
        if self.request.get('plan_only'):
            # A matching approval can already exist on GitHub. Planning never consumes it.
            state.update(phase='waiting', waiting='approval')
            return False
        if ('expected_session' in self.request and
                (self.request.get('expected_revision'), self.request.get('expected_digest')) !=
                (state['plan']['revision'], state['plan']['digest'])):
            # Live reassessment may have published a replacement during this invocation.
            raise ApiError('stale_approval', 'The specification changed. Review the new published revision.')
        if self.request.get('approve') is not None:
            if self.request['approve'] != state['plan']['revision']:
                raise ApiError('stale_approval', 'Approve the current published revision.')
            self.writes.comment('/fix-issue approve ' + str(self.request['approve']), 'approve:' + str(self.request['approve']), approval=True)
        self.guard()
        approved = next((c for c in self.facts['comments'] if approval_comment(c, state)), None)
        if not approved and not self.request.get('yolo'):
            state.update(phase='waiting', waiting='approval')
            return False
        self.document()
        state['approval'] = {'revision': state['plan']['revision'], 'digest': state['plan']['digest'],
                             'receipt': approved, 'yolo': bool(not approved), 'at': now()}
        state['approved_input'] = input_digest(facts, state)
        state.update(phase='approved', waiting=None)
        session_trace.decision('approved', sources=[state.get('trace_assessment')], key=state['plan']['digest'])
        self.save()
        return True

    def desired_owner_settings(self, data):
        """Project bootstrap's choices before quota checks or Owner mutation."""
        desired = data['settings']
        if self.state.get('owner_settings') and (self.request.get('_cli_config')
                or self.request.get('settings_file') or not data.get('issue_workflow')):
            desired = self.state['owner_settings']
        if settings.explicit_reviewer_flags(self.request):
            desired = {**desired, 'final_review': settings.final_review_from(self.state['configuration'])}
        return owner_state.validate_settings(desired)

    def execution_providers(self):
        path = self.state.get('owner')
        number = self.state.get('pr') or (self.facts.get('pr') or {}).get('number')
        if not path and number:
            matches = owner_state.discover({'cwd': str(self.repo.cwd),
                'repository': self.repo.identity, 'pr': number})['sessions']
            if matches:
                path = matches[0]['session']
        if path:
            owner = owner_state.OwnerSession({'session': path})
            with locked(owner.execution_lock):
                data = owner.load()
        else:
            data = {'settings': owner_state.default_settings({'defaults': self.state['configuration']})}
        settings = self.desired_owner_settings(data)
        current = next((b for b in reversed(data.get('batches', [])) if b.get('execution_kind') == 'issue_harness'
                        and not execution_complete(b, current_discussion=False)), None)
        if current:
            settings = {**settings, 'recovery': current.get('supervisor_choice', {})}
        return issue_resources.providers({**self.state, 'owner_settings': settings})

    def bootstrap(self):
        state = self.state
        if not state.get('remote_branch'):
            pr = (self.facts.get('normalized') or self.repo.forge.issues.normalize(self.facts)).get('pr')
            state.update(base_branch=self.facts['base_branch'],
                         remote_branch=pr['source_branch'] if pr else f'fix-issue/{state["issue"]}-{state["id"][:10]}',
                         remote_head=self.facts.get('head'))
            if pr:
                state.update(pr=pr['number'], managed=True, allowed_heads=[self.facts['head']])
            self.save()
        if state.get('pr') and not state.get('managed'):
            state.update(managed=True, allowed_heads=[self.facts['head']])
            self.save()
        if not state.get('pr'):
            path = self.workspace()
            if not state.get('bootstrap_sha'):
                state.setdefault('bootstrap_intent', {'parent': state['planning_base'], 'message': f'Initialize fix for issue #{state["issue"]}\n\nWorkflow: {state["id"]}'})
                self.save()
                # A prior interrupted commit is recovered by exact parent/tree/message.
                parent = state['bootstrap_intent']['parent']
                head = self.repo.git('rev-parse', 'HEAD', cwd=path).stdout.strip()
                if head == parent:
                    command(['git', 'commit', '--allow-empty', '--file', '-', '--no-edit'], cwd=path,
                            input_text=state['bootstrap_intent']['message'], timeout=120)
                    head = self.repo.git('rev-parse', 'HEAD', cwd=path).stdout.strip()
                if self.repo.git('show', '-s', '--format=%P', head).stdout.strip() != parent or self.repo.git('rev-parse', head + '^{tree}').stdout != self.repo.git('rev-parse', parent + '^{tree}').stdout:
                    raise ApiError('workspace_changed', 'Bootstrap hook or another writer changed the commit.')
                if self.repo.git('show', '-s', '--format=%B', head).stdout.strip() != state['bootstrap_intent']['message']:
                    raise ApiError('workspace_changed', 'Bootstrap message changed; inspect the commit.')
                state['bootstrap_sha'] = head
                state['planning_head'] = head
                state['allowed_heads'].append(head)
                self.save()
            self.writes.push(state['bootstrap_sha'], None, path)
            self.writes.create_pr()
        self.guard()
        opened = owner_state.open_session({'cwd': str(self.repo.cwd), 'repository': self.repo.identity, 'pr': state['pr'], 'defaults': state['configuration']})
        owner = owner_state.OwnerSession({'session': opened['session']})
        with locked(owner.execution_lock):
            data = owner.load()
            link = data.get('issue_workflow')
            if link and link != state['id']:
                raise ApiError('busy', 'Owner belongs to another issue workflow.')
            if not link and data.get('batches'):
                raise ApiError('busy', 'Existing Owner batches require manual reconciliation before attachment.')
            if data.get('worktree'):
                owner_git.validate(owner, data)
                head = owner.repo.git('rev-parse', 'HEAD', cwd=data['worktree']).stdout.strip()
                allowed = set(state['allowed_heads'])
                for batch in data['batches']:
                    allowed.update(batch.get('commit_progress', {}).get('commits', []))
                    for attempt in batch.get('commit_execution', {}).get('attempts', []):
                        if attempt.get('commit'):
                            allowed.add(attempt['commit'])
                        elif attempt.get('status') in ('preparing', 'running', 'uncertain'):
                            if owner.repo.git('show', '-s', '--format=%T %P', head).stdout.strip() == attempt['tree'] + ' ' + attempt['parent']:
                                allowed.add(head)
                if head not in allowed:
                    raise ApiError('workspace_changed', 'Owner HEAD has an unrecorded commit; inspect before continuing.')
                if not any(not execution_complete(b) for b in data['batches']):
                    owner_git.clean(owner, data)
            desired = self.desired_owner_settings(data)
            data['issue_workflow'] = state['id']
            data['usage_root'] = str(self.path)
            # Compare only after all overrides have been applied. Retain the saved
            # representation for equivalent legacy settings: batches also compare
            # their frozen settings with this object without normalization.
            if owner_state.effective_settings(data['settings']) != owner_state.effective_settings(desired):
                data['settings'] = desired
            owner.save(data)
        for transition in state.get('settings_transitions', []):
            if transition['status'] == 'pending':
                transition.update(status='applied', applied_at=now())
        state['owner'] = str(owner.path)
        _, canonical = self.document()
        state['issue_item'] = owner_import.from_issue(owner, state['plan'], self.facts['issue'], state['id'],
            {'issue_body': self.facts['issue']['body'], 'answers': semantic_comments(self.facts['comments'], state)},
            canonical)
        self.save()
        return owner

    def fix(self, owner, keys):
        state = self.state
        with locked(owner.execution_lock):
            data = owner.load()
            # Finished execution retains its commits and reports. Changed
            # feedback must be assessed in a new batch from the current HEAD.
            pending = next((b for b in reversed(list(required_batches(data)))
                            if b['items'] == keys and not execution_complete(b, current_discussion=False)), None)
            request = {'items': keys, 'auto_commit': True, 'issue_harness': True,
                       'trusted_snapshot': self.request.get('trusted_snapshot')}
            if not data['batches'] and 'planning_repair_limit' in state:
                request['max_repair_cycles'] = state['planning_repair_limit']
            for control in ('max_repair_cycles', 'retry_review_adjudication'):
                if control in self.request:
                    request[control] = self.request[control]
            rerun = state.get('review_rerun')
            if rerun and rerun['status'] == 'pending':
                same_scope = (pending and pending['id'] == rerun.get('batch')
                              and state['plan']['digest'] == rerun.get('plan')
                              and state.get('approved_input') == rerun.get('input'))
                if same_scope and self.request.get('adopt'):
                    current = owner_git.checkpoint(owner, data, 'review regeneration resume')
                    same_scope = current['tree'] == rerun.get('tree')
                if same_scope:
                    request.update(rerun_review=rerun['stages'], review_rerun_id=rerun['id'])
                else:
                    rerun.update(status='superseded', reason='The specification, selected work or adopted candidate changed; normal verification applies.')
                    self.save()
            if pending and pending.get('harness_questions') and state.get('assessment', {}).get('decision') == 'continue':
                request['clarification'] = {'questions': pending['harness_questions'],
                                            'planner_reasoning': state['assessment']['summary']}
            if pending:
                request['batch'] = pending['id']
                request['adopt'] = bool(self.request.get('adopt'))
            try:
                view = owner_fixes.execute(owner, data, request)
            finally:
                latest = owner.load()
                state['worktree'] = latest.get('worktree')
                current = next((b for b in reversed(latest['batches']) if b['items'] == keys), None)
                if current and review_history.enabled(current):
                    from .issue_evidence import binding
                    state['review_binding'] = binding(current, state['plan'])
                    state['review_progress'] = {
                        'stage': 'complete' if execution_complete(current) else current.get('harness_phase', 'implementation'),
                        'implementation_turn': sum(a.get('kind') == 'issue_harness' for a in current['attempts']),
                        'repair_cycles_used': len(review_history.ledger(current)['cycles']),
                        'max_repair_cycles': current['max_repair_cycles'],
                        'stop_reason': current.get('review_stop', {}).get('code')}
                    if current.get('issue_recovery_version'):
                        from .issue_recovery_checks import spent_seconds
                        state['review_progress'].update(supervisor=current['supervisor_choice'],
                            candidate_checks=[{k: r.get(k) for k in ('command', 'tree', 'status', 'elapsed_seconds')}
                                              for r in current.get('candidate_checks', [])],
                            investigations=[dict(cycle=k, status=e['status'], blockers=e['blockers'],
                                seconds=spent_seconds(e), outcome=e.get('guidance'))
                                for k, e in current.get('issue_supervision', {}).items()])
                    if current.get('issue_diagnoses'):
                        state['review_progress']['limit_diagnoses'] = [
                            dict(round=ep['round'], status=ep['status'], blockers=ep['blockers'],
                                 outcome=ep.get('guidance'), allocated_to=ep.get('allocated_to'), seconds=spent_seconds(ep))
                            for ep in current['issue_diagnoses'].values()]
                if rerun and rerun['id'] in (current or {}).get('review_reruns_applied', []):
                    rerun['status'] = 'complete'
                self.save()
            batch = next(b for b in reversed(view['batches']) if b['items'] == keys)
            state['worktree'] = view['worktree']
            self.save()
            if not execution_complete(batch):
                blockers = batch.get('harness_questions', [])
                if blockers:
                    if batch.get('repeat_scope_context') or batch.get('implementation_scope_context'):
                        # Zero distinguishes a guarded wait from pre-generation sessions without changing planning identity.
                        state.setdefault('reassessment_generation', 0)
                    else:
                        state['reassessment_generation'] = state.get('reassessment_generation', 0) + 1
                    state['execution_blockers'] = blockers
                    self.writes.comment('Implementation needs clarification:\n\n' + '\n'.join('- ' + b for b in blockers), 'blockers:' + digest(blockers))
                    state.update(phase='waiting', waiting='answers')
                    self.save()
                failure = issue_harness.execution_failure(batch)
                if blockers:
                    failure['next_action'] = 'await_answers'
                else:
                    self.notify_owner_pause(batch, failure)
                reason = '; '.join(failure['blocking']) or failure['summary']
                raise ApiError('needs_attention', f"Owner {failure['stage']} paused: {reason}",
                               owner=str(owner.path), **failure)
            check_owner_execution(owner, owner.load())
            # Only verified execution resolves blockers. Keep the generation so
            # clearing them cannot reapply the assessment on an unchanged retry.
            state.pop('execution_blockers', None)
            self.save()
            if not batch.get('commit_plan', {}).get('units'):
                latest = owner.load()
                for item in latest['feedback']:
                    if item['key'] in keys and item['kind'] == 'issue_plan':
                        item.update(triage='handled', queued=False, attention=False)
                owner.save(latest)
        return batch

    def implementation_head(self, owner, data):
        """Caller holds execution_lock; only the latest verified result may ship."""
        check_owner_execution(owner, data)
        head = owner.repo.git('rev-parse', 'HEAD', cwd=data['worktree']).stdout.strip()
        latest = data['batches'][-1] if data['batches'] else {}
        commits = latest.get('commit_progress', {}).get('commits', [])
        expected = commits[-1] if commits else latest.get('baseline', self.state['remote_head'])
        if head != expected:
            raise ApiError('workspace_changed', 'Owner HEAD differs from the verified implementation.')
        return head

    def push_implementation(self, owner):
        # Publication resumes even when local commit reconciliation handled all
        # feedback. Writes.push reads back accepted pushes before sending again.
        with locked(owner.execution_lock):
            data = owner.load()
            head = self.implementation_head(owner, data)
            for batch in data['batches']:
                for sha in batch.get('commit_progress', {}).get('commits', []):
                    if sha not in self.state['allowed_heads']:
                        self.state['allowed_heads'].append(sha)
            self.state['worktree'] = data['worktree']
            self.save()
            self.writes.push(head, self.state['remote_head'], data['worktree'])
            self.guard()
            if head != self.state['remote_head'] or head != self.facts.get('head'):
                raise ApiError('stale_head', 'PR head does not match the confirmed implementation; retry before review.')
            return head

    def check_reviewed_implementation(self, owner, data, reviewed_head):
        head = self.implementation_head(owner, data)
        self.guard()
        if head != reviewed_head or head != self.state['remote_head'] or head != self.facts.get('head'):
            raise ApiError('stale_head', 'Reviewed PR head differs from the verified implementation; rerun review.')

    def feedback_context(self):
        if not self.state.get('pr'):
            return None
        number = self.state['pr']
        return [[self.writes.adapter.semantic_comment(c) for c in group] for group in self.writes.adapter.feedback(self.repo, number)]

    def feedback_digest(self):
        return digest(self.feedback_context())

    def terminal_configuration(self):
        from . import cli_settings
        self.previous_terminal_configuration = None
        state = self.state
        saved = issue_settings.saved_configuration(state)
        owner = None
        owner_path = state.get('owner')
        if not owner_path and (state.get('pr') or self.facts.get('pr')):
            number = state.get('pr') or self.facts['pr']['number']
            matches = owner_state.discover({'cwd': str(self.repo.cwd), 'repository': self.repo.identity, 'pr': number})['sessions']
            if matches:
                owner_path = matches[0]['session']
        if owner_path:
            session = owner_state.OwnerSession({'session': owner_path})
            with locked(session.execution_lock):
                owner = session.load()
        # Until attachment, requested workflow settings must survive the approval
        # wait; an unrelated pre-existing Owner still has its previous choices.
        saved_owner = issue_settings.saved_choices(state, owner)
        if saved and not saved.get('_named'):
            # Record the pre-override meaning of legacy role choices so adding
            # terminal names cannot itself invalidate an approved assessment.
            self.previous_terminal_configuration = cli_settings.resolve(
                {}, saved, issue=True, owner=saved_owner, resources=state.get('resources'))
        configuration = cli_settings.resolve(self.request, saved, issue=True, owner=saved_owner,
                                             resources=state.get('resources'),
                                             overrides=self.request.get('issue_options'))
        desired = {**(saved_owner or owner_state.default_settings({})),
                   'fix': configuration['fix'], 'final_review': settings.final_review_from(configuration)}
        desired = owner_state.validate_settings(desired)
        desired_effective = owner_state.effective_settings(desired)
        if saved_owner and owner_state.effective_settings(saved_owner) == desired_effective:
            desired = saved_owner
        return configuration, desired

    def waiting_assessment_unchanged(self, configuration, state):
        """An unchanged wait may inspect approval/discussion without model access."""
        if (state.get('phase') != 'waiting' or state.get('waiting') not in ('approval', 'answers')
                or not state.get('assessment') or state.get('assessed_base') != self.facts['base']
                or (state.get('execution_blockers') and 'reassessment_generation' not in state)):
            return False
        feedback = self.feedback_context() if state.get('pr') else []
        current = planning_identity(self.facts, state, feedback, configuration)
        return current == state.get('input_digest') == state.get('applied_assessment')

    def report_terminal_configuration(self):
        from . import cli_settings
        cli_settings.summary(self.state['configuration'], self.terminal_runtime,
                             request=self.request, resources=self.state.get('resources'))

        emit('progress', message='Runtime scope: ' + ('active planning and execution' if self.state.get('budget_scope') == 'planning-and-execution' else 'execution only (saved legacy workflow)'))

    def prepare_terminal_models(self):
        """Validate deferred choices before the next assessment or execution turn."""
        if getattr(self, 'terminal_models_pending', False):
            from . import cli_settings
            cli_settings.validate_models(self.state['configuration'])
            self.terminal_models_pending = False
            self.report_terminal_configuration()

    def apply_terminal_configuration(self, configuration, desired, *, cached, waiting):
        from . import cli_settings
        from .providers import Runtime
        state = self.state
        self.terminal_runtime = Runtime.environment()
        self.terminal_models_pending = waiting and not cached
        # Saving future choices does not need a provider when no model work is
        # due. Every deferred model turn validates before launch.
        if not cached and not waiting:
            cli_settings.validate_models(configuration)
        self.record_settings_change(configuration, desired)
        state['configuration'] = configuration
        state['owner_settings'] = desired
        if self.request.get('plan_only') and 'max_repair_cycles' in self.request:
            state['planning_repair_limit'] = self.request['max_repair_cycles']
        limits = {key: configuration['_named'][key] for key in cli_settings.LIMITS}
        self.request.update(limits)
        if state.get('resources') is not None:
            issue_resources.apply_limits(state['resources'], limits)
        if not self.terminal_models_pending:
            self.report_terminal_configuration()

    def record_settings_change(self, configuration, desired):
        previous = self.state.get('configuration')
        old_owner = self.state.get('owner_settings')
        owner_changed = (desired is not None and old_owner is not None and
                         owner_state.issue_settings(old_owner) != owner_state.issue_settings(desired))
        if previous and (configuration_identity(previous) != configuration_identity(configuration) or owner_changed):
            transition = {'id': uuid.uuid4().hex, 'at': now(), 'before': copy.deepcopy(previous),
                          'after': copy.deepcopy(configuration), 'owner_settings': copy.deepcopy(desired),
                          'status': 'pending' if self.state.get('owner') else 'applied'}
            for pending in self.state.get('settings_transitions', []):
                if pending['status'] == 'pending':
                    pending.update(status='superseded', superseded_by=transition['id'])
            self.state.setdefault('settings_transitions', []).append(transition)
            self.state.setdefault('assessment_configuration', copy.deepcopy(previous))
            def rows(config, owner):
                result = {s['id']: s for s in config.get('reviewer_slots', [])}
                result.update({r: config[r] for r in ('processing', 'planning', 'fix', 'planning_review', 'planning_synthesis') if r in config})
                if owner:
                    result['fix'] = owner['fix']
                return result
            def label(choice):
                return f"{choice['provider']} / {choice['model']} ({choice['effort']})" if choice else 'none'
            before, after = rows(previous, old_owner), rows(configuration, desired)
            for role in dict.fromkeys([*before, *after]):
                if before.get(role) != after.get(role):
                    emit('progress', message=f'Changed {role}: {label(before.get(role))} -> {label(after.get(role))}')
            emit('progress', message='Approved requirements and valid completed results are retained.')

    def apply_cached_owner_settings(self):
        """Save future choices without reopening completed batches or providers."""
        if (not self.state.get('owner')
                or not any(t['status'] == 'pending' for t in self.state.get('settings_transitions', []))):
            return
        owner = owner_state.OwnerSession({'session': self.state['owner']})
        with locked(owner.execution_lock):
            data = owner.load()
            if data.get('issue_workflow') != self.state['id']:
                raise ApiError('busy', 'Owner belongs to another issue workflow.')
            desired = self.desired_owner_settings(data)
            if owner_state.effective_settings(data['settings']) != owner_state.effective_settings(desired):
                data['settings'] = desired
                owner.save(data)
        for transition in self.state.get('settings_transitions', []):
            if transition['status'] == 'pending':
                transition.update(status='applied', applied_at=now())
        self.save()

    def configuration_identity_updates(self, previous, configuration):
        """Prepare saved identity updates only when original inputs are provable.

        Existing approvals must survive this identity-format change. Changed
        discussion/base inputs still fail the old digest check and are reassessed.
        """
        state = self.state
        version = state.get('configuration_identity_version', 0)
        legacy_hash = version == 0
        terminal_previous = (getattr(self, 'previous_terminal_configuration', None)
                             if self.request.get('_cli_config') else None)
        updates = {}
        if previous:
            normalized = terminal_previous or previous
            feedback = self.feedback_context() if state.get('pr') else []
            old = state.get('input_digest')
            candidates = [feedback] if any(feedback or []) else [feedback, []]
            if any(old == planning_identity(self.facts, state, candidate, previous, legacy=legacy_hash,
                                           configured=version == 1)
                   for candidate in candidates):
                current = planning_identity(self.facts, state, feedback, normalized)
                updates['input_digest'] = current
                if state.get('applied_assessment') == old:
                    updates['applied_assessment'] = current
            original = previous if legacy_hash else configuration_identity(previous)
            same_policy = previous.get('synthesis_tests') == configuration.get('synthesis_tests')
            if same_policy and state.get('ready_configuration') == digest(original):
                updates['ready_configuration'] = digest(configuration_identity(configuration))
            finished = [input_digest(self.facts, state), self.feedback_digest()]
            if same_policy and state.get('finished_input') == digest([*finished, original]):
                updates['finished_input'] = digest([*finished, configuration_identity(configuration)])
        updates['configuration_identity_version'] = 2
        return updates

    def cached_outcome(self, configuration, state):
        if (self.request.get('rerun_review') or state.get('review_rerun', {}).get('status') == 'pending'
                or state.get('planning_rerun', {}).get('status') == 'pending'):
            return None
        if state.get('phase') == 'complete' and state.get('finished_input') == digest([input_digest(self.facts, state), self.feedback_digest(), configuration_identity(configuration)]):
            return 'complete'
        if (state.get('phase') == 'ready' and not self.request.get('approve')
                and state.get('ready_input') == input_digest(self.facts, state)
                and state.get('ready_head') == self.facts.get('head')
                and state.get('ready_base') == self.facts['base']
                and state.get('ready_configuration') == digest(configuration_identity(configuration))
                and state.get('ready_feedback') == self.feedback_digest()
                and (not state.get('approval', {}).get('receipt') or any(approval_comment(c, state) for c in self.facts['comments']))):
            if state.get('owner'):
                owner = owner_state.OwnerSession({'session': state['owner']})
                with locked(owner.execution_lock):
                    data = owner.load()
                    check_owner_execution(owner, data)
                    check_owner_publication(data)
                    if owner.repo.git('rev-parse', 'HEAD', cwd=data['worktree']).stdout.strip() != state['ready_head']:
                        raise ApiError('workspace_changed', 'Owner HEAD changed outside the workflow.')
            return 'noop'
        return None

    def stopped_review_resume(self, configuration, projected_state):
        # This path precedes terminal model discovery and Owner auth probes.
        if self.request.get('rerun_review') or self.state.get('review_rerun', {}).get('status') == 'pending':
            if (not self.request.get('rerun_review')
                    and self.state['review_rerun'].get('input') != input_digest(self.facts, self.state)):
                return  # Planning supersedes the old intent when requirements changed.
            if self.state.get('owner'):
                owner = owner_state.OwnerSession({'session': self.state['owner']})
                with locked(owner.execution_lock):
                    batches = list(required_batches(owner.load()))
                    if batches:
                        issue_settings.validate_rerun_boundary(batches[-1])
            return
        if not self.state.get('owner'):
            if self.request.get('retry_review_adjudication'):
                raise ApiError('invalid_request', 'There is no retryable saved review conflict.')
            return
        if self.request.get('adopt'):
            return
        feedback = self.feedback_context() if self.state.get('pr') else []
        if (planning_identity(self.facts, projected_state, feedback, configuration) != projected_state.get('input_digest')
                or self.facts['base'] != projected_state.get('assessed_base')):
            if self.request.get('retry_review_adjudication'):
                raise ApiError('invalid_request', 'Requirements or review context changed; resume normally for reassessment before retrying adjudication.')
            return
        owner = owner_state.OwnerSession({'session': self.state['owner']})
        with locked(owner.execution_lock):
            data = owner.load()
            batch = next((b for b in reversed(list(required_batches(data))) if not execution_complete(b)), None)
            pending_authorization = batch and batch.get('review_adjudication_authorization', {}).get('status') == 'pending'
            if not batch or not review_history.enabled(batch) or not (batch.get('review_stop')
                    or batch.get('repeat_scope_context') or batch.get('implementation_scope_context') or pending_authorization):
                if self.request.get('retry_review_adjudication'):
                    raise ApiError('invalid_request', 'There is no retryable saved review conflict.')
                return
            from . import owner_git
            owner_git.validate(owner, data)
            if owner.repo.git('rev-parse', 'HEAD', cwd=data['worktree']).stdout.strip() != batch['baseline']:
                raise ApiError('stale_source', 'HEAD changed; reconcile in Owner before resuming.')
            current = owner_git.checkpoint(owner, data, 'stopped review resume')
            if current['tree'] != batch['checkpoint']['tree']:
                raise ApiError('worktree_changed', 'Inspect and adopt the retained changes before continuing.')
            if batch.get('integrity_failure') or owner_git.admin(owner, data, batch.get("git_admin")) != batch['git_admin']:
                raise ApiError('integrity_failed', 'Protected Git state changed; inspect before continuing.')
            owner_git.trust(owner, data, current['tree'], approval=self.request.get('trusted_snapshot'))
            if review_history.resume_guard(owner, data, batch, self.request) == 'await_answers':
                failure = issue_harness.execution_failure(batch)
                raise ApiError('needs_attention', failure['summary'], owner=str(owner.path), **failure)
            owner.save(data)
            return batch.get('harness_phase') == 'adjudication'

    def reconcile_review_rerun(self):
        """Recover an applied Owner receipt before interpreting workflow intent."""
        rerun = self.state.get('review_rerun', {})
        if rerun.get('status') != 'pending' or not self.state.get('owner'):
            return
        owner = owner_state.OwnerSession({'session': self.state['owner']})
        with locked(owner.execution_lock):
            batch = next((b for b in required_batches(owner.load()) if b['id'] == rerun['batch']), {})
            if rerun['id'] in batch.get('review_reruns_applied', []):
                rerun['status'] = 'complete'
                self.save()

    def run(self):
        self.terminal_models_pending = False
        state = self.state
        previous_configuration = state.get('configuration')
        if self.request.get('_cli_config'):
            configuration, desired = self.terminal_configuration()
        else:
            configuration = settings.initial_settings(self.request)
            saved_configuration = state.get('configuration')
            if saved_configuration:
                configuration.update(settings.validate(settings.from_manifest({'configuration': saved_configuration})))
            settings.apply_overrides(configuration, self.request, fresh=not saved_configuration)
            if not saved_configuration:
                configuration.setdefault('planning', {'provider': 'codex', 'model': settings.DEFAULTS['codex_model'], 'effort': settings.DEFAULTS['codex_effort']})
                configuration.setdefault('planning_review', {'provider': 'claude', 'model': settings.DEFAULTS['claude_model'], 'effort': settings.DEFAULTS['claude_effort']})
                configuration.setdefault('planning_synthesis', None)
            configuration = settings.validate(configuration)
            desired = state.get('owner_settings')
            if self.request.get('settings_file'):
                desired = owner_state.validate_settings(read_json(self.request['settings_file']))
            self.record_settings_change(configuration, desired)
            state['configuration'] = configuration
            if self.request.get('settings_file'):
                state['owner_settings'] = owner_state.validate_settings(read_json(self.request['settings_file']))
        from .planning_review import controls as planning_controls
        requested = planning_controls(self.request)
        if requested:
            if not configuration.get('planning_review'):
                raise ApiError('invalid_request', 'Planning regeneration requires reviewed planning mode.')
            if state.get('owner'):
                owner = owner_state.OwnerSession({'session': state['owner']})
                with locked(owner.execution_lock):
                    if owner.load().get('batches'):
                        raise ApiError('invalid_request', 'Planning regeneration must precede implementation; use normal requirements-driven reassessment.')
            previous = state.get('planning_rerun', {})
            if previous.get('status') != 'pending' or set(previous['stages']) != set(requested):
                if previous:
                    if previous.get('status') == 'pending':
                        previous['status'] = 'superseded'
                    state.setdefault('planning_rerun_history', []).append(previous)
                state['planning_rerun'] = {'id': uuid.uuid4().hex, 'stages': requested, 'status': 'pending',
                    'scope': digest([input_digest(self.facts, state), self.feedback_context() if state.get('pr') else [], self.facts['base']])}
        self.save()
        previous_phase = state.get('phase')
        state['phase'] = 'intake'
        try:
            self.writes.reconcile()
            self.guard()
        finally:
            state['phase'] = previous_phase
        state.pop('error', None)
        from . import issue_signals
        if not self.request.get('plan_only'):
            issue_signals.acknowledge(self)
        self.reconcile_review_rerun()
        identity_updates = self.configuration_identity_updates(previous_configuration, configuration)
        projected_state = {**state, **identity_updates}
        cached = self.cached_outcome(configuration, projected_state)
        adjudication_only = self.stopped_review_resume(configuration, projected_state)
        if self.request.get('_cli_config'):
            waiting = adjudication_only or self.waiting_assessment_unchanged(configuration, projected_state)
            self.apply_terminal_configuration(configuration, desired, cached=cached is not None, waiting=waiting)
        state.update(identity_updates)
        self.save()
        if cached:
            issue_signals.explain(self)
            self.apply_cached_owner_settings()
            return self.result(cached)
        requested_reruns = issue_settings.reruns(self.request)
        previous_rerun = state.get('review_rerun', {})
        if requested_reruns and (previous_rerun.get('status') != 'pending'
                                 or set(previous_rerun['stages']) != set(requested_reruns)):
            if not state.get('owner'):
                raise ApiError('invalid_request', 'There is no saved candidate review to regenerate.')
            owner = owner_state.OwnerSession({'session': state['owner']})
            with locked(owner.execution_lock):
                data = owner.load()
                batches = list(required_batches(data))
                if not batches:
                    raise ApiError('invalid_request', 'There is no saved candidate review to regenerate.')
                issue_settings.validate_rerun(batches[-1], self.desired_owner_settings(data), requested_reruns)
            state['review_rerun'] = {'id': uuid.uuid4().hex, 'stages': requested_reruns, 'status': 'pending',
                                    'batch': batches[-1]['id'], 'tree': batches[-1]['checkpoint']['tree'],
                                    'plan': state['plan']['digest'], 'input': state.get('approved_input')}
            if previous_rerun.get('status') == 'pending':
                state.setdefault('review_rerun_history', []).append({**previous_rerun, 'status': 'superseded',
                    'superseded_by': state['review_rerun']['id'], 'reason': 'New explicit stage selection.'})
                emit('progress', message='Updated the pending review regeneration selection.')
            self.save()
        if state.get('phase') == 'blocked' and state.get('waiting') != 'unsuitable':
            state['phase'] = 'intake'
        if state.get('owner'):
            owner = owner_state.OwnerSession({'session': state['owner']})
            with locked(owner.execution_lock):
                for batch in required_batches(owner.load()):
                    if not execution_complete(batch):
                        issue_harness.require_supported(batch)
        planned = self.plan()
        if not self.request.get('plan_only'):
            issue_signals.explain(self)
        if not planned or self.request.get('plan_only'):
            if getattr(self, 'terminal_models_pending', False):
                self.report_terminal_configuration()
            return self.result(state.get('waiting') or state['phase'], 0 if state['phase'] == 'complete' else 3 if state['phase'] == 'blocked' else 2,
                               'none' if state['phase'] in ('complete', 'blocked') else 'await_answers' if state.get('waiting') == 'answers' else 'await_approval')
        if not adjudication_only:
            self.prepare_terminal_models()
        state['execution_engine'] = 'harness-v1'
        self.save()
        with issue_resources.execution(state, self.save, self.request, provider_scope=self.execution_providers()):
            return self.execute_approved()

    def execute_approved(self):
        state = self.state
        owner = self.bootstrap()
        actual_settings = owner.load()['settings']
        resource = state.get('resources', {})
        additional = {actual_settings['fix']['provider']}
        # A legacy value without final_review derives acceptance from its task-check choice.
        final = actual_settings.get('final_review')
        if not final:
            additional.add(actual_settings['review']['provider'])
        if final:
            additional |= {slot['provider'] for slot in final['reviewer_slots']} | {final['synthesis']['provider']}
        if additional - set(resource.get('providers', [])):
            resource['providers'] = sorted(set(resource.get('providers', [])) | additional)
            resource.pop('quota_polled', None)
            issue_resources.check()
        self.writes.draft(True)
        state['phase'] = 'working'
        self.save()
        with locked(owner.execution_lock):
            data = owner.load()
            owner_state.refresh(owner, data)
            if data['batches']:
                reconciled = owner_completion.reconcile(owner, data)
                if reconciled['reconciliation']['status'] != 'complete':
                    raise ApiError('needs_attention', reconciled['reconciliation']['reason'])
                data = owner.load()
            items = [i['key'] for i in data['feedback'] if i.get('attention') and i.get('actionable') and not i.get('missing')]
            unfinished = next((b for b in reversed(list(required_batches(data))) if not execution_complete(b)), None)
            if unfinished:
                items = unfinished['items']
        batch = self.fix(owner, items) if items else None
        reviewed_head = self.push_implementation(owner)
        if batch:
            if items == [state['issue_item']] and not batch.get('commit_plan', {}).get('units') and not any(b.get('commit_progress', {}).get('commits') for b in owner.load()['batches']):
                self.writes.comment('Owner verified that no implementation changes are needed. The draft PR is retained for manual closure.\n\n' + batch['review']['summary'], 'no-change:' + str(state['plan']['revision']))
                self.guard()
                state.update(phase='complete', finished_input=digest([input_digest(self.facts, state), self.feedback_digest(), configuration_identity(state['configuration'])]))
                return self.result('no_change')
        # Only publish this workflow's automatic, verified replies.
        with locked(owner.execution_lock), locked(owner.repo.lock):
            data = owner.load()
            self.check_reviewed_implementation(owner, data, reviewed_head)
            if any(a['status'] in ('submitting', 'ambiguous') for a in data['actions']):
                owner_publication.recover(owner, data)
            check_owner_publication(data, allow_staged=True)
            if any(r['status'] == 'staged' and r.get('automatic') for r in data['replies']):
                self.guard()
                prepared = owner_publication.prepare(owner, data)
                try:
                    owner_publication.publish(owner, data, {'token': prepared['token']})
                except ApiError as exc:
                    if any(a['status'] in ('submitting', 'ambiguous') for a in data['actions']):
                        raise ApiError('uncertain', str(exc), exit_code=5) from exc
                    if any(a['status'] == 'published' for a in data['actions']):
                        raise ApiError('partial', str(exc), exit_code=4) from exc
                    raise
            data = owner.load()
            self.check_reviewed_implementation(owner, data, reviewed_head)
            check_owner_publication(data)
            self.writes.draft(False)
            self.writes.comment('Implementation and independent harness review passed. PR: ' + self.repo.forge.url(self.repo.project, state['pr']), 'ready:' + state['remote_head'])
            data = owner.load()
            self.check_reviewed_implementation(owner, data, reviewed_head)
            check_owner_publication(data)
            if self.base_movement_notice():
                self.writes.comment(self.base_movement_notice(), 'base-moved:' + digest(state['base_movement']))
            state.update(phase='ready', ready_input=input_digest(self.facts, state), ready_head=state['remote_head'],
                         ready_base=state['assessed_base'],
                         ready_feedback=self.feedback_digest(), ready_configuration=digest(configuration_identity(state['configuration'])))
            self.save()
        return self.result('ready')


def check_inbox_request(flow):
    """Bind the displayed action to a local snapshot under the coordinator lock."""
    request, state = flow.request, flow.state
    if request.get('plan_only') and request.get('expected_session') == 'new':
        if flow.file.exists():
            raise ApiError('stale_revision', 'This issue already has a workflow. Open its current status.')
        return
    if (flow.new_session or state.get('kind') != 'issue' or request.get('expected_session') != state['id']
            or type(request.get('expected_sequence')) is not int or request['expected_sequence'] != state['sequence']
            or state['issue'] != request['issue'] or state['repository'] != flow.repo.identity):
        raise ApiError('stale_revision', 'Workflow changed. Reload the issue before continuing.')
    if request.get('plan_only'):
        if not issue_settings.can_plan(state):
            raise ApiError('stale_revision', 'Planning state changed. Reload the issue before continuing.')
        return
    if request['command'] == 'issue-recover':
        key = request.get('retry_absent') or request.get('confirm_accepted')
        action = state.get('actions', {}).get(key, {})
        if key and (action.get('status') != 'submitting' or ('body' not in action and key != 'create-pr')):
            raise ApiError('stale_revision', 'This write is no longer uncertain. Inspect again.')
        return
    plan = issue_inbox.saved_plan(flow.path, state)
    if (not plan or type(request.get('expected_revision')) is not int
            or request['expected_revision'] != plan['revision'] or request.get('expected_digest') != plan['digest']
            or (request.get('approve') and request['approve'] != plan['revision'])):
        raise ApiError('stale_approval', 'Reload the issue and inspect the current specification.')
    action = ('approve' if request.get('approve') else
              'adjudicate' if request.get('retry_review_adjudication') else 'resume')
    if action not in issue_inbox.execution_actions(state, plan):
        raise ApiError('stale_revision', 'This action is unavailable. Reload the issue before continuing.')


def dispatch(request):
    if 'plan_only' in request and type(request['plan_only']) is not bool:
        raise ApiError('invalid_request', 'plan_only must be a Boolean.')
    guarded = request.get('plan_only') or any(k in request for k in (
        'expected_session', 'expected_sequence', 'expected_revision', 'expected_digest', 'confirm_accepted'))
    if guarded:
        if (request['command'] not in ('issue-run', 'issue-recover') or not request.get('issue')
                or any(request.get(k) for k in ('force', 'yolo', 'adopt', 'rerun_review', 'rerun_planning'))):
            raise ApiError('invalid_request', 'Choose one guarded issue action without CLI overrides.')
        actions = (request.get('plan_only'), request.get('approve'), request.get('retry_review_adjudication'),
                   request['command'] == 'issue-recover')
        if sum(map(bool, actions)) > 1:
            raise ApiError('invalid_request', 'Choose only one of planning, approval, adjudication or write recovery.')
    if 'confirm_accepted' in request and (request['command'] != 'issue-recover' or 'retry_absent' in request
            or not isinstance(request['confirm_accepted'], str) or not request['confirm_accepted']):
        raise ApiError('invalid_request', 'Confirm one accepted issue write by its action key.')
    if (guarded and request['command'] == 'issue-run') or 'issue_options' in request:
        if request['command'] != 'issue-run':
            raise ApiError('invalid_request', 'Planning and model overrides require issue-run.')
        options = issue_settings.options(request)
        request = dict(request, _cli_config=True)
        if 'max_repair_cycles' in options:
            request['max_repair_cycles'] = options['max_repair_cycles']
    issue_settings.reruns(request)
    if request.get('retry_absent') is not None and (
            request.get('command') != 'issue-recover' or not isinstance(request['retry_absent'], str) or not request['retry_absent']):
        raise ApiError('invalid_request', 'retry_absent requires issue-recover and an action key.')
    for key in ('force', 'yolo', 'adopt'):
        if key in request and type(request[key]) is not bool:
            raise ApiError('invalid_request', key + ' must be a Boolean.')
    if request.get('replan'):
        raise ApiError('invalid_request', '--replan is obsolete for fix-issue; resume with the normal issue command.')
    for key in ('issue', 'pr', 'approve'):
        if request.get(key) is not None and (type(request[key]) is not int or request[key] < 1):
            raise ApiError('invalid_request', key + ' must be a positive integer.')
    if bool(request.get('issue')) == bool(request.get('pr')):
        raise ApiError('invalid_request', 'Choose exactly one issue or PR.')
    repo = resolve(request)
    facts = collect_eligibility_facts(request, repo)
    if not facts.get('issue'):
        return {'outcome': 'ineligible', 'exit_code': 3, 'eligibility': evaluate_eligibility(facts)}
    lock = repo.common / 'fix-issue-locks' / (digest([repo.identity, facts['issue']['number']]) + '.lock')
    with locked(lock), ExitStack() as run:
        flow = Workflow(request, repo, facts)
        flow.eligibility = evaluate_eligibility({**facts, 'workflow': flow.state if flow.file.exists() else None}, EligibilityPolicy(request.get('force', False)))
        if guarded:
            check_inbox_request(flow)
            if request['command'] == 'issue-run' and flow.eligibility['eligibility'] != 'eligible':
                return dict(outcome='ineligible', exit_code=3, eligibility=flow.eligibility)
        if request['command'] == 'issue-eligibility':
            return flow.eligibility
        if request['command'] == 'issue-read':
            return {**flow.state, 'session': str(flow.path), 'eligibility': flow.eligibility, 'usage': usage.summary(flow.path)}
        if request['command'] == 'issue-recover':
            if guarded:
                key = request.get('retry_absent') or request.get('confirm_accepted')
                actions = flow.writes.recover(request.get('retry_absent'), confirm_accepted=request.get('confirm_accepted'),
                                              uncertain_only=True)
                if key and not issue_inbox.uncertain_writes(flow.state) and flow.state.get('error', {}).get('code') == 'uncertain':
                    flow.state.pop('error')
                    flow.save()
                return dict(outcome='recovered' if key else 'inspected', actions=actions,
                            session_id=flow.state['id'], sequence=flow.state['sequence'])
            actions = flow.writes.recover(request.get('retry_absent'))
            return flow.result('recovered' if request.get('retry_absent') else 'inspected',
                               next_action='retry', actions=actions)
        from . import session_trace
        try:
            record = run.enter_context(operations.operation(dict(
                kind='issue-run', session=str(flow.path), session_id=flow.state['id'],
                common=str(repo.common), forge_project=repo.project.saved(), issue=flow.state['issue'])))
            flow.state['operation_id'] = record['operation_id']
        except ApiError as exc:
            if exc.code != 'ownership_unavailable':
                raise
            # Planning also works on hosts without Linux process identities.
            flow.state.pop('operation_id', None)
        flow.save()
        if flow.new_session:
            session_trace.initialize(flow.path, flow.state['id'])
        if 'session_report' in request:
            if type(request['session_report']) is not bool:
                raise ApiError('invalid_request', 'session_report must be a Boolean.')
            flow.state['session_report'] = request['session_report']
            flow.save()
        from .checkouts import announce
        announce(flow.state.get('worktree'), flow.state.get('owner') or flow.path, 'owner')
        managed_pr = next((p for p in (facts.get('normalized') or repo.forge.issues.normalize(facts)).get('pulls', []) if p['number'] == flow.state.get('pr')), None)
        if managed_pr and managed_pr.get('merged') and flow.state.get('managed'):
            flow.state['phase'] = 'complete'
            from .session_report import finish
            return finish(flow, flow.result('complete'))
        try:
            issue_resources.validate(request)
            review_history.controls(request)
            from . import session_trace
            with session_trace.operation(flow.path, flow.state.get('execution_trace_version') == 2,
                                         flow.state['id'], operation_id=flow.state.get('operation_id')), \
                    usage.operation(flow.path, legacy=flow.file.exists()):
                if request.get('rerun_planning') or request.get('rerun_review'):
                    session_trace.decision('rerun_requested', sources=[flow.state.get('trace_assessment')],
                        summary=', '.join(request.get('rerun_planning', []) + request.get('rerun_review', [])), key=now())
                try:
                    result = flow.run()
                except BaseException as exc:
                    session_trace.decision('stopped/' + getattr(exc, 'code', 'interrupted'),
                        sources=[session_trace.marked('last_failed') or session_trace.marked('acceptance_result') or session_trace.marked('implementation_result')],
                        summary=str(exc), key=now())
                    raise
                if result['outcome'] != 'noop':
                    session_trace.decision('boundary/' + result['outcome'], sources=[session_trace.marked('acceptance_result') or session_trace.marked('implementation_result') or session_trace.marked('planning_result') or flow.state.get('trace_assessment')],
                                           key=[flow.state.get('remote_head'), flow.state.get('phase'), flow.state.get('next_action')])
            if flow.state.get('execution_trace_version') == 2:
                session_trace.boundary(flow.path, flow.state['id'], result)
            from .session_report import finish
            return finish(flow, result)
        except ApiError as exc:
            if exc.code == 'cancelled':
                if flow.state.get('execution_trace_version') == 2:
                    session_trace.boundary(flow.path, flow.state['id'], {'outcome': 'interrupted', 'next_action': 'resume'})
                from .session_report import finish
                finish(flow, {'outcome': 'interrupted', 'exit_code': 130})
                raise
            # Errors describe this invocation; phase records resumable progress.
            flow.state['error'] = {'code': exc.code, 'message': str(exc), **{k: v for k, v in exc.details.items() if k != 'usage'}}
            execution_stops = {
                'trust_required': 'Agent configuration changed and requires explicit trust before execution can continue.',
                'model_failed': 'The coding provider could not complete its turn. Saved work and session identity are retained.',
                'provider_failed': 'The coding provider could not complete its turn. Saved work and session identity are retained.',
                'invalid_result': 'The provider could not supply a usable completion report after correction. No implementation was published.',
                'integrity_failed': 'Protected worktree or Git state changed. Inspect the retained changes before continuing.',
                'repair_limit': 'The repair allowance is exhausted. Completed work remains local and unaccepted.',
                'review_conflict': 'Review adjudication is unresolved. Completed work remains local and unaccepted.',
                'review_incomplete': 'Acceptance review could not finish. Its partial result is retained; resume to rerun only the stages without valid evidence.',
                'independence_failed': 'The independent reviewer workspace could not be prepared. Fix the workspace problem and resume; the review never runs without its workspace.',
                'review_checkout_modified': 'A reviewer changed its disposable candidate checkout, so its result was discarded. The live worktree is unchanged and no adoption is needed; resume to rerun in a fresh checkout.',
                'worktree_changed': 'The worktree differs from the saved execution checkpoint. Inspect and adopt the retained changes before continuing.',
                'specification_missing': 'The approved specification file is missing. Restore it before execution can continue.',
                'specification_modified': 'The approved specification no longer matches its approved digest. Restore it or approve a new revision.',
                'interrupted_task': 'An older interrupted run left unverified changes. Inspect and adopt the retained changes before continuing.',
            }
            if (exc.code in ('automation_failed', 'resource_limit', 'blocked_external') or
                    exc.details.get('stop_reason') == 'adjudication_complete' or
                    flow.state.get('execution_engine') == 'harness-v1' and flow.state.get('phase') == 'working'
                    and exc.code in execution_stops):
                body = ('fix-issue stopped: ' + exc.code.replace('_', ' ') + '\n\n' + execution_stops.get(exc.code, str(exc))
                        + ('\n\n' + exc.details['summary'] if exc.details.get('summary') else '')
                        + '\n\nCompleted work is retained. This is an execution stop, not a request for plan approval.')
                if exc.code in ('repair_limit', 'review_conflict') or exc.details.get('stop_reason') == 'adjudication_complete':
                    details = exc.details
                    resume = review_history.resume_command(flow.state['issue'], flow.repo.identity, exc.code, details)
                    if details.get('next_action') == 'verify_environment':
                        body += '\n\nRestore the verification prerequisite identified in the local diagnosis before resuming.'
                    body += (f"\n\nDisputed findings: {', '.join(details.get('disputed_findings', [])) or 'none'}"
                             f"\nRepair cycles: {details['repair_cycles_used']}/{details['max_repair_cycles']}"
                             f"\nLocal worktree: {flow.state.get('worktree')}\nArtifact: {details.get('artifact')}"
                             f"\nResume: `{resume}`")
                if flow.base_movement_notice():
                    body += '\n\n' + flow.base_movement_notice()
                for blocker in exc.details.get('verification_blockers', []):
                    body += '\n\nVerification blocked: ' + blocker['command'] + '\n' + blocker['reason']
                    receipt = exc.details.get('matching_receipts', {}).get(blocker['command'])
                    if receipt and blocker.get('category') in ('evidence', 'policy'):
                        body += '\nInspect the matching controller receipt (SHA-256 ' + receipt + ') against this open requirement.'
                    else:
                        body += '\nManual verification: ' + blocker['manual_command']
                if exc.details.get('environment_failures'):
                    body = ('Verification environment setup failed for ' + ', '.join(exc.details['environment_failures'])
                            + '. Inspect the local verification report and resume after addressing the failure.')
                try:
                    flow.writes.comment(body, 'execution-stop:' + digest(body))
                except ApiError as notice_error:
                    flow.state['error']['notice_error'] = str(notice_error)
            flow.save()
            result = flow.result('uncertain' if exc.code == 'uncertain' else 'partial' if exc.code == 'partial' else exc.code if exc.code in ('automation_failed', 'resource_limit', 'blocked_external') else 'needs_attention',
                               5 if exc.code == 'uncertain' else 4 if exc.code == 'partial' else 3,
                               exc.details.get('next_action', 'recover'), error=flow.state['error'],
                               **{key: exc.details[key] for key in ('stage', 'stop_reason', 'repair_cycles_used', 'max_repair_cycles', 'disputed_findings') if key in exc.details})
            if flow.state.get('execution_trace_version') == 2:
                session_trace.boundary(flow.path, flow.state['id'], result)
            from .session_report import finish
            return finish(flow, result)
