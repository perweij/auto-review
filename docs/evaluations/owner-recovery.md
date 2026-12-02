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
