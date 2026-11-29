#!/usr/bin/env python3
"""Cycle-budget compiler for Fashion-MNIST on NeuroCore.

Given a time budget per image, pick which weight tiles become 2:4 so the
network meets the budget with as few 2:4 tiles as possible, in the order the
accuracy-aware policy ranks them (validation-guided, see train_fashion.py).
Then fine-tune with those masks, quantise, and write a model the chip runs.

The budget is in accelerator-busy cycles per image, the quantity the cycle
model (nncompile.batch_cycles: load / compute pipeline) predicts exactly; or
in microseconds at a clock (default 220 MHz, the pre-layout estimate). The
cycle count for each candidate comes from compiling that tile set (fcompile)
and running the model on its real descriptor list, not from a per-tile rule.

  python3 compiler/fashion/budget.py --cycles 9000
  python3 compiler/fashion/budget.py --us 40 [--mhz 220] [--policy magnitude] [--no-finetune]
  python3 compiler/fashion/budget.py --curve           # cycles for every 2:4 count, no training
  add --wide for the 8-lane build (-DWIDE_MAC; run it with DEFS=-DWIDE_MAC)

Writes models/fashion_budget_<policy>_<cycles>.json; then
  sh scripts/run_fashion.sh compiler/models/fashion_budget_<...>.json 2
measures the accelerator-busy cycles on the chip (they must be <= the budget).
The seed-0 base network and both tile orders are cached in
models/fashion_budget_cache.npz (first run trains them, a few minutes).
"""
import argparse, json, os, sys
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(HERE, ".."))
import train_fashion as tf                       # noqa: E402
import train as tr                               # noqa: E402
from fcompile import build                       # noqa: E402
from nncompile import batch_cycles               # noqa: E402

MDIR = os.path.join(HERE, "..", "models")
CACHE = os.path.join(MDIR, "fashion_budget_cache.npz")
NBATCH = 2                                       # cycles per image are the same for any batch count

def base_and_orders(data=None):
    if os.path.exists(CACHE):
        c = np.load(CACHE)
        return (c["W1"], c["W2"]), {p: [tuple(int(x) for x in t) for t in c[p]] for p in ("accuracy", "magnitude")}
    Xtr, ytr, Xva, yva = (data or tf.load())[:4]
    rng = np.random.default_rng(0)               # exactly train_fashion.py, seed 0
    W1 = rng.normal(0, np.sqrt(2 / tf.D_IN), (tf.D_PAD, tf.D_H)); W1[tf.D_IN:] = 0.0
    W2 = rng.normal(0, np.sqrt(2 / tf.D_H), (tf.D_H, tf.D_OUT))
    base = tr.train(W1, W2, Xtr, ytr, 30, 2e-3, seed=0)
    orders = {"magnitude": sorted(tf.TILES, key=lambda t: -tf.kept(base[0], base[1], t)),
              "accuracy": tf.greedy_order(base[0], base[1], Xva, yva)}
    np.savez(CACHE, W1=base[0], W2=base[1], **{p: np.array(o) for p, o in orders.items()})
    return base, orders

WIDE = None                                      # None: follow DEFS; --wide / --narrow override

def cycles_per_image(sparse, test):
    """Accelerator-busy cycles per image for this 2:4 tile set (compile + pipeline model)."""
    f1, f2 = tf.flags(sparse)
    dummy = {"W1": [[0] * tf.D_H for _ in range(tf.D_PAD)], "W2": [[0] * tf.D_OUT for _ in range(tf.D_H)],
             "flags1": f1, "flags2": f2}
    descs = build(dummy, test, NBATCH)[5]
    return NBATCH * batch_cycles(descs, WIDE) / (8 * NBATCH)

def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--cycles", type=float, help="budget: accelerator-busy cycles per image")
    g.add_argument("--us", type=float, help="budget: microseconds per image at --mhz")
    g.add_argument("--curve", action="store_true", help="print cycles per image for every 2:4 count and exit")
    ap.add_argument("--mhz", type=float, default=220.0)
    ap.add_argument("--policy", choices=("accuracy", "magnitude"), default="accuracy")
    ap.add_argument("--no-finetune", action="store_true")
    ap.add_argument("--wide", action="store_true", help="cost the 8-lane build (-DWIDE_MAC)")
    a = ap.parse_args()
    global WIDE
    WIDE = True if a.wide else None

    test = json.load(open(os.path.join(MDIR, "fashion_chip_test.json")))
    if a.curve:
        # the curve depends only on how many tiles of each layer are 2:4; use the accuracy order
        _, orders = base_and_orders()            # cached orders: no training data needed
        print(f"{'2:4 tiles':>9} {'cycles/image':>12} {'us @ %.0f MHz' % a.mhz:>14}")
        for n in range(0, 109, 9):
            c = cycles_per_image(orders["accuracy"][:n], test)
            print(f"{n:>5}/108 {c:>12.1f} {c / a.mhz:>14.2f}")
        return

    budget = a.cycles if a.cycles is not None else a.us * a.mhz
    data = tf.load()
    base, orders = base_and_orders(data)
    order = orders[a.policy]
    # cycles fall as tiles go 2:4; take the fewest 2:4 tiles that fit
    n = next((n for n in range(109) if cycles_per_image(order[:n], test) <= budget), None)
    if n is None:
        floor = cycles_per_image(order, test)
        sys.exit(f"budget {budget:.0f} cycles/image is below the all-2:4 floor ({floor:.1f}); not reachable")
    sparse = order[:n]
    pred = cycles_per_image(sparse, test)
    r = tf.point(base, sparse, data, 0)
    W1, W2 = (r["P1"], r["P2"]) if a.no_finetune else (r["Q1"], r["Q2"])
    acc_chip = r["acc_noft_chip_subset"] if a.no_finetune else r["acc_chip_subset"]
    acc_test = r["acc_no_finetune"] if a.no_finetune else r["acc_test"]
    f1, f2 = tf.flags(sparse)
    tag = f"{a.policy}{'_noft' if a.no_finetune else ''}{'_wide' if a.wide else ''}_{int(budget)}"
    out = os.path.join(MDIR, f"fashion_budget_{tag}.json")
    json.dump({"policy": f"budget_{a.policy}" + ("_noft" if a.no_finetune else ""), "n_sparse": n, "seed": 0,
               "budget_cycles_per_image": budget, "pred_cycles_per_image": pred,
               "acc_int8": acc_chip, "acc_test_10k": acc_test, "sparse_tiles": n, "total_tiles": 108,
               "W1": W1.tolist(), "W2": W2.tolist(), "flags1": f1, "flags2": f2,
               "order": [list(t) for t in order]}, open(out, "w"))
    print(f"budget            {budget:.0f} cycles/image ({budget / a.mhz:.2f} us at {a.mhz:.0f} MHz)")
    print(f"policy            {a.policy}{' (no fine-tune)' if a.no_finetune else ''}")
    print(f"2:4 tiles         {n}/108  (layer 1: {sum(t[0] == 1 for t in sparse)}/100, layer 2: {sum(t[0] == 2 for t in sparse)}/8)")
    print(f"PREDICTED         {pred:.1f} accelerator cycles/image ({pred / a.mhz:.2f} us)")
    print(f"accuracy (int8)   {acc_test * 100:.2f}% on the 10k test set, {acc_chip * 100:.2f}% on the 960 chip images")
    print(f"wrote             {os.path.relpath(out)}")

if __name__ == "__main__":
    main()
