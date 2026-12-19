"""Owner sessions and local triage, independent of reviewer generations."""
import copy
import re
from pathlib import Path

from . import owner_depth
from .common import ApiError, digest, git, locked, now, read_json, require_text, state_root
from .repository import Repository, normalize_remote
from .settings import (DEFAULTS, derive_final_review, final_review_from, resolve as resolve_reviewer_settings,
                       validate_final_review)
from .storage import write_json


def root():
    return state_root() / "owners-v1"


def default_settings(request):
    defaults = request.get("defaults") or {}
    if not isinstance(defaults, dict):
        raise ApiError("invalid_request", "Owner defaults must be a settings object.")
    resolved = resolve_reviewer_settings({"defaults": defaults})["settings"]
    value = resolved["processing"]
    # New work uses the common reviewer and synthesis defaults for final verification.
    return {"fix": dict(value), "review": dict(value), "final_review": final_review_from(resolved),
            "verification": "focused"}


def validate_settings(value):
    """``review`` configures focused task checks only; ``final_review`` the shared engine.

    A value without ``final_review`` stays valid; its effective configuration is
    derived by ``effective_settings`` and is never written back.
    """
    if not isinstance(value, dict) or value.get("verification") != "focused":
        raise ApiError("invalid_request", "Owner verification must be focused.")
    result = {"verification": "focused"}
    if "recovery_limit_seconds" in value:
        limit = value["recovery_limit_seconds"]
        if type(limit) is not int or limit <= 0:
            raise ApiError("invalid_request", "Recovery time limit must be positive seconds.")
        result["recovery_limit_seconds"] = limit
    for role in ("fix", "review", "recovery"):
        if role == "recovery" and role not in value:
            continue
        choice = value.get(role)
        if not isinstance(choice, dict) or choice.get("provider") not in ("claude", "codex"):
            raise ApiError("invalid_request", "Choose Claude or Codex for each owner role.")
        result[role] = {key: require_text(choice.get(key), key) for key in ("provider", "model", "effort")}
        if any(v.startswith("-") or any(ord(c) < 32 for c in v) for v in result[role].values()):
            raise ApiError("invalid_request", "Invalid owner provider setting.")
        if role == 'recovery' and choice.get('inherited') is True:
            result.pop(role)
    if value.get("final_review") is not None:
        result["final_review"] = validate_final_review(value["final_review"])
        if "depth" in value["final_review"]:
            depth = value["final_review"]["depth"]
            if depth not in ("low", "medium", "max"):
                raise ApiError("invalid_request", "Owner final_review.depth must be low, medium or max.")
            result["final_review"]["depth"] = depth
    return result


def effective_settings(settings):
    """Settings with the configuration that will actually run, including for legacy values."""
    result = copy.deepcopy(settings)
    if isinstance(result.get("review"), dict):
        result.setdefault("recovery", dict(result["review"], inherited=True))
    if result.get("final_review") is None:
        try:
            result["final_review"] = derive_final_review(result["review"])
        except (KeyError, TypeError):
            pass  # an incomplete legacy value has no derivable review; display and validation report it
    return result


RECOVERY_SETTINGS = ('recovery', 'recovery_limit_seconds')


def update_recovery_settings(settings, current):
    for key in RECOVERY_SETTINGS:
        if key in current:
            settings[key] = copy.deepcopy(current[key])
        else:
            settings.pop(key, None)


def execution_settings(settings):
    """Effective model choices of a batch, excluding the always-current supervisor settings."""
    effective = effective_settings(settings)
    # Depth is selected once, independently of resumable provider choices.
    effective.get("final_review", {}).pop("depth", None)
    return {key: value for key, value in effective.items() if key not in RECOVERY_SETTINGS}


def settings_differ(saved, current):
    """Whether resuming with ``current`` changes a model choice, not only its representation."""
    return execution_settings(saved) != execution_settings(current)


def settings_change(before, after):
    """Changed execution choices as display lines, plus whether fix and final review changed."""
    old, new = execution_settings(before), execution_settings(after)
    label = lambda choice: (f"{choice['provider']}/{choice['model']} ({choice['effort']})"
                            if isinstance(choice, dict) else "none")
    lines = [f"{name} {label(old.get(role))} → {label(new.get(role))}"
             for role, name in (("fix", "implementation"), ("review", "task checks")) if old.get(role) != new.get(role)]
    final_old, final_new = old.get("final_review") or {}, new.get("final_review") or {}
    slots_old = {s["id"]: s for s in final_old.get("reviewer_slots", [])}
    slots_new = {s["id"]: s for s in final_new.get("reviewer_slots", [])}
    for slot in sorted(slots_old.keys() | slots_new.keys()):
        if slots_old.get(slot) != slots_new.get(slot):
            lines.append(f"final {slot} {label(slots_old.get(slot))} → {label(slots_new.get(slot))}")
    if final_old.get("synthesis") != final_new.get("synthesis"):
        lines.append(f"final synthesis {label(final_old.get('synthesis'))} → {label(final_new.get('synthesis'))}")
    if final_old.get("synthesis_tests") != final_new.get("synthesis_tests"):
        lines.append(f"synthesis tests {final_old.get('synthesis_tests')} → {final_new.get('synthesis_tests')}")
    return lines, old.get("fix") != new.get("fix"), final_old != final_new


def issue_settings(settings):
    """Effective harness and acceptance choices, excluding unused task checks."""
    effective = execution_settings(settings)
    return {key: effective[key] for key in ('fix', 'final_review')}


def local_repository(request):
    from .review_target import resolve
    resolved = resolve(request)
    if not resolved['forge_project']:
        raise ApiError('invalid_request', 'Choose a repository from this checkout\'s remotes.')
    return Repository.resolve(resolved['pr'], resolved['repository'], request.get('cwd', '.'),
                              resolved['forge_project']['forge'])


def open_session(request):
    repo = local_repository(request)  # Explicit identity: no remote read on open.
    worktrees = [Path(line[9:]).resolve() for line in repo.git("worktree", "list", "--porcelain").stdout.splitlines()
                 if line.startswith("worktree ")]
    if any(root().is_relative_to(path) for path in worktrees):
        raise ApiError("invalid_session", "Artifacts must be outside repository worktrees; set XDG_STATE_HOME.")
    path = root() / digest([str(repo.common), repo.project.storage_key])[:32] / f"pr-{repo.pr}"
    with locked(path / ".state.lock"):
        if not (path / "session.json").exists():
            settings = default_settings(request)
            defaults = request.get("defaults") or {}
            write_json(path / "session.json", {
                "kind": "owner", "format_version": 1, "sequence": 0, "created_at": now(),
                "repository": repo.identity, "forge_project": repo.project.saved(), "pr": repo.pr, "url": repo.url,
                "cwd": str(repo.cwd), "git_common_dir": str(repo.common),
                "settings": settings, "checked_at": None, "viewer": None,
                # An explicit choice can equal the built-in model, even on a review handoff.
                "uses_default_codex": not any(defaults.get(k) is not None
                                              for k in ("codex_model", "processing", "reviewer_slots")),
                "feedback": [], "batches": [], "replies": [], "actions": [], "worktree": None})
    return OwnerSession({"session": str(path)}).view()


def discover(request):
    from .forge import restore
    from .review_target import target, project_for
    project, number = (target(request['pr'], request.get('repository'), request.get('forge'))
                       if request.get('pr') else
                       (project_for(request['repository'], request.get('forge')) if request.get('repository') else None, None))
    common = git(["rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=request.get("cwd", ".")).stdout.strip()
    values = []
    for file in root().glob("*/pr-*/session.json"):
        try:
            value = read_json(file, {})
        except ApiError:
            continue
        if not isinstance(value, dict) or value.get("git_common_dir") != common:
            continue
        try:
            saved = restore(value)
        except (ApiError, KeyError):
            continue
        if project and saved != project:
            continue
        if request.get('forge') and saved.forge != request['forge']:
            continue
        if number and value.get('pr') != number:
            continue
        values.append({k: value.get(k) for k in ("repository", "pr", "url", "checked_at", "created_at")})
        values[-1]["session"] = str(file.parent)
        values[-1]['forge_project'] = saved.saved()
    return {"sessions": values}


def toolkit(request):
    common = git(["rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=request.get("cwd", ".")).stdout.strip()
    identity = request.get("repository")
    if not identity:
        remotes = git(["config", "--get-regexp", r"^remote\..*\.url$"], cwd=request.get("cwd", "."), check=False)
        names = {normalize_remote(line.split(None, 1)[1]) for line in remotes.stdout.splitlines()}
        names.discard("")
        if len(names) == 1:
            identity = names.pop()
        elif 'toolkit' in request:
            raise ApiError('invalid_request', 'Choose a repository before saving its toolkit preference.', repositories=sorted(names))
    forge = request.get('forge')
    if identity:
        from .review_target import project_for
        project = project_for(identity, forge)
        identity, forge = project.repository, project.forge
    path = state_root() / "toolkits" / (digest([common, identity]) + ".json")
    with locked(path.with_suffix(".lock")):
        if "toolkit" in request:
            if request["toolkit"] not in ("reviewer", "owner"):
                raise ApiError("invalid_request", "Choose Reviewer or Owner.")
            write_json(path, {"toolkit": request["toolkit"]})
        return {**read_json(path, {"toolkit": "reviewer"}), "branch_sync": forge == "github"}


def fingerprint(item, viewer=None):
    comments = item.get("comments", [])
    if viewer:
        comments = [c for c in comments if c.get("author", "").lower() != viewer.lower()]
    if item.get('owner_semantic'):
        comments = [{key: c.get(key) for key in ('id', 'author', 'body', 'created_at')}
                    for c in comments if not c.get('system')]
    return digest([item["key"], comments])


def feedback_fingerprint(item, state, viewer):
    """Exclude only unchanged, confirmed replies published by this owner session."""
    from .forge import adapter, restore
    publication = adapter(restore(state).forge).publication
    receipts = {}
    for reply in state['replies']:
        if (reply.get('status') != 'published' or reply.get('source') != item['key']
                or not reply.get('receipt') or reply.get('target', {}).get('kind') != 'reply'
                or reply['target'].get('root_id') != item.get('root_id')):
            continue
        for evidence in [reply.get('evidence') or publication.owner_receipt(reply['receipt']),
                         *reply.get('historical_evidence', [])]:
            receipts[evidence['id']] = evidence
    def own_receipt(comment):
        receipt = receipts.get(comment.get("id"), {})
        return (item.get("kind") == "thread" and comment.get("id") != item.get("root_id")
                and comment.get("author", "").lower() == viewer.lower()
                and receipt.get("author", "").lower() == viewer.lower()
                and comment.get("body") == receipt.get("body"))
    return fingerprint({**item, "comments": [c for c in item.get("comments", []) if not own_receipt(c)]})


def reconcile_resolved_feedback(state, items):
    """Finish resolved, verified remote fixes; reopen them when evidence changes."""
    from .conversations import pending
    latest = {key: batch for batch in state["batches"] for key in batch["items"]}
    for item in items:
        batch = latest.get(item["key"], {})
        proof = None
        if (item.get("kind") == "thread" and item.get("is_resolved") and not item.get("missing")
                and not any(intent["item"] == item["key"] for intent in pending(state))
                and batch.get("status") == "ready"
                and not batch.get("integrity_failure")
                and not batch.get("commit_execution", {}).get("inspection_required")
                and batch.get("review", {}).get("complete") is True
                and not batch["review"].get("blocking")
                and item["key"] in batch.get("verified_items", [])
                and batch.get("verified_fingerprints", {}).get(item["key"]) == item["fingerprint"]
                and any(r.get("source") == item["key"] and r.get("batch") == batch["id"]
                        and r.get("status") == "published" and r.get("commits")
                        and r.get("fingerprint") == item["fingerprint"] for r in state["replies"])):
            proof = {"batch": batch["id"], "fingerprint": item["fingerprint"]}
        field = 'remote_completion' if item.get('owner_semantic') else 'github_completion'
        previous = item.pop(field, None)
        override = item.get("completion_override")
        if proof:
            item[field] = proof
            if override != proof:
                item.update(triage="handled", attention=False, queued=False, unread=False)
        elif previous and override != previous and item["triage"] == "handled":
            item.update(triage="attention", attention=not item.get("missing"), unread=True)


def feedback_body(body):
    """Hide our standalone receipt markers without changing stored remote text."""
    return re.sub(
        r"(?m)^<!-- (?:pr-review generation=[^\s<>]+ head=[0-9a-f]{40,64}"
        r"|pr-owner session=[0-9a-f]{24}) action=[^\s<>]+ -->[ \t]*(?:\r?\n[ \t]*)*\Z",
        "", body).strip()


def active_feedback_keys(batch):
    """Keep skipped feedback as history without blocking the remaining work."""
    skipped = {key for task in batch.get('tasks', []) if task['status'] == 'skipped' for key in task['items']}
    retained = {key for task in batch.get('tasks', []) if task['status'] != 'skipped' for key in task['items']}
    return [key for key in batch['items'] if key not in skipped or key in retained]


def fixing_availability(session, state):
    if session.repo.project.forge != 'gitlab':
        return dict(available=True, reason=None)
    change = state.get('change')
    reason = None
    if not change:
        reason = 'Refresh GitLab to check whether fixing is available.'
    elif change.get('state') != 'open':
        reason = 'Fixing requires an open MR.'
    elif change.get('cross_project'):
        reason = 'Fork MRs support feedback and conversations; fixing requires a same-project MR.'
    elif change['source'].get('project') != session.repo.project.saved():
        reason = 'Fixing requires a known, accessible source project matching the target project.'
    elif not change['source'].get('branch'):
        reason = 'Fixing requires a known source branch.'
    return dict(available=reason is None, reason=reason)


def require_fixing(session, state):
    available = fixing_availability(session, state)
    if not available['available']:
        raise ApiError('fixing_unavailable', available['reason'])


def _cancelled_planner(attempt, baseline_tree):
    """A cancelled read-only planning call produced no plan or candidate."""
    before = attempt.get("before") or {}
    after = attempt.get("after")
    return (attempt.get("role") == "plan" and attempt.get("status") == "interrupted"
            and not attempt.get("result") and baseline_tree and before.get("tree") == baseline_tree
            and (after is None or after.get("tree") == baseline_tree))


def can_retry_final_recovery(batch):
    statuses = {task.get('status') for task in batch.get('tasks', [])}
    return (batch.get('status') == 'paused' and bool(batch.get('recovery_stop')) and not batch.get('release_question')
            and not batch.get('scope_question') and batch.get('execution_kind') != 'issue_harness' and not batch.get('discussion_stale')
            and batch.get('supervision', {}).get('phase') != 'stopped'
            and 'complete' in statuses and statuses <= {'complete', 'skipped'}
            and not any(task.get('recovery_stop') for task in batch['tasks']))


def superseded_batches(state):
    """Identify unused batches whose unchanged feedback has newer verification."""
    feedback = {i["key"]: i for i in state.get("feedback", [])}
    batches = state["batches"]
    result = {}
    for index, batch in enumerate(batches):
        checkpoint = batch.get("checkpoint", {})
        if (batch.get("status") not in ("paused", "interrupted") or not batch.get("items")
                or any(batch.get(k) for k in ("tasks", "plans", "plan_rejections",
                                               "commit_execution", "integrity_failure"))
                or checkpoint.get("label") != "batch baseline"
                or any(not _cancelled_planner(a, checkpoint.get("tree")) for a in batch.get("attempts", []))):
            continue
        replacements = []
        for key in batch["items"]:
            item = feedback.get(key, {})
            newer = next((b for b in reversed(batches[index + 1:]) if key in b["items"]), {})
            expected = batch.get("fingerprints", {}).get(key)
            if (not expected or item.get("missing") or item.get("fingerprint") != expected
                    or newer.get("status") != "ready" or newer.get("integrity_failure")
                    or newer.get("discussion_stale")
                    or newer.get("commit_execution", {}).get("inspection_required")
                    or newer.get("review", {}).get("complete") is not True
                    or newer["review"].get("blocking")
                    or key not in newer.get("verified_items", [])
                    or newer.get("verified_fingerprints", {}).get(key) != expected):
                break
            if newer["id"] not in replacements:
                replacements.append(newer["id"])
        else:
            result[batch["id"]] = replacements
    return result


class OwnerSession:
    def __init__(self, request):
        self.path = Path(require_text(request.get("session"), "session")).resolve()
        if not self.path.is_relative_to(root().resolve()):
            raise ApiError("invalid_session", "Choose a saved owner session.")
        self.lock = self.path / ".state.lock"
        self.file = self.path / "session.json"
        self.manifest = self.load()
        from .forge import restore
        project = restore(self.manifest, request.get("forge"))
        if request.get('repository'):
            from .review_target import project_for
            if project_for(request['repository'], project.forge) != project:
                raise ApiError('invalid_request', 'Repository conflicts with saved Owner session.')
        self.repo = Repository.resolve(self.manifest["pr"], self.manifest["repository"], self.manifest["cwd"], project.forge)
        if str(self.repo.common) != self.manifest["git_common_dir"]:
            raise ApiError("invalid_session", "Owner checkout identity changed.")
        self.execution_lock = self.repo.common / "pr-owner-locks" / (digest([self.repo.identity, self.repo.pr]) + ".lock")

    def load(self):
        value = read_json(self.file)
        if not isinstance(value, dict) or value.get("kind") != "owner" or value.get("format_version") != 1:
            raise ApiError("invalid_session", "Unsupported or missing owner session.")
        return value

    def check(self, request, state):
        if request.get("revision") != state["sequence"]:
            raise ApiError("stale_revision", "Owner state changed; reload before retrying.")

    def save(self, state):
        # Mutating use cases hold execution_lock; state locks are short.
        with locked(self.lock):
            current = self.load()
            if current["sequence"] != state["sequence"]:
                raise ApiError("stale_revision", "Owner state changed; saved work was retained.")
            if state["batches"] or state["settings"] != current["settings"]:
                state.pop("uses_default_codex", None)
            state["sequence"] += 1
            state["updated_at"] = now()
            write_json(self.file, state)
            self.manifest = state

    def view(self, state=None):
        result = copy.deepcopy(state or self.load())
        result["model_defaults"] = {p: DEFAULTS[p + "_model"] for p in ("codex", "claude")}
        from .forge import capabilities
        result['forge_project'] = self.repo.project.saved()
        result['capabilities'] = capabilities(self.repo.project.forge, 'owner')
        result['fixing'] = fixing_availability(self, result)
        superseded = superseded_batches(result)
        from . import owner_recovery, owner_scope
        from .session_report import saved_summary
        for batch in result["batches"]:
            if question := owner_scope.pending(batch):
                batch['scope_question'] = question
            batch['can_investigate_recovery'] = batch['id'] not in superseded and bool(
                owner_recovery.investigable_stops(batch, result['settings']))
            batch['can_retry_final_recovery'] = batch['id'] not in superseded and can_retry_final_recovery(batch)
            if batch.get("execution_report"):
                batch["execution_report"] = saved_summary(batch["execution_report"])
            batch.pop("superseded_by", None)
            if batch["id"] in superseded:
                batch["superseded_by"] = superseded[batch["id"]]
        for item in result["feedback"]:
            for comment in item.get("comments", []):
                comment["display_body"] = feedback_body(comment["body"])
        # Display what will actually run, including for legacy sessions and frozen batches.
        result["effective_settings"] = effective_settings(result["settings"])
        if not result.get("issue_workflow") and result["effective_settings"].get("final_review"):
            result["effective_settings"]["final_review"].setdefault("depth", "medium")
        for batch in result["batches"]:
            if isinstance(batch.get("settings"), dict) and "review" in batch["settings"]:
                effective = batch["effective_settings"] = effective_settings(batch["settings"])
                if effective.get("final_review"):
                    effective["final_review"].pop("depth", None)
                    if not batch.get("verify_only") and batch.get("execution_kind") != "issue_harness":
                        effective["final_review"]["depth"] = batch.get("review_depth", "max")
                        batch["review_phase"] = owner_depth.phase(batch)
                if batch.get('execution_kind') != 'issue_harness' and batch.get('status') in ('paused', 'interrupted', 'running'):
                    update_recovery_settings(effective, result['settings'])
                    effective.setdefault('recovery', dict(batch['settings']['review'], inherited=True))
                # Resume uses the session's current choices for this batch's unfinished work.
                batch.pop('settings_pending', None)
                if (batch.get('execution_kind') != 'issue_harness' and batch.get('status') != 'ready'
                        and batch['id'] not in superseded and not batch.get('commit_execution')
                        and settings_differ(batch['settings'], result['settings'])):
                    batch['settings_pending'] = True
        from . import usage
        result['usage'] = usage.summary(usage.owner_root(self, result))
        result.update(session=str(self.path), revision=result.pop("sequence"))
        return result

    def items(self, state, keys):
        if not isinstance(keys, list) or not keys or any(not isinstance(k, str) for k in keys) or len(set(keys)) != len(keys):
            raise ApiError("invalid_request", "Select distinct feedback items.")
        found = {i["key"]: i for i in state["feedback"]}
        if any(k not in found or found[k].get("missing") for k in keys):
            raise ApiError("invalid_target", "Feedback is no longer available; refresh first.")
        return [found[k] for k in keys]


def refresh(session, state):
    """Fetch first, then atomically replace local context; failure retains cache."""
    from .discussion import fetch
    repo = session.repo
    from .forge_context import legacy_metadata
    change, account = repo.forge.owner_context(repo)
    metadata = legacy_metadata(change)
    source = change['source']['project']
    target = source['host'] + '/' + source['path'] if source else ''
    branch = change['source'].get('branch')
    if branch:
        repo.git('check-ref-format', 'refs/heads/' + branch)
    elif repo.project.forge != 'gitlab':
        require_text(branch, 'head branch')
    from .forge import check_account
    check_account(state.get("forge_account"), account, state.get("viewer"))
    if state.get("viewer") is None:
        state["forge_account"] = account
    viewer = account["username"]
    if state.get("viewer") and state["viewer"].lower() != viewer.lower():
        raise ApiError("account_changed", "The forge account changed; return to the owner session's original account.")
    discussion, raw_discussion = (repo.forge.owner_discussion(repo, account)
                                  if hasattr(repo.forge, 'owner_discussion') else fetch(repo))
    anchors = repo.forge.anchors(raw_discussion)
    previous = {i["key"]: i for i in state["feedback"]}
    latest = {}
    for item in discussion["items"]:
        if item["kind"] == "review" and item.get("state") in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            c = item["comments"][0]
            author = c["author"].lower()
            prior = latest.get(author)
            if not prior or (c["created_at"], c["id"]) > prior[0]:
                latest[author] = ((c["created_at"], c["id"]), item["key"])
    items, changed = [], set()
    for item in discussion["items"]:
        old = previous.pop(item["key"], {})
        if item["kind"] == "thread":
            item["diff_hunk"] = anchors.get(item["root_id"], {}).get("diff_hunk", "")
        incoming = [c for c in item["comments"] if not c.get('system') and c["author"].lower() != viewer.lower() and feedback_body(c["body"])]
        actionable = any(not c.get('system') and feedback_body(c["body"]) for c in item["comments"])
        own_only = bool(actionable and not incoming)
        notification = fingerprint(item, viewer)
        content = feedback_fingerprint(item, state, viewer)
        if not old or feedback_fingerprint(old, state, viewer) != content:
            changed.add(item["key"])
        item.update(fingerprint=content, notification=notification,
                    triage=old.get("triage", "attention" if incoming else "available" if own_only else "handled"),
                    queued=old.get("queued", False), own_only=own_only,
                    unread=old.get("unread", bool(incoming)))
        for field in ("github_completion", "remote_completion", "completion_override"):
            if field in old:
                item[field] = old[field]
        # Older sessions kept own-only comments as non-actionable history.
        if own_only and "own_only" not in old and old.get("triage") == "handled" and not old.get("actionable"):
            item["triage"] = "available"
        if old and notification != old.get("notification") and incoming:
            item.update(triage="attention", unread=True)
        item["actionable"] = bool(actionable)
        item["change_requested"] = (item.get("state") == "CHANGES_REQUESTED" and
            latest.get(item["comments"][0]["author"].lower(), (None, None))[1] == item["key"])
        if item["change_requested"] and not old:
            item["triage"] = "attention"
        if (not actionable and not item["change_requested"]
                and any(c["body"].strip() for c in item["comments"])):
            item.update(triage="handled", unread=False, queued=False)
        item["attention"] = item["triage"] == "attention" and bool(
            item["queued"] or item["unread"] or item["change_requested"] or
            (item["kind"] == "thread" and item.get('resolvable', True) and not item["is_resolved"]))
        items.append(item)
    for old in previous.values():
        if old["kind"] in ("local_review", "issue_plan"):
            items.append(old)
            continue
        old.update(missing=True, attention=False)
        items.append(old)
        changed.add(old["key"])
    for reply in state["replies"]:
        if reply["status"] != "published" and reply["source"] in changed:
            reply.update(status="unstaged", needs_attention="Discussion changed; inspect and acknowledge before staging.")
    current = {i["key"]: i for i in items}
    for batch in state["batches"]:
        batch["discussion_stale"] = any(
            key not in current or current[key].get("missing")
            or current[key]["fingerprint"] != batch["fingerprints"].get(key)
            for key in active_feedback_keys(batch))
    from .conversations import reconcile
    reconcile(state, items)
    reconcile_resolved_feedback(state, items)
    push_target = {"repository": target, "branch": branch}
    previous_target = state.get("push_target", {})
    if all(previous_target.get(k) == v for k, v in push_target.items()) and "remotes" in previous_target:
        push_target["remotes"] = previous_target["remotes"]
    state.update(feedback=items, metadata=metadata, change=change, viewer=viewer, checked_at=now(), push_target=push_target)
    snapshot = session.path / "context" / (digest([metadata, discussion]) + ".json")
    write_json(snapshot, {"metadata": metadata, "discussion": discussion, "checked_at": state["checked_at"]})
    state["context"] = str(snapshot)
    session.save(state)
    return changed
