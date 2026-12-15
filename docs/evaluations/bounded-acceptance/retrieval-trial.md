# Retrieving existing evidence before requesting more work

On the held-out Athena #258 issue, bounded retrieval produced the reference implementation decision on all three historical reviews. The assessor kept a genuine data-loss defect blocking, requested verification when the corrected tree lacked exact-tree receipts, and ended repairs once those receipts existed. A fourth, deliberately incomplete packet tested whether retrieval could recover evidence omitted from a summary.

| Input | Without retrieval | With retrieval | Retrieved |
|---|---|---|---|
| Initial implementation | Repair | Repair | 4 requests, 3,714 bytes |
| Corrected tree, before controller verification | Verify | Verify | 2 requests, 1,998 bytes |
| Same tree, final historical review | Prepare PR handoff | End repairs | 4 requests, 13,816 bytes |
| Final review with two check summaries removed | Verify | End repairs | 4 requests, 9,208 bytes |

### What the records establish

- **Repair.** The initial processor could overwrite an existing ESO row when the corrected export reported partial success and supplied unusable text. Replaying the same regression on the two trees reproduced the unwanted update on `f3b07a9f4835` and passed on `b9d01fbbca9d`. Both arms called for a repair and a regression test. All 52 focused processor tests passed in a separate reference run on the corrected tree.
- **Genuinely missing evidence.** At the start of the first corrected-tree review, logged implementer commands lacked a reliable command-time tree identity. The four controller receipts had yet to be collected. Both arms kept verification open. The retrieval arm requested the four required checks. The control also requested another provenance inspection and PR handoff work.
- **Historical finish.** By the final review the four exact-tree checks had passed, including 1,100 quality tests, Ruff lint, Ruff formatting and the type checker. The recorded PR already existed. The approved specification permitted paste-ready Testing text, and the saved handoff and serializer comparison were present. The control requested a PR and Testing handoff. The retrieval arm requested no additional work. Both arms already had the reviewer's handoff description. This comparison alone cannot establish that retrieving a particular file caused the handoff decision to change.
- **Missing-summary control.** The final review's two controller-check entries were removed. Other evidence, including a reference to the two successful serializer cases, remained. The control requested rerunning the four aggregate checks and preparing the handoff. The retrieval arm requested the existing receipts and ended repairs. The original controller checks took 352 seconds combined. No repeat execution was dispatched by either arm; the measurement concerns which work they requested.

Neither arm asked for an owner decision. Each called for implementation repair only on the defective tree. Without retrieval, the assessor unnecessarily reopened an implementation-stage handoff on the final historical review and asked for repeat tests on the synthetic copy.

### Method and limits

Case selection, scoring, cutoff and budget were frozen before the provider assessments. The experiment used the first repair origin, the first review of the corrected tree, and its final completed issue-harness review. The later owner-mode tree was outside the sample. The fourth packet is a sensitivity test on the final review. It does not count as another historical outcome.

Each packet used one tool-free Opus call to select up to four items for named uncertainties. Two fresh Opus assessments received the same approved specification, observations, instructions and lookup questions. Only the retrieval arm received the requested results. The order of the two assessments alternated. The catalogue offered exact-candidate Python excerpts from changed files and a lookup for the required controller receipts. One receipt lookup could return multiple commands. The response was capped at 16,000 UTF-8 bytes. All requested catalogue keys resolved. A receipt lookup before the checks existed returned an empty set.

Receipt eligibility required the same tree and specification, a verified source, and completion before the selected review began. The coordinator checked the ledger's manifest hash and both log hashes and lengths. Independent scoring probes ran separately and were withheld from both arms. Every response validated on the first attempt. The twelve calls cost an estimated USD 1.39 and used 25,791 output tokens. The four selector calls accounted for about USD 0.38.

**Decision.** Pilot receipt lookup when an existing review names a missing command. Reuse the controller's existing verification index, matching the applicable review context, before authorizing a rerun. Trial source or assertion lookup for gaps that require interpretation. A new selector call on every round is unproven overhead. Keep the proposed repair policy advisory while measuring this narrower pilot. This was one retrospective issue, one draw per arm, and two historical reviews of the same corrected tree. The experiment measures decisions, not production cost savings. [Per-case decisions, requests, receipt hashes and usage](retrieval-results.json)
