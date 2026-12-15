# Two controls for bounded issue acceptance

The [implementation plan](../plans/fix-issue-bounded-acceptance.md) selected two historical candidates before measurement. One tests whether a real implementation failure still earns a repair. The other tests whether a sound implementation can finish. The cycle-9 Athena tree served as an existing calibration case.

Separate Opus assessments returned **targeted repair** for the early Athena tree and **ready** for auto-review #39. Neither called for an owner decision. Both agree with the historical disposition. The early failure also passed on cycle 9 when tested with the identical probe. This supports a shadow trial of the policy in the existing orchestrator.

## Athena #232

On the tree that triggered the first repair (`050c83ed8ecddda92b6d7722824d06c4dec69af6`), the ordinary import and the finite failure, retry, legacy and quality checks passed. The two-run replay of ten downloaded publications also passed. All ten preserved the source, both required passages were retrieved, and both runs produced 53 chunks. This was local replay of a later download.

There was still a reproducible defect. The approved plan explicitly requires that corrected upstream Markdown reach an unsuccessful publication through the normal stages under its original UUIDs. The frozen fixtures exercised correction after failed conversion and retry after failed embedding separately. They left one case uncovered.

1. Import an earlier version of the supplied AMSFS fixture ending after its first real numbered rule. Allow normal conversion. Return zero chunks for this item on its first embedding attempt. The valid AFFS neighbour publishes.
2. Supply the complete original AMSFS fixture, including the second rule. Rerun the normal seed, process, embed and search-sync stages with the real local Docling chunker.
3. The early tree kept the UUIDs but retained and archived the old Markdown. It published one stale chunk and the required second rule could not be retrieved. With the identical probe on the saved cycle-9 tree (`d74ef667b9f4`), the corrected source was stored and archived, two chunks were published, and the required hit was retrieved under the same UUIDs.

The test combines two conditions explicitly covered by the plan. It adds no new legal wording or input policy. The historical independent review had also identified correction after a zero-chunk failure as a blocker. This replay confirms that finding without endorsing every finding on that tree. It also distinguishes a genuine repair from a correctable gap in the executable contract.

## auto-review #39

On ready head `aa2dfdb183742e5b47c07067b1fd6f76cbfd00e1` (tree `a90e1048036e8c3c292b4dba6ebff4662fe299fa`), the contractual outcome was economical settings across terminal issue roles while preserving overrides, saved and imported settings, and existing nonterminal behaviour. The historical plan had automatic approval. A fresh contract author received the saved issue and plan alone.

Both required command receipts matched the exact tree and approved specification. The coordinator verified their ledger digests, output hashes, byte counts, exit status and execution order. The focused command passed 333 tests. The subsequent `make check-backend` passed 1,266 Python tests and 201 Bats cases. Five fresh spot checks exercised actual CLI summaries, Owner precedence, overrides, and resume. The independent assessor found the candidate ready. It identified a possible CLI help clarification about API behaviour and retained it as advisory. The historical workflow reached ready with zero implementation repair cycles.

## Implication for the gate

Freeze the promised behaviour and permitted evidence when the plan is approved. Named fixtures alone are an insufficient definition of that behaviour. An independent reviewer should be able to attach a new executable witness to an existing promise, even after every named fixture passes. Require the precise source clause, supported inputs, expected outcome and observed violation before allocating a repair. If a promise was lost when translating the source into the contract, record the omission and route it explicitly. A change to what inputs or outcomes the owner promised still requires an owner decision.

These are retrospective controls on the decision policy. They do not measure repairs saved by a running controller or establish a fleet-wide false-acceptance rate. No live issue, external write or deployment was part of the assessment.

## Measurement and limits

The coordinator knew how the cases were selected and wrote the additional recovery probe after the finite examples passed. The two independent assessors received the candidate, base, source requirements, frozen contract and observations, including the failing commands where applicable. Neither received the cycle number, historical verdict, other assessor's result or later findings. On #39 the coordinator verified the archived blobs, file modes and exact-tree receipts directly. On #232 the single demonstrated failure was sufficient to score the repair decision. The early candidate's remaining PR and deployment criteria were not certified.

The exercise used three Opus CLI invocations (one contract author and two assessors), 55 provider turns, and approximately six minutes of wall time from case freeze to both verdicts. The CLI reported 21,112 output tokens, 58 uncached input tokens, 104,777 cache-write tokens, 919,988 cache-read tokens and an estimated USD 1.44. Actual billing, operator time and counterfactual costs are unknown. Reusing #39's verified command receipts avoided repeating about 23 minutes of recorded test execution.
