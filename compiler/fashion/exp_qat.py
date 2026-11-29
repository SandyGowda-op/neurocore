#!/usr/bin/env python3
"""Experiment: quantisation-aware fine-tuning (int8 weights in the forward pass,
straight-through gradient) vs the default (float fine-tune, then int8), on the
Fashion-MNIST network, 5 seeds x {0, 54, 108} 2:4 tiles (magnitude order).
Prints one line per paired run, then a summary (about 15 minutes).
Usage: python3 compiler/fashion/exp_qat.py   (needs numpy and the Fashion data)
"""
import sys, numpy as np
import os
H = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, H); sys.path.insert(0, os.path.join(H, ".."))
import train as tr, train_fashion as tf
from budget import base_and_orders
data = tf.load(); Xtr,ytr,Xva,yva,Xte,yte,chip = data

def fq(W):                                   # fake-quantise exactly as tr.quant does (per-layer scale)
    s = np.abs(W).max() / 127.0
    return np.clip(np.round(W / s), -127, 127) * s

def train_qat(W1, W2, X, y, epochs, lr, M1, M2, seed):
    """Fine-tune with the int8 weights in the forward pass (straight-through gradient)."""
    rng = np.random.default_rng(seed)
    p = [W1.copy(), W2.copy()]; m = [np.zeros_like(W1), np.zeros_like(W2)]; v = [np.zeros_like(W1), np.zeros_like(W2)]
    Xs = X / 16.0; t = 0
    for ep in range(epochs):
        for b in np.array_split(rng.permutation(len(X)), max(1, len(X) // 64)):
            xb, yb = Xs[b], y[b]
            q1, q2 = fq(p[0]), fq(p[1])
            h = np.maximum(xb @ q1, 0.0); z = h @ q2
            z -= z.max(1, keepdims=True); e = np.exp(z); pr = e / e.sum(1, keepdims=True)
            pr[np.arange(len(b)), yb] -= 1.0; pr /= len(b)
            g2 = h.T @ pr; gh = pr @ q2.T; gh[h <= 0] = 0.0; g1 = xb.T @ gh
            t += 1
            for i, g in enumerate((g1, g2)):
                m[i] = 0.9 * m[i] + 0.1 * g; v[i] = 0.999 * v[i] + 0.001 * g * g
                p[i] -= lr * (m[i] / (1 - 0.9 ** t)) / (np.sqrt(v[i] / (1 - 0.999 ** t)) + 1e-8)
            p[0] *= M1; p[1] *= M2
    return p[0], p[1]

def ints(W1, W2, M1, M2):
    Q1,_ = tr.quant(W1); Q2,_ = tr.quant(W2)
    return Q1*M1.astype(np.int64), Q2*M2.astype(np.int64)

rows = []
print(f"{'seed':>4} {'2:4':>4} {'PTQ':>7} {'QAT':>7} {'diff':>6}")
for seed in range(5):
    rng = np.random.default_rng(seed)
    W1 = rng.normal(0, np.sqrt(2/tf.D_IN), (tf.D_PAD, tf.D_H)); W1[tf.D_IN:] = 0
    W2 = rng.normal(0, np.sqrt(2/tf.D_H), (tf.D_H, tf.D_OUT))
    base = tr.train(W1, W2, Xtr, ytr, 30, 2e-3, seed=seed) if seed else base_and_orders(data)[0]
    order = sorted(tf.TILES, key=lambda t: -tf.kept(base[0], base[1], t))     # magnitude order (cheap, same for both arms)
    for n in (0, 54, 108):
        M1, M2 = tf.masks(base[0], base[1], order[:n])
        a = tr.train(base[0]*M1, base[1]*M2, Xtr, ytr, 10, 1e-3, M1, M2, seed=seed+100)
        b = train_qat(base[0]*M1, base[1]*M2, Xtr, ytr, 10, 1e-3, M1, M2, seed=seed+100)
        pa = tf.int_acc(*ints(*a, M1, M2), Xte, yte); pb = tf.int_acc(*ints(*b, M1, M2), Xte, yte)
        rows.append((seed, n, pa, pb))
        print(f"{seed:>4} {n:>4} {pa*100:>6.2f}% {pb*100:>6.2f}% {(pb-pa)*100:>+6.2f}", flush=True)
d = np.array([r[3]-r[2] for r in rows])*100
print(f"\nQAT - PTQ, int8 test accuracy over {len(d)} paired runs: mean {d.mean():+.2f}, sd {d.std(ddof=1):.2f}, "
      f"min {d.min():+.2f}, max {d.max():+.2f}; QAT better in {(d>0).sum()}/{len(d)}")
for n in (0,54,108):
    dn = np.array([r[3]-r[2] for r in rows if r[1]==n])*100
    print(f"  {n:>3} tiles 2:4: mean {dn.mean():+.2f} (sd {dn.std(ddof=1):.2f})")

