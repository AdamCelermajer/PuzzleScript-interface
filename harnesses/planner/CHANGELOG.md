# Planner versions

One line per version: what changed, where its code is now, and the runs that used it.

| Date | Version | What changed | Code | Runs |
|---|---|---|---|---|
| 26 Nov | oc_planner | OpenCode baseline + `check` and `plan` tools on the player's rules.py; plan = breadth-first search | git `01e61e1` (`frameworks/oc_planner`, `frameworks/lean/rules_worker.py`) | `output/oc_planner/20261126-B-planner-deepinfra` |
| 29 Nov | planner on lean-loop | our own loop; rules.py checked automatically after every change (post hook); a summary at each new level; picture size note | `archive/planner-lean-20261201/`, `archive/planner-20261201/` | `output/planner/20261129-lean-loop-*` |
| 1 Dec | planner_loop | the 29 Nov setup as one harness; facts-only level summary; render scale 28 | `archive/planner-loop-20261203/` | `output/planner_loop/20261202-qwen-modal-r*` |
| 2 Dec | planner_loop | the summary may use tools (do refused); no-planning prompt line; on lean-loop and OpenCode (after-tool plugin) | `archive/planner-loop-20261203/` | `output/planner_loop/20261202-react-vs-opencode-*` |
| 3 Dec | planner_loop | plan as A* with an optional `h(board)` (h = 0: uniform cost, same plan lengths) | `archive/planner-loop-20261203/` | none |
| 3 Dec | planner_check | experiment: post hook against check_tool (renamed tools), and the 26 Nov setup plus level summaries | `archive/planner-check-20261203/` | `output/planner_check/20261203-planner-check-*` |
| 3 Dec | planner | the 26 Nov planner (breadth-first search, check tool, no summary, no hook) with the tools renamed (do_tool, check_tool, planner_tool), the planner_tool description "Returns the actions to play with do_tool, in order", and the stricter last paragraph | `harnesses/planner/` before 7 Dec | none |
| 7 Dec | **planner (current)** | the system prompt approved on 3 Dec replaces the rule-file paragraph and the stricter last paragraph: learning the rules is the job, the three tools, rules.py, a four-step way of playing, no routes in the thinking | `harnesses/planner/` | none yet |

Kept for later, in `archive/planner-loop-20261203/`: the post-hook check, the level summaries and the A* plan.
