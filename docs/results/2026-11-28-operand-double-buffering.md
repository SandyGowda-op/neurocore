# 2026-11-28: double-buffered operands (1B stage 2)

**Status:** VERIFIED-HERE: run in the development environment (Icarus Verilog
12.0 and 14.0 devel; YoWASP yosys 0.71 with yosys-slang). Not yet re-run on the
author's machine; when it is, this line becomes MEASURED with the commit hash.
**Follows:** [job queue and background write-back](2026-11-28-job-queue-background-writeback.md),
which hid the write-back. A job behind another still cost 709 (dense) / 442
(2:4) cycles, because its descriptor fetch and DMA (about 115–125 cycles)
waited for the previous compute.

## Question

If the next job's operands are loaded while the current job computes, how close
does a job get to its pure compute time, and what does the second operand
buffer cost in area?

## Change

- **Two operand buffers per subsystem.** Dense: scratchpad banks A and B go
  from 64 to 128 words; the DMA writes the half picked by the load buffer bit
  and the compute reads the other half (compute base address 0 or 64). 2:4: two
  sets of the operand registers (compressed A, B, metadata); the DMA capture
  writes one set and the compute reads the other through a mux.
- **Load and compute split in each subsystem.** `start` now only loads; a
  `loaded` pulse says the operands are in their buffer; `go` releases the oldest
  loaded job to compute; `dense_done` / `sparse_done` pulse at compute end.
  `load_ready` says a buffer is free. `-DSINGLE_OPERAND_BUFFER` keeps one buffer
  (the stage-1 behaviour).
- **Two-stage scheduler.** The scheduler's own state machine now handles the
  load stage (select, start, wait for `loaded`, hand off) and completes at the
  hand-off, so the top fetches the next descriptor right away. A separate
  compute stage holds the computing job's write-back parameters and launches
  its write-back when it finishes. One job per stage, computes in order.
- **Read-after-write guard extended.** A job is held at select while its operand
  ranges overlap the destination of the computing job (if it writes back) or of
  the write-back in flight.
- **Result arrays stay single.** The next job's compute writes into the array
  the write-back is reading. Both are row-major and the write-back reads one
  element per cycle from the cycle after launch, so it stays ahead; a
  simulation assertion checks every dense and 2:4 result write against the
  write-back index.
- Dense descriptors must be one tile (they all are); multi-tile walking was
  dropped from the dense scheduler, with an assertion.

## Results

Single jobs (`profile_tb`): dense 766 = 19 fetch + 2 dispatch + 95 DMA + 581
compute + 1 + 63 write-back + 5; 2:4 502 = 19 + 2 + 86 + 322 + 5 + 63 + 5.

Back-to-back pairs (`overlap_tb`, seed 1; all 5 seeds pass):

| | dense | 2:4 |
|---|---|---|
| second independent job, queue only | +709 | +442 |
| second independent job, double-buffered | +582 | +327 |
| pair total | 1,348 | 829 |
| chained pair: guard holds the 2nd job | 618 | 363 |

A job behind another now costs its compute (581 / 326) plus one cycle. A
dependent job gains nothing: it waits for the previous output to be written.

Accelerator-busy cycles, 16 images, bit-exact:

| | queue only | double-buffered | change |
|---|---|---|---|
| digits, τ 0.85 (29/40 tiles 2:4) | 41,354 | 32,120 | −22.3% |
| Fashion-MNIST, all dense | 153,264 | 126,080 | −17.7% |
| Fashion-MNIST, 81/108 tiles 2:4 | 110,010 | 84,770 | −22.9% |

CPU test program (`riscv_pipeline_tb`): 2,628 → 2,493 cycles.

**Cycle model.** `nncompile.batch_cycles` is now a two-stage pipeline model.
Constants from an `nn_tb` trace: first select 22 cycles after leaving idle;
load 97 (dense) / 88 (2:4); hand-off 1 cycle after both the load and the
previous compute are done; next select 27 cycles after a hand-off; compute
581 / 326; idle 65 cycles after the last compute; a guarded job waits until the
earlier write-back has ended (64 cycles after that compute). It equals the
measured accelerator-busy cycles for digits τ 0.85 and both Fashion models
above, and the `overlap_tb` pair totals and guard waits.

Digits sweep, accelerator-busy cycles per image, PREDICTED by that model (the
360-image sweep was not re-run here):

| τ | 2:4 tiles | queue only (measured) | double-buffered (predicted) | change |
|---|---|---|---|---|
| (dense) | 0/40 | 3,553 | 2,933 | −17.4% |
| 0.90 | 9/40 | 3,252 | 2,646 | −18.6% |
| 0.85 | 29/40 | 2,585 | 2,008 | −22.3% |
| 0 (all 2:4) | 40/40 | 2,218 | 1,657 | −25.3% |

Dense ÷ all-2:4 on accelerator-busy cycles: 1.60× → 1.77×.

**Area** (yosys-slang + Nangate45, unbuffered, same script as before):
234,831 → 302,656 µm² (+67,825, +28.9%). Dense banks A and B 22.2k → 43.8k
each; 2:4 datapath wrapper 30.9k → about 53k (second register set and mux);
scheduler and sequencers about +2k. Estimated beforehand: +40–60k. A first
version that kept two full tile requests in the dense scheduler was 4k larger.
Timing not re-run (no STA here).

## Verification

neurocore `run_all`: 45 checks as expected (was 44), 16 negative controls (was
15), on Icarus 12.0 and 14.0; neurocore-accel 26/26 (was 25). All earlier
checks pass unchanged, including the 50-seed random CPU sweep, both NN demos
bit-exact, and `profile_tb` (re-bucketed for the two stages).

- `overlap_tb` now also requires the independent pair to save ≥ 150 cycles over
  two single jobs (it saves 184 dense, 175 2:4). `-DSINGLE_OPERAND_BUFFER`
  fails it (87 / 88).
- `-DNO_WB_RAW_GUARD` now fails both the "chain" and the "tail" pair, dense: the
  dependent job loads before the first job has even computed. (With the queue
  only, the chain pair passed unguarded.)
- The result-overwrite assertion and the multi-tile assertion never fire in
  any positive run.

## Limits

- +29% area for about −18 to −25% cycles on these workloads.
- Dependent jobs don't overlap. In the digits network a layer's next job reads
  a different tile than the previous job wrote, so the guard never fires there.
- The result arrays are single copies; correctness of the overlap with the
  write-back rests on both being row-major with the write-back one element per
  cycle (asserted, not proven).
- No multi-tile descriptors in the dense path; no timing number yet.

## Reproduce

```
sh scripts/run_all.sh                                     # 45 checks, mismatches: 0
sh scripts/run_tb.sh overlap_tb +SEED=1                   # pair cycles
DEFS=-DSINGLE_OPERAND_BUFFER sh scripts/run_tb.sh overlap_tb   # must FAIL
sh scripts/run_nn_sweep.sh                                # digits sweep
BUFFER=1 sh scripts/synth_nangate.sh accelerator_top 10   # area + timing
```
