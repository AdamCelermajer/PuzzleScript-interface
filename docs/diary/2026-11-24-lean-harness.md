---
date: 2026-11-24
title: Lean harness for Qwen, 15k-thinking rule, Stage 1 and arm A'
threads: [qwen-harness]
runs: []
commits: [96252fd, 1052fd3, 4661ae6, e799ca8, d2f16f0, dca0cfb, f670f84, 8a05054, d99e42d, 0cb6c13]
docs: [docs/board/2026-11-24-lean-harness.md]
reconstructed: false
---
## Did
- Built the lean framework and harness for Qwen 3.8-27B. Every call rebuilds a compact state; the harness runs the planner, rule checker, change report and untried-action report; a reply can play a whole plan; there is a thinking cap.
- Implemented the council's work order: a streamed 15k-thinking FAIL with fail files, the board picture, planner and checker reports, the level move log, no lost replies, a sandboxed rule file, stats, an offline smoke replay and correct Modality rules as test data.
- Ran the Step 0 probe on Chutes (2 calls), Stage 1 (7 runs) and arm A' (`--rules optional`, 3 runs). All on OpenRouter pinned to Chutes; $1.19 in paid calls in all.
## Found
- Step 0: Chutes ignores `reasoning.max_tokens` and `thinking_token_budget`, and budget forcing works. It streams about 2.5 tokens per thinking chunk, and a cut call is billed up to the cancellation.
- Stage 1 (Modality level 1): no-go.
  - The uncapped lean runs FAILed on the 15k rule in 3 of 3, after 10–19 moves.
  - The 4k cap held in every reply, but solved 0 of 2.
  - The old OpenCode baseline solved level 1 at move 41, with at most 3,780 thinking tokens per call, and wrote no rule file.
- Arm A': FAILs in 3 of 3, at replies 3, 8 and 5. Every run wrote `rules.py` anyway (at replies 2–4); two read the board as a sliding number puzzle and hand-planned a sort after the planner hit its limit.
- The correct Modality rule file fits every recorded move. The planner finds the shortest plans (6/33/66/158 moves) within 5,406 boards. The file needs a tile-number table, and the floor under the player is hidden state.
## Decided
- The 15k rule ends a run as a FAIL (Adam).
- The early cut is chunks (7,110) or characters (75,000), whichever comes first, calibrated on 161 recorded replies so it never fires below 15k.
- `--rules optional` is the default; `--rules required` keeps the Stage 1 prompt.
- No level-3 run and no Stage 2, because A' failed its gate.
## Next
- Test a run with no rule file at all (`--rules off`: no rule file, checker or planner in the prompt; 3 runs, about $0.25), which is the setup closest to the old baseline.
- If those still FAIL, test `--keep-thinking 1` (the old baseline kept its thinking and made one small step per call).
