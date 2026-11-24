# Hybrid: a deterministic player that asks Qwen small questions

A program plays and learns the game; Qwen 3.8-27B is a component, called only for goals and for moves the
program's rules cannot express. It is close in spirit to Shen's LIVE (learning rules by experimenting),
with Qwen supplying what LIVE had no source for: the goal, and hypotheses when the rules break.

```
uv run python -m harnesses.launch --framework hybrid --harness hybrid --model openrouter/qwen/qwen3.8-27b \
    --provider chutes --effort xhigh --game-id ps_modality-v1 --backend-url http://127.0.0.1:8200 \
    --max-steps 800 --output-dir output/hybrid/<run>
```

Files: `model.py` (what is learned, and prediction), `goals.py` (goal language), `planner.py` (search),
`controller.py` (the loop), `qwen.py` (prompts and answer checks), `run.py` (entry), `harnesses/hybrid.py`
(the lean harness's calls). Offline tests: `scripts/hybrid_offline.py`, `frameworks/hybrid/tests/`.

## The rule language (the system's built-in assumptions)

Nothing in the code knows any game. What it assumes:

1. **Board.** A grid of tile numbers; one number is one picture.
2. **Agent.** One object moves with the move actions; each move action has one fixed direction. The
   agent is the one-cell tile that changes place most often; its other pictures are the ones it turns
   into while it moves. An action whose every change was both a one-way step and an undo stays
   "untested" until the controller tests it (a perpendicular step, then the action).
3. **Layers.** A mover (the agent, or a thing it can push) stands on a floor. A tile number shows a floor
   alone or one mover on one floor; the *appearance table* (mover, floor) → tile is learned where a mover
   arrives on a seen floor. What lies under a mover is remembered from when the cell was last seen
   uncovered; a board seen before on the level brings back what was remembered then (undo, reset).
4. **Locality.** A move changes only cells on the line from the agent in the move's direction.
5. **Effects.** An effect is `moves` (pairs `[from, to]` of offsets along that line; `to` = null: the mover
   vanished) and `floors` (offset → new floor). Examples: step `[[0,1]]`; push `[[0,1],[1,2]]`; nothing
   changes `[]`; a pushed thing falls into something that becomes floor 27: `[[0,1],[1,null]]`, `{"2": 27}`.
6. **Window.** Which effect happens depends only on the agent's floor (`g0`) and the mover and floor of
   the next three cells (`m1 g1 m2 g2 m3 g3`; `edge` outside the board). The four directions share their
   rules unless the moves say otherwise (`act` is the last feature used).
7. **Learning.** A decision tree over the window, always split on `m1`, `g0` and `g1` (a triple never met
   is a *guess*, not a rule), then on the first farther feature that separates the effects. A guess onto
   a tile never walked on is "blocked". The tree's leaves are the rules (`model.rules()`, in model.json).
8. **Sliding.** If a recorded move carried the agent more than one cell, moves repeat until blocked, and
   each recorded move is explained as a chain of one-cell effects ending in "nothing changes".
9. **Animation.** Tiles that change in place, off the agent's line, at least twice, are one tile.
10. **Undo, reset, no-op.** An action that brings back the board before the last change is an undo;
    RESET brings back the level's first board; an action that changes nothing is a no-op.

Moves outside these assumptions are listed as *unexplained* (with the reason).

## The goal language

A goal names tile numbers as the board shows them; the model maps them to movers and floors.

| type | holds when |
|---|---|
| `all_on` | every thing (a mover shown by a tile in `things`) stands on a place (a floor in `places`); at least one thing |
| `all_covered` | every place has a thing on it; at least one place |
| `some_on` | at least one thing stands on a place |
| `none_left` | no thing is left |

A goal is refuted when it holds on a recorded board where the level went on (every board after a move
that did not end the level, and every level's first board), or when a plan reaches it and the level
goes on. A goal is confirmed when it completes a level.

## What Qwen is asked

Each call is one streamed request with no conversation: a fixed system prompt, one question, the board
picture, a JSON answer. Thinking is recorded per call (`replies.jsonl`); a call over 15,000 thinking
tokens is logged as a FAIL and its answer dropped, and the run goes on. `--thinking-cap 4k` caps it.

- **Goal** (when no known goal applies to the board): the board as numbers, what the program found out
  (the agent's tiles and pictures, pushable things, floors, unknown tiles, animation, sliding), goals
  already ruled out or without a plan. Answer: `{"goals": [...]}`, 1 to 3, most likely first.
- **Surprise** (unexplained moves, at most every 30 moves and 4 times a run): before/after boards and the
  rule language. Answer: `{"hypotheses": [{"type": "same_tile", "tiles": [a, b]} | {"type": "rule", ...}]}`.
  A hypothesis is kept only if a refit with it explains more recorded moves and loses none.

If Qwen gives no usable goal (or its budget is spent: `--max-calls`, `--max-cost`), code proposes goals
of the same language from the board's rare floors (`goals.fallback`); every goal records its source.

## The loop

Each turn: refit on all moves; try untried actions; test untested ones; with a goal, plan (only steps a
rule covers; else guessed steps cost 4) and play until the first board the model did not predict; else
walk to the nearest window never tried and try it; else plan or explore from the level's first board and
RESET; else mark the goal "no plan" and take the next.
