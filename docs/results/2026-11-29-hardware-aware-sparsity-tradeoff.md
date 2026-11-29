# 2026-11-29: what 2:4 tiles buy on each hardware build

**Status:** analysis of MEASURED data: accuracies are the 5-seed policy study
(`fashion_summary.json`, author's machine, commit `05879b3`); cycles from the
pipeline model, which matched the chip exactly in both builds (1-lane: all runs
since 2026-11-28; 8-lane: `a4681f7`); clocks from `BUFFER=1` synthesis on the
author's machine (≈220 / ≈178 MHz pre-layout). Script run in the development
environment.
**Part of:** hardware-aware training experiments (experiment 2 of 2;
experiment 1: [quantisation-aware training](2026-11-29-quantisation-aware-training.md)).

## Question

A cost-aware tile choice (minimise validation loss + λ × predicted time) should
pick different networks for different hardware. Does it here, and how much does
the hardware change the value of each 2:4 tile?

## Finding 1: the cost of a tile set depends only on how many tiles are 2:4

Cycles per image for the accuracy-aware, magnitude and 5 random tile sets of the
same size differ by at most 1.1 (1-lane) and 4.8 (8-lane) cycles per image
(`exp_cost.py`). Every job is one 8×8 tile, every tile of a kind costs the same,
and in these networks no tile choice triggers the read-after-write guard. So
loss + λ × time reduces to: rank tiles by validation loss (the accuracy-aware
order) and pick how far down the ranking to go. A cost model cannot improve
*which* tiles; it decides *how many*.

## Finding 2: the same tiles are worth 6× less time on the 8-lane build

Accuracy-aware order; accuracies 5 seeds, mean ± sd, 10k test set:

| 2:4 tiles | 1 lane µs/img | time | 8 lanes µs/img | time | fine-tuned | one-shot (no fine-tune) | magnitude one-shot |
|---|---|---|---|---|---|---|---|
| 0 | 35.82 | — | 9.58 | — | 86.78 ± 0.41 | 86.52 ± 0.41 | 86.52 ± 0.41 |
| 27 | 31.91 | −10.9% | 9.41 | −1.8% | 86.74 ± 0.32 | 86.75 ± 0.12 | 79.57 ± 3.19 |
| 54 | 27.99 | −21.8% | 9.24 | −3.6% | 86.76 ± 0.45 | 86.26 ± 0.18 | 74.08 ± 3.44 |
| 81 | 24.08 | −32.8% | 9.07 | −5.3% | 86.87 ± 0.27 | 85.13 ± 0.27 | 72.05 ± 5.15 |
| 108 | 20.17 | −43.7% | 8.87 | −7.4% | 86.36 ± 0.38 | 66.44 ± 5.07 | 66.44 ± 5.07 |

One-shot deployment, 0 → 81 tiles: 1.39 points of accuracy buy 32.8% of the
time on the 1-lane build (0.042 points per 1%) and 5.3% on the 8-lane build
(0.259 points per 1%), a 6.2× worse exchange rate.

## Reading

- **The decision depends on the hardware only when accuracy has a price.**
  With fine-tuning, accuracy is flat to within noise up to 81 tiles (and −0.42
  points at 108), so the answer is "sparsify" on both builds. It just buys
  33–44% on one and 5–7% on the other. Without fine-tuning (one-shot), a λ that
  values 1% of time between 0.042 and 0.259 points says "sparsify 81 tiles" for
  1 lane and "stay dense" for 8 lanes.
- **The tile ranking matters more than the hardware for accuracy:** one-shot at
  81 tiles, accuracy-aware 85.13% vs magnitude 72.05%, on either build.
- **For this hardware, "hardware-aware training" reduces to:** an accuracy-aware
  tile ranking (from validation loss), an exact cost model to price each
  prefix of it on the target build, and fine-tuning. Simulating the arithmetic
  during training adds nothing (experiment 1).

## Limits

- Uniform tile costs: one tile size, two kinds, no dependent jobs in the
  ranking's prefixes. With mixed tile shapes, or with the activation-reuse
  ordering predicted for the 8-lane build, tile costs would differ and the cost
  model would also change which tiles.
- Times use pre-layout clocks; one network.
- Cycles come from the model, not new chip runs (the model has matched every
  chip run in both builds).

## Reproduce

```
python3 compiler/fashion/exp_cost.py
```
