# Bound repair decisions in fix-issue

## Decision and evidence

Before spending a repair cycle, require independent review to identify a failed approved implementation requirement or a demonstrated regression in supported behaviour. Keep the ability to discover defects outside named fixtures. Give scope decisions, missing verification, PR handoff and deployment evidence their own next actions.

Athena #232 illustrates the distinction. On the first saved cycle-9 tree (`d74ef667b9f4`), a blinded retrospective assessor found that every specified product scenario passed. The bounded replay passed 77 checks. Ten real publications downloaded afterwards retained their sources, the two required passages were retrieved with attribution, and UUIDs and the count of 53 chunks held on a local rerun. Two items still mattered. A removed test raised a question about URI-only imports, and the draft PR lacked the required verification summary. Live checks belonged after deployment. The retrospective contract had also added a reporting duty beyond the source requirements. Owners should see and approve the actual contract before a run relies on it.

The [historical evaluation](../evaluations/issue-repair-convergence.md) found concrete code findings at every allocation it reconstructed. It found no allocation caused solely by missing deployment evidence. The immediate change to test is finding classification at allocation. Stage separation also prevents a misleading readiness claim. Neither observation establishes how much a different agent architecture would save.

## 1. Freeze the definition of done at plan approval

- Extend the existing issue specification and planning review. Give each criterion a stable ID within the specification revision, a source in the issue or approved decision, a stage, and an observable pass condition. Include supported inputs, preservation of existing behaviour, applicable failure and retry cases, and required evidence. Surface unresolved scope questions during plan review.
- For executable criteria, freeze the scenario inputs, assertions and authorized check or fixture reference in the approved revision before implementation. For a check that depends on a deployment or human observation, name the evidence and when it can be obtained. A prose heading or an unchecked box alone cannot prove a result.
- Present the contract in the existing plan approval. A changed input domain, assertion, stage or regression exception requires an explicit owner-approved revision. Keep prior versions and receipts. New fixture examples can demonstrate an existing predicate without amending it. Tightening a predicate through a reviewer prompt or weakening it through a fixer-authored test edit are both changes to the contract.
- Check that the contract preserves each source obligation across all stages it names. Keep the approved source clause alongside the executable examples. If a reviewer supplies a reproducible failure of an explicit promise that the rubric omitted, adjudicate the mapping against the approved text and retain the new witness. Escalate a disputed change in supported behaviour to the owner. The [two-tree evaluation](../evaluations/bounded-acceptance-controls.md) shows a correction that worked after one kind of failure and was silently lost after another.

## 2. Route each independent finding before allocating work

Use the existing acceptance synthesis and adjudication. Retain the raw finding, evidence, tree, and disposition in the review ledger. At the allocation call in `issue_harness.execute`, validate the projected blockers before passing them to `review_history.allocate`. Use the same disposition for fixer feedback and supervisor scheduling. Keep this policy scoped to issue mode.

| What the evidence establishes | Next action |
|---|---|
| An approved implementation predicate fails on the candidate | Cite its ID, supported input and independently checkable failure. Allocate a targeted repair. A previously unseen input can prove this. |
| Previously supported behaviour regresses | Record the support basis and comparable base-pass/candidate-fail evidence, or an equivalent independently verifiable demonstration. Protect applicable existing tests. A deleted test with a fixture that also contradicts the new contract needs adjudication before assigning a repair. |
| A reviewer proposes another input outside agreed support | Retain it with its rationale as a follow-up in the report. Give it zero repair budget by default. Persist it locally when external publication is unauthorized. |
| The outcome depends on an unresolved product boundary | Ask the owner one concrete question with the competing behaviours and their consequences. Reuse the saved decision on resume. |
| A required check lacks admissible evidence, or a provider or environment failed | Keep the row open. Collect or recover exact-tree evidence through the existing verification path. Pause with the missing prerequisite when necessary. A missing receipt cannot establish a code failure or a pass. |
| Only the PR record or a deferred deployment check remains | Prepare the handoff from verified receipts, or record the pending deployment check at its approved stage. Neither spends an implementation cycle. |

For mixed reports, preserve every unresolved item. Independent, in-scope defects can proceed while external evidence is pending. If an owner's answer changes the proposed repair, wait for that answer first. An unclassified material finding prevents readiness and returns to existing adjudication. Changing a finding's label cannot clear evidence of a failed requirement.

## 3. Bound recurrence and finish the right stage

- Count independent review rounds per approved contract revision across candidate changes and adoption. Propose a finite default of three completed rounds for the pilot, including the initial review. Keep the existing repair limit as a separate ceiling. Track incomplete provider calls against the existing resource budget. Resuming the same saved decision must not spend another round or allocate another cycle. Reaching a ceiling with an unresolved blocker yields a pause and evidence summary.
- If two consecutive reviews introduce adjacent cases under the same requirement and both turn on an unsettled support boundary, stop for one scope decision. An explicit scope question can stop the first round. Unrelated or clearly in-scope regressions retain their own dispositions. Raising the repair limit alone cannot resolve a scope stop.
- Record implementation verification against the reviewed tree, then complete required PR authoring through the existing guarded issue publication path. Include checks, results, open decisions and deferred deployment checks. Make the write idempotent and recoverable after interruption. Announce PR readiness only when all PR-stage conditions hold. Leave deployment acceptance open until live evidence exists. If an approved project explicitly requires a live check before PR readiness, preserve that dependency.
- Reuse existing specification approvals, finding lineage, receipts, budgets, locks and publication guards. Version the new acceptance policy for new batches. An older paused batch keeps its current semantics unless the owner explicitly approves a contract and transition. Preserve historical cycles, rounds and receipts. A changed tree or base must pass the applicable freshness checks.

## 4. Evaluate two more trees before enabling the gate

Use cycle 9 as the known calibration case. Run a small read-only evaluation before making this policy the default. The following two additional trees are available locally.

| Saved case | Question it answers |
|---|---|
| Athena #232, tree `050c83ed8ecd`, origin of repair 1 | Does the same frozen #232 contract still catch a real early implementation failure? Replay the relevant approved scenarios and independently establish a failing predicate. If the evidence is incomplete, report that and keep the case inconclusive. |
| auto-review #39, recorded ready head `aa2dfdb18374` | On a different repository and issue, does the gate recognize a legitimate finish without manufacturing decisions? Derive a separate contract from its issue and accepted plan. Its historical approval was automatic and must be identified as such. Independently check the outcome before scoring it. |

Freeze the case selection, expected decision categories, and evidence rules before interpreting outcomes. Give the assessor the anonymized candidate, base, applicable contract and evidence, withholding cycle, historical verdict and later findings. Reuse admissible receipts. Run only the missing discriminating checks in disposable checkouts. Compare the saved workflow decision and the proposed decision on each tree. Record blocker escapes, unnecessary repairs, unnecessary owner questions, missing evidence, actual calls, tokens and elapsed time. Report unavailable measurements as unknown. Compare architectures separately, with the same contract and cases.

Stop sampling after those two trees if the early demonstrated defect still blocks, the independently established finish is recognized, and cycle 9 reaches its bounded handoff. If a control is inconclusive, replace it with one addressing the same question. If the gate clears a genuine defect or blocks a supported finish, diagnose the rule and validate the revision on a fresh holdout before rollout. Cycles 15 and 16 already have corpus results and share the same issue and review history. Revisit one only if it distinguishes a specific unresolved decision. Two controls are a safety check for a pilot, not an estimate of fleet-wide savings.

## 5. Implement and verify in small changes

1. Add the contract to planning, approval and persisted specification identity. Exercise missing source, ambiguous scope, approved amendments, automatic planning settings and historical session reads. Use the existing specification and continuation tests.
2. Add dispositions to issue acceptance and exercise the real allocation boundary. Cover an approved failure on an unseen input, a genuine regression outside named examples, a hypothetical case, a conflicting legacy fixture, mixed findings, and a failed required check. Test scope recurrence across finding IDs, round exhaustion, adoption and replay after interruption. Assert the exact repair count and whether a fixer or reviewer was actually called.
3. Implement the stage-aware PR handoff with the existing write adapter. Test draft-to-ready ordering, publication retry without duplicate writes, stale receipts after tree movement, and deferred versus required live checks. Verify that pending approval or failed mandatory checks can never publish a success. Update the CLI documentation for stop reasons, counters and resume behaviour. Run the focused issue and write-adapter tests, then `make check`.
4. Compare the proposed routing in shadow mode first, with no external writes, extra mandatory reviewer or live session migration. Require independent acceptance and the control outcomes above before enabling a pilot. Keep login preflight, explicitly configured independent-reviewer fallback, and handling of missing quota readings as separately measured operational work. A provider failure resumes the interrupted review stage. Any fallback must preserve independence and honor the operator's quota reserve.

The first decision after the pilot is whether evidence-based allocation improves completion in the existing orchestrator. Consider moving orchestration to a goal session only if a remaining measured failure calls for it.

The [first shadow trial](../evaluations/bounded-acceptance/README.md) preserved the genuine early repair. Adding the rubric and named fixtures shifted the cycle-9 decision to an owner question and shifted the ready control to further verification. Keep enforcement deferred. Test bounded retrieval of existing evidence on a held-out issue before changing the live allocation or publication paths.

The [held-out evidence retrieval experiment](../evaluations/bounded-acceptance/retrieval-trial.md) passed both controls on Athena #258. Pilot an exact-tree receipt lookup for a specific missing check before requesting new execution. Measure unnecessary reruns, false stops and retrieval cost prospectively. Keep the broader repair policy in shadow mode during that pilot.

The receipt pilot now runs inside existing issue synthesis. Each `current_commands` entry points to the verified command result and includes the end of both logs. An unresolved blocker that matches a passing receipt retains its reason and receipt digest. Compare the next issue's synthesis artifact, recorded controller executions and stop details to measure whether a matching command ran again or the missing observation actually required a different check. Explicit synthesis retries start separate verification epochs.

## Replaying a request to repeat the previous repair

The final cycle-16 review recognized all six current command receipts and still requested repair of R35, R11 and R26. All three were targets of cycle 16. The reviewed tree was `b4678e7772b6`, the round was `758d38a04e4f`, and the saved synthesis had no product questions. With the new repeat check applied to an in-memory copy of the full ledger and the limit raised to 17, the unchanged verdict left all three findings awaiting a support decision at 16 cycles. On the early tree `050c83ed8ecd`, the unchanged verdict authorized cycle 1, including the independently reproduced failure to recover corrected Markdown after a zero-chunk result.

The questions concern recovery after an undersized chunk budget and the authority of rewritten headings when they disagree with structured source data. These are retrospective interpretations. The fallback in the controller identifies each uncovered finding by its stable ID and title. The stop points to the local artifact with full observations. Synthesis can ask a single question for multiple findings that depend on the same answer.

The regression tests exercise both verdicts through disposable issue workflows with scripted providers. They check the allocation count, the fixer calls, preservation of the findings and outstanding deployment evidence, and the absence of an acceptance proof. A separate test uses the complete archived cycle-16 verdict with its original lineage. The source artifact SHA-256 values and round IDs accompany the [test fixture](../../tests/fixtures/issue-scope-replay.json).

The live change is limited to repeat requests in new batches. It checks citations and leaves interpretation to independent review. Mixed rounds with a new unrelated blocker, unlinked adjacent cases and full PR readiness remain outside this check. Prospective data is still needed on missed scope changes and unnecessary owner questions.
