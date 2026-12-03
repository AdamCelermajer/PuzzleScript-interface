# Labelling and highlights brief (3 Dec)

You read what an open-source model (Qwen 3.8-27B) thought in its long thinking turns while playing a grid puzzle game. The logs are our own research data. Work read-only, except for writing your output files.

Each `.txt` file is the thinking of one model call. Every line is prefixed `L0001| ` and the first line is a header with the line count.

## The runs
Qwen plays Modality, a Sokoban-like push puzzle with floor colours, 4 levels. It plays through a `do` tool and can read and write files in its folder.

- `spikes/call-*.txt` (5 Nov) and `spikes3/di-call-*.txt` (26 Nov): OpenCode runs. On 5 Nov there was no planner; on 26 Nov a planner was offered but hardly used.
- All the other folders (`spikes5` 29 Nov; `spikes6`, `spikes7`, `spikes8`; `spikes9`–`spikes14`): our planner harness. Qwen keeps its hypotheses in `rules.py` (`step(board, action)` and `won(board)`); each change is checked automatically against every move so far, and a `plan` tool searches with `rules.py` for actions that reach a won board.
- `spikes9`–`spikes14` only (2 Dec, afternoon): the prompt forbids planning moves in the thinking: "Never plan moves in your thinking … Every route you play comes from plan … Play plan's actions with do as given, without checking them in your head."

## Task 1: labels (only where your task says so)
Same labels as `spikes3/LABEL-BRIEF.md`. For each file, cut the whole text into contiguous line ranges that cover every line from L0001 to the last line, with no gaps and no overlaps. Give each range exactly one label:

- **HAND_PLANNING:** searching for or checking moves in its head. This covers tracing paths, reachability, push orders, dead-end reasoning, and stepping through a plan (or a solver's or planner's output) move by move.
- **SOLVER:** writing, designing, debugging or reasoning about code whose job is to search or simulate. It also covers reading that code's output, or the harness planner's output, to decide whether it is wrong.
- **RULES:** working out, revising or testing the game's rules: how moves work, what tiles mean, push conditions. This includes writing or fixing `rules.py` `step()` code and checking a rule against past moves.
- **OTHER:** anything else (reading the board or picture, guessing the goal including writing `won()`, recapping, deciding the next action, repeating itself). Add a 1–3 word subtype in `note`.

Prefer ranges of at least about 5 lines. When a range mixes labels, label it by what most of its text does.

Output: `<its folder>/labels/<same base name>.json`, as in `spikes/labels/call-008.json`:

```json
{"file": "r1-call-019.txt",
 "summary": "<one plain sentence: what this turn mainly did and how it ended>",
 "segments": [{"l0": 1, "l1": 13, "label": "RULES", "note": "<3-10 words>"}, ...]}
```

## Task 2: highlights (every file of your folders)
Mark the passages a researcher should read: the moments that explain why the run spent its thinking, or that are surprising. 0 to 3 per file; most files have 1 or 2. Each highlight is one line range of at most about 40 lines, with one kind:

- **HEAD_SEARCH:** a long search for a route in its head (in `spikes9`–`spikes14` this is against the prompt).
- **PLAN_DOUBT:** it checks plan's or a solver's actions move by move in its head, or distrusts them.
- **INSIGHT:** it finds a rule, the goal or the cause of a bug (say what it found).
- **WRONG_BELIEF:** a confident wrong belief about the game or its code that costs later turns.
- **LOOP:** it goes in circles: repeats the same check or reasoning without new information.
- **OTHER:** anything else worth reading (say what).

Output: `<its folder>/highlights/<same base name>.json`:

```json
{"file": "r1-call-019.txt",
 "highlights": [{"l0": 120, "l1": 151, "kind": "HEAD_SEARCH", "note": "<one plain sentence, at most 20 words>"}]}
```

Write an empty list when nothing stands out.

## Reading the files
The files are long (often 200–1,000 lines, some lines very long). Read each one with your file-reading tool; when a read is cut off before the line count in the header, read the rest with an offset until you reach the last line. Do one file at a time: read it, write its output file(s), then go to the next. Don't stop before every file is done; if you really cannot go on, say exactly which files are left. Never write an output file (not even an empty list) for a file you have not read in full.

## Rules for the work
- Read every file in full and decide by reading. Don't use keyword or regex rules or scripts to decide.
- Write each output file directly with your file-editing tool. Don't use PowerShell here-strings.
- When you finish, check that every input `.txt` of your folders has its output file(s) and that each is valid JSON with line numbers inside the file (for labels: every line covered exactly once).
