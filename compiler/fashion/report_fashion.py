#!/usr/bin/env python3
"""Fashion-MNIST on NeuroCore: one self-contained HTML page.

  python3 compiler/fashion/report_fashion.py   -> results/fashion_report.html   (needs numpy)

Reads: compiler/models/fashion_summary.json (5-seed results, train_fashion.py),
       compiler/models/fashion_*_081.json (tile choices), fashion_chip_test.json,
       results/fashion_chip.csv and results/chip_pred_<model>_120.txt
       (scripts/run_fashion_sweep.sh: what the simulated chip actually answered).
The gallery and the confusion matrix are drawn from the chip's own predictions.
"""
import csv, html, json, os, sys
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
from report import svg, text, rect, nice_ticks, INK, MUTED, GRID, DENSE, SPARSE, BAD

ROOT = os.path.join(HERE, "..", ".."); MD = os.path.join(HERE, "..", "models"); RES = os.path.join(ROOT, "results")
CLASSES = ["T-shirt/top", "Trouser", "Pullover", "Dress", "Coat", "Sandal", "Shirt", "Sneaker", "Bag", "Ankle boot"]
GOOD = "#1a7f37"
COLORS = {("magnitude", True): "#2f6fbd", ("accuracy", True): "#1a7f37",
          ("magnitude", False): "#c93c37", ("accuracy", False): "#d9822b"}

def err_chart(summary, chip, w=700, h=300):
    L, R, Tp, Bm = 50, 220, 30, 40
    xs = [s["pred_cycles_per_image"] for s in summary]
    x0, x1 = min(xs) - 300, max(xs) + 300; y0, y1 = 60, 90
    X = lambda v: L + (v - x0) / (x1 - x0) * (w - L - R); Y = lambda v: h - Bm - (v - y0) / (y1 - y0) * (h - Tp - Bm)
    b = ""
    for v in nice_ticks(y0, y1):
        b += f'<line x1="{L}" x2="{w-R}" y1="{Y(v):.1f}" y2="{Y(v):.1f}" stroke="{GRID}" stroke-width="0.5"/>' + text(L - 6, Y(v) + 4, f"{v:g}", 10, anchor="end")
    for v in nice_ticks(x0, x1):
        if x0 <= v <= x1: b += text(X(v), h - Bm + 14, f"{v:g}", 10, anchor="middle")
    ly = Tp
    for (pol, ft), col in COLORS.items():
        key = "acc" if ft else "noft"
        pts = sorted([(s["pred_cycles_per_image"], s[f"{key}_mean"], s[f"{key}_sd"], s["n_sparse"]) for s in summary if s["policy"] == pol],
                     key=lambda p: p[0])
        d = " ".join(f"{'M' if i == 0 else 'L'}{X(x):.1f},{Y(m):.1f}" for i, (x, m, sd, n) in enumerate(pts))
        b += f'<path d="{d}" fill="none" stroke="{col}" stroke-width="1.8"' + ('' if ft else ' stroke-dasharray="5 3"') + '/>'
        for x, m, sd, n in pts:
            b += f'<line x1="{X(x):.1f}" x2="{X(x):.1f}" y1="{Y(m - sd):.1f}" y2="{Y(m + sd):.1f}" stroke="{col}" stroke-width="1.2"/>'
            b += f'<circle cx="{X(x):.1f}" cy="{Y(m):.1f}" r="3" fill="{col}"><title>{pol}, {"fine-tuned" if ft else "no fine-tune"}, {n}/108 tiles 2:4: {m:.2f} ± {sd:.2f}% (5 seeds)</title></circle>'
        b += f'<line x1="{w-R+12}" x2="{w-R+34}" y1="{ly}" y2="{ly}" stroke="{col}" stroke-width="2"' + ('' if ft else ' stroke-dasharray="5 3"') + '/>'
        b += text(w - R + 40, ly + 4, f"{pol}, {'fine-tuned' if ft else 'no fine-tune'}", 10, INK); ly += 18
    for r in chip:
        cx, cy = float(r["cycles_per_image"]), float(r["accuracy_pct"])
        b += f'<rect x="{X(cx)-4:.1f}" y="{Y(cy)-4:.1f}" width="8" height="8" fill="none" stroke="{INK}" stroke-width="1.4"><title>chip: {r["model"]}, {cy}% on 960 images, {cx:.0f} cycles/image (measured)</title></rect>'
    b += f'<rect x="{w-R+18}" y="{ly-4}" width="8" height="8" fill="none" stroke="{INK}" stroke-width="1.4"/>' + text(w - R + 40, ly + 4, "measured on chip (960 images)", 10, INK)
    b += text((L + w - R) / 2, h - 6, "cycles per image (lines: predicted from per-job cost; squares: measured)", 10, anchor="middle")
    b += text(4, Tp - 14, "test accuracy %", 10)
    return svg(w, h, b)

def tiles(m, cell=15):
    b = text(0, 10, "layer 1: 4 x 25 tiles (32 neurons x 200 inputs)", 10, INK)
    for n in range(4):
        for k in range(25):
            sp = m["flags1"][n][k]
            b += rect(k * cell, 16 + n * cell, cell - 2, cell - 2, SPARSE if sp else DENSE, title=f"L1 n{n} k{k}: {'2:4' if sp else 'dense'}")
    x2 = 25 * cell + 18
    b += text(x2, 10, "layer 2", 10, INK)
    for n in range(2):
        for k in range(4):
            sp = m["flags2"][n][k]
            b += rect(x2 + k * cell, 16 + n * cell, cell - 2, cell - 2, SPARSE if sp else DENSE, title=f"L2 n{n} k{k}: {'2:4' if sp else 'dense'}")
    return svg(x2 + 4 * cell, 16 + 4 * cell, b)

def img14(x, px=3):
    b = ""
    for r in range(14):
        for c in range(14):
            v = x[r * 14 + c] / 15.0
            if v > 0: b += f'<rect x="{c*px}" y="{r*px}" width="{px}" height="{px}" fill="{INK}" fill-opacity="{v:.2f}"/>'
    return b

def gallery(X, y, pred, per=4, px=3):
    b = ""; cw = 14 * px + 64; ch = 14 * px + 26
    picks = [[i for i in range(len(y)) if y[i] == c][:per] for c in range(10)]
    for c in range(10):
        b += text(0, 14 + c * ch + 7 * px, CLASSES[c], 11, INK)
        for j, i in enumerate(picks[c]):
            x0 = 90 + j * cw; y0 = 4 + c * ch
            b += f'<g transform="translate({x0},{y0})">' + rect(0, 0, 14 * px, 14 * px, "#f6f8fa") + img14(X[i], px) + "</g>"
            ok = pred[i] == y[i]
            b += text(x0 + 14 * px + 4, y0 + 12, "✓" if ok else "✗", 12, GOOD if ok else BAD, weight="bold")
            if not ok: b += text(x0 + 14 * px + 4, y0 + 26, CLASSES[pred[i]], 9, BAD)
    return svg(90 + per * cw, 10 * ch + 6, b)

def confusion(pred, y, cell=30):
    C = np.zeros((10, 10), int)
    for a, p in zip(y, pred): C[a, p] += 1
    n = C.sum(1).max()
    b = text(110 + 5 * cell, 10, "chip's answer", 10, anchor="middle")
    for j in range(10): b += text(110 + j * cell + cell / 2, 24, j, 10, anchor="middle")
    for i in range(10):
        b += text(104, 34 + i * cell + cell / 2 + 4, f"{CLASSES[i]} ({i})", 10, anchor="end")
        for j in range(10):
            v = C[i, j]
            fill = f"rgba(47,111,189,{0.15 + 0.85 * v / n:.2f})" if i == j else (f"rgba(201,60,55,{min(1, 0.12 + 0.05 * v):.2f})" if v else "#f6f8fa")
            b += rect(110 + j * cell, 30 + i * cell, cell - 1, cell - 1, fill, title=f"{CLASSES[i]} answered as {CLASSES[j]}: {v}")
            if v: b += text(110 + j * cell + cell / 2, 30 + i * cell + cell / 2 + 4, v, 10, "#fff" if (i == j or v > 8) else INK, "middle")
    return svg(110 + 10 * cell + 4, 34 + 10 * cell, b), C

def main():
    summary = json.load(open(os.path.join(MD, "fashion_summary.json")))
    test = json.load(open(os.path.join(MD, "fashion_chip_test.json")))
    X, y = test["X_test"], test["y_test"]
    chip = list(csv.DictReader(open(os.path.join(RES, "fashion_chip.csv")))) if os.path.exists(os.path.join(RES, "fashion_chip.csv")) else []
    show = "fashion_accuracy_081"
    pf = os.path.join(RES, f"chip_pred_{show}_120.txt")
    chip_pred = [int(l) for l in open(pf)] if os.path.exists(pf) else None

    rows = "".join(f"<tr><td>{s['policy']}</td><td>{s['n_sparse']}/108</td><td>{s['pred_cycles_per_image']:.0f}</td>"
                   f"<td>{s['acc_mean']:.2f} ± {s['acc_sd']:.2f}%</td><td>{s['noft_mean']:.2f} ± {s['noft_sd']:.2f}%</td></tr>"
                   for s in sorted(summary, key=lambda s: (s['policy'] != 'magnitude', s['n_sparse'])))
    crow = "".join(f"<tr><td>{r['model'].replace('fashion_', '')}</td><td>{r['sparse_tiles']}</td><td>{r['accuracy_pct']}%</td>"
                   f"<td>{r['cycles_per_image']}</td><td>{r['bit_exact']}</td></tr>" for r in chip)
    m_mag, m_acc = (json.load(open(os.path.join(MD, f"fashion_{p}_081.json"))) for p in ("magnitude", "accuracy"))
    gal = conf = ""
    if chip_pred:
        g = gallery(X, y, chip_pred); cs, C = confusion(chip_pred, y)
        acc = 100 * sum(int(a == b) for a, b in zip(chip_pred, y)) / len(y)
        cyc = next((r["cycles_per_image"] for r in chip if r["model"] == show), "?")
        gal = (f'<h2>4. What the chip answered</h2><p class="note">The model with 81 of 108 tiles 2:4 (accuracy-aware, fine-tuned), '
               f'running on the simulated NeuroCore: {acc:.1f}% of 960 test images, {cyc} cycles per image. The first 4 test images of each '
               f'class, with the chip\'s answer: <b style="color:{GOOD}">✓</b> right, <b style="color:{BAD}">✗</b> wrong (and what it said). '
               f'Read from the chip\'s prediction memory at the end of the simulation, not from Python.</p>{g}')
        worst = sorted(((C[i, j], i, j) for i in range(10) for j in range(10) if i != j), reverse=True)[:3]
        conf = (f'<h2>5. Where the chip gets confused</h2><div class="row"><div>{cs}</div><div class="card" style="max-width:300px;font-size:13px">'
                f'Most common mix-ups: ' + "; ".join(f"{CLASSES[i]} → {CLASSES[j]} ({v})" for v, i, j in worst) +
                '. Shirt, T-shirt, pullover and coat look alike at 14×14 with 16 grey levels; trousers, bags and footwear are easy.</div></div>')
    page = f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>NeuroCore: Fashion-MNIST, dense vs 2:4 per tile</title>
<style>
body{{font-family:system-ui,sans-serif;color:{INK};max-width:1020px;margin:24px auto;padding:0 16px;line-height:1.45}}
h1{{font-size:22px;margin-bottom:2px}} h2{{font-size:16px;margin-top:30px;border-bottom:1px solid {GRID};padding-bottom:4px}}
.sub,.note{{color:{MUTED};font-size:13px}} .row{{display:flex;flex-wrap:wrap;gap:20px;align-items:flex-start}}
.card{{border:1px solid {GRID};border-radius:6px;padding:10px;margin:6px 0}} .cap{{font-size:12px;color:{MUTED};margin-bottom:6px}}
table{{border-collapse:collapse;font-size:13px}} td,th{{border-bottom:1px solid {GRID};padding:3px 10px;text-align:right}}
.key span{{display:inline-block;width:12px;height:12px;vertical-align:middle;margin:0 4px 0 12px;border-radius:2px}}
</style></head><body>
<h1>Fashion-MNIST on NeuroCore: which tiles should go 2:4?</h1>
<div class="sub">196 → 32 → 10 MLP (int8 weights, 14×14 images with 16 grey levels), 108 weight tiles. Two ways to choose the 2:4 tiles:
<b>magnitude</b> (keep the most weight) and <b>accuracy-aware</b> (greedy on a held-out validation set). 5 training seeds; test accuracy on all 10,000 test images.</div>

<h2>1. Accuracy vs cycles</h2>
{err_chart(summary, chip)}
<p class="note">Solid lines: after the same 10-epoch fine-tune. Dashed: pruned and quantised with no fine-tuning (one-shot deployment).
Error bars: ±1 standard deviation over 5 seeds.
Squares are the seed-0 models measured on the chip on the 960-image subset, which scores about 2 points lower than the
full 10,000 for every model alike (sampling); compare squares with each other, lines with each other.</p>
<table><tr><th>policy</th><th>2:4 tiles</th><th>PRED cycles/image</th><th>fine-tuned</th><th>no fine-tune</th></tr>{rows}</table>

<h2>2. Measured on the chip</h2>
<p class="note">Seed-0 models, 960 test images (96 per class) streamed through the chip in 8 chunks; every prediction compared with the bit-exact reference.</p>
<table><tr><th>model</th><th>2:4 tiles</th><th>accuracy (960)</th><th>cycles/image</th><th>chip = reference</th></tr>{crow}</table>

<h2>3. Which tiles each policy picks (81 of 108 as 2:4)</h2>
<p class="note"><span class="key"><span style="background:{DENSE}"></span>dense<span style="background:{SPARSE}"></span>2:4</span></p>
<div class="card"><div class="cap">magnitude: no fine-tune {m_mag["acc_no_finetune_10k"]*100:.1f}% (seed 0)</div>{tiles(m_mag)}</div>
<div class="card"><div class="cap">accuracy-aware: no fine-tune {m_acc["acc_no_finetune_10k"]*100:.1f}% (seed 0)</div>{tiles(m_acc)}</div>
<p class="note">At the same number of 2:4 tiles, the accuracy-aware choice keeps the output layer (layer 2) dense and
sparsifies layer 1 instead; magnitude sparsifies most of layer 2. The output layer is where 2:4 hurts.</p>
{gal}
{conf}
<p class="note">Fashion-MNIST: Zalando Research, MIT License. Downscaled here to 14×14, 16 grey levels.</p>
</body></html>"""
    os.makedirs(RES, exist_ok=True)
    out = os.path.join(RES, "fashion_report.html"); open(out, "w").write(page)
    print(f"wrote {os.path.relpath(out)}" + ("" if chip_pred else "  (no chip predictions yet: run scripts/run_fashion_sweep.sh)"))

if __name__ == "__main__":
    main()
