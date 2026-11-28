# 2026-11-28: the 2:4 start-up, operands captured during the DMA

**Status:** MEASURED. Reproduced on the author's machine (Icarus Verilog 14.0
devel, `s20260301-174-gc7530dbcc`): neurocore regression 40/40,
neurocore-accel 23/23, profile and digits sweep identical to below. Also
measured in a second environment (Icarus 12.0 and 14.0), including the
Fashion-MNIST sweep.
**Commit:** `3d8a88a` ("2:4 operands captured during the DMA: start-up 69 -> 4
cycles, 2:4 job 504 cycles; cycle model 771/504"); neurocore-accel `a949f04`.
**Follows:** [2026-11-28 DMA](2026-11-28-dma-one-beat-per-cycle.md). After that
change, the largest cost that 2:4 had and dense didn't was a 69-cycle start-up
before compute (dense: 4).

## Question

What does the 2:4 path do for 69 cycles between the end of the DMA and the
start of compute?

## Finding

`profile_tb` put all 69 cycles in the sparse sequencer's `SEQ_START_COMPUTE`,
which waits for the datapath to report busy. The 2:4 compute engine
(`sparse_compute_8x8_controller`) works from its own operand registers
(compressed A, B and metadata), not from the scratchpads. After the DMA had
written the scratchpads, `sparse_datapath_8x8_wrapper` copied them into those
registers one element per cycle: 64 reads for B (the longest stream), plus
2 cycles of read latency and a few state changes. The dense engine reads its
scratchpads directly, so it never had this step.

## Change

Every DMA write into the 2:4 scratchpad is now also written into the matching
operand register at the same moment: bank 0 → compressed A, 1 → B,
2 → metadata. Paired writes fill two registers at once. When the transfer
completes, the registers are already full, so the copy loop is skipped and
compute starts.

- No storage is added; the same registers are loaded earlier.
- The scratchpad writes are unchanged.
- Timing: the last DMA word reaches the registers two cycles before the
  datapath can see that the transfer is complete.
- `-DSPARSE_READBACK` restores the copy loop.

## Results

Cycles per job, with write-back (`profile_tb`):

| | dense | 2:4 |
|---|---|---|
| fetch + check + dispatch | 27 | 27 |
| DMA | 94 | 86 |
| compute start-up | 4 | **4** (was 69) |
| compute | 581 | 322 |
| write-back | 64 | 64 |
| **total** | **771** | **504** (was 570) |

Across the day's two changes:

| | start of day | after DMA fix | after this change |
|---|---|---|---|
| 2:4 job (with write-back) | 674 | 570 | 504 |
| per-job 2:4 speedup | 1.32× | 1.35× | 1.53× |
| `accelerator_top_tb`, dense / 2:4 | 826 / 610 | 706 / 506 | 706 / 440 (1.60×) |
| CPU test program | 3,209 | 2,761 | 2,629 |

Digits, end to end (360 images; accuracy and bit-exactness unchanged at every
point):

| τ | 2:4 tiles | accuracy | cycles / image | chip = reference |
|---|---|---|---|---|
| 1.01 | 0/40 | 96.39% | 3,973 | 360/360 |
| 0.95 | 1/40 | 96.39% | 3,940 | 360/360 |
| 0.92 | 2/40 | 95.83% | 3,906 | 360/360 |
| 0.90 | 9/40 | 95.83% | 3,673 | 360/360 |
| 0.88 | 15/40 | 96.39% | 3,472 | 360/360 |
| 0.85 | 29/40 | 95.83% | 3,005 | 360/360 |
| 0.80 | 38/40 | 95.83% | 2,705 | 360/360 |
| 0 | 40/40 | 95.83% | 2,638 | 360/360 |

Dense → all 2:4 is now **1.51×** per image; the original measurement at
`45083ee` was 1.31×. Fashion-MNIST (second environment only, 960 images, all
6 models 960/960 bit-exact) shows the same: 10,554 → 6,950 cycles per image,
**1.52×**. Accelerator-busy cycles equal `nbatch × Σ(771 dense, 504 2:4)`
exactly in every run.

## Verification

- `profile_tb` now also requires a compute start-up of at most 8 cycles for
  both job types.
- `-DSPARSE_READBACK` must fail that check, and it does (69 cycles).
- Every functional check is unchanged and passes: write-back, accumulate,
  ReLU, the shared-memory tests, the random sweeps, the ISA tests, and both
  neural networks bit-exact.
- The capture also works with the older serial scratchpad path
  (`-DSPAD_SERIAL_WRITE`), so the two changes are independent.

## Limits

- Cycles only; area and clock speed after the change aren't re-measured.
- The scratchpad copy is now written but never read on the 2:4 path. It's
  kept so the interfaces and unit tests don't change, and it could be removed
  to save area.

## Reproduce

```sh
git checkout 3d8a88a
sh scripts/run_tb.sh profile_tb > /dev/null; grep PROFILE results/profile_tb.log
DEFS="-DSPARSE_READBACK" sh scripts/run_tb.sh profile_tb > /dev/null; grep PROFILE results/profile_tb.log   # old path
sh scripts/run_nn_sweep.sh
```

## Next

What remains around compute is about 180 cycles per job for both types:
descriptor fetch, DMA and write-back, still run one after another.
Overlapping consecutive jobs (loading job N+1 and writing back job N while
the next compute runs) would hide most of it. PREDICTED steady state:
~585 dense / ~326 2:4 cycles per job, ~1.8×. That needs double-buffered
operand storage and a check for when a job reads what the previous one is
still writing back.
