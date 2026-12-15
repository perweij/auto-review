"""Repository PR discovery, separate from saved review generation discovery."""
import json
import re

from .common import ApiError, atomic_json, command, digest, git, now, read_json, state_root
from .state import discover


def repository_name(value, forge=None):
    from .forge import adapter
    from .repository import normalize_remote
    if not isinstance(value, str):
        return None
    candidate = re.sub(r'^(?:https?://|ssh://(?:[^/@]+@)?)', '', value)
    candidate = re.sub(r'^[^/@]+@([^:]+):', r'\1/', candidate).rstrip('/').removesuffix('.git')
    if len(candidate.split('/')) < 3:
        return None
    if candidate.split('/')[0].lower() == 'gitlab.com' and forge != 'gitlab':
        return None
    try:
        return adapter(forge).project(candidate).repository
    except ApiError:
        return None


def github_json(repository, endpoint, cwd, *, pages=False):
    args = ["gh", "api", "--hostname", repository.split("/")[0], "--method", "GET"]
    if pages:
        args += ["--paginate", "--slurp"]
    try:
        return json.loads(command([*args, endpoint], cwd=cwd).stdout)
    except ValueError as exc:
        raise ApiError("invalid_response", "GitHub returned invalid pull request data.") from exc


def normalize(pull, repository):
    from .forge_github import normalize_pull as github_normalize
    return github_normalize(pull, repository)


def list_pulls(request):
    cwd = request.get("cwd", ".")
    common = git(["rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=cwd).stdout.strip()
    sessions = discover({"cwd": cwd, "forge": request.get('forge') or 'github'})["sessions"]
    from .owner_state import discover as owner_discover, toolkit
    owner_sessions = owner_discover({"cwd": cwd})["sessions"]
    remotes = git(["config", "--get-regexp", r"^remote\..*\.url$"], cwd=cwd, check=False)
    repositories = {s["repository"] for s in sessions + owner_sessions}
    for line in remotes.stdout.splitlines():
        fields = line.split(None, 1)
        name = repository_name(fields[1], request.get("forge")) if len(fields) == 2 else None
        if name:
            repositories.add(name)
    repositories = sorted(repositories)
    repository = request.get("repository")
    if repository:
        repository = repository_name(repository, request.get("forge"))
        if repository not in repositories:
            raise ApiError("invalid_request", "Choose a repository from this checkout's remotes or saved reviews.")
    elif len(repositories) == 1:
        repository = repositories[0]
    if not repository:
        if request.get("refresh"):
            raise ApiError("invalid_request", "Choose a repository before refreshing pull requests.", repositories=repositories)
        return {"repositories": repositories, "repository": None, "checked_at": None, "pull_requests": []}
    selected_toolkit = toolkit({"cwd": cwd, "repository": repository, "forge": request.get("forge")})["toolkit"]
    sessions = [s for s in (owner_sessions if selected_toolkit == "owner" else sessions) if s["repository"] == repository]
    from .forge import adapter
    project = adapter(request.get("forge")).project(repository)
    cache_file = state_root() / "repositories" / (digest([common, project.storage_key]) + ".json")
    cache = read_json(cache_file, {})
    if request.get("refresh"):
        from .forge import adapter
        forge = adapter(request.get('forge'))
        pulls = {pull['pr']: pull for pull in forge.list_changes(repository, cwd)}
        for number in sorted({s['pr'] for s in sessions} - pulls.keys()):
            pulls[number] = forge.listed_change(repository, number, cwd)
        viewer = None
        for pull in pulls.values():
            reviewers = pull.pop("requested_reviewers", [])
            if pull["state"] == "OPEN" and reviewers and viewer is None:
                viewer = forge.account(project, cwd)["username"].casefold()
            pull["review_requested"] = pull["state"] == "OPEN" and viewer in reviewers
        cache = {"checked_at": now(), "pull_requests": list(pulls.values())}
        atomic_json(cache_file, cache)  # A failed refresh never replaces the previous list.
    pulls = {p["pr"]: dict(p) for p in cache.get("pull_requests", [])}
    for session in sessions:
        number = session["pr"]
        pulls.setdefault(number, {"pr": number, "repository": repository,
                                  "url": session.get("url"), "title": "Saved owner session" if selected_toolkit == "owner" else "Saved review", "state": "UNKNOWN"})
    for pull in pulls.values():
        pull['forge_project'] = project.saved()
        pull["sessions"] = [s for s in sessions if s["pr"] == pull["pr"]]
    return {"repositories": repositories, "repository": repository, "toolkit": selected_toolkit, "checked_at": cache.get("checked_at"),
            "pull_requests": sorted(pulls.values(), key=lambda p: (p["state"] != "OPEN", -p["pr"]))}
