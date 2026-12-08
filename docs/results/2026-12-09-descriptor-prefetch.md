# Descriptor prefetch (2026-12-09)

**Status:** VERIFIED in the sandbox (CPU repo regression 59/59 checks as
expected, accelerator repo 36/36). To be re-measured on the author's machine.

## Problem
After activation reuse, an 8-lane job spends 26 cycles between hand-over and
the next load: 3 in the top-level sequencer, 18 reading the 8-word descriptor,
4 in the descriptor controller. For a 2:4 job that hits in the reuse buffers
(load 42 cycles, compute 46), that is over a third of its time.

## Change
While a job runs (sequencer in TOP_WAIT_JOB) and another is queued, the fetch
unit reads the queued job's descriptor. When the running job hands over, the
sequencer goes from TOP_IDLE straight to TOP_WAIT_JOB and gives the controller
the prefetched descriptor. A launch waits if a prefetch is still running. The
CPU's descriptor-table stores wait while a job is queued (existing guard) and
while a prefetch runs (desc_fetch_busy now includes it), so a prefetched
descriptor cannot go stale. Load-to-load gap after a hand-over: 27 → 8 cycles
(cycle model: FETCH_GAP_PF). `-DNO_DESC_PREFETCH` restores the old behaviour.

## Bug found by the cycle model
With prefetch, digits tau 0.85 on 8 lanes ran 6,840 cycles against a
prediction of 6,810 (2 batches). A trace showed a 2:4 job missing in the reuse
buffers in batch 2 where it hit in batch 1: a tag written in the same cycle as
a write-back hit the old tile in that entry was checked against the old tile
and dropped. Results were correct (a miss reloads); only time was lost. Fixed
by checking a replaced entry against its new tile. Chip = model again in every
run, 2 and 3 batches.

## Results (8 lanes; accelerator-busy cycles per image)
| model | before reuse | reuse | + prefetch |
|---|---|---|---|
| digits, all dense | 643 | 503 | 477 |
| digits, all 2:4 | 593 | 432 | 365 |
| Fashion, all dense (960 images) | 1,706 | 1,310 | 1,244 |
| Fashion, all 2:4 (960 images) | 1,579 | 1,125 | 948 |
| Fashion, 81/108 tiles 2:4 | 1,614 | 1,254 | 1,082 |

- Dense ÷ 2:4: 1.08× → 1.16× → **1.31×** (digits and Fashion).
- Digits sweep, 360 images, cycles per image incl. CPU: 585 / 587 / 584 / 579 /
  571 / 534 / 489 / 474 (tau 1.01 → 0.0), all bit-exact 360/360. Mixed models
  now fall steadily with more 2:4 tiles.
- Fashion, 960 images, incl. CPU: dense 1,366, 81 tiles 1,204, all 2:4 1,070.
- 1 lane unchanged (3,041 / 1,765): compute-bound.

## Area (unbuffered, sandbox Yosys 0.71)
1 lane 310,162 → 310,594 µm² (+0.14%); 8 lanes 458,696 → 458,968 µm² (+0.06%).

## Verification
All existing tests pass in both builds; `-DPREFETCH_WRONG_INDEX` (prefetch the
running job's descriptor) fails `overlap_tb` and `reuse_tb`; the cycle model
matches the chip exactly in every NN run.
