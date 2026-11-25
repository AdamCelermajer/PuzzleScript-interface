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
  - "Hybrid2 framework (assumptions, loop, Qwen questions) | frameworks/hybrid2/README.md"
  - "Hybrid2 game split (sealed test) | frameworks/hybrid2/games.json"
  - "Hybrid2 free dev sweep | scripts/hybrid2_dev.py"
  - "Hybrid2 fake-Qwen check | scripts/hybrid2_fake_qwen.py"
  - "Hybrid framework (rule and goal languages) | frameworks/hybrid/README.md"
  - "Hybrid report script | scripts/hybrid_report.py"
  - "Hybrid offline tests | scripts/hybrid_offline.py"
  - "Random-walk recorder (held-out test) | scripts/hybrid_random_walk.py"
  - "Older evidence (lean design, limit, tools, tests) | docs/notes/2026-11-24-lean-harness-evidence.md"
runs: [output/hybrid2/dev/r21, output/hybrid2/dev/explore21, output/hybrid2/seeds21, output/hybrid2/dev/old, output/hybrid2/abl3, output/hybrid2/abl2, output/hybrid/modality1, output/hybrid/modality2, output/hybrid/icecrates1, output/hybrid/knightoban1, output/hybrid/noqwen-modality, output/hybrid/noqwen-icecrates, output/hybrid/noqwen-knightoban, output/hybrid/heldout-noqwen-alternatey, output/hybrid/heldout-noqwen-okosban, output/hybrid/heldout-noqwen-side_painting, output/hybrid/heldout-noqwen-stalemate_yourself, output/lean/stage1b/Ap1, output/lean/stage1b/Ap2, output/lean/stage1b/Ap3, output/lean/stage1/A1, output/lean/stage1/A2, output/lean/stage1/A3, output/lean/stage1/B1, output/lean/stage1/B2, output/lean/stage1/C1, output/lean/stage1/D1]
---
## Question
Can Qwen 3.8-27B keep its levels with much less thinking, if the harness hands it everything a program can do?

The goal (Adam, 24 Nov): the harness gives Qwen enough that it does not *need* long thinking, so its thinking drops on its own, with no cap. The cap stays as a backstop and as a comparison condition. Adam's rule: a reply that thinks more than 15,000 tokens ends the run as a FAIL.

## Current answer
**Hybrid2 after the council (26 Nov, free; wrapped up before the paid probe).** The council's 16 instructions (`lean-harness-council-20261124/hybrid2/decision.md`) are implemented through step 15. On 27 dev games, Qwen off, seeds 0/1/2: **21 / 17 / 17 levels** (baba_is_you apart) on the final code, against 21 / 20 / 18 after the bug fixes alone; exploration only 14 / 17 / 14. Every cut stayed. Qwen has not been called; the second sealed set (24 games) is committed beside the first 6. Section Hybrid2 (council round) below.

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
### Hybrid2: the council round (26 Nov, free; wrapped up at Adam's request before step 17)
**Done** (commits): bugs 1 and 3–7 (0a19a3a): an explore plan is not issued twice from the same state on the same model; goals identified by what they resolve to; every level end logged and confirming the goals that hold; refuting only a goal that holds on the real board, `avoid` cleared on a new model; RESET forgets the level's failed searches and a goal planned only from the level's first board makes it RESET; report, fake and README fixes. Restore from `seen` only after undo or RESET (2cb2a55). Cuts: the same-object question, the undo test, things that appear, `reset_ok` (8334ff5); animation merging (ff27a0d). Second sealed set, the next 24 games of the seeded order, after checking no output folder names any of the 30 (be29fac). One open goal question with the closed pick kept behind `--question pick`, the new trigger, the random and echo fakes, and the credit count (6a18559).

**Free sweeps** (27 dev games, 800 moves, levels without baba_is_you; all runs completed):

| Sweep | Qwen off, seeds 0 / 1 / 2 | Total | Exploration only, seeds 0 / 1 / 2 |
|---|---|---|---|
| (i) bugs 1, 3–7 | 21 / 20 / 18 | 59 | 18 / 15 / 13 |
| (ii) + restore only after undo or RESET | 22 / 18 / 17 | 57 | 19 / 14 / 15 |
| (iii) + cuts of instruction 8 | 19 / 18 / 19 | 56 | 16 / 18 / 16 |
| (iv) + no animation merging (final code) | 21 / 17 / 17 | 55 | 14 / 17 / 14 |

- (i) passes: 59 ≥ 53, no seed below 15, and the four loop games explore 88–316 of 800 moves (under half).
- (ii)–(iv) stay: no total falls below (i)'s seed range (18 × 3 = 54). Without animation merging, aaaah and pull_and_push explore more again (389–594 moves in some seeds).
- stalemate_yourself ends on the 1-hour wall clock in most Qwen-off runs; okosban now wins 5/11 in every seed.

**Fake-Qwen checks** (the final code): stating code's first candidate replays the Qwen-off run move for move (Modality, then_another, okosban; 250–300 moves each). An over-15k reply is dropped with its FAIL files written, and a malformed reply is reported; both runs then equal the Qwen-off run for all 800 moves (Modality 4/4, then_another 1/7). Calls fire at moves 72 and 199 (Modality) and 77 and 108 (then_another); okosban wins every level by plan, so it never calls.

**Unfinished** (stopped at Adam's request): the instruction-13 arms on all 27 games (Qwen off seeds 3–4 finished 18 and 21 of 27 games, the random-goal fake 6 / 6 / 3, the echo fake none), so there is no random-arm baseline yet; step 17 (the paid probe, pilot, dev grid and both sealed sets) has not started. Infrastructure: my game runtimes slowed after many sessions and returned 502s; restarted, the errored runs were redone and every sweep row above is complete.

### Hybrid2: a general hybrid player (25 Nov, free; checkpoint before any paid run)
**Split first** (commit 3e359ea, before any hybrid2 code; `scripts/hybrid2_split.py`). Candidates: the 82 unseen games whose actions are exactly moves + undo. Seed 2026112502 drew the **sealed test**: sliding_ground, dup_block, blocker_snake, cubes_medusa, collapsing_tiles, grouping (scripts unread, never run). **Development pool** (27): the first round's 3 + its 4 held-out games + 20 drawn. I read the dev games' scripts; every design choice used dev evidence only (sliding was dropped although a sealed game's name suggests it).

**Where the old hybrid broke** (the 4 held-out traces): the player's picture changes with facing or floor, so directions were never learned (side_painting, stalemate_yourself); actions blocked on the first try were never retried (okosban); one move changes most of the board (alternatey). It stopped itself within 32 moves in 25 of the 27 dev games.

**Design** (`frameworks/hybrid2/`, 7 Python files, README lists the assumptions and constants): follow the player by its cell; two layers (mover on floor); effects on the player's line ahead and 2 cells behind (push, pull, repel, things appear or vanish), changes elsewhere masked; two decision trees (specific, general); goals over tiles close to PuzzleScript win conditions, code lists the candidates; best-first planning with a goal distance; exploration in the model, then in the game's own board graph; never stops. Every search is capped by states, not time: a no-Qwen run replays action for action (25 of the 26 dev games compared; slime_swap differs because the game itself is random; barrier_trail was not compared). The seed of the wander step does change results (okosban 3/5/5 levels with seeds 0/1/2).

**Qwen** (not run yet): a closed-choice goal pick (letters from code's list; it only reorders, so Qwen on ⊇ Qwen off; first call after 20 moves in the first level, at most 2 a level, when the list holds candidates Qwen has not seen) and a same-object question (groups of tiles, kept only if a refit explains more and loses nothing). Free checks: a scripted over-15k reply wrote `fails/001-goal/fail/` (prompt, thinking, why.md) and the run went on as without Qwen; four wrong merges were rejected offline; no dev case of an accepted merge yet. On okosban level 1 both goal calls fall at moves 20 and 31, before the crate goals exist (move 40). A fake Qwen that always picks letter A (code's own first goal), with one FAIL and four goal calls, replays the no-Qwen run action for action over 250 moves (Modality, okosban): Qwen on ⊇ Qwen off holds.

**Dev results, no Qwen** (800 moves; commit 177fa71; seeds 0 / 1 / 2 where they differ):

| Game | Hybrid2 | Exploration only | Old hybrid |
|---|---|---|---|
| Modality | 4/4 (479 moves) / 4 / 4 | 4 / 3 / 3 | 4/4 (352) |
| IceCrates | 2/6 / 3 / 2 | 2 / 2 / 2 | 6/6 (208) |
| okosban | 3/11 / 5 / 5 | 1 / 1 / 1 | 0/11 |
| alternatey | 2/3 / 1 / 1 | 2 / 1 / 1 | 0/3 |
| flying_kick | 3/16 / 3 / 1 | 3 / 3 / 1 | 0/16 |
| slime_swap (random game) | 1/15 / 1 / 1 | 1 / 1 / 0 | 0/15 |
| sticky, push | 1 / 0 / 0 each | 1 / 0 / 0 each | 0 |
| barrier_trail | 1 / 1 / 1 | 1 / 1 / 1 | 0 |
| then_another | 1 / 1 / 0 | 1 / 0 / 0 | 0 |
| 16 other games (seed 0) | 0 | 0 | 0 |
| **total without baba_is_you** | **19 / 19 / 15** | **17 / 12 / 9** | **10** |
| baba_is_you (random play wins it) | 10/10 | 10/10 | 4/10 |

Goals clearly add levels in one dev game, okosban (3/5/5 against 1/1/1), and steady Modality (4/4/4 against 4/3/3): that is the room Qwen's goal pick has on the dev set. Hybrid2 is behind the old hybrid on IceCrates (2–3 vs 6) and slower on Modality (479 vs 352 moves). The last fix (177fa71): only goals actually searched count toward the 6 a turn; before, goals ranked 7th or later in a level's order were never searched (IceCrates level 3: 6 of 37).

**Simplicity (Adam's rule).** First pass, on 474ab84 (one run per condition): three mechanisms helped one game only and were dropped: sliding (IceCrates 6→2), two-condition goals (feeling_like_filling 3→0), a RESET for a goal planned from the level's first board (okosban 5→3). 474ab84 has them (25 dev levels in one run, two of its runs ended on the runtime's 502, flying_kick counted at 1).

Second pass, on 9342242 (before the goal-window fix), with seeds 1 and 2 as a noise check. Levels with each mechanism removed (seed 0 = 4, 2, 3, 2, 3, 1, 1, 1, 1 in the column order; seeds 0/1/2: Modality 4/3/4, okosban 3/5/5, alternatey 2/1/1, flying_kick 3/3/1, sticky, push and then_another 1/0/0, IceCrates and barrier_trail the same for all three):

| Without | Modality | IceCrates | okosban | alternatey | flying_kick | sticky | push | barrier_trail | then_another |
|---|---|---|---|---|---|---|---|---|---|
| cells behind the player | 4 | 2 | **1** | 2 | 2 | 1 | 0 | **0** | 0 |
| things that appear | 4 | 2 | 3 | 2 | 3 | 0 | 1 | 1 | 1 |
| general tree | 4 | 2 | **1** | 2 | 3 | 0 | 1 | 1 | 0 |
| masking | 4 | 2 | 3 | 2 | 3 | 0 | 1 | 1 | 0 |
| retry on new boards | 4 | 2 | 3 | **0** | 3 | 0 | 1 | 1 | 1 |
| animation merging | 4 | 2 | 3 | 2 | 3 | 0 | 1 | 1 | 0 |
| undo test | 4 | 2 | 5 | 2 | 3 | 0 | 1 | 1 | 0 |
| following the player's pictures | **1** | 2 | **1** | 2 | 3 | 1 | 2 | **0** | 0 |
| other one-cell pictures of the player | **1** | 2 | 3 | 2 | 3 | 1 | 1 | 1 | 1 |

Bold: below the whole seed range. The rule fixed before this pass (suggested by the advisor; too strict) (a loss counts only in a game whose level count is the same for all three seeds; a mechanism needs two such games) has almost no power: 3 of 10 games are stable, one of them random. Applied as written it would drop 8 of 9 mechanisms, including the bold ones, so I did not apply it. Read against the seed range, following the player's pictures matters in three games, the cells behind in two, the general tree, the other pictures and retry in one each, and things that appear, masking, animation and the undo test in none. Left to the council.

Infrastructure: one single-threaded game runtime serves 2–3 games; a heavy game pushes others past the API's 30 s timeout (502), and four sweeps in parallel ran out of client ports. Errored runs were rerun one game per runtime; one ablation run (animation, slime_swap) still failed and is not counted.

**Removal candidates for the council:** things that appear, masking, animation merging and the undo test (no measured effect), and the same-object question (no merge accepted on dev yet).

**Next (waiting for the council):** the Qwen probe on dev boards, the paid pilot, then the sealed test once (Qwen, no Qwen, exploration only, old hybrid with Qwen off). Proposal: a level counts for Qwen only if it is above the no-Qwen seed range.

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

### Older evidence (moved 25 Nov)
Round 4 (plan probe, `lean_oc`), Arm A' and Stage 1 (moved again on 25 Nov, for Hybrid2), the lean harness's design, the council's work order (round 2), the Step 0 probe, the correct Modality rules (test data), how the 15k limit and the cap are enforced, the tool switches, records, tests, the round 1 smoke run, known risks and the changes outside the new folders are in `docs/notes/2026-11-24-lean-harness-evidence.md`.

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
