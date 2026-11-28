# 2026-11-28: where a job's cycles go, and a DMA at one beat per cycle

**Status:** MEASURED. Reproduced on the author's machine (Icarus Verilog 14.0
devel, `s20260301-174-gc7530dbcc`): regression 39/39, throughput check passes,
and the digits sweep matches below exactly. Also measured in a second
environment (Icarus 12.0 and 14.0), including the Fashion-MNIST sweep.
**Commit:** `7c7d4ec` ("DMA: scratchpad takes one 64-bit beat per cycle
(even/odd bank halves); job profiler; cycle model 771/570"); neurocore-accel
`f61b6fe`.
**Follows:** [2026-11-28 Fashion-MNIST](2026-11-28-fashion-tile-policy.md). That
entry's "Next" asked why 2:4 gives only 1.32× per job when compute is 1.80×
faster.

## Question

Where does a job's time go, and what keeps 2:4's per-job speedup at 1.32× when
it halves the multiplies?

## Method

`verification/tb/profile_tb.sv` runs one dense and one 2:4 job with write-back
through `accelerator_top` and puts every cycle in exactly one bucket, using the
scheduler, sequencer and transfer-engine states: descriptor fetch, dispatch, DMA
transfer, compute start-up, compute, write-back, completion. A histogram of the
transfer engine's states then located the DMA time.

## Findings

1. **Before the change** (cycles per job):

   | Phase | Dense | 2:4 |
   |---|---|---|
   | descriptor fetch + check, dispatch | 27 | 27 |
   | DMA into the scratchpads | 214 (64 beats) | 190 (56 beats) |
   | compute start-up | 4 | 69 |
   | compute | 581 | 322 |
   | write-back | 64 | 64 |
   | completion | 1 | 2 |
   | **total** | **891** | **674** (1.32×) |

   Compute is 1.80× faster with 2:4. The roughly 310 cycles around it don't
   shrink at all.
2. **The DMA wasn't limited by memory.** 208 of its 214 cycles were spent in
   the transfer engine's `WAIT_DATA`, draining its FIFO. The scratchpad
   controller wrote each 64-bit beat as two 32-bit writes
   (IDLE → WRITE_LOW → WRITE_HIGH), so it accepted one beat every 3 cycles:
   64 × 3 = 192, plus burst turnaround.
3. **The fix.** Each scratchpad bank is split into an even-word half and an
   odd-word half, each with the usual two ports (DMA, compute). A 64-bit beat
   always covers one even word and the odd word after it, so the controller
   writes both halves in one cycle and accepts a beat every cycle. No third
   write port is needed, so the structure stays realistic for SRAM. Total
   storage is unchanged; the controller gains one pipeline register (64 bits
   of data plus address).
4. **After the change:**

   | | before | after |
   |---|---|---|
   | DMA, dense / 2:4 | 214 / 190 | 94 / 86 |
   | job with write-back, dense / 2:4 | 891 / 674 | 771 / 570 (1.35×) |
   | `accelerator_top_tb`, dense / 2:4 (no write-back) | 826 / 610 | 706 / 506 (1.40×) |
   | CPU test program (`riscv_pipeline_tb`) | 3,209 | 2,761 |

5. **End to end**, with accuracy and bit-exactness unchanged at every point:

   | digits (360 images) | 2:4 tiles | accuracy | cycles / image before | after |
   |---|---|---|---|---|
   | τ 1.01 | 0/40 | 96.39% | 4,573 | 3,973 |
   | τ 0.95 | 1/40 | 96.39% | 4,546 | 3,948 |
   | τ 0.92 | 2/40 | 95.83% | 4,519 | 3,923 |
   | τ 0.90 | 9/40 | 95.83% | 4,329 | 3,747 |
   | τ 0.88 | 15/40 | 96.39% | 4,166 | 3,596 |
   | τ 0.85 | 29/40 | 95.83% | 3,786 | 3,244 |
   | τ 0.80 | 38/40 | 95.83% | 3,542 | 3,018 |
   | τ 0 | 40/40 | 95.83% | 3,488 | 2,968 |

   Dense → all 2:4 goes from 1.31× to 1.34×, and every point is 13–15% faster.
   Fashion-MNIST (second environment only, 960 images, 960/960 bit-exact for
   all 6 models) shows the same: dense 12,174 → 10,554 and all-2:4
   9,245 → 7,841 cycles per image (1.35×).
6. **The cycle model is now exact.** Accelerator-busy cycles equal
   `nbatch × Σ(771 per dense job, 570 per 2:4 job)` exactly in every run, for
   example 45 × 40 × 771 = 1,387,800 for dense digits. The compilers now use
   these constants.

## Verification

- `profile_tb` passes only if the DMA moves a beat in under 2 cycles on
  average, for both job types.
- The negative control `-DSPAD_SERIAL_WRITE` restores the old controller and
  must fail that check.
- The full regression stays green: neurocore 39/39 (11 negative controls) and
  neurocore-accel 22/22, on Icarus 12 and 14. All functional and bit-exact
  checks are unchanged.
- The unit testbenches still exercise the controller's original serial mode
  (`PAIR_WRITE = 0` is the default).
- Icarus 14 caught a declaration-order error in the first version of
  `profile_tb`; it was fixed before delivery.

## Limits

- Cycles only: area and clock speed after the change haven't been re-measured
  (synthesis not re-run).
- The memory model's 3-cycle latency and one outstanding request are modelling
  choices; with real memory the DMA share could be larger or smaller.

## Reproduce

```sh
git checkout 7c7d4ec
sh scripts/run_tb.sh profile_tb && grep PROFILE results/profile_tb.log
DEFS="-DSPAD_SERIAL_WRITE" sh scripts/run_tb.sh profile_tb && grep PROFILE results/profile_tb.log   # old path
sh scripts/run_nn_sweep.sh
```

## Next

- **The 2:4 compute start-up (69 cycles):** the sparse sequencer waits in
  `SEQ_START_COMPUTE` until the compute block reports busy. Find out why, and
  remove or overlap it.
- **Overlap jobs:** fetch the next descriptor and load its operands while the
  current job computes, and write back during the next job. This needs
  double-buffered scratchpads, plus a dependency check for when a job reads
  what the previous one is still writing back. PREDICTED steady state:
  ~585 / ~391 cycles per job, ~1.5×.
