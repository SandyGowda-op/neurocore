# 2026-11-29: 8 MAC lanes per subsystem (build option)

**Status:** MEASURED on the author's machine (regression 54/54 and 31/31, 8-lane
digits sweep, `BUFFER=1` synthesis). **Commit:** `a4681f7`; neurocore-accel `1160ca8`.
**Follows:** [double-buffered operands](2026-11-28-operand-double-buffering.md).
There a job behind another cost its compute plus one cycle (581 dense, 326
2:4), because each subsystem had a single MAC unit: the design was compute-bound.

## Question

What happens to speed, area and, above all, the 2:4 advantage when the compute
gets 8× more parallel and stops being the bottleneck?

## Change (`-DWIDE_MAC`; default build unchanged)

- **Dense:** `compute_controller_wide` computes one row of C per pass with 8
  lanes (lane j = column j). Each cycle it reads A[i][k] (one word, bank A) and
  the whole row B[k][0..7] (new aligned 8-word read port on bank B, same 2-cycle
  latency). The 8 results of a row go out on the existing result port one per
  cycle, during the next row. Per row: 1 clear + 8 MAC cycles.
- **2:4:** `sparse_compute_8x8_wide`: for each of a row's 4 kept A values, 8 lanes
  multiply it by the matching row of B (operands already in registers). Per row:
  1 clear + 4 MAC cycles; the row of 8 results is stored at once.
- **New hazard and guard:** the 8-lane 2:4 engine stores results faster than the
  write-back reads them (8 per 5 cycles vs 1 per cycle), so the scheduler does
  not start a 2:4 compute while a 2:4 write-back is in flight. With today's
  timings the next load is always longer than compute + write-back, so the guard
  never waits; it makes correctness independent of that. The dense engine sends
  results slower than the write-back reads them and needs no guard; the
  result-overwrite assertion checks both.
- **Cycle model:** `nncompile.batch_cycles(descs, wide)` now also models the
  write-back engine being busy when a compute ends (compute shorter than 64
  cycles) and the 2:4 guard. Compute constants with 8 lanes: 84 dense, 46 2:4.

## Results

Single jobs (`profile_tb`): dense 269 = 19 + 2 + 95 DMA + 84 compute + 1 + 63 +
5; 2:4 222 = 19 + 2 + 86 + 42 + 5 + 63 + 5 (1 lane: 766 / 502).

Back-to-back pairs (`overlap_tb`): a second independent job adds 125 (dense) /
116 (2:4) cycles: the fetch-to-fetch spacing of loads, not the compute.

Accelerator-busy cycles, 16 images, all bit-exact; the model's prediction equals
the chip in every run:

| | 1 lane | 8 lanes | speedup |
|---|---|---|---|
| digits, all dense | 46,928 | 10,288 | 4.56× |
| digits, τ 0.85 (29/40 2:4) | 32,120 | 9,690 | 3.31× |
| digits, all 2:4 | 26,510 | 9,492 | 2.79× |
| Fashion, all dense | 126,080 | 27,288 | 4.62× |
| Fashion, 81/108 2:4 | 84,770 | 25,830 | 3.28× |
| Fashion, all 2:4 | 70,982 | 25,268 | 2.81× |

**2:4 advantage (all dense ÷ all 2:4, accelerator cycles):** digits 1.77× → 1.08×;
Fashion 1.78× → 1.08×.

Digits sweep, 360 images, cycles per image (CPU included), all 360/360
bit-exact, accuracy unchanged (`DEFS=-DWIDE_MAC sh scripts/run_nn_sweep.sh`):

| τ | 2:4 tiles | 1 lane | 8 lanes | speedup |
|---|---|---|---|---|
| (dense) | 0/40 | 3,041 | 751 | 4.05× |
| 0.95 | 1/40 | 3,009 | 750 | 4.01× |
| 0.92 | 2/40 | 2,978 | 744 | 4.00× |
| 0.90 | 9/40 | 2,754 | 736 | 3.74× |
| 0.88 | 15/40 | 2,562 | 730 | 3.51× |
| 0.85 | 29/40 | 2,116 | 714 | 2.96× |
| 0.80 | 38/40 | 1,829 | 704 | 2.60× |
| 0 (all 2:4) | 40/40 | 1,765 | 702 | 2.51× |

Dense ÷ all-2:4 per image: 1.72× → 1.07×.

Budget compiler (`budget.py --curve --wide`): the whole range is 1,705.5 (all
dense) to 1,579.2 (all 2:4) cycles per image, about 1.1 cycles saved per tile
switched to 2:4 (1 lane: 32).

**Area and timing** (`BUFFER=1`, author's machine): 306,364 → 448,765 µm²
(+46.5%); worst slack at 10 ns +5.465 → +4.381 ns, so ≈220 → ≈178 MHz
pre-layout (the 8 parallel multipliers). Unbuffered (here): 302,656 → 434,433
µm²; dense engine 4.0k + MAC 8.8k → 74.7k, 2:4 engine 33.9k → 100.1k.

Wall-clock per image at those clocks (pre-layout): dense 3,041 cycles @ 220 MHz
= 13.8 µs → 751 @ 178 MHz = 4.2 µs (3.3×); all 2:4 8.0 → 3.9 µs (2.0×). Per
unit area: about 2.2× (dense) and 1.4× (all 2:4) better.

## Reading

With one MAC unit, the 2:4 tile was cheaper because it did half the
multiplications. With 8 lanes the multiplications are no longer the
bottleneck: a job is bounded by loading its operands (about 116 cycles between
loads), and a 2:4 job loads almost as many bytes as a dense one (compressed
weights are half the size, but the activations, B, are dense and are the
same size). So 2:4 saves only about 9 cycles of DMA per job. Sparsity buys
speed only when it reduces the bytes moved: compressed weight transfers,
keeping the weights resident across images, or reusing B across several
weight tiles.

## Verification

neurocore `run_all`: 54 checks (was 46). New: 5 accelerator testbenches
(top, write-back, accumulate, ReLU, overlap) and both NN demos (digits τ 0.85,
Fashion 81/108: bit-exact and chip = model) in the 8-lane build, plus the
read-after-write guard negative control there. neurocore-accel: 31/31 (was
26), with the same 5 testbenches. Icarus 12.0 and 14.0. The default (1-lane)
build's checks are unchanged.

## Limits

- The dense 8-lane engine needs one 8×8 tile per descriptor (k ≥ 7, 8 columns;
  asserted); all descriptors are.
- The 8-lane 2:4 write-back guard has no failing negative control: with these
  timings it never waits.
- Clock drops ≈220 → ≈178 MHz pre-layout; the multipliers are not pipelined.
- Load-bound now: the next step for speed is the operand traffic, not the MACs.

## Reproduce

```
sh scripts/run_all.sh                                          # 54 checks
DEFS=-DWIDE_MAC sh scripts/run_nn.sh compiler/models/model_tau0.00.json 2
DEFS=-DWIDE_MAC sh scripts/run_nn_sweep.sh                     # digits sweep, 8 lanes
python3 compiler/fashion/budget.py --curve --wide
SYN_DEFS="-D WIDE_MAC" BUFFER=1 sh scripts/synth_nangate.sh accelerator_top 10
```
