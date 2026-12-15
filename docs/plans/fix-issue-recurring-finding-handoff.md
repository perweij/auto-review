# Check a recurring repair against a fresh case before handoff

## Architecture review and recommended decision

The [convergence evaluation](../evaluations/issue-repair-convergence.md)
records the historical reconstruction, the matched experiments and the
completed trial for identifying stale probes. Reviewers proposed retiring
valid checks in both a synthetic case and an archived Athena case. Keep
diagnoses advisory and preserve the original receipts and assertions.

Defer the additional supervisor call described below. An Opus review at high
effort assessed the design against the goal of reducing overall repair work.
The 15-cycle incident used recovery v1. It establishes a baseline for the
problem but supplies no measurement of v3's effectiveness. The proposed gate
could also spend the shared correction allowance or stop a sound candidate
on the strength of a plausible but invalid probe.

Evaluate a different division of work if v3 still chases adjacent examples.
On recurrence, use the existing independent review and synthesis to describe
the rule that failed, group confirmed examples under that requirement, and
identify useful boundaries. The fixer explains how its change implements the
rule. The controller replays a bounded set of grounded cases and keeps the
reason and evidence when a fixture is superseded. Suspected variants remain
advisory. Fresh independent review still looks for defects beyond the case set.
If the same requirement survives two materially different, verified repairs,
trial an early diagnosis of why it remains open. Count premature escalations
and subsequent operator work when evaluating that threshold.

First reconstruct the saved incident by requirement, repair, environment
blocker, stale probe, calls and elapsed time. Mark unobserved cost as unknown.
Then compare v3 alone with the grouped-requirement approach on matched
disposable cases under equal budgets, keeping later counterexamples hidden
from the agents. Include a sound candidate with a misleading fixture and a
case missing deployment evidence. Record accepted and independently confirmed
outcomes separately from accurate external stops and unresolved defects.
Compare total calls, tokens, elapsed time, operator interventions, escaped
defects and overturned stops. An earlier stop alone does not demonstrate a
more efficient repair. Trial the extra post-fix probe in advisory mode only
if failures specific to the actual implementation still escape these approaches.

## Original proposal under review

The existing issue supervisor can demonstrate a patch before implementation.
The controller then replays the saved checks on the tree the fixer submits.
Both steps can pass when the implementation and the examples share the same
mistaken assumption. Give the supervisor one opportunity to challenge the
actual implementation before independent acceptance review.

## 1. Select the handoff

Start with new issue batches that use the supervised repair contract. Run this
step when a repair targeted an evidenced recurring blocker, the fixer submitted
a changed tree for that cycle, and the existing candidate checks are clear.
Use the cycle's scheduled supervisor episode and its stable finding IDs to
identify recurrence, including validated links across IDs. A supervisor may
have supplied observations without demonstrating a patch. Such a repair is
still eligible after the applicable checks pass. Use the existing attempt
chain to distinguish fixer changes from manual adoption or base movement.

Place the step in the issue harness immediately before fresh independent
review, after any mandatory handoff replay. Skip ordinary first-pass candidates,
unrelated new findings, saved stops, adjudication and synthesis-only retries.
Use the configured recovery model. Allow one proposal call and at most one
new case per allocated cycle, even when several findings recur. Ask the
supervisor to select the assumption most consequential to the approved outcome
and record which findings it examined. Keep existing repair and usage limits.

## 2. Choose a case the existing checks could miss

Give the supervisor the diff from the repair's origin to the actual submission,
the approved requirement, the relevant findings, and the inputs, expected
results and receipts of the existing checks. Let it inspect that candidate in
the existing disposable workspace. Request either a focused executable probe
or a brief explanation that no grounded, distinct case was found.

A proposal must identify the finding, quote its approved source, identify an
assumption in the changed implementation, and describe how the new input and
expected observable result exercise that assumption. Require a comparison with
the closest existing case. Use the project's supported entry point and
representative data. The expected behavior must follow from the requirement;
a plausible preference or an unsupported input goes to review as a question.
Keep prompts and validators independent of project names, data formats and
particular input transformations.

Validate the finding, citation and probe using the existing recovery machinery.
Compare command and stdin identities with the historical and current controls.
A new name does not make an identical check fresh. A new wrapper or changed
command also does not establish a new case: require the stated input and
behavioral distinction. Semantic equivalence requires judgment. When the
distinction or expected result is unclear, record the reason and continue to
independent review. Give the supervisor no patch-writing or acceptance role
in this step.

## 3. Use the measurement once

Run the validated probe on a clean checkout of the exact submitted tree with
the batch verification profile. Ask the probe to expose the input, expected
result and observed result on a mismatch. A matching expectation advances to
review. A reproduced behavioral mismatch returns that evidence to the fixer
using the cycle's existing single correction allowance, shared with preview
and mandatory replay. On the corrected tree, replay the same case and the
applicable existing controls. A different implementation can satisfy them.

If the correction was already used, or the same failure survives correction,
retain the evidence and use the existing technical-stop path. A skipped probe,
unavailable fixture, tool error, or exhausted optional investigation budget
is inconclusive. Record that limitation for independent review. Preserve the
normal stop semantics of mandatory checks, integrity failures and global
resource limits. Only independent acceptance can establish readiness.

## 4. Persist the decision and test the boundary

Persist intent and a budget reservation before provider dispatch. Save the
proposal and its hash before replay, and save the receipt before handing off
or returning to the fixer. Bind evidence to the cycle, finding, approved
contract, baseline, profile, actual tree and probe identity. Reuse an intact
receipt on unchanged resume. Recover an already submitted proposal after
interruption. A dispatch with no recoverable submission records an inconclusive
outcome without a second paid call. Invalidate stale evidence when its binding
changes. Preserve its cost and the one-call limit. Surface the outcome, costs
and evidence references in local reporting and independent review inputs.

Version the behavior for new batches. Cover existing v3 behavior explicitly
when updating version checks. Leave saved sessions on their recorded contract.

Use a synthetic repository whose approved requirement says that a lookup
returns the requested record regardless of storage order. Let the scripted
fixer pass the known example by selecting the first row. Have the supervisor
swap two valid rows and demonstrate the wrong record on the actual candidate.
Verify that the corrected lookup passes both cases and reaches independent
review in the same cycle. Also test:

- No additional model call on ordinary success, manual adoption or a saved stop.
- Duplicate probes, ambiguous expectations and unavailable prerequisites.
- Multiple recurring findings sharing one call and one correction allowance.
- A previously consumed correction and a mismatch that survives correction.
- Interrupted dispatch and replay, tampered receipts, changed profiles, and
  resume after the correction has already been consumed.
- Scripted provider call counts, recovery-budget accounting and legacy replay.
