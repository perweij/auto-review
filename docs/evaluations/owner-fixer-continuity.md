# Owner fixer conversation pilot

Two saved Ledger tasks were replayed in disposable Git repositories using the Codex and Claude CLIs. Each arm started with a real fixer turn. The runner checked that the edit to the target file matched the same expected bytes before handing the second turn its repair request. Each task and provider combination ran once per arm.

The full handoff supplied the repair request, task description and current source file. The compact handoff supplied the repair request and identified the target file. The resumed arm used that same compact handoff with the first turn’s session ID. The two fresh arms started the second turn in an ephemeral session.

| Task | Model | Handoff | Uncached input | Cache reads | Output | Provider seconds | Target reads on turn 2 | Checks |
|---|---|---|---:|---:|---:|---:|---:|---:|
| list-limit | Claude Haiku | full | 32,195 | 297,502 | 4,572 | 31.6 | 3 | 7/7 |
| list-limit | Claude Haiku | compact | 30,858 | 371,020 | 4,278 | 33.2 | 1 | 7/7 |
| list-limit | Claude Haiku | resume | 16,762 | 152,146 | 2,184 | 18.5 | 1 | 7/7 |
| list-limit | GPT-6 Luna | full | 19,137 | 140,416 | 1,495 | 43.8 | 1 | 7/7 |
| list-limit | GPT-6 Luna | compact | 9,077 | 114,304 | 901 | 34.2 | 1 | 7/7 |
| list-limit | GPT-6 Luna | resume | 16,156 | 111,104 | 1,127 | 34.7 | 2 | 7/7 |
| category-case | Claude Haiku | full | 30,178 | 246,917 | 2,519 | 25.7 | 2 | 8/8 |
| category-case | Claude Haiku | compact | 28,704 | 185,796 | 2,731 | 24.3 | 1 | 8/8 |
| category-case | Claude Haiku | resume | 19,109 | 233,839 | 3,082 | 26.6 | 1 | 8/8 |
| category-case | GPT-6 Luna | full | 9,721 | 130,688 | 835 | 30.4 | 2 | 8/8 |
| category-case | GPT-6 Luna | compact | 6,017 | 100,864 | 687 | 26.1 | 1 | 8/8 |
| category-case | GPT-6 Luna | resume | 6,940 | 117,760 | 683 | 28.1 | 2 | 8/8 |

Counts include both turns. Resumed CLI totals were cumulative. Uncached input includes cache creation. Provider time excludes the independent checks. Target reads count explicit Read calls and shell commands naming the changed file and a common text reader. This is a proxy for repeated inspection, and omits indirect reads by tests or scripts. Checks covered the saved task’s acceptance criteria, original tests and regression suite. All twelve arms passed on the first repair.

Both models used fewer uncached input tokens with continuity than with the full fresh handoff. Claude used the fewest with continuity on both tasks. Codex used the fewest with the compact fresh handoff on both. These were short CLI replays with controlled handoffs and shared cache conditions. The sample supports testing on longer Owner rounds before drawing conclusions about cost or defect rates.
