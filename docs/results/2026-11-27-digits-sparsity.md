# 2026-11-27: digit recognition on NeuroCore, dense vs 2:4 per tile

**Status:** MEASURED. Reproduced on two machines with identical results:
the author's (Icarus Verilog 14.0 devel, `s20260301-174-gc7530dbcc`) and a
second environment (Icarus 12.0 and 14.0).
**Commit:** `45083ee` ("Digit recognition end to end: compiler picks dense or
2:4 per tile, bit-exact on chip, accuracy vs cycles").

## Question

If software decides per 8×8 weight tile whether to run it dense or 2:4 sparse,
how much accelerator time does that save on a real (if small) network, and what
does it cost in accuracy? The hardware does no checking of its own; it runs
whatever the compiler emits.

## Setup

- **Network:** 64 → 32 → 10 MLP, ReLU, no biases. int8 weights; inputs are
  pixels 0–16; 32-bit integer activations with no requantisation.
- **Data:** 8×8 handwritten digits (UCI Optical Recognition of Handwritten
  Digits, CC BY 4.0, scikit-learn copy). 1,437 training / 360 test images
  (36 per class, fixed split, seed 7).
- **Training (`compiler/train.py`, numpy):** 150 epochs, Adam. Each 8×8 weight
  tile (40 in all: 32 in layer 1, 8 in layer 2) goes 2:4 if its best 2:4 pattern
  keeps at least a fraction τ of the tile's squared magnitude. Masks are then
  held fixed, and every model, including the all-dense baseline, gets the same
  40-epoch fine-tune, then int8 quantisation.
- **Compiler (`compiler/nncompile.py`, stdlib):** computes `Hᵀ = Wᵀ·Xᵀ`, so
  weights are the compressible operand and each layer's output tiles are the
  next layer's input tiles. Per batch of 8 images there are 40 descriptors: 32
  for layer 1 (`FLAG_WRITEBACK`, then `FLAG_ACCUMULATE`, then
  `FLAG_RELU_ENABLE` on the last K-tile) and 8 for layer 2. The CPU program
  patches the image address with `SW`, starts the jobs, and does argmax with
  `SLLI`/`LW`/`BGE`/`BLT`. The CPU never moves activations.
- **Hardware:** RTL simulation of the full system, CPU and accelerator
  (`verification/tb/nn_tb.sv`). Every prediction and the last batch's 128
  output scores are checked against a bit-exact integer reference.

## Results

`sh scripts/run_nn_sweep.sh`, all 360 test images per point:

| τ | 2:4 tiles | accuracy | cycles / image | chip = reference |
|---|---|---|---|---|
| 1.01 (dense) | 0/40 | 96.39% | 4,573 | 360/360 |
| 0.95 | 1/40 | 96.39% | 4,546 | 360/360 |
| 0.92 | 2/40 | 95.83% | 4,519 | 360/360 |
| 0.90 | 9/40 | 95.83% | 4,329 | 360/360 |
| 0.88 | 15/40 | 96.39% | 4,166 | 360/360 |
| 0.85 | 29/40 | 95.83% | 3,786 | 360/360 |
| 0.80 | 38/40 | 95.83% | 3,542 | 360/360 |
| 0 (all 2:4) | 40/40 | 95.83% | 3,488 | 360/360 |

Accuracy before fine-tuning (int8, from `train.py`), for comparison:

| τ | 1.01 | 0.95 | 0.92 | 0.90 | 0.88 | 0.85 | 0.80 | 0 |
|---|---|---|---|---|---|---|---|---|
| pruned, no fine-tune | 96.11% | 96.39% | 96.39% | 95.83% | 95.28% | 94.44% | 92.78% | 85.28% |

## Findings

1. **1.31× fewer cycles per image with every tile 2:4** (4,573 → 3,488), for
   0.56 points of accuracy (96.39% → 95.83%). That is 2 images out of 360,
   within the noise of a test set this size.
2. **Fine-tuning is what makes it free.** Pruned without fine-tuning, the
   all-2:4 network drops to 85.3%. With the masks fixed it recovers to 95.8%
   in about 5 epochs (`compiler/report.py`, section 2).
3. **The cycle model is predictable.** Measured accelerator-busy cycles match
   `nbatch × Σ(890 per dense job, 674 per 2:4 job)` to within 0.2% at every
   point, so cycles can be predicted at compile time.
4. **The CPU is not the bottleneck.** The accelerator is busy 96–97% of all
   cycles; the rest is argmax and descriptor patching.
5. **The tile choice is a per-tile trade-off.** The best 2:4 pattern keeps
   79–96% of a tile's magnitude depending on the tile. τ orders the tiles by
   how cheaply they compress, so the curve between the end points can be
   tuned to a cycle budget.
6. **Correctness:** the RTL equals the integer reference for 2,880 of 2,880
   predictions (8 models × 360 images). The regression also checks a negative
   control: with ReLU compiled out the end-to-end comparison fails.

## Limits

- The task is small and easy. A flat accuracy curve here says little about
  harder networks.
- There are no biases, because the hardware has no bias add.
- τ is a magnitude rule, not an accuracy-aware search.
- One train/test split and one training seed, with no confidence intervals.
- Cycles are from RTL simulation. Whole-design Fmax isn't measured, so there's
  no time or energy claim.
- The 2:4 saving per job is 1.32× (890 → 674 cycles), not 2×, because DMA,
  dispatch and write-back don't shrink with sparsity.

## Reproduce

```sh
git checkout 45083ee
sh scripts/run_nn_sweep.sh                 # table above, results/nn_sweep.csv
python3 compiler/train.py                  # retrain (numpy); models are byte-identical
python3 compiler/report.py                 # results/nn_report.html (needs numpy)
```

## Next

- A harder task (larger images or more classes) where 2:4 costs accuracy, so
  the curve has a real knee.
- An accuracy-aware tile choice instead of a magnitude threshold.
- Biases: preload `dst`, or add a bias row.
- Several seeds and splits, to get error bars.
- Whole-design Fmax (OpenROAD), to turn cycles into time.
