# 2026-11-28: Fashion-MNIST, which tiles should go 2:4?

**Status:** MEASURED (chip runs). The six chip runs were reproduced with
identical results on two machines: the author's (Icarus Verilog 14.0 devel,
`s20260301-174-gc7530dbcc`) and a second environment (Icarus 12.0 and 14.0).
The 5-seed training table comes from `compiler/fashion/train_fashion.py` in the
second environment (numpy 2.5). Its seed-0 outputs are the committed models
that were run on the chip.
**Commit:** `05879b3` ("Fashion-MNIST: accuracy-aware vs magnitude tile choice,
5 seeds, streamed chip runs, report with chip predictions").
**Follows:** [2026-11-27 digits](2026-11-27-digits-sparsity.md). On digits, 2:4
cost nothing, so the tile choice could not matter.

## Question

On a harder task, which weight tiles should the compiler make 2:4? Does it
matter how they're chosen, both with and without fine-tuning afterwards?

## Setup

- **Data:** Fashion-MNIST (Zalando Research, MIT License), fetched from the
  dataset's GitHub repository and checked against the published MD5s
  (`compiler/fashion/fetch_fashion.py`). Downscaled to 14×14 by 2×2 averaging,
  with 16 grey levels. 55,000 train / 5,000 validation (fixed split) / 10,000
  test.
- **Network:** 196 → 32 → 10 MLP, ReLU, no biases, int8 weights (one scale per
  layer), 32-bit integer activations. There are 108 weight tiles of 8×8:
  layer 1 is 4 × 25 (inputs padded to 200) and layer 2 is 2 × 4 (10 outputs
  padded to 16).
- **Policies,** for a given number n of 2:4 tiles:
  - **magnitude:** the n tiles whose best 2:4 pattern keeps the largest share of
    the squared weight;
  - **accuracy-aware:** greedy; repeatedly add the tile whose 2:4 mask raises
    the *validation* loss least, using the base weights with no retraining
    while choosing.
- **Evaluation:** each point is measured as pruned and quantised with no
  fine-tuning, and after the same 10-epoch masked fine-tune, over 5 training
  seeds. Accuracy is on all 10,000 test images.
- **Chip:** RTL simulation of the full CPU and accelerator. Each batch of 8
  images is 108 jobs. 960 test images (96 per class) are streamed through the
  128 KB shared memory in 8 chunks of 15 batches, using a host/CPU mailbox. The
  CPU packs the 8 predictions per batch into one word with `SLL`/`OR`. Every
  prediction is compared with a bit-exact integer reference.

## Results

5 seeds, int8 test accuracy (10,000 images), mean ± sd. Cycles are PREDICTED
from the measured per-job cost (890 dense, 674 for a 2:4 job):

| 2:4 tiles | cycles / image | magnitude, fine-tuned | accuracy-aware, fine-tuned | magnitude, no fine-tune | accuracy-aware, no fine-tune |
|---|---|---|---|---|---|
| 0/108 | 12,015 | 86.78 ± 0.41% | 86.78 ± 0.41% | 86.52 ± 0.41% | 86.52 ± 0.41% |
| 27/108 | 11,286 | 86.69 ± 0.16% | 86.74 ± 0.32% | 79.57 ± 3.19% | 86.75 ± 0.12% |
| 54/108 | 10,557 | 86.55 ± 0.30% | 86.76 ± 0.45% | 74.08 ± 3.44% | 86.26 ± 0.18% |
| 81/108 | 9,828 | 86.52 ± 0.35% | 86.87 ± 0.27% | 72.05 ± 5.15% | 85.13 ± 0.27% |
| 108/108 | 9,099 | 86.36 ± 0.38% | 86.36 ± 0.38% | 66.44 ± 5.07% | 66.44 ± 5.07% |

Chip (`sh scripts/run_fashion_sweep.sh`): seed-0 models, 960 test images, all
measured:

| model | 2:4 tiles | accuracy (960) | cycles / image | chip = reference |
|---|---|---|---|---|
| dense (magnitude_000) | 0/108 | 84.58% | 12,174 | 960/960 |
| magnitude, fine-tuned | 54/108 | 84.69% | 10,710 | 960/960 |
| accuracy-aware, fine-tuned | 81/108 | 84.27% | 9,977 | 960/960 |
| all 2:4, fine-tuned | 108/108 | 84.69% | 9,245 | 960/960 |
| accuracy-aware, no fine-tune | 81/108 | 83.12% | 9,977 | 960/960 |
| magnitude, no fine-tune | 81/108 | 75.73% | 9,977 | 960/960 |

## Findings

1. **With fine-tuning, 2:4 is nearly free here too.** All points lie within
   about 0.4 points of each other, roughly 1 sd, while measured cycles per
   image drop 1.32× (12,174 → 9,245).
2. **Without fine-tuning, the choice of tiles decides the result.** At 81/108
   tiles 2:4, accuracy-aware selection gives 85.13 ± 0.27% against
   72.05 ± 5.15% for magnitude: 13 points better, with about 1/20 of the
   spread across seeds. On the chip, at identical cycles (9,977 per image), it
   scores 83.12% against 75.73%. This is the regime that matters when a sparse
   model must be deployed without retraining.
3. **Why:** the output layer is sensitive. In every seed, only 0–2 of the 8
   layer-2 tiles are among the accuracy-aware policy's first 81 picks (they are
   usually chosen last), against 7–8 for magnitude. At seed 0 and 81 tiles,
   accuracy-aware has layer 1 at 81/100 sparse and layer 2 at 0/8; magnitude
   has 74/100 and 7/8.
4. **Correctness and the cycle model.** The chip equals the reference on
   5,760/5,760 predictions. Measured accelerator-busy cycles agree with the
   per-job prediction to within 0.12% at every point. Streaming the images
   costs nothing visible: the accelerator is busy 98% of the time.

## Relation to prior work

These findings reproduce known effects rather than new ones; the contribution
here is measuring them end to end on open, verified RTL.

- Choosing dense or 2:4 per tile has been proposed for LLMs on GPUs, with a
  learned (not greedy) selection: PATCH, "Learnable Tile-Level Hybrid Sparsity
  for LLMs" ([arXiv:2509.23410](https://arxiv.org/abs/2509.23410)).
- That later layers are more sensitive to 2:4 was reported for very large
  models by SparseGPT ([arXiv:2301.00774](https://arxiv.org/abs/2301.00774),
  partial N:M sensitivity).
- One-shot pruning to a hybrid sparse/dense format: SpenseGPT
  ([arXiv:2606.10445](https://arxiv.org/abs/2606.10445)).

## Limits

- One dataset and one small network, so these are not LLM-scale results.
- The selection is greedy, which is cheap but not optimal; learned selection
  (as in PATCH) would likely do better.
- The chip subset reads about 2 points below the full test set for every model
  alike (sampling), so compare chip rows with each other.
- There are no biases and there's no clock-speed figure, so cycles can't yet be
  turned into time or energy.
- Per job, 2:4 gives 1.32×, not 2×: DMA, dispatch and write-back don't shrink
  with sparsity.
- The 5-seed table was produced in one environment. Retraining with a
  different numpy may make slightly different greedy choices; the committed
  models are the measured ones.

## Reproduce

```sh
git checkout 05879b3
sh scripts/run_fashion_sweep.sh               # chip table above (~20-30 min)
/usr/bin/python3 compiler/fashion/report_fashion.py   # results/fashion_report.html
# retraining (optional):
/usr/bin/python3 compiler/fashion/fetch_fashion.py    # download + MD5 check + 14x14
/usr/bin/python3 compiler/fashion/train_fashion.py    # 5 seeds, ~5 min
```

## Next

- Reduce the fixed per-job overhead (operand reuse or descriptor chaining), so
  2:4 approaches the 1.8× compute saving.
- A compiler that meets a cycle budget exactly, using the per-job cycle model
  (accurate to within 0.2%), and picks the most accurate tile set within it.
- Clock speed and area via OpenROAD, so cycles become time and area cost.
