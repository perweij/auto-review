# Issue inbox and fix-issue in Emacs

The goal is to see which jobs need a decision, understand the evidence for
that decision and continue work from Magit. Preserve the existing approval,
implementation, independent review, synthesis, repair and publication rules.
Keep Reviewer and Owner as the remembered PR preferences.

## 1. Local monitoring

Implemented in the [local inbox API](../api.md#local-issue-inbox),
[`fix-issue --list`](../manual.md#local-workflow-status) and the
[Emacs inbox](../../emacs/README.md#issue-inbox). The inbox groups saved jobs
by attention, running, ready and completed. A separate issue buffer shows
details. Both can follow a terminal run. Neither view needs GitHub access
or the workflow lock.

## 2. Finding issues, starting planning and selecting models

Implemented in the [GitHub discovery and planning API](../api.md#github-issue-discovery-and-planning)
and [Emacs issue inbox](../../emacs/README.md#issue-inbox).

Add **Open GitHub issues** below the existing sections. Give each issue
one row, with the local workflow taking precedence. Keep a direct number
picker for issues outside the current page. Display the description and
link to GitHub before starting work.

- Open from cache and show the last successful refresh time. Only an
  explicit refresh or **Load more** requests a page. Use one GraphQL
  query for 50 recently updated open issues. Prevent concurrent refreshes,
  honor GitHub throttling and reset times, and preserve the cache on errors.
  Keep all monitoring timers local. Never run per-row eligibility checks.
- Add a contextual `?` menu with **Start planning** and **Settings**.
  Starting confirms model use and GitHub publication once, then runs the
  existing workflow asynchronously. Check eligibility for the selected
  issue and enforce a new-workflow precondition under the coordinator lock.
  A concurrent start opens the existing workflow. Stop before implementation.
- Show the published questions or the exact canonical specification and
  revision. Answer questions in the GitHub discussion and reassess from
  Emacs. No local queue or automatic resume.
- Reuse the existing model selection controls and expose backend resolution
  of effective issue settings. Cover planner, planning critic and synthesis,
  implementation, independent reviewers, final synthesis, test policy,
  repair allowance, runtime and quotas. Preview each terminal preset's
  actual role assignments. Keep drafts local until submitting an action.
- Reuse saved choices on resume and allow individual overrides. Ensure
  structured implementation choices reach the attached Owner workflow.
  Verify round trips between the CLI and Emacs, including pending choices
  before the first approval and settings imported from Owner.

## 3. Understanding a stopped run

Implemented in the [issue review evidence API](../api.md#issue-review-evidence)
and the [Emacs issue detail buffer](../../emacs/README.md#inspect-a-stopped-run).
Inspection is read-only and uses the existing section controls.

Load evidence only for the selected workflow. Match its exact Owner batch,
specification and candidate before presenting findings. Use stable IDs from
the review ledger to show original evidence, subsequent observations,
dispositions, adjudications, verification gaps and consumed repairs. Identify
new, persistent, resolved, reopened and disputed findings. Distinguish stale
and incomplete evidence. Include links to available execution reports.

## 4. Approval, execution and recovery

Implemented in the [guarded issue workflow API](../api.md#guarded-issue-actions)
and [Emacs issue actions](../../emacs/README.md#approve-and-implement).

Offer **Approve and implement** after displaying the exact published revision.
Explain that approval can trigger commits, pushes and PR readiness. Check
workflow identity and sequence and the approved revision and digest under
the coordinator lock. Retain all live account and repository guards.

- Use the contextual menu for resume, progress logs, cancellation, limits,
  adjudication recovery and navigation to Owner or the PR. Keep operations
  independent of their originating buffers.
- Test switching providers halfway through stopped work. Preserve prior
  evidence attribution, consumed allowances and completed work through the
  existing settings transition and conversation handoff mechanisms.
- Inspect uncertain writes via `issue-recover`. Require confirmation of one
  action and fresh proof of absence before allowing a subsequent retry.
  Resuming remains a separate explicit action.
- Keep force, approval bypass, workspace adoption and individual stage
  regeneration in the CLI. Explain applicable recovery commands in Emacs.

Each phase should ship independently with capability negotiation, updated
documentation and mocked coverage in `make check-backend` and `make check-emacs`.
