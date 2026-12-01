"""Explicit local draft mutations; no model or network work here."""
import copy
import uuid

from .common import ApiError, digest, now, require_text
from .state import Session


def comment_by_id(state, identity):
    comment = next((c for c in state["comments"] if c["id"] == identity), None)
    if comment is None:
        raise ApiError("missing_comment", "The selected comment no longer exists.")
    return comment


def remember(comment, *, actor="manual"):
    comment.setdefault("versions", []).append({"at": now(), "actor": actor, **{k: copy.deepcopy(comment.get(k)) for k in
        ("body", "placement", "override", "status", "provenance", "suggestion", "suggestion_generation", "suggestion_original_placement")}})


def mutable(comment, state, *, unchanged=False):
    if comment["status"] == "published":
        raise ApiError("published", "Published comments are read-only; create a follow-up.")
    from .receipts import has_confirmed
    if not unchanged and any(a['status'] != 'published' and has_confirmed(a) and comment['id'] in a['comment_ids']
           for b in state['batches'] for a in b['actions']):
        raise ApiError('partial_publication', 'Finish the partially published action unchanged before editing its comments.')
    if any(a["status"] in ("submitting", "ambiguous") and comment["id"] in a["comment_ids"]
           for b in state["batches"] for a in b["actions"]):
        raise ApiError("ambiguous_publication", "Resolve this comment's previous submission before editing it.")


def new_comment(body, title="Overall assessment", placement=None, provenance=None):
    return {"id": "u" + uuid.uuid4().hex[:16], "title": title, "body": body,
            "placement": placement or {"kind": "unplaced"}, "automatic": {"kind": "unplaced"},
            "override": True, "status": "unstaged", "classification": "HUMAN",
            "finding_ids": [], "evidence": [], "locations": [], "explanation": "",
            "partial_coverage": False, "human_edited": True, "versions": [], "receipt": None,
            "provenance": provenance}


def placement_for(session, state, value):
    if not isinstance(value, dict):
        raise ApiError("invalid_request", "Placement must be an object.")
    if value.get("kind") == "inline":
        return session.git.anchor(value)
    if value.get("kind") == "reply":
        thread = next((t for t in state["discussion"].get("items", [])
                       if t.get("kind") == "thread" and t.get("key") == value.get("key")), None)
        if not thread or not thread.get("can_reply"):
            raise ApiError("invalid_target", "Choose an existing thread that accepts replies.")
        return {"kind": "reply", "key": thread["key"], "root_id": thread["root_id"]}
    if value.get("kind") == "review":
        return {"kind": "review"}
    raise ApiError("invalid_target", "Choose code, an existing thread, or an overall assessment.")


def preview_comment(session, state, request):
    """Render a new comment in context without saving it or changing revision."""
    revision = digest(state)
    state = copy.deepcopy(state)
    placement = placement_for(session, state, request.get("placement"))
    comment = new_comment(require_text(request.get("body", ""), "body", empty=True),
                          require_text(request.get("title", "New comment"), "title"), placement)
    state["comments"].append(comment)
    review = session.view(state)
    review["revision"] = revision
    preview = next(c for c in review["comments"] if c["id"] == comment["id"])
    preview["composing"] = True
    preview["blockers"] = [b for b in preview["blockers"] if b != "Comment text is empty."]
    preview["bulk_blockers"] = [b for b in preview["bulk_blockers"] if b != "Comment text is empty."]
    return {"review": review, "comment": comment["id"]}


def mutate(session, state, request, *, actor="manual"):
    operation = request.get("operation")
    changed, skipped = [], []
    if operation == "verdict":
        from .receipts import has_confirmed
        if any(a['status'] != 'published' and has_confirmed(a) for b in state.get('batches', []) for a in b['actions']):
            raise ApiError('partial_publication', 'Finish the partially published action with its original verdict before choosing another verdict.')
        verdict = request.get("verdict")
        if verdict not in ("COMMENT", "REQUEST_CHANGES", "APPROVE"):
            raise ApiError("invalid_request", "Unknown verdict.")
        reason = next((v for v in session.verdicts(state) if v["value"] == verdict), None)
        if reason is None:
            raise ApiError("verdict_unavailable", "This forge does not support the requested verdict.")
        if not reason["available"]:
            raise ApiError("verdict_unavailable", reason["reason"])
        if state["verdict_submitted"] and any(a["status"] not in ("published", "superseded") for b in state["batches"] for a in b["actions"]):
            raise ApiError("partial_publication", "Finish or explicitly abandon the remaining batch before starting another verdict.")
        state["verdict"] = verdict
        state["verdict_submitted"] = False
        state["verdict_requested"] = True
    elif operation == "create":
        body = require_text(request.get("body", ""), "body", empty=True)
        placement = placement_for(session, state, request["placement"]) if request.get("placement") else {"kind": "unplaced"}
        comment = new_comment(body, require_text(request.get("title", "New comment"), "title"), placement)
        state["comments"].append(comment)
        changed.append(comment["id"])
    elif operation == "recover":
        source = Session({"session": str(session.root), "generation": request.get("source_generation")})
        source_state = source.load()
        if request.get("document") is not None:
            document = next((d for d in source_state["documents"] if d["name"] == request["document"]), None)
            if not document:
                raise ApiError("missing_document", "Saved document not found.")
            body, title = document["text"], "Recovered historical text"
        else:
            original = comment_by_id(source_state, request.get("source_comment"))
            version = request.get("version")
            if version is not None:
                if type(version) is not int or not 0 <= version < len(original["versions"]):
                    raise ApiError("invalid_request", "Unknown saved text version.")
                body = original["versions"][version]["body"]
            else:
                body = original["body"]
            title = original["title"]
        provenance = {"generation": source.id, "comment": request.get("source_comment"),
                      "version": request.get("version"), "document": request.get("document"), "at": now()}
        if request.get("comment"):
            comment = comment_by_id(state, request["comment"])
            mutable(comment, state)
            remember(comment)
            comment.update(body=body, status="unstaged", human_edited=True, provenance=provenance)
        else:
            comment = new_comment(body, title, provenance=provenance)
            state["comments"].append(comment)
        # Wording recovered into another finding must not transplant its source
        # identity or replacement. IDs are also local to an analysis generation.
        same_generation = source.id == session.id
        same_comment = same_generation and request.get('comment') == request.get('source_comment')
        restore_suggestion = (request.get('document') is None and same_generation
                              and (same_comment or not request.get('comment')))
        if restore_suggestion:
            saved = original if version is None else original['versions'][version]
            for key in ('suggestion', 'suggestion_generation', 'suggestion_original_placement'):
                if saved.get(key) is not None:
                    comment[key] = copy.deepcopy(saved[key])
                else:
                    comment.pop(key, None)
            if same_comment or comment.get('suggestion'):
                comment['placement'] = copy.deepcopy(saved['placement'])
            if comment.get('suggestion'):
                if not request.get('comment'):
                    for key in ('finding_ids', 'classification', 'evidence', 'locations', 'automatic',
                                'explanation', 'partial_coverage'):
                        comment[key] = copy.deepcopy(original[key])
                comment['suggestion'].pop('verification', None)
        else:
            placement = comment.pop('suggestion_original_placement', None)
            if placement:
                comment['placement'] = placement
            comment.pop('suggestion', None)
            comment.pop('suggestion_generation', None)
        changed.append(comment["id"])
    elif operation in ("stage", "unstage", "suppress", "restore", "edit", "placement", "automatic", "acknowledge", "suggestion-edit", "suggestion-remove"):
        ids = request.get("comments", [request.get("comment")])
        if not isinstance(ids, list) or not ids or len(ids) != len(set(ids)):
            raise ApiError("invalid_request", "Specify distinct comment IDs.")
        for identity in ids:
            comment = comment_by_id(state, identity)
            mutable(comment, state, unchanged=operation in ("stage", "unstage", "acknowledge"))
            if operation == "stage":
                reasons = session.blockers(comment, state, bulk=request.get("bulk", False))
                if comment["status"] == "suppressed":
                    reasons.append("Restore this suppressed comment before staging.")
                if reasons:
                    skipped.append({"id": identity, "reasons": reasons})
                    continue
                comment["status"] = "staged"
            elif operation in ("unstage", "suppress", "restore"):
                if operation == "suppress" and comment["status"] != "suppressed":
                    comment["suppressed_by"] = actor
                comment["status"] = "suppressed" if operation == "suppress" else "unstaged"
            elif operation == "edit":
                body = require_text(request.get("body"), "body", empty=True)
                if comment["body"] != body:
                    remember(comment)
                    comment.update(body=body, status="unstaged", human_edited=True)
            elif operation == "acknowledge":
                # Explicit individual inspection acknowledges fresh discussion; it does not stage.
                comment.pop("needs_attention", None)
            elif operation == 'suggestion-edit':
                if not comment.get('suggestion'):
                    raise ApiError('invalid_request', 'Select an existing generated suggestion.')
                replacement = require_text(request.get('replacement'), 'replacement', empty=True)
                remember(comment)
                comment['suggestion']['replacement'] = replacement
                comment['suggestion'].pop('verification', None)
                comment['suggestion_generation'] = {'status': 'generated'}
                comment.update(status='unstaged', human_edited=True)
            elif operation == 'suggestion-remove':
                remember(comment)
                comment.pop('suggestion', None)
                original = comment.pop('suggestion_original_placement', None)
                if original:
                    comment['placement'] = original
                comment['suggestion_generation'] = {'status': 'removed', 'reason': 'Removed by reviewer; ordinary finding retained.'}
                comment.update(status='unstaged', human_edited=True)
            else:
                place = copy.deepcopy(comment["automatic"]) if operation == "automatic" else placement_for(session, state, request.get("placement"))
                if comment.get('suggestion') and (place.get('kind') != 'inline' or place.get('side') != 'RIGHT'):
                    raise ApiError('invalid_target', 'Remove the suggestion before moving this comment to an unsupported destination.')
                if comment["placement"] != place or comment["override"] != (operation != "automatic"):
                    remember(comment)
                    comment.update(placement=place, override=operation != "automatic", status="unstaged")
                    if comment.get('suggestion'):
                        from .suggestions import source, lines
                        comment['suggestion']['target'] = copy.deepcopy(place)
                        comment['suggestion']['head'] = session.git.head
                        comment['suggestion']['original'] = ''.join(lines(source(session, place['path']))[place['start_line'] - 1:place['line']])
                        comment['suggestion'].pop('verification', None)
                    comment.pop("needs_attention", None)
            changed.append(identity)
    else:
        raise ApiError("invalid_request", "Unknown draft operation.")
    # Actor is an internal argument, never a field accepted from a frontend.
    # Recovered-text provenance has a separate purpose and remains unchanged.
    for comment in state['comments']:
        if comment['id'] in changed:
            comment['mutation_actor'] = actor
            if comment['status'] != 'suppressed':
                comment.pop('suppressed_by', None)
    if actor == 'manual' and (changed or operation == 'verdict'):
        state['manual_intervention'] = True
    # A local change invalidates an earlier publication confirmation, without
    # discarding submitted receipts or ambiguous recovery information.
    state.pop("prepared", None)
    session.save(state)
    return {"review": session.view(state), "changed": changed, "skipped": skipped}
