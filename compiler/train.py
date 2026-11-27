#!/usr/bin/env python3
"""Train the digit classifier and decide, per 8x8 weight tile, dense or 2:4 sparse.

  network : 64 pixels -> 32 hidden (ReLU) -> 10 classes, no biases
            (the accelerator has no bias add; dst could be preloaded, not used here)
  data    : 8x8 handwritten digits (UCI "Optical Recognition of Handwritten Digits",
            CC BY 4.0, the copy shipped with scikit-learn), pixels 0..16,
            fixed stratified split, 36 per class -> 360 test images
  tiles   : the accelerator computes H^T = W^T X^T with W^T as the (compressible)
            left operand, so a tile is 8 output neurons x 8 inputs and 2:4 groups
            run along the inputs. Layer 1: 4 x 8 tiles, layer 2: 2 x 4 (10 outputs
            padded to 16).
  policy  : a tile goes 2:4 if keeping the 2 largest |w| of every 4 retains at
            least TAU of the tile's squared magnitude. TAU = 1.01 -> all dense,
            TAU = 0 -> all sparse. After the masks are fixed the network is
            fine-tuned with them held, then weights are quantised to int8
            (one scale per layer). Pixels stay integers 0..16; activations stay
            32-bit integers (no requantisation), so the whole forward pass is
            exact integer arithmetic.
  output  : models/model_tau<TAU>.json (int8 weights, per-tile flags, accuracies)
            and models/test_set.json (the 360 test images and labels).

Needs numpy.  Usage: python3 compiler/train.py [TAU ...]   (default: a sweep)
"""
import json, os, sys
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
D_IN, D_H, D_OUT, D_OUT_PAD, T = 64, 32, 10, 16, 8
SEED = 7

def load():
    d = np.load(os.path.join(HERE, "digits.npz"))
    X, y = d["X"].astype(np.float64), d["y"].astype(np.int64)
    rng = np.random.default_rng(SEED)
    tr, te = [], []
    for c in range(10):                                  # stratified, ~20% test
        idx = rng.permutation(np.where(y == c)[0]); n = 36             # 36 per class = 360 = 45 batches of 8
        te += list(idx[:n]); tr += list(idx[n:])
    te = np.array(sorted(te)); tr = rng.permutation(np.array(tr))
    return X[tr], y[tr], X[te], y[te]

def forward(W1, W2, X):
    h = np.maximum(X @ W1, 0.0)
    return h, h @ W2

def train(W1, W2, X, y, epochs, lr, M1=None, M2=None, seed=0, log=None):
    """log(epoch, W1, W2): optional per-epoch hook (read-only; does not affect training)."""
    rng = np.random.default_rng(seed)
    p = [W1, W2]; m = [np.zeros_like(W1), np.zeros_like(W2)]; v = [np.zeros_like(W1), np.zeros_like(W2)]
    Xs = X / 16.0                                       # train on scaled pixels; scale is folded out later
    t = 0
    if log is not None: log(-1, p[0], p[1])            # state before the first epoch
    for ep in range(epochs):
        for b in np.array_split(rng.permutation(len(X)), max(1, len(X) // 64)):
            xb, yb = Xs[b], y[b]
            h = np.maximum(xb @ p[0], 0.0); z = h @ p[1]
            z -= z.max(1, keepdims=True); e = np.exp(z); pr = e / e.sum(1, keepdims=True)
            pr[np.arange(len(b)), yb] -= 1.0; pr /= len(b)
            g2 = h.T @ pr; gh = pr @ p[1].T; gh[h <= 0] = 0.0; g1 = xb.T @ gh
            t += 1
            for i, g in enumerate((g1, g2)):
                m[i] = 0.9 * m[i] + 0.1 * g; v[i] = 0.999 * v[i] + 0.001 * g * g
                p[i] -= lr * (m[i] / (1 - 0.9 ** t)) / (np.sqrt(v[i] / (1 - 0.999 ** t)) + 1e-8)
            if M1 is not None: p[0] *= M1; p[1] *= M2
        if log is not None: log(ep, p[0], p[1])
    return p[0], p[1]

def mask_24(tileT):                                     # tileT: 8 neurons x 8 inputs (W^T tile)
    m = np.zeros_like(tileT)
    for r in range(T):
        for g in range(2):
            grp = np.abs(tileT[r, 4 * g:4 * g + 4]); keep = np.argsort(-grp, kind="stable")[:2]
            m[r, 4 * g + keep] = 1.0
    return m

def partition(W, tau, n_out_pad):
    """W: in x out (float). Returns mask (in x out_pad), flags[ntile][ktile] (1 = 2:4)."""
    n_in = W.shape[0]; Wp = np.zeros((n_in, n_out_pad)); Wp[:, :W.shape[1]] = W
    M = np.ones_like(Wp); flags = []
    for n in range(n_out_pad // T):
        row = []
        for k in range(n_in // T):
            tT = Wp[k * T:(k + 1) * T, n * T:(n + 1) * T].T
            mk = mask_24(tT); e = (tT ** 2).sum()
            kept = ((tT * mk) ** 2).sum() / e if e > 0 else 1.0
            sp = int(kept >= tau)
            if sp: M[k * T:(k + 1) * T, n * T:(n + 1) * T] = mk.T
            row.append(sp)
        flags.append(row)
    return M[:, :W.shape[1]], flags

def quant(W):
    s = np.abs(W).max() / 127.0
    return np.clip(np.round(W / s), -127, 127).astype(np.int64), s

def int_forward(Q1, Q2, X):                             # exact integers, as the hardware does it
    h = np.maximum(X.astype(np.int64) @ Q1, 0)
    return h @ Q2

def run(tau, base, data, log=None):
    Xtr, ytr, Xte, yte = data
    W1, W2 = base
    M1, f1 = partition(W1, tau, D_H)
    M2, f2 = partition(W2, tau, D_OUT_PAD)
    W1, W2 = W1 * M1, W2 * M2
    P1, _ = quant(W1); P2, _ = quant(W2)                # pruned, not fine-tuned (for comparison)
    acc_prune = float((int_forward(P1 * M1.astype(np.int64), P2 * M2.astype(np.int64), Xte).argmax(1) == yte).mean())
    # every point gets the same fine-tune (masks held; all-ones mask for the dense baseline)
    if True:
        W1, W2 = train(W1.copy(), W2.copy(), Xtr, ytr, 40, 1e-3, M1, M2, seed=1, log=log)
    acc_f = float((forward(W1, W2, Xte / 16.0)[1].argmax(1) == yte).mean())
    Q1, s1 = quant(W1); Q2, s2 = quant(W2)
    Q1 = Q1 * M1.astype(np.int64); Q2 = Q2 * M2.astype(np.int64)
    logits = int_forward(Q1, Q2, Xte)
    assert np.abs(logits).max() < 2 ** 31, "32-bit overflow"
    acc_q = float((logits.argmax(1) == yte).mean())
    n_sp = sum(map(sum, f1)) + sum(map(sum, f2)); n_t = len(f1) * len(f1[0]) + len(f2) * len(f2[0])
    return {
        "tau": tau, "acc_float": acc_f, "acc_int8_pruned_no_finetune": acc_prune, "acc_int8": acc_q,
        "sparse_tiles": n_sp, "total_tiles": n_t,
        "W1": Q1.tolist(), "W2": Q2.tolist(), "flags1": f1, "flags2": f2,
        "max_abs_logit": int(np.abs(logits).max()),
    }

if __name__ == "__main__":
    taus = [float(a) for a in sys.argv[1:]] or [1.01, 0.95, 0.92, 0.90, 0.88, 0.85, 0.80, 0.0]
    data = load()
    rng = np.random.default_rng(SEED)
    W1 = rng.normal(0, np.sqrt(2 / D_IN), (D_IN, D_H)); W2 = rng.normal(0, np.sqrt(2 / D_H), (D_H, D_OUT))
    base = train(W1, W2, data[0], data[1], 150, 2e-3, seed=0)
    os.makedirs(os.path.join(HERE, "models"), exist_ok=True)
    json.dump({"X_test": data[2].astype(int).tolist(), "y_test": data[3].astype(int).tolist()},
              open(os.path.join(HERE, "models", "test_set.json"), "w"))
    print(f"{'tau':>6} {'2:4 tiles':>10} {'pruned, no fine-tune':>21} {'float acc':>10} {'int8 acc':>9}")
    for tau in taus:
        r = run(tau, base, data)
        name = os.path.join(HERE, "models", f"model_tau{tau:.2f}.json")
        json.dump(r, open(name, "w"))
        print(f"{tau:6.2f} {r['sparse_tiles']:>4}/{r['total_tiles']:<5} {r['acc_int8_pruned_no_finetune']*100:20.2f}% "
              f"{r['acc_float']*100:9.2f}% {r['acc_int8']*100:8.2f}%")
