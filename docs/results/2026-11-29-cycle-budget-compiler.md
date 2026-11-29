# 2026-11-29: cycle-budget compiler (Fashion-MNIST)

**Status:** MEASURED on the author's machine: regression 46/46 (including the
5,000-budget chip run: cycles = prediction, within budget) and `--curve`
identical to the table below. **Commit:** `4bd6ebe`. The other four budget
points were run in the development environment.
**Follows:** [Fashion tile policy](2026-11-28-fashion-tile-policy.md) and
[double-buffered operands](2026-11-28-operand-double-buffering.md), whose
pipeline cycle model matches the chip exactly.

## Question

Can the compiler take a time budget per image and produce a network that the
chip runs within that budget, with the accuracy kept as high as possible, and
is the prediction exact enough to guarantee the budget before simulation?

## Method

`compiler/fashion/budget.py`:

1. Base network and tile orders as in `train_fashion.py`, seed 0 (cached in
   `models/fashion_budget_cache.npz`). Retrained here, both orders (accuracy-aware
   and magnitude) are identical to the ones stored in the study's models.
2. For n = 0, 1, … 2:4 tiles in the chosen order: compile the tile set with
   `fcompile.build` and run `nncompile.batch_cycles` (load / compute pipeline
   model) on the real descriptor list. Take the smallest n that fits the budget.
3. Fine-tune 10 epochs with those masks (or not: `--no-finetune`), int8
   quantise, write `models/fashion_budget_<policy>_<budget>.json`.

Budget unit: accelerator-busy cycles per image, or µs at a clock (`--us`,
`--mhz`, default 220 MHz pre-layout).

## Results

Chip runs, `sh scripts/run_fashion.sh <model> 2` (16 images, all bit-exact
against the reference):

| budget, cycles/image (µs @ 220 MHz) | policy | 2:4 tiles (L1 / L2) | predicted | chip | 10k test acc | 960 chip-subset acc |
|---|---|---|---|---|---|---|
| 7,000 (31.8) | accuracy, fine-tuned | 28 (28 / 0) | 6,987.5 | 6,987.5 | 86.74% | 83.96% |
| 6,000 (27.3) | accuracy, fine-tuned | 59 (59 / 0) | 5,999.4 | 5,999.4 | 86.68% | 83.75% |
| 5,000 (22.7) | accuracy, fine-tuned | 91 (90 / 1) | 4,978.2 | 4,978.2 | 86.85% | 85.00% |
| 5,000 (22.7) | accuracy, no fine-tune | 91 (90 / 1) | 4,978.2 | 4,978.2 | 84.58% | 83.33% |
| 5,000 (22.7) | magnitude, no fine-tune | 91 (84 / 7) | 4,978.2 | 4,978.2 | 77.13% | 75.73% |

"chip" is accelerator-busy cycles / 16 from `nn_tb`; equal to the prediction in
every run. Range of the knob: all dense 7,880, all 2:4 4,436 cycles/image
(`--curve`); one more 2:4 tile saves about 32 cycles per image.

Whole-program cycles per image are about 174 higher (CPU argmax and
descriptor patching), e.g. 5,152 for the 5,000 budget.

## Reading

- **The prediction is exact,** so a budget is met by construction, before any
  simulation. The regression now checks it (chip = model and ≤ budget for the
  5,000 model): 46 checks.
- **With fine-tuning, the budget is almost free here:** test accuracy stays at
  86.7–86.9% from 28 to 91 2:4 tiles (single seed; the study's 5-seed spread at
  81 tiles is ± 0.3%).
- **Without fine-tuning, the tile choice matters:** at the same 5,000 budget the
  accuracy-aware order keeps 84.6% and the magnitude order 77.1%, the same effect
  as in the policy study (the magnitude order makes 7 of the 8 output-layer tiles
  2:4).
- **Honest limit on novelty:** every tile here is the same size and the same
  type, so the budget maps to a tile count and a per-tile rule would give
  nearly the same answer. The exact model matters when tile costs differ: mixed
  tile shapes, dependent jobs that the guard serialises, or a hardware change
  such as a wider MAC array, where a 2:4 tile may no longer be cheaper.

## Limits

- Fashion-MNIST network only; seed 0 only for the budget points.
- The budget covers accelerator-busy cycles, not the CPU's share.
- Greedy prefix of a fixed order; no search over which tiles fit best.

## Reproduce

```
python3 compiler/fashion/budget.py --curve
python3 compiler/fashion/budget.py --cycles 5000
sh scripts/run_fashion.sh compiler/models/fashion_budget_accuracy_5000.json 2
sh scripts/run_all.sh          # 46 checks
```
