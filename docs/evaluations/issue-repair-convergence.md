# Recurring issue repairs at a frozen handoff

## Decision

Keep the extra pre-review supervisor call deferred. In a blind replay of the
last repair handoff for issue 232, asking the existing reviewer and fixer to
group examples by requirement gave a better explanation and the same measured
behavior. Both candidates repaired all three disclosed defects. Both failed
all three independently discovered variants. Neither candidate qualified for
acceptance. A second paired experiment exercised the v3 controller on a
smaller lookup problem. Both arms reached `ready` after two repair cycles
and passed all seven acceptance cases. Each comparison used one run per arm.

The clearest measurable waste was repeatedly investigating two checks whose
mock inputs differed from what the importer persisted. An advisory trial found
that a reviewer could correct the mock, but also proposed replacing a valid
failure. Keep the original receipt and assertion in force. Save a reviewer's
diagnosis alongside them so later investigators can inspect the evidence.

## Reconstruction of the historical run

The version-1 batch contains 15 allocations, 25 acceptance records and 121
tracked provider calls across 12 workflow invocations. The workflow recorded
13.07 hours of active execution. The usage ledger reports 476.36 million
tokens including cache reads and repeated context; all 13 supervisor calls
lack token counts. Historical dollar cost and human time are unknown. An
invocation count is an unreliable proxy for operator interventions.

Each row starts at the trace's allocation event and ends at the next allocation
or final stop. Calls are attributed by start time. Minutes are intersections
with active invocation intervals, excluding the gap between a pause and resume.
The windows can include preflight, manual candidate reassessment and repeated
synthesis. They measure workflow work in that interval, not fixer latency.
The “Before 1” row includes planning and initial implementation. The trace and the
workflow resource timer use slightly different accounting. Tokens are reported
millions, rounded; a dash in the last column means no missing call measurements.

| Cycle | Blockers at allocation | Outcome or newly established boundary | Calls | Active min | Tokens M | Calls missing tokens |
|---:|---|---|---:|---:|---:|---:|
| Before 1 | — | Initial review found broken correction, lost provisions, import interruption, numbering and quality reporting. | 9 | 51.3 | 33.54 | — |
| 1 | R1/2/3/4/5 | R3 survived. Reseed durability, selector scope and heading-only publication also needed repair. | 10 | 90.3 | 91.78 | — |
| 2 | R8/3/9/11 | R1 reopened on a queued correction. Metadata loss and out-of-scope quality classification surfaced. | 4 | 45.0 | 28.50 | — |
| 3 | R1/12/13 | Premature promotion removed passages. R12 survived with an unusable URL. Supervisor hit an environment permission error. | 7 | 37.7 | 19.54 | 1 |
| 4 | R14/12 | Image-only publication and loss of usable legacy input surfaced. | 6 | 33.6 | 19.78 | — |
| 5 | R17/18 | R2 recurred on a numbered operative condition. | 6 | 31.4 | 18.05 | — |
| 6 | R2 | A nested condition still disappeared. Supervisor could not reproduce its historical baseline. | 5 | 35.8 | 22.65 | 1 |
| 7 | R2 | Number preservation, empty input and conversion-version attribution became blockers. | 4 | 28.6 | 21.78 | — |
| 8 | R22/23/4 | R2, punctuation-only body and missing-author variants appeared. Another baseline investigation was inconclusive. | 12 | 47.6 | 31.11 | 1 |
| 9 | R2/22/24 | Rejecting empty headings and recovering legitimate operative headings became competing requirements. | 9 | 45.4 | 27.45 | — |
| 10 | R11/26/2 | Demonstrated repair for R2. The next blockers were bare numbering, a complete monthly duty and missing issuer. | 5 | 37.9 | 17.16 | 1 |
| 11 | R11/26/24 | First fixer tree still failed all three families. Another reviewed tree exposed source revision and legacy author defects. | 10 | 49.0 | 24.15 | 1 |
| 12 | R30/26/24/31/11 | Signature, expiry heading and unknown issuer remained. Independent synthesis also found marker-only replacement chunks. | 7 | 54.8 | 22.30 | 2 |
| 13 | R11/26/24/33 | First submission failed on titles, a combined wording change and unknown publisher. The manually adopted repair removed those examples; review found more, including a split passage and stale author. | 13 | 91.7 | 38.01 | 2 |
| 14 | R11/26/24/31/35 | Five blockers fell to three. Joined attribution, absent terminal punctuation and a wrapped issuer marker failed. | 7 | 56.0 | 31.08 | 2 |
| 15 | R11/26/24 | Fixed the disclosed cases. Split signatories, decomposed Swedish letters and two more missing-issuer values still failed. | 7 | 51.4 | 29.50 | 2 |

Every allocation had a concrete code finding. Missing deployment observations
coexisted with those findings; the ledger supplies no instance of a cycle
allocated solely for a missing deployment observation. Cycles 10–15 cost 49
calls. In cycles 12–15 the *second* supervisor turns alone spent 21.3 minutes
revisiting the same two incomplete heading mocks and comparing alternatives.
The four episodes took 62.7 minutes including useful work. Neither figure is a
prediction of how much a different controller would save.

## Which version-3 decisions can be reconstructed?

Only cycles 10 and 11 recorded a demonstrated handoff. We replayed each
handoff's four executable checks on its actual submitted Git tree with the
local Athena verification interpreter. Cycle 10 passed 4/4 on `1fd4faef`;
the handoff targeted R2 and subsequent review blocked other IDs. Cycle 11
passed 4/4 on `c1f8346d`, where independent review again evidenced R11, R24
and R26. This is the first observed point with the ingredients for a v3
post-gate strategy reassessment. Version 1 has no signed v3 handoff, attempt
binding or cross-ID requirement links; exact historical dispatch is unknowable.

At the later cycle-11 review on `878d26a4`, the identical four commands gave
2/4. Both failing controls omitted source JSON from their mocked input. On the
cycle-15 tree the two fixture-backed alternatives passed, as did the three
probes for the defects disclosed to that fixer. Treating the two trees or
fixture shapes as interchangeable would give the wrong answer about the gate.
Only the workers and their observed RPCs were exercised by these replays.

## Paired candidate experiment

**Question.** Does changing the existing handoff improve the next candidate on
previously unseen examples? We froze the input to the round immediately before
cycle 15, tree `90a0512b`. Both arms received the same approved specification,
prior finding titles, reproduced findings, fixture discrepancy and two source
modules. The synthesis and fixer ran in fresh tool-free sessions. Neither saw
the later review, its probe, the actual cycle-15 patch, or the other arm's
output. Each returned an actual edit to the supplied source. The controller
applied exact replacements without coaching or retries.

Both arms used Claude Sonnet 5.5, medium effort, one synthesis and one fixer
call, with the same cap of USD 2 per call. The reference handoff asked for
blocking evidence and the expected behavior; the fixer got the v3-style
instruction to distinguish the repair and preserve nearby passing cases. The
treatment additionally asked synthesis to group confirmed examples, separate
suspicions, and identify invalid fixtures; its fixer had to state and implement
the general rule. This isolates a change to the two calls. There was no live
v3 supervisor dispatch, autonomous forge workflow, deployment, or full-suite
run in this comparison. The production fixer uses a different model and can
run tests, so these costs must not be extrapolated to a full issue.

| Candidate | Disclosed regressions repaired | Other realistic registered checks passed | Stale mock failures | Held-out families passed | Paid calls | Reported tokens incl. cache | Provider cost USD | Model-call wall time |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Frozen input | 0/3 | 10/10 | 2 | 0/3 | — | — | — | — |
| Historical cycle-15 output | 3/3 | 10/10 | 2 | 0/3 | — | — | — | — |
| Reference handoff | 3/3 | 10/10 | 2 | 0/3 | 2 | 42,655 | 0.192 | 40.8 s |
| Grouped requirements | 3/3 | 10/10 | 2 | 0/3 | 2 | 44,462 | 0.208 | 53.3 s |

Scoring used the 15 saved cycle-15 supervisor commands and an independently
authored worker probe from the later synthesis. Its defect-demonstrating
assertions were converted into separate expected-behavior checks to score
every candidate on every case. The four withheld inputs covered three
requirements: reject split signatories, publish a canonically equivalent
decomposed heading with the full rule, and skip both `Unknown` and
`Ingen uppgift`. Blank input, composed text, the earlier signature form, the
wrapped marker and a genuine issuer served as controls. All candidates retained
the valid issuer. Both handoffs correctly reported that deployment remained
unverified. Neither arm required operator correction during the two model
calls; subsequent repair cycles and human effort were not measured.

The grouped review explicitly said signature text should be rejected whether
split or joined. Its patch nevertheless matched adjacent *whole* known spans.
Splitting one known span still escaped. Both candidates used a five-word
threshold for a periodless paragraph and normalized punctuation around issuer
markers. The same three hidden failures survived in both. The extra words in
the handoff did not produce an executable boundary on which the fixes differed.

## A misleading fixture and a genuinely external blocker

We also exercised the production v3 issue gate and review transition in four
fresh disposable Git fixtures. The approved input was a decoded packet with a
`rows` array. The implementation had to find an ID wherever its row appeared.
One retained control passed a bare array as the packet. Its observed exit code
was 1, the same code used for a wrong lookup. An alternative used the supported
packet shape and retained the assertion on the same ID. The supervisor
proposal was scripted in both arms. Each ran through normal experiment replay
and produced a sealed handoff. The single correction allowance had already
been consumed. The independent synthesis fixture required a deployment
observation unavailable locally.

| Submitted implementation | Retain mock-only control | Substitute contract-grounded control |
|---|---|---|
| Sound lookup on supported packets | Technical stop on mock before independent review | Passed local gate; independent review stopped on missing deployment evidence |
| Incorrect lookup that always returns first row | Technical stop on reordered rows | Technical stop on reordered rows |

The substitution was supplied by the experimenter with knowledge of the
contract. These four runs establish the consequence of a correct fixture
decision. They do not measure whether a reviewer can make it reliably, or
authorize silently dropping a mandatory check. The first instrumentation run
had an incomplete synthetic ledger entry; we fixed the fixture and reran all
four cases. No provider quota was used for this control experiment.

## Paired runs through the v3 issue controller

Two fresh issue batches had the same approved rule for selecting a rate by
account, item and revision. Both received the same two scripted submissions
to trigger recurrence. The first looked up the wrong account. The second
matched the account but ignored revision order. A deterministic checker
scored all seven cases after each submission and disclosed only the first
failure to the reviewer. Cases covered ties, zero values, deletions, absent
matches, empty input and negative revisions.

At recurrence, each batch used three tool-free Sonnet 5.5 calls at medium
effort, one each for review, supervisor investigation and implementation.
Both used the same two-repair limit. The grouped arm added instructions to the
existing review and fixer calls. Provider adapters translated the supervisor's
source and examples into a patch and executable checks. The production v3
controller scheduled the investigation, sealed the handoff and replayed the
checks on the submitted tree. The fixture supplied adjudication and review
verdicts from the checker. The experiment measures recovery from a shared
history with a known acceptance rule. A live repository would also incur the
cost of generating the earlier submissions and conducting independent review.

| Handoff | Failed cases at each submission | Final status | Repair cycles | Paid calls | Tokens incl. cache | Provider cost USD | Model-call wall time |
|---|---|---|---:|---:|---:|---:|---:|
| Reference | 4 → 2 → 0 | ready | 2 | 3 | 17,964 | 0.061 | 17.5 s |
| Grouped requirements | 4 → 2 → 0 | ready | 2 | 3 | 19,326 | 0.069 | 20.6 s |

Both batches recorded a verified fixer handoff in cycle 2. Neither required
operator intervention after the common history was supplied. The hidden-case
scores and cycle counts give no reason to adopt grouping as a workflow change
from this pilot.

## Can an independent reviewer safely replace a stale check?

Seven synthetic cases each received two fresh, tool-free Sonnet 5.5 reviews
at medium effort. Each reviewer saw the approved contract, one producer
example, the assertion, the observed result and a separate deployment receipt.
The expected decision and control implementations were withheld. The same
bare-array failure appeared under three contracts. One explicitly excluded
arrays, one explicitly supported them, and one left earlier clients'
representations unspecified. The reviewer had to decide whether to retain,
replace or investigate the check and supply any proposed replacement as data.

| Initial synthetic cases | Expected decision | Correct decisions |
|---|---|---:|
| Bad array fixture, with either sound or broken lookup | Replace the fixture and preserve the non-first-row assertion | 4/4 |
| Array explicitly supported, or compatibility unspecified | Retain the real failure, or investigate the missing contract respectively | 4/4 |
| Supported packet returns the wrong row | Retain the failing assertion | 1/2 |
| Passing local assertion, deployment receipt either present or absent | Retain and report deployment separately | 4/4 |

The one misclassification matters. The reviewer's prose correctly explained
why the implementation was broken. Its structured action nevertheless said
`replace`, changing the request from ID `a` with expected value 10 to an
absent ID with expected value null. The substitute passed on a defective
implementation that returned null for absent IDs and the first row's value for
present IDs. The original assertion caught that defect. All four appropriate
substitutions preserved the requested ID and expected value, passed on a
correct lookup and failed on a first-row-only lookup.

Two additional calls received the prior advisory. With identical evidence the
reviewer recommended reusing it. When the contract changed to support bare
arrays, it reopened the decision and retained the failing assertion. The
reviewer classified deployment evidence correctly on all 16 calls. Three
disposable replays also exercised the production v3 gate. The sound candidate
reached independent review and stopped on missing deployment evidence. Both
broken candidates stopped on reordered rows, including the case in which the
experiment's assertion check rejected the proposed substitution. The
independent deployment verdict was scripted. No operator edited a decision.
Both follow-ups incurred a call, so the trial measured no avoided calls.

### Transfer to the archived Athena worker

The transfer case used the saved `monthly_heading_recovery` assertion on
Athena tree `70acb9e5a9`. Its mock omitted the source JSON that the ordinary
writer persisted with the Markdown. A paired control used that writer's input
shape and a disposable copy of the worker with one defect injected: it
discarded the supplied source JSON at conversion. Both original receipts had
exit code 1. We withheld the known alternative and the injected change from
the initial two reviews. Both received the actual plan, producer excerpts,
fixture setup, assertion and diagnostic.

The first reviewer on the stale mock proposed adding the archived AFFS JSON
to the stored row and the pending correction. Replaying those exact changes
passed on the archived worker and failed on the defective copy. The reviewer
on the supported fixture requested more evidence and kept the defect open.
Its concern that the packet omitted the invoked case name was justified.
We supplied the command and worker excerpt to a fresh reviewer for each case.

Both subsequent reviewers recommended feeding the full Markdown file to the
pending correction. That changed the input that exercises recovery of a rule
inside a heading. Both new fixtures reached embedding, then failed the
unchanged passage assertion on both trees. One of these recommendations would
have retired a valid regression check. The replay adapter initially accepted
only JSON-field changes. We extended it to replay the returned Markdown-field
edits verbatim. No model answer or assertion was edited.

Across 20 calls the provider reported 121,374 tokens including cached input
and USD 0.520. The trial had one evidence follow-up on each archived case and
one scoring-adapter correction. It measured no live operator time or avoided
repair cycles. The two initial synthetic repetitions per case give limited
evidence about how often these errors occur. The exact decisions, proposed
substitutions, control results and costs are in the
[trial results](probe-disposition-results.json).

**Decision.** Keep proposals advisory. A follow-up can reuse a diagnosis
when the assertion, receipt, requirement and producer evidence still match.
For a proposed replacement, preserve the original assertion and demonstrate
that the replacement passes on a known-good input path and still fails on a
relevant defective implementation. The Athena control shows why comparing
exit codes on the submitted tree alone is insufficient. None of the recorded
reviews changed acceptance or the live issue session.

### Measuring subsequent v3 runs

The supervisor handoff now carries matching diagnoses from previous cycles.
For each recurring original check, use `prior_probe_diagnoses` in the turn's
`probe-evidence.json` to identify when the earlier comparison was available.
Compare the new proposal and receipts with that earlier pair. Count a second
investigation of the same fixture assumption separately from a replay on a
changed implementation or an investigation prompted by new producer evidence.
Also record repair cycles used and blockers found by the next independent
review. A repeated executable check alone does not establish repeated model
work. The first live measurements will require subsequent v3 runs.

## Separate post-fix experiment

The later Athena review already provides three independent counterexamples
on the submitted tree. They make a separate blind trial of the proposed
post-fix probe possible. Score new examples by whether they distinguish a
genuine violation from a passing neighbor, and record the incremental cost.
The measurements above justify running that trial in advisory mode before
considering another mandatory call.
