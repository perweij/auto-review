# Auto-review frontend protocol, version 1

`pr-review api` accepts one UTF-8 JSON request line on stdin and emits NDJSON on
stdout. All events have `protocol: 1` and a `type`: `started`, `progress`,
`result`, or `error`. There is exactly one final result/error. Errors exit
nonzero and contain `{code,message,...}`. Request bodies are data, never shell
fragments. Use argv invocation and a pipe, not interpolation into a command.

`cwd` is a filesystem directory, not shell text. Frontends should send an
absolute filename: the Emacs frontend expands home abbreviations (`~/…`) and
relative directories before encoding requests. The backend does not perform
shell expansion on this field.

```sh
printf '%s\n' '{"protocol":1,"command":"capabilities"}' | bin/pr-review api
```

The backend owns state layout and migrations. Clients must use this API, rather
than opening manifests, Markdown artifacts, or publication ledgers. `session`
is an opaque selector returned by discovery; `generation` and `revision` are
opaque identities, not paths clients should interpret.

The terminal `--settings-file` schema is separate from this protocol's model
triplets and interactive Owner settings. Generate complete terminal templates with
`pr-review --generate-json-config PATH` or `fix-issue --generate-json-config PATH`;
see the [complete field contract](manual.md#complete-terminal-configuration-files)
and [CLI recipes](cookbook.md). Do not send named terminal configuration files as
API settings objects.

## Local read operations

| Command | Additional request fields | Result |
| --- | --- | --- |
| `capabilities` | optional `forge`, `session` | Protocol version, features, command names, supported `placements` and `verdicts` |
| `review-target` | `cwd`, optional `pr`, `repository`, `forge` | Local normalized `forge_project`, `repository`, numeric `pr`, canonical `url`, capabilities and `projects` candidates |
| `discover` | `cwd`, optional `pr`, `repository`, `forge`, `include_worktree_owner` | Matching saved sessions in this Git common directory. For an exact project and PR, `include_worktree_owner: true` also searches the existing review worktree’s owning checkout when the caller has no match. |
| `pull-requests` | `cwd`, optional `repository` | Repository choices, cached PR list, last-check time, and matching saved sessions |
| `read` | `session`, optional `generation` | Saved review, comments, contextual rows/threads, staging, last check, operations |
| `review-log` | `session`, `operation_id` | Saved automatic-operation log as `{operation_id,text}`; operation must belong to the session |
| `history` | `session` | Generations, commits, times, status, saved edits/document counts |
| `diff` | `session`, `generation`, optional `path` | Reviewed changed files, hunks, and patches |
| `file` | `session`, `generation`, `path`, optional `side`, `commit` | Immutable Git blob text and revision |
| `preview-comment` | `session`, `generation`, `revision`, `placement`, optional `title`, `body` | Unsaved comment rendered in context; no draft is persisted |

`review-target` reads Git remotes and retained manifests only: no authentication,
network/model calls, checkout creation or preference writes. `gitlab.com` selects
GitLab; other hosts retain GitHub Enterprise handling. An explicit GitLab identity
on another host fails. One unambiguous remote project is selected automatically;
saved reviews annotate competing remotes without overriding them. If remotes are
absent, saved manifests can establish a project. Ambiguous results have null
`forge_project`/`capabilities` and `projects` rows containing `forge_project`,
`repository` and saved-session annotations. Resubmit an explicit repository.

Discovery rows and review views expose `forge_project`; review views also expose
the same capability object. Filter explicit project/forge identity before MR/PR
numbers. Legacy GitHub manifests are read without migration. Running operations
are scoped by common directory, project and number; untagged legacy records need
saved-session evidence establishing their ownership.

Omitting `generation` in `read` selects the completed current generation. Pin
the returned identity for subsequent reads; do not silently follow a pointer.
The response separately identifies `current_generation`, `pending_generation`,
and verified running operations. Explicit `g` in the main UI selects current;
history buffers keep reading their pinned generation until the user chooses
`N` to open current. Background completion never replaces the displayed text,
and an open inline editor prevents structural refresh.

Repository discovery is separate from saved review discovery. `pull-requests`
returns `{repositories,repository,checked_at,pull_requests}`; each PR has `pr`,
`repository`, `url`, `title`, `state`, and `sessions`. Cached GitHub rows also have
`draft` and `head_branch`. After a refresh, `review_requested` is true on open
PRs where GitHub directly requests a review from the authenticated account.
Team requests and PR assignees do not count. Older cached rows can omit this
field. An unrefreshed saved PR has state `UNKNOWN`. Multiple
repository remotes require an explicit `repository` selection before refresh;
PR numbers and saved sessions are scoped to that repository.

With `refresh: true`, `pull-requests` explicitly contacts GitHub without model
calls. It lists every page of open PRs and fetches the current state of saved PRs
missing from that list. Only a complete successful refresh replaces the cache;
errors preserve the prior list and all review drafts. This uses GitHub's
[pull request endpoints](https://docs.github.com/en/rest/pulls/pulls) and
[`gh api` pagination](https://cli.github.com/manual/gh_api). Opening the repository
list remains local; `g` in that list refreshes GitHub. In an individual review,
`g` retains its existing local-results behavior.

Rows have `old`, `new`, `kind`, `text`, and `highlight`. Comments carry their
actual primary context and full saved thread. `thread_contexts` exposes choices
for manual retargeting, including threads not matched to any finding.

Each comment view includes `severity` (Critical/High/Medium/Low or null),
`severity_incomplete`, and `finding_assessments`. Each assessment has `id`,
`severity`, `severity_source` (`structured`, `report`, or null), and `blocking`
(boolean or null). Grouped comments use the highest known severity and flag
missing ratings. Human comments without finding IDs have null severity.
Structured synthesis ratings take precedence; legacy fallback recognizes explicit
ID/level headings, Severity labels under finding headings, and ID/Severity tables.
Missing or conflicting legacy ratings remain null. The toolkit also includes
each finding's ID, severity and blocking status in an editable final paragraph
of the generated comment body. The paragraph is part of the ordinary draft
revision. Earlier untouched, unstaged finding drafts can acquire the paragraph
when opened before publication has been prepared.

The `revision` covers saved draft state. Normal legacy reads are virtual imports:
they do not rewrite files, call models, check credentials, or contact GitHub.
Legacy auto-selected CLI proposals become Unstaged; missing structured anchors
become unplaced. Human text is preserved. A new generation gets fresh drafts,
with the preceding generation retained for explicit recovery.

## Review setup and metadata

Reviewer `read` responses additionally expose `analysis` and `automation`.
`analysis.displayed` describes the displayed generation; `analysis.pending` is
the unfinished replacement, or null. Each includes `generation`, `status`,
`attempt_status`, phase-name-to-status `phases`, discussion `complete`/`error`,
and publication status. A first paused analysis need not have a pending pointer;
check its displayed status instead of interpreting an empty comments array as
completed analysis.

`automation` is the latest saved automatic-run record for the session (or the
selected historical generation), or null. Discovery descriptors also expose it.
It includes outcome, reason, timestamps, operation/log identifiers, associated
session/generation, affected comment IDs with reasons, receipt URLs, exit code,
and guidance when finished. Publication records may also include `deferred`, an
array of uncertain draft IDs and reasons left unstaged during automatic selection.
Dead running operations are reported as `interrupted`
without rewriting saved data. Outcomes are `running`, `published`, `noop`,
`needs_attention`, `partial`, `uncertain`, `failed`, and `interrupted`.
When completed manual analysis supersedes the record, the current view adds
`superseded: true` and `superseded_by` (the completed generation). Keep the saved
outcome available as history, but do not offer its trust snapshot or present it
as a current stop. Failures associated with a pending automatic replacement
remain actionable. Historical generation views retain their original outcomes.
The stop record is historical: derive current attention from unsuppressed,
unpublished drafts' blockers, using ordinary blockers for individually staged
comments and bulk blockers for unstaged comments. Do not treat an old stop record
as proof that a resolved finding still needs attention.

`review-log` reads only the log of an operation recorded for that session; callers
cannot supply a filename. These fields and the command are additive to protocol 1.
Reads and log navigation invoke neither models nor GitHub. Mutation authorship is
backend-owned; an `actor` field in a protocol request cannot authorize automatic
behavior. Automatic publication is an explicit CLI invocation, not a persisted
setting or an implicit side effect of `run`.

`settings` accepts `session`, or `cwd` plus optional `pr` and `repository`, and
returns `{settings,session}`. It reads settings from a pending generation first,
otherwise the current generation. With no saved review it uses the optional
`defaults` object over backend defaults. `economical: true` then supplies Haiku +
GPT-6.1 Terra/high with Codex processing; `expensive: true` supplies Fable +
GPT-6 Astra/high with Codex processing. Both flags must be booleans and cannot
both be true. Saved pending/current settings take
precedence over that preset. The preset changes only the reviewer pair, models,
efforts, and processing provider; it is expanded rather than saved as a mode.
Frontends can apply it to provisional settings by sending those as `defaults`
without a session or PR selector. Explicit top-level setting fields
override these values. The operation is local and does not modify saved state.
New reviews use Opus + GPT-6.1 Sol at high effort with Codex/Sol processing.
New owner sessions also initialize Fix and Review to Sol/high unless customized.
Legacy settings retain their recorded models/effort/testing policy; absent fields
mean both reviewers, Claude processing, high effort, and focused testing.

`models` accepts `provider: "claude"` or `"codex"` and returns:

```json
{"provider":"codex","models":[{"value":"gpt-6-luna","label":"GPT-6-Luna","efforts":["low","medium","high","xhigh","max"]}]}
```

This example is illustrative: the installed CLI supplies the actual choices.
Discovery uses Codex app-server `model/list` or Claude initialization metadata,
with a neutral temporary directory, no inference prompt, and a 30-second deadline.
Only model metadata is returned; account information is discarded. Hidden,
disabled, or effort-capability-free entries are excluded. The frontend refreshes
before enabling Run and permits only listed values. Model metadata does not
replace live authentication checks. Discovery failures have `discovery_failed`
or `discovery_timeout` codes. Send TERM to its API process to cancel; the backend
terminates the provider process group and reaps its child. Discovery has its own
process lifecycle and does not occupy the review-operation slot.

## GitHub branch sync

Both toolkits advertise the `branch-sync` feature. Send the selected `repository`
and `pr` with every sync request. The toolkit preference response also includes
`branch_sync` for clients checking support while opening a PR.

| Command | Additional request fields | Result |
| --- | --- | --- |
| `sync-status` | | Current GitHub PR state, mergeability, author, and for open PRs the live head and base tip OIDs and their `behind` count. `retained` identifies a matching saved operation when available. |
| `sync-settings` | | Effective repository reviewer and fixer choices. |
| `sync-configure` | `reviewers`, optional `fixer` | Save two distinct Codex models as `MODEL:EFFORT` values. A null fixer follows the first reviewer. |
| `sync-prepare` | `head`, `base` from status | Prepare locally and return the candidate, push destination, verification summary, follow-up text, checkout and opaque `operation`. |
| `sync-retry` | `operation` | Resume a retryable review in its retained checkout. |
| `sync-publish` | `operation` | Push the prepared commit with a lease and post its reviewed follow-ups. |

Preparation, retry, and publication accept `force: true` after the user confirms
another author's branch. They emit progress while running. A failed operation
can include a log path and retained candidate or retry details in its error.

## Owner toolkit

Protocol 1 advertises additive `toolkits` and `owner` capabilities. Reviewer
commands retain their existing contracts. Owner sessions use separate storage
and revisions, do not have reviewer generations, and are never returned by
reviewer `discover`.

`toolkit` accepts `cwd`, optional `repository`, and optional
`toolkit: "reviewer"|"owner"`. Omit the selection to read the remembered choice
(Reviewer by default); include it to save a repository preference. The shared
`pull-requests` result includes `toolkit`, and its saved session descriptors
belong to that selected toolkit. Owner selection never depends on PR authorship.
Saving a preference without a repository requires exactly one GitHub repository
among the remotes; otherwise `invalid_request` includes `repositories` to choose
from. Frontends resolve the repository before reading or saving its preference.

| Command | Request fields | Result/behavior |
| --- | --- | --- |
| `owner-open` | `cwd`, `pr`, optional `repository`, `defaults` | Create or read a local owner session; no network/model |
| `owner-import` | Reviewer `session`, `generation`, `revision`, distinct ordered `comments`, optional `defaults`, boolean `automatic` | Copy saved comments into the same PR's owner session; return `{owner,items}` |
| `owner-discover` | `cwd`, optional `repository`, `pr` | `{sessions}` for the Git common directory |
| `owner-read` | `session` | Saved owner view; available while a fix runs |
| `owner-reconcile` | `session` | Check local commits and finish matching local findings; return owner view plus `reconciliation` |
| `owner-refresh` | `session`, `revision` | Fetch forge discussions and metadata, check existing replies and reconcile local fix commits. Return the Owner view with `reconciliation` |
| `owner-mutate` | `session`, `revision`, `operation`, operation-specific fields below | Local atomic change; return owner view |
| `owner-fix` | `session`, `revision`, `items` or `batch`, optional controls below | Plan/fix/review or resume; return owner view |
| `owner-diff` | `session`, `batch`, optional `task` or `unit` | `{diff,before,after}` for a retained task, logical commit, or batch |
| `owner-prepare-commit` | `session`, `revision`, optional `batch`, `unit`, `item`, `task` | Stage the selected/next logical fix; return `{owner,ready,worktree,batch,unit,position,total,paths,message}` or `{owner,ready:false,worktree,reason}` |
| `owner-associate` | `session`, `revision`, optional `batch`, `items`, `commits` | Associate verified fixes and generate reachable fixed-in replies |
| `owner-prepare` | `session`, `revision` | Fresh `{owner,token,replies,preview?}` publication preview |
| `owner-publish` | `session`, `revision`, `token` | Send the explicitly confirmed preview; return owner view |
| `owner-recover` | `session`, `revision` | Read back uncertain submissions; return owner view |
| `owner-thread-state` | `session`, `revision`, `item`, boolean `resolved` | Explicit permission-checked resolve/reopen; return owner view |

Owner mutations based on user selections require the last displayed revision. Store returned revisions
and use `owner-read` after an error: a long operation can have saved partial work
before it fails. Opening creates a session idempotently without a revision.
`owner-reconcile` is another exception: it derives changes from the current state
under the execution lock, ignoring a displayed revision. `owner-read` stays a
pure saved-state read. Reconciliation uses read-only Git commands, without
network/model calls, staging, refs, reply creation, or publication. A ready
batch's `commit_match.commit` records the completing commit of a unique exact
group commit or a recorded sequence of verified task checkpoints. Each sequence
commit must have the preceding matched commit as its sole parent, starting at
the original batch baseline. Current `fixed` outcomes for local
findings in their latest batch are automatically handled after matching commits; stale feedback,
incomplete results, integrity failures, missing items, and explicit triage
overrides prevent completion. `local_completion` retains its batch, commit, and
feedback fingerprint. Lost proof reopens only automatically handled feedback;
an exact amendment updates the proof. A matched prefix can finish its own findings
while later units remain pending. This proves a recorded fix was committed,
not that subsequent edits preserve its semantics or that it was pushed.

Verified `already_addressed` and `no_change` outcomes in a batch with no commit
units can also finish local findings. Their `local_completion` records the batch,
feedback fingerprint, HEAD, tree, and verified base. Completion requires the
same HEAD and base, a clean index/worktree, and complete verification without
execution or integrity blockers. Changed inputs or lost verification reopen
automatically handled findings. Explicit restore or re-import still requeues them.

The response-only `reconciliation` has `status: "complete"`, `committed_batches`,
`handled_items`, and `reopened_items`. With an active execution lock it returns
the saved view and `status: "busy"`; an unavailable/changed worktree or a HEAD
change during checking yields `status: "unavailable"` and `reason`, with no
partial changes saved. Repeated unchanged checks preserve the revision.
CLI equivalent: `pr-review owner reconcile --session PATH`.

`owner-diff` with `current: true` additionally requires `revision`, takes the
execution lock, and pins a current tree for inspection against the last saved
batch checkpoint. It does not adopt that tree or change the real index.

`owner-prepare-commit` takes the owner execution lock and Git's index lock. It
uses the explicitly selected batch or the most recent batch. `unit` targets a
logical commit; `item` or `task` finds the unit covering that selection. Without
a selector it prepares the next uncommitted unit. A ready batch must
still match its saved feedback and HEAD must equal the previous recognized unit
commit (or original baseline for the first). Paused, stale, empty, or committed selections
return `ready:false` for manual inspection. Merge/rebase/cherry-pick state also
prevents preparation.
For an unverified batch, `reason` includes its status, completed/total task counts,
and the current verification blocker. A process returning a result successfully
does not imply that the returned batch is `ready`.
Resuming an unchanged task with successful implementation and incomplete review
retries the review, preserving the original before/after scope and providing the
previous verification blocker. Source, Git state, settings, and feedback checks
still apply. Incomplete implementation requires the fixer again.
On resume, an unchanged completed rejection supplies its saved findings to the
next eligible task repair. Manual completion retains the task repair limit. With automatic completion, Owner obtains an alternative plan and checks the resulting candidate.
Existing staged paths must be exact versions from this fix;
unrelated staging and partial/manual variants are retained without alteration.
Preparation installs only the changed paths' saved blobs through a temporary
index, verifies its complete tree equals that unit's reviewed checkpoint, and atomically
replaces the index. Working files stay untouched, including later edits to fix
files. A busy index is never stolen; errors retain the previous index.
The operation records `batch.commit_preparation` with time, HEAD, tree, paths, and unit.
It performs no model/GitHub calls and creates no commit. Clients open the returned
message in a human commit editor. Repeated preparation is safe, and completed
exact-tree commits retain the existing association behavior. CLI equivalent:
`pr-review owner prepare-commit --session PATH [--batch ID] [--unit ID]`.
If HEAD has advanced, a reachable commit with the sole baseline parent and exact
verified tree returns `ready:false, committed:true, commits:[SHA]` and an
"already committed" reason. This detection needs no prior association and does
not create one. Existing explicit associations are acknowledged separately without
claiming that a partial/split commit is an exact match; unmatched HEAD changes
still require inspection. No index changes occur in these cases.

Ready batches carry a deterministic `commit_plan` with `mode`, original `baseline`,
`final_tree`, and ordered `units` (`id`, `before_tree`, `tree`, `items`, `tasks`).
Unbroken, independently reviewed task checkpoints produce logical commits.
Shared outcomes with no extra patch combine their earlier changes. When the task
chain is intact but the verified final tree differs, an additional unit with
`kind: "integration_repair"` records that difference and references all verified
items. Its `tasks` list is empty. Missing or discontinuous checkpoints still fall
back to a combined unit with `reason`; no heuristic path splitting occurs. The full batch must have
passed combined verification before any unit can be prepared. Existing ready
sessions derive their plan on demand, and existing whole-group commits remain
valid without history rewriting.

`commit_progress` has `status` (`unstarted`, `partial`, `complete`, `diverged`, or
`ambiguous`), `complete`, `total`, `completed`, ordered `commits`, and maps `units`
and `items` to exact matched SHAs. Unexpected HEAD changes between units block
staging; ambiguous histories do not create automatic associations. `owner-associate`
uses method `task` for exact unit matches and preserves explicit associations.
Without an integration repair, pushed prefixes may generate replies for their own
items; later uncommitted findings receive no fixed-in claim. When an integration
repair is required, item mappings remain empty until the complete series exists.
Then each item maps to its task commit plus the integration commit. Publication
requires the complete verified series on the remote, including for explicitly
associated replies. Started legacy combined-commit transactions keep their plan.

`owner-fix` accepts optional Boolean `auto_commit`. A new batch defaults to false;
omission on resume preserves the saved choice, and explicit false disables it.
The CLI exposes mutually exclusive `--auto-commit` / `--no-auto-commit` on `fix`
and `resume`. Automatic committing is incompatible with `verify_only`. Older
sessions without the field retain manual completion.

After final combined verification, automatic completion stages and commits each
logical unit, using normal hooks/signing and the saved generated message without
an editor. `PR_REVIEW_COMMIT_TIMEOUT` is a positive integer, default 120 seconds.
Before and after each attempt, branch/HEAD/index and exact parent/tree checks
protect the recorded result; hook/source changes require inspection. No reset,
amend, push, hook bypass, or unsigned retry is performed.

`batch.commit_execution` separates completion from verification: `status` is
`pending`, `running`, `paused`, or `complete`; `attempts` retain each unit's intended
`parent`, `tree`, `message`, artifact directory, timestamps, state and actual SHA
when confirmed. Failures retain the ready verification and save `error`;
unexpected changes additionally set `inspection_required`. Intent is saved before
launching Git. Resuming scans for exact commits before retrying and bypasses
provider execution for a ready batch. An already pushed recognized prefix is
accepted; unrelated remote changes pause recovery. Replanning/adoption after
HEAD advances requires a new batch. `g`/`owner-reconcile` checks local state and restores missing reply drafts for completed automatic batches.
A verified `already_addressed` thread gets a reply too: "Verified that this concern was
already addressed at" the baseline when the batch changed nothing, otherwise "Verified that
this concern is addressed; the verified result is in" the commits recorded for it in
`commit_progress.items`. The latter waits for those commits to be pushed, like a fix reply.

Confirmed automatic commits create exact associations and idempotent generated
replies, then reconcile local findings. `batch.reply_issues` contains item/reason
entries for missing destinations or drafts needing inspection. These can pause
completion after all commits exist; `r` retries drafting without another commit.
A verified unchanged PR head can support an already-addressed thread reply. An imported GitHub finding can support a reply to its published inline thread when its receipt matches the cached root comment.

Automatic replies add `automatic`, `commit_repository`, `awaiting_push`, and
`push_confirmed` fields. Their `status: staged` records publication selection;
`awaiting_push: true` records an initial reachability blocker without unstaging.
Staging is allowed before push only with a valid exact local proof. Preparation
and publication always require fresh remote reachability. Once remote delivery
was confirmed, losing it requires unstaging/inspection. Context or provenance
changes also block and unstage the affected draft. Human edits, explicit
unstaging, published records, explicit associations, and uncertain submissions
are retained; retries do not silently restage or duplicate them.
Explicit manual reassociation of an unpublished reply switches it to the existing
manual publication checks, allowing recovery after a rebase. Changed commit links
still require inspection/restaging; uncertain publication receipts remain intact.

`owner-prepare` retains the selected reply IDs across its refresh/validation:
if any becomes invalid or is awaiting push, the whole preview fails rather than
silently omitting that reply. `owner-publish` retains exact-preview confirmation
and per-destination validation. Automatic completion never invokes publication.

`owner-import` is the exception to owner-session selectors: it takes the source
reviewer's session/generation/revision and validates them under the shared PR and
reviewer draft locks, after acquiring the destination's execution lock. The
destination is derived from the source's Git common directory, repository, and
PR, so clients cannot redirect findings to a different PR. The source must be the
current completed generation. The operation snapshots saved wording, findings,
and code/discussion context, pins the reviewed Git objects, and leaves reviewer
drafts and staging unchanged. No GitHub or model call occurs.

`items` in the result contains the local keys in selection order. Re-importing
the same generation/comment is idempotent for unchanged content; changed content
retains the prior copy in `versions`, replaces the current snapshot, and marks
dependent batches stale. All selected items are queued at the front of the owner
view for explicit fixing. With `automatic: true`, used by the issue coordinator,
the importer first reconciles completion and excludes unchanged completed items
from the returned `items`, preserving their handled state. The default explicit
import always requeues selected findings. Local snapshots are never refreshed implicitly from
reviewer drafts. CLI equivalent:
`pr-review owner import --review-session PATH --comment ID [--comment ID…]`;
optional `--generation` and `--revision` pin the source explicitly.

Owner views contain `session`, `revision`, repository/PR identity, `settings`,
`checked_at`, `viewer`, `feedback`, `batches`, `replies`, `actions`, and `worktree`.
After refresh, `metadata` and `push_target` identify the reported PR head and its
actual repository/branch. `push_target.remotes`, when setup has inspected them,
is a list: zero or several matches require user configuration. Artifact paths in
attempts are for opening logs, not for clients to mutate workflow state.

Owner setup configures the actual PR upstream (`branch.remote`/`branch.merge`).
It does not set `branch.pushRemote`, which makes Magit's `P p` push to the local
branch's name. Use `P u` for the PR upstream. Legacy generated push-remote settings
are removed only when the stored mapping, current remote/merge/push-remote values,
and target identity still agree. Manual mappings remain unchanged.

Feedback has stable `key` values (`thread:…`, `comment:…`, `review:…`, `local:…`), full
`comments`, `fingerprint`, `notification`, `triage`, `unread`, `actionable`, and
`attention`. Thread entries retain resolution/outdated/permission flags and the
original code hunk. Review entries retain submitted `state` and
`change_requested`. An empty verdict can require attention without being
actionable. Local triage does not resolve GitHub threads or clear review verdicts.

Nonempty self-authored GitHub feedback is actionable. `own_only: true` identifies
feedback with no nonempty message from another user. Its default local triage is
`available`, with no unread/attention alert; clients can show it in a separate
section. Existing own-only context entries migrate on refresh. Explicit `restore`
sets `queued: true`, allowing even a read general comment to be placed in Attention
needed without pretending that a new incoming message arrived. `handled` and
`defer` clear that explicit queue flag.

Imported items have `kind: "local_review"`, `source` provenance (reviewer session,
generation, comment, revision, snapshot, and original findings), `review_context`,
and `versions`. They survive GitHub refresh and participate in the same fix,
replan, checkpoint, and association flow as GitHub feedback. Manual composition on the local copy returns `local_only`. Automatic completion and local reconciliation can stage a draft on the original GitHub thread using its publication receipt. The draft records the thread as its source and, for a code fix, the imported key as `verified_source`.

Owner mutation operations:

| Operation | Fields |
| --- | --- |
| `settings` | `settings: {fix: {provider,model,effort}, review: {provider,model,effort}, final_review?: {reviewer_slots: [{id,provider,model,effort}, ...], synthesis: {provider,model,effort}, synthesis_tests: "focused"\|"full", depth?: "low"\|"medium"\|"max"}, verification: "focused"}` |
| `acknowledge`, `defer`, `restore`, `handled` | Distinct `items` array |
| `task-boundary` | `batch`, `task`, exact saved `blocker`, nonempty `body` describing the maintainer's release boundary |
| `reply` | Original feedback `item`, nonempty `body` |
| `edit` | `reply` or `replies`, nonempty `body` |
| `stage`, `unstage`, `acknowledge-reply` | `reply` or distinct `replies` array |

`task-boundary` applies to a paused standalone Owner task with an independent rejection
on the current checkpoint. It stores the reproduced finding with the maintainer's decision
and schedules the task for independent review on resume. Repeating the same pending
decision is idempotent.

Only new owner sessions use `defaults`, whose fields match reviewer setup
defaults. The resolved processing triplet initializes both owner roles (`fix`, and
`review`, which configures focused per-task checks only) and the resolved reviewer
slots, processing choice and `synthesis_tests` initialize `final_review`, the
configuration of the shared review engine (one or two slots, the same provider
allowed). Choices are subsequently independent and validated against fresh CLI
metadata before execution. Metadata selection uses the existing `models` command.

The Owner view includes `model_defaults` keyed by provider for switching providers.
Only `uses_default_codex: true` permits automatic version selection in a settings
draft. It indicates that session creation supplied no explicit Codex model, slots
or processing choice. Saving settings or starting a batch clears the flag.
Treat a missing flag as a pinned selection. Catalog refresh never writes settings.

Standalone Owner fixes accept optional `final_review.depth` with values `low`,
`medium` (default for new batches) and `max`. The session's effective value is
for future fixes. A batch pins `review_depth` at creation. Its effective settings
retain this choice across provider changes. A depth-only edit does not set
`settings_pending`. Batches predating this option keep exploratory review.
Verification-only runs and the issue harness do not use the setting.

The Owner view exposes `review_phase` for fixes. Low and medium start in
`discovery` and switch to `verification` after the first completed assessment.
Max uses `exploration` throughout. The bounded modes save `review_assignment`
with the discovery tree, round, selected items, cases and individual defects
linked to requirement history. Subsequent repair bases identify a recorded
defect, failed case, failed required check or demonstrated repair regression.

The optional batch array `deferred_findings` stores confirmed incidental defects
outside the frozen assignment. Entries include `id`, `batch`, `url`, `tree`,
`title`, `severity`, `description`, `reason`, `evidence` and available `locations`,
`expected`, `observed` and `reproducer`. These local follow-ups are distinct from
speculative observations and maintainer release decisions. They do not schedule
repairs, prompt for a decision or create forge issues.

`final_review` is optional. A saved value or settings file without it stays valid
and single-reviewer: its `review` choice is both the only slot (`reviewer-1`) and the
synthesis. The Owner view adds `effective_settings`, the configuration that will
actually run (the saved value with `final_review` derived when absent), for the session
and for every batch's saved `settings`. It is computed for display and never
persisted. `settings`
mutations keep `final_review` when supplied and never add it.

Optional `recovery` uses the same provider/model/effort object as `review`.
Omitting it inherits the task check choice. The derived choice in `effective_settings.recovery`
carries `inherited: true`, so saving an effective view preserves inheritance. A positive integer `recovery_limit_seconds`
sets a batch elapsed-time limit for investigations and replays, including setup.
These two settings can change between invocations. Each dispatched turn retains
its actual model choice; a saved turn that no model has received uses the current
choice.

The other roles also follow the session when a stopped batch resumes. Before its
next model call, a paused or interrupted batch replaces its saved `settings` with
the current ones and, once model work exists, appends `{id, at, before, after,
checkpoint}` to `settings_transitions`. Completed attempts, task checks,
final-review stages and traces keep their recorded choices. A changed `fix` choice
starts a fresh fixer conversation. Final-review stages whose slot or synthesis
choice changed run again for the current candidate; unchanged stages are reused.
A resume that returns without model work (a pending release question or a saved
recovery stop) leaves the saved settings and applies the change at the next model
call; a settings change neither answers a release question nor resets recovery
budgets. A verified (`ready`) batch keeps its settings: resuming it with changed
choices raises `settings_changed` without mutation unless `adopt`, `replan` or
`skip` reopens it, and `auto_commit` still commits it. A batch with a saved commit
transaction also refuses changed choices. Owner views add `settings_pending: true`
to a batch that a resume would change: not `ready`, superseded or committing, with
effective choices (excluding `recovery` and `recovery_limit_seconds`) that differ
from the session's.

Owner views derive `superseded_by: [BATCH_ID,…]` for unused paused/interrupted
batches whose unchanged feedback is entirely covered by newer verified work.
A planning attempt cancelled at the batch baseline before producing a plan
can also move to History. Its cancellation and execution report stay available.
Executed fixes, saved plans or tasks, changed checkpoints, and integrity or commit
recovery state keep the batch available for inspection.
Resuming a superseded batch returns `superseded_batch` with the replacement IDs.

Owner feedback comments include `display_body`, which omits standalone
publication receipt markers. The original `body` and content fingerprints are
preserved. Marker-only reviews are non-actionable history; an outstanding
change-request verdict still receives attention.

For thread feedback, content fingerprints exclude only unchanged comments that
match a confirmed publication receipt from this owner session (source thread,
comment ID, author, and body). Raw comments remain available. Batch discussion
freshness is recomputed against its saved fingerprints, including recovery from
older false stale flags caused by those replies. Resolved threads with verified,
published commit-linked fixes receive `github_completion` and move to handled;
reopening or changed feedback restores attention unless explicitly overridden.

For a new `owner-fix`, `items` is a nonempty ordered snapshot of feedback keys.
Optional `verify_only: true` performs planning and review without fixing or
repairing. Plans cover every item exactly once, can combine items, and include
per-item expected outcomes and an acyclic dependency graph. Tasks run sequentially
in topological order with selection order breaking ties. Each task and the final
combined patch receive review; a task permits a second automatic repair only after verified progress on a changed tree. The combined patch permits one direct repair before automatic completion requests an alternative plan.
Each saved result has `summary`, `outcomes: [{item,status,evidence}]`, `checks`,
`complete`, and `blocking`. New review-model results use `assessment` instead of
`complete`: `passed` means a completed nonblocking assessment; `changes_requested`
means concrete implementation defects were established; `incomplete` means
verification could not finish or requires human judgement. The backend derives
the saved `complete` field from that assessment for compatibility. A failing test
that demonstrates a defect requests changes; it is not unfinished verification.
Contradictory assessments are rejected. Existing reports without `assessment`
retain their previous interpretation; no classification is guessed from prose.
Outcome statuses are `fixed`, `already_addressed`, `clarify`, and `no_change`;
readiness still requires complete, nonblocking verification.

Plan `items` and `expected.item` use feedback keys; `depends_on` uses task IDs
defined in the same plan. An invalid plan can receive two correction calls per
invocation before pausing. `plan_rejections` retains each rejected plan, error,
and timestamp; provider attempt artifacts are also retained. Corrections receive
the previous plan and validation error and recheck source and discussion freshness.
Resume of an older rejected attempt also supplies its validation error.

Before recording a new batch, a clean owner branch behind the fetched PR head
fast-forwards to that commit and emits progress messages. The saved baseline and
provider context use the updated HEAD; earlier batch artifacts stay unchanged.
Local commits ahead of GitHub are retained. Local changes, Git operations in
progress, or an unfinished batch at the current HEAD block automatic updating;
different commits on both branches still return `diverged`. The update disables
autostash/squashing and refuses to overwrite ignored files.

To resume, provide `batch` instead of `items`. Optional controls are `adopt: true`
for explicitly inspected manual/partial changes, `replan: true` for unfinished
or changed discussion, `skip: [TASK_ID,…]`, and `trusted_snapshot` from an exact
`trust_required` error. That error also carries `paths` and `diff` for inspection.
A plain resume investigates a saved technical stop when the batch reports
`can_investigate_recovery: true`. No subscription flag is needed. The task or
batch `supervision` record contains the phase, controls, receipts and turns.
Read and report operations never dispatch an investigation. Resuming a stopped
supervision episode returns its saved diagnosis. Older clients may still send
`retry_final_recovery: true` for batches advertising `can_retry_final_recovery`.
Completed and skipped tasks are preserved. Changed feedback requires explicit
replanning. The generated Owner execution report includes the observed recovery
decisions and their dependencies. Probe receipts record commands, exit status
and the exact candidate. Reused evidence consumes no additional model tokens.
Resume keeps the original baseline. Changed provider settings apply to unfinished
work as described for `settings_transitions` above.
When editing an effective settings view, keep `recovery.inherited: true` to follow the
task-check model, or remove that marker to save an explicit recovery choice. Changed HEAD requires
reconciliation and a new batch. Commit-only recovery instead recognizes its own
recorded sequence. Unstaging code is a human operation. Integrity
failures persist across retries until explicit adoption; records are retained.
Skips must cover every interrupted task unless changes are adopted. A failed
combined repair (`combined_repair_pending`) requires adoption, because no single
task owns its partial changes. The exception is a completed combined repair whose
only contract defect was proposing new verification cases: a plain resume ignores
the proposals, records their IDs in the attempt's `ignored_case_proposals`, and
continues if the remaining evidence covers every retained case and reports success.
A proposal that reuses a retained ID still requires adoption. A combined repair
call that failed without changing anything, such as one stopped by a provider usage
limit, also needs no adoption: when the worktree, ignored files and Git admin match
the attempt's `before` state, a plain resume marks the attempt `unchanged_on_resume`
and continues. An unanswered supervisor hand-off (phase `gate`) returns to phase
`handoff`, so the sealed proposal goes to the fixer again without another
investigation; the retry counts as a repair. Adoption rechecks started work and preserves queued
tasks' initial fixer stage. A `clarify` outcome requires an answer before further
repairs. In automatic completion mode, the planner can cite an existing requirement
that answers the question. Otherwise the task records the decision needed. A batch
with outstanding work exposes its diagnosis in `recovery_stop` and `error`.
Independent tasks can finish locally while commits await combined verification.

Skipped tasks remain history across replanning and no longer invalidate active
feedback freshness. Missing selected feedback must be explicitly skipped before
the remaining work can be replanned. Completed tasks retained by a replacement
plan do not retain dependencies on removed task IDs. An authentication/preflight
failure on an unchanged ready batch preserves verification and records
`preflight_error`; source, settings, discussion, and trust failures still block it.

Owner checkpoints reject dirty initialized submodules with `dirty_submodule`:
their uncommitted contents cannot be represented by a superproject tree. Files
remain untouched. `ignored` contains at most 20 diagnostic paths and
`ignored_count` records the full count. Provider context omits `task_diff` when it
is identical to `batch_diff`; distinct empty task diffs remain present. Older
checkpoint inventories are bounded when included in provider context.

Association retains missing feedback as historical provenance and reports it in
`reply_issues`, while processing surviving destinations. Publication rechecks
that the PR is open before each send; closure preserves confirmed receipts and
leaves remaining replies unsent.

`owner-fix` emits standard `started`/`progress` events. Use shared `cancel` with
the `operation_id` from `started`. Both adapters share process-group cancellation,
owned operation records, model limits, and retained artifacts. Execution uses
the owner lock; publication/thread mutations then take the shared PR lock before
short state transactions. Conflicts return `busy`. Human confirmation is outside
all locks.

Without explicit commits, `owner-associate` checks ready batches for an exact
whole-group commit or recorded logical sequence. Explicit associations require `batch` and nonempty `commits`
(SHAs or commit revisions); optional `items` limits verified fixed outcomes.
No filename heuristic or fixed-in claim is inferred for other outcomes. This
manual association operation generates drafts after their commits reach the fresh
PR head; automatic completion can stage them earlier as awaiting push.
Each original destination receives its own editable draft:
inline thread reply, or source-linked issue/timeline comment for general feedback.

Publication tokens cover exact reply bodies, destinations, commit associations,
viewer, and PR head. Preparation and sending revalidate context/reachability;
every send records durable intent first. Only confirmed receipts become Published.
`owner-recover` looks up markers through complete paginated read-back and never
blindly resends. A proven unsent remainder becomes Unstaged. Edits or changed
dependencies unstage replies; human wording and prior receipts remain intact.
Publishing never resolves threads. The CLI equivalent is `pr-review owner`; see
the [usage examples](manual.md#pr-owner-workflow).

## Reviewer local mutations

`preview-comment` validates an explicit attachment against the current generation
and revision. It returns `{review,comment}` with one temporary comment marked
`composing: true`. The review's revision remains the saved revision. That comment
ID is only for rendering; it cannot be edited, staged, or published through the
API. Cancelling drops the preview locally. Saving uses `mutate/create` with the
chosen title, body, and placement, which returns a new persistent ID. The Emacs
composer requires nonempty text before saving and keeps the input after errors.

Every mutation includes `session`, `generation`, and the last read `revision`.
Stale requests fail without applying changes. The result returns a fresh
`review`, `changed` IDs, and `skipped` IDs/reasons. Store the returned revision.

Use `command: "mutate"` and one of these `operation` values:

| Operation | Fields |
| --- | --- |
| `stage`, `unstage`, `suppress`, `restore` | `comment` or `comments` array; `bulk` for bulk staging |
| `edit` | `comment`, `body` |
| `placement` | `comment`, `placement` object |
| `automatic` | `comment`; restore the model's recommendation |
| `acknowledge` | `comment`; clear the need to inspect changed discussion |
| `create` | `title`, `body`, optional `placement` |
| `verdict` | `verdict`: COMMENT / REQUEST_CHANGES / APPROVE |
| `recover` | `source_generation`, `source_comment`, optional saved `version` index or `document` name; optional destination `comment` |

Placement is one of:

```json
{"kind":"inline","path":"src/file.py","side":"RIGHT","start_line":12,"line":15}
{"kind":"reply","key":"thread:opaque-thread-key"}
{"kind":"review"}
```

Inline paths use the new path for renames; LEFT lines refer to deleted base
lines and RIGHT lines to head additions/context. A complete range must fit one
publishable hunk. Thread placement resolves the exact saved thread/root ID.
Choosing an overall assessment is explicit. There is no guessed/fallback anchor.

Changing wording or placement saves a text/placement version and unstages the
whole draft. Unchanged wording preserves staging. Published comments cannot be
edited; a new comment is an explicit follow-up. Historical generations are
read-only. Recovery copies text/provenance into an Unstaged current draft and
does not change the original. Legacy combined documents are never auto-split.

Within the current generation, recovering a version into its original comment
restores its saved placement and suggestion state together. A new recovered
comment can retain that generation's source suggestion and finding metadata,
but must be verified again. Recovering into a different existing comment keeps
the destination's identity and evidence: it copies wording, removes any attached
suggestion, and restores the destination's pre-suggestion placement. Document and
cross-generation recovery also copy wording/provenance only. Finding IDs are local
to a generation, so historical IDs and replacements are not transplanted into a
new analysis. The original candidates remain available in historical state.

Mutations use per-generation locks and atomic JSON replacement. A model run's
per-PR lock does not prevent editing its previous completed generation. When a
replacement becomes current, a stale editor retains its buffer text and must
save it explicitly into a current draft.

## Explicit network and model operations

Suggestion verification preserves each executed check's `command`, `result`, and
`passed` fields. New reports also include `failure_kind` (`"setup"`, `"check"`, or
null) and `supersedes` (the zero-based index of an earlier setup failure, or null).
Only a passing rerun may supersede an earlier failed setup attempt; executed
test failures cannot be superseded. Both records remain in the evidence. Legacy
checks without these additive fields remain valid but their failures cannot be
implicitly resolved. An accepted verification must have no unresolved failed
checks, or have no executed checks and a justified `inspection_only_reason`.

- `refresh`: fetch complete GitHub context, record last checked head/time,
  retain manual text/placement, and unstage affected comments if discussion
  dependencies changed. Replies depend on their thread and referenced discussions;
  inline/overall drafts retain conservative review-wide content dependencies.
  Unrelated resolution or review-status metadata does not unstage drafts. No LLM
  calls or automatic rewriting.
- `run`: run/resume with `session` or `cwd` plus `pr` (number or URL), optional
  `repository`, and one or two ordered `reviewers` (`claude` or `codex`, including
  duplicate providers). The version 1 configuration also accepts `reviewer_slots`,
  each with `id` (`reviewer-1` or `reviewer-2` in order), `provider`, `model`, and
  `effort`, plus an independent `processing` object with `provider`, `model`, and
  `effort`. Individual `reviewer_1_*`, `reviewer_2_*`, and `processing_*` fields
  override these choices; legacy provider-wide model and effort fields remain
  supported. If an explicit `processing_provider` differs from a supplied
  `processing` object's provider, the new provider's defaults replace that
  object's model and effort, unless individually overridden. Null values inside
  `defaults` are treated as unset; an explicit null role or version is invalid.
  Missing choices come from the pending/current generation, then defaults or a
  preset. A fresh sole reviewer supplies the processing provider only when no
  processing choice was made. Processing handles synthesis, discussion matching,
  reassessment, and adaptation. Always runs with `--no-publish`.
  An optional `catalogs` object, keyed by provider and containing the `models`
  responses below, validates menu selections before starting work. Testing limits
  are model instructions, not enforced timers. Both independent reviews always
  use focused checks; `synthesis_tests=full` permits a suite only in synthesis
  (or the single-provider structured review). Freeze the complete settings for
  confirmation retries; do not re-read global frontend defaults.
  Each independent review phase records `expected_comparison` and
  `reported_comparison` as ordered pairs of full commit IDs (merge base, PR head).
  An unparseable header gives a null `reported_comparison`. After one automatic
  correction, an invalid comparison or missing assessment returns
  `invalid_review_comparison` before synthesis. Resume the session to retry the
  failed reviewer.
  Without a `session` in the request, completion returns `{sessions: [...]}` with
  the same descriptors as `discover`, scoped to the resolved repository and PR.
  With a `session`, completion returns `{session, generation, new_review_ready}`.
  Store the returned session before reading results; completion does not itself
  replace the displayed generation.
  Both response forms include `status` and `new_review_ready`. If discussion is
  incomplete or reassessment remains unresolved, `status` is `paused`, readiness
  is false, and `pending_generation` identifies the retained unfinished analysis.
  The ordinary `generation` and discovery descriptors still select the current
  review; an unpromoted replacement is never advertised as the current result.
- `cancel`: takes only `operation_id` from a `started` event; verifies process
  identity/start time before signalling the owned operation. The CLI cleans up
  its model process groups and preserves completed checkpoints.
- `adapt`: takes a current draft `comment` and its generation/revision. Uses
  the full attached conversation and finding to propose wording. Returns `body`
  and the original revision, **without saving it**. Accept via a later `edit`
  using that revision. A stale acceptance leaves the suggestion available.

Long operations emit `started` with an operation ID, a `log_path`, and periodic
`progress`. The log retains the progress output even if startup fails before a
review directory exists. Captured model response bodies are not progress output.
An `operation_failed` error includes the CLI's explicit error message when
available, the exit code, operation ID, and saved log path.
Silence from a model does not mean it crashed. Quitting a view is independent
of cancelling a model operation. Pending attempts are durable; a completed
generation is installed only through the backend's atomic current pointer.

Agent configuration requiring trust emits a progress line containing
`confirmation_required: "agent_configuration"`, changed paths, and a
`snapshot` token. After explicit user confirmation, rerun with
`trusted_snapshot` equal to that exact `HEAD:MERGE_BASE` token. A changed source
snapshot requires new confirmation; no faked TTY or automatically piped approval
is used.

## Confirmed publication

1. `prepare` with the current generation/revision resolves old uncertain posts,
   refreshes context, validates Git snapshot/account/placements, and returns
   `ready`, a fresh `review`, counts, verdict, and a `confirmation` token.
2. If not ready, show the reason and affected Unstaged comments. If ready,
   inspect the Staged view and any `preview` projection, display returned
   `warnings` (including retained blockers when approving), and ask for a brief
   final confirmation.
3. `publish` includes the returned review revision and confirmation token.
   Any intervening local mutation invalidates confirmation. Source/discussion
   are revalidated before and between writes.
4. Render the returned review. `complete: false` may indicate partial success;
   confirmed comments are Published and unsent comments remain Staged unless
   fresh discussion requires inspection. `resolve` explicitly reconciles
   ambiguous outcomes before preparing another batch.

GitLab advertises `prepared-publication-preview`. Its optional `prepare.preview`
is `{operations:[{operation_id,kind,destination,body,position,marker_omitted}]}`;
`kind` is `inline` or `review`, and `position` is the frozen native position or
null. Constructed after failed-action reuse, it projects unsent operation payloads
and excludes confirmed writes. `body` omits exactly the appended two newlines
and that operation's exact tracking marker. No other markers or prose are removed.
Counts reflect remaining writes. Clients display this read-only before confirming;
original draft bodies remain unchanged. The revision and confirmation guards
continue to reject stale preparations. GitHub retains its existing confirmation.

Each draft becomes one comment. New inline comments use the GitHub review
`comments` array; replies use the root-comment reply endpoint. There is at most
one explicitly written overall assessment in a review. An explicitly chosen
verdict may be submitted without comments. Replies-only batches have no new
review verdict. Hidden markers accompany exact saved human wording.

For a newly imported generation, the initial verdict is COMMENT. APPROVE and
REQUEST_CHANGES require explicit `verdict` selection; legacy automatic defaults
are interpreted as COMMENT. Existing explicit choices and in-flight publication
receipts are preserved. This is one overall PR assessment;
individual comments do not have separate verdicts.

## Conversations and limited follow-up

Capabilities advertise `conversations`, `review-status`, and `followup`. `read`
adds `coverage: {kind: "full"|"followup", threads: [...]}`, `review_status`, and
`followup_assessments`. Legacy generations default to full coverage. A follow-up
has `recommendation: null`; it makes no overall model recommendation. Each history
entry includes `analysis_kind`.

`review_status` contains `available`, `checked_at`, GitHub's aggregate review
`decision`, the viewer's latest `opinionated` review, and `latest_activity`.
Review objects retain GitHub's `id`, `state`, `submittedAt`, `url`, and `commit.oid`.
Missing optional status support means unavailable, not approved. This metadata is
separate from discussion fingerprints and is not overall merge eligibility.

Thread records add nullable `can_resolve`, `can_unresolve`, and `resolved_by`.
Each `thread_contexts` entry includes `participated` and an `expected` token object.
Keep `is_outdated` and `is_resolved` separate.

`thread-state` takes the ordinary session/generation/revision fields, `thread`
(a saved thread key), `resolved` (boolean), and the displayed context's `expected`
object. This explicit command performs one direct network operation; it is not a
draft mutation or staged publication. It checks the authenticated account, PR
membership/open state, permissions, current head, and thread contents. Changed
context returns a refreshed `review` and a reason without writing. An already
satisfied state is a no-op. Responses contain `changed`, `reason`, `review`, and
optionally `uncertain`; read-back after a lost response reports observed state
without claiming authorship or blindly retrying. The existing `resolve` command
continues to mean publication-receipt recovery.

`followup` takes session/generation/revision and a nonempty `threads` array of
distinct saved thread keys. Optional model settings and `trusted_snapshot` follow
`run` conventions. It refreshes GitHub, pins the latest source, invokes only the
saved processing provider, and creates a limited generation through the existing
attempt/history machinery. Focused verification is always used. Like `run`, it
emits operation progress, supports cancellation, and returns the new generation
without changing the displayed view. Repeating unchanged inputs reuses results.

Each assessment has `thread_key`, `outcome` (ADDRESSED, STILL_PRESENT,
NOT_APPLICABLE, or UNCERTAIN), `evidence`, `limitations`, and `suggested_reply`
(possibly empty). Read views add `head` and `stale`. No draft is created
automatically. Clients can explicitly `create` an attached reply with a fresh
suggestion and then use the existing edit/stage/prepare/publish flow.

Follow-up preserves prior generations and starts with no carried drafts. An
explicit overall verdict is permitted, but `prepare.warnings` discloses limited
coverage. Review-status changes invalidate confirmation without unnecessarily
unstaging drafts. Neither assessment nor thread resolution clears a review verdict.

Intent is durable before each network request. Parent review and individual
inline comment receipts are retained, and lookup matches marker, viewer,
commit/thread, and event. A known parent review whose inline receipts are not
yet available remains unresolved and is never reposted. Confirmed own replies,
their implicit COMMENTED review wrappers, and own inline comments are excluded
from external-discussion freshness comparisons.

The API and terminal call the shared Python application services directly.
Protocol 1 remains the Emacs boundary; internal services do not serialize API
requests or invoke the CLI recursively. Both interfaces always use the same
draft and publication ledger. Legacy action ledgers are read-only import sources.
All model-generated staging, grouping, or wording changes happen before user
staging, never as a side effect of sending an approved batch.

## Usage reporting

The `usage-reporting` capability adds a `usage` object to `read`, `owner-read`,
`issue-read`, issue-run results, automatic-review results, `run`, `adapt`, and
`verify-suggestions`. Errors after accounting begins include `usage` in their
error details. It describes the stable job across resumes, rather than only the
displayed review generation. Session reads do not contact providers.

The version-1 object includes `tracked_since`, `historical_usage_unknown`,
`storage_incomplete`, `calls`, `calls_launch_unknown`, `coverage`, `token_coverage`,
`roles`, `quota`, and an attribution explanation. An untracked or unreadable ledger
returns `coverage: unavailable`, an explanatory `reason`, and empty rows. Existing
jobs are measured forward; historical logs are not imported.

Role rows group `role`, `provider`, configured `model`, and `effort`. They include
actual launched call counts, `calls_reported`, `calls_partial`, `calls_unavailable`,
`duration_seconds`, `usage`, optional reported per-model `model_usage`, and separate
`token_coverage` / `quota_coverage`. Model and effort are the requested effective
configuration; delegated model activity remains attributed to its enclosing role.
`usage` is null when token counters are unavailable, otherwise it contains
`input_tokens` (including cached input), `cached_input_tokens`,
`cache_creation_input_tokens`, `output_tokens`, and `total_tokens`. Reported
`reasoning_output_tokens` is a subset of output and is never added again.
Known partial counters remain visible, with partial coverage. Optional
`token_warnings` on role rows explain suspicious telemetry. A Codex turn reporting
all-zero counters after observed model activity (such as tool execution or model
text) contributes unavailable usage, rather than a trusted zero. Other known
turns still contribute to the role's partial total. Explicit zero counters without
such activity remain valid. These checks apply to newly observed events; existing
ledger entries are not reinterpreted from historical logs.

Provider quota rows retain distinct meter IDs, labels, kind and scope. Where
available they expose `consumed_points`, `remaining_percentage`, Unix UTC `reset`,
`coverage`, and `unattributed_points`. Role `quota` rows contain their own meter
changes and interval coverage. Null consumption means unknown, while numeric zero
means valid readings showed no change. Resets segment observations; accumulated
percentage points can exceed 100 across weeks. Reset or telemetry gaps remain
partial. Role estimates are not forced to equal provider totals, and meters from
different providers or overlapping scopes must never be added together.

Provider quota changes include concurrent account activity and can be affected by
rounding and reporting delays. API credentials and unsupported provider/CLI
combinations may prevent subscription readings without preventing token reporting.
There are no token-to-quota conversions. Reporting failures do not alter workflow
outcomes or existing runtime/quota-limit enforcement.

The text tables label quota deltas as observed changes and display token and quota
coverage separately. `Cache read` shows `cached_input_tokens` already included in
`Reported tokens`; it must not be added to that total. An unchanged quota reading
does not establish zero consumption.

Each call emits a compact `progress` message. Both cumulative tables are emitted
at operation exit, including pauses and recoverable failures. Existing logs retain
these messages; no new Emacs panel or GitHub publication is introduced. The ledger
contains counters and controller metadata, not copies of prompts or responses,
and does not participate in planning, review-cache or publication identities.

## Errors and compatibility

Important codes include `protocol_mismatch`, `stale_revision`, `historical`,
`busy`, `invalid_anchor`, `invalid_target`, `not_ready`, `confirmation_expired`,
`ambiguous_publication`, `incomplete_receipts`, and `cancelled`.

Clients should retain unsaved text on every error, display the backend's message,
and offer refresh/recovery. Never retry a write blindly after an unknown outcome.
Unknown protocol versions fail explicitly. Existing CLI review artifacts remain
readable without migration or paid calls. New model outputs include location
fields (an empty list and null anchor when unknown); legacy outputs may omit them.

Implementation: `lib/pr_review/api.py` frames NDJSON; `application.py` dispatches
shared operations; `reviews.py` and `pipeline.py` own generation; `processes.py`
owns subprocess groups and cancellation. Local draft operations acquire only their
generation lock. Operations needing both locks acquire the PR lock first, then the
draft lock. Promotion waits for an in-progress save before switching the pointer.
CLI explicit external resume is an internal capability and is never accepted from
an API request field; protocol sessions remain restricted to the state directory.

### Local issue inbox

GitHub advertises the `issue-inbox` feature. Both commands use `cwd` and optional
`repository` and scope results to the project and Git common directory.
By default they read local files without taking workflow locks, fetching refs
or contacting GitHub.

- `issue-discover` returns `repository` and `issues`. When no single project can
  be selected, `repository` is null, `issues` is empty, and `repositories` lists
  the choices. Retry with an explicit project.
- `issue-status` takes a positive integer `issue`. It returns one row with
  `repository`, `session_id`, `sequence`, `viewer`, `issue_url`, `pr_url`, `worktree`,
  the last error message and a `usage` summary. Missing or invalid workflows
  return `invalid_session`.

Rows include `issue`, `title`, `group`, human-readable `status` and advisory
`next_action`. Groups are ordered `attention`, `running`, `ready`, `complete`,
then sorted by descending issue number within each group. Unreadable records
have only these fields. Other rows include `pr`, `phase`, last observed `stage`,
`repair_cycles_used`, `max_repair_cycles`, `processing_seconds` and
`processing_coverage` (`complete`, `partial` or `unknown`). Unavailable values
are null. These snapshots grant no permission to run, approve or recover work.

An `issue-run` started event identifies the enclosing operation for planning and
execution, including nested Owner work. The inbox verifies its session binding
and process start identity. A running trace alone cannot establish liveness.

### Issue review evidence

When GitHub advertises `issue-evidence`, pass `"include_evidence": true` to
`issue-status` for one selected issue. This Boolean defaults to false. Discovery
and settings previews never load the review history. Reading evidence uses
local snapshots and does not resume a run, spend a repair cycle or call a provider.

Saved workflows return `reports`, a list of existing local report paths
(`path`) and published issue comment links (`url`) from completed write receipts.
For a linked Owner workflow outside the running group, `review_evidence` includes
`status` and an optional `reason`.

- `current` means the saved review matches the workflow, approved specification,
  Owner batch, candidate and acceptance artifact. It says nothing about new edits
  in the worktree or on GitHub. See `assessment` for the review outcome.
- `incomplete` covers missing records, unfinished verification and unresolved
  adjudication. Confirmed findings can still appear for an unfinished review.
  Older workflows without a recorded batch ID require a single issue batch
  containing the approved issue item.
- `stale` indicates conflicting records. The response omits findings whenever
  the backend cannot establish which review belongs to this issue.

A matched review includes `batch`, specification `revision`, candidate commit
`candidate`, `tree`, `rounds`, `assessment`, `summary`, `max_repair_cycles` and
three lists.

- `findings` gives each concern a stable `id` within the batch, `title`, `status`
  (`new`, `persistent`, `reopened`, `resolved` or `rejected`), a `disputed` flag
  and chronological `events`. An `observation` includes the round's original
  finding fields, tree and cycle. A `disposition` or `adjudication` gives the
  result, reason and evidence. Each event identifies its one-based `round`.
- `cycles` lists each consumed repair with its `id`, `status` and stable
  `blockers` IDs, including repairs still awaiting verification.
- `verification_gaps` lists the `round`, `category`, `command`, `reason` and
  `manual_command` for each recorded blocker. Compare `round` with `rounds`
  to distinguish earlier gaps from the latest ones.

### GitHub issue discovery and planning

Require the GitHub `issue-planning` feature before using these extensions.
Older backends can ignore unknown `issue-run` fields.

- `issue-discover` with `include_open: true` also returns cached `open_issues`,
  `checked_at`, `total` and `after`. The total includes all open issues on
  GitHub. Saved workflows take precedence over cached rows. Set `refresh: true`
  for a fresh first page or pass the returned non-null `after` cursor to
  append a page. Each explicit request fetches up to 50 issues ordered by
  latest update. Stale cursors fail before a remote call.
- `issue-status` with `include_open: true` falls back to cached issue details,
  including `body`, `author`, `updated_at` and `issue_url`. With `lookup: true`,
  a number outside the saved workflows and current pages gets a single
  GitHub lookup. A saved workflow can include `can_plan`, `questions`, and
  `plan` with `revision`, verified `body`, `digest` and a receipt-based `published` flag,
  or `plan_error` if verification failed.
- Discovery serializes remote requests per host. A failed request preserves
  the last successful cache. `rate_limited` includes `retry_at` in Unix
  seconds. Wait for the cooldown and a new user request before retrying.
  Discovery performs no per-issue eligibility checks.
- `issue-settings` takes an `issue` and returns local effective `settings`,
  provider `defaults`, `session_id` and `sequence`. For a new issue, `presets`
  includes the terminal `economical` and `expensive` assignments. Previewing
  choices does not create a workflow or invoke a provider.
- `issue-run` with `plan_only: true` requires an `issue` and
  `expected_session: "new"` for a new workflow. To reassess, pass the saved
  session ID as `expected_session` and its integer `expected_sequence`.
  The coordinator checks the version under lock and rejects stale requests.
  Reopen `issue-status` after a conflict. An eligible run can invoke models
  and publish comments. It stops before processing approvals or implementing
  changes, even when a valid approval already exists.

Both `issue-settings` and `issue-run` accept an optional `issue_options`
object of individual overrides. This opts into terminal settings resolution.
Omitted fields reuse saved choices or defaults. Roles `planning`,
`planning_review`, `planning_synthesis`, `fix` and `processing` each take
`provider`, `model` and `effort`. Null disables planning review or makes
planning synthesis follow the planner. `reviewer_slots` takes one or two such
choices with ordered IDs `reviewer-1` and `reviewer-2`. Other fields are
`synthesis_tests` (`focused` or `full`), positive integer `max_repair_cycles`,
`max_runtime` (for example `30m`), `min_weekly_quota_remaining` and
`max_weekly_quota_use` (percentages greater than zero through 100).
Null removes a runtime or quota limit. Planning choices persist across
the approval wait, including the repair allowance for the first batch.

### Guarded issue actions

GitHub advertises `issue-execution`. A saved `issue-status` row includes
`execution_actions`, `has_owner` and `error_code`. The available actions are
advisory. For an operation bound to this workflow, the row can also include a
local `log_path`. Only a verified running process has an `operation_id` for
`cancel`. The `started` event from `issue-run` identifies that same operation,
including any nested Owner work.

Use the same `cwd`, `repository` and `issue` with `expected_session` set to
the displayed `session_id` and `expected_sequence` to the integer `sequence`.
The coordinator checks the version under lock before making changes.
For `issue-run`, also send `expected_revision` and `expected_digest` from
the displayed `plan`. These requests use the same settings resolution as
`issue-settings`, including optional `issue_options`. They retain live
eligibility, account, worktree and publication checks.

| Available action | Request |
|---|---|
| `approve` | After displaying the published specification and confirming execution, send `issue-run` with `approve` equal to its revision. |
| `resume` | Confirm execution and send `issue-run` without approval or retry flags. |
| `adjudicate` | Send `issue-run` with `retry_review_adjudication: true` to retry the saved conflict once. |
| `inspect` | Send `issue-recover` with the session and sequence to inspect uncertain comments and PR creation. |

Reload `issue-status` after a stale request. Reassessment during a guarded run
can publish a new specification. The run stops before approving or executing
that replacement. Force, approval bypass, adoption and stage regeneration
are unavailable through these guarded actions.

Guarded `issue-recover` inspection returns `outcome: "inspected"`, `session_id`,
`sequence` and `actions` keyed by the submitting write. Each includes its
saved intent and fresh `readback`. Inspection leaves the workflow unchanged.
After confirmation, send the same version with **one** `retry_absent` key
for an absent write or `confirm_accepted` key for an accepted one. The
backend checks the selected action again. Only `retry_absent` can reset an
absent submission without a receipt to pending. Either request records a
confirmed receipt if found. Reload after `outcome: "recovered"` and require
a separate explicit workflow action to continue.

### Issue workflow services

The shared application dispatcher also accepts `issue-eligibility`, `issue-read`,
and `issue-run`, with exactly one positive integer `issue` or `pr`, plus the
normal repository/cwd selection. `issue-eligibility` returns structural checks
without running models or publishing. `issue-read` reads saved coordination
state after collecting current eligibility. `issue-run` has the same explicit
write authorization and options as `fix-issue`; it can publish, push, and change
PR draft status. These services are additive and do not change Owner defaults.

Readiness, including the cached no-op path, requires all automatic Owner replies
to be published and reply drafting/inspection blockers to be resolved. Recovered
`unsent` actions and unstaged automatic replies remain blocking across retries;
the coordinator never silently restages them. Inspect and explicitly stage/publish
the reply in Owner to resume. A published reply resolves its earlier unsent
attempts, which remain in the journal as history.

`issue-recover` uses the same issue/PR and repository selectors. Without
`retry_absent`, it returns saved comment/PR-creation `actions` with fresh
`readback` observations and sends nothing. With `retry_absent` set to one exact
action key, the caller attests after inspection that this uncertain write stored
nothing remotely. A fresh absent read-back permits only a submitting action
without a receipt to become pending, retaining its prior state and decision in
history. A now-accepted write is receipted instead. Ambiguous/changed results and
read failures cannot authorize a resend. Recovery never runs models, pushes, or
publishes; a separate `issue-run` resumes execution.

Specification documents. Each plan revision has one canonical UTF-8 Markdown
document (the specification followed by `Acceptance criteria:` and its bullets). The
issue session records `specifications.<revision>` = `{revision, path, digest, sha256,
bytes, origin}` (`origin`: `planner`, or `saved-plan` when materialized from a plan
saved earlier) next to the unchanged `plan` object, whose `body` is the document and
whose `digest` is the approval digest. The approval comment is
`## Plan revision <n>`, the document, then the approval instructions; the hidden
workflow marker follows. Comments over 65,536 characters fail with
`specification_too_large` before anything is stored or published. The Owner
`issue_plan` item gains `source.specification` (the same fields, pointing at the
byte-exact Owner copy); that locator is excluded from the item `fingerprint`, so a
changed path or origin never marks execution stale, while changed content does. The
harness prompt carries `approved_specification` = `{format: "markdown", file,
revision, sha256, bytes}` and only the provenance of the `issue_plan` item; the issue
acceptance reviewer receives `approved_specification.document` with the identical
text. `specification_missing` and `specification_modified` (no file, unreadable or
non-UTF-8 file, digest or byte mismatch) stop execution before a provider is started,
after a provider turn that changed the file, and before review. The planner's JSON
response additionally requires `inspected` (`path`, `finding`) and `decisions`
(`topic`, `kind` product|technical, `status` resolved|delegated|unresolved, `detail`);
responses that combine a plan with questions or leave a product decision unresolved in
a plan are rejected as `invalid_result`.

`issue-run` delegates the approved scope to a persistent implementation harness.
The linked Owner batch stores source identity, completed commit boundaries and
publication evidence; unfinished tasks do not control execution. A saved review
phase resumes review without repeating implementation. A source or context change
invalidates that candidate. Unfinished pre-harness issue sessions are rejected with
`unsupported_session`; their worktrees and artifacts are retained for manual recovery.

The shared review engine is the sole acceptance gate for a completed local candidate.
It is configured by the Owner `final_review` settings (see `owner-mutate`
`settings`), which the shared reviewer fields of `issue-run` select. Stopped issue
batches accept explicit execution-choice changes without reassessment or another
approval solely because settings changed. Omitted choices retain saved values;
completed evidence retains its original configuration and substantive checks.
Same-provider implementation sessions continue with new model/effort arguments;
provider changes automatically hand saved work and the approved specification to a
fresh session. Workflow and batch `settings_transitions` preserve before/after
choices and application state; `assessment_configuration` attributes the retained
assessment. Cached completion applies future Owner settings and marks their
transitions applied without changing completed batches; later Owner settings edits
are respected. Resource usage and publication receipts are not reset.

Optional `rerun_review` lists `reviewer-1`, `reviewer-2`, or `synthesis` for explicit
regeneration before committing. Rerunning a reviewer also invalidates synthesis,
preserving peers and archiving affected artifacts. Rerun intent is durable and
resumes without allocating a duplicate request. A different explicit stage selection
supersedes the pending intent automatically; already allocated review work remains
durable. Regeneration cannot bypass saved repair/adjudication decisions and is
refused for completed execution, including no-change verification. Changed specification, selected
work or adopted candidate automatically supersedes the pending regeneration and
uses normal verification. A completed assessment is not
regenerated merely by selecting a different model for future planning calls.
Interactive Owner task batches also apply changed settings on resume, but re-run
changed final-review stages and start a fresh fixer conversation when `fix` changes
(see `owner-mutate` `settings`).

After verification the coordinator commits, pushes, and marks the PR
ready; it does not invoke the PR-review pipeline for a PR. Legacy `review_session`
references are retained as history and are not resumed.

Review engine results and artifacts. Each review binds to the exact candidate (the
checkpoint tree on the pinned baseline, represented by a deterministic internal
review commit at `refs/pr-owner/<session>/review-candidates/<commit>`), the
specification or feedback and the configuration. Its artifacts live under the Owner
session at `review-engine/<review commit>/<adapter>/` (`issue-acceptance` or
`owner-final`): `manifest.json` (stage records and fingerprints), `reviews/`
(`reviewer-N.md`, `synthesis.json`, `synthesis.md`, and retained
`synthesis-incomplete-<n>.json` / `synthesis-needs-input-<n>.json`), `context/`,
`prompts/`, `logs/` and `stages/<stage>/` (scratch, events, a disposable checkout and,
after a modified checkout, `checkout-modified.txt` and `.diff`). Earlier direct-stage
attempts are kept under `attempts/`.

`reviews/synthesis.json` is the full result: `assessment` (`passed`,
`changes_requested`, `incomplete`, `needs_input`), `summary`, `checks`, `findings`
(`id`, `title`, `severity`, `validity`, `source`, `evidence`, `blocking`, `body_md`),
`outcomes` (`item`, `status`, `evidence`), `case_results` and `questions`. It is the
only place where non-blocking observations and rejected claims are stored. Only
`blocking: true` findings are projected into `harness_review.findings`,
`harness_feedback` and the Owner `blocking` list; a `passed` result maps to
`harness_review.status: ready` with empty `findings` and `questions` (and an Owner
`assessment: passed`, `complete: true`, `blocking: []`). `changes_requested` returns
only blocking findings to the implementation session. `needs_input` pauses with
`harness_review.questions` (Owner: an `incomplete` review with `clarify` outcomes).
In issue mode an open verification or deployment check can coexist with a product
question. The issue waits for answers and retains the checks and findings in the
review artifact.

New issue batches record `repeat_repair_scope_version: 1`. When every current
blocker was targeted by the immediately preceding repair, another repair needs
support for each one. The controller follows stable finding IDs and explicit
related-example links. Synthesis supplies `repeat_repair_basis` rows with a local
`blocker` ID and two quotations from the approved specification. `clause`
identifies the promised outcome and `input_clause` identifies the supported input
or operating condition. One passage can establish both. A validated
`regression_basis` entry for the same blocker also satisfies the check. The
controller checks the quotations against the approved text. Independent review
judges whether they apply to the observed failure.

If support is missing, the issue waits for answers with the observed case for
each unresolved finding. The raw verdict and all evidence stay in the round.
This happens before allocating another repair, even with unused cycles. Batches
created before this version retain their saved allocation policy.

`incomplete` writes no proof: `issue-run` stops with `review_incomplete`, keeping
`harness_phase: review`, and an Owner batch pauses with `assessment: incomplete`.
Incomplete and unanswered results are retained but never reusable as completed
evidence, so resume reruns synthesis on the unchanged candidate while valid reviewer
reports are reused.

New issue implementation attempts record `test_evidence_version: 1` before provider
execution. Their completion schema adds required `test_evidence` (an empty array is
valid) alongside the existing `checks` summary. Each declaration contains `command`
(the exact provider-reported string, including wrappers), `cwd`, `log_paths`
(relative to that attempt's scratch directory), `tested_tree` (an implementer
claim), `summary`, and nullable `tool_id` / `event_id`. IDs disambiguate commands;
otherwise matching requires one unique command. Codex may match an exact script
inside a canonical, literally quoted `/bin/bash -c` or `-lc` (or `/bin/sh -c`)
launcher. The recorded wrapped command is retained; extra arguments, altered
scripts and ambiguous matches remain gaps. Shell syntax is never split into
invented subcommand outcomes. Legacy attempts keep their original schema and are
not retrospectively ingested.

After a validated provider completion and source/protected-state checks, the
controller saves the result/declarations, freezes `attempts/<id>/test-evidence/`
and records `test_evidence_bundle` with its manifest hash. The versioned manifest
separates controller observations, implementer declarations, provider command
records, copied logs and gaps. Artifacts use relative paths, SHA-256 hashes and byte
lengths. Codex command items and Claude Bash tool/results keep provider/event/tool
identity, exact command, reported cwd when present, completion, nullable numeric
exit code and selected output. Claude's non-error tool result does not imply zero.
Missing stream data, ambiguous matches, unavailable logs and truncation are explicit.
Only declared commands/logs are selected; the complete conversation, reasoning and
unrelated tool output are excluded. Log reads reject traversal, symlinks (including
ancestors) and special files. Ingestion is bounded: 64 declarations, 16 log paths
per declaration, 1 MiB total declaration metadata, a 32 MiB provider stream,
2 MiB per event, 128 KiB selected command
output, 4 MiB per log and 16 MiB total copied logs. Oversized streams/logs become
gaps; output truncation stays visible. These are sensitive, untrusted artifacts;
there is no guarantee of universal secret redaction.

Issue synthesis receives a compact `implementation_test_evidence` index with
artifact locations, not large log contents. Under focused policy, sufficiently
supported implementation execution records may satisfy required aggregate checks
without re-executing them. Synthesis assesses command outcomes, logs, provenance
and later edits and attributes reuse to implementation execution. Matching turn
checkpoints do not attest command-time source bytes. Earlier versioned attempts in
the current batch keep their original candidate identity; old tests are never
relabeled as execution against later code. Failed, unknown, stale, ambiguous or
truncated evidence cannot establish a passing check, and passing tests do not
rebut a concrete uncovered defect. These provider records alone introduce no
automatic pass, requirement skip or expansion of model verification policy. Interactive Owner and standalone PR review
retain their existing inputs and behavior.

For versioned issue execution, evidence/policy blockers with no repairable findings
can trigger controller verification of supported argv-only commands explicitly
quoted in the approved specification. `controller_verification` in synthesis
context contains `epoch`, `records`, and `current_commands`. Each record identifies the candidate tree
and bridge commit, exact argv and environment overrides, disposable checkout,
status, numeric exit code (or null), elapsed time, `source_check`, and hashed
stdout/stderr artifacts. `source_check: verified` means the controller selected
and checked that candidate at launch and found no tracked changes afterward; it
is not an immutable-filesystem or hostile-process attestation. A successful
matching record supplies the source provenance absent from provider telemetry.

`current_commands` maps each exact command to its passing receipt's `manifest`,
`sha256`, `exit_code`, and `output_tail` for stdout and stderr (up to 768
source bytes each). Lookup matches the tree, baseline, approved specification
revision and SHA-256, environment profile identity and synthesis epoch. The
controller verifies the complete logs before exposing either tail. If review
still reports missing evidence, `review_incomplete` includes the matching
command digests in `matching_receipts`. When every remaining blocker has a
matching receipt, `next_action` is `inspect_verification_receipts`.
The execution trace records a `verification_receipt_matched` decision when a
review still names a check with a passing receipt after collection.

The batch retains `verification_runs` and immutable result references. Durable
intent precedes command execution; an interrupted intent recovers as unknown
without replay. Commands, elapsed time and output are bounded as described in the
[manual](manual.md#autonomous-issue-execution-and-resource-controls). A new explicit
synthesis rerun creates a new epoch, permitting another bounded attempt; plain
resume does not. Failed current-epoch verification cannot validate a passed
assessment. Log/receipt hashes are checked before synthesis and reuse, and
acceptance proofs bind controller references as well as provider evidence. Only
synthesis inputs change; independent reviewer identities remain unchanged.

A durable seal makes interrupted capture idempotent, including a frozen bundle
not yet referenced in state. A saved completed implementation can finish capture
on resume without another provider call. Bundle/source integrity is checked before
synthesis, after execution and before cached acceptance reuse. Evidence changes
invalidate synthesis only; independent reviewer reports, approved plans and
implementation checkpoints are preserved. Altered/missing artifacts fail with
`test_evidence_integrity`, rather than being rehashed or silently omitted. New
issue acceptance proofs also bind the bundle references and tree; later evidence
tampering invalidates the existing commit/publication guard. Evidence provides
provenance, not independent execution attestation. Controller-run verification,
external/CI imports and legacy-session repair remain outside this feature.

Issue `verification_blockers` add `category`: `environment` for an observed
execution prerequisite failure (`next_action: verify_environment`), `evidence` for
missing/stale/unsupported records (`verify_evidence`), or `policy` when a required
check cannot run under the selected policy without sufficient reusable evidence
(`review_policy`). Mixed categories and historical uncategorized blockers use
`resolve_verification_blockers`. Each blocker retains `command`, concrete `reason`
and `manual_command`; invalid categories and passed results carrying unresolved
blockers are rejected. The enclosing stop remains `review_incomplete` /
`needs_attention`. No host failure is inferred from missing evidence alone.

`batch.attempts` gains `kind: review_engine` records (`role`: `acceptance` or
`final_review`, `status`, `path`, `candidate`, `choice`, `result`, `assessment`). New
batches record `review_engine: 1`; an unfinished batch with attempts and no marker is
rejected with `unsupported_session`, and a `ready` one can still commit and publish.
Engine stop codes: `review_incomplete`, `independence_failed` (the independent reviewer workspace could not be
prepared; the stage never falls back to the live worktree) and `review_checkout_modified` (a stage changed its
disposable checkout; its result is discarded, `integrity_failure` is not set and no
`adopt` is needed). A live-tree or Git-admin change during a review records
`integrity_failure` and requires `adopt`.

The former issue `replan` control is obsolete and rejected before I/O. Resume with
an ordinary `issue-run`; `adopt` still explicitly accepts inspected workspace
changes. Interactive `owner-fix` retains its separate explicit replanning and task
controls. Harness batches reject those task controls instead of entering the
interactive task engine.

Issue product questions use `next_action: await_answers`. Commit failures report
`stage: commit`, `summary` and `blocking`, with `inspect_owner`; uncertain writes
still use `recover`. These diagnostic fields never bypass source verification or
authorize publication. Older task diagnostics remain in saved history.

The following verification-case contract applies to interactive Owner tasks,
not to issue-harness execution.

New Owner tasks carry up to eight `verification_cases`, each with a stable `id`,
`scenario`, `expected`, supporting `basis`, and `intent` (`preserve` or `change`).
A fixer may propose up to eight cases per call. Repairs accumulate cases and preserve every existing expectation. Reports carry
`case_results` covering each required ID exactly once: `tested`, `source_traced`,
`failed`, or `unavailable`, with concrete `evidence`. These are provider claims;
the coordinator never executes commands from reports. Independent review checks
their basis and omissions as well as their coverage.

The backend binds validated evidence to `case_contract` (case-definition digest)
and `case_tree` (actual source checkpoint). Changed cases or checkpoints cannot
reuse that verification for commits, completion, or publication. Final review uses
`task-id/case-id` IDs across completed tasks and checks the final combined tree.
Integration repairs preserve these contracts: their output schema allows no
proposed cases and exactly one result for each retained ID. Legacy reports without cases remain
readable; an active legacy task may acquire cases without changing its repair
allowance. `case_contract_version: 1` identifies tasks with established case evidence.

### Finding elaboration

`elaborate` accepts `session`, `generation`, `revision`, `comment`, and optional
`body` containing captured unsaved wording. An optional nonempty `question`
focuses the first response and is retained for follow-up questions.
It returns Markdown in `body`, the
source generation/comment/revision, `captured_wording`, `snapshot`, and `usage`.
It supports saved historical generations, checks the supplied draft revision,
and never modifies draft or publication state. The explicit processing-model call
uses existing operation progress and cancellation. Capability: `finding-elaboration`.

The initial response includes a `conversation` ID and `turn` of zero. To continue,
send `elaborate` with the same `session`, `generation`, and `comment`, the
`conversation` ID, the last returned `turn`, and a `question`. Each answer
uses the original evidence, wording, explanation, and prior turns. The response
includes the answer in `body` and the updated `turn`. Repeating the last
completed request returns its recorded answer.

### Reviewed planning roles and regeneration

`issue-run` accepts nullable `planning_review` and `planning_synthesis` model
choices using the same provider/model/effort objects as `planning`. New workflows
default to reviewed planning; old saved configurations retain single assessment.
A null review choice disables critique/synthesis; a null synthesis choice follows
planning. Named CLI settings express these fields as configuration names or null.

`rerun_planning` is a list of `draft`, `review`, and/or `synthesis`; it is separate
from `rerun_review` and is accepted only before implementation batches exist.
Regeneration intent and per-stage outputs persist across interruptions. Final
assessments include `review_dispositions`, `planning_artifacts`, and
`planning_choices` recording actual stage provenance. `issue-read` exposes the
workflow's saved `budget_scope`, assessment context, and regeneration intent.
New workflows use `planning-and-execution`; missing scope means legacy
execution-only limits. Changed model choices preserve valid completed evidence.

### Issue interaction signals

Normal `issue-run` processing acknowledges recognized initiator approval comments
with an `eyes` reaction and journals explanations for rejected approvals. This
adds no request fields or exit codes. `issue-read` and publication recovery do not
initiate acknowledgments. Saved `command_signals` records reaction receipts,
retryable failures, and accepted command versions separately from publication
`actions`; these records do not contribute to requirements identity.
New attention-bearing comments deterministically mention the saved initiator.
Legacy publication intents retain their original formatting and receipts.

### Owner settings compare-and-save

The `owner-mutate` settings operation accepts optional `expected_settings`, using
the same complete settings object as `settings`. Under the existing execution
lock, a mismatch with current settings raises `settings_changed` without mutation.
The existing revision check also applies. Callers omitting the precondition keep
existing behavior. The Emacs settings screen supplies its opening snapshot;
failed saves preserve its local draft. Saving does not change a batch's saved
settings; a stopped batch applies them when it resumes.

### GitLab.com pilot

`run` accepts `forge: "gitlab"` with `pr` containing an MR IID or canonical
GitLab.com MR URL and the existing repository/cwd fields. Canonical and legacy
MR paths accept query strings, fragments and diff/commit tab suffixes. The
compatibility name `pr` is unchanged. Resume uses the saved `forge_project`. Local review results,
checkout lookup and artifacts retain the existing protocol format. This adapter
supports review, COMMENT finding publication and explicit execution-report
publication, plus Owner feedback, conversation writes and same-project fixing.
Reviewer conversation mutation and GitLab issue workflows remain unavailable.
GitLab approval state is not converted into review verdicts.

GitLab also advertises local `discover`, finding `elaborate`, and read-only
conversations, alongside `preview-comment`, `mutate`, `refresh`, `prepare`, `publish`,
`resolve`, `automatic-review` and `review-log`. Its verdict catalog contains only
COMMENT and placements support overall assessments and inline text lines/ranges.
`prepare` freezes platform-normalized bodies and native positions; `publish`
retains the existing confirmation/revision contract. The CLI preview displays
the `publication_body` projection. Unsupported replies, verdicts and suggestions
fail before writing. `resolve` recovers publication receipts; it does not resolve
GitLab conversations. Reviewer thread-state operations remain unsupported.

GitLab logical reviews contain independently journaled note/discussion operations.
Receipts retain native IDs and expose canonical `html_url` links. Recovery locates
identity candidates before body/position validation and never treats unknown
delivery plus an empty offset-paginated collection as permission to resend.
Confirmed own notes are excluded from discussion freshness checks; unrelated
replies remain visible. Existing GitHub operation interpretation is unchanged.

Reviewer publication now delegates rendering, payload preparation and receipt
interpretation to the forge adapter. Protocol 1 `prepare`, `publish`, `resolve`,
confirmation tokens, receipt URLs and exit semantics are unchanged. Unsupported
publication placements/verdicts fail before a write; no downgrade is performed.
The private draft journal adds versioned per-operation records to new logical
actions, retaining partial receipts and treating older actions as single operations.
Owner remote operations also use the forge interface, retaining legacy receipts.


Owner reply preparation also freezes forge-owned operations before confirmation.
Unchanged previews and explicit retries reuse the operation identity and receipt
marker. Saved previews without operations require fresh confirmation; existing
reply drafts and sent-action journals remain recoverable. Recovery looks up the
original operation without sending it again. Duplicate matches, malformed lookup
results, and missing previously confirmed receipts block retry. A late receipt for
older wording is retained as history and does not certify the edited draft. Already-published replies retain their current receipt and
status when a different earlier receipt appears; that receipt is retained as
history with an inspection notice. Account validation precedes recovery, and
receipts are recorded before refreshing discussion fingerprints.
Normalized receipt evidence accompanies the retained raw `receipt` field. Retried
operations retain an attempt count and remain eligible for duplicate lookup after
success. Owner recovery shares one comment listing per resource across its scan.

Owner and reviewer thread actions share single-attempt mutation handling. A durable
`thread_intent` is written before sending; fresh discussion read-back establishes
success, including after a lost mutation response. Cancellation or failed read-back
retains the intent. Refresh can reconcile it without another write. An explicit
request for the already-observed state retires opposite pending intent without a
write; ordinary refresh does not discard it. Pending intent
prevents Owner automatic completion for that thread; confirmed resolution and
reopening continue to use the existing `github_completion` rules. GitHub GraphQL
encoding, reply endpoints, markers and commit URLs belong to the adapter. GitLab
Owner uses the same shared intent/read-back contract; execution-report notes keep
a separate journal.

Issue eligibility reads now use the forge issue adapter. Shared policy consumes
normalized assignment, change-state and branch facts; Git snapshot verification
remains shared. Explicit closing links are required, and incomplete relationships,
permissions or assignments cannot establish eligibility, even with `force`.
The existing issue/PR/comment representations and snapshot hashes are retained for
workflow compatibility. Conflicting normalized and compatibility snapshots are
rejected as incomplete. Prefetched facts require no network or Git operations.
GitLab issue workflows remain unsupported.

Issue publication uses forge-owned, versioned prepared operations stored inside
existing action records. GitHub retains existing markers, raw receipts, action
keys and exact approved wording; legacy records remain readable and recoverable.
The shared controller retains journal state, account/eligibility guards and
explicit retry decisions. Failed receipt lookup after submission leaves the
intent uncertain; it cannot be treated as a rejected send. Draft transitions are
confirmed by fresh state reads, including after a lost response. An already
satisfied transition completes its saved journal entry without another mutation.
Core write capabilities are checked before a mutating workflow; acknowledgments
remain optional and nonblocking. Assignment policy and GitLab support are unchanged.

### Issue execution reports

New issue batches record `issue_recovery_version: 3`. Acceptance synthesis can
link a new blocker to a previous finding in `related_examples` using an exact
approved-plan quotation. When the verified repair still leaves the requirement
open, the issue result field `limit_diagnoses` reports each terminal diagnosis by
review round, status, blockers and outcome. Its `allocated_to` field identifies
the repair cycle that consumed it after an allowance increase. A diagnosis
alone consumes recovery time and leaves `repair_cycles_used` unchanged.

When a retained check recurs under the same verification contract, the existing
supervisor can receive `prior_probe_diagnoses`. Each entry identifies the
earlier cycle and tree, the quoted requirement and finding IDs, the supervisor's
hypothesis, and the original and alternative checks with their recorded results
and receipt paths and hashes. The turn's `probe-evidence.json` records the
entries supplied at dispatch. These observations are advisory. Both the
original check and independent acceptance review retain their usual effect.

`issue-run` accepts optional Boolean `session_report`; omission retains the
session preference. Result fields `report_path`, `report_data_path`,
`report_publication` and `report_warning` are additive. Report publication status
is separate from the task outcome and exit code. The terminal-only
`fix-issue --report-session PATH [--json]` command generates a local report
without forge discovery, authentication or model execution.

New issue sessions carry `execution_trace_version: 2` and always record locally.
`session_report` controls generation/publication only. Offline reports require a
matching version-2 trace; old sessions remain executable but are not migrated.
Normalized report JSON is version 2 and exposes stable stage IDs, explicit
transitions, semantic outcomes and exact usage references; it does not infer
workflow links from timestamps. Trace failures do not change task outcomes.

### Execution report timing

Issue, Owner and Reviewer reports include two fields in normalized JSON and
report metadata. `processing_seconds` sums measured active elapsed time across
invocations. Parallel stages count once and waiting between invocations is
excluded. `processing_coverage` describes the invocation measurements separately
from overall trace and token coverage.

| `processing_coverage` | `processing_seconds` |
| --- | --- |
| `complete` | All invocation durations, including measured zero |
| `partial` | Sum of known durations only |
| `unknown` | `null` because no invocation duration is known |

Activity durations are cumulative and may overlap. Older saved reports can
contain a sum of activity durations under `processing_seconds`. Session views
treat that timing as unknown until the report is regenerated from its trace.

### Owner execution reports

`owner-report` and `owner-publish-report` accept an Owner `session`, its current
`revision`, and an optional `batch` (defaults to the latest). Both require the
Owner execution lock; neither runs models. Reports apply to newly created
standalone batches, not issue-harness batches or historical untraced batches.

`owner-report` returns `batch`, `report_path`, `report_data_path`,
`report_coverage`, and `report_publication`.
`owner-publish-report` returns these fields with publication status and a
`report_url` for the confirmed snapshot.
Publication is explicit, uses a frozen snapshot and retained receipts, and recovers
uncertain writes before sending any further snapshot. Report receipts are separate
from feedback reply receipts. Batch views expose saved `execution_report` metadata
and any `report_warning`. Owner and Reviewer report metadata includes
`report_kind` and [execution report timing](#execution-report-timing).

### Plain review execution reports

`review-report` and `review-publish-report` accept `session` and optional
`generation` (current generation by default). Publication accepts the displayed
`revision` and rejects stale revisions. Both acquire the PR execution lock.
Responses include `generation`, `report_path`, `report_data_path` and
`report_coverage`; publication additionally returns `report_publication` and
`report_url`. Snapshot receipts are separate from finding publication state.
GitLab.com also supports explicit publication as an MR timeline note. The additive
`report-publication` capability is separate from finding publication. No report
command runs models. GitLab receipts bind numeric project/MR/actor identities,
marker and frozen body; body verification is separate from marker lookup, so an
edited match cannot become a resend. Empty or incomplete lookup after uncertain
delivery remains uncertain. Existing GitHub report journals remain compatible.

New generations carry a persistent execution-report identity. Replacement and
snapshot transitions create new identities, while resumes retain the existing
identity. Report storage is excluded from generation copying. Reviewer views
expose `execution_report` and `report_warning` metadata.

### GitLab Owner capability and delivery contract

`capabilities` accepts optional `toolkit: "owner"`; omission retains Reviewer
capabilities. GitLab Reviewer advertises `toolkits` and `owner-handoff`, while
`owner`, `replies` and `thread-state` are confined to Owner capability views.
Reviewer views expose cached `owner_fixing: {available, reason}` for
`owner-import` handoff.
Owner views expose `forge_project`, `capabilities` and `fixing: {available, reason}`.
Opening/read/discovery and toolkit selection do not authenticate or run models.

Owner entry accepts MR numbers and canonical/legacy GitLab.com URLs, including
query/fragment and diff/commit tab variants. The `pr` compatibility name and all
existing Owner commands, revision checks and confirmation tokens are retained.
Fork MRs support feedback, replies and thread actions; fixing, verification,
commit preparation/association and Reviewer import require an open same-project
MR with a known source branch. GitLab issue-to-Owner import remains unsupported.

Owner enriches discussion data with fully paginated GraphQL permissions without
changing Reviewer normalization or hashes. REST and GraphQL identities are kept
separate; inconsistent paired reads are retried once and then fail without
replacing cached state. System notes are context only. Stable root-note identity
preserves feedback keys and reply targets through standalone-comment conversion.
GitLab Owner fingerprints exclude volatile timestamps, permissions, thread-state
metadata, system notes and unchanged confirmed Owner replies; body edits and new
external replies remain relevant.

`owner-prepare.preview.operations` projects frozen remaining replies with
`operation_id`, `kind: "reply"`, `destination`, `body`, `marker_omitted: true` and
`creates_thread`. Destination includes the MR identity, `discussion_id` and
`root_id`. Only the exact appended tracking suffix is omitted. Bodies include
slash-command protection. Original reply `body` remains unchanged.

GitLab Owner actions persist `delivery: "not_sent" | "unknown" | "confirmed"`.
Pre-submit failures and definitive native rejection record `not_sent`; unchanged
retries reuse the frozen identity and marker. Unknown delivery remains ambiguous
when complete lookup finds nothing, and blocks reply publication session-wide.
Identity candidates are validated for exact body, actor and native parent before
acceptance. Edited/conflicting/duplicate or missing confirmed receipts never
permit resend. Recovery sends no writes. Existing GitHub recovery is unchanged.

New GitLab completion proofs use `remote_completion`. Refresh, reconciliation and
Emacs retain legacy `github_completion` compatibility without rewriting existing
GitHub sessions. GitLab commit links use `/-/commit/SHA`.

### Repository environment profiles

The `environment-profiles` capability enables `environment-show`,
`environment-generate`, `environment-save` and `environment-apply` on either
forge. Supply a saved `session` (and `batch` for Owner Apply), or `cwd` with an
optional repository/forge for repository operations. Show returns `profile`
and editable `profile_text`. Save accepts a `profile` object or its JSON text.
Generate uses Codex and returns the saved profile with source commit, model
choice and local generation log directory.

In a version 1 profile, a project may supply `uv_sync` in place of `setup`,
`prefix`, and `environment`. Its optional `groups` is an array of group
names or `"all"`, and `extras` is an array of extra names. An empty object
uses uv's defaults. Setup uses the project's own manifest and lockfile in
the reviewed checkout. Explicit `readiness` checks still run after setup.

Use `uv_sync.extras_if_declared` to follow features across revisions. For example,
`"extras_if_declared": {"images": [["image-tool", "prepare"]]}` installs the
`images` extra only when the reviewed project's `[project.optional-dependencies]`
declares it. Its readiness commands run after unconditional readiness, in sorted
extra-name order. Use an empty array for installation alone. Ordinary `extras`
remain required. Setup and readiness failures still fail the project. Controllers
using Python 3.9 or 3.10 need the `tomli` package for conditional extras.

Apply with `preview: true` returns `changed`, `stages` and `profile_hash`.
Submit `expected_hash` with the subsequent Apply to detect a changed recipe.
Owner also checks a supplied state revision. Applying does not start a review.
