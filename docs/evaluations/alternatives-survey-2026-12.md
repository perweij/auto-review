# Alternatives for headless issue-to-PR and PR review/fix

Survey date: 2026-12-08. Desk research and a reading of this repository. No
alternative was installed or run, so every statement about how another tool
behaves is what its authors or third parties say about it.

## Conclusions

1. No surveyed tool covers all of what `fix-issue` and `pr-review` aim at: headless
   operation from the forge, GitHub **and** GitLab, an automatic review-and-fix loop,
   Claude **and** Codex on subscription logins, and a stable release line.
2. None of the surveyed sources reports a way to make an open-ended review loop
   converge. The systems that publish a stop rule limit the rounds, filter what
   re-enters the loop, and hand over a branch or draft PR with the leftovers.
3. Recommendation: do not migrate now. Change what auto-review does when it cannot
   finish, then compare it with a single-agent baseline and one external tool.

Maturity and fit below are judgements as of the survey date. This market moves in
weeks: Google [Jules is closing](https://propakistani.pk/2026/11/02/google-is-shutting-down-its-ai-coding-tool/)
on 31 December 2026, and Claude Ship is about two weeks old.

## Issue to pull request

| Option | State | Forges | Review/fix loop and its bound | Claude / Codex login | Fit |
|---|---|---|---|---|---|
| [GitHub Agentic Workflows](https://github.github.com/gh-aw/) | GA 28 Oct 2026 | GitHub | You compose it. Per-run cost, turn, timeout and chaining limits | API key or Copilot only. No subscription login | Best-governed GitHub-native substrate |
| [Copilot cloud agent](https://docs.github.com/en/copilot/concepts/agents/cloud-agent/about-cloud-agent) | Established | GitHub | CI and conflicts via opt-in Agent Merge. Review comments need a mention. 59 min cap on Actions sessions | Copilot billing; Claude models selectable | Easy trial, shallow loop |
| [GitLab Duo Agent Platform](https://docs.gitlab.com/user/project/merge_requests/developer/) | Developer, Review and Fix-pipeline flows GA | GitLab, incl. self-managed | Automations need a human actor, so flows do not chain by default | GitLab Credits. External Claude/Codex agents on Premium and up | Native GitLab path, no autonomous loop |
| [OpenHands](https://docs.openhands.dev/openhands/usage/agent-canvas/prebuilt/issue-to-pr.md) (Agent Canvas) | MIT, v1.50.0 on 7 Dec | **GitHub and GitLab** | Labelled issue to draft PR, polled. No review/fix loop documented | CLI logins through [ACP agents](https://docs.openhands.dev/openhands/usage/agent-canvas/acp-agents.md) | Only open-source option found with both forges built in |
| [Archon](https://github.com/coleam00/Archon) | MIT, v0.18.0 on 2 Dec, breaking | GitHub. GitLab is a community chat adapter | Multi-stage YAML. 4 rounds, then ends not ready with a reason | Both | Closest in design to auto-review; not stable |
| [Paperclip](https://github.com/paperclipai/paperclip) | MIT, v2026.1207.0, breaking changes each release | GitHub tools and review bot. No issue sync, no GitLab | Task recovery limits and budgets. No per-task iteration cap found | Both | Wrong shape: a control plane for agent teams |
| [Symphony](https://github.com/openai/symphony) | "Low-key engineering preview", no releases | Linear board | 20 turns per session; no retry maximum found | Codex | Reference design only |
| [Fabro](https://github.com/fabro-sh/fabro) | Nightly pre-releases only | No GitLab or issue integration in README | Graph loops; caps not in README | Not checked | Too early |
| [Gas City](https://blog.gascity.com/posts/announcing-gas-city-1-0/) | v1.5.1 (secondary source) | Not checked | Not checked | Not checked | General orchestration SDK; Gas Town is retired |

Hosted commercial agents, checked less deeply (search summaries only):

- [Cursor Automations](https://cursor.com/docs/cloud-agent/automations.md) start cloud
  agents on GitHub and GitLab events.
- [Devin](https://docs.devin.ai/work-with-devin/devin-review) reviews on GitHub and,
  partly, GitLab, and can [fix bot review comments](https://cognition.com/blog/closing-the-agent-loop-devin-autofixes-review-comments).
- [Factory](https://docs.factory.ai/reference/cli-reference) has headless `droid exec`
  with autonomy levels.

### Notes on the serious candidates

**Archon.** The bundled `sdlc` pack that does issue-to-PR is marked deprecated in the
repository, while the docs site still presents it as current. Its
[`archon-deliver`](https://github.com/coleam00/Archon/blob/dev/.archon/workflows/sdlc/deliver/archon-deliver.yaml)
workflow is worth reading regardless: fresh context per round, a cap of four, three
verifiers per blocking finding (two rejections demote it), and the human gate is
PR review. The successor,
[archon-software-factory](https://github.com/dynamous-community/archon-software-factory),
allows two returns to the builder and one replan, then asks the operator. It had 30
stars and no releases.

**GitHub Agentic Workflows.** Writes go through declared "safe outputs" applied by a
separate job, and the agent does not hold the tokens. This overlaps much of
auto-review's guarded publication code. The cost is API-key or Copilot billing,
no GitLab, and building the loop yourself.

**Claude Code.** [`/ship`, `/steward` and Claude Ship](https://code.claude.com/docs/en/claude-ship)
start from a branch or PR, not an issue. `/ship` runs in a user's session and no
headless mode is documented. Code Review is GA; PR Steward and Approvals are beta;
the organisation agents need Team or Enterprise and cover GitHub. These do not
replace `fix-issue`. The building blocks do help:
[claude-code-action](https://code.claude.com/docs/en/github-actions) accepts a
subscription token, [GitLab CI](https://code.claude.com/docs/en/gitlab-ci-cd) is beta
and maintained by GitLab, and
[`claude -p "/goal ..."`](https://code.claude.com/docs/en/goal) is a ready-made
single-agent loop. `/goal` has no built-in turn or budget cap, and its evaluator only
reads the transcript.

## PR review and fixing findings

| Option | Forges | Fixes findings |
|---|---|---|
| [Claude Code Review + PR Steward](https://code.claude.com/docs/en/claude-ship) | GitHub | Yes (Steward, beta) |
| [Copilot code review](https://docs.github.com/en/copilot/concepts/agents/code-review) | GitHub (Azure DevOps listed) | Hands suggestions to the cloud agent (preview) |
| [GitLab Duo Code Review](https://docs.gitlab.com/user/duo_agent_platform/flows/foundational_flows/code_review/) | GitLab | Separate Developer flow, on mention |
| [Codex on GitHub](https://developers.openai.com/codex/integrations/github) | GitHub | On `@codex fix` |
| [Cursor Bugbot](https://cursor.com/docs/bugbot) | GitHub, GitLab, others | Autofix; narrower on GitLab |
| [PR-Agent](https://github.com/The-PR-Agent/pr-agent) | GitHub, GitLab, others | Review-oriented; community maintained |

CodeRabbit, Greptile and Qodo were not assessed beyond benchmarks. Published
benchmarks disagree and several are run or co-authored by vendors, including
[Martian's](https://codereview.withmartian.com/). They are no basis for a choice.

## How others end the loop

| System | Mechanism |
|---|---|
| [Stripe Minions](https://stripe.dev/blog/minions-stripes-one-shot-end-to-end-coding-agents-part-2) | Deterministic steps around agent steps. At most two CI rounds, then the branch goes to a human |
| [Archon deliver](https://github.com/coleam00/Archon/blob/dev/.archon/workflows/sdlc/deliver/archon-deliver.yaml) | Four rounds; ends as not ready with a reason |
| [Cognition](https://cognition.com/blog/multi-agents-working) | Clean-context reviewer; the **writer** filters findings against instructions and scope. They call this key to preventing loops. No cap stated |
| [Anthropic harness experiment](https://www.anthropic.com/engineering/harness-design-long-running-apps) | Generator and evaluator agree a testable "done" contract before work; no human during the run |
| [Spotify Honk](https://engineering.atspotify.com/2025/12/feedback-loops-background-coding-agents-part-3) | LLM judge mainly vetoing out-of-scope changes. [Reportedly removed later](https://www.infoq.com/news/2026/03/spotify-honk-rewrite) as too rigid |

These are not like-for-like. Stripe and Spotify work in codebases with strong test
suites, and their signal is mostly deterministic.

## The multi-agent hypothesis

The evidence supports it for **finding** defects, weakly for the rest.

- This repository, [PR 4 pilot](pr4/comparison.json): one reviewer kept 3 supported
  behavioural findings; Claude plus Codex with synthesis kept 8, taking 1799 s against
  749 s. Two Codex reviewers kept 4, two Claude reviewers 7. One PR, unequal compute,
  and no single-Claude arm, so the gain cannot be separated from model choice.
- This repository, [planning](specification-planning/README.md): the strengthened
  planner showed no measurable quality gain on tasks both arms could solve.
- This repository, [repair handoff](issue-repair-convergence.md): a richer handoff
  gave the same measured result.
- Literature: [single agents matched or beat multi-agent review](https://arxiv.org/abs/2611.23283)
  (Java, small model, single pass), while a
  [reviewer-critic design gained a few points](https://arxiv.org/html/2608.18167)
  (no equal-budget control). [Blind repeated fixing](https://arxiv.org/html/2609.10123v1)
  broke correct code at least as often as it fixed broken code (small models, no tests).
  None of these settles it.

A deeper reviewer finds more. When every blocker must be cleared before the run can
succeed, finding more also means finishing less. That trade is helpful in `pr-review`,
where a person triages, and harmful in an acceptance gate.

## What this means for auto-review

Observed in the repository:

- At `repair_limit` or `review_conflict`, the code stays in a local worktree. The
  issue gets a comment with the path; nothing is pushed (`lib/pr_review/issues.py`,
  `execution_stops`). A forge-first user has nothing to review, although a draft PR
  already exists.
- `execution_stops` names 14 stop codes, besides product questions, resource limits
  and external blockers.
- `prompts/issue-implement.txt` tells the implementer to address supplied findings
  within approved scope. It has no explicit way to decline one.
- Issue 232 used 15 repair cycles, 121 model calls and 13 hours, and each cycle had
  a concrete code finding.

Proposed changes, in order of expected effect (untested):

1. **Always deliver.** On a repair limit or review conflict, push the candidate to
   the draft PR, keep it draft, and list open findings and missing evidence there.
   Cost: unaccepted code reaches the forge and runs CI.
2. **Assume and record.** For a reversible product question, take the narrower
   behaviour, state the assumption in the PR, and continue.
3. **Discover once.** Run the deep multi-reviewer pass on the first candidate. Later
   rounds check the listed findings and regressions. A new finding blocks only with a
   failing check against an approved criterion; otherwise it becomes a PR comment.
   Cap at two or three repair rounds.
4. **Let the writer decline** a finding with a reason. Adjudicate once, then record
   it on the PR as unresolved.

Pauses that would remain: irreversible, security or data-loss decisions; changed
trust or integrity failures; missing credentials or external prerequisites. Provider
and quota failures could retry on a schedule.

The [bounded-acceptance shadow trial](bounded-acceptance/README.md) did not give the
intended decisions with a rubric alone. Changes 1 and 2 differ in that an uncertain
verdict no longer has to stop the run.

## Next experiment

Run the same 5 to 10 real issues through:

| Arm | What it tests |
|---|---|
| Current `fix-issue` | Reference |
| `fix-issue` with changes 1 to 4 | Whether policy alone fixes the stalls |
| One agent (`/goal` or `codex exec`, with a turn limit) plus one review pass | Whether the orchestration earns its cost |
| OpenHands or Archon | Whether to stop maintaining an orchestrator |

Measure: share reaching a reviewable PR with no human input, defects found by a blind
review of the final PR, tokens, wall time and human minutes. Fix the issues and
scoring before running.

The roadmap puts GitLab issue fixing first. Before building it, try the OpenHands
GitLab automation and GitLab's Developer flow on two or three issues.

## Subscription and automation terms

- Claude: `claude -p` on your own login
  [still draws on plan limits](https://support.claude.com/en/articles/15036540-use-the-claude-agent-sdk-with-your-claude-plan).
  A previously announced change is paused, not withdrawn. Tools may not route other
  people's subscription credentials, and plan limits assume
  [ordinary individual use](https://code.claude.com/docs/en/legal-and-compliance).
- Codex: OpenAI
  [recommends API keys for automation](https://learn.chatgpt.com/docs/auth/ci-cd-auth).
  ChatGPT login on private runners is an advanced option, and OpenAI says not to use
  that setup for public or open-source repositories.

## Gaps

- Not run: every alternative. Stability claims rest on release pages and docs.
- Several pages were only partly read or machine-summarised. Check a claim at its
  source before relying on it for a migration.
- Not assessed: Amp, Warp, Augment, Open SWE, goose, OpenCode as orchestrators,
  Claude Managed Agents beyond search summaries.
- OpenHands iteration and budget controls were not found in the pages read.
