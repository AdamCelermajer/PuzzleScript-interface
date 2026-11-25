# Hybrid2: the general hybrid player

A deterministic controller plays and learns any game whose actions are four moves and undo; Qwen 3.8-27B
answers two narrow questions, and code checks every answer. It is `frameworks/hybrid/` (kept unchanged
as the baseline) made general on 27 development games. The sealed test set was drawn in `games.json`
(`scripts/hybrid2_split.py`, seed 2026112502) before any code, and was not opened while this was built.

```
uv run python -m harnesses.launch --framework hybrid2 --harness hybrid --model openrouter/qwen/qwen3.8-27b \
    --provider chutes --effort xhigh --game-id GAME --backend-url http://127.0.0.1:8200 \
    --max-wall-seconds 5400 --max-steps 800 --output-dir output/hybrid2/<run>   # Qwen on
    ... --no-qwen         # the same controller, goals in code's order only
    ... --explore-only    # no goals, no Qwen: blind exploration (the control for "exploration alone")
uv run python scripts/hybrid2_dev.py --out output/hybrid2/dev/<sweep>     # free sweep, no Qwen
uv run python scripts/hybrid2_fake_qwen.py --game-id GAME ...             # free check of the Qwen path
```

## What the representation assumes (the domain knowledge built in)

Nothing in the code names a game or has per-game logic. What it assumes:

1. **A grid of tile numbers**, one number per picture. The player never sees the game source.
2. **One player** that each move action moves one fixed way (a direction is read from the player's
   displacement, so a move of several cells along a row or column also votes). The player is followed
   by its *cell*: its first picture is the one-cell tile whose moves agree best with the actions; other
   one-cell tiles that move the same way are its pictures too; where its cell changes picture (it turns,
   stands on another floor), the new picture is added. Its pictures count as one.
3. **Two layers**, a PuzzleScript-like simplification: a *mover* (the player, or a thing that moved
   when it moved) stands on a *floor*. The floor under a mover is remembered from when it was last seen.
   A thing that followed the player (pull) is recognised only when its picture did not change.
4. **Locality**: a move changes the cells on the player's line ahead and the two cells behind it. Its
   *effect*: movers there advance or vanish, and floors change. Changes elsewhere on the board
   are recorded and masked, not explained.
5. **The window**: the effect depends on the player's floor, the mover and floor of the 3 cells ahead
   and the 2 behind, and (last) the action. Two decision trees are learned over it: a specific one
   (always split on the cell ahead and the player's floor) and a general one (split by information
   gain); the specific tree's rule is used where its examples covered the query's values, the general
   tree's effect (as a guess) elsewhere.
6. **Undo**: an action that brings back the board before the last change is an undo (one such press is enough to label it).
   RESET is not learned: it is assumed to bring back the level's first board.
7. **Unknown tiles block**: where the rules have no example, a step onto a tile the player never stood on
   is predicted to be blocked.
8. **Goals are win conditions over tiles**, close to PuzzleScript's: every thing on a place, every place
   covered by a thing, the player on a place, no thing left. Code lists the candidates for each board; a
   place must be a *rare* tile (on the board at most 4 times), so a level with 5 or more targets of one
   kind gets no code goal for them. A goal is identified by the things and places its tile numbers
   resolve to, and a confirmed goal carries over to later levels by tile number.

So this is a learner of push/pull mechanics around one player, with PuzzleScript-like win conditions.
Several things moving at once, sliding, a move changing far cells, or a tile whose picture depends on
its neighbours are outside the language; masking keeps the player moving there.

## The loop (controller.py)

Each turn: refit; retry each action with no known direction on a board it was not tried on (the first
tries too); plan for the level's goals in order (best-first
search with a goal distance, a guessed step costs 4; at most 6 searches and 150,000 states a turn; a goal
with no plan is passed over until the rules change or a RESET, so every goal in the order is reached;
a goal with no plan from here but one from the level's first board, searched once per model, makes it
RESET); else walk to the nearest window the model never tried (a walk is not issued twice from the same
state on the same model); else **wander** the game's own board graph (an action not yet played from
this board, else the one whose result was seen least; RESET out of dead ends). Any move that ends a
level confirms the goals that hold on the board the model predicts. A plan that ends without the level
ending refutes its goal only if the goal holds on the real board (else it is a surprise). It never stops
before the move budget, the wall clock or the game's end. Every search stops at a number of states,
never on a clock, so a run without Qwen is the same run every time.

## What Qwen is asked (one question, JSON answer, with the board picture)

**What ends this level?** (`purpose: goal`, `--question state`, the default). Shown: the board as numbers,
the picture (it has no numbers; cells match by position), what code found out (the player, things,
floors), at most 12 learned rules in plain words, goals confirmed on earlier levels, and code's first 8
candidates, all as JSON. Qwen answers with at most 3 goals of the goal language over tiles on the board
(or under the pictures on it). Each is checked like code's: refuted on the recorded boards, then planned.
Qwen's goals go first in the level's order; code's list stays behind them, so a wrong answer costs
searches, not coverage. `--question pick` keeps the closed pick (letters from code's list) until the paid
probe has passed (council instruction 11).

**When:** after a turn whose goal search found no plan, once 20 moves have passed since the later of the
level's start and the model's last change; never while a confirmed goal applies; at most 2 a level, the
second only on a model that differs from the first call's.

A reply over 15,000 thinking tokens is a FAIL for that call: its answer is dropped, and its prompt,
thinking and `why.md` are written to `fails/<call>-<purpose>/fail/` (the lean harness's files). The
controller then goes on exactly as without Qwen: code's goal order for that level.

## Tuned constants

3 cells ahead and 2 behind; a rare tile is on the board at most 4 times; at most 24 goal candidates;
an action with no direction is retried on up to 8 boards; Qwen is asked 20 moves after the level starts or the model changes, at most twice a level; 6 goal searches and 150,000 states a turn, 50,000 per
search; a failed goal is searched again after 10 moves; a guessed step costs 4 and the distance weighs
2; a picture joins the player when 80% of its moves agree; wander
RESETs out of a dead end, or with chance 1/4 once the next board was seen more than 6 times.

## Simplicity: what was dropped

Council decision (26 Nov): the same-object question, the undo test (an action whose every change was also
an undo is now taken as an undo), things that appear, and the unused RESET counter were cut (no measured
effect), then merging tiles that change in place off the player's line (it merged up to 27 tiles in 18
of 27 games; off-line masking stays). The RESET for a goal planned only from the level's first board came back as a general dead-end
rule (council instruction 7).


Each special mechanism was ablated on the 9 development games that win levels; a mechanism stays only if
removing it loses levels in at least two games (criterion fixed before the results). Dropped as
one-game mechanisms: sliding (IceCrates 6 -> 2), two-condition goals (feeling_like_filling 3 -> 0) and
a RESET for a goal planned from the level's first board (okosban 5 -> 3); commit 474ab84 has them.
