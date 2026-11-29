# 2026-11-29: does training with the chip's integer arithmetic help? (no)

**Status:** VERIFIED-HERE: run in the development environment (numpy, Python
3.13). Not yet re-run on the author's machine. Python only: the chip is
bit-exact with the integer reference model (every NN run since 2026-11-27), so
integer test accuracy here equals chip accuracy.
**Part of:** hardware-aware training experiments (experiment 1 of 2).

## Question

The default flow fine-tunes in floating point and then rounds the weights to
int8 (one scale per layer). Would fine-tuning with the int8 weights in the
forward pass (quantisation-aware training, QAT) give a more accurate network on
the chip?

## Ceiling first

The chip's arithmetic leaves little room for QAT to help: inputs are already
4-bit integers, layer 1 accumulates in int32, ReLU, layer 2 accumulates in
int32, argmax. There is no rescaling between layers, so the only quantisation
error is rounding the weights to int8. Float vs int8 test accuracy (10k test
set), same weights, 3 seeds × {0, 54, 108} 2:4 tiles: gap −0.36, −0.37, +0.22,
−0.69, −0.06, −0.07, −0.16, −0.10, −0.06 points; mean −0.18.

## Method

`compiler/fashion/exp_qat.py`. For each seed (0–4): train the base network
(30 epochs, as `train_fashion.py`), choose 0, 54 or 108 tiles 2:4 (magnitude
order, same in both arms), then fine-tune 10 epochs two ways from the same start
with the same data order:

- **PTQ (default):** float fine-tune, then int8.
- **QAT:** forward pass uses the int8-rounded weights (per-layer scale, exactly
  `train.quant`); gradients pass straight through to the float weights.

Both end with the same int8 quantisation; accuracy is the chip-exact integer
model on the 10k test set.

## Results

| seed | 2:4 tiles | PTQ | QAT | QAT − PTQ |
|---|---|---|---|---|
| 0 | 0 | 86.72% | 87.10% | +0.38 |
| 0 | 54 | 86.87% | 86.95% | +0.08 |
| 0 | 108 | 86.98% | 86.77% | −0.21 |
| 1 | 0 | 86.13% | 86.66% | +0.53 |
| 1 | 54 | 86.75% | 86.77% | +0.02 |
| 1 | 108 | 86.24% | 86.40% | +0.16 |
| 2 | 0 | 87.12% | 86.92% | −0.20 |
| 2 | 54 | 86.54% | 86.55% | +0.01 |
| 2 | 108 | 86.44% | 86.39% | −0.05 |
| 3 | 0 | 86.81% | 86.78% | −0.03 |
| 3 | 54 | 86.09% | 86.00% | −0.09 |
| 3 | 108 | 85.99% | 85.61% | −0.38 |
| 4 | 0 | 87.13% | 87.15% | +0.02 |
| 4 | 54 | 86.48% | 86.65% | +0.17 |
| 4 | 108 | 86.16% | 86.01% | −0.15 |

QAT − PTQ over 15 paired runs: **mean +0.02 points, sd 0.23**, range −0.38 to
+0.53, QAT better in 8 of 15. By sparsity: 0 tiles +0.14 (sd 0.30), 54 tiles
+0.04 (0.10), 108 tiles −0.13 (0.20).

## Reading

No measurable gain. The int8 rounding costs about 0.2 points on average, and
QAT's effect is the same size as the seed-to-seed noise. For this chip,
hardware-aware training does not need to simulate the arithmetic; where the
hardware matters is which tiles go 2:4 and what that costs, which is
experiment 2.

## Limits

- One network (Fashion-MNIST MLP, int8 weights, 4-bit inputs). With lower-
  precision weights or rescaled activations the ceiling, and QAT's value, would
  be larger; this hardware has neither.
- Straight-through QAT only; 10 fine-tuning epochs.

## Reproduce

```
python3 compiler/fashion/exp_qat.py
```
