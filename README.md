# NeuroCore

[![regression](https://github.com/SandyGowda-op/neurocore/actions/workflows/regression.yml/badge.svg)](https://github.com/SandyGowda-op/neurocore/actions/workflows/regression.yml)

**A RISC-V CPU with a descriptor-driven matrix accelerator that runs dense 8×8
and 2:4-sparse workloads, plus a verification study of the hazards that
appear when the CPU and accelerator are tightly coupled.**

Software decides how work is laid out: it writes a small *descriptor* (addresses, sizes, strides,
dense-or-sparse flag) into descriptor memory, then issues one custom
instruction to run it. The hardware fetches the descriptor, moves the data
with its own DMA engine, computes, and the CPU reads results back with another
custom instruction. The accelerator does not check the 2:4 sparsity pattern;
it trusts the descriptor, which keeps the control logic small.

**Headline result:** a small digit classifier runs end to end on the simulated
chip. A Python compiler chooses dense or 2:4 per 8×8 weight tile, and the
result is checked bit-exact against a reference model on all 360 test images.
With every tile 2:4 it takes **2,638 cycles per image instead of 3,973 (1.51×
fewer), at 95.8% accuracy vs 96.4%**, a difference of 2 images out of 360
([details](#digit-recognition-end-to-end), [results log](docs/results/)).

## Contents
- [Architecture](#architecture)
- [The custom instructions](#the-custom-instructions)
- [CPU–accelerator coupling hazards](#cpuaccelerator-coupling-hazards)
- [Verification results](#verification-results)
- [Result write-back and layer chaining](#result-write-back-and-layer-chaining)
- [K-tile accumulation](#k-tile-accumulation)
- [Fused ReLU](#fused-relu)
- [Shared data memory](#shared-data-memory)
- [CPU instruction set](#cpu-instruction-set)
- [Digit recognition, end to end](#digit-recognition-end-to-end)
- [Fashion-MNIST: which tiles should go 2:4?](#fashion-mnist-which-tiles-should-go-24)
  - [Cycle-budget compiler](#cycle-budget-compiler)
- [Performance](#performance)
- [Area and timing](#area-and-timing)
- [Known limits](#known-limits)
- [Run it](#run-it)
- [Repository layout](#repository-layout)
- [Roadmap](#roadmap)

## Architecture

```
   RISC-V 5-stage pipeline (RV32I integer ALU, branches, LW/SW, LUI + custom-0)
     │  SW 0x2000-0x2FFF ──────────► descriptor memory (128 × 8 words)
     │  FMAC_SETDESC / FMAC_START ─► descriptor fetch unit ─► descriptor controller
     │                                                          │ flags[0]: dense / sparse
     │                                                    scheduler engine
     │                                         ┌────────────────┴────────────────┐
     │                               dense subsystem                    sparse subsystem (2:4)
     │                       tile walker + tile generator            sparse tile generator
     │                       transfer engine (DMA)                   transfer engine (DMA)
     │                       scratchpad A / B                        scratchpad A / B / metadata
     │                       pipelined MAC controller                8×8 sparse compute (metadata-gated)
     │                                         └────────────────┬────────────────┘
     └◄────────── FMAC_READ (element, status, high word) ───────┘
```

- **CPU:** 5-stage in-order pipeline, branches resolved in ID, forwarding into
  EX and into the ID branch compare, load-use stall, register-file write-through.
  Instructions: all RV32I register and immediate ALU ops (`ADD SUB SLL SLT SLTU
  XOR SRL SRA OR AND` and the `I` forms), all six branches (`BEQ BNE BLT BGE BLTU
  BGEU`), `LW`, `SW`, `LUI`, and the custom ops. No `JAL`/`JALR`, byte/half
  loads and stores, `AUIPC`, or multiply yet.
- **Accelerator:** one 8×8 tile per descriptor. Dense: 512 MACs. Sparse 2:4:
  256 MACs on compressed A plus 3-bit metadata per group of four.

## The custom instructions

custom-0 opcode `0x0B`:

| Instruction | funct3 | Effect |
|---|---|---|
| `FMAC_SETDESC rs1` | 3 | select descriptor `rs1[6:0]` |
| `FMAC_START` | 0 | run the selected descriptor |
| `FMAC_READ rd, rs1` | 2 | `rs1[5:0]` element of the 8×8 result; `rs1[6]` → status `{busy, error}`; `rs1[7]` → high 32 bits |
| `RELU rd, rs1` | 1 | ReLU on a register |

Descriptors can be preloaded over a bus or written by the CPU itself with
ordinary stores to `0x2000–0x2FFF` (`index = addr[11:5]`, `word = addr[4:2]`).

## CPU–accelerator coupling hazards

Each row is a bug that existed, its fix, the test that catches it, and where
there is one, the **negative control**: the same test rebuilt with the fix
compiled out, which must fail.

| # | Hazard | Fix | Test | Negative control |
|---|---|---|---|---|
| 1 | Second `FMAC_START` while a job runs is silently dropped | queue one job; stall `START` only when the queue is full | T1, H7, shm queue3 | `-DNO_QUEUE_FULL_STALL` |
| 2 | ALU result → `BEQ` right behind it compares a stale value | 1-cycle stall | T2 | – |
| 3 | `FMAC_READ` result → `BEQ` right behind it | 1-cycle stall | T3 | – |
| 4 | Invalid descriptor (rows/cols/k = 0) hangs the accelerator | error path, status readable | T4 | – |
| 5 | 64-bit result truncated to 32 bits | `rs1[7]` reads the high word | T5 | – |
| 6 | `FMAC_READ` right behind `START` returns the previous job's result | hold read while `START` is in EX | H2 | – |
| 7 | Store data not forwarded (stale value written) | forward into EX/MEM store data | T6b | `-DNO_STORE_FWD_FIX` |
| 8 | Value written 3 instructions earlier read stale from the register file | write-through bypass | T7 | `-DNO_RF_BYPASS` |
| 9 | A store right behind `START` corrupts the descriptor being fetched | stall stores during `START`/fetch | T6c | `-DNO_DESC_STORE_GUARD` |
| 10 | CPU `SW` into the shared memory while a job reads its operands | stall `LW`/`SW` to the window while busy | shm haz_sw | `-DNO_SHM_GUARD` |
| 11 | CPU `LW` of a result before the job has written it | same stall; address not yet known in ID counts as "in the window" | shm haz_lw, haz_lw_known | `-DNO_SHM_GUARD` |
| 12 | A job reads memory that an earlier job hasn't written back yet (still computing, or its write-back in flight) | hold the job before its DMA while the ranges overlap | overlap_tb "chain", "tail" | `-DNO_WB_RAW_GUARD` |
| 13 | A store into the descriptor table changes a queued job's descriptor before it is fetched | stall stores to `0x2000`–`0x2FFF` while a job is queued | shm haz_qdesc | `-DNO_QDESC_GUARD` |

Bugs found by synthesis rather than simulation, all fixed:

- the register file's write logic and the IF/ID and MEM/WB pipeline registers
  were inside `ifndef SYNTHESIS`, so they did not exist in a synthesised netlist;
- `transfer_engine` drove four registers from two different `always_ff` blocks,
  so synthesis did not match simulation.

## Verification results

`sh scripts/run_all.sh`, clean checkout; passes on Icarus Verilog 12.0 and 14.0 (devel):

```
unit: 11 accelerator unit / integration testbenches        ok (PASS)
T1-T4 directed hazard tests (4/4 pass)                     ok (PASS)
T5 64-bit result high/low word read                        ok (PASS)
T7 distance-3 RAW                                          ok (PASS)
  neg. control: no register-file bypass                    ok (FAIL)
T6 CPU-authored descriptors (7/7 pass)                     ok (PASS)
  neg. control: no store-data forwarding (t6b)             ok (FAIL)
  neg. control: no store guard (t6c1/2/4/5)                ok (FAIL, 4/4 fail)
multijob (32 1)                                            ok (PASS)
multijob (64 7 +IDENT)                                     ok (PASS)
riscv_pipeline_tb (H1-H9)                                  ok (PASS, total cycles 2493)
accelerator_top_tb (sparse, dense, equivalence)            ok (PASS)
write-back + chaining, dense and sparse (5/5 seeds)        ok (PASS)
  neg. control: write-back disabled                        ok (FAIL)
K-tile accumulate, dense+sparse tiles (5/5 seeds)          ok (PASS)
  neg. control: accumulate disabled                        ok (FAIL)
fused ReLU, single jobs + 4-tile layer (5/5 seeds)         ok (PASS)
  neg. control: ReLU disabled                              ok (FAIL)
shared-memory window + job queue: LW/SW, hazards (7/7 pass) ok (PASS)
  neg. control: no window guard (haz_sw/lw/lw_known)       ok (FAIL, 3/3 fail)
  neg. control: START not stalled on a full queue          ok (FAIL)
  neg. control: store to a queued job's descriptor not held ok (FAIL)
job queue + background write-back, pairs (5/5 seeds)       ok (PASS)
  neg. control: no read-after-write-back guard             ok (FAIL)
  neg. control: single operand buffer (no load/compute overlap) ok (FAIL)
RV32I ALU + branches vs reference (argmax + 50 random)     ok (PASS)
  neg. control: ALU funct3 ignored (all adds)              ok (FAIL)
  neg. control: branch funct3 ignored (all BEQ)            ok (FAIL)
digits MLP on chip, 16 images bit-exact vs reference       ok (PASS)
  neg. control: digits MLP with ReLU disabled              ok (FAIL)
Fashion-MNIST on chip, 16 images bit-exact vs reference    ok (PASS)
cycle budget 5000/image: chip = model, within budget       ok (PASS, busy 79652, predicted 79652, budget 80000)
8 lanes: accelerator_top_tb                                ok (PASS)
8 lanes: writeback_tb                                      ok (PASS)
8 lanes: accumulate_tb                                     ok (PASS)
8 lanes: relu_tb                                           ok (PASS)
8 lanes: overlap_tb                                        ok (PASS)
  neg. control: 8 lanes, no read-after-write-back guard    ok (FAIL)
8 lanes: model_tau0.85, bit-exact, chip = model            ok (PASS, busy 9690)
8 lanes: fashion_accuracy_081, bit-exact, chip = model     ok (PASS, busy 25830)
DMA < 2 cycles/beat; compute start-up <= 8 cycles          ok (PASS)
  neg. control: serial scratchpad write (3 cycles/beat)    ok (FAIL)
  neg. control: 2:4 operands copied after the DMA (69 cycles) ok (FAIL)
random sweep (50 seeds)                                    ok (PASS, 50 passed, 0 failed)
----
checks as expected: 54   mismatches: 0
```

What the system-level tests do:

- **riscv_pipeline_tb (H1–H9):** a real program on the CPU runs a sparse and a
  dense job, reads all 128 results back through `FMAC_READ`, and checks
  stalls, stale-read protection, dropped-dispatch protection and equality of
  the sparse and dense results.
- **multijob:** up to 64 descriptors, each pointing at a different memory
  window (mapping reversed so descriptor index ≠ window), all through the
  `FMAC_READ` path.
- **random sweep:** 50 random 2:4-sparse A / dense B matrices through the full
  CPU + accelerator, all six metadata codes exercised, checked against a
  Python golden model.
- **overlap_tb:** pairs of jobs issued back to back, dense and 2:4, 5 seeds:
  a chained pair (the second job reads the first's output), a "tail" pair
  (the second job's first operand row is the *last* row the first job writes
  back), and an independent pair (no stall allowed, and the pair must save at
  least 150 cycles over two single jobs, which needs the double-buffered
  operands: `-DSINGLE_OPERAND_BUFFER` fails it).
- **accelerator_top_tb:** the same A×B run through the sparse path (compressed)
  and the dense path (expanded); both must match each other and a golden
  model, including a random case.

"Verified" here means directed tests, negative controls and randomised tests,
not a formal proof. `verification/stale/` holds older unit testbenches that no
longer match the RTL (see `STALE.md`).

## Result write-back and layer chaining

Setting `flags[6]` (`FLAG_WRITEBACK`) in a descriptor makes the accelerator copy
its 8×8 result into the shared data memory at `dst_addr` when the job ends: row-major,
`strideC` bytes per row, low 32 bits of each 64-bit accumulator, one word per
cycle. The next descriptor can then point `srcB` at that address and use the
result as an operand, so two matrix layers run back to back without the CPU
reading or rewriting the intermediate result.

`writeback_tb` checks this for both paths and 5 random seeds:

| Check | Dense | Sparse 2:4 |
|---|---|---|
| without the flag, `dst` stays untouched | 64/64 | 64/64 |
| with the flag, `dst` holds C0 | 64/64 | 64/64 |
| chained job C1 = A1 × C0 (C0 read back from memory) | 64/64 | 64/64 |
| cost of write-back | +63 cycles (707 → 770) | +63 cycles (440 → 503) |

With write-back compiled out (`-DNO_WRITEBACK`) the `dst` and chaining checks
fail, as they should. Jobs without the flag are unchanged by it.

## K-tile accumulation

Setting `flags[4]` (`FLAG_ACCUMULATE`) makes a job add its result into memory:
`dst += A×B` instead of `dst = A×B`. At write-back the accelerator reads the old
`dst` word, adds the new result and writes the sum back, all in the same cycle,
so it costs nothing beyond write-back (which it implies). This lets an
`8×K` by `K×8` product run as K/8 descriptors that all add into one `dst`. The
addition happens in memory, not inside an engine, so dense and 2:4 tiles of the
same output can be mixed: the compiler can pick per tile.

`accumulate_tb` runs one 8×32 by 32×8 product as four K-tiles (dense, 2:4,
dense, 2:4) into a `dst` that starts with a random full-range 32-bit bias:

| Check (per seed, 5 seeds in the regression, 8 run) | Result |
|---|---|
| `dst` after each tile = bias + running sum (mod 2³²) | 64/64 for all 4 tiles |
| `FMAC_READ` after each tile = that tile's own product | 64/64 for all 4 tiles |
| first tile sets only `FLAG_ACCUMULATE` (write-back implied) | works |
| plain write-back afterwards overwrites `dst` | 64/64 |
| cycles, accumulate vs plain write-back | 504 vs 504 (sparse), 771 dense |

With accumulation compiled out (`-DNO_ACCUMULATE`), `dst` matches in 0/64 for
every tile while the `FMAC_READ` results stay correct.

Sums are 32 bits and wrap; there is no saturation. `FMAC_READ` returns only the
last tile's product, so read the accumulated result from `dst` with `LW`.

## Fused ReLU

Setting `flags[5]` (`FLAG_RELU_ENABLE`) clamps the stored result at zero:
`dst = max(value, 0)`, applied at write-back after any accumulation (it implies
write-back, and costs no cycles). `FMAC_READ` still returns the raw product.
For a layer split into K-tiles, set `FLAG_ACCUMULATE` on every tile and
`FLAG_RELU_ENABLE` on the last one only. One fully connected layer, with bias,
matmul and ReLU, then runs without the CPU touching the data.

`relu_tb` (5 seeds in the regression, 8 run):

| Case | Check | Result |
|---|---|---|
| dense job, ReLU flag only | `dst = max(C, 0)`; `FMAC_READ` = raw C | 64/64, 64/64 |
| 2:4 job, ReLU + write-back | same | 64/64, 64/64 |
| layer: bias + 4 K-tiles (dense, 2:4, dense, 2:4), ReLU on the last | after tile 2, `dst` is the raw sum (still has negatives) | 64/64 |
| | after tile 3, `dst = max(bias + sum, 0)` | 64/64 |
| cycles | ReLU job vs plain write-back | 504 vs 504 |

Every case checks that the expected data really has negative values (about half
do). With ReLU compiled out (`-DNO_RELU`), exactly the negative elements
mismatch (e.g. 29 negative → 35/64 match).

## Shared data memory

The dense and sparse engines share one 128 KB data memory, and the CPU reaches
it with ordinary `LW`/`SW`:

| Address | Contents |
|---|---|
| `0x1000_0000` – `0x1000_FFFF` | sparse-job data image (operands, metadata, results) |
| `0x1001_0000` – `0x1001_FFFF` | dense-job data image |
| `0x2000` – `0x2FFF` | descriptor table (CPU `SW` only) |
| everything else | CPU's private data memory |

Only one job computes at a time, so the two engines take turns on one memory
port (a job's DMA reads and the previous job's background write-back use
separate ports). Until the accelerator is idle (no job running or queued, no
write-back in flight), the CPU's loads and stores to the window stall. If a load
or store's base register comes from the instruction just before it, the address
isn't known yet, so it also stalls until the accelerator is idle.
Moving everything into one memory changed no cycle count: the CPU program and
the `accelerator_top_tb` numbers stayed exactly the same.

`shm_tb` (sparse 8×8 job, 64 results):

| Test | What it checks | Result |
|---|---|---|
| read_fmac | read all results with `FMAC_READ` (2 instructions each) | 64/64, 571 cycles |
| read_lw | job with write-back, read all results with one `LW` each | 64/64, 580 cycles |
| haz_sw | `SW` into operand A right behind `START` | result correct; store lands after the job |
| haz_lw | `LW` of C[0], C[1] right behind `START`, base register just written | correct values |
| haz_lw_known | same, base register set long before | correct values |

Without the guard (`-DNO_SHM_GUARD`) the three hazard tests fail, and so does
read_lw: it reads before the results exist. Reading through `LW` takes half the
instructions of `FMAC_READ`, but the 63-cycle write-back uses up that saving, so
for one tile the two paths are about even. The `LW` path pays off once results
stay in memory for the next layer or the CPU only needs some of them.

## CPU instruction set

The CPU used to execute every register/immediate ALU instruction as an add, and
every branch as `BEQ`. A `SUB` or `BNE` did not fault, it quietly gave the wrong
answer. It now decodes the full RV32I integer ALU and all six branches.

`isa_tb` checks the pipeline against a small instruction-set simulator written
in Python (`scripts/gen_isa_progs.py`):

- **random programs:** every ALU op and immediate form (with sign and shift edge
  values), forward branches of all six types, counted loops closed by
  `BLT`/`BNE`/`BGE`/`BLTU`/`BGEU`, and `LW`/`SW`. Sources are picked mostly from
  the last 1–3 results, so forwarding at distance 1, 2 and 3 and load-use stalls
  are exercised. All 32 registers are compared at the end.
- **argmax:** 10 signed scores stored with `SW`, then a loop (`SLLI`, `LW`, `BGE`,
  `BLT`) finds the index of the largest, the "which digit is it" step at the end
  of a classifier. 117 cycles.

| Run | Result |
|---|---|
| argmax + 200 random programs, Icarus 12 and 14 | 201/201 |
| same with `-DNO_ALU_FUNCT3` / `-DNO_BRANCH_FUNCT3` | 0/21 each (as they should) |
| existing CPU program (`riscv_pipeline_tb`) | same cycle count as before the change |

The random test found one bug in the first version of this change. `SRA`/`SRAI`
did a logical shift because `$signed(x) >>> n` sat inside a `?:` whose other
branch was unsigned, and Verilog then evaluates the whole expression as
unsigned. It is now a separate signed wire. The regression runs 50 random
programs; `sh scripts/run_isa.sh 200` runs more.

## Digit recognition, end to end

A 64 → 32 → 10 classifier (no biases) for 8×8 handwritten digits, running on
the CPU and accelerator together.

**Software side** (`compiler/`):

1. `train.py` (needs numpy) trains the network. Then, for each 8×8 weight tile,
   it decides between dense and 2:4. A tile goes 2:4 if keeping the 2 largest
   of every 4 weights retains at least a fraction τ of the tile's squared
   magnitude. With those masks held fixed, every model is fine-tuned for the
   same number of epochs, then quantised to int8. Pixels stay 0–16 and
   activations stay 32-bit integers, so inference is exact integer arithmetic.
   The results are committed in `compiler/models/`, so the regression doesn't
   need numpy.
2. `nncompile.py` (standard library only) lays the test images and weight tiles
   out in the shared memory and writes 40 descriptors per batch of 8 images. It
   also writes the RISC-V program and a bit-exact reference.

**Hardware side**, for each batch of 8 images. The CPU program:

- patches the batch's image address into the layer-1 descriptors with `SW`;
- runs 32 layer-1 jobs: 4 output tiles × 8 K-tiles, using `FLAG_WRITEBACK`,
  then `FLAG_ACCUMULATE`, with `FLAG_RELU_ENABLE` on the last;
- runs 8 layer-2 jobs that read layer 1's output where it was written;
- does argmax over the 10 scores of each image (`SLLI`, `LW`, `BGE`, `BLT`) and
  stores the predicted class.

The CPU never moves activations. Computing `Hᵀ = Wᵀ·Xᵀ` puts the weights in the
compressible operand, and makes each layer's output tile exactly the next
layer's input tile.

**Results:** `sh scripts/run_nn_sweep.sh`, 360 test images (36 per class), all
on the simulated chip.

| τ | 2:4 tiles | accuracy | cycles / image | chip = reference |
|---|---|---|---|---|
| (dense) | 0/40 | 96.39% | 3,041 | 360/360 |
| 0.95 | 1/40 | 96.39% | 3,009 | 360/360 |
| 0.92 | 2/40 | 95.83% | 2,978 | 360/360 |
| 0.90 | 9/40 | 95.83% | 2,754 | 360/360 |
| 0.88 | 15/40 | 96.39% | 2,562 | 360/360 |
| 0.85 | 29/40 | 95.83% | 2,116 | 360/360 |
| 0.80 | 38/40 | 95.83% | 1,829 | 360/360 |
| 0 (all 2:4) | 40/40 | 95.83% | 1,765 | 360/360 |

- **Cycles:** making every tile 2:4 cuts cycles per image by 1.72×. The
  accelerator is busy 95–97% of the time; the rest is the CPU's argmax and
  descriptor patching. Measured accelerator cycles match the compiler's
  prediction exactly at every point: per-job costs (771 dense, 504 sparse),
  run through the load / compute pipeline model (see Performance). (These are the
  numbers for the current hardware. At commit `45083ee`, before the three
  changes described under Performance, it was 4,573 → 3,488, 1.31×; before the
  job queue, 3,973 → 2,638, 1.51×; before double-buffered operands, 3,661 →
  2,326, 1.57×.)
- **Accuracy:** it stays between 95.8% and 96.4%, which is 345 to 347 of 360
  images, so the differences are within noise for a test set this size.
  Fine-tuning is what makes this work: with every tile forced to 2:4 and *no*
  fine-tuning, accuracy drops to 85.3% (`train.py` prints both).
- **Correctness:** at every point, all 360 predictions and the last batch's
  128 output scores match the reference exactly. The regression runs 16 images
  plus a negative control (ReLU compiled out, which must fail).

Honest limits:
- The task is small and easy, so it says little about how 2:4 holds up on
  harder networks.
- There are no biases, because the hardware has no bias add.
- τ is a magnitude rule, not an accuracy-aware search.
- Cycles come from simulation, not silicon. The only clock figure is a
  pre-layout estimate (≈217 MHz with load buffering, see Area and timing), so
  no time or energy is claimed.

`python3 compiler/report.py` draws what the network learned. It shows the
training and fine-tuning curves, the compiler's dense/2:4 choice for every tile
at every τ, confusion matrices, the misclassified digits, and the first-layer
weights. If the sweep CSV is present, it adds the measured accuracy-vs-cycles
chart. It first re-derives the weights and stops if they differ from the
committed models.

The digits data is the UCI "Optical Recognition of Handwritten Digits" set
(Alpaydin & Kaynak, CC BY 4.0), the 8×8 copy that ships with scikit-learn,
stored in `compiler/digits.npz`.

## Fashion-MNIST: which tiles should go 2:4?

A harder task, and a better question: which tiles should the compiler make 2:4?

- **Network:** 196 → 32 → 10 MLP on Fashion-MNIST, downscaled to 14×14 with 16
  grey levels. That gives 108 weight tiles: 4 × 25 in layer 1 (inputs padded to
  200), plus 2 × 4 in layer 2.
- **Chip side:** each batch of 8 images is 108 jobs. The test images don't all
  fit in the 128 KB shared memory, so they're streamed in chunks through the
  same "go" mailbox. The CPU packs the 8 predictions of a batch into one word
  with `SLL`/`OR`.
- **Two policies, for a given number of 2:4 tiles:**
  - **magnitude** (as for digits): the tiles whose best 2:4 pattern keeps the
    most weight go first;
  - **accuracy-aware**: repeatedly add the tile whose 2:4 mask raises loss the
    least on a held-out validation set (5,000 training images, never the test
    set).
- **Method:** each point is measured with and without the same 10-epoch
  fine-tune, over 5 training seeds, on all 10,000 test images.

`python3 compiler/fashion/train_fashion.py` (int8 test accuracy, mean ± sd over
5 seeds; cycles PREDICTED from per-job cost):

| 2:4 tiles | cycles / image | magnitude, fine-tuned | accuracy-aware, fine-tuned | magnitude, **no** fine-tune | accuracy-aware, **no** fine-tune |
|---|---|---|---|---|---|
| 0/108 | 10,409 | 86.78 ± 0.41% | 86.78 ± 0.41% | 86.52 ± 0.41% | 86.52 ± 0.41% |
| 27/108 | 9,507 | 86.69 ± 0.16% | 86.74 ± 0.32% | 79.57 ± 3.19% | **86.75 ± 0.12%** |
| 54/108 | 8,606 | 86.55 ± 0.30% | 86.76 ± 0.45% | 74.08 ± 3.44% | **86.26 ± 0.18%** |
| 81/108 | 7,705 | 86.52 ± 0.35% | 86.87 ± 0.27% | 72.05 ± 5.15% | **85.13 ± 0.27%** |
| 108/108 | 6,804 | 86.36 ± 0.38% | 86.36 ± 0.38% | 66.44 ± 5.07% | 66.44 ± 5.07% |

`sh scripts/run_fashion_sweep.sh`: the seed-0 models on the simulated chip, with
960 test images (96 per class) streamed in 8 chunks:

| model | 2:4 tiles | accuracy (960) | cycles / image | chip = reference |
|---|---|---|---|---|
| dense | 0/108 | 84.58% | 10,554 | 960/960 |
| magnitude, fine-tuned | 54/108 | 84.69% | 8,752 | 960/960 |
| accuracy-aware, fine-tuned | 81/108 | 84.27% | 7,851 | 960/960 |
| all 2:4, fine-tuned | 108/108 | 84.69% | 6,950 | 960/960 |
| magnitude, **no** fine-tune | 81/108 | 75.73% | 7,851 | 960/960 |
| accuracy-aware, **no** fine-tune | 81/108 | **83.12%** | 7,851 | 960/960 |

What it shows:

- **With fine-tuning, 2:4 is nearly free here too.** The whole range is within
  about 0.4 points, about one standard deviation, while cycles drop 1.52×
  (10,554 → 6,950 measured).
- **Without fine-tuning, the tile choice decides everything.** At 75% of tiles
  2:4, accuracy-aware selection keeps 85.1 ± 0.3% against 72.1 ± 5.2% for
  magnitude: 13 points better, and much steadier across seeds. On the chip, at
  the same 7,851 cycles per image, it scores 83.1% against 75.7%. That's what
  you need to deploy a sparse model without retraining, when no training data
  or compute is available.
- **Why it wins: the output layer is sensitive.** Accuracy-aware selection
  leaves layer 2 almost entirely dense and sparsifies layer 1 instead.
  Magnitude sparsifies most of layer 2. Across all 5 seeds, only 0–2 of the 8
  layer-2 tiles are among the accuracy-aware policy's first 81, against 7–8
  for magnitude.
- The chip matches the bit-exact reference on all 5,760 predictions (6 models
  × 960). Measured accelerator cycles agree with the per-job prediction to
  within 0.2%.

Limits:
- The 960-image chip subset scores about 2 points below the full 10,000-image
  test set for every model alike; that's sampling noise, so compare chip rows
  with each other.
- Results are from one dataset, one network size and greedy selection (not
  optimal).
- There's still no bias, and the clock figure is pre-layout only.

`python3 compiler/fashion/report_fashion.py` draws all of this, plus a gallery of
test images labelled with the simulated chip's own answers and the chip's
confusion matrix. Shirt, T-shirt, pullover and coat are the common mix-ups.
The data comes from `python3 compiler/fashion/fetch_fashion.py`, which
downloads it from Zalando's GitHub repository (MIT License) and checks the
published MD5s; the data isn't committed.

Full write-up, with how this relates to published work (PATCH, SparseGPT,
SpenseGPT): [results log, 2026-11-28](docs/results/2026-11-28-fashion-tile-policy.md).

### Cycle-budget compiler

`compiler/fashion/budget.py` turns a time budget into a network that meets it.
Give it a budget in accelerator cycles per image (or µs at a clock, default
220 MHz); it walks the accuracy-aware tile order, compiles each candidate tile
set, and runs the pipeline cycle model on its real descriptor list. It takes
the fewest 2:4 tiles that fit, then fine-tunes with those masks, quantises,
and writes a model the chip runs:

```
python3 compiler/fashion/budget.py --cycles 5000      # or: --us 22.7 [--mhz 220] [--policy magnitude] [--no-finetune]
python3 compiler/fashion/budget.py --curve            # cycles per image for 0..108 2:4 tiles
sh scripts/run_fashion.sh compiler/models/fashion_budget_accuracy_5000.json 2
```

Chip runs (16 images, bit-exact, seed 0; the retrained tile orders are
identical to the policy study's):

| budget, cycles/image (µs @ 220 MHz) | 2:4 tiles | predicted | chip (accelerator busy) | 10k test accuracy |
|---|---|---|---|---|
| 7,000 (31.8) | 28 | 6,987.5 | 6,987.5 | 86.74% |
| 6,000 (27.3) | 59 | 5,999.4 | 5,999.4 | 86.68% |
| 5,000 (22.7) | 91 | 4,978.2 | 4,978.2 | 86.85% |
| 5,000, no fine-tune, accuracy-aware | 91 | 4,978.2 | 4,978.2 | 84.58% |
| 5,000, no fine-tune, magnitude | 91 | 4,978.2 | 4,978.2 | 77.13% |

All dense is 7,880 cycles/image, all 2:4 4,436. Each tile switched to 2:4
saves about 32 cycles per image (255 per batch of 8). The regression checks
the 5,000 model: chip cycles equal to the prediction and within the budget.

What this shows, honestly: with fine-tuning, accuracy in this network hardly
depends on how many tiles are 2:4, so the budget costs almost nothing. Without
fine-tuning (one-shot deployment), choosing the tiles by validation loss keeps
7.5 points more accuracy than choosing by weight magnitude at the same budget.
The budget covers accelerator-busy cycles; the CPU's argmax and descriptor
patching add about 174 cycles per image on top. With every tile the same size,
the budget maps to a tile count; the model matters once tiles differ, and when
a change in the hardware (such as a wider MAC array) shifts the costs.
Write-up: [cycle-budget compiler](docs/results/2026-11-29-cycle-budget-compiler.md) (results log, 2026-11-29).

## Performance

Cycle counts from `accelerator_top_tb`, one 8×8 tile, no write-back:

| | Dense | Sparse 2:4 | Ratio |
|---|---|---|---|
| MACs | 512 | 256 | 2.0× |
| Compute phase | 580 cycles | 322 cycles | 1.80× |
| Whole job (fetch → done) | 706 cycles | 440 cycles | 1.60× |
| Bytes moved | 512 B | 448 B (incl. 64 B metadata) | 1.14× |

Where a job's cycles go (`profile_tb`, one job with write-back; every cycle in
exactly one bucket):

| Phase | Dense | 2:4 | Shrinks with 2:4? |
|---|---|---|---|
| descriptor fetch + check, dispatch | 27 | 27 | no |
| DMA into the scratchpads | 94 (64 beats) | 86 (56 beats) | barely |
| compute start-up | 4 | 4 | no |
| compute | 581 | 322 | yes, 1.80× |
| write-back | 64 | 64 | no |
| **total** | **771** | **504** | **1.53×** |

The gap between the 1.80× compute ratio and the whole-job ratio is the work
that doesn't shrink with sparsity. The profile showed the biggest piece used to
be the DMA: 214 cycles (dense) for 64 beats, because the scratchpad controller
took a 64-bit beat in two 32-bit writes and accepted only one beat every
3 cycles. Each scratchpad bank is now split into an even-word and an odd-word
half, each with the usual two ports, so a beat writes both halves in one cycle
and the controller accepts one beat every cycle. No third write port is needed.
That cut the DMA from 214 to 94 cycles (dense) and from 190 to 86 (2:4).

The next piece was the 2:4 compute start-up: 69 cycles, against 4 for dense.
The 2:4 engine computes from its own operand registers, not from the
scratchpads, and it filled them by reading the scratchpads back one element
per cycle after the DMA had finished (64 reads for B, plus latency). The
registers are now filled as the DMA writes the scratchpads, so they're already
full when the transfer completes and compute starts after 4 cycles, as for dense.
No storage is added; the same registers are just loaded earlier. Since the 2:4
engine reads only these registers, the 2:4 path no longer has a scratchpad at
all (it is built only with `-DSPARSE_READBACK`): the operands are stored once
instead of twice.

| | before | + one-beat DMA | + capture during DMA |
|---|---|---|---|
| dense job / 2:4 job (with write-back) | 891 / 674 | 771 / 570 | 771 / 504 |
| per-job 2:4 speedup | 1.32× | 1.35× | 1.53× |
| `accelerator_top_tb` dense / 2:4 | 826 / 610 | 706 / 506 | 706 / 440 |
| CPU test program (`riscv_pipeline_tb`) | 3,209 cycles | 2,761 | 2,629 |
| digits, cycles per image, dense / all 2:4 | 4,573 / 3,488 | 3,973 / 2,968 | 3,973 / 2,638 |

(With the job queue and double-buffered operands below: 3,041 / 1,765, and the CPU test program 2,493.)

The regression checks that the DMA takes under 2 cycles per beat and that the
compute start-up is at most 8 cycles. Two negative controls must fail it:
`-DSPAD_SERIAL_WRITE` (old scratchpad write) and `-DSPARSE_READBACK` (old 2:4
operand copy).

### Job queue and background write-back

Until this change jobs ran strictly one after another: the CPU could not issue
the next `FMAC_START` until the previous job, including its 64-cycle
write-back, had finished. Now:

- **The accelerator queues one job.** A `START` issued while a job runs is
  held and launched as soon as that job's compute is done. The CPU stalls a
  `START` only if a job is already queued.
- **Write-back runs in the background.** When a job's compute finishes, its
  write-back parameters (destination, stride, accumulate/ReLU flags) are
  copied into the write-back engine, the job completes, and the next job
  fetches its descriptor and loads its operands while the results are still
  being written.
- **Read-after-write guard.** If the next job's operand ranges (A, B, and the
  metadata for 2:4) overlap the range still being written, it waits before its
  DMA. In the "tail" test it would otherwise read stale words; with
  `-DNO_WB_RAW_GUARD` that test fails.
- **CPU side:** `FMAC_READ`, and loads and stores to the shared window, wait
  until the accelerator is idle (no job running or queued, no write-back in
  flight). Stores to the descriptor table wait while a job is queued, so a
  queued job's descriptor can't change before it is fetched (`-DNO_QDESC_GUARD`
  makes `shm haz_qdesc` fail). `all_done` now pulses once per job when its
  results are in memory.

A job issued behind another hides 62 of its predecessor's 64 write-back cycles;
if it has to wait for the guard, it gives 37 of them back. Measured in simulation:

| | dense | 2:4 |
|---|---|---|
| one job on its own | 769 | 502 |
| a second, independent job issued behind it | +709 | +442 |
| two-job pair, total (saving) | 1,478 (−60) | 944 (−60) |
| dependent pair, guard wait | 37 | 37 |

Accelerator-busy cycles for 16 images (2 batches), before → after:

| | before | after | change |
|---|---|---|---|
| digits, τ 0.85 (29 of 40 tiles 2:4) | 46,194 | 41,354 | −10.5% |
| Fashion-MNIST, all dense | 166,536 | 153,264 | −8.0% |
| Fashion-MNIST, 81 of 108 tiles 2:4 | 123,282 | 110,010 | −10.8% |

The cycle model in the compilers (`nncompile.batch_cycles`) now adds up the
per-job costs, takes off 62 cycles for each job issued behind a job that writes
back, and adds 37 for each job that has to wait for the guard. It matches the
chip exactly on both demos (whose jobs all write back and never hit the guard). With every job shortened by the same amount, the ratio between
dense and 2:4 per image grows: digits, 360 images, 3,973 / 2,638 → 3,661 /
2,326 cycles per image (dense / all 2:4), 1.51× → 1.57×.

Area: +2,510 µm² (+1.1%, 232,321 → 234,831 µm², yosys-slang + Nangate45, no
buffering) for the write-back parameter registers, the queue entry and the
range comparators. Timing has not been re-run yet.
Write-up: [job queue and background write-back](docs/results/2026-11-28-job-queue-background-writeback.md) (results log, 2026-11-28).

### Double-buffered operands

With the queue, only the write-back overlapped; the next job's descriptor
fetch and DMA still waited for the previous compute. Now each subsystem has
two operand buffers (the dense scratchpad banks A and B hold two tiles; the
2:4 path has two sets of operand registers), and the scheduler has two
stages:

- **Load stage:** fetch the next descriptor, dispatch it, DMA its operands
  into the free buffer. This runs while the previous job computes.
- **Compute stage:** a loaded job starts computing one cycle after the
  previous compute ends, then hands its results to the write-back engine.

At most one job is in each stage, so two buffers per subsystem are enough.
Computes stay in order. The read-after-write guard now also covers the job
that is still computing: a job that reads an earlier job's output waits until
that output has been written back, so dependent jobs don't overlap (in
`overlap_tb` the chained second job waits 618 cycles, dense). The next job's
compute writes into the result array the write-back is still reading. Both
go in row-major order and the write-back reads one element per cycle, so it
stays ahead; an assertion checks every result write.

Measured in simulation (VERIFIED-HERE):

| | dense | 2:4 |
|---|---|---|
| one job on its own | 766 | 502 |
| second independent job issued behind it (queue only → double-buffered) | +709 → +582 | +442 → +327 |
| two-job pair, total | 1,478 → 1,348 | 944 → 829 |

Accelerator-busy cycles for 16 images (2 batches):

| | queue only | double-buffered | change |
|---|---|---|---|
| digits, τ 0.85 | 41,354 | 32,120 | −22.3% |
| Fashion-MNIST, all dense | 153,264 | 126,080 | −17.7% |
| Fashion-MNIST, 81 of 108 tiles 2:4 | 110,010 | 84,770 | −22.9% |

CPU test program: 2,628 → 2,493 cycles.

Steady state, a job costs its compute plus about one cycle (581 dense, 326
2:4) whenever its load (97 / 88 cycles) fits under the previous compute, which
it always does. The compiler's cycle model (`nncompile.batch_cycles`) is now a
small two-stage pipeline model with constants from a trace; it matches the
chip exactly on the runs above. Digits sweep, 360 images, cycles per image
(dense / all 2:4): 3,661 / 2,326 → 3,041 / 1,765 (−16.9% / −24.1%), 1.57× →
1.72×, all 360/360 bit-exact.

Area: 234,831 → 302,656 µm² (+67,825, +28.9%; yosys-slang + Nangate45, no
buffering): the two 128-word operand banks (+43k) and the second set of 2:4
operand registers with its selection mux (+23k). That is more than the
+40–60k estimated beforehand. With `BUFFER=1`: 245,478 → 306,364 µm² (+24.8%),
worst slack +5.465 ns at 10 ns, ≈220 MHz pre-layout, unchanged.
Write-up: [double-buffered operands](docs/results/2026-11-28-operand-double-buffering.md) (results log, 2026-11-28).

### 8 MAC lanes (build option): when compute stops being the bottleneck

Each subsystem had one MAC unit, so an 8×8×8 dense tile took 512 cycles of
multiply-accumulates. `-DWIDE_MAC` builds 8 lanes per subsystem instead: one
row of C per pass, lane j accumulating column j. The dense engine reads a
whole 8-word row of B per cycle (a wide read port on bank B); the 2:4 engine
already has its operands in registers. The default build stays 1 lane; the
regression runs the functional tests and both NN demos in both builds.

| accelerator-busy cycles, 16 images | 1 lane | 8 lanes | speedup |
|---|---|---|---|
| single job, dense / 2:4 | 766 / 502 | 269 / 222 | 2.8× / 2.3× |
| digits, all dense | 46,928 | 10,288 | 4.6× |
| digits, all 2:4 | 26,510 | 9,492 | 2.8× |
| Fashion-MNIST, all dense | 126,080 | 27,288 | 4.6× |
| Fashion-MNIST, all 2:4 | 70,982 | 25,268 | 2.8× |

With 8 lanes the compute (84 dense, 46 2:4) is shorter than loading the next
job's operands (about 116 cycles between loads), so every job is load-bound,
and dense and 2:4 load almost the same bytes: the activations (B) are dense
either way, only the weights shrink. **The 2:4 advantage drops from 1.77× to
1.08×** (digits, all dense vs all 2:4, accelerator cycles). In the budget
compiler's terms, one more 2:4 tile saves about 32 cycles per image with 1
lane and about 1.1 with 8 lanes (`budget.py --curve --wide`).

This is the expected result for a load-bound design: 2:4 sparsity only helps
speed if it also cuts the bytes moved, for example compressed weight transfers
or keeping weights resident across images.

New hazard: the 8-lane 2:4 engine stores 8 results every 5 cycles, faster than
the write-back reads them, so a 2:4 compute does not start while a 2:4
write-back is in flight (a hard guard in the scheduler; with today's timings it
never has to wait). The cycle model (`nncompile.batch_cycles`, now also
modelling write-back engine contention) matches the chip exactly in both
builds.

Digits sweep (360 images, cycles per image incl. CPU): dense 3,041 → 751,
all 2:4 1,765 → 702, so dense ÷ 2:4 goes from 1.72× to 1.07×. With
`BUFFER=1`: 306,364 → 448,765 µm² (+46.5%), worst slack +4.381 ns at 10 ns,
≈178 MHz pre-layout (was ≈220). At those clocks a dense image takes 4.2 µs
instead of 13.8 µs.
Write-up: [8 MAC lanes](docs/results/2026-11-29-eight-mac-lanes.md) (results log, 2026-11-29).

### Activation reuse: loading each activation tile once

In a layer, every output tile multiplies the same activation tile (B) by a
different weight tile (A). The compiler now orders each layer's jobs K-tile
first, so the jobs that share an activation tile run back to back, and the
hardware skips reloading a B tile it already holds:

- Each subsystem has two B buffers, chosen per job independently of the A
  buffers, each with a tag (address and shape of the tile it holds). A job whose
  B tile is tagged reads it from that buffer and transfers only A (and 2:4
  metadata). A miss loads B into the buffer the subsystem's previous job did
  not use: that job may still be computing, and every older one has finished.
- A tag is dropped when a result write-back writes any byte of its tile, and
  all tags are dropped on any CPU store through the shared-memory window. The
  read-after-write-back guard still holds a job until pending write-backs to its
  sources are done, so a reused tile is never stale. (Testbenches that write
  memory through a backdoor drop the tags too.)
- 8 lanes only: a 2:4 write-back now reads a copy of the 64 results taken when
  it launches, so the next 2:4 compute no longer waits for it. With reuse this
  was the new 2:4 bottleneck.

Loading a job takes 97 → 51 cycles (dense) and 88 → 42 (2:4) when B is
reused. The cycle model tracks the tags and still matches the chip exactly.

| 8 lanes, accelerator-busy cycles per image | before | reuse | + result copy |
|---|---|---|---|
| digits, all dense | 643 | 503 | 503 |
| digits, all 2:4 | 593 | 576 | 432 |
| Fashion-MNIST, all dense | 1,706 | 1,310 | 1,310 |
| Fashion-MNIST, all 2:4 | 1,579 | 1,530 | 1,125 |

Dense ÷ 2:4 on 8 lanes goes from 1.08× to 1.16× (both models). Digits sweep
(360 images, cycles per image incl. CPU): dense 751 → 611, all 2:4 702 → 541.
With 1 lane nothing changes (3,041 / 1,765): the next job's load was already
hidden behind the compute. Mixed layers gain less than all-dense or all-2:4
ones, because each subsystem keeps its own copy of the activation tile (digits
with 9 of 40 tiles 2:4: 630 cycles per image, more than all dense).
Area (unbuffered, sandbox Yosys): 1 lane 302,602 → 310,162 µm² (+2.5%),
8 lanes 434,433 → 458,696 µm² (+5.6%; the result copy is 2,048 flip-flops).
`-DNO_B_REUSE` and `-DNO_WB_SNAPSHOT` build without them; `JOB_ORDER=n` restores
the old job order. Tests: `reuse_tb` (a 48-job mixed stream, and invalidation
by write-back and by CPU store) with two negative controls.

### Descriptor prefetch

Between two jobs the sequencer used to read the next job's 8-word descriptor
only after the previous job had handed over: 26 cycles from one load to the
next, more than a third of an 8-lane 2:4 job. Now, while a job runs and another
is queued, the fetch unit reads the queued job's descriptor in the background;
when the running job hands over, the queued one goes straight to dispatch, and
the next load starts 8 cycles after a hand-over instead of 27. The queued job's
descriptor cannot change meanwhile: the CPU's descriptor-table stores already
wait while a job is queued, and now also while a prefetch runs.
`-DNO_DESC_PREFETCH` builds without it; `-DPREFETCH_WRONG_INDEX` (prefetch the
running job's descriptor) is a negative control that must fail `overlap_tb`.

| 8 lanes, accelerator cycles per image | reuse | + prefetch |
|---|---|---|
| digits, all dense | 503 | 477 |
| digits, all 2:4 | 432 | 365 |
| Fashion-MNIST, all dense | 1,310 | 1,244 |
| Fashion-MNIST, all 2:4 | 1,125 | 948 |

Dense ÷ 2:4 on 8 lanes is now **1.31×** (both models; it was 1.08× before
reuse). Digits sweep (360 images, cycles per image incl. CPU): dense 611 → 585,
all 2:4 541 → 474, and the mixed models now fall steadily with more 2:4 tiles
(585, 587, 584, 579, 571, 534, 489, 474). 1 lane is unchanged (compute-bound).
Area: 1 lane 310,162 → 310,594 µm² (+0.14%), 8 lanes 458,696 → 458,968 µm² (+0.06%).

The exact cycle model caught a bug here: with prefetch, the chip ran 15 cycles
per batch slower than predicted on one mixed model. A tag written in the same
cycle as a write-back hit the tile it replaced was checked against the old tile
and dropped, so a later job missed. Results were still correct (a miss only
reloads); the fix checks a replaced entry against its new tile.

### Larger workload: matrix multiply up to 96×96×96

`compiler/gemm/gemm.py` compiles C = A × B (int8 operands, int32 results; A
dense or pruned 2:4 along K) into one job per 8×8×8 tile and a CPU program that
streams every job through a **single** descriptor-table entry: per job the CPU
stores srcA (and metadata) and dst, and START; srcB and the flags change once
per K-tile. Jobs run output-column tile outer, K-tile middle, row tile inner, so
consecutive jobs share their B tile. 96×96×96 is 1,728 jobs, 13.5× the table's
128 entries, and A, B and C fill 108 KB of the 128 KB shared memory.
`sh scripts/run_gemm.sh M N K dense|sparse` checks every word of C against a
Python reference and compares the accelerator-busy cycles with the cycle model;
`sh scripts/run_gemm_sweep.sh` runs 16³ … 96³.

| size | jobs | 1 lane, cycles/job dense / 2:4 | 8 lanes, cycles/job dense / 2:4 |
|---|---|---|---|
| 16³ | 8 | 605.0 / 348.9 | 115.9 / 91.4 |
| 32³ | 64 | 584.9 / 329.7 | 92.8 / 70.7 |
| 64³ | 512 | 582.4 / 327.3 | 87.9 / 67.0 |
| 96³ | 1,728 | 582.1 / 327.1 | 86.8 / 66.2 |

Every run is bit-exact and lands exactly on the cycle model, so the CPU keeps
the queue full even while writing every descriptor. At 96³ the 2:4 speed-up is
1.78× with 1 lane and 1.31× with 8, the same as the two networks; the 8-lane
dense path sustains 5.9 of its 8 MACs per cycle (counting the CPU's cycles too).
What each 8-lane feature does at 96³ (cycles per job, dense / 2:4): none 125 /
116 (1.08×); + activation reuse 88 / 111 (0.79×: the 2:4 write-back wait now
dominates); + 2:4 write-back copy 88 / 74 (1.20×); + descriptor prefetch 87 / 66
(1.31×).

Streaming through one entry relies on the descriptor-store guards. Removing
both (`-DNO_QDESC_GUARD -DNO_DESC_STORE_GUARD`) corrupts C; removing only the
queued-job guard is harmless *with* prefetch (the prefetch reads the queued
descriptor while stores still wait, and later stores reach an entry already
read) but corrupts C without it. Both are negative controls in the regression.

An earlier loader/compute optimisation pass (tag `opt-v1`) took the
dense job from 2487 to 826 cycles and the sparse job from 1255 to 610.
Write-ups: [DMA](docs/results/2026-11-28-dma-one-beat-per-cycle.md), [2:4 start-up](docs/results/2026-11-28-sparse-operand-capture.md) (results log, 2026-11-28).

## Area and timing

Yosys (slang front-end) + OpenSTA, Nangate45 typical corner, post-synthesis,
pre-layout (no wire load, ideal clock), 10 ns target. The descriptor memory is
treated as an SRAM macro (black box), as a real chip would; synthesising it as
flip-flops adds about 301,000 µm² and creates huge-fanout nets.

| Block | Area (µm²) | Fmax (pre-layout) |
|---|---|---|
| Descriptor fetch unit | 5,147 | ≈ 198 MHz |
| Descriptor controller | 2,280 | ≈ 171 MHz |
| Top-level sequencer | ≈ 92 | – |
| **Dispatch control total** | **≈ 7,519** | **≥ 171 MHz** |
| Whole accelerator, as synthesised | 232,321 | – (see below) |
| Whole accelerator, with load buffering (`BUFFER=1`) | 243,460 | **≈ 217 MHz** (slack +5.4 ns at 10 ns) |

Dispatch control is about **3.2% of the accelerator's logic area**.

**Whole-design timing needs `BUFFER=1`.** Without it, Yosys picks each gate
for its logic function only, so a signal with thousands of loads (for example
the write-back read index, which selects one of 64 64-bit results) sits on one
small gate. The worst slack then measures that net, not the logic, and it swings
between −25 and −75 ns with unrelated changes. `BUFFER=1` gives ABC a driving
cell and an output load, so it buffers and sizes gates as a real flow would.
That costs 4.8% area, and the worst path becomes about 4.6 ns of ordinary logic
and buffer chains. It is still an estimate: no placement, wires or clock tree.

**Area history** (whole accelerator, same toolchain): 284,411 µm² before the
2026-11-28 changes; 232,321 after them (−18.3%). The one-beat DMA made the
scratchpad banks slightly smaller, and the 2:4 operand capture added about
12,500 µm². The 2:4 path's scratchpad, now unused, was removed (about
−66,000 µm²): its operands are stored once instead of twice. Details:
[results log, 2026-11-28 synthesis](docs/results/2026-11-28-synthesis-area-timing.md).
An earlier run of a different Yosys version, before write-back, gave 283,408 µm².

Reproduce: `sh scripts/synth_nangate.sh accelerator_top 10` (add `BUFFER=1`
for timing), `sh scripts/synth_nangate.sh descriptor_fetch_unit 10`,
`sh scripts/synth_nangate.sh descriptor_controller 10`
(`SRAM_BB=0` synthesises the descriptor memory as flip-flops).

## Known limits

- One 8×8 tile per descriptor. Larger K runs as several descriptors with
  `FLAG_ACCUMULATE`; larger M/N as more descriptors (no hardware tiling loop yet).
- Accumulation is 32-bit and wraps (no saturation).
- The CPU can't touch the shared memory until the accelerator is idle (it
  stalls). The job queue is one deep; dependent jobs (one reads the other's
  output) don't overlap; the result arrays are single copies (the write-back
  stays ahead of the next compute by construction, checked by an assertion;
  the 8-lane 2:4 write-back reads a copy instead).
- Activation reuse assumes the shared memory is written only by the
  accelerator's write-back and by CPU stores through the window (true of this
  system). Anything else that writes it must also clear the reuse tags.
- A descriptor is one 8×8 tile; the double-buffered dense scheduler no longer
  loops over tiles (an assertion reports a multi-tile descriptor).
- Write-back stores the low 32 bits of each result (no saturation yet).
- The shared data memory is a behavioural model (not synthesisable;
  black-boxed in synthesis).
- CPU: no `JAL`/`JALR` (so no function calls), no byte/halfword loads and
  stores, no `AUIPC`, no multiply.
- In Icarus the sparse result is read through a hierarchical reference (an
  Icarus port limitation); other tools use the port path.
- The dense MAC counter is cumulative across jobs (it does not reset per job).
- No formal verification yet. Early SVA files for the fetch unit are kept in
  `legacy/assertions/` but are not part of the regression.
- Whole-accelerator timing is a pre-layout estimate (≈220 MHz with `BUFFER=1`); no placement, routing or clock tree yet (OpenROAD).

## Run it

Needs Icarus Verilog ≥ 12 and Python 3. Synthesis also needs Yosys with the
slang plugin (OSS CAD Suite), OpenSTA, and a Nangate45 `.lib`.

```sh
sh scripts/run_all.sh                     # everything, about 1 min
sh scripts/run_all.sh 200                 # same, with a 200-seed random sweep
sh scripts/run_tb.sh riscv_pipeline_tb    # one testbench
DEFS="-DNC_TRACE" sh scripts/run_tb.sh riscv_pipeline_tb   # with per-cycle CPU trace
sh scripts/synth_nangate.sh accelerator_top 10             # area + timing
sh scripts/run_nn.sh                      # digit classifier, 360 images on the chip (~1 min)
sh scripts/run_nn_sweep.sh                # accuracy vs cycles for every model (a few min)
python3 compiler/train.py                 # retrain + re-partition (needs numpy)
python3 compiler/report.py                # what the network learned -> results/nn_report.html (needs numpy)
python3 compiler/fashion/fetch_fashion.py # Fashion-MNIST: download + check MD5 + 14x14 (needs numpy)
python3 compiler/fashion/train_fashion.py # 2 policies x 5 seeds (~5 min; needs numpy)
sh scripts/run_fashion_sweep.sh           # 6 models x 960 images on the chip (~20-30 min)
python3 compiler/fashion/report_fashion.py   # -> results/fashion_report.html
```

## Repository layout

```
src/                  RTL (CPU + accelerator); riscv_pipeline.v is the system top
verification/tb/      testbenches in the regression (shm_tb: shared window)
verification/stale/   older unit testbenches that no longer match the RTL
scripts/              run_all.sh, runners, program/data generators, synthesis
scripts/history/      patch scripts that introduced past fixes (already applied)
mem files/            program and data images
compiler/             train.py, nncompile.py, models/ (trained + partitioned), digits.npz
compiler/fashion/     Fashion-MNIST: fetch, train (two tile policies), fcompile, report
docs/                 design notes, ISA docs, decision records (see docs/README.md)
legacy/               retired RTL, old flow scripts, early SVA files
```

## Roadmap

1. Make the accelerator usable as a small NPU: ~~write results to `dst_addr`~~,
   ~~a CPU-visible shared data window~~, ~~K-tile accumulation (`FLAG_ACCUMULATE`)~~, ~~fused ReLU (`FLAG_RELU_ENABLE`)~~ (done),
   and ~~the RV32I ALU and branches on the CPU~~ (done).
2. ~~A small compiler that chooses dense or 2:4 per tile and emits descriptors
   and the RISC-V program; digit recognition on NeuroCore with accuracy against
   cycles~~ (done). ~~A harder dataset and an accuracy-aware tile choice~~ (done:
   Fashion-MNIST). Next: biases, a larger network, and a joint search over tile
   choice and fine-tune budget.
3. Optional: descriptor chaining (one `START` per layer), the systolic array
   from [tpu_research](https://github.com/SandyGowda-op/tpu_research) as the
   dense engine, and an FPGA demo.

## Related repositories

- [riscv-ai-accelerator](https://github.com/SandyGowda-op/riscv-ai-accelerator): the CPU on its own
- [neurocore-accel](https://github.com/SandyGowda-op/neurocore-accel): the accelerator on its own
- [tpu_research](https://github.com/SandyGowda-op/tpu_research): systolic-array GEMM study

## License

MIT
