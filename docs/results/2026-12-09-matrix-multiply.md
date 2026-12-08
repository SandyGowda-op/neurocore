# Larger workload: matrix multiply up to 96×96×96 (2026-12-09)

**Status:** VERIFIED in the sandbox (regression 63/63 checks as expected). To be
re-measured on the author's machine.

## Why
The two networks are 40 jobs per batch and fit in the 128-entry descriptor
table. The question: do the speed-ups, the cycle model and the hazard guards
hold for a workload 40× larger, with the CPU writing every descriptor?

## Setup
C = A × B, int8 operands in [-128, 127], int32 results. A is dense or pruned
2:4 along K (2 random survivors per group of 4) and then run entirely on the
2:4 path. One job = one 8×8×8 tile; order: output-column tile outer, K-tile
middle, row tile inner (consecutive jobs share B). The CPU program streams all
jobs through descriptor entry 0: per job 2-3 stores + START, srcB and flags once
per K-tile. Memory: A, B, C tile-packed (256 B per tile); 96³ uses 108 KB of
128 KB. Check: every word of C against a Python reference.

## Results (accelerator-busy cycles per job; all runs bit-exact, chip = model exactly)
| size | jobs | 1 lane dense | 1 lane 2:4 | 8 lanes dense | 8 lanes 2:4 |
|---|---|---|---|---|---|
| 16³ | 8 | 605.0 | 348.9 | 115.9 | 91.4 |
| 32³ | 64 | 584.9 | 329.7 | 92.8 | 70.7 |
| 48³ | 216 | 582.9 | 327.8 | 89.3 | 68.0 |
| 64³ | 512 | 582.4 | 327.3 | 87.9 | 67.0 |
| 80³ | 1,000 | 582.2 | 327.2 | 87.3 | 66.5 |
| 96³ | 1,728 | 582.1 | 327.1 | 86.8 | 66.2 |

- 2:4 speed-up at 96³: 1.78× (1 lane), 1.31× (8 lanes): the same as the networks.
- Throughput including CPU cycles, 96³: 1 lane 0.88 (dense) / 0.78 (2:4) MACs
  per cycle of 1; 8 lanes 5.89 / 3.86 MACs per cycle of 8 (2:4 does half the MACs
  for the same matrix size: 7.7 dense-equivalent MACs per cycle).
- Small sizes cost more per job (start-up, last write-back); from 48³ on the
  per-job time is flat.

## Ablation, 8 lanes, 96³ (cycles per job, dense / 2:4, ratio)
| build | dense | 2:4 | dense ÷ 2:4 |
|---|---|---|---|
| no reuse, no copy, no prefetch | 125.1 | 116.1 | 1.08 |
| + activation reuse | 88.4 | 111.5 | 0.79 |
| + 2:4 write-back result copy | 88.4 | 73.9 | 1.20 |
| + descriptor prefetch | 86.8 | 66.2 | 1.31 |

Reuse alone makes 2:4 slower than dense: with shorter loads the 2:4 path waits
for its own write-back. The result copy and the prefetch are what let 2:4 pull
ahead.

## Verification findings
- The CPU keeps the queue full: chip = model exactly in every run, although the
  model assumes the next job is always queued.
- Single-entry streaming needs the descriptor-store guards. Removing both
  (`NO_QDESC_GUARD` + `NO_DESC_STORE_GUARD`): 896/1024 words of C correct.
  Removing only `NO_QDESC_GUARD` passes **with** prefetch (the prefetch reads the
  queued descriptor while stores still wait, so later stores hit an entry that
  has already been read) but fails without prefetch (`NO_DESC_PREFETCH`):
  896/1024. Both are new negative controls.
- New regression checks: 32³ 2:4 (1 lane) and 64³ dense (8 lanes), bit-exact and
  chip = model; plus the 2 controls. Total 63 checks, 22 negative controls.
