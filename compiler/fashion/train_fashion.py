#!/usr/bin/env python3
"""Fashion-MNIST (14x14, 4-bit) on NeuroCore: which tiles should go 2:4?

  network : 196 -> 32 -> 10, ReLU, no biases. Inputs padded to 200 (25 K-tiles);
            108 weight tiles: layer 1 = 4 x 25, layer 2 = 2 x 4 (10 outputs padded to 16)
  data    : fetch_fashion.py output. 60k train -> 55k train + 5k validation
            (fixed split); 10k test. A fixed, class-balanced 960-image subset of
            the test set (96 per class) is what runs on the chip.
  policies: which tiles become 2:4, for a given number of 2:4 tiles:
            magnitude : tiles whose best 2:4 pattern keeps the most squared weight first
            accuracy  : greedy on the VALIDATION set -- repeatedly add the tile whose
                        2:4 mask raises validation loss the least (base weights,
                        no retraining while choosing)
            then: masks fixed, the same 10-epoch fine-tune for every point
            (including 0 tiles), int8 quantisation (one scale per layer).
  seeds   : 5 training seeds (initialisation + shuffling) for error bars.
  output  : models/fashion_<policy>_<n>.json and fashion_<policy>_noft_<n>.json
            (seed 0, fine-tuned / not fine-tuned, for the chip),
            models/fashion_chip_test.json (the 960 images), models/fashion_summary.json
Needs numpy.  Usage: python3 compiler/fashion/train_fashion.py [NSEEDS]
"""
import json, os, sys, time
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
import train as tr                       # train(), mask_24(), quant(): same code as the digits model

D_IN, D_PAD, D_H, D_OUT = 196, 200, 32, 10
KT1, NT1, KT2, NT2 = D_PAD // 8, D_H // 8, D_H // 8, 2
COUNTS = [0, 27, 54, 81, 108]           # 0, 25, 50, 75, 100 % of the 108 tiles
JOB = {0: 771, 1: 504}                   # measured cycles per write-back job (dense, 2:4; profile_tb), as used for
                                         # the 2026-11-28 policy study. Since the job queue and double-buffered
                                         # operands, a job behind another costs about its compute (581 / 326,
                                         # nncompile.batch_cycles); the 2:4 tile is still the cheaper one, so the
                                         # policy ranking is unchanged.
CLASSES = ["T-shirt/top", "Trouser", "Pullover", "Dress", "Coat",
           "Sandal", "Shirt", "Sneaker", "Bag", "Ankle boot"]

def load():
    d = np.load(os.path.join(HERE, "data", "fashion14.npz"))
    pad = lambda X: np.hstack([X.astype(np.float64), np.zeros((len(X), D_PAD - D_IN))])
    Xtr, ytr, Xte, yte = pad(d["Xtr"]), d["ytr"].astype(np.int64), pad(d["Xte"]), d["yte"].astype(np.int64)
    rng = np.random.default_rng(123)                         # fixed split, same for every seed
    p = rng.permutation(len(Xtr)); va, trn = p[:5000], p[5000:]
    chip = np.sort(np.concatenate([rng.permutation(np.where(yte == c)[0])[:96] for c in range(10)]))
    return Xtr[trn], ytr[trn], Xtr[va], ytr[va], Xte, yte, chip

TILES = [(1, n, k) for n in range(NT1) for k in range(KT1)] + [(2, n, k) for n in range(NT2) for k in range(KT2)]

def tile_of(W1, W2, t):                  # 8 x 8 W^T tile (neurons x inputs)
    L, n, k = t
    if L == 1: return W1[k*8:(k+1)*8, n*8:(n+1)*8].T
    W2p = np.zeros((D_H, 16)); W2p[:, :D_OUT] = W2
    return W2p[k*8:(k+1)*8, n*8:(n+1)*8].T

def masks(W1, W2, sparse):
    M1 = np.ones_like(W1); M2 = np.ones((D_H, 16))
    for t in sparse:
        L, n, k = t; mT = tr.mask_24(tile_of(W1, W2, t)).T
        (M1 if L == 1 else M2)[k*8:(k+1)*8, n*8:(n+1)*8] = mT
    return M1, M2[:, :D_OUT]

def kept(W1, W2, t):
    T = tile_of(W1, W2, t); e = (T ** 2).sum()
    return ((T * tr.mask_24(T)) ** 2).sum() / e if e > 0 else 1.0

def val_loss(W1, W2, X, y):
    z = tr.forward(W1, W2, X / 16.0)[1]; z = z - z.max(1, keepdims=True)
    return float(-(z[np.arange(len(y)), y] - np.log(np.exp(z).sum(1))).mean())

def greedy_order(W1, W2, Xva, yva):
    chosen, left = [], list(TILES)
    while left:
        best = None
        for t in left:
            M1, M2 = masks(W1, W2, chosen + [t])
            l = val_loss(W1 * M1, W2 * M2, Xva, yva)
            if best is None or l < best[0]: best = (l, t)
        chosen.append(best[1]); left.remove(best[1])
    return chosen

def int_acc(Q1, Q2, X, y):
    z = tr.int_forward(Q1, Q2, X.astype(np.int64))
    assert np.abs(z).max() < 2 ** 31, "32-bit overflow"
    return float((z.argmax(1) == y).mean())

def flags(sparse):
    f1 = [[int((1, n, k) in sparse) for k in range(KT1)] for n in range(NT1)]
    f2 = [[int((2, n, k) in sparse) for k in range(KT2)] for n in range(NT2)]
    return f1, f2

def point(base, sparse, data, seed):
    Xtr, ytr, Xva, yva, Xte, yte, chip = data
    M1, M2 = masks(base[0], base[1], sparse)
    P1, _ = tr.quant(base[0] * M1); P2, _ = tr.quant(base[1] * M2)
    acc_noft = int_acc(P1 * M1.astype(np.int64), P2 * M2.astype(np.int64), Xte, yte)
    W1, W2 = tr.train(base[0] * M1, base[1] * M2, Xtr, ytr, 10, 1e-3, M1, M2, seed=seed + 100)
    Q1, _ = tr.quant(W1); Q2, _ = tr.quant(W2)
    Q1 = Q1 * M1.astype(np.int64); Q2 = Q2 * M2.astype(np.int64)
    nsp1 = sum(1 for t in sparse if t[0] == 1); nsp2 = len(sparse) - nsp1
    cyc = (JOB[0] * (100 - nsp1) + JOB[1] * nsp1 + JOB[0] * (8 - nsp2) + JOB[1] * nsp2) / 8
    return {"acc_test": int_acc(Q1, Q2, Xte, yte), "acc_chip_subset": int_acc(Q1, Q2, Xte[chip], yte[chip]),
            "acc_val": int_acc(Q1, Q2, Xva, yva), "acc_no_finetune": acc_noft,
            "pred_cycles_per_image": cyc, "Q1": Q1, "Q2": Q2,
            "P1": P1 * M1.astype(np.int64), "P2": P2 * M2.astype(np.int64),
            "acc_noft_chip_subset": int_acc(P1 * M1.astype(np.int64), P2 * M2.astype(np.int64), Xte[chip], yte[chip])}

def main():
    nseeds = int(sys.argv[1]) if len(sys.argv) > 1 else 5
    data = load(); Xtr, ytr, Xva, yva, Xte, yte, chip = data
    os.makedirs(os.path.join(HERE, "..", "models"), exist_ok=True)
    mdir = os.path.join(HERE, "..", "models")
    json.dump({"X_test": Xte[chip].astype(int).tolist(), "y_test": yte[chip].astype(int).tolist(),
               "test_index": chip.tolist(), "classes": CLASSES},
              open(os.path.join(mdir, "fashion_chip_test.json"), "w"))
    res = {}
    for seed in range(nseeds):
        t0 = time.time()
        rng = np.random.default_rng(seed)
        W1 = rng.normal(0, np.sqrt(2 / D_IN), (D_PAD, D_H)); W1[D_IN:] = 0.0
        W2 = rng.normal(0, np.sqrt(2 / D_H), (D_H, D_OUT))
        base = tr.train(W1, W2, Xtr, ytr, 30, 2e-3, seed=seed)
        orders = {"magnitude": sorted(TILES, key=lambda t: -kept(base[0], base[1], t)),
                  "accuracy": greedy_order(base[0], base[1], Xva, yva)}
        for pol, order in orders.items():
            for n in COUNTS:
                sparse = order[:n]
                r = point(base, sparse, data, seed)
                res.setdefault((pol, n), []).append({k: v for k, v in r.items() if k not in ("Q1", "Q2", "P1", "P2")})
                if seed == 0:
                    f1, f2 = flags(sparse)
                    json.dump({"policy": pol, "n_sparse": n, "seed": 0, "acc_int8": r["acc_chip_subset"],
                               "acc_test_10k": r["acc_test"], "acc_no_finetune_10k": r["acc_no_finetune"],
                               "sparse_tiles": n, "total_tiles": 108,
                               "W1": r["Q1"].tolist(), "W2": r["Q2"].tolist(), "flags1": f1, "flags2": f2,
                               "order": [list(t) for t in order]},
                              open(os.path.join(mdir, f"fashion_{pol}_{n:03d}.json"), "w"))
                    # the same tiles, pruned and quantised WITHOUT fine-tuning (one-shot deployment)
                    json.dump({"policy": pol + "_noft", "n_sparse": n, "seed": 0, "acc_int8": r["acc_noft_chip_subset"],
                               "acc_test_10k": r["acc_no_finetune"], "sparse_tiles": n, "total_tiles": 108,
                               "W1": r["P1"].tolist(), "W2": r["P2"].tolist(), "flags1": f1, "flags2": f2},
                              open(os.path.join(mdir, f"fashion_{pol}_noft_{n:03d}.json"), "w"))
        print(f"seed {seed} done ({time.time() - t0:.0f} s)", flush=True)
    summary = []
    print(f"\n{'policy':<10} {'2:4 tiles':>9} {'PRED cyc/img':>12} {'test acc (10k), mean ± sd':>27} {'no fine-tune':>14}")
    for (pol, n), rs in sorted(res.items(), key=lambda kv: (kv[0][0] != "magnitude", kv[0][1])):
        a = np.array([r["acc_test"] for r in rs]) * 100; b = np.array([r["acc_no_finetune"] for r in rs]) * 100
        summary.append({"policy": pol, "n_sparse": n, "acc_mean": a.mean(), "acc_sd": a.std(ddof=1) if len(a) > 1 else 0.0,
                        "acc_all": a.tolist(), "noft_mean": b.mean(), "noft_sd": b.std(ddof=1) if len(b) > 1 else 0.0,
                        "pred_cycles_per_image": rs[0]["pred_cycles_per_image"]})
        s = summary[-1]
        print(f"{pol:<10} {n:>5}/108 {s['pred_cycles_per_image']:>12.0f} {s['acc_mean']:>17.2f} ± {s['acc_sd']:.2f}%"
              f" {s['noft_mean']:>10.2f} ± {s['noft_sd']:.2f}%")
    json.dump(summary, open(os.path.join(mdir, "fashion_summary.json"), "w"), indent=1)

if __name__ == "__main__":
    main()
