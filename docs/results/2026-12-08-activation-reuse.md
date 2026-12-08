# Activation reuse (2026-12-08)

**Status:** VERIFIED in the sandbox (Icarus 12, the CPU repo's regression 58/58,
accelerator repo 35/35). To be re-measured on the author's machine.

## Problem
With 8 MAC lanes every job is load-bound: loading a job's operands (97 cycles
dense, 88 cycles 2:4, plus 27 to fetch the next descriptor) takes longer than
computing it (84 / 46). Half of each load is the activation tile B, which in a
layer is the same for every output tile.

## Change
- **Compiler:** each layer's jobs run K-tile first (`JOB_ORDER=k`, default), so
  the jobs sharing an activation tile are consecutive. The CPU program patches
  the per-batch `srcB` fields by descriptor index.
- **Hardware:** two B buffers per subsystem with tags (address, k, cols,
  bytes per element). A hit skips the B transfer. A miss loads B into the
  buffer the subsystem's previous job did not use. Tags are dropped by any
  write-back word inside the tile and by any CPU store through the window.
- **8 lanes:** a 2:4 write-back reads a copy of the results taken when it
  launches (2,048 flip-flops), so the next 2:4 compute no longer waits for it.
  This became the 2:4 bottleneck once loads got shorter.
- **Cycle model:** `batch_cycles` tracks the tags (LOAD on a hit: 51 / 42) and
  drops the 2:4 write-back wait when the copy is built. Chip = model exactly
  in every run below.

## Results (accelerator-busy cycles per image, 8 lanes)
| model | before | reuse | + result copy |
|---|---|---|---|
| digits, all dense | 643 | 503 | 503 |
| digits, all 2:4 | 593 | 576 | 432 |
| Fashion, all dense (960 images) | 1,706 | 1,310 | 1,310 |
| Fashion, all 2:4 (960 images) | 1,579 | 1,530 | 1,125 |

- Dense ÷ 2:4 on 8 lanes: 1.08× → 1.16× (digits and Fashion).
- Digits sweep, 360 images, cycles per image including the CPU: dense 751 → 611,
  all 2:4 702 → 541; every model bit-exact 360/360.
- Fashion, 960 images, 8 lanes: dense 1,433, 81/108 tiles 2:4 1,376, all 2:4
  1,247 cycles per image (incl. CPU); accuracy unchanged (bit-exact).
- 1 lane: unchanged (3,041 / 1,765): loads were already hidden behind compute.
- Mixed layers gain less: each subsystem holds its own copy of an activation
  tile, so a K-group with both kinds loads B twice (digits, 9/40 tiles 2:4:
  630 cycles per image incl. CPU, more than all dense).

## Area (unbuffered, sandbox Yosys 0.71, Nangate45)
1 lane 302,602 → 310,162 µm² (+2.5%); 8 lanes 434,433 → 458,696 µm² (+5.6%).

## Verification
`reuse_tb`: a 48-job stream (dense and 2:4 mixed at random, 3 weight × 3
activation tiles, biased to repeat B), all 48 results checked; invalidation by
a write-back over a tagged tile and by CPU stores, dense and 2:4; 5 seeds, both
builds. Negative controls: `-DNO_REUSE_INVALIDATE` (stale tile used: fails) and
`-DREUSE_WRONG_TARGET` (miss overwrites the computing job's B: fails on 1 lane;
on 8 lanes the compute finishes before the overwrite lands, so this control
does not fail there). Testbenches that write memory through a backdoor now drop
the tags (accelerator_top_tb, accumulate_tb, relu_tb, nn_tb chunk loads); the
accumulate/ReLU cycle comparisons drop them before the reference job so both
jobs load B.

## Limits
- The 2:4 advantage on 8 lanes stays small (1.16×): a 2:4 job still loads its
  weights and pays the 27-cycle descriptor fetch, and dense jobs are now
  compute-bound at about 85 cycles.
- Reuse assumes only the write-back and the CPU window write the shared memory.
