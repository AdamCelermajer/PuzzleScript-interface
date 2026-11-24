---
title: "Lean harness for Qwen: tools the harness runs, compact state, thinking cap"
status: in-progress
order: 5
threads: [token-cut]
links:
  - "Token cut (12 Nov) | docs/board/2026-11-12-token-cut.md"
  - "Cap probe script | scripts/lean_cap_probe.py"
  - "Lean framework | frameworks/lean/framework.py"
  - "Lean harness | harnesses/lean.py"
runs: []
---
## Question
Can Qwen 3.8-27B keep its levels with much less thinking, if the harness hands it everything a program can do?

The goal (Adam, 24 Nov): the harness gives Qwen enough that it does not *need* long thinking, so its thinking drops on its own, with no cap. The cap stays as a backstop and as a comparison condition.

## Current answer
The harness is built and tested: framework `lean` plus harness `lean`, on branch `t3/qwen-lean-harness`.
- Every call rebuilds a compact state.
- The harness runs the planner, the rule checker, the change report and the untried-action report itself.
- A reply can play a whole plan.
- The thinking cap is a switch: `unlimited` (default), `4k`, `1k` or `off`.

On OpenRouter/Chutes, the server ignores both cap fields. The cap there is enforced by budget forcing, which works.

The one paid smoke run (Modality, cap off, 7 replies, 14 moves, $0.20) did **not** show thinking dropping on its own. It rose from 1k to 54k tokens per reply while Qwen built a wrong theory of the game, and no level was solved. Over the same first 14 moves, the same model through OpenCode thought far less:
- on the same provider (Chutes, 4 Nov), at most 7.6k tokens;
- on our vLLM (5 Nov), 11k;
- this run, 156k.

So the rise comes from this harness, not from the provider.

That is a single short run, but it is a warning. Three general fixes came out of it and are in the code; the run did not use them yet. Pilot commands are below, waiting for Adam's go.

## Evidence
### Design, and why
**Base: our own loop**, as a new framework `lean` (`frameworks/lean/`) with a new harness `lean` (`harnesses/lean.py`).
- Why not OpenCode: we must decide exactly what each request holds: no old thinking, a state rebuilt every call. Budget forcing also needs a second call with thinking off. OpenCode allows neither.
- Why not Pi: another dependency, with the same limits.
- Why not `my_agent` as is: its loop keeps a growing conversation. Here there is no conversation at all. Only its request code (`providers/chat.py`) was reused, without the key bank.

**One call = one reply, with the prompt rebuilt from the run's state.** Each call is the system prompt plus one message holding:
- the model's rule file `rules.py` and its notes;
- the board at the level start, if it differs from now;
- the current board, with row and column numbers;
- what the moves since the last reply did;
- the rule check, the planner's result and untried actions;
- the answer to its last query;
- its previous reply, without thinking.

Old thinking is never sent again (switch `keep_thinking`, default 0). Requests were 1.1–3.0k tokens in the smoke run. The 5 Nov run sent 318k input tokens over the same 14 moves.

**The model's job is rules and goal; the harness's job is bookkeeping and search.**
- The model writes `rules.py`: `step(board, action)` returns the next board, or None for "no rule yet"; `won(board)` is its goal guess.
- The tools run that file in a separate `python -I` process with a time limit. A broken, slow or printing file only gives an error line.
- No tool knows any game; every rule and goal comes from the model.

**A reply can play many moves.**
- `<act>ACTION3*3 ACTION2</act>` plays moves in order; `<act>PLAN</act>` plays the planner's plan.
- A sequence stops at a level end, or at the first move whose board the rules predicted wrong. A None prediction never stops it.
- `<rules>…</rules><act>PLAN</act>` installs the rules, plans and plays in one reply.

**Reply format:** blocks `<act>`, `<rules>`, `<notes>` and `<query>` in the answer text. Plain text rather than tool calls, so the format is the same with thinking on or off and on any provider, and Python needs no JSON escaping. A reply with no usable block gets one forced reply with thinking off.

### What each part answers in the audit
Audit: `thinking-audit-20261124/REPORT.md`, next to the repository.

| Part | Audit finding |
|---|---|
| Planner run by the harness from the board it holds, before the model thinks; its result is in the prompt | Hand search is 50% of all thinking and 68% of what a 4k cap cuts. 64% of hand search came after the model had written its own search script. |
| "No plan" worded as "your rules allow no plan … about your rules, not the level", with boards searched and the actions that never changed a board | With a wrong rule, a planner says "no plan" faster and with more authority. |
| Plan player that stops at the first surprise | Executors built by closed models (and once by Qwen). Playing a 158-move plan one call per move cost 21,685 thinking tokens. |
| Rule checker over every recorded move, run whenever rules or moves change; `won()` tested against level ends | Rule guessing is 17%, and more than half of the checked rule segments were wrong. |
| "No contradiction in N moves. That does not prove the rules right." | Wrong rules can fit every move so far. |
| "The same board and action gave different results" | Hidden state, animation and undo cannot be fitted by board-to-board rules. |
| Change report: moves, then every other changed cell as old->new, and "same board as before move N" | Misreads seed long wrong-rule thinking; undo was never recognised in three runs. |
| `<query>` move-log query | Tracking from memory: 40% of checked tracking segments were wrong. |
| Untried-action report | All three unfinished Knightoban runs failed on one untried action. |
| Old thinking dropped; rule file and notes always shown | Old thinking was 57–73% of all input on 5 Nov. |
| Forced reply when a reply has no block | Three 5 Nov IceCrates replies (101k tokens) ended with no action. |
| Thinking cap as a backstop | Looping is 5% of thinking, and no tool does that work. |

### How the cap is enforced
`thinking_cap`: `unlimited` (default, no cap), `4k`, `1k` or `off` (thinking disabled). `cap_method`: `auto`, `server` or `forcing`.
- **vLLM (`vast/<name>`), `server` (what `auto` picks there):**
  - The request carries `thinking_token_budget` at the top level, with `max_tokens` = cap + 8,000 for the answer. vLLM then forces the end-of-thinking string (vLLM docs, "Thinking Budget Control").
  - The server needs `--reasoning-parser qwen3`.
  - **Not tried on a real server yet.**
- **OpenRouter/Chutes, `forcing` (what `auto` picks there):** the probe showed Chutes ignores both cap fields (table below). Budget forcing works instead:
  - the first call has `max_tokens` = cap, so its thinking cannot pass the cap;
  - if it ends on the limit, a second call with thinking off (`reasoning.enabled: false`) gets the cut thinking as context and writes the answer.
- **`off`:** `reasoning.enabled: false` on OpenRouter (0 thinking tokens on Chutes), `enable_thinking: false` on vLLM.
- **Every reply records** its thinking tokens and `over_cap`. The count is the server's `reasoning_tokens`, or an estimate from characters when there is none. We trust the cap only where no reply is over it.

Probe, 24 Nov (`scripts/lean_cap_probe.py`, 5 calls, $0.0102): a prompt that asks for long thinking, a cap of 300 tokens, the reply pinned to Chutes.

| Request | Finish | Thinking tokens | Cap held? |
|---|---|---|---|
| `reasoning.max_tokens: 300` | stop | 1,713 | no |
| `thinking_token_budget: 300` (top level) | length (at `max_tokens` 3,000) | 3,001 | no |
| `reasoning.enabled: false` | stop | 0 | yes (thinking off) |
| forcing, call 1: `max_tokens: 300` | length | 301 | yes |
| forcing, call 2: thinking off, cut thinking in the prompt | stop | 0 | answered (95 primes) |

### Tools and their switches
All tools are on by default. Each can be turned off alone, as a framework option and as a flag of `python -m harnesses.launch --framework lean`.

| Tool | Runs | Off with |
|---|---|---|
| Change report (event lines; off: only the actions are listed) | every move | `--no-changes` |
| Rule checker (all recorded moves; `won()` against level ends; contradictions) | before each call, if rules.py or the moves changed | `--no-checker` |
| Planner (breadth-first; at most `--plan-states` boards and `--plan-seconds` s) | before each call, if rules.py or the board changed; on `<act>PLAN</act>` | `--no-planner` |
| Plan player (stops at the first wrong prediction) | while a sequence plays | `--no-player` |
| Untried actions (this level; with the tiles now on screen) | before each call | `--no-untried` |
| Move-log query (`move N`, `moves A-B`, `action X`, `tile T`) | on `<query>` | `--no-movelog` |
| Autoplay (play a found plan without asking the model) | before each call | off by default; `--autoplay` |
| Old thinking shown again | — | default 0; `--keep-thinking N` |

Other options: `--max-replies`, `--recent` (earlier replies shown again, default 1), `--temperature`, `--start-level`, `--stop-after-levels` and `--one-level`.

### Records
A run folder holds the baseline records (`transitions.jsonl`, `frames/`, `agent_files/`, `result.json`), and the workbench catalog lists it as framework `lean` (checked on a Docker run). Every model call is in `calls/`, exactly as sent and received.

It also holds:
- `replies.jsonl`: one line per reply, with thinking tokens, calls, cap, the moves asked and played, and why a sequence stopped;
- `thinking_stats.json`, also under `lean` in `result.json`;
- `rules.py`, `notes.md` and `world_model.md`.

`thinking_stats.json` gives per reply: the median, p90 and max, the share of replies over 4k, and the share of thinking beyond each reply's 4,000th token. It also gives thinking per move and per solved level, and input, output, calls and cost.

### Tests
33 offline tests, `frameworks/lean/tests/`:
- `test_tools.py`: the change report, the rule checker and planner on synthetic boards (fit, mismatch, `won()` against level ends, errors, None, the state limit, a hanging rule file, `view()`), the move-log query, untried actions, contradictions, reply parsing, and system-prompt switches. It also checks that no game words appear in the prompt.
- `test_recorded.py`: 60 recorded Modality moves and 80 recorded IceCrates moves (5 Nov runs) replayed through the player. The change report is checked on every move; undo and RESET are named "same board as before move N"; the checker runs on real moves. It also covers the state message, the level-start board, keeping thinking, and game-service failures.
- `test_session.py`: the harness against a fake OpenAI-compatible server: request fields for each cap, server-cap violation, budget forcing, thinking off, the forced action, the OpenRouter body, OpenRouter `4k` + `auto` resolving to budget forcing (`max_tokens` 4000), and the Chutes check (a reply from another provider ends the whole run on the first reply, with no retry). It also checks that the lean harness refuses other frameworks, and that calls, raw replies and events are recorded.
- `test_loop.py`: a full run against the local game service with a scripted fake model. It covers exploring, a wrong rule file stopping at the first surprise, a reply with no block (followed by a forced reply), a query, an impossible plan, then solving Modality level 1. It runs only when `LEAN_TEST_BACKEND` is set.

Last run (24 Nov, own game service on port 8100):

```
LEAN_TEST_BACKEND=http://127.0.0.1:8100 pytest frameworks/lean/tests
  33 passed in 23.71s
pytest tests/harnesses frameworks tests/workbench   (no game service: test_loop skipped)
  431 passed, 1 skipped, 1 warning, 7 subtests passed in 69.72s
```

The same scripted run also went through the real launcher in Docker (`--framework lean --harness lean --model vast/fake`): 1 level, 12 moves, 6 replies, `reason=level_target_reached`.

### Smoke run (paid, OpenRouter, pinned to Chutes)
`output/lean/smoke-20261124-modality-uncapped-2`: Modality, all tools, cap `unlimited`, effort xhigh, 40 moves, 30 replies, 40 min. It ended on the wall-clock limit after 7 replies and 14 moves, with no level solved. (A first attempt ended after 1 move because my local game service died. The harness now reports a game-service error and ends only after 3 in a row.)

| Reply | 1 | 2 | 3 | 4 | 5 | 6 | 7 |
|---|---|---|---|---|---|---|---|
| Thinking tokens | 1,018 | 13,932 | 10,172 | 17,739 | 23,920 | 34,711 | 54,401 |
| Moves played | 5 | 2 | 2 | 3 (plan, stopped at a surprise) | 1 (plan, stopped) | 1 | 0 |

Same model, Modality, agent-driven, effort xhigh:

| | Lean smoke (Chutes), first 14 moves | 4 Nov OpenCode (Chutes), first 14 moves | 5 Nov OpenCode (our vLLM), first 14 moves | 5 Nov, whole run (467 moves, 4/4) |
|---|---|---|---|---|
| Model calls | 7 | 17 | 21 | 505 |
| Thinking tokens | 155,893 | at most 7,649 (all completion tokens; Chutes then reported no thinking count) | 11,085 | 168,430 |
| Per call: median / max | 17,739 / 54,401 | at most 257 / 1,275 | 190 / 4,095 | 26 / 23,528 |
| Calls over 4k | 86% | 0 | 1 of 21 | 2.2% |
| Input tokens | 15,722 | 190,223 | 318,345 | 50.6M |

The 4 Nov run is `output/workbench/20261104T171137-800-xhigh-3games-2baselines-2da872e3/run-0001`; the 5 Nov run is `…20261105T080749-vast-4x5090-800-xhigh-merged/run-0001`. Both were cut at the time of each run's 14th move, from their `calls/`.

What happened:
- Replies 1–4 worked as designed:
  - probes of several moves;
  - a rule file from reply 1 (first a stub, then "the tile swaps with its neighbour" plus a goal guess);
  - `<act>PLAN</act>`, which stopped at the first wrong prediction.
- At moves 12–13 the player stepped onto another kind of floor, and its tile number changed. The change report printed only "tile 4 appeared at (1,2); tile 7 appeared at (2,2)", losing what the cells were before. Qwen built a theory of merging tiles and a sorting goal on it, made its own planner useless with it, and went back to tracking moves by hand: "I keep making tracking errors. This is too error-prone without a simulator."
- Every reply also re-derived the whole situation from scratch ("Let me analyze what I know so far"). This is the proposal's risk: dropped thinking paid back by re-thinking.

Fixes made after the run. All are general, and the run did not use them yet:
1. The change report lists every cell no move explains as "(r,c) old->new". The same move now reads "cells changed: (1,2) 6->4, (2,2) 1->7".
2. A moved tile says what its new cell held and what its old cell now shows. Qwen also misread a shorter first wording of this ("onto 2, leaving 2").
3. Other changes:
   - the status says the move budget is one budget for the whole game;
   - the board at the level start is shown;
   - the system prompt asks for an early rough rule file, says a None prediction never stops a sequence, and says to try several actions per reply;
   - a `keep_thinking` switch measures re-thinking.

Paid calls in all (all from Chutes): 14 calls, 18,645 prompt tokens, 177,045 completion tokens (166,658 of them thinking), **$0.2197**.

### Known risks
- **The smoke run's thinking rose rather than fell, about 20 times the old harness's on the same provider.** It is one run of 14 moves, in the hardest phase (Modality's hidden floor rule). Likely causes: every reply makes a whole decision from scratch, with no history; the lossy change report (now fixed); and a prompt that asks for rules and a goal every time. The pilot has to show whether the fixes and the cap change this.
- **The fixes made after the smoke run are untested on the real model**, and so is the 4k condition: with a smoke median of 17.7k, nearly every capped reply will be cut at 4,000 tokens and answered by a second, thinking-off call.
- **`--max-wall-seconds` is not a hard limit.** It is checked between replies, so the smoke run took 3,153 s on a 2,400 s limit. Killing the launcher process also left the container running; it ended by itself after the reply in progress.
- **`thinking_stats.json` counts the cost only of calls that returned a reply.** The totals above come from `calls/`.
- **A fixed rule-file shape is a new demand on a small model.** With a wrong `step`, the planner and the player are confidently wrong, and the wording is the only guard.
- **Board-to-board rules cannot model hidden state or history** (undo, a lifted crate). The checker shows these as contradictions. The model can return None or leave the action out of `ACTIONS`; `view(board)` can hide animation.
- **Dropped thinking may be paid back by re-thinking** (seen in the smoke run). `--keep-thinking 1` tests this.
- **Multi-move replies raise per-reply thinking** even when thinking per move falls. Compare per move and per solved level too.
- **Budget forcing also cuts a long answer** (for example, a rule file written after 3,500 tokens of thinking). It is then rewritten with thinking off, which costs one extra call.
- **The vLLM `thinking_token_budget` path is untested.**
- The planner is plain breadth-first search; a long level (158 moves) can hit its state or time limit, which is reported as a limit.
- Chutes generates about 50 tokens/s, so uncapped replies took 3–15 minutes each.

### Changes outside the new folders
- `harnesses/registry.py`: harness id `lean` (providers `openrouter` and `vast`), added as single lines next to where the main checkout has uncommitted `my-agent` lines.
- `frameworks/registry.py`: framework `lean`.
- `tests/workbench/test_runs_api.py`: the expected framework list now includes `lean`.
- `scripts/lean_cap_probe.py`: the cap probe.

## Next
Pilot, waiting for Adam's go. It is one game, two conditions, the same settings otherwise. Run it from a checkout of this branch, with `OPENROUTER_API_KEY` in `.env` and the game service on port 8000. Each run is limited to 50 moves and about 3 hours; the time limit is checked between replies, so a run can go one reply over. A rough estimate from the smoke run: well under $1 per run. The uncapped run is likely to reach the time limit.

```powershell
# 1. All tools, no cap
uv run python -m harnesses.launch --framework lean --harness lean --model openrouter/qwen/qwen3.8-27b --provider chutes --effort xhigh --game-id ps_modality-v1 --backend-url http://127.0.0.1:8000 --max-steps 50 --thinking-cap unlimited --max-wall-seconds 10800 --output-dir output/lean/pilot-modality-tools-uncapped

# 2. All tools, 4k cap (budget forcing on OpenRouter)
uv run python -m harnesses.launch --framework lean --harness lean --model openrouter/qwen/qwen3.8-27b --provider chutes --effort xhigh --game-id ps_modality-v1 --backend-url http://127.0.0.1:8000 --max-steps 50 --thinking-cap 4k --max-wall-seconds 10800 --output-dir output/lean/pilot-modality-tools-4k
```

On the self-hosted vLLM, the 4k cap is enforced by the server instead: replace `--model … --provider chutes` with `--model vast/<served-name>`, and set `VAST_LLM_BASE_URL`. vLLM needs `--reasoning-parser qwen3`.

A third condition worth a run if the pilot repeats the smoke result: `--keep-thinking 1` (does keeping the last reply's thinking stop the re-thinking?).

Reading of the brief: "cap OFF" (Adam's update) is taken as `--thinking-cap unlimited`, the default. `--thinking-cap off` means thinking disabled.

Read each run's `thinking_stats.json`, `replies.jsonl` and `result.json`.
