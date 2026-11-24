# Lean harness: older evidence and reference (24 Nov)

Moved verbatim from the board card `docs/board/2026-11-24-lean-harness.md` on 25 Nov, so the card fits the board's 40,000-character limit. The card keeps the results (Hybrid, Round 4, Arm A', Stage 1); this file keeps the lean harness's design, the council's work order, the Step 0 probe, how the 15k limit and the cap are enforced, the tool switches, records, tests and open points.

### Round 2: the council's work order (24 Nov)
Two reviews and the judge's decision are in `lean-harness-council-20261124/`, next to the repository. Every item of the work order is done, in its order:

| # | Item | What changed |
|---|---|---|
| 1 | 15k thinking limit (Adam) | Every call is streamed. A reply whose thinking passes 15,000 tokens ends the run as a FAIL: `reason: thinking_over_15k`, nothing of it played, a `fail` object in `result.json`, and three files: `fail/prompt.md`, `fail/thinking.txt` (all of it) and `fail/why.md` (written by code, no model call). The rest of the mechanics are in "How the limit and the cap are enforced" below. |
| 2 | Picture | `frame.png` goes with every call as one image part, as OpenCode sent it (`--no-picture` turns it off). The system prompt gets one sentence when it is on. |
| 3 | Pilot settings | Stage 1 as above. |
| 4 | Planner report | It counts None returns per action and tracks the depth searched. It says "no depth limit" or "no plan of N moves or fewer", and "no goal yet: the planner is idle". At most 3 lines. The system prompt says the planner tries every sequence, shortest first, up to its limits. |
| 5 | Level move log | "Moves on this level" lists every move of the level (the last 40; older ones as a count), with a mark before the last reply's moves. |
| 6 | Checker | `won()` is tested on every board where the level went on. Moves where `step` returned None are listed by number. It says "your rules predict nothing yet", and when a new rule file predicts fewer moves than the one before. |
| 7 | Prompt text | The change-report line is fixed. New sentences: try the actions first, add `won()` only with evidence, a move is cheap, write rules.py once in the answer. The system prompt grew by about 60 tokens. |
| 8 | No paid reply thrown away | `A1`…`A7` are read as actions. An `<act>` with only unknown words keeps the reply's notes and rules. A rule file that does not load keeps the last good one (the rejected one is saved as `rules_rejected.py`). Forcing passes a cut answer on. A forced reply gets 8,000 tokens. A forced reply that fails is recorded. |
| 9 | Change report | No changed cell is dropped beyond the line limit. A far jump is printed as cells, not as a move. |
| 10 | Rule-file process | Empty environment, temporary folder. os, sys, subprocess, socket, urllib, http, pathlib, shutil, importlib and ctypes are refused, and so are open, __import__, eval, exec and compile. A refusal gives the model an error line. Imports are recorded per reply. |
| 11 | Stats | Completion tokens per move and per solved level; thinking counted when it is switched off; forced answers; the fail fields. |
| 12 | Offline smoke replay | `test_smoke_replay.py` replays the 14 recorded moves and 7 replies: the run FAILs at reply 4 (17,739 tokens, server count) after 9 moves, as required. New prompt sizes are in the table below. |
| 13 | Correct Modality rules (test data) | See "Correct rules for one recorded game" below. |

Found on the way: an error line from the rule file named its line number but printed no source text, because the file is compiled from a string. It now quotes the line.

Offline replay, prompt sizes (old smoke prompts against the new code, no picture):

| Prompt | 1 | 2 | 3 | 4 | 5 | 6 | 7 |
|---|---|---|---|---|---|---|---|
| Old, characters | 654 | 2,122 | 3,859 | 4,435 | 4,212 | 6,058 | 5,408 |
| New, characters | 708 | 2,500 | 4,616 | 5,429 | 5,150 | 7,317 | 6,883 |
| New, about tokens | 177 | 625 | 1,154 | 1,357 | 1,287 | 1,829 | 1,720 |

### Step 0 probe (24 Nov, 2 calls, $0.00168)
`scripts/lean_stream_probe.py`: both calls went through the harness's own client and recorder, pinned to Chutes, with test limit 300.

| Question | Result |
|---|---|
| Does thinking arrive in the stream? | Yes, as `reasoning` deltas. |
| Do chunks match tokens? | **No.** The picture call ended at the server's 300-token limit after 118 thinking chunks: 0.39 chunks per token, about 2.5 tokens per chunk. Characters: 4.21 per token (prose describing the picture). |
| What does a cut call cost? | The client cut after 301 chunks (1,722 characters) and closed the stream. OpenRouter's generation record: `cancelled: true`, 1,050 thinking tokens billed for about 770 received (about 280 ran on after the cut), $0.0013. Billing stops at the cancellation. |
| Is the picture accepted? | Yes. Prompt tokens were 175 with the picture against 96 without, and the thinking describes the board correctly ("a blue square… an orange square… the right half has a dark background"). |

### Correct rules for one recorded game (item 13, test data only)
`frameworks/lean/tests/data/modality_rules.py`, a correct `rules.py` for Modality in the model's format, written by hand from the game's source:
- **Length:** 80 lines (60 without comments and blank lines), 3,809 characters.
- **It needs a table of tile numbers.** One number is one picture, combining floor, target and thing: white 1, black 2, grey 4, targets 0 and 9, crate on white/black/grey 3/8/10, player on white/black/grey 7/5/6.
- **Two things in the encoding make a board-only rule hard:**
  - the player covers a target completely, so the rule must infer the target under the player from "no target visible";
  - a crate on a target is never seen, because every level has one crate and the winning board turns into the next level at once. `won()` must recognise a board never observed.
- **Checker:** no contradiction in any of the 54 checked moves of the 60 recorded ones (the other 6 are RESET, undo or the level-ending move, where `won()` was correct).
- **Planner, default limits (100,000 boards, 10 s):** shortest plans for all four levels: 6 moves (15 boards), 33 (92), 66 (501) and 158 (5,406 boards, 0.75 s). The planner limit does not bind on Modality.

These are the same difficulties the Stage 1 runs died on (the hidden floor under the player). Nothing from this file went into the prompt or the tools.

### Where I departed from the decision, and why
- **The counter cuts at 5.0 characters per token, not 4.0.** The Step 0 probe measured 4.21 characters per token on prose thinking. At 4.0, such a reply would be cut at about 14,250 tokens: a false FAIL, which spoils the primary number. A later cut costs at most the belt (23,000 tokens; the failing Stage 1 replies cost $0.03–0.04 each). The decision had expected the chunk counter instead, but the probe found Chutes sends about 2.5 tokens per chunk, so chunks cannot count tokens there.
- **A character cut that the billed count shows was under 15k is a failed call, not a FAIL.** The reply is lost and retried, as any failed call. This uses OpenRouter's generation record, which the harness now reads for every cut call (a cut stream carries no usage). It never happened in Stage 1.
- **eval, exec and compile are refused too**, next to open and __import__: each can run an import past the check.
- **`status` stays `completed` on a FAIL**, with `reason: thinking_over_15k` and the `fail` object. The workbench catalog shows `status` as it is, and knows only `completed` and `error`.
- **`why.md` has no model-written part**, per Adam's lead. A stronger reader can label `thinking.txt` afterwards.
- **A forced reply that fails is counted as a failed call**, but, as with every failure, a good reply after it resets the "three in a row" count. Such a run ends on its reply limit.
- **I ran the full Stage 1 set after the no-go**, as Adam's go listed it, after reading the A1 and A2 `why.md` files.

### Design, and why
**Base: our own loop**, as a new framework `lean` (`frameworks/lean/`) with a new harness `lean` (`harnesses/lean.py`).
- Why not OpenCode: we must decide exactly what each request holds: no old thinking, a state rebuilt every call. Budget forcing also needs a second call with thinking off, and the 15k rule needs our own stream. OpenCode allows none of these.
- Why not Pi: another dependency, with the same limits.
- Why not `my_agent` as is: its loop keeps a growing conversation. Here there is no conversation at all. Only its request code (`providers/chat.py`) was reused, without the key bank.

**One call = one reply, with the prompt rebuilt from the run's state.** Each call is the system prompt, the board picture and one message holding:
- the model's `rules.py` and notes;
- the level's start board (when it differs from now) and the current board, with row and column numbers;
- every move of the level, with what it changed;
- the rule check, the planner's result and untried actions;
- the answer to its last query;
- its previous reply, without thinking.

Old thinking is never sent again (`--keep-thinking`, default 0). Stage 1 requests were about 1–3k tokens plus the picture.

**The model's job is rules and goal; the harness's job is bookkeeping and search.**
- The model writes `rules.py`: `step(board, action)` returns the next board, or None for "no rule yet"; `won(board)` is its goal guess.
- The tools run that file in a separate `python -I` process with a time limit, an empty environment and no file, process or network access.
- No tool knows any game.

**A reply can play many moves.**
- `<act>ACTION3*3 ACTION2</act>` plays moves in order; `<act>PLAN</act>` plays the planner's plan.
- A sequence stops at a level end, or at the first move the rules predicted wrong. A None prediction never stops it.

**Reply format:** blocks `<act>`, `<rules>`, `<notes>` and `<query>` in the answer text. Plain text rather than tool calls, so the format is the same with thinking on or off and on any provider. A reply with no usable block gets one forced reply with thinking off.

### What each part answers in the audit
Audit: `thinking-audit-20261124/REPORT.md`, next to the repository.

| Part | Audit finding |
|---|---|
| Planner run by the harness from the board it holds, before the model thinks; its result is in the prompt | Hand search is 50% of all thinking and 68% of what a 4k cap cuts. 64% of hand search came after the model had written its own search script. |
| "No plan" with boards searched, None counts and "no depth limit" | With a wrong rule, a planner says "no plan" faster and with more authority; in the smoke run "8 boards" was read as a shallow planner. |
| Plan player that stops at the first surprise | Executors built by closed models (and once by Qwen). |
| Rule checker over every recorded move; `won()` on every board; None moves listed | Rule guessing is 17%, and more than half of the checked rule segments were wrong. |
| "The same board and action gave different results" | Hidden state, animation and undo cannot be fitted by board-to-board rules. |
| Change report with every changed cell, and "same board as before move N" | Misreads seed long wrong-rule thinking; undo was never recognised in three runs. |
| The level's move log in every prompt; `<query>` | Tracking from memory: 40% of checked tracking segments were wrong. |
| Untried-action report | All three unfinished Knightoban runs failed on one untried action. |
| Old thinking dropped; rule file and notes always shown | Old thinking was 57–73% of all input on 5 Nov. |
| 15k rule and thinking cap | Looping is 5% of thinking, and no tool does that work. |

### How the limit and the cap are enforced
**The 15k limit** (`--thinking-fail-limit`, default 15,000; 0 = off):
- Every call is streamed and counted as it arrives. `--fail-counter both` (the default) cuts at whichever comes first, then closes the connection:
  - 7,110 thinking chunks (15,000 × 0.474);
  - 75,000 characters (5.0 per token).
- Calibration: across 161 recorded replies and calls (Stage 1 and D1, `frameworks/lean/tests/data/stage1-chunks.json`), Chutes sent at most 0.470 chunks per token in any reply of 500+ tokens, and 0.34–0.40 in every reply of 5,000+ tokens. No recorded reply of 15,000 tokens or fewer reached 7,110 chunks; A1, A2 and C1 would have been cut, at roughly 18–21k tokens. A test checks this.
- A reply that ends by itself fails when the server's `reasoning_tokens` is over the limit.
- A cut reply's count comes from OpenRouter's billed record.
- The belt: every uncapped call has `max_tokens` = 23,000 (limit + 8,000), on OpenRouter and on vLLM. The limit is never sent to the server, because that would make it a cap.
- The recorder closes the upstream when our client hangs up, and still saves the call.
- The run's wall-clock limit is checked at every streamed line (B1 ended at 5,408 s on a 5,400 s limit).
- A call is retried only if it failed before its first chunk.

**The cap** (`--thinking-cap`: `unlimited` default, `4k`, `1k`, `off`):
- **vLLM, `server`:** `thinking_token_budget` at the top level of the request. Not tried on a real server.
- **OpenRouter/Chutes, `forcing`:** Chutes ignores both cap fields (probe, round 1). So the first call has `max_tokens` = the cap. If it ends on the limit, a thinking-off call gets what was written and writes the answer. In Stage 1 no reply passed 4,003 tokens.
- **`off`:** thinking disabled on both providers.

Round 1 cap probe (5 calls, $0.0102), cap 300:

| Request | Finish | Thinking tokens | Cap held? |
|---|---|---|---|
| `reasoning.max_tokens: 300` | stop | 1,713 | no |
| `thinking_token_budget: 300` | length (at 3,000) | 3,001 | no |
| `reasoning.enabled: false` | stop | 0 | yes (thinking off) |
| forcing: `max_tokens: 300`, then thinking off | length, then stop | 301, then 0 | yes |

### Tools and their switches
All tools are on by default. Each can be turned off alone (framework option and launcher flag):

| Switch | Effect |
|---|---|
| `--no-changes` | change report off (only the actions are listed) |
| `--no-checker` | rule checker off |
| `--no-planner` | planner off |
| `--no-player` | sequences do not stop at a wrong prediction |
| `--no-untried` | untried-action report off |
| `--no-movelog` | `<query>` off |
| `--no-picture` | board picture off |
| `--autoplay` | play a found plan without asking (off by default) |
| `--keep-thinking N` | show the thinking of the last N replies (default 0) |
| `--thinking-fail-limit N`, `--fail-counter both\|chunks\|chars` | the FAIL limit (default 15,000; 0 = off) and how the early cut counts |
| `--rules optional\|required` | optional (default since 24 Nov): prose notes first, `rules.py` offered and used once it has `won()`; required: the Stage 1 prompt |
| `--thinking-cap`, `--cap-method` | the cap (above) |

Other options: `--max-replies`, `--recent`, `--plan-states`, `--plan-seconds`, `--temperature`, `--start-level`, `--stop-after-levels`, `--one-level`.

### Records
A run folder holds the baseline records (`transitions.jsonl`, `frames/`, `agent_files/`, `result.json`), and the workbench lists it as framework `lean`. Every model call is in `calls/`, exactly as sent (the picture saved as a file) and received.

It also holds:
- `replies.jsonl`: one line per reply, with thinking tokens, how they were counted, any cut, cap and FAIL flags, moves asked and played, stop reasons and rule-file imports;
- `thinking_stats.json`, also under `lean` in `result.json`;
- `fail/`, after a FAIL;
- `rules.py`, `notes.md` and `world_model.md`.

### Tests
65 offline tests in `frameworks/lean/tests/`, plus the harness tests:
- `test_session.py`: streaming; the 15k cut with the server seeing the hang-up within 2 s; 14k passes; a finished reply at 15,001 fails; the billed count of a cut call; a character cut under 15k; the belt on both providers; the wall deadline inside a reply; the picture as an image part saved in `calls/`; `--no-picture`; caps; forcing with a cut answer; Chutes check; other frameworks refused.
- `test_smoke_replay.py`: the smoke run replayed offline.
  - It FAILs at reply 4 (17,739 tokens, server count, 9 moves played).
  - Prompt 6 shows moves 10–13 and prompt 7 moves 1–14.
  - Prompt 7's planner says 8 boards, the None counts and "no depth limit".
  - The checker lists moves 12 and 13 as None.
  - Completion tokens per move = 162,915 / 14.
- `test_tools.py`, `test_recorded.py`: change report (60 + 80 recorded moves, six movers, far jump), checker (`won()` with a None step, stub file, fewer moves), planner limits, level move log (100 moves → 40 lines), reply parsing (`A1`), rule-file refusals and recorded imports, broken rule file kept out, forced-reply failures.
- `test_correct_rules.py`: item 13.
- `test_loop.py`: a full scripted run against the local game service, with the picture.

Last run (24 Nov, at commit d99e42d, own game service on 8100):

```
LEAN_TEST_BACKEND=http://127.0.0.1:8100 pytest frameworks/lean/tests tests/harnesses -p no:cacheprovider
  164 passed in 66.37s
LEAN_TEST_BACKEND=http://127.0.0.1:8100 pytest tests/harnesses frameworks tests/workbench -p no:cacheprovider
  464 passed, 1 warning, 7 subtests passed in 105.51s
```

A scripted run also went through the real launcher in Docker with streaming and the picture: 1 level, 12 moves, `level_target_reached`.

### Round 1 smoke run (kept for reference)
`output/lean/smoke-20261124-modality-uncapped-2`: no picture, 40 moves, cap off. Thinking per reply 1,018 → 13,932 → 10,172 → 17,739 → 23,920 → 34,711 → 54,401; 14 moves, no level, $0.20. It would have failed the 15k rule at reply 4. Over the same 14 moves, OpenCode thought at most 7.6k tokens on Chutes (4 Nov) and 11k on our vLLM (5 Nov).

### Known risks and open points
- **The rule-file format** asks a small model for code that can carry hidden state (the floor under the player). That is what A1–A3 spent their failing replies on. The old harness asked for no rule file, kept the same fact in prose notes, and solved level 1 with little thinking.
- **The hidden floor under the player:** one sentence telling the model that the same object shows a different number on a different floor (decision point 15) is Adam's call. D1 found it alone, in notes, so the sentence may matter less than the rule-file demand.
- **"No goal yet: the planner is idle"**: the prompt now asks for `won()` only with evidence, so in the failing replies the planner could not take over the search.
- **Rule files that crash** (B1, B2) leave the planner without a plan. A failing `step()` gives error lines, and a capped model did not recover.
- **A wording glitch seen in B1:** with errors but no contradictions, the check reads "0 of the 19 moves your rules predict contradict them. Earliest:" followed by the errors. Not changed during Stage 1, to keep all runs on the same code.
- **The vLLM paths** (`thinking_token_budget`, stream usage) are untested.
- One run per arm (three in A) at temperature 1.0 gives a go/no-go, not a measured effect.

### Changes outside the new folders
- `harnesses/registry.py`: harness id `lean`.
- `harnesses/recorder.py`: a client that closes a stream early closes the upstream too; the call is still saved.
- `frameworks/registry.py`: framework `lean`.
- `tests/workbench/test_runs_api.py`: the expected framework list includes `lean`.
- `scripts/lean_cap_probe.py`, `scripts/lean_stream_probe.py`, `scripts/lean_stage1_report.py`.
