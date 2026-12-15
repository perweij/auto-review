# Shadow comparison for fix-issue acceptance

## Trial decision

**Keep the observer advisory.** The richer evidence packet stopped the proposed cycle-9 repair, but it also asked for more verification on an independently verified ready candidate. A production gate using that packet could trade one kind of unnecessary work for another.

| Saved review | Recorded decision and allocation | Shadow with saved findings and approved plan | Shadow with frozen rubric and named fixtures |
|---|---|---|---|
| Athena #232, initial repair origin | Changes requested, cycle 1 allocated | Repair | Repair |
| Athena #232, first cycle-9 candidate | Changes requested, no cycle allocated from this exact round | Repair | Owner decision, no implementation repair |
| auto-review #39, final review | Passed, zero cycles | End repairs | Verify, no implementation repair |

Both arms retained the demonstrated failed-source recovery defect on the early tree. They also classified two other findings as repairable. This trial did not independently reproduce those two. The initial cycle-9 assessor treated a title plus a heading-marked regulation as supported because it said the fixture used numbered headings. The actual AMSFS fixture has the operative rule in an ordinary numbered list item. The second assessor received the same findings plus the rubric and the exact candidate fixtures. It treated the heading form as an unresolved input-support question. This agrees with the earlier assessment on ending broad repairs. The earlier assessment's URI-only legacy compatibility question was absent from the saved round's findings, so the observer did not recover it.

On #39 both arms retained the successful test and backend-check results and found no implementation defect. The rubric arm wanted evidence for, among other things, JSON summary ordering, imported settings, the explicit sharing recipe, and the documentation. The saved packet mentioned aggregate passes and some covered behaviours. It did not include the focused assertions and source inspection available in the [independent control assessment](../bounded-acceptance-controls.md). The resulting verification stop was reasonable for the packet and unnecessary for the actual tree.

The [held-out retrieval trial](retrieval-trial.md) subsequently tested this gap on Athena #258. Both arms caught the real defect. Retrieval ended repairs on the verified tree and kept verification open at the earlier cutoff. The report distinguishes the historical comparisons from a deliberate omission of receipt summaries.

The six read-only Opus calls cost an estimated USD 1.12 in total. Each arm ran once per round with the same instructions and model. The second arm was chosen after observing the first result and added both the frozen contract and the two named Markdown fixtures for Athena. On #39 it added only the frozen contract. The results cannot attribute the difference to either addition independently, estimate historical savings, or certify every proposed disposition. The comparison ran against actual persisted issue rounds. It has not been evaluated prospectively on a new issue. The round IDs, packet bindings, per-observation routes, resource usage and assessment digests are in the [trial results](results.json).

## Observer

Use this observer on a persisted Owner session for an issue harness. It reads a review round after synthesis and compares its decision with a separate assessment under the bounded-acceptance rule. It can observe a running or paused session. All outputs go to stdout. The caller chooses where to retain them. It makes no provider calls, acquires no execution lock and performs no workflow or forge write.

## Run one comparison

Start with the Owner session referenced by the issue session's `owner` field. Export a packet, pin its round ID, and give the packet and the supplied instructions to an independent assessor. Keep the assessment in a separate file. A human or an authorized provider can supply it. The original reviewer verdict and blocking flags are omitted from the packet. Its narrative evidence can still suggest a verdict.

```bash
trial=docs/evaluations/bounded-acceptance
python3 "$trial/shadow.py" "$owner_session" > packet.json
round=$(jq -r '.round' packet.json)
cat "$trial/assess.txt" packet.json > assessment-input.txt
# After the assessor returns the JSON object in assessment.json
python3 "$trial/shadow.py" "$owner_session" --round "$round" \
  --assessment assessment.json > comparison.json
```

For a rubric and named fixtures, add the same `--contract path/to/contract.md` and repeated `--source path/in/candidate.md` options to both commands. The observer reads fixtures from the reviewed Git tree even if the working copy has moved. The rubric is evaluation input. The verified historical plan remains the authority for checking clause citations. Use the same evidence selection across candidate comparisons. Apply existing provider and quota limits if using a paid assessor.

The comparison binds the assessment to the packet, including the reviewed tree, base, plan, round and evidence. It checks that every recorded observation is routed, a requirement cites the approved wording, and a regression identifies a baseline witness. The assessor judges whether the witness supports the conclusion. These structural checks alone cannot validate a claim about an input format. Re-export if the round's projection changes. Repeating the comparison after the controller allocates a cycle can reveal that decision without re-assessing an unchanged packet.

`recorded_assessment` is the projected synthesis decision. `allocated_cycles` reports only allocations whose origin is this exact round. An empty list means no such allocation had been recorded at observation time. `proposed_action` is the shadow decision. `repair_now` lists the specific findings that would justify a repair independently of open product questions. All other dispositions remain visible. `end_repairs` means the supplied evidence supports ending implementation repairs. PR authoring, deployment acceptance and publication have their own proof requirements.

Run the observer's regression tests from the repository root.

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s docs/evaluations/bounded-acceptance
```
