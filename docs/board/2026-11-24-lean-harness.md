---
title: "Lean harness for Qwen: tools the harness runs, compact state, thinking cap"
status: in-progress
order: 5
threads: [token-cut]
links:
  - "Token cut (12 Nov) | docs/board/2026-11-12-token-cut.md"
  - "Lean framework | frameworks/lean/framework.py"
  - "Lean harness | harnesses/lean.py"
  - "Stage 1 report script | scripts/lean_stage1_report.py"
  - "Step 0 probe script | scripts/lean_stream_probe.py"
  - "Hybrid framework (rule and goal languages) | frameworks/hybrid/README.md"
  - "Hybrid report script | scripts/hybrid_report.py"
  - "Hybrid offline tests | scripts/hybrid_offline.py"
  - "Random-walk recorder (held-out test) | scripts/hybrid_random_walk.py"
  - "Older evidence (lean design, limit, tools, tests) | docs/notes/2026-11-24-lean-harness-evidence.md"
runs: [output/hybrid/modality1, output/hybrid/modality2, output/hybrid/icecrates1, output/hybrid/knightoban1, output/hybrid/noqwen-modality, output/hybrid/noqwen-icecrates, output/hybrid/noqwen-knightoban, output/hybrid/heldout-noqwen-alternatey, output/hybrid/heldout-noqwen-okosban, output/hybrid/heldout-noqwen-side_painting, output/hybrid/heldout-noqwen-stalemate_yourself, output/lean/stage1b/Ap1, output/lean/stage1b/Ap2, output/lean/stage1b/Ap3, output/lean/stage1/A1, output/lean/stage1/A2, output/lean/stage1/A3, output/lean/stage1/B1, output/lean/stage1/B2, output/lean/stage1/C1, output/lean/stage1/D1]
---
## Question
Can Qwen 3.8-27B keep its levels with much less thinking, if the harness hands it everything a program can do?

The goal (Adam, 24 Nov): the harness gives Qwen enough that it does not *need* long thinking, so its thinking drops on its own, with no cap. The cap stays as a backstop and as a comparison condition. Adam's rule: a reply that thinks more than 15,000 tokens ends the run as a FAIL.

## Current answer
**Hybrid (25 Nov): with a program as the player, the games get solved, but Qwen's answers barely helped.** A deterministic controller learns rules in a small general rule language and plans; Qwen is asked only for goals and surprises (section Hybrid below).
- Modality 4/4 in 352 and 398 moves, IceCrates 6/6 in 231, Knightoban 0/6 (outside the rule language). The plain OpenCode reference had 2 levels in 197 moves, $0.81, 3 hours; this round cost $0.23 in all.
- 12 of the 14 solved levels were won by the controller's exploration, 1 by a plan with Qwen's goal and 1 with a goal made by code.
- On Knightoban Qwen named the right goal in its first call, but the rule language cannot play that game.
- Qwen still thinks long on the small questions: 16 calls, median 10,859 thinking tokens, max 19,142, 4 over 15k (logged and dropped).

**Controls (25 Nov, free): Qwen added nothing, and the rule language is fitted to the development games.**
- Without Qwen (goals made by code): Modality 4/4 in 352 moves, IceCrates 6/6 in 208, Knightoban 0/6. Each run took seconds.
- modality1 (9 Qwen calls, $0.13, 39 min) played exactly the same 352 moves as the run without Qwen. In modality2 and icecrates1, a wrong Qwen goal that was never refuted kept code from proposing its own goals: 46 and 23 more moves.
- 4 held-out games drawn by name: no level solved without Qwen. The controller stopped after 7–13 of 800 moves in each.
- The induction on 300-move random walks predicts 94.5% / 96.2% / 83.5% of moves on the development games, but 91.1% / 46.0% / 33.4% / 1.8% on the held-out ones.

**Arm A' (rules optional) is a no-go too.** All 3 runs FAIL on the 15k rule, at replies 3, 8 and 5, after 8–17 moves, with no level ($0.17).

The hypothesis was that demanding the game as a rule file triggers the long replies. Arm A' did not test it cleanly:
- the prompt only offered `rules.py`, but every run wrote one anyway, at reply 2, 4 and 3;
- two runs read the board as a sliding number puzzle, even with the picture: a swap rule and a `won()` for a sorted board, the planner stopping at its limit, then the sort planned by hand;
- the third treated the player's floor-dependent number as a "value" that rises with moves.

Next suggested step: no rule file at all (below).

**Stage 1 is a no-go.** It ran Modality level 1 on Chutes, 7 runs, $0.80 in total.

| Arm | Result |
|---|---|
| A (all tools, picture, no cap) | 3 of 3 runs FAIL on the 15k rule, at replies 6, 9 and 6, after 10–19 moves. No level. |
| B (4k cap) | The cap held in every reply (max 4,003 tokens), but no level: one run ran out of time after 94 moves, the other went idle after 39. |
| C (no picture) | FAIL at reply 3. |
| D (the old OpenCode baseline, same day, same provider) | Level 1 solved at move 41: 65 calls, median 219 and max 3,780 thinking tokens per call, 45k completion tokens, $0.14. |

What went wrong:
- With the picture, the lean harness starts cheap: replies 1–2 thought 139–1,683 tokens, against 14k by reply 2 in the smoke run. None of A1–A3 fell into the number-puzzle reading; C1, the same code without the picture, did.
- The FAILs are the top of a ramp, not spikes (corrected after the independent reading, `fail-readings.md`): the reply before each FAIL already thought 5,000–14,000 tokens. In all six runs that wrote a `rules.py`, thinking jumped at that reply: under 4,400 tokens before it, a median of about 10,000 from it on. The floor-dependent tile number or the first crate push decides only which reply tips over.
- Two patterns: a surprise answered with rule, goal, code and the next batch at once (A1, A2, A3, A'2), and a guessed "sorted board" goal planned by hand after the planner's "no plan within the limit" (C1, A'1, A'3).
- The old harness saw the same events, made the same wrong guesses, and dropped each one at the next single move: 2,138 tokens in the call that thought about its first grey step, at most 3,780 around its first crate push. It wrote no script and no rule file; its 15 shell calls only read the picture, `ls` or `wc`. It kept the hidden floor in plain-prose notes ("House displays 5/6/7 = house + underlying tile").
- So the best-supported cause is the rule file and its tools (demanded or offered), not the encoding itself. It was never tested cleanly: C1 went long with no file on disk, under the demand alone.

So this bundle (the tools, the compact state, the reply format) does not yet make Qwen's thinking drop by itself. Stage 2 has not started.

## Evidence
### Hybrid controls: without Qwen, and held-out games (25 Nov, free)
Same settings as the paid runs (800 moves, 90-minute limit), with `--no-qwen`: goals made by code only, no model call. Code unchanged since 0bf1b39.

**Development games, with and without Qwen:**

| Game | With Qwen (paid) | Without Qwen | Levels without Qwen won by |
|---|---|---|---|
| Modality | modality1 4/4 in 352 moves (39 min, $0.13); modality2 4/4 in 398 (4 min, $0.015) | 4/4 in 352 (8 s) | L1, L2 exploration; L3, L4 plan with a code goal (crate on target) |
| IceCrates | 6/6 in 231 (10 min, $0.030) | 6/6 in 208 (10 s) | L1, L6 exploration; L2–L5 plan with a code goal (player on the goal tile) |
| Knightoban | 0/6, stopped at move 29 | 0/6, stopped at move 29 | – |

- **modality1 and the run without Qwen are the same 352 moves, action for action:** the controller is deterministic, and Qwen's one useful goal ("every 8 on 0") gave the same plan as the code's ("every 3 on 0").
- modality2 leaves that path at move 107, icecrates1 at move 20. Qwen's goal ("no 5 left"; "player on tile 8", an inner wall) could never hold and was never refuted. So it stayed the active goal, code never proposed its own, and exploration had to stumble on every win: 46 and 23 more moves.

**Held-out games.** All 86 games whose actions are exactly moves + undo, excluding the three development games, were candidates. The control sets were read from one RESET through the ARC API (no frame kept), and 4 were drawn by name with seed 20261125 (`output/hybrid/heldout-choice.json`). Their scripts stayed unopened.

| Game | Levels | Moves used | End | Induction on a 300-move random walk (right / scored) | Moves unexplained (walk) |
|---|---|---|---|---|---|
| alternatey | 0/3 | 7 | stopped itself | 1.8% (5 / 284) | 81 |
| okosban | 0/11 | 9 | stopped itself | 91.1% (216 / 237) | 0 |
| side_painting | 0/8 | 13 | stopped itself | 46.0% (136 / 296) | 40 |
| stalemate_yourself | 0/7 | 13 | stopped itself | 33.4% (97 / 290) | 39 |
| *same walk on Modality / IceCrates / Knightoban* | | | | *94.5% / 96.2% / 83.5%* | |

The walks (`scripts/hybrid_random_walk.py`) play random actions, so the data does not depend on the controller. On the controller's own 7–13 moves the rate is 0–50% (too few moves to read).

**Why the held-out runs stop** (read from the recorded moves, not fixed, so the games stay held out):
- **alternatey:** one move changes most of the board, so locality fails and no agent is found.
- **okosban:** left and right were blocked on the first try. The controller tries each action only once, so they never get a direction, and exploration ends.
- **side_painting, stalemate_yourself:** the agent shows another picture on another tile. Directions are voted only by its main picture, so left gets none and right is read as an undo.

No held-out game solved a level, so the paid held-out Qwen run was not made (Adam's condition).

### Hybrid: a deterministic player that asks Qwen small questions (25 Nov, Adam's go, $0.23)
**The idea (Adam):** a program plays and learns the game, close to Shen's LIVE, and calls Qwen only for what it cannot work out: the goal, and hypotheses when its rules break. `frameworks/hybrid/` (README: both languages), harness `hybrid` (the lean harness's calls, unchanged). Commit 365ccb9.

**Rule language** (the built-in assumptions; no game knowledge):
- One agent moves with the move actions, each with a fixed direction. A step back that equals an undo is tested (perpendicular step, then the action).
- Movers stand on floors. Tile = floor, or (mover, floor) through a learned appearance table. The floor under a mover is remembered (this handles the target hidden under the player).
- A move changes only cells on the agent's line. Its effect: movers advance or vanish (`[[0,1],[1,2]]` = push), floors change.
- The effect depends on the window: the agent's floor, plus the mover and floor of the next 3 cells. The four directions share rules.
- Slides repeat until blocked. Tiles that change in place off the line are one animated tile. Undo and RESET are learned.
- The learner is a decision tree, always split on the cell ahead and the agent's floor. A pair it never met is a guess, and a guess onto a tile never walked on is "blocked".

**Goal language:** `all_on`, `all_covered`, `some_on`, `none_left` over tile numbers. A goal is refuted when it holds on a board where the level went on.

**Loop:** try new actions → ask Qwen for a goal → plan (only rule-backed steps; else guessed steps cost 4) and play until the first wrong prediction → else walk to the nearest window never tried → else RESET or next goal. If Qwen gives no usable goal, code proposes goals of the same language from rare floors; each goal records its source.

**Offline (free; `scripts/hybrid_offline.py`, the 5 Nov runs, read-only):**

| Test | Modality r1 / r2 | IceCrates r3 / r4 | Knightoban r5 / r6 |
|---|---|---|---|
| Online: fit on the moves before, predict the next board (right / scored) | 95.8% / 97.2% | 96.4% / 92.7% | 78.5% / 84.8% |
| Fit on the first half, predict the second half | 94.4% / 100% | 100% / 99.5% | 80.2% / 93.4% |

- Modality, fit on run 1 and predict run 2: 98.8% (569/576).
- **Planner gate:** with rules induced from either Modality run and the right goal, plans from each level's first board, using only rule-backed steps, are **6 / 33 / 66 / 158 moves**. They searched 15 / 92 / 501 / 5,406 boards, the same counts as the hand-written correct rules. With guessed steps allowed, the planner finds wrong shortcuts for levels 3 and 4: 8 and 12 moves with run 1's rules, 48 and 18 with run 2's.
- IceCrates (run 4): learned water animation, sliding and the crate filling the water. 409 of 410 moves explained. Knightoban: 50 moves unexplained (ACTION5 selection, knight jumps).
- Fake-model loop on my own service (ports 3743/8200): Modality 4/4 in 352 moves; IceCrates with code-made goals 6/6 in 208; Knightoban stuck at move 29.

**Paid runs** (Chutes only, effort xhigh, no cap, 800 moves, 90-minute limit; report: `scripts/hybrid_report.py`):

| Run | Levels | Moves | Qwen calls | Thinking per call: median / p90 / max | 15k FAILs | Completion tokens per solved level | Wall | Cost | How the levels were won |
|---|---|---|---|---|---|---|---|---|---|
| modality1 | 4/4 | 352 | 9 (all goal) | 14,235 / 18,368 / 19,142 | 3 | 27,080 | 39 min | $0.134 | L1, L2 exploration; L3 plan, Qwen goal; L4 plan, code goal |
| modality2 | 4/4 | 398 | 1 (goal) | 11,777 | 0 | 2,950 | 4 min | $0.015 | all by exploration |
| icecrates1 | 6/6 | 231 | 2 (goal, surprise) | 11,821 / 13,676 / 14,140 | 0 | 3,998 | 10 min | $0.030 | all by exploration |
| knightoban1 | 0/6 | 29 | 4 (3 goal, 1 surprise) | 8,089 / 15,432 / 18,383 | 1 | – | 18 min | $0.049 | stopped itself after 29 moves (`controller_stuck`) |
| plain1 (reference) | 2/4 | 197 | 221 | 31 / 1,637 / 8,811 | 0 | 22,175 to level 1 | 3 h | $0.81 | – |

The 5 Nov OpenCode runs (vLLM, the whole game) reached Modality 4/4 in 467 and 602 moves, IceCrates 3/6 and 6/6, Knightoban 0/6 and 2/6.

**What Qwen was asked, and its answers:**
- **Goal calls (14).** Each held the board as numbers, the picture and what the program had found out: the player's tiles and their floors, pushable things, floors, tiles not yet walked on, goals already ruled out. The answer was JSON, at most 3 candidates.
  - Of the 11 answered, 4 named the real goal: 3 in modality1, after the program knew the crate was pushable, and Knightoban's first call ("every 3 on 4", its third candidate). The planner had no plan for it, because the controller cannot push crates in Knightoban.
  - The first answers were player-on-a-floor guesses (refuted by code), "no player left" (read as leaving the board) and "player on tile 8" in IceCrates (an inner wall; the goal is tile 5).
  - The early legend line "tiles never seen to move or be walked on: 0, 1, 3, 4" was read as "walls".
- **Surprise calls (2).** IceCrates: one rule was kept, because a refit predicted one more recorded move (56 → 57). It is an odd rule, so the acceptance test is too weak. Knightoban: dropped at 18,383 tokens.
- **Thinking:** 16 calls, median 10,859, p90 18,278, max 19,142. 4 FAILs (25%), all logged and dropped, and every run went on.

**Reading:**
- **The controller did the playing, and it is strong on these games.** Rule induction from the moves alone predicts 92.7–100% of held-out moves on Modality and IceCrates, and its plans are optimal.
- **Exploration alone wins Modality and IceCrates.** Each level has one crate and few targets, so "try every new window" lands the crate on the target. 12 of 14 levels were won without any goal. These games therefore barely test what Qwen adds.
- **A small question did not mean short thinking.** The goal question ("what ends this level?") is the hard part of the game, and Qwen thought 4–19k tokens on it, often wrongly. Per move, thinking fell a lot: 30–307 tokens per move on Modality, against 563 for plain1, because calls are rare.
- **Knightoban is outside the rule language** (selection mode, knight jumps). Qwen had named the right goal, and the controller stopped after 29 of 800 moves.
- **How general:** I read the three games' scripts before designing the language. The one-cell effects tried for slides (including "a pushed thing vanishes and the floor changes") and the rare-floor goal fallback were shaped by these games, and every result here is on these development games.
- The `--thinking-cap 4k` switch is passed through to the lean harness, but this round did not use it.

**Weak points seen:**
- The first goal call comes too early (move 5–13) with a misleading legend.
- A goal that can never hold ("no player left") is never refuted.
- The surprise test keeps over-fitted rules.
- The controller gives up instead of exploring at random.

Outputs: `adam_project/lean-harness-runs-20261124/hybrid/` (the 4 runs, the report and the offline results).

### Round 4, part 1: with the plan handed to it, does Qwen play it briefly? (24 Nov, 6 calls, $0.088)
A diagnostic only: those rules never ship. `scripts/lean_plan_probe.py` replays the recorded 5 Nov moves (read-only, from the main checkout) to the start of level 3 and of level 4. It checks every board against the recording: 96 and 216 moves matched exactly. It then loads the correct test-data rules (comments stripped, so nothing names the game), and the lean state message carries:
- the check: 89 and 207 moves predicted, 0 wrong;
- the planner's plan: 66 moves (501 boards searched) and 158 moves (5,406 boards).

One Qwen call per state, 3 times each, the lean prompt (rules required), Chutes, 15k rule on. Output: `output/lean/probe-plan-20261124/`.

| State | Call | Thinking tokens | Answer |
|---|---|---|---|
| Level 3 start | 1 | 9,197 | PLAN |
| Level 3 start | 2 | 20,695 | FAIL: cut by the chunk counter, no answer |
| Level 3 start | 3 | 18,323 | FAIL: ended by itself with PLAN, but over 15k, so not played |
| Level 4 start | 1 | 5,682 | PLAN |
| Level 4 start | 2 | 4,221 | PLAN |
| Level 4 start | 3 | 10,784 | PLAN |

**Reading:**
- Qwen takes the plan every time it answers: 5 of 5 answers are `<act>PLAN</act>`, with notes that restate the rules correctly.
- It does not think briefly. Before accepting, it re-traces the plan by hand against the rules, push by push. Its worry is the plan's length ("158 moves seems long for what looks like a simple push", "158 moves is expensive if it's wrong"), and at level 3 whether its push rule is right ("I don't have the log at hand").
- Median 9,990 tokens; 2 of the 3 level-3 calls went over 15k.
- So the tool premise holds only half-way in this format. A correct plan is accepted, but checking it by hand costs 4–20k tokens. These are single calls with rules Qwen did not write in this conversation, which invites the doubt.

### Round 4, part 2: the old OpenCode harness built up one change at a time (`lean_oc`, 24 Nov)
The two arms:
- **plain:** the agentic OpenCode baseline, unchanged.
- **solver:** the same, plus `board.json` and `moves.json` files, and the agent's own `solve.py` re-run at new levels and surprises, with the output in the next observation.

Settings: Modality with `--stop-after-levels 3`, Chutes, the 15k rule on, a 3-hour wall limit, a $3 round stop. Table from `scripts/lean_stage1_report.py`, which reads OpenRouter's usage and generation records. The Opus session crashed while stopping solver2, so this section was written by the parent session.

| Run | Levels | Moves | Calls | Thinking per call: median / p90 / max | Thinking per move | 15k FAIL | Completion tokens to the level-1 solve | Cost | End |
|---|---|---|---|---|---|---|---|---|---|
| plain1 | 2 | 197 | 221 | 31 / 1,637 / 8,811 | 563 | none | 22,175 | $0.81 | wall limit (3 h) |
| plain2 | 1 | 43 | 58 | 248 / 2,377 / 18,084 | 1,440 | at call 58 | 10,082 | $0.13 | thinking_over_15k |
| solver1 | 0 | 15 | 21 | 249 / 3,417 / 4,970 | – | none | – | $0.04 | aborted early, rerun as solver1b |
| solver1b | 1 | 132 | 150 | 63 / 5,098 / 14,842 | 1,607 | none (14,842) | 197,174 | $0.83 | wall limit (3 h) |
| solver2 | 1 | 181 | 200 | 38 / 2,613 / 8,565 | – | none | 23,369 | $0.84 | stopped by hand 8 min past the wall limit, near the $ stop |

The round cost $2.65 for the runs, plus $0.09 for the plan probe.

**Reading:**
- **No run reached level 3**, so the level-3/4 starts where the old runs thought most were never tested. The provider's speed is the binding limit: about 200 moves in 3 hours.
- **The solver addition did not help.** solver1b needed 197k completion tokens to reach level 1, against 10–22k for plain.
- **The model's "solve.py" was a board printer,** not a search. It printed `ACTION1 None -> None` per move, so re-running it gave the model nothing (see `solver_runs.jsonl`).
- **The plain old harness is still the best arm here.** It reached 2 levels with a median of 31 thinking tokens per call. One of its two runs also hit the 15k rule.
- **The outputs are copied** to `adam_project/lean-harness-runs-20261124/stage3/`.

### Arm A': rules optional (24 Nov, Adam's go)
**Hypothesis:** demanding the game as a rule file triggers the long replies. D1 kept prose notes and thought little at the same moments.

**Change** (general, behind a switch): `--rules optional`, now the default.
- Notes are the memory. `rules.py` is offered as optional, and no prompt line asks for it.
- The checker, the planner and the stop at a wrong prediction work only once a loadable `rules.py` with `won()` exists. Until then, the state message shows no rule-file, rule-check or planner section.
- `--rules required` gives exactly the Stage 1 system prompt (checked text for text, 4 tool variants) and state message.
- Also new: the 15k cut now counts thinking chunks as well as characters ("How the limit and the cap are enforced", in docs/notes/2026-11-24-lean-harness-evidence.md).

**Runs:** the Stage 1 settings (Modality level 1, 800 moves shown, 60 replies, 90 minutes, effort xhigh, Chutes, no cap, 15k rule on), with `--rules optional`, 3 runs, at most 2 at a time. Hard stop $2.

| Run | Levels | Moves | Replies | Thinking per reply: median / p90 / max | 15k fails | Completion tokens to the solve | Cost | End |
|---|---|---|---|---|---|---|---|---|
| A'1 | 0 | 9 | 3 | 8,893 / 19,003 / 21,531 | reply 3 (21,531; chunk cut) | not solved (31,891 in all) | $0.0397 | thinking_over_15k |
| A'2 | 0 | 17 | 8 | 8,252 / 12,905 / 16,529 | reply 8 (16,529; ended by itself) | not solved (63,147 in all) | $0.0788 | thinking_over_15k |
| A'3 | 0 | 8 | 5 | 6,430 / 15,805 / 21,714 | reply 5 (21,714; chunk cut) | not solved (39,450 in all) | $0.0491 | thinking_over_15k |
| D1 (reference, Stage 1) | 1 | 41 | 65 calls | 219 / 2,063 / 3,780 | none | 45,064 | $0.1376 | level_target_reached |

Total for A': **$0.1676**, all from Chutes (`output/lean/stage1b/report.json`). All counts are the server's or OpenRouter's billed `reasoning_tokens`.

**Gate:** pass needed no 15k FAIL in at least 2 of 3 runs and level 1 solved in at least 2 of 3. Got 3 FAILs in 3 and no level: **fail**. So the level-3 run was not started.

**The chunk cut fired twice (A'1, A'3), at 7,111 chunks**, as calibrated. OpenRouter then billed 21,531 and 21,714 thinking tokens. About 18–19k had streamed by the cut (an estimate from 0.38 chunks per token), so roughly 2,800 tokens ran on after it before the cancellation reached Chutes. That saved only about 1,300–1,500 tokens against the 23,000 belt.

**Each FAIL, from its `why.md` and its thinking:**
- **A'1 (reply 3, at move 9).**
  - Its notes: "tile 5 is the active tile; each action swaps it with a neighbor"; goal guess "sort board row-major ascending".
  - It wrote a swap `step()` and a `won()` for the exact sorted board at reply 2. The planner reported "no plan of 19 moves or fewer (the search stopped at 100,000 boards)".
  - The FAIL reply then planned the whole sort by hand ("use the cursor to push tiles… let me redo the whole thing carefully"), board by board.
- **A'3 (reply 5, at move 8).**
  - Its notes: "L1 5x3 15-puzzle, blank=5"; goal guess "sorted rows".
  - Its `won()` was a sub-goal (top row sorted), and the planner hit the same limit at 19 moves.
  - The FAIL reply hand-planned the sort, with slips it caught itself ("I keep slipping. Let me just trust the step-by-step… retrace all 16 moves, writing the full board each time").
- **A'2 (reply 8, at move 17).**
  - It read the player's number (5/6/7 by floor) as a "value" that rises when it moves west, with walls at odd cells. Its `won()` was "player on (0,0) with value 8 or more", and the planner had found a 5-move plan.
  - Move 17 (stepping onto grey gave 6, not the predicted 7) was a surprise. The FAIL reply weighed "the value depends on the column" against "on the distance from the corner", and planned sweeps of moves to test them.

**What this says:**
- **Offering the rule file was enough for Qwen to write one, fast:** at replies 2–4, before it knew the mechanics. Once it had a `won()`, the planner's report ("no plan within the limit") sent it back to planning by hand.
- **The picture did not prevent the number-puzzle reading:** 2 of 3 A' runs fell into it, against 0 of 3 in Stage 1's arm A. One difference: optional mode dropped Stage 1's sentences "try the actions first" and "add `won()` only when you have evidence for a goal", because they mention rules. Those sentences may have protected arm A from guessing a goal too early.
- **The hypothesis is still open.** These runs had a rule file. A clean test is a run with no rule file at all, which is what D1 had.

### Stage 1 (24 Nov, Adam's go)
Modality, level 1 only, 800 moves shown, at most 60 replies and 90 minutes per run, effort xhigh, OpenRouter pinned to Chutes, no fallbacks. The 15k rule was on for every lean run. The runs used my own copy of the game service (ports 3643/8100), at most 2 at a time. Spending was checked after every run (hard stop $5).

| Run | Arm | Levels | Moves | Replies | Thinking per reply: median / p90 / max | 15k fails | Completion tokens to the solve | Cost | End |
|---|---|---|---|---|---|---|---|---|---|
| A1 | tools, picture, no cap | 0 | 19 | 9 | 8,573 / 14,392 / 21,626 | reply 9 (21,626) | not solved (80,071 in all) | $0.0999 | thinking_over_15k |
| A2 | tools, picture, no cap | 0 | 15 | 6 | 5,622 / 18,435 / 22,832 | reply 6 (22,832) | not solved (53,227 in all) | $0.0664 | thinking_over_15k |
| A3 | tools, picture, no cap | 0 | 10 | 6 | 4,271 / 12,594 / 15,562 | reply 6 (15,562) | not solved (37,111 in all) | $0.0464 | thinking_over_15k |
| B1 | as A, 4k cap | 0 | 94 | 53 | 4,001 / 4,003 / 4,003 | none | not solved (220,502 in all) | $0.2949 | wall_budget_exhausted (5,408 s) |
| B2 | as A, 4k cap | 0 | 39 | 19 | 4,001 / 4,003 / 4,003 | none | not solved (83,156 in all) | $0.1106 | agent_idle |
| C1 | as A, no picture | 0 | 11 | 3 | 9,623 / 20,325 / 23,001 | reply 3 (23,001) | not solved (33,959 in all) | $0.0422 | thinking_over_15k |
| D1 | old OpenCode baseline | 1 | 41 | 65 calls | 219 / 2,063 / 3,780 | none (no such rule there; no call over 15k) | 45,064 | $0.1376 | level_target_reached |

Notes on the table:
- All 15k counts are the server's `reasoning_tokens`, not estimates.
- **The early cut never fired.** The failing replies had 2.3–3.2 characters per token, so none reached the 75,000-character cut: they ran to the 23,000-token belt, or ended by themselves just over 15k. So "do not pay for the rest" was met only by the belt; each FAIL reply cost $0.03–0.04. Across Stage 1, Chutes sent 0.34–0.47 thinking chunks per token. A chunk counter at about 7,100 chunks would never cut below 15k tokens and would cut number-heavy thinking earlier. Not built: it is Adam's call.
- Under the 4k cap nearly every reply was cut and answered by a thinking-off call: 49 of 53 replies in B1, 18 of 19 in B2. Arm B therefore measured budget forcing on almost every reply, not a cap that rarely bites. No reply went over the cap.
- Costs come from `calls/`, with OpenRouter's generation record for calls that had no usage.
- Total: **$0.7980**, all from Chutes. Table and totals: `uv run python scripts/lean_stage1_report.py output/lean/stage1/*/` (also in `output/lean/stage1/report.json`).

**Gate (decision.md):**

| Condition | Required | Got | Verdict |
|---|---|---|---|
| Arm A, 15k fails | none in 3 runs | 3 of 3 | fail |
| Arm A, level 1 solved | in at least 2 of 3 | 0 of 3 | fail |
| Arm B, level 1 solved | in at least 1 of 2, no reply over the cap | 0 of 2 (the cap held) | fail |

**No-go** (2 or more 15k fails in arm A). As the decision asks, I read the `why.md` files of A1 and A2 before the next run started. I then ran the rest of the set Adam had approved: it stayed far below the budget, and arm B answers whether the cap holds where arm A fails.

**Each 15k FAIL, from its `why.md` and its thinking:**
- **A2 (reply 6, 22,832 tokens; at move 15).**
  - *Trigger:* move 15 was its first crate push, which its rules mispredicted. Its rules had no `won()`, so the planner was idle.
  - *What the thinking did:*
    - rebuilt a "player stands on tiles that reappear when it leaves" model;
    - then guessed goals: "push 3 onto 0?", "crush the 1s?", "collect 0?";
    - re-read the picture;
    - wrote a rule file with a hand-kept table of the tiles hidden under the player;
    - checked that file against all 15 moves in its head.
- **A1 (reply 9, 21,626 tokens; at move 19).**
  - *Trigger:* move 19 was its first crate push. Its rules returned None for moves 18 and 19. The check showed `won()` True after move 18, a board where the level went on, which refuted its goal guess "player on 0". The planner reached only 5 boards.
  - *What the thinking did:* worked out which floors can be entered from which, by the player's number (2→{2,4}, 4→{1}, 1→{0,1}), which is the start of Modality's hidden floor-colour rule. It then designed how to carry "the floor under the player" through a board-only `step()`, and guessed goals.
- **A3 (reply 6, 15,562 tokens; at move 10).**
  - *Trigger:* move 10 was the first surprise. Stepping off the grey tile undid its rule "the player collected the 4 and became 6": the 4 came back and the player was 5 again. No `won()` yet.
  - *What the thinking did* (corrected): it had the answer at 16% of the reply ("So the robot is a 5 that shows 6 when standing on a 4-cell"). The other 84% went on goal guessing and on designing a batch around the stop at a wrong prediction ("If it's wrong, the harness stops at the first mispredict, wasting the batch"), not on hidden state in `step()` (code was 9%). At 15,562 tokens it is an ordinary long lean reply, not a runaway.
- **C1, no picture (reply 3, 23,001 tokens; at move 11).**
  - *Trigger* (corrected): undo (ACTION7) took the first quarter and was solved ("Yes! A7 = undo"). The long part came from the planner limit in the prompt ("until it has seen 100,000 boards or 10 seconds") and a goal with no evidence: it decided a sorted board would be out of the planner's reach. It had only walked on black, so nothing had contradicted the swap reading. No rule file yet.
  - *What the thinking did:* without the picture, Qwen read the board as a sliding number puzzle ("swapping the hole with a neighbor", a row-sorted goal, parity), the same reading as the smoke run. It then planned a full sort by hand, board by board (45% of the reply), catching its own errors ("trace error… I wrote the wrong old value").

The common thread (corrected after `fail-readings.md`):
- The FAIL reply is the top of a ramp. The reply before it already thought 5–14k tokens, and five of the seven runs (A1, A2, A3, A'2, A'3) had thought 2.5–3.3 times as much as D1 at the same move count before the FAIL. C1 and A'1 were at 1.3 times: there the FAIL reply itself is the excess.
- The ramp starts at the reply that first writes `rules.py`, in all six runs that wrote one.
- A1, A2 and A'2 answer a surprise with the rule, the goal, the code and the next batch at once. A1 and A2 reach "let me just act" only at 61–70% of the reply, around token 14–15k.
- The planner made the sorted-goal pattern worse: on a guessed goal, "no plan within the limit" read as "close, finish it yourself" (C1, A'1, A'3).

**The capped runs:**
- **B1:**
  - decided white floor (1) is a wall, so it never stepped from grey onto white;
  - read undo as a hidden "facing";
  - its rule file returned a list of boards for ACTION7, which errored in the harness;
  - still blocked after 94 moves.
- **B2:**
  - learned that number 7 hides what the player stands on ("the robot's true ground is hidden state") and learned the push;
  - guessed a wrong goal ("push 3 off the board");
  - its rule file then raised an error on every action, and it played nothing for its last 6 replies (idle).

**The old baseline (D1):**
- OpenCode on Chutes, today, same limits: one move per call, thinking per call median 219 and max 3,780.
- `reasoning_tokens` was present on all 65 calls.
- Level 1 solved at move 41, with 45,064 completion tokens to the solve (of 45k+ in all; the run then wrote its report).
- It is the first same-provider reference that solved anything (the 4 Nov run solved nothing in 327 moves).
- At the moments where the lean runs failed it thought little:

| D1 move | Event | Thinking of the next 3 calls |
|---|---|---|
| 15 | first step onto grey (6) | 219, 568, 424 (shell calls reading the picture), then 2,138 in the call that thought about the event |
| 17 | onto grey again | 2,410, 2,193, 938 |
| 34 | first crate push | 3,780, 311, 24 |
| 41 | the winning push | 365, 757, 26 |

- Its folder holds notes, `world_model.md` and a picture: no script, no rule file. The notes state the floor rule in prose: "House displays 5/6/7 = house+underlying tile"; it "may only move to a cell whose phase differs by <=1".

**Commands** (run from this worktree; the launcher reads `OPENROUTER_API_KEY` from the environment or `.env`):

```powershell
$common = "--framework lean --harness lean --model openrouter/qwen/qwen3.8-27b --provider chutes --effort xhigh --game-id ps_modality-v1 --backend-url http://127.0.0.1:8100 --max-steps 800 --stop-after-levels 1 --max-replies 60 --max-wall-seconds 5400"
# A1, A2, A3
uv run python -m harnesses.launch $common --output-dir output/lean/stage1/A1
# B1, B2
uv run python -m harnesses.launch $common --thinking-cap 4k --output-dir output/lean/stage1/B1
# C1
uv run python -m harnesses.launch $common --no-picture --output-dir output/lean/stage1/C1
# D1: the old OpenCode baseline
uv run python -m harnesses.launch --framework baseline --driver agent --harness opencode --model openrouter/qwen/qwen3.8-27b --provider chutes --effort xhigh --game-id ps_modality-v1 --backend-url http://127.0.0.1:8100 --max-steps 800 --stop-after-levels 1 --max-wall-seconds 5400 --output-dir output/lean/stage1/D1
```

### Older evidence (moved 25 Nov)
The lean harness's design, the council's work order (round 2), the Step 0 probe, the correct Modality rules (test data), how the 15k limit and the cap are enforced, the tool switches, records, tests, the round 1 smoke run, known risks and the changes outside the new folders are in `docs/notes/2026-11-24-lean-harness-evidence.md`.

## Next
**Hybrid, suggested next steps (each Adam's call):**
1. Make the controller general before asking what Qwen adds:
   - retry an action that did nothing in a new situation;
   - vote directions with all of the agent's pictures;
   - explore at random instead of stopping.

   Then draw a new set of held-out games: the four used here are no longer held out once their failures guide the fixes.
2. Games where blind exploration cannot stumble on the win (several crates, larger levels), so that the goal matters.
3. Ask for the goal later (after the first push), word the legend as "not yet walked on (unknown)", and never let a Qwen goal block the code's goals. Refute a goal the planner shows can never hold.
4. Tighten the surprise test: a hypothesis must explain the moves it was asked about and lose no right prediction.

**Earlier suggestion (lean): no rule file at all** (`--rules off`, not built yet).
- The prompt would not mention `rules.py`. There would be no checker, no planner and no plan stop; the picture, the level's move log, the change report, untried actions and the notes stay. That is as close to D1 as this harness gets.
- 3 runs at the Stage 1 settings, about $0.25.
- If they still FAIL, the cause is not the rule file. The next candidates are the one-reply-per-decision format and dropped thinking: D1 kept its conversation and its old thinking, and made one small step per call. `--keep-thinking 1` would be the next arm.

**Earlier list (after Stage 1):**

Stage 2 waits; it is not started. The evidence points at one question to settle before any whole-game run: does the demand to put the game into a rule file make Qwen think long in this harness? D1, with the same tile numbers and no rule file, did not. Possible next steps, each a separate decision for Adam:
1. Take the rule file off the critical path:
   - let the model play and keep prose notes first, with the planner and checker used only once it writes `step()`;
   - or let `step()` keep hidden state across moves.
   Then rerun arm A (3 runs, about $0.25).
2. Decision point 15: one sentence in the prompt saying that the same object can show a different number on a different floor. Cheap, but D1 suggests it matters less.
3. Read `fail/thinking.txt` of A1–A3 and C1 with a stronger reader, labelled with the audit's codebook.
4. A chunk counter (about 7,100 chunks) for an earlier 15k cut on Chutes.

The Stage 1 outputs (`output/lean/stage1/`, including every `fail/`) are gitignored and exist only in this worktree. The FAIL readings above rest on them.
