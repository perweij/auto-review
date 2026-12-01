"""Provider commands and environment policies, independent of process lifecycle."""
from dataclasses import dataclass
import json
import os
import re

from .common import ApiError, ROOT


DENIED_TOOLS = ["Edit", "Write", "NotebookEdit", "Bash(git push:*)", "Bash(git commit:*)",
                "Bash(git checkout:*)", "Bash(git switch:*)", "Bash(git reset:*)",
                "Bash(git restore:*)", "Bash(git stash:*)", "Bash(gh:*)", "Bash(glab:*)"]


@dataclass
class Runtime:
    permission: str = "auto"
    model_timeout: object = None
    auth_timeout: int = 60
    budget: str = ""
    probe_model: str = "gpt-6-luna"

    @classmethod
    def environment(cls):
        for name in ("PR_REVIEW_MODEL_TIMEOUT", "PR_REVIEW_AUTH_TIMEOUT"):
            value = os.environ.get(name)
            if value and not re.fullmatch(r"[1-9][0-9]*", value):
                raise ApiError("invalid_request", f"{name} must be positive integer seconds")
        budget = os.environ.get("PR_REVIEW_CLAUDE_BUDGET", "")
        if budget and not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", budget):
            raise ApiError("invalid_request", "PR_REVIEW_CLAUDE_BUDGET must be a USD amount")
        permission = os.environ.get("PR_REVIEW_CLAUDE_PERMISSION_MODE") or "auto"
        if permission not in ("auto", "dontAsk", "manual", "plan"):
            raise ApiError("invalid_request", "Unsupported Claude permission mode")
        return cls(permission, int(os.environ["PR_REVIEW_MODEL_TIMEOUT"]) if os.environ.get("PR_REVIEW_MODEL_TIMEOUT") else None,
                   int(os.environ.get("PR_REVIEW_AUTH_TIMEOUT") or "60"), budget,
                   os.environ.get("PR_REVIEW_CODEX_PROBE_MODEL") or "gpt-6-luna")


def environment(provider):
    result, removed = dict(os.environ), []
    allowed = {"claude": {"ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN"},
               "codex": {"OPENAI_API_KEY", "CODEX_API_KEY"}}[provider]
    for name in list(result):
        upper = name.upper()
        git_override = upper in ("GIT_CONFIG_COUNT", "GIT_CONFIG_PARAMETERS") or upper.startswith(("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_"))
        secret = re.search(r"TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|_KEY(?:_|$)", upper)
        if git_override or (secret and name not in allowed):
            removed.append(name)
            result.pop(name)
    result.update(GIT_TERMINAL_PROMPT="0", GH_PROMPT_DISABLED="1", PYTHONDONTWRITEBYTECODE="1")
    return result, sorted(removed)


def provider_for(settings, stage):
    for slot in settings.get("reviewer_slots", []):
        if slot["id"] == stage:
            return slot["provider"]
    return stage if stage in ("claude", "codex") else settings["processing_provider"]


def codex_settings():
    """Execution policy for every Codex turn, including resumed sessions."""
    return ["-c", "sandbox_mode=danger-full-access", "-c", "approval_policy=never"]


def claude_settings(**settings):
    """Use the enclosing container, preserving all other invocation settings."""
    return ["--settings", json.dumps(dict(settings, sandbox={"enabled": False}), separators=(",", ":"))]


def review_command(settings, runtime, stage, directory, base_ref, instructions=""):
    """``instructions`` extends the independent reviewer's system text for a non-PR workflow."""
    text = lambda name: (ROOT / "prompts" / name).read_text().rstrip("\n")
    independent_text = lambda: text("independent.txt") + ("\n\n" + instructions.strip() if instructions else "")
    slot = next((s for s in settings.get("reviewer_slots", []) if s["id"] == stage), None)
    provider = slot["provider"] if slot else provider_for(settings, stage)
    independent = slot is not None or stage in ("claude", "codex")
    choice = slot if slot else (None if independent else settings.get("processing"))
    model = choice["model"] if choice else settings[provider + "_model"]
    effort = choice["effort"] if choice else settings[provider + "_effort"]
    codex = ["codex", "exec", "-m", model if provider == "codex" else settings["codex_model"], "--strict-config",
             "-c", "model_reasoning_effort=" + (effort if provider == "codex" else settings["codex_effort"]),
             *codex_settings()]
    if independent and provider == "codex":
        # Native review renders its own findings summary. Candidate acceptance
        # needs the model's final message verbatim, including the comparison header.
        target = ["--base", base_ref]
        if instructions:
            target = ["Perform an independent acceptance review of the specified local Git comparison. "
                      "Return the comparison header and assessment in the requested format."]
        else:
            codex.insert(2, "review")
        return codex + ["-c", "developer_instructions=" + json.dumps((ROOT / "prompts/independent.txt").read_text() + (("\n" + instructions.strip() + "\n") if instructions else ""), ensure_ascii=False),
                        "--ephemeral", "--json", "-o", str(directory / f"reviews/{stage if slot else 'codex'}.md.tmp"), *target]
    if not independent and provider == "codex":
        return codex + ["--ephemeral", "--json", "--output-schema", str(ROOT / f"prompts/{stage}.schema.json"),
                        "-o", str(directory / f"reviews/{stage}.codex.tmp"), "-"]
    args = ["claude", *claude_settings(), "-p", "--model", model, "--effort", effort,
            "--permission-mode", runtime.permission, "--no-session-persistence"]
    if runtime.budget:
        args += ["--max-budget-usd", runtime.budget]
    if independent:
        request = ("Review the local candidate using the supplied comparison and report format."
                   if instructions else f"/code-review {effort} --max-findings default {base_ref}")
        return args + ["--output-format", "stream-json", "--verbose", "--append-system-prompt", independent_text(),
                       "--disallowed-tools", *DENIED_TOOLS, "--", request]
    if stage in ("synthesis", "followup"):
        policy = "focused" if stage == "followup" else settings["synthesis_tests"]
        args += ["--append-system-prompt", text(f"synthesis-testing-{policy}.txt")]
    args += ["--output-format", "stream-json", "--verbose", "--include-partial-messages",
             "--json-schema", text(stage + ".schema.json"), "--disallowed-tools", *DENIED_TOOLS]
    directories = {"suggestions": [], "suggestion-verify": [],
                   "synthesis": ["context", "reviews"], "contributions": ["discussion", "reviews"],
                   "followup": ["discussion", "reviews", "context"]}[stage]
    if stage == "synthesis" and (directory / "reviews/reassessment-input.json").is_file():
        directories += ["discussion"]
    for name in directories:
        args += ["--add-dir", str(directory / name)]
    return args


def cache_command(argv):
    structured = argv[0] == "claude" and "--json-schema" in argv
    result, skip, output_format = [], False, False
    for arg in argv:
        if skip:
            skip = False
        elif output_format:
            result.append("json")
            output_format = False
        elif arg == "--max-budget-usd":
            skip = True
        elif structured and arg in ("--verbose", "--include-partial-messages"):
            continue
        else:
            result.append(arg)
            output_format = structured and arg == "--output-format"
    return result


def probe_command(provider, runtime, response):
    prompt = "Reply with exactly PR_REVIEW_AUTH_OK. Do not use tools or inspect files."
    if provider == "claude":
        return ["claude", *claude_settings(), "-p", "--model", "haiku", "--effort", "low", "--permission-mode", "dontAsk",
                "--no-session-persistence", "--output-format", "json", "--tools", "", "--disable-slash-commands",
                "--strict-mcp-config", "--setting-sources", "user", "--system-prompt",
                "You are an authentication diagnostic. Follow the requested output exactly.", "--", prompt]
    return ["codex", "exec", "-m", runtime.probe_model, "--strict-config", "--skip-git-repo-check",
            "-c", "model_reasoning_effort=low", *codex_settings(),
            "-c", "project_doc_max_bytes=0", "--ephemeral", "--json", "-o", str(response), "--", prompt]


def adaptation_command(settings, *, text_only=False):
    from .settings import validate
    choice = validate(settings)['processing']
    provider, model, effort = choice['provider'], choice['model'], choice['effort']
    if provider == "codex":
        policy = (["--disable", "shell_tool", "--disable", "unified_exec", "--disable", "multi_agent",
                   "-c", "web_search=disabled", "-c", "sandbox_mode=read-only", "-c", "approval_policy=never"]
                  if text_only else codex_settings())
        return ["codex", "exec", "-m", model, "--strict-config", "--skip-git-repo-check", "-c", "model_reasoning_effort=" + effort,
                *policy, "-c", "project_doc_max_bytes=0", "--ephemeral", "--json", "-"]
    return ["claude", *claude_settings(), "-p", "--model", model, "--effort", effort, "--tools", "", "--strict-mcp-config",
            "--mcp-config", '{"mcpServers":{}}', "--no-session-persistence", "--output-format", "json"]


def text_schema_command(choice, directory, schema, runtime):
    """Request structured text from an ephemeral model using the saved schema."""
    args = adaptation_command({'processing': choice}, text_only=True)
    if choice['provider'] == 'codex':
        args[-1:-1] = ['--output-schema', str(directory / 'schema.json'), '-o', str(directory / 'result.json')]
    else:
        args += ['--json-schema', json.dumps(schema)]
        if runtime.budget:
            args += ['--max-budget-usd', runtime.budget]
    return args


def reported_execution_failure(text):
    """Conservatively reject a report of a known sandbox launch failure.

    This is a diagnostic guard, not a proof of successful evidence collection.
    Only the final model response belongs here, never prompts or tool output
    (which may legitimately quote this error while reviewing a regression fix).
    """
    return (isinstance(text, str)
            and "bwrap: Can't mount proc on /proc: Operation not permitted" in text
            and bool(re.search(r"review blocked|assessment incomplete|unable to read|failed before execution",
                               text, re.I)))
