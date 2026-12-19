"""Explicit owner commands, including opt-in commits; push/publication stay explicit."""
import argparse
import json
from pathlib import Path
import sys

from .application import dispatch
from .common import ApiError
from .events import event_sink
from .processes import cancellation_scope


def main(argv):
    parser = argparse.ArgumentParser(prog="pr-review owner")
    actions = ["publish-report", "report", "open", "import", "discover", "read", "reconcile", "refresh", "fix", "resume", "answer", "task-boundary", "diff", "prepare-commit", "associate", "prepare", "publish", "recover", "triage", "reply", "settings", "resolve", "reopen", "cancel"]
    parser.add_argument("pr", nargs="?", help="PR number or URL (optional with --session)")
    parser.add_argument("action", nargs="?", default="read", choices=actions)
    parser.add_argument("--session")
    parser.add_argument("--forge")
    parser.add_argument("-R", "--repo", dest="repository")
    parser.add_argument("--item", dest="items", action="append")
    parser.add_argument("--batch")
    parser.add_argument("--question-id", help="identity of the pending release decision")
    parser.add_argument("--release-choice", choices=("require", "defer", "boundary"))
    parser.add_argument("--release-boundary", help="maintainer-defined release boundary for this batch")
    parser.add_argument("--task")
    parser.add_argument("--blocker", help="exact blocking finding from the saved task review")
    parser.add_argument("--unit", help="logical fix commit to prepare or inspect")
    parser.add_argument("--skip", action="append", default=[])
    parser.add_argument("--adopt", action="store_true")
    parser.add_argument("--replan", action="store_true")
    parser.add_argument("--verify-only", action="store_true")
    committing = parser.add_mutually_exclusive_group()
    committing.add_argument("--auto-commit", dest="auto_commit", action="store_true", default=None)
    committing.add_argument("--no-auto-commit", dest="auto_commit", action="store_false")
    parser.add_argument("--current", action="store_true", help="inspect partial changes since the batch checkpoint")
    parser.add_argument("--operation-id", help="operation to cancel")
    parser.add_argument("--commit", dest="commits", action="append")
    parser.add_argument("--confirm", dest="token", help="exact token from prepare; required to publish")
    parser.add_argument("--trust-agent-config", dest="trusted_snapshot")
    parser.add_argument("--operation", choices=["acknowledge", "defer", "restore", "handled", "stage", "unstage", "acknowledge-reply", "edit"])
    parser.add_argument("--reply", dest="reply_id")
    parser.add_argument("--body-file")
    parser.add_argument("--settings-file")
    parser.add_argument("--review-session", help="source reviewer session for import")
    parser.add_argument("--comment", dest="comments", action="append", help="saved reviewer comment to import; repeat for a group")
    parser.add_argument("--generation", help="source reviewer generation for import")
    parser.add_argument("--revision", help="source reviewer revision for import")
    args = vars(parser.parse_args(argv))
    from .forge import adapter
    try:
        adapter(args.get("forge"))
    except ApiError as exc:
        print("Error: " + str(exc), file=sys.stderr)
        return 1
    if args["action"] == "read" and args.get("pr") in actions:
        args["action"], args["pr"] = args["pr"], None
    announced_checkouts = set()
    def progress(kind, **fields):
        if fields.get("checkout"):
            if fields["checkout"] in announced_checkouts:
                return
            announced_checkouts.add(fields["checkout"])
        if kind == "progress":
            print(fields["message"], file=sys.stderr, flush=True)
        elif kind == "started":
            print("Operation: " + fields["operation_id"], file=sys.stderr, flush=True)
    def check_target(view):
        from .forge import restore
        from .review_target import target, project_for
        project = restore(view, args.get('forge'))
        if args['pr']:
            requested, number = target(args['pr'], args.get('repository'), project.forge)
            if number != view['pr'] or (requested and requested != project):
                raise ApiError('invalid_request', 'The requested change differs from the selected owner session.')
        if args["repository"] and project_for(args['repository'], project.forge) != project:
            raise ApiError("invalid_request", "The requested repository differs from the selected owner session.")
    try:
        with event_sink(progress), cancellation_scope():
            if args["action"] == "import":
                if not args["review_session"] or args["session"]:
                    raise ApiError("invalid_request", "Use --review-session for import; its PR determines the owner destination.")
                source = dispatch({"command": "read", "session": args["review_session"], "generation": args["generation"], 'forge': args.get('forge')})
                check_target(source)
                result = dispatch({"command": "owner-import", "session": source["session"], "generation": source["generation"],
                                   "revision": args["revision"] or source["revision"], "comments": args["comments"], 'forge': args.get('forge')})
                print(json.dumps(result, indent=2))
                return 0
            if args["action"] in ("discover", "cancel"):
                command = "cancel" if args["action"] == "cancel" else "owner-discover"
                print(json.dumps(dispatch({"command": command, **{k: v for k, v in args.items() if v is not None}}), indent=2))
                return 0
            if args["session"]:
                view = dispatch({"command": "owner-read", "session": args["session"], 'forge': args.get('forge')})
                check_target(view)
            else:
                view = dispatch({"command": "owner-open", "pr": args["pr"], "repository": args["repository"], 'forge': args.get('forge')})
            action = args.pop("action")
            if args.get("auto_commit") is not None and action not in ("fix", "resume"):
                raise ApiError("invalid_request", "Commit mode flags apply only to fix or resume.")
            request = {k: v for k, v in args.items() if v is not None}
            request.update(session=view["session"], revision=view["revision"], command="owner-" + action)
            if action == "open":
                request["command"] = "owner-read"
            if action == "prepare-commit" and args.get("items"):
                if len(args["items"]) != 1:
                    raise ApiError("invalid_request", "Choose one feedback item, or use --batch for its next logical commit.")
                request["item"] = args["items"][0]
            if action in ("resolve", "reopen"):
                request.update(command="owner-thread-state", resolved=action == "resolve", item=(args.get("items") or [None])[0])
            if action == "answer":
                if not args.get("question_id") or bool(args.get("release_choice")) == bool(args.get("body_file")):
                    raise ApiError("invalid_request", "Supply --question-id and either --body-file or --release-choice.")
                if args.get("body_file"):
                    request["scope_answer"] = Path(request.pop("body_file")).read_text()
            if action in ("resume", "answer"):
                request.update(command="owner-fix", batch=args.get("batch") or (view["batches"][-1]["id"] if view["batches"] else None))
                if not request["batch"]:
                    raise ApiError("invalid_request", "No saved batch to resume.")
            if action == "publish" and not request.get("token"):
                raise ApiError("confirmation_required", "Inspect prepare output and pass its token with --confirm.")
            if action in ("triage", "reply", "settings", "task-boundary"):
                request["command"] = "owner-mutate"
                if action == "task-boundary":
                    if not all(args.get(k) for k in ("batch", "task", "body_file")):
                        raise ApiError("invalid_request", "Select --batch, --task and --body-file for a local task boundary.")
                    request["operation"] = "task-boundary"
                    if not request.get("blocker"):
                        batch = next((b for b in view["batches"] if b["id"] == args["batch"]), {})
                        task = next((t for t in batch.get("tasks", []) if t["id"] == args["task"]), {})
                        blockers = (task.get("review") or {}).get("blocking", [])
                        if len(blockers) != 1:
                            raise ApiError("invalid_request", "Select one saved finding with --blocker.")
                        request["blocker"] = blockers[0]
                elif action == "settings":
                    if not args.get("settings_file"):
                        print(json.dumps({**view["settings"], "reuse_fixer": view.get("reuse_fixer", True)}, indent=2))
                        if "final_review" not in view["settings"]:
                            # A legacy value reviews with one slot derived from its task-check choice.
                            print("No final_review is saved. Effective final review (not saved): "
                                  + json.dumps(view["effective_settings"]["final_review"]), file=sys.stderr)
                        return 0
                    settings = json.loads(Path(args["settings_file"]).read_text())
                    if isinstance(settings, dict) and 'reuse_fixer' in settings:
                        request['reuse_fixer'] = settings.pop('reuse_fixer')
                    request.update(operation="settings", settings=settings)
                elif action == "reply":
                    request.update(operation="reply", item=(args.get("items") or [None])[0])
                if args.get("body_file"):
                    request["body"] = Path(args["body_file"]).read_text()
                if args.get("reply_id"):
                    request["reply"] = args["reply_id"]
            result = dispatch(request)
            print(json.dumps(result, indent=2))
            return 0
    except (ApiError, OSError, ValueError) as exc:
        print("Error: " + str(exc), file=sys.stderr)
        if isinstance(exc, ApiError) and exc.details:
            print(json.dumps(exc.details), file=sys.stderr)
        elif getattr(exc, "usage", None):
            print(json.dumps({"usage": exc.usage}), file=sys.stderr)
        return exc.details.get("exit_code", 1) if isinstance(exc, ApiError) else 1
