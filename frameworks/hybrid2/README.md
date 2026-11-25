# Hybrid2: the general hybrid player

A deterministic controller plays and learns any game whose actions are four moves and undo; Qwen 3.8-27B
answers two narrow questions, and code checks every answer. It is `frameworks/hybrid/` (kept unchanged
as the baseline) made general on 27 development games. The sealed test set is drawn in `games.json`
(`scripts/hybrid2_split.py`, seed 2026112502) and was not opened while this was built.

```
uv run python -m harnesses.launch --framework hybrid2 --harness hybrid --model openrouter/qwen/qwen3.8-27b \
    --provider chutes --effort xhigh --game-id GAME --backend-url http://127.0.0.1:8200 \
    --max-wall-seconds 5400 --max-steps 800 --output-dir output/hybrid2/<run>   # Qwen on
    ... --no-qwen         # the same controller, goals in code's order only
    ... --explore-only    # no goals, no Qwen: blind exploration (the control for "exploration alone")
uv run python scripts/hybrid2_dev.py --out output/hybrid2/dev/<sweep>     # free sweep, no Qwen
```

## What the representation assumes (the domain knowledge built in)

Nothing in the code names a game or has per-game logic. What it assumes:

1. **A grid of tile numbers**, one number per picture. The player never sees the game source.
2. **One player** that the move actions move one cell, each action one fixed direction. The player is
   followed by its *cell*, not by one tile number: its first picture is the one-cell tile whose moves
   agree best with the actions; other one-cell tiles that move the same way are its pictures too; and
   where the player's cell changes picture (it turns, stands on another floor, steps onto a new level)
   the new picture is added. Any two of its pictures count as the same when predictions are checked.
3. **Two layers**, a PuzzleScript-like simplification: a *mover* (the player, or a thing that moved
   when it moved) stands on a *floor*. The floor under a mover is remembered from when it was last seen.
4. **Locality**: a move changes the cells on the player's line ahead and the two cells behind it. Its
   *effect*: movers on that line advance, vanish, or appear (`moves`, `appear`), and floors change.
   Changes elsewhere on the board are recorded and masked, not explained.
5. **The window**: the effect depends on the player's floor, the mover and floor of the 3 cells ahead
   and of the 2 cells behind, and (last) the action. Two decision trees are learned over the window: a
   specific one (always split on the cell ahead and the player's floor) and a general one (split by
   information gain). The specific tree's rule is used where its examples covered the query's values,
   the general one's (as a guess) elsewhere.
6. **Slides, animation, undo**: moves that carried the player several cells repeat until blocked;
   tiles that change in place off the line at least twice are one tile; undo and RESET are learned.
7. **Goals are win conditions over tiles**, close to PuzzleScript's: every thing on a place, every place
   covered by a thing, some thing on a place, no thing left. Code lists the candidates for each board.

So this is a learner of push/pull/slide puzzle mechanics around one player, with PuzzleScript-like win
conditions. Games where several objects move at once, a move changes far cells, or a tile's picture
depends on its neighbours (shadows, outlines) are only partly expressible; masking keeps the player
moving there, and the same-object question (below) can merge pictures.

## The loop

Each turn: refit; try untried actions; retry actions with no known direction on new boards; test
actions that could be undos; plan for the goals in this level's order (best-first search with a goal
distance; rule-backed steps first, then guesses at cost 4; at most 6 goals and 15 s a turn; a goal with
no plan is not searched again until the model changes); else walk to the nearest window never tried;
else RESET when the level's first board offers something new; else **wander** the game's own board
graph (an action not yet played from this board, else the one whose result was seen least; RESET out
of dead ends). The controller never stops before the move budget, the wall clock or the game's end.

## What Qwen is asked (each call one question, JSON answer, the board picture)

- **Goal** (`purpose: goal`, once per level when the controller first needs a goal): code's candidate
  goals for the board as a lettered list; Qwen picks up to 3 letters. The picks go first in the level's
  order; every other candidate stays after them, so Qwen on tries everything Qwen off tries.
- **Same object** (`purpose: same`, at most once per level and 3 a run, after 12 moves on a level where
  at least 20% of the moves were only partly explained): groups of tile numbers that show the same object.
  Code refits with each group merged and keeps it only if more recorded moves are explained or predicted
  right and none that was explained is lost.

A reply over 15,000 thinking tokens is a FAIL for that call: its answer is dropped, and its prompt,
thinking and `why.md` are written to `fails/<call>-<purpose>/fail/` (the lean harness's files). The
controller then goes on exactly as without Qwen: code's goal order for that level, no merge.

Files: `model.py` (perception and rules), `goals.py`, `planner.py`, `controller.py`, `qwen.py`, `run.py`.
