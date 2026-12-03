# Labelling brief (2 Dec runs)

Label what an open-source model (Qwen 3.8-27B) was doing in its long thinking turns while playing a grid puzzle game. The logs are our own research data. Work read-only, except for writing your output files.

The labels are the same as in `spikes3/LABEL-BRIEF.md`, so that the results compare with the runs labelled before.

## The files
- **`spikes6/r1-call-*.txt`, `spikes7/r2-call-*.txt`, `spikes8/r3-call-*.txt`: three runs of our own harness, one folder each.**
  - Qwen plays Modality, a Sokoban-like push puzzle with floor colours.
  - It plays through a `do` tool and can read and write files in its folder.
  - It keeps its hypotheses in a rule file, `rules.py`, with `step(board, action)` and `won(board)`. Each time `rules.py` changes, the harness checks it automatically against every move so far.
  - A `plan` tool searches with `rules.py` for the actions from the current board to a board where `won()` is True.
  - Each file is the thinking of one model call.

In every file, each line is prefixed `L0001| ` and the first line is a header.

## Labels
For each of your files, cut the whole text into contiguous line ranges that cover every line from L0001 to the last line, with no gaps and no overlaps. Give each range exactly one label:

- **HAND_PLANNING:** searching for or checking moves in its head. This covers tracing paths, reachability, push orders, dead-end reasoning, and stepping through a plan (or a solver's or planner's output) move by move.
- **SOLVER:** writing, designing, debugging or reasoning about code whose job is to search or simulate. Examples: a BFS solver, `solve.py`, a simulator. It also covers reading that code's output, or the harness planner's output, to decide whether it is wrong.
- **RULES:** working out, revising or testing the game's rules: how moves work, what tiles mean, hidden floor under the player, push conditions. This includes writing or fixing `rules.py` `step()` code and checking a rule against past moves.
- **OTHER:** anything else. Examples: reading or decoding the board or picture, guessing the goal (including writing `won()`), recapping notes, deciding the next action, or repeating itself. Add a 1–3 word subtype in `note`.

Prefer ranges of at least about 5 lines. When a range mixes labels, label it by what most of its text does.

## Rules for the work
- Read the file and decide the labels by reading. Don't use keyword or regex rules.
- Write each output file directly with your file-editing tool. Don't use PowerShell here-strings.

## Output
Write one file per input to `<its folder>/labels/<same base name>.json`, e.g. `spikes6/labels/r1-call-019.json`. See `spikes/labels/call-008.json` for an example. The format:

```json
{"file": "r1-call-019.txt",
 "summary": "<one plain sentence: what this turn mainly did and how it ended>",
 "segments": [{"l0": 1, "l1": 13, "label": "RULES", "note": "<3-10 words>"}, ...]}
```

The segments must cover every line exactly once; the line count is in the header.
