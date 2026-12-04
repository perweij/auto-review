# To do

Deferred follow-ups that are smaller than [roadmap](roadmap.md) items.

## Keep finished final-review stages across Owner model changes

A stopped interactive Owner batch now resumes with changed provider, model or effort
settings (`owner_fixes.apply_settings`). For safety, a final-review reviewer or
synthesis stage whose choice changed runs again for the current candidate, even if
it already finished. `fix-issue` instead keeps finished stages as evidence under
their original choices; port that behavior to save time and tokens:

- Reuse `issue_settings.retain_review_choices` with `run.previous_configuration`.
  Today `CandidateReview` only preserves the previous configuration and calls
  `prepare_choices` for the `issue-acceptance` adapter (`review_workspace.py`,
  `_manifest` and `prepare_choices`). Enable it for `owner-final` when the batch has
  `settings_transitions`, but not merely `review_reruns`: Owner already sets
  `review_reruns['synthesis']` for verification retries, where the old synthesis must
  be archived and regenerated.
- Keep model choices out of the `OwnerAdapter.generation` digest
  (`acceptance.py`), or freeze it per retained round. Otherwise a retained same-tree
  round looks like a changed contract and the next synthesis must answer it.
- Record retained stages with their original choices; never relabel them. Adjust
  the progress message in `apply_settings`, which currently says changed stages run
  again.
- Tests: a completed reviewer slot and synthesis are kept after a model change and
  keep their attribution; missing or failed stages use the new choice; an explicit
  rerun still regenerates.

## Continue same-provider fixer conversations after a model or effort change

`fixer_sessions.binding` hashes the full `fix` choice, so any change starts a fresh
fixer conversation for later task repairs. `fix-issue` continues the same provider's
session with the new model and effort (`issue_settings.select_conversation`), which
saves time and tokens:

- Bind saved fixer sessions on the provider (plus executable, task, checkpoint and
  other existing identity inputs) instead of the full choice, and pass the new
  model and effort when resuming.
- Start a fresh conversation when the provider changes, and never resume an older
  conversation after switching back to a previous provider.
- Changing the binding makes fixer sessions saved by earlier versions start fresh
  once; note this in the change.
- Tests: same-provider model/effort change resumes the saved session with new
  arguments; provider change starts fresh; the attempt records the actual choice.
