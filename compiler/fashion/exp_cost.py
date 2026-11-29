#!/usr/bin/env python3
"""Experiment: how much time does each 2:4 tile buy on each hardware build?

Joins the 5-seed policy study (models/fashion_summary.json: test accuracy,
fine-tuned and not, for 0/27/54/81/108 tiles 2:4, magnitude and accuracy-aware
order) with the exact cycle model for the 1-lane and the 8-lane build (verified
against the chip in both), and the pre-layout clocks (BUFFER=1 synthesis:
~220 MHz 1-lane, ~178 MHz 8-lane).
Also checks that the cost of a tile set depends only on how many tiles are 2:4.
Usage: python3 compiler/fashion/exp_cost.py   (needs numpy; no training data)
"""
import json, os, random, sys
H = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, H); sys.path.insert(0, os.path.join(H, ".."))
import budget as bd

MHZ = {False: 220.0, True: 178.0}
test = json.load(open(os.path.join(bd.MDIR, "fashion_chip_test.json")))
_, orders = bd.base_and_orders()
summ = {(r["policy"], r["n_sparse"]): r for r in json.load(open(os.path.join(bd.MDIR, "fashion_summary.json")))}

print("cost depends only on the count of 2:4 tiles (cycles/image: accuracy / magnitude / 5 random sets):")
for wide in (False, True):
    bd.WIDE = wide
    for n in (27, 54, 81):
        c = [bd.cycles_per_image(orders[p][:n], test) for p in ("accuracy", "magnitude")]
        c += [bd.cycles_per_image(random.Random(s).sample(bd.tf.TILES, n), test) for s in range(5)]
        print(f"  {'8-lane' if wide else '1-lane'} {n:>3}: {min(c):.1f} .. {max(c):.1f}")

print(f"\n{'build':<7} {'2:4':>4} {'cyc/img':>8} {'us/img':>7} {'time':>7} | accuracy-aware: {'fine-tuned':>11} {'one-shot':>9} | magnitude one-shot")
rows = []
for wide in (False, True):
    bd.WIDE = wide
    t0 = None
    for n in (0, 27, 54, 81, 108):
        cyc = bd.cycles_per_image(orders["accuracy"][:n], test); us = cyc / MHZ[wide]
        t0 = us if t0 is None else t0
        a, m = summ[("accuracy", n)], summ[("magnitude", n)]
        rows.append((wide, n, us, a["acc_mean"], a["noft_mean"], m["noft_mean"]))
        print(f"{'8-lane' if wide else '1-lane':<7} {n:>4} {cyc:>8.1f} {us:>7.2f} {(us / t0 - 1) * 100:>+6.1f}% |"
              f" {a['acc_mean']:>9.2f} ± {a['acc_sd']:.2f} {a['noft_mean']:>6.2f} ± {a['noft_sd']:.2f} |"
              f" {m['noft_mean']:>6.2f} ± {m['noft_sd']:.2f}")

print("\nexchange rate, 0 -> 81 tiles 2:4, accuracy-aware one-shot (accuracy points lost per 1% of time saved):")
for wide in (False, True):
    r0 = next(r for r in rows if r[0] == wide and r[1] == 0); r81 = next(r for r in rows if r[0] == wide and r[1] == 81)
    saved = (1 - r81[2] / r0[2]) * 100; lost = r0[4] - r81[4]
    print(f"  {'8-lane' if wide else '1-lane'}: {saved:.1f}% time saved for {lost:.2f} points -> {lost / saved:.3f} points per 1%")
