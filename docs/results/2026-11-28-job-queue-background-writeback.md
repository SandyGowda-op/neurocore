# 2026-11-28: job queue and background write-back

**Status:** MEASURED. Reproduced on the author's machine: digits sweep identical
to below; `BUFFER=1` synthesis 245,478 µm², worst slack +5.463 ns at 10 ns
(≈220 MHz pre-layout, was ≈217). **Commit:** `306ba52`; neurocore-accel `785aecc`.
**Follows:** [2026-11-28 2:4 start-up](2026-11-28-sparse-operand-capture.md) and
[synthesis](2026-11-28-synthesis-area-timing.md). After those changes a job was
27 fetch + 86–94 DMA + 4 start-up + compute + 64 write-back, and every part ran
one after another: the CPU could not issue the next `FMAC_START` until the
previous job's write-back had finished.

## Question

How much of a job's fixed cost can be hidden by overlapping one job with the
next, without adding a second copy of the operand or result storage, and what
new hazards does that create?

## Change

- **Depth-1 job queue** (`accelerator_top`). A `run` that arrives while a job is
  in flight is held and launched when the sequencer returns to idle. New
  outputs `accel_idle` (nothing running, nothing queued, no write-back in
  flight) and `accel_full` (a job is queued).
- **Background write-back** (`scheduler_engine`). At compute done, the
  write-back parameters (dst, strideC, bytes per element, accumulate, ReLU,
  dense/2:4) are copied into a small write-back engine and the job completes.
  The next job fetches its descriptor and runs its DMA while the 64 results are
  written. `all_done` now pulses once per job when its results are in memory.
- **Read-after-write-back guard.** Before its DMA, a job waits while any of its
  operand ranges (A and B, `8 × stride` bytes each; 64 B of metadata for 2:4)
  overlaps the range the write-back is still writing (`8 × strideC` bytes).
  `-DNO_WB_RAW_GUARD` removes it.
- **CPU interlocks** (`riscv_pipeline`). The old `accel_busy_reg` /
  `accel_done_reg` are gone. `FMAC_START` stalls only on `accel_full` (or
  another `START` in EX); `FMAC_READ` and loads/stores to the shared window
  wait for `accel_idle`; stores to the descriptor table (`0x2000`–`0x2FFF`)
  wait while a job is queued. Negative controls `-DNO_QUEUE_FULL_STALL` and
  `-DNO_QDESC_GUARD`.

Not changed: the operand scratchpads and the result registers are single
copies. A queued job's DMA starts only after the previous compute ends, and the
next job's compute cannot overwrite results the write-back is still reading,
because fetch + DMA (over 100 cycles) is longer than the write-back (64). An
assertion checks that in simulation.

## Results

Single jobs are unchanged (`profile_tb`: 771 dense, 504 2:4). Back-to-back
pairs (`overlap_tb`, all 5 seeds identical):

| | dense | 2:4 |
|---|---|---|
| one job on its own (run → `all_done`) | 769 | 502 |
| second independent job issued behind it | +709 | +442 |
| pair total, saving | 1,478, −60 | 944, −60 |
| guard wait, dependent pair | 37 | 37 |

A job behind another hides 62 of the 64 write-back cycles. The guard wait is
64 − 27: the write-back still has 37 cycles to go when the next job has fetched
its descriptor.

Digit recognition, `sh scripts/run_nn_sweep.sh`, 360 images:

| τ | 2:4 tiles | cycles/image before | after | change | chip = reference |
|---|---|---|---|---|---|
| (dense) | 0/40 | 3,973 | 3,661 | −7.9% | 360/360 |
| 0.95 | 1/40 | 3,940 | 3,627 | −7.9% | 360/360 |
| 0.92 | 2/40 | 3,906 | 3,594 | −8.0% | 360/360 |
| 0.90 | 9/40 | 3,673 | 3,360 | −8.5% | 360/360 |
| 0.88 | 15/40 | 3,472 | 3,160 | −9.0% | 360/360 |
| 0.85 | 29/40 | 3,005 | 2,693 | −10.4% | 360/360 |
| 0.80 | 38/40 | 2,705 | 2,393 | −11.5% | 360/360 |
| 0 (all 2:4) | 40/40 | 2,638 | 2,326 | −11.8% | 360/360 |

Accuracy is unchanged at every point (the arithmetic is the same). The
dense-to-all-2:4 ratio goes from 1.51× to 1.57×, because the same 62 cycles
come off a shorter 2:4 job.

Fashion-MNIST, 16 images (regression size), accelerator-busy cycles: all dense
166,536 → 153,264 (−8.0%); 81 of 108 tiles 2:4 (`fashion_accuracy_081`)
123,282 → 110,010 (−10.8%); bit-exact. The 120-batch Fashion sweep was not
re-run here.

**Cycle model.** `nncompile.batch_cycles` (also used by `fcompile.py`): add the
per-job costs (771 / 504), take off 62 for each job issued behind a job that
writes back, add 37 for each job the guard holds, and −2 per batch for where
the busy count starts. It equals the measured accelerator-busy cycles exactly
for all 8 digits models (360 images) and both 16-image Fashion runs. Those
programs never hit the guard, so the 37-cycle term is checked only by
`overlap_tb`.

**CPU test program** (`riscv_pipeline_tb`): 2,629 → 2,628 cycles. It reads
every result between jobs, so there is nothing to overlap.

**Area** (yosys-slang + Nangate45, unbuffered, same script as the synthesis
entry): 232,321 → 234,831 µm² (+2,510, +1.1%): the latched write-back
parameters, the queue entry and the range comparators. Timing not re-run (no
STA in this environment); the guard's comparators sit on the descriptor path
into the scheduler and need checking with `BUFFER=1`.

## Verification

neurocore `run_all`: 44 checks as expected (was 40), 15 negative controls (was
12), on Icarus 12.0 and 14.0. neurocore-accel: 25/25 (was 23). New:

- `overlap_tb` (5 seeds): chained, "tail" and independent pairs, dense and 2:4;
  `accel_full` while queued, `accel_idle` only at the end, one `all_done` per
  job, no guard stall for independent jobs, pair faster than two single jobs.
- Negative control `-DNO_WB_RAW_GUARD`: the "tail" pair fails (8 of 64
  results wrong: row 0 of A is read as the sentinel).
- `shm_tb queue3`: three `START`s back to back from the CPU: the second is
  queued, the third stalls in ID until the queue frees, nothing is lost.
  `-DNO_QUEUE_FULL_STALL` fails it (one job lost).
- `shm_tb haz_qdesc`: a store to a queued job's descriptor right behind its
  `START` must land after that job's fetch. `-DNO_QDESC_GUARD` fails it (the
  queued job writes to the new dst).
- `riscv_pipeline_tb` H7 changed meaning: it used to check that a second
  `START` was held until the first job finished; it now checks that the second
  `START` is accepted while the first job runs, and still runs (data checks).

A first try at the guard's negative control did not fail: in the "chain" pair
(the second job reads the first job's output as its B operand) the DMA reaches
each row after the write-back has written it. The guard is still needed (it is
a timing accident), so the test that proves it reads the last output row first.

## Limits

- Depth 1, and only the write-back overlaps. Operand double-buffering (DMA of
  job n+1 during compute of job n) would hide the 27 + 86–94 cycles too, at
  about +40–60k µm² (estimate); not done.
- A further `run` while the queue is full is dropped by the accelerator (an
  assertion reports it). The CPU never does that; a different host must wait
  on `accel_full`.
- The guard's ranges are conservative (`8 × stride` per operand); a job that
  reads near but not inside the write-back range can wait needlessly.
- No timing number yet for the changed design.

## Reproduce

```
sh scripts/run_all.sh                       # 44 checks, mismatches: 0
sh scripts/run_tb.sh overlap_tb +SEED=1     # pair cycles
DEFS=-DNO_WB_RAW_GUARD sh scripts/run_tb.sh overlap_tb    # must FAIL
sh scripts/run_nn_sweep.sh                  # digits table above
sh scripts/synth_nangate.sh accelerator_top 10            # area; BUFFER=1 for timing
```

## Next

Re-run synthesis with `BUFFER=1` for timing. Then decide on operand
double-buffering (the next overlap step, with an area cost) versus the
cycle-budget compiler.
