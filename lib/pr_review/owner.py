"""Owner application use cases shared by the terminal and protocol adapters."""
import copy
from contextlib import nullcontext

from .forge_context import owner_change

from .common import ApiError, locked, require_text
from .owner_state import OwnerSession, open_session, discover, toolkit, refresh, validate_settings
from . import owner_git, owner_fixes, owner_publication, owner_commit, owner_completion


COMMANDS = ["owner-publish-report", "owner-report", "owner-open", "owner-import", "owner-discover", "owner-read", "owner-reconcile", "owner-refresh", "owner-mutate", "owner-fix",
            "owner-diff", "owner-prepare-commit", "owner-associate", "owner-prepare", "owner-publish", "owner-recover", "owner-thread-state", "toolkit"]


def dispatch(request):
    name = request["command"]
    if name == "owner-open":
        return open_session(request)
    if name == "owner-import":
        from .owner_import import from_review
        return from_review(request)
    if name == "owner-discover":
        return discover(request)
    if name == "toolkit":
        return toolkit(request)
    session = OwnerSession(request)
    if name == "owner-read":
        return session.view()
    if name == "owner-reconcile":
        # Refresh derives everything from the current saved state under lock;
        # it accepts a stale displayed revision just as owner-read does.
        try:
            with locked(session.execution_lock):
                return owner_completion.reconcile(session, session.load())
        except ApiError as exc:
            if exc.code != "busy":
                raise
            return {**session.view(), "reconciliation": {"status": "busy"}}
    if name == "owner-diff":
        with locked(session.execution_lock) if request.get("current") else nullcontext():
            state = session.load()
            batch = next((b for b in state["batches"] if b["id"] == request.get("batch")), None)
            if not batch:
                raise ApiError("invalid_request", "Choose a batch to inspect.")
            task = next((t for t in batch["tasks"] if t["id"] == request.get("task")), None)
            before = task["before"]["tree"] if task and task.get("before") else batch["baseline"]
            after = task.get("after", batch["checkpoint"])["tree"] if task else batch["checkpoint"]["tree"]
            if request.get("unit"):
                unit = next((u for u in batch.get("commit_plan", {}).get("units", []) if u["id"] == request["unit"]), None)
                if not unit:
                    raise ApiError("invalid_target", "Choose a saved logical fix commit to inspect.")
                before, after = unit["before_tree"], unit["tree"]
            if request.get("current"):
                session.check(request, state)
                before = batch["checkpoint"]["tree"]
                after = owner_git.checkpoint(session, state, "inspect current partial changes")["tree"]
            return {"diff": owner_git.diff(session, before, after), "before": before, "after": after}
    if name not in COMMANDS:
        raise ApiError("invalid_request", "Unknown owner command.")
    with locked(session.execution_lock):
        state = session.load()
        session.check(request, state)
        if name in ("owner-report", "owner-publish-report"):
            from .owner_reports import generate
            batch = next((b for b in state['batches'] if b['id'] == request.get('batch')), None) if request.get('batch') else (state['batches'][-1] if state['batches'] else None)
            if batch is None:
                raise ApiError('invalid_request', 'Choose an existing Owner batch.')
            if name == 'owner-publish-report':
                from .owner_reports import publish
                with locked(session.repo.lock):
                    return publish(session, state, batch)
            fields, _ = generate(session, state, batch)
            session.save(state)
            return dict(fields, batch=batch['id'])
        if name == "owner-fix":
            return owner_fixes.execute(session, state, request)
        if name == "owner-refresh":
            refresh(session, state)
            if any(r.get("commits") and r["status"] != "published" for r in state["replies"]):
                owner_publication.invalidate(session, state, owner_git.fetch_head(session, state))
                session.save(state)
            # A user can commit and push in Magit, then go straight to G.
            return owner_completion.reconcile(session, state)
        if name == "owner-mutate":
            return mutate(session, state, request)
        if name == "owner-associate":
            return owner_publication.associate(session, state, request)
        if name == "owner-prepare-commit":
            return owner_commit.prepare(session, state, request)
        with locked(session.repo.lock):
            if name == "owner-thread-state":
                return thread_state(session, state, request)
            if name == "owner-prepare":
                return owner_publication.prepare(session, state)
            if name == "owner-publish":
                return owner_publication.publish(session, state, request)
            if name == "owner-recover":
                return owner_publication.recover(session, state)
    raise ApiError("invalid_request", "Unknown owner command.")


def mutate(session, state, request):
    action = request.get("operation")
    if action == "task-boundary":
        from . import owner_release
        batch = next((b for b in state['batches'] if b['id'] == request.get('batch')), None)
        if not batch:
            raise ApiError('invalid_request', 'Choose an existing active Owner batch.')
        if not owner_release.record_task_boundary(batch, request):
            return session.view(state)
    elif action == "settings":
        if "expected_settings" in request and validate_settings(request["expected_settings"]) != state["settings"]:
            raise ApiError("settings_changed", "Owner settings changed while editing; reopen configuration before saving.")
        if "reuse_fixer" in request:
            if type(request["reuse_fixer"]) is not bool:
                raise ApiError("invalid_request", "reuse_fixer requires a boolean.")
            if request.get("expected_reuse_fixer", state.get("reuse_fixer", True)) != state.get("reuse_fixer", True):
                raise ApiError("settings_changed", "Fixer continuity changed while editing.")
            state["reuse_fixer"] = request["reuse_fixer"]
        state["settings"] = validate_settings(request.get("settings"))
        state.pop("uses_default_codex", None)
    elif action in ("acknowledge", "defer", "restore", "handled"):
        for item in session.items(state, request.get("items")):
            if action == "acknowledge":
                item["unread"] = False
            else:
                owner_completion.manual_triage(state, item)
                item["triage"] = {"defer": "deferred", "restore": "attention", "handled": "handled"}[action]
                item["queued"] = action == "restore"
            item["attention"] = item["triage"] == "attention" and bool(item.get("queued") or item["unread"] or item.get("change_requested") or
                (item["kind"] == "thread" and item.get('resolvable', True) and not item["is_resolved"]))
    elif action == "reply":
        item = session.items(state, [request.get("item")])[0]
        body = require_text(request.get("body"), "reply body")
        state["replies"].append(owner_publication.new_reply(item, body, human_edited=True))
    elif action in ("edit", "stage", "unstage", "acknowledge-reply"):
        ids = request.get("replies") or [request.get("reply")]
        if not isinstance(ids, list) or any(not isinstance(k, str) for k in ids) or len(set(ids)) != len(ids):
            raise ApiError("invalid_request", "Choose distinct replies.")
        pending = {a["reply"] for a in state["actions"] if a["status"] in ("ambiguous", "submitting")}
        for identity in ids:
            reply = next((r for r in state["replies"] if r["id"] == identity), None)
            if not reply or reply["status"] == "published" or identity in pending:
                raise ApiError("immutable_reply", "Choose an unpublished reply without an uncertain submission.")
            if action == "edit":
                body = require_text(request.get("body"), "reply body")
                if body != reply["body"]:
                    reply["versions"].append(reply["body"])
                    reply.update(body=body, status="unstaged", human_edited=True)
            elif action == "acknowledge-reply":
                item = session.items(state, [reply["source"]])[0]
                reply["fingerprint"] = item["fingerprint"]
                reply.pop("needs_attention", None)
                reply["status"] = "unstaged"
            elif action == "stage":
                if not state.get("metadata"):
                    raise ApiError("refresh_required", "Refresh the forge before staging replies.")
                owner_publication.blockers(session, state, reply, owner_change(state)['source']['head'], allow_unpushed=True)
                reply["status"] = "staged"
            else:
                reply["status"] = "unstaged"
    else:
        raise ApiError("invalid_request", "Unknown owner mutation.")
    state.pop("prepared", None)
    session.save(state)
    return session.view(state)


def thread_state(session, state, request):
    item = copy.deepcopy(session.items(state, [request.get("item")])[0])
    desired = request.get("resolved")
    if item["kind"] != "thread" or type(desired) is not bool:
        raise ApiError("invalid_request", "Choose a thread and resolution state.")
    refresh(session, state)
    fresh = session.items(state, [item["key"]])[0]
    if fresh.get('resolvable') is False:
        raise ApiError('unsupported_operation', 'This discussion cannot be resolved or reopened.')
    if fresh["is_resolved"] is desired:
        from .conversations import accept_observed
        from .owner_state import reconcile_resolved_feedback
        accept_observed(state, fresh)
        reconcile_resolved_feedback(state, state['feedback'])
        session.save(state)
        return session.view(state)
    if fresh["fingerprint"] != item["fingerprint"] or fresh["is_resolved"] != item["is_resolved"]:
        raise ApiError("stale_discussion", "Thread changed; inspect refreshed discussion and invoke again.")
    if not fresh.get("can_resolve" if desired else "can_unresolve"):
        raise ApiError("permission_denied", "The forge does not permit this thread action.")
    from .conversations import change
    from .owner_state import reconcile_resolved_feedback
    confirmed, _ = change(session, state, fresh, desired, lambda: refresh(session, state),
                          lambda: next((i for i in state['feedback'] if i['key'] == item['key']), None),
                          on_pending=lambda: reconcile_resolved_feedback(state, state['feedback']))
    if not confirmed:
        raise ApiError('uncertain_thread_state', 'Thread action has not been confirmed by read-back; no retry sent.')
    reconcile_resolved_feedback(state, state['feedback'])
    session.save(state)
    return session.view(state)
