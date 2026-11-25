---
date: 2026-11-26
title: Hybrid2 - the council's instructions 1-15, free sweeps, wrapped up before the paid probe
threads: [qwen-harness]
runs: [output/hybrid2/sweeps/i, output/hybrid2/sweeps/ii, output/hybrid2/sweeps/iii, output/hybrid2/sweeps/iv]
commits: [0a19a3a, 2cb2a55, 8334ff5, ff27a0d, be29fac, 6a18559]
docs: [docs/board/2026-11-24-lean-harness.md, frameworks/hybrid2/README.md, frameworks/hybrid2/games.json]
reconstructed: false
---
## Did
- Implemented the council decision's instructions 1-15: the bug fixes, the dead-end RESET, the cuts, one open goal question with its trigger, the fake arms, the credit count, and a second sealed set of 24 games.
- Ran free sweeps (i)-(iv) on the 27 dev games, seeds 0-2, Qwen off and exploration only.
- Ran the fake checks: echo replay, an over-15k reply, a malformed reply.
## Found
- Qwen off: 21/20/18 after the bug fixes (pass: 59 >= 53), 22/18/17 after the restore fix, 19/18/19 after the cuts, 21/17/17 without animation merging; exploration only 13-19 per seed.
- okosban 5/11 in every seed; the four loop games explore under half their moves after the fixes.
- Echo and dropped answers replay the Qwen-off run move for move.
## Decided
- All three cuts stay: no total fell below (i)'s seed range.
- Wrapped up at Adam's request; no paid call.
## Next
- Unfinished: the instruction-13 arms (Qwen off seeds 3-4, random fake seeds 0-2) on all 27 games; then step 17 on Adam's go (probe, pilot, dev grid, sealed sets).
