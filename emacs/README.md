# Auto-review for Magit and Forge

Inspect a saved review in code context, edit comments inline, and move complete
comments between **Unstaged**, **Staged**, **Suppressed**, and **Published**.
Staged is the publication preview. There are no checkboxes or aggregate Markdown
editing steps.

## Install and open

Requires Emacs 29.1+, Magit 4.6+, Transient 0.13+, and Python 3.9+ for the backend
API. Forge is optional for `M-x magit-auto-review`; loading Forge adds an
Auto-review entry to its dispatch and topic menus.

For a source checkout:

```elisp
(add-to-list 'load-path "/path/to/auto-review/emacs")
(setq load-prefer-newer t)
(setq magit-auto-review-executable "/path/to/auto-review/bin/pr-review")
(require 'magit-auto-review)
```

For a source checkout, `load-prefer-newer` prevents old `.elc` files from hiding
updated source. After updating an already loaded package, restart Emacs to load
the new definitions; saved reviews and Owner fixes remain on disk.

If an update does not take effect, evaluate
`(symbol-file 'magit-auto-review-owner--insert-report)` in the affected Emacs.
A system installation can preload a different copy, such as `/opt/auto-review`.
Update that copy or select the checkout at startup; changing `load-path` does
not replace definitions already loaded from another installation.

Open a Git repository or a Forge pull request and run `M-x magit-auto-review`.
Forge dispatch/topic menus use `V`; Magit dispatch uses `C-c r`, leaving its
native `V` (Revert) binding intact. From a repository, Auto-review opens a PR list
using saved local data. Press `g` there to fetch open PRs from GitHub, including
ones with no saved review. Saved closed/merged reviews remain in a separate group.
In both toolkits, **ASSIGNED** beside a PR number means GitHub is requesting
your review directly. Team requests and ordinary PR assignments do not trigger
the tag. Press `g` to update it after reviewing or switching GitHub accounts.
If sibling clones share a review worktree, opening the PR finds the saved Reviewer
session belonging to that worktree.
Use `RET` to open a PR and check for branch updates. From the list, `R` opens
the selected PR's settings directly, skipping the sync prompt and Owner feedback
refresh. Use `r` to run a review or `S` to save Owner settings. A sole old
saved review is never selected automatically.

If there are several repository remotes, choose which repository to list. Use `o`
in the list to open a known PR number. `C-u M-x magit-auto-review` accepts a PR
number or URL directly.

Opening a GitHub PR checks asynchronously whether its branch contains the current
base. If the branch is behind, Emacs offers to prepare an update in a separate
local checkout and flags any merge conflicts GitHub reports. Decline to open
your remembered toolkit immediately. If GitHub is unavailable, Emacs reports
the error and opens the toolkit.

In the branch sync buffer, `m` configures two distinct Codex reviewers and a
conflict fixer for the repository. The fixer defaults to the first reviewer.
These choices also supply defaults for `bin/sync-pr`. After preparation,
`d` shows the resulting PR diff. Review the push destination, commits, and any
follow-up comment, then press `p` or `C-c C-c` to push and continue to the
toolkit. Press `q` to continue with the candidate saved locally. Reopening the
PR offers the saved candidate when it still matches the PR. A retryable review
can be resumed with `r`. Both toolkits also offer **Branch sync** on `Z` in
their actions menu.
Opening from a Forge PR checks that PR directly. The PR list shows when it was last checked.
A failed GitHub refresh retains the saved list and reports the error.

For Guix, build or enter an environment containing the paired frontend and
backend from this repository, using your own channels file:

```sh
guix time-machine -C /path/to/channels.scm -- build -f guix.scm
guix time-machine -C /path/to/channels.scm -- shell -f guix.scm emacs
```

The packaged frontend defaults to its matching backend's absolute store path.
You may override `magit-auto-review-executable` for development. No package
installation or dependency updates occur inside Emacs. See
[packaging](../docs/packaging.md) for reusable recipes and installed-package checks.

The backend uses its existing GitHub and model authentication. This package
does not copy tokens into authinfo or change credential storage. Existing `gh`,
Claude, and Codex credentials/environment remain under the caller's control.
Model CLI programs are required only for an explicit model operation.

## Issue inbox

Run `M-x magit-auto-review-issues`, press `I` in the GitHub PR list, or use
`C-c i` in Magit dispatch. The inbox leaves your Reviewer/Owner preference alone.
Choose the repository if the checkout has several GitHub projects.

The inbox shows saved `fix-issue` workflows, including ones started from a
terminal. Issues needing your attention appear first, followed by running work,
PRs ready for review, and a folded group of completed workflows. **Open GitHub
issues** appears below them. An issue with a saved workflow appears only in
its workflow group.

- Opening the inbox reads the local cache. Press `g` in the inbox to fetch
  the 50 most recently updated open issues. Press `RET` on **Load more** for
  another page. Each page costs one GitHub GraphQL request. A failed refresh
  keeps the previous list and timestamp. A new `g` starts again at page one.
- `? o` opens an issue by number. An issue outside the saved workflows and
  current pages needs a separate GitHub lookup.
- `RET` opens an issue in a separate buffer with its description and GitHub
  link. Saved workflows also show status, next action, account, worktree and
  recorded model usage. Press `RET` on the worktree path to open it in Dired.
- **Issue description** and **Specification** start folded. Press `TAB` on
  either heading to expand or fold it. `q` returns to the previous buffer.
- `g` in the detail buffer reloads local state. Visible buffers with running
  workflows check local state every 10 seconds. These checks use no GitHub
  quota. See [local workflow status](../docs/manual.md#local-workflow-status).

### Start or reassess a plan

Press `?` on an issue to see available actions and the selected models.
For a new issue, the menu loads provider metadata and updates inherited
models to the newest version in each family that supports the selected effort.
Planning becomes available when the displayed choices are valid. If discovery
fails, use `s g` to retry. Use `b` to read the GitHub discussion.
Use `p` to start planning. After
confirmation, the backend checks eligibility for this issue, then runs the
planning workflow asynchronously. It can post comments on GitHub. Closing
the detail buffer leaves planning running.

If questions appear, answer on GitHub, then press `? p` to reassess.
If a plan appears, inspect its exact specification, revision and publication
status. Planning from Emacs stops before implementation even when an approval
comment already exists.

### Approve and implement

Press `TAB` on **Specification** to read the published revision. You can
also press `? a` while it is folded to open it. This first step only shows
the document. With the specification expanded, press `? a` and confirm
**Approve and implement**. This can publish an approval comment, run models,
create commits, push changes and mark a PR ready for review.

If another run changed the workflow, refresh with `g` and review the new
state. If GitHub feedback leads to a replacement specification, the old
confirmation cannot approve it.

The `?` menu shows actions available for the selected workflow.

- Use `l` to open the saved log and follow a live run. Use `c` to request
  cancellation of a verified active operation. Closing the inbox, detail
  buffer or log leaves the job running. Reopen the issue to monitor it again.
- Use `v` for the PR on GitHub and `O` for its linked Owner toolkit.
- Use `r` to resume after inspecting a stop or responding to feedback.
  Resume can run models, publish comments, commit, push and mark the PR ready.
  If the repair allowance is exhausted, use `? s r` to set a higher total,
  keep it with `RET`, then use `? r`.
- Use `j` after inspecting a review conflict to retry the saved adjudication
  once. A changed candidate or discussion can require a normal resume first.

Use the [CLI](../docs/manual.md#execution-settings-and-recovery) for assignment
overrides, approval bypass, adoption of inspected workspace edits and
regenerating individual stages. The inbox never selects those options.

### Recover an uncertain write

If a comment or PR creation might have reached GitHub, press `? w` to inspect
the saved requests and check GitHub. Compare the displayed content with
GitHub before pressing `RET` on a recovery button for **one** action.

- **Record accepted write** checks GitHub again and records the receipt.
- **Confirm absence for later retry** requires your confirmation and another
  successful check that the write is absent. If the write has appeared in
  the meantime, the backend records the receipt instead.

Ambiguous or changed results cannot authorize a retry. Recovery sends no
comment or PR and runs no models. Use `?` again to choose a separate
planning, approval or resume action when ready.

### Inspect a stopped run

Press `RET` on a saved issue and look under **Acceptance review**. The heading
shows the last recorded assessment and review round when available. **Current**
means the evidence matches the saved specification, Owner batch and candidate.
A current review can still request changes. **Incomplete** explains what is
missing and shows any confirmed findings. **Stale** means the records disagree,
so the buffer hides the findings. Refresh with `g` after a terminal run stops.

Disputed findings appear first, followed by open and closed findings. Press
`TAB` on a finding such as **R2** to follow the same concern across rounds.
You can compare the original evidence with later observations and read why
reviewers or an adjudicator kept, closed or reopened it. Expand **Repair cycles**
to see which findings each repair targeted and how much of the allowance it used.

The latest **Verification gaps** show the failed checks, reasons and suggested
manual commands. Earlier gaps start folded. The buffer never runs these commands.
Under **Workflow**, press `RET` on an available **Execution report** link to
open the local Markdown file or a published GitHub comment.

### Choose issue settings

Before planning, approval or resume, use `? s`. Select a numbered role to change its provider,
model or effort. The menu shows how to enable a second reviewer or planning
review and how to select a separate planning synthesis model. Use `-` in
those roles to disable them or restore synthesis to the planner. You can
also set the synthesis test policy, repair allowance, runtime and weekly
quota limits.

For a new workflow, `e` and `x` preview the terminal Economical and Expensive
presets in the draft, with the same version updates. Check the assignments,
then press `RET` to keep edits
in this buffer or `q` to discard them. The next confirmed workflow run
submits the choices. Saved workflows reuse their settings, including
individual CLI overrides. Changing implementation providers starts a fresh
conversation with the retained work. Completed evidence keeps its original
model attribution, and consumed time and repair cycles still count.

The Issues, Reviewer and Owner model menus list only the newest version of
each recognized family. For example, when Sol 6.1 and 6.2 are available,
the menu offers Sol 6.2. Other families and unversioned aliases stay visible.
Saved and manually chosen versions retain their own effort choices while
the provider still offers them.

**Model usage** groups calls by role, provider, model and effort. Rows follow
the first recorded call for each combination. A later repair using the same
settings adds to the original row. Parallel calls can appear in either order.

## Discuss a finding

Press `E` on a finding to explain it, or `C-u E` to ask a specific question first.
While editing its draft, use `C-c C-l` or `C-u C-c C-l` respectively. The
explanation shows the exact wording sent to the model, including unsaved edits.
In the explanation buffer, press `a`, enter a question, and press `RET`. The
answer appears below the explanation. Press `a` again to continue with the
same review evidence and earlier answers. `K` cancels a running request and
`q` returns to the draft. The discussion is private to this review session.

## GitLab Reviewer

Open a selected Forge GitLab MR with the same `V` or `M-x magit-auto-review`
command. From a GitLab checkout, the command offers saved reviews and accepts an
MR number or URL. `C-u M-x magit-auto-review` also accepts a number or URL.
Nested project paths, legacy MR URLs and diff/commit tabs are normalized locally.
Choose a project only when remotes are ambiguous; opening does not authenticate,
contact the forge, create a checkout or run models. Remote MR browsing is deferred.

`R` configures and runs/resumes Reviewer; saved models are retained. Fresh GitLab
runs ignore the GitHub suggestion default. If a saved run enables suggestions,
setup explains the incompatibility and `s` disables them for this run.

Edit and stage normally. `P p` displays a read-only preview of the frozen unsent
notes and native positions before the yes/no confirmation. Only each operation's
appended tracking marker is omitted. Slash directives are inert in publication;
the dashboard and editor retain your original wording. Declining sends nothing.
Partial retries preview and count only the remaining writes. Receipt links open
GitLab notes. `P r` checks uncertain publication receipts.

Conversations are read-only. History, elaboration (`E`), checkout (`w`), reports
(`J`), progress (`L`) and cancellation (`K`) are supported. Unsupported Reviewer replies, thread resolution, focused follow-up, verdict
choices and suggestions are hidden and direct commands fail locally. GitLab
defaults to Reviewer; `M` selects and remembers Owner for this project.
Use existing `glab` authentication for explicit network operations. Only
`gitlab.com` is supported; other hosts retain GitHub Enterprise handling.

## PR owner toolkit

Press `M` in the PR list or a toolkit buffer to select **Reviewer** or **Owner**.
The choice is remembered per repository. Existing installations default to
Reviewer. Switching leaves the previous buffer, folds, editor, and running
operation available. `M-x magit-auto-review-owner` opens an owner buffer directly.
Owner mode does not require a reviewer session and has its own keymap and menus.

Task completion and final verification are separate. If every task finished but
the independent final review could not complete its checks, the batch shows
**Verification incomplete**. Its full blocking reason and Result remain visible;
the progress log also retains the full conclusion. Resolve the reported
prerequisites before resuming with `r`. Earlier **Done locally** batches retain
their verified commits; pushing those commits and publishing replies are separate
explicit actions.

The owner buffer groups incoming discussions and queued local findings under
**Attention needed**, followed by **Your GitHub comments** when available,
**Fixes**, **Replies**, and **Deferred / History**. Expand an item to read its
complete conversation, code hunk, resolution/outdated status, or review verdict.
An empty Request changes review remains a visible status item without inventing
a code-fix task. New/edited incoming messages return handled or deferred feedback
to attention; the user's own messages remain context without unread alerts.

From Reviewer, press `o` on a finding, a status heading (for example Unstaged), or
a region of sibling finding headings to **Send to Owner for fixing**. The owner
buffer imports those items in their displayed order and focuses the first one;
`f` fixes the item at point. No group region is activated automatically. To fix
a batch, use `f` on an Owner group heading or select sibling headings explicitly.
An Attention needed group includes every item currently in that group, including
previously imported findings. The handoff itself is local and invokes no model.
It uses the saved draft text and preserves the original findings, reviewed commit,
and code/discussion context. Resolve an active inline edit before sending.
Reviewer wording and staging stay unchanged.

Imported items are labeled **Local review**. `G` preserves them; it does not
import unpublished reviewer findings. Repeating `o` on unchanged findings selects
the existing copies. Sending edited wording again saves the prior copy and
invalidates dependent assessments, requiring replanning. Local copies do not
silently follow later reviewer edits or generations. Their commit associations
are retained, but no GitHub reply or resolution target is invented for them.

When you are both author and reviewer, your own published feedback is also
fixable. `G` exposes it under **Your GitHub comments**, without counting it as new
incoming feedback. Use `f` there directly, or `U` to queue it under Attention
needed; `h` and `k` move it to history/deferred. Replies from teammates still
generate attention normally. These feedback items use the usual commit-linked
reply workflow because they already have GitHub destinations.

Publication receipt markers are hidden from feedback text. A review containing
only a marker remains in history and is not counted as a fixable comment.

To change provider, model or effort for a stopped fix, choose settings with `R`
and save with `S`, then select the paused fix and press `r`. The same batch resumes
with the new settings for its unfinished work; completed work keeps its original
model attribution. Until then, **Verification and task details** show the batch's
saved settings and note that resume uses the current session settings. A verified
fix keeps its settings. `T` trusts inspected repository agent configuration
changes; it does not change model settings.

An unused paused batch moves to History as **Superseded** when newer verified
fixes cover all of its unchanged feedback. It no longer offers resume, and its
original error remains inspectable. Batches with model attempts, saved work, or
adopted changes stay visible for reconciliation.

Unchanged replies confirmed by this owner's publication receipts do not mark
the original feedback changed. A verified fix with a published commit-linked
reply moves to History when its thread is resolved. New feedback or reopening
the thread restores attention; explicit local triage is preserved. Resolved
threads are excluded from **Your GitHub comments**, so starting a group fix there
selects the remaining available items. All conversation text stays inspectable.

Owner headings use separate customizable faces:
`magit-auto-review-owner-heading` inherits Magit's heading color and is bold;
`magit-auto-review-owner-attention` uses the default text color in bold;
`magit-auto-review-owner-item` inherits `shadow` with normal weight. Themes and
`M-x customize-face` can override each independently, including in terminals.

| Key | Owner action |
| --- | --- |
| `g` / `G` | Reload and check local fix commits / explicitly fetch GitHub |
| `f` | Plan, fix, and review the item, group, or selected sibling headings |
| `V` | Verify selected concerns without a fixer invocation |
| `R` | Edit all Owner settings locally; `S` saves, `q` cancels |
| `i` / `h` | Acknowledge inspected feedback/context / finish feedback or a verified fix locally |
| `k` / `U` | Defer / restore feedback locally |
| `r` / `A` | Resume the selected batch / explicitly adopt manual changes and reverify |
| `p` / `? S` | Replan and resume unfinished work / skip the selected task and resume |
| `d` / `C-u d` | Saved logical fix/task/batch diff / current partial changes since its checkpoint |
| `m` / `C-u m` | Prepare the selected logical fix or next batch commit / inspect Magit without staging |
| `C-u f` | Fix/review the item or group, then automatically commit and stage replies |
| `C-u r` | Choose automatic or manual completion and resume the selected batch |
| `a` / `C-u a` | Detect exact commits / explicitly associate selected feedback and commits |
| `c` / `e` | Compose a reply / edit an unpublished reply |
| `s` / `u` | Stage / unstage replies, a reply group, or sibling headings |
| `P` / `O` | Preview and explicitly publish staged replies / recover uncertain publication |
| `x` / `X` | Explicitly resolve / reopen a GitHub thread |
| `T` | Inspect changed agent-configuration diff and authorize its exact contents |
| `L` | Progress, or the selected provider attempt's event log |
| `K` | Cancel the owned operation; retain partial work and saved reports |
| `b` / `B` / `M` | Open on GitHub / PR list / toolkit chooser |
| `?` / `? +` | Actions for the current selection / complete owner command reference |

The progress log includes timestamps, PR identities, and the number of selected
feedback items at launch. Finishing a provider process does not mean a fix is
verified: the header/log say **Fix verified** or **Fix paused**, with task counts
and the current blocker. Expanding a paused fix shows that reason without opening
historical reports. `m` explains the pause and opens status only, preserving the
unstaged changes; inspect and resume that batch with `r` for remaining verification.
When the implementation succeeded and only review was incomplete, resuming
unchanged work retries that review and the combined check, without rerunning the
successful fixer. Review can use disposable Git fixtures outside the checkout.
Concrete defects, including failing regression tests, request changes and enter
the bounded repair pass instead. An unchanged completed rejection resumes with
its saved findings if a repair remains. A second task repair requires a changed
tree and independently reviewed progress on blockers, feedback items, or existing cases. In automatic mode, new verification evidence can keep a repair running beyond
the usual limit. The recovery supervisor tests hypotheses in a disposable checkout and hands a
demonstrated improvement to the fixer. Owner settings let you override its
inherited task check model. The generated execution diagram records the evidence,
handoff and outcome. Press `r` to investigate an eligible saved technical stop.
After two inconclusive turns Owner holds the task and shows the diagnosis. If selected feedback
changed, inspect it and use `p` to replan and resume.

During automatic final review, Owner can pause for a release-scope decision.
Press `D` on the fix to see the observed consequence, the evidence for fixing
it and the protected cases. Require the behavior, defer the named behavior, or
edit a boundary for this batch. The answer resumes independent verification.
Plain `r` redisplays a pending question. The execution report records the answer
and the assessed limitations.

The same decision is available from the terminal. Read the batch for its
pending `release_question.id`, then use the displayed ID in the answer.

```sh
bin/pr-review owner 123 answer --batch "$batch" --question-id "$question" --release-choice require
```

Use `--release-choice defer` for the named behavior, or `--release-choice boundary`
with `--release-boundary "…"` for an explicit batch boundary.

Other operations retain explicit completion and stopped/error messages.

Owner `F` is unbound; interactive provider handoff is deferred. Reviewer `F`
continues to check existing conversations against pushed code.

A group fix snapshots the selected items in displayed order. The planner may
combine overlapping concerns and add prerequisites; independent tasks use display
order as the tie-breaker. Tasks run sequentially in one owner worktree, with a
lightweight focused check after each task and a final verification of the combined
patch by the shared review engine (independent reviewers, then synthesis). Inspect task
expectations, per-item outcomes, performed checks, blocking findings, retained
attempts, and commit associations in **Fixes**. Each fix expands to a next step
and short result, plus the included feedback for a group fix. **Verification and task details** and **Attempt history** start
folded; older failed reviews remain in history without obscuring the final result.
`?` offers actions for the selected feedback, fix, or reply, with its next step
above the menu. `+` opens the complete command reference. Settings default from the
customized processing-provider defaults when a session is first opened. A new
session created by a review handoff instead uses that review's saved processing
choice. Existing Owner roles remain independent. Model/effort choices come from fresh
provider metadata. Owner verification uses focused checks.

The Owner header lists **Fix**, **Task check** (`review`: the focused per-task checks
in the settings screen), and the **Final review** reviewer slots and synthesis of the shared
review engine. The header shows the effective configuration, so a saved session without
`final_review` displays the single reviewer that will actually run (its task-check
choice, which is also its synthesis). A fix's **Verification and task details** show that
batch's saved settings the same way.

`R` opens one settings screen. The role prefixes are `f` (implementation), `r`
(task check), `1`/`2` (final reviewers), and `s` (final synthesis); follow a prefix
with `p`, `m`, or `e` for provider, model, or effort. `x` adds/removes reviewer 2;
`t` selects final-synthesis testing policy. `g` refreshes model metadata.
`S` saves all edits together; `q` or dismissal discards them. No configuration
action starts inference. Metadata failures and unsupported values remain visible.

In a new Owner session, `R` updates inherited Codex defaults in the draft once
fresh metadata arrives. Each role gets the newest listed version in its own
family that supports its effort. For example, Sol 6.1 can advance to Sol 6.2
even when Astra 6.3 is available. A manual model selection survives refresh.
Press `S` to use the displayed choices for fixes. Opening the menu alone leaves
the Owner header and saved settings unchanged.

Explicit model customizations, review handoffs, saved settings, sessions with
batches and sessions created before this feature keep their models. To upgrade
all Codex roles in an existing draft, press `U` after discovery, inspect the
choices and press `S` to save or `q` to discard. This keeps the current effort
and never downgrades a version.

A legacy session keeps its implicit final review when only implementation or
task checks are edited. Editing a final-review control makes those settings
explicit. Synthesis never automatically follows changes to explicit reviewers.
The batch row says whether the draft matches the selected batch, changes only
recovery settings, or changes the choices its resume will use (a verified batch
keeps its settings). `b` reverts the draft to the selected batch's saved settings
(or the sole unfinished batch's when none is selected); it does not save or resume. A save failure retains edits.
If settings changed elsewhere while the screen was open, saving refuses to
overwrite them: reopen the screen and reapply the intended changes.


In Owner settings, **Reuse fixer conversation** applies to new batches and defaults
to on. Each task can continue its own Claude or Codex conversation after independent
review. Provider transcripts, including tool output, follow the provider's local
retention settings. Turn the option off before starting a batch for ephemeral
fixer calls. The progress log identifies fresh and resumed turns. An explicit
replan, alternative approach, or adopted checkpoint starts a fresh conversation.

After a pause, inspect the saved patch with `d`, current partial changes with
`C-u d`, and the full worktree/index with `m`. `A` accepts inspected edits for
reverification without moving the original batch baseline. Unstage code before
resuming; source is preserved. `p` replans changed or unfinished feedback against
accumulated edits, then automatically resumes execution. Skipped prerequisites block dependent tasks. Changed HEAD
requires manual reconciliation and a new batch. A running buffer can be left
with `q` or by switching toolkits; cancel with `K` before killing it.

The pause summary counts both tasks and original findings. When Owner holds a
failed task and continues independent work, the progress log names both tasks.
Expand **Verification and task details** in the batch to see the held candidate
and the reviewer's reproduction steps. A recovery plan must explain how its
repair preserves each retained case. Owner requests a corrected plan when an
expectation conflicts, before sending the repair to the fixer. Independent review
can correct a generated expectation by quoting the original requirement and
rechecking the same candidate. When all tasks are complete and combined
recovery pauses, the Next line indicates whether `r` can investigate or retry final verification.

For a new `f`, a clean owner worktree that is behind GitHub fast-forwards to the
fetched PR commit before planning. The progress log shows the update, and the new
fix records that commit as its baseline. This lets you continue after pushing
changes from another checkout. A saved batch resumed with `r` keeps its original
baseline. Local changes, unfinished batches at the current HEAD, in-progress Git
operations, or genuine divergence require inspection with `C-u m`; no automatic
stash, rebase, or merge commit is used.

After a successful group fix, expand its batch to see **Logical fix commits (in
order)**. Each reviewed task normally becomes one commit; related findings can
share a task. The batch shows **Fixes committed N/M**, and each commit row names
its findings and either the detected hash or its next step. `m` on the batch
prepares the next uncommitted fix and opens a native Magit commit editor with
that fix's message. `m` on a commit row, task, or feedback targets its logical
fix; feedback uses its latest related batch. Elsewhere `m` uses the latest batch's
next commit. Selecting a later fix explains which earlier commit must come first.
Edit the message if needed, commit with `C-c C-c`, return to Owner and press `g`,
then prepare the next commit. `d` on a commit row shows just that fix's saved patch.
The full group finishes its combined review before commit preparation is enabled.
Staging uses each reviewed snapshot, including earlier versions of files that
later tasks also edited. It does not split work by filename or guess patch ownership.
If the task chain is intact, later combined-review repairs or adopted and
reverified changes become a final **Integration repair** commit. Every affected
finding links its task commit and the integration repair; no fixed-in replies are
created from a partial series, and publication waits for the full series to be
pushed. Only the final tree has passed the full combined verification; task
commits may depend on the repair. Missing or discontinuous task checkpoints still
produce one combined commit with an explanation. Outcomes satisfied by earlier
changes share a commit rather than creating an empty one.
Later unstaged edits, including edits to the same files, remain unstaged. Existing
staging is accepted only when it contains exact versions from this fix; unrelated
or conflicting staging opens status with an explanation and remains untouched.
Paused, stale, empty, or already committed fixes also open status without preparing
a commit. An existing commit editor keeps its human wording. `C-u m` always opens
status only, including when inspecting partial work or staging manual changes.
When the saved fix already exists as an exact commit in the current branch,
`m` names that commit and opens status without asking for another association or
restaging it. This also works after later commits have advanced HEAD.

For automatic completion, use **`C-u f`** on an item or group. The full group
passes final review before committing begins. It uses the same ordered logical
fixes and explained combined-commit fallback as `m`. Hooks, signing, and identity
follow normal Git configuration. Each commit's actual parent/tree is checked;
unexpected hook changes stop for inspection without resets or lost edits.
There is a 120-second timeout per commit (`PR_REVIEW_COMMIT_TIMEOUT` overrides it).

Invalid plans receive up to two automatic correction attempts with the rejected
plan and validation error. Fixing begins only after a valid plan is accepted.
If correction fails, the paused batch and attempts are retained; `r` retries
planning with the previous error. Provider failures and changed source or feedback
stop without consuming further planning attempts.

The batch shows **Auto commit**, progress, and staged reply counts. Its matching
local findings finish automatically. GitHub feedback gets a staged reply with
its own commit link and original thread/timeline destination. **Awaiting push**
means selected for publication but not yet publishable. After pushing, `P` checks
every selected reply and shows the exact preview before asking for confirmation.
`C-u f` ends after commits and reply staging; it does not wait for a push or
automatically publish. `g` only checks local state. After pushing, `G` confirms
the push and updates the displayed reply state; `P` also performs that check.
Already staged replies need neither `a` nor another `s`. For manual commits,
`a` before pushing records the link; after pushing, `a` creates staged replies.
A blocked reply stops the whole preview; it is not silently omitted. Changed
context or lost previously confirmed remote commits require inspection. Initial
waiting for a push preserves staged selection.

Ordinary `r` remembers the batch's completion mode. `C-u r` chooses automatic or
manual completion, also allowing an existing verified batch to opt in. A paused
automatic phase retains successful verification and any completed commits.
Recovery detects a commit even if the process stopped before saving its result,
and repairs missing reply drafts without duplicate commits or provider reruns.
Unfinished reply preparation can be resumed even after every commit exists.
An existing human reply, edited wording, explicit unstaging, or uncertain
publication is preserved. Missing destinations and conflicting drafts appear as
reply-preparation issues. Finish/cancel an open Magit commit editor before an
automatic start/resume. `K` cancels; `g` never starts commits or publication.
Once committing has started, replanning/adopting requires reconciliation and a
new batch. Interactive provider `F` remains a separate future feature.

The owner Magit buffer shows **Push PR** with the intended destination. Use `P u`
to push to that upstream after committing. The local owner branch has a unique
name, and the PR may target a fork. New owner branches configure that upstream
without a same-name push-remote; old generated mappings migrate on the next fix
or commit preparation, preserving manual configuration. Missing or ambiguous
remotes require manual upstream configuration. `a` creates staged fixed-in replies
only when exact verified commits have reached the fresh PR head. For a recorded
sequence, each reply links to its own logical fix commit; already committed
prefixes can be associated independently. `C-u a` supports explicit associations
for arbitrary splits or extra changes. Inspect/edit those
replies with `P`. For eligible commit-linked replies, choose **publish and resolve** to finish their threads in one pass, or **publish only** to keep the discussions open.

`a` reports the saved commit associations, or explicitly says when none matched.
Linked hashes appear on the finding and batch headings even when folded. These
identify the verified commits. For an imported finding published inline on GitHub, Owner can stage its reply on the thread identified by the publication receipt.

After committing, return to Owner and press `g`. It checks reachable local commits
for a unique exact group commit or a recorded sequence of reviewed task trees
with matching sole parents, then
automatically finishes unchanged local findings with verified `fixed` outcomes.
It shows **Committed HASH** and moves both their feedback and fully handled fixes
out of the active sections into **Deferred / History**. GitHub feedback retains
its reply/resolution steps. No GitHub fetch, model, staging, or commit is triggered.
Each confirmed logical fix can finish its local findings while later commits
remain pending. Arbitrary splits/rebases and changed or incomplete verification
require inspection. Existing single commits covering a whole group stay recognized.
An explicit `U` or re-import overrides automatic completion for that finding's
current fix. If a detected commit becomes unreachable, automatically finished
feedback returns to Attention; manual handling stays respected.

`h` still finishes selected feedback or a verified fix manually. Fully handled
fixes move to History and read **Done locally**. No reply is required for local
findings. **Verified** means the automatic review passed; the saved reports and
commit links stay available after completion.
On a batch or task, `h` handles only its verified feedback; skipped and unrelated
items stay as they were. Paused or stale fix results must be inspected before
using this shortcut. Direct feedback triage remains available independently.
With no staged replies, `P` offers to finish open threads with eligible published fix replies. `x` resolves an individual thread.
Select a particular fix or its feedback before `r`: pressing it on the Fixes
header gives a selection hint and never silently resumes the latest batch.

The owner reply editor uses `C-c C-c` to save locally and `C-c C-k` to cancel.
If saving fails because the session changed, its text remains intact. `C-c C-r`
explicitly refreshes the save revision after you inspect the newer draft.
An edited draft becomes Unstaged. For changed conversation or association context,
inspect it and press `i` on the reply before staging again. `O` reads back uncertain
submissions; only confirmed replies become Published, and an unsent remainder
requires another staging/preview cycle.

See the [owner manual](../docs/manual.md#pr-owner-workflow) for recovery rules
and the [roadmap](../docs/roadmap.md#interactive-owner-fixes) for planned interactive fixes.

## Review flow

| Key | Action |
| --- | --- |
| `TAB`, native section navigation | Fold and navigate comments, code, and conversations |
| `s` / `u` | Stage / unstage the whole comment, status group, or selected sibling headings |
| `e` | Edit the comment body inline; surrounding context is read-only |
| `C-c C-c` / `C-c C-k` | Save the draft locally / cancel the new comment or edits |
| `C-c ?` | Save/Cancel help while typing; `?` remains ordinary punctuation |
| `C-c C-r` | Recover an unsaved/stale edit as a new current draft |
| `C-c C-e` | Return to the active inline editor after scrolling away |
| `c` / `f` | Choose an attachment and compose a new comment / follow-up |
| `o` | Send a finding, status group, or sibling headings to Owner; press `f` there to fix |
| `k` / `r` | Exclude the selected draft from publication (Suppressed) / restore it |
| `a` | Choose code, an existing thread, overall assessment, or automatic placement |
| `RET` | Visit the file at the reviewed revision with the actual range highlighted |
| `d` / `l` | Full PR diff / secondary evidence locations |
| `C` | Open Conversations, including unmatched and outdated unresolved threads |
| `B` | Return to the repository PR list; `g` there discovers PRs on GitHub |
| `M` | Select Reviewer or Owner toolkit |
| `g` | Open the latest completed results locally; history buffers stay pinned |
| `G` | Explicitly refresh GitHub discussion and last-checked source information |
| `R` / `N` | Configure and run/resume / open the current completed review from an older or history view |
| `h` / `y` | Browse history / recover selected saved text into the current review |
| `v` | Choose one overall PR verdict for the next review |
| `P` | Publication Transient: choose verdict with `v`, publish with `p` |
| `b` | Open the published comment at point (or the PR) on GitHub |
| `L` / `?` | Progress and receipt URLs / context-sensitive action menu |
| `K` | Cancel the owned backend operation, retaining saved work |
| `q` | Close a menu or return from a context/history/log window |

`R` opens a populated Transient: change any settings, then `r` to run/resume, or
`q` to cancel. `C-u R` opens the same menu. Saved reviews retain their own settings;
new reviews use `magit-auto-review-reviewers`, `magit-auto-review-claude-model`,
`magit-auto-review-codex-model`, the corresponding `*-effort` variables,
`magit-auto-review-processing-provider`, `magit-auto-review-synthesis-tests`,
and `magit-auto-review-suggested-changes` (default nil). The processing-provider
customization defaults to nil (automatic): it follows a fresh sole reviewer or
uses Codex for a pair. Set it to `"claude"` or `"codex"` to select a provider
explicitly; saved and pending processing choices remain independent of reviewer changes.
New reviews use Opus + Sol at high effort, with Codex/Sol processing.
The model customizations default to nil. Once fresh choices arrive, setup
advances the backend's Codex default to the newest compatible version in the
same family, just as in Owner settings. Explicit customizations and saved session
settings take precedence. Menu changes do not alter these defaults.

In setup, `c`, `m`, and `e` select the first reviewer's provider, model, and
effort. `x` adds or removes the second reviewer; `C`, `M`, and `E` configure its
independent choices. `p`, `o`, and `O` configure the processing role. Both
reviewer slots may use the same provider.

In reviewer setup, `b` selects Haiku + Terra at high effort with Terra processing
for the Economical preset. `B` selects Fable + Astra at high effort with Astra
processing for the Expensive preset. Both presets follow compatible Codex
versions. Saved role choices take precedence. Either action refreshes model
choices and preserves testing and suggestion options. You can edit each role
before running. `s` toggles suggested changes.
`r` runs analysis for inspection;
`P` explicitly runs and publishes automatically as COMMENT, leaving uncertain findings, revisits and resolved/outdated replies
unstaged while eligible peers publish. Other publication blockers stop the batch.
The shared progress log links back to the originating review. This publication
choice is not saved as a default.

Suggested changes appear with their replacement range, before/after diff, and
verification evidence. Use `S e` to edit a generated replacement, `S v` to verify
active suggestions, or `S k` to remove the suggestion while keeping the finding.
The replacement editor uses `C-c C-c` to save; `C-c C-k` returns while retaining
its buffer. Edits unstage the draft and require verification again. Failed or
interrupted work is retained. See [suggested changes](../docs/manual.md#suggested-changes)
for eligibility, verification cost, and recovery.

Inside an individual review, `g` reloads that PR's saved results and `R r`
reruns that same PR. To review another PR, use `B`, refresh the list with `g`,
and select it. Switching PR buffers preserves saved history and any inline edit
in the previous buffer.

| Setup key | Setting |
| --- | --- |
| `c` / `C` | Choose the provider for reviewer 1 / 2 |
| `x` | Add or remove reviewer 2 |
| `m` / `M` | Select reviewer 1 / 2 model |
| `e` / `E` | Select reviewer 1 / 2 effort |
| `p` / `o` / `O` | Choose processing provider, model, and effort |
| `t` | Select focused checks or permit one full-suite attempt |
| `g` | Refresh model choices or retry discovery |
| `r` / `q` | Run/resume / cancel setup |

Model and effort controls open selection-only menus. Choices come from each
installed CLI's metadata using existing credentials; opening setup sends no review
prompt and starts no inference. Models with no advertised effort capabilities are
not offered. Discovery refreshes on opening; cached choices are display-only until
refresh succeeds. Run stays disabled while an enabled provider is loading or has
failed, or a saved model/effort is no longer supported. Choose a listed replacement
explicitly; the tool never silently substitutes a model. `q` cancels discovery too.

The processing provider uses its selected model and effort for synthesis, discussion
matching, reassessment, and thread adaptation. A single reviewer runs without
cross-review synthesis; a different explicitly selected processing provider remains
independent. Only selected providers need installation and authentication.

Focused verification permits checks of at most 60 seconds each and five minutes
total, without broad suites or timeout retries. Full permits one suite attempt
with a 30-minute limit plus the focused-check allowance. These are model
instructions, not enforced process timers. The policy applies to synthesis or the
single-provider structured review, is shown in setup, and is saved for resume.
Both independent reviewers always use focused checks, even when Full is selected;
the full-suite permission is reserved for synthesis to avoid repeated suite runs.
Changing processing settings preserves completed generations and their edits.

Sections start collapsed. Status headings contain `severity · filename: finding` headings
directly, with neutral bold text instead of the status heading's accent color.
`TAB` reveals the exact attachment and comment. Moving a comment collapses it
while preserving the folds of other comments and groups.

Severity is the model's impact assessment: Critical, High, Medium, or Low.
Expanded comments show each underlying finding's severity and its separate
blocking/non-blocking assessment. A comment covering several findings shows the
highest known severity; incomplete coverage is labeled “partly unrated.”
Human comments and findings without an identifiable rating show “Unrated.”
Older reviews recover explicit ratings tied to finding IDs in the saved synthesis
report. This is local display metadata: opening or refreshing the view does not
run models, rewrite drafts, change staging, or add labels to posted wording.

New model comments start Unstaged. After staging, point stays on the next
comment in the source section, so consecutive `s` presses work naturally.
Bulk staging skips invalid placements and comments needing individual judgment,
reports the reasons, and moves to the first skipped comment. A finding with no
structured primary location requires a manual placement; prose filenames are
never turned into guessed anchors.

Each draft item contains exactly one comment to publish, under **Your draft
comment** or **Your draft reply**. Human comments have **Draft comment** or
**Draft reply** headings rather than a model severity. The foldable **GitHub
discussion** contains already posted messages for context. If two drafts reply
to the same thread, stage one with `s` and exclude the other with `k` on its own
heading or body. Only that outgoing draft is excluded; its context and history
remain available in Suppressed. `r` restores it. These actions do not alter the
GitHub thread. `?` explains the selected draft, posted discussion, or saved
version; draft actions on posted messages or versions are blocked to avoid
changing the containing draft by mistake.

Code has old and new line numbers. Highlighted lines are the exact attachment,
and your comment appears directly beneath them. Replies follow a foldable full
conversation, including resolved/outdated labels. An outdated conversation uses
its saved original diff hunk. `RET` opens an immutable Git revision, not the
working-tree file. `q` returns from that window, the full diff, or evidence.

`e` puts point in the displayed comment body and enables ordinary text typing.
The body is highlighted and the header starts with **EDITING** and save/cancel
keys. Save, Cancel, and `C-c ?` help also appear immediately above the input.
An empty body shows “Type your comment here…” (or “Type your reply here…”);
start typing at that prompt. The prompt is display-only and is never saved or
published. Context and validation messages remain protected after rejected edits.
`C-c C-e` returns to the body if you scroll away. Single-letter review commands
are suspended until you save or cancel. `c` on a code line selects that attachment;
elsewhere it asks for code, an existing thread, or an overall PR assessment before
opening the editor. The code/thread picker uses `RET` to choose and `q` to cancel.
`f` on a Published comment starts a separate follow-up and asks for its attachment
unless it already identifies a reply thread. Existing drafts use `a` to change
their attachment, including older unplaced drafts.

New comments remain unsaved compositions until they have an attachment and
nonempty text. `C-c C-c` saves them as Unstaged drafts and opens their text under
Unstaged; it does not publish. This includes comments created on code inside a
Staged item: each is a separate draft, with its own code context and attachment.
Saving an existing edit also expands that draft and places point at its text.
`C-c C-k` cancels a new comment without creating an empty item. When editing an
existing draft, cancellation restores its saved text. Publishing remains `P p`
after staging the desired drafts.

Changing text or placement unstages the complete comment and preserves prior
saved wording. Saving unchanged wording preserves staging. Manual placement is
shown with its current code range or discussion in both the expanded item and
the `a` prompt. It is separate from the automatic recommendation and stays selected through context
refreshes. If it becomes invalid, the comment needs correction; it is never
silently redirected. `A`, offered for a draft attached to a discussion, asks the saved processing provider to
consider the full conversation, displays a suggestion, and saves it only after
acceptance. The original remains in saved versions.

Structural redraw is suspended during inline editing. Background progress only
updates the header. A stale save leaves text and undo intact. `C-c C-r` can
recover that unsaved text into the current generation when the previous one has
been replaced.

## Publish what is staged

Reviews started with `pr-review PR --auto-publish` share these saved drafts.
Opening one in a fresh Emacs session shows the last automatic outcome, current
attention, and whether analysis itself is unfinished. A paused replacement is
identified separately from the previous completed review still on display.
After manual analysis completes, the earlier automatic outcome is marked
superseded; its log stays available, and its old trust request is retired.
Attention links reveal the affected finding and its exact reason; headings mark
both correction requirements and findings requiring individual judgment.

Inspect uncertain findings or resolved/outdated discussions, then press `s` on
the individual draft to accept it, or `k` to exclude it. Use `a` for placement,
`e` for wording, and `i` after inspecting changed discussion. `R r` resumes saved
analysis, `T` explicitly trusts a saved agent-configuration snapshot, and `L`
opens the saved automatic-operation log through the backend, preferring progress
from a newer operation started in this buffer even after it finishes or fails.
If the saved log cannot be retrieved, `L` reports the error and opens frontend
progress instead. `P` provides
publication and recovery for uncertain/failed submissions. Confirmed posts remain
Published. Opening or navigating the buffer performs no models or GitHub calls.

After manual decisions, finish publication here with `P p`. Automatic mode stops
instead of publishing an unresolved batch or taking over unpublished manual work.
Its historical stop message remains available while the current attention list
updates as you resolve items. The automatic whole-batch rule does not restrict
your deliberate manual staging selections.

Expand Staged to inspect the exact wording in code/conversation context. The
heading shows **your** verdict; the model suggestion is separate. `v` (also in
`P`) opens a chooser for Comment, Request changes, or Approve. This is one overall
assessment of the PR, submitted with the staged batch, not a per-comment label.
New drafts default to Comment; Approve and Request changes require your explicit
choice. The model suggestion remains separate, and existing explicit choices are
retained. On your own PR, GitHub permits Comment only, which still
supports inline discussions. The choice belongs to this review, not global
Transient defaults.

`P p` refreshes and validates the source snapshot, complete discussion, account,
and attachments. Changed discussions return dependent comments to
Unstaged. After reading a changed discussion, `i` marks it inspected; this does
not stage, rewrite, or publish the draft. That action is offered only when
inspection is required. Then stage again. The
final confirmation shows counts and the chosen verdict.

One draft becomes one posted comment. New inline comments form a GitHub review;
thread replies go individually to their threads. The optional overall assessment
is explicit text, not a list of findings. At most one overall assessment is
staged per review. Tracking metadata is appended as hidden HTML comments for
recovery. No wording is combined or rewritten during submission.

Partial success moves only confirmed comments to Published. Unsent comments
remain Staged. “Resolve uncertain submissions” checks GitHub for exact markers
before a retry. A known submitted review/verdict is never sent again merely to
finish its replies. Published comments are read-only; create an explicit new
follow-up instead of editing remote text. Confirmed publication produces a
persistent success message and receipt URLs in `L`. Expanded Published items
show their GitHub URLs; `b` opens the selected comment directly. The parent
review URL also appears above the status sections.

The Python backend and terminal CLI always use the same draft ledger and
publisher as Emacs. `pr-review drafts DIRECTORY` opens saved drafts locally
without authentication or model calls. Fresh drafts start Unstaged in both
interfaces; switching interfaces preserves exact edits, staging, and receipts.

## Conversations and follow-up

`C` opens a separate Conversations buffer using the saved snapshot. All unresolved
threads are listed, including outdated ones; resolved threads are available in a
collapsed group. Each conversation contains its complete discussion, saved code
context, participation marker, and any follow-up assessment. `g` loads saved
results and `G` explicitly refreshes GitHub. `q` returns to the preceding view.

| Key | Conversation action |
| --- | --- |
| `c` | Compose an attached reply; save locally with `C-c C-c` or cancel with `C-c C-k` |
| `F` | Check the thread at point or selected sibling thread headings |
| `x` / `X` | Resolve / reopen the thread after fresh permission and context checks |
| `RET` / `b` | Visit saved code / open the conversation on GitHub |

Resolve/Reopen are direct commands, separate from staged publication. If the
source or discussion changed since display, the refreshed view asks you to inspect
it and invoke the command again. An uncertain response is read back; no automatic
retry is sent. Resolution does not change your submitted review verdict.

`F` uses the saved processing provider and focused verification limits at the
latest pinned commit. Its new generation assesses only selected conversations;
it does not scan the whole PR or produce an overall model verdict. Each outcome
includes evidence and limitations. Assessments become stale when their source or
conversation changes. `c` can seed a reply from a fresh saved suggestion, but no
draft, publication, or resolution happens automatically. The publication preview
discloses limited coverage if you explicitly submit a verdict from this generation.

The status summary separates GitHub's review status, your submitted decision,
later Comment activity, and your next publication verdict. GitHub review status
does not establish overall merge eligibility. Unrelated resolution metadata leaves
drafts staged; changes to their discussion dependencies require inspection. New
inline and overall comments retain conservative review-wide discussion dependencies.

Recovery, cancellation, agent-configuration trust, and manual GitHub refresh are
grouped under Advanced in the main help menu, with their existing keys.

## Generations and history

A replacement finishing displays “New review ready” and records completion in
`L`; it leaves the displayed text in place. In the main review buffer, `g` loads
the latest completed results without rerunning analysis. If a replacement is
still running or has failed, `g` keeps the previous completed review available.
An open inline editor prevents refreshing until its text is saved, recovered,
or cancelled. Earlier saved edits, staging, and publication receipts remain in
history; they are not copied into new findings.

In an explicit history buffer, `g` refreshes only that saved generation. `N`
opens the current completed review and leaves read-only history mode after
resolving an active edit. Neither command publishes. To submit the current
staged comments, use `P p`.
The header reports the reviewed commit and when GitHub was last checked; it
does not describe cached information as live.

`h` lists generations, including earlier runs at the same commit, interrupted
attempts, and saved human-edit counts. `RET` opens a read-only contextual view.
Saved text versions are earlier wording for recovery, never additional outgoing
comments. Empty or whitespace-only versions are omitted from the view; their
stored history is retained. Expand a saved version or historical combined document,
then use `y` to recover text into an existing current comment or a new Unstaged
draft. A new recovered draft needs a current attachment before staging.

Old code objects are pinned with Git refs, and conversations and receipts remain
with their generations. No history is automatically pruned. No LLM or heuristic
matches old and new findings to carry human edits forward automatically. Legacy
combined Markdown edits are retained as documents for explicit recovery only.

## Development and validation

```sh
make check-backend              # Python backend and Bats integration contracts
make check-emacs                # Byte compilation and ERT, including real API use
make check-all                  # Both
```

`EMACS` selects the executable. Both compilation and ERT disable site startup to
prevent installed auto-review code from being preloaded. Environment/profile load
paths remain available. Known dependency checkouts in `/opt/emacs-lisp` are
added automatically, including `lisp/` subdirectories. Use
`AUTO_REVIEW_EMACS_DEPENDENCY_ROOT` for a different checkout root, or
`AUTO_REVIEW_TEST_LOAD_FILE` to override discovery with a custom setup file. This file must load only third-party
dependencies, not an installed auto-review package or its autoloads. The runner
checks that auto-review code comes from the checkout or its temporary bytecode and
reports `Auto-review test contamination` if foreign code has already been loaded.
See [contributing](../CONTRIBUTING.md) for dependencies and validation guidance,
[the protocol](../docs/api.md) for the frontend/backend contract, and
[the manual](../docs/manual.md) for the underlying review workflow.

### Open the checkout

Press `w` (Open checkout) in either the reviewer or Owner toolkit to open Dired
at the checkout root. Reviewer history stays pinned to its retained checkout;
Owner opens the live worktree containing the fixes. The action works during a
run and after completion. Missing checkouts produce a short explanation without
creating directories or starting work. Existing `m` and `C-u m` behavior is unchanged.

CLI review and fix progress prints `Checkout: /absolute/path` when the checkout
is available, including on resume. This is separate from the session/artifact
directory. JSON result output remains unchanged.

## GitLab Owner

Select Owner with `M`, use `M-x magit-auto-review-owner` with an MR number/URL, or
choose a retained Owner session from the GitLab entry prompt. Opening cached
state does not authenticate or run models. `G` fetches feedback and authoritative
permissions. `c` / `e` compose/edit, `s` stages, `P` previews and publishes, `O`
recovers uncertain receipts, and `x` / `X` resolve/reopen supported threads.

The publication preview uses the frozen protected body and native destination.
It explains when replying converts a standalone comment into a thread; drafts
and feedback identity survive that conversion. Editor wording stays unchanged.
An uncertain write is never resent merely because lookup is empty.

`f`, `V`, resume, commit preparation/association and Reviewer handoff require an
open same-project MR with a known source branch. Fork MRs keep conversation
actions and display why fixing is unavailable. Existing settings, verification,
optional automatic commits, explicit push/publication, reports, logs and
cancellation remain available. Issue fixing is deferred.
