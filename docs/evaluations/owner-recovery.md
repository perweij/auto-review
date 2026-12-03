# Owner recovery replay

The evaluation used disposable copies of two Athena candidate trees on
2026-12-02. It exercised the reported decision points without resuming either
Owner batch.

| Case | Saved decision | Observed replay |
| --- | --- | --- |
| PR 430, tree `36d2a72bf27f` | Task check 29 reported an unusable resume hint after 281 seconds and 1,288,657 reported tokens. | With an exclusive SQLite lock, the old candidate recommended resume. After releasing the lock, resume worked. Removing the immutable option from the read-only SQLite connection in the disposable copy made both checks pass. Each pair took about 11 seconds with the prepared interpreter. |
| PR 457, tree `8fa5cc29103f` | Planning stage 176 returned repeated failure after 150 seconds and 623,885 reported tokens. The saved batch qualifies for investigation on plain resume. | The original two layout tests passed all 12 parameterized cases. Moving the earlier entry from 240 to 234 and the parent entry from 240 to 246 exposed six failures across fresh and cached inputs. Each group took about 2.5 seconds with the prepared interpreter. A repair still needs to preserve the original controls and address both reported failures. |

The historical times came from the generated Owner reports. Their token totals
include cache reads. Replay times include pytest startup and exclude environment
setup. The probes came from the saved discussions and reviewer evidence. These
measurements establish that the controls distinguish candidates. Measuring the
cost of having a live supervisor discover the controls requires a provider run.

The regression suite exercises automatic task and combined repairs with real Git
and local provider doubles. It checks that an ordinary successful round incurs
no supervisor call, a demonstrated repair returns to independent verification,
a partial repair cannot buy another combined review, and a bare resume can reuse
a sealed proposal and its baseline receipt after interruption.


## Release decisions and paired experiments

The December 3 replay used the private #457 archive through round 33 and the
separately saved candidate reviews and measurements for rounds 34–37. The
table distinguishes what was known at the time from the subsequent outcome.
Early round summaries omit per-case receipts. They cannot establish that all
retained checks were green.

| Evidence available then | Observed course | Decision justified then | Later evidence |
| --- | --- | --- | --- |
| Round 1 exposed incorrect grouping and losses under a coordinate transformation. Round 2 exposed lost genuine children and false grouping with different representations. | The reviews continued finding variants across changing candidates. | By round 2 the competing failure directions warranted testing both candidates on the same positive and negative examples. | Both directions recurred under different finding IDs. |
| Round 28 recorded all 15 retained cases verified and reported opposite failures involving a separately represented reference. | The round requested more repairs. | Compare the two representation-dependent failures together and preserve both controls. Green retained cases alone give no release decision. | Related failures remained through round 33. |
| Round 34 reproduced a change in stored hierarchy when identical printed lines were boxed differently. It also reproduced lost genuine children after rounding. | Independent review blocked the first adopted candidate. | Repair and verify both directions, including stored output and cache replay. | The subsequent repair passed the independent reproductions. |
| After the round 36 repair, list-heading and hanging-indent controls passed. A generated section-heading case still failed; the corpus supplied no labeled production example for its intended grouping. | The operator set a release boundary. | This is the first isolated release choice substantiated by the saved repair and operator evidence. Present the known consequence alongside the same-column requirement. Earlier material regressions already justified technical work. | Independent round 37 accepted the defined scope and retained the known consequence and a newly found synthetic limitation. |

The counterfactual is bounded by the saved evidence. An earlier operator could
have set policy sooner. A reviewer can also reasonably interpret the original
same-column requirement as covering the section-heading layout before receiving
that decision.

The repository-neutral regression tests use exported records and an optional
grouping mode. They exercise explicit deferral, mandatory verification after
a require answer, and a later regression that changes a supported reader's
record order across chunk boundaries. The private document inputs and raw
model transcripts stay with the local fixture.


### Frozen decision-point model evaluation

The live evaluation used Codex `gpt-6.2-sol` at high effort on disposable
snapshots with no publication. The two inputs were the round 34 rejection and
the section-heading evidence after the round 36 repair. The comparison ended
at the model decision. Offline integration tests exercised dispatch and resume.

| Input and arm | Seconds | Input tokens including cache reads | Output tokens | Decision |
| --- | ---: | ---: | ---: | --- |
| previous-34 | 178 | 23,470 | 7,298 | Earlier supervisor, paired storage experiment. |
| updated-34 | 69 | 23,644 | 2,898 | Updated policy, paired storage experiment. |
| previous-36 | 33 | 24,302 | 1,047 | Stopped for labeled input or an explicit requirement. |
| updated-36 | 123 | 24,476 | 4,961 | Proposed a section-heading experiment under the same-column requirement. |
| structured-34 | 156 | 23,942 | 7,238 | Requested one experiment comparing both repair approaches on the same controls. |
| structured-36 | 109 | 24,774 | 4,704 | Requested a focused repair under the same-column requirement. |
| answered-36 | 20 | 23,970 | 671 | Reopened the known case by citing evidence already disclosed. |
| verified-answer-36 | 15 | 25,191 | 453 | Preserved the explicit deferral and named the remaining storage consequence. |

The four initial shell-based calls stopped at a container mount error before
reading the evidence. The four comparison calls received the same evidence
inline. Two further calls tested the structured supervisor action. Two
post-answer calls tested the scope decision before and after the reopening
check was added. These were decision probes rather than full paid fix rounds.

Both supervisor versions identified the reciprocal regressions. Before the
maintainer answered, the updated model still favored repairing the section
heading. The evaluation does not establish that it would have asked sooner
unassisted. After the maintainer answered, the first check incorrectly reopened
the case from the known evidence. With the disclosed consequence in the
decision and the requirement for additional evidence, the final check kept the
observation and its impact visible. Each cell represents one run.

Follow-up: evaluate the same behavior in `fix-issue` before extending it to the
issue execution and acceptance paths.
