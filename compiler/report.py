#!/usr/bin/env python3
"""What the network learned, and what the compiler decided: one self-contained HTML page.

  python3 compiler/report.py [results/nn_sweep.csv]   -> results/nn_report.html   (needs numpy)

Re-runs the (deterministic) training from train.py with a read-only logger, then
checks that the int8 weights it gets are identical to the committed models in
compiler/models/ -- the ones measured on the chip. If they differ it stops.
Predictions here come from the integer reference model, which the chip matches
bit-exactly (nn_tb: 360/360 at every tau). The accuracy-vs-cycles panel uses the
measured sweep CSV if one is given / present; otherwise it is left out.
"""
import csv, html, json, os, sys
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import train as tr

INK, MUTED, GRID = "#1f2328", "#656d76", "#d0d7de"
DENSE, SPARSE, BAD = "#2f6fbd", "#d9822b", "#c93c37"

# ---------------------------------------------------------------- SVG helpers
def svg(w, h, body): return f'<svg viewBox="0 0 {w} {h}" width="{w}" height="{h}" xmlns="http://www.w3.org/2000/svg" font-family="system-ui,sans-serif">{body}</svg>'
def text(x, y, s, size=11, fill=MUTED, anchor="start", weight="normal"):
    return f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" fill="{fill}" text-anchor="{anchor}" font-weight="{weight}">{html.escape(str(s))}</text>'
def rect(x, y, w, h, fill, stroke="none", title=None):
    t = f"<title>{html.escape(title)}</title>" if title else ""
    return f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" fill="{fill}" stroke="{stroke}">{t}</rect>'

def nice_ticks(lo, hi, n=5):
    span = (hi - lo) or 1; step = 10 ** np.floor(np.log10(span / n))
    for m in (1, 2, 2.5, 5, 10):
        if span / (step * m) <= n: step *= m; break
    a = np.floor(lo / step) * step
    return [round(a + i * step, 6) for i in range(int(np.ceil((hi - a) / step)) + 1)]

def line_chart(series, w=440, h=230, ylab="", ymin=None, ymax=None, xlab="epoch", vline=None):
    L, R, Tp, Bm = 46, 12, 30, 34
    xs = [x for s in series for x, _ in s["pts"]]; ys = [y for s in series for _, y in s["pts"]]
    x0, x1 = min(xs), max(xs)
    y0 = min(ys) if ymin is None else min(ymin, min(ys)); y1 = max(ys) if ymax is None else ymax
    yt = nice_ticks(y0, y1); y0, y1 = yt[0], yt[-1]
    X = lambda v: L + (v - x0) / (x1 - x0 or 1) * (w - L - R)
    Y = lambda v: h - Bm - (v - y0) / (y1 - y0 or 1) * (h - Tp - Bm)
    b = ""
    for v in yt:
        b += f'<line x1="{L}" x2="{w-R}" y1="{Y(v):.1f}" y2="{Y(v):.1f}" stroke="{GRID}" stroke-width="0.5"/>'
        b += text(L - 6, Y(v) + 4, f"{v:g}", 10, anchor="end")
    for v in nice_ticks(x0, x1):
        if x0 <= v <= x1: b += text(X(v), h - Bm + 14, f"{v:g}", 10, anchor="middle")
    if vline is not None:
        b += f'<line x1="{X(vline):.1f}" x2="{X(vline):.1f}" y1="{Tp}" y2="{h-Bm}" stroke="{MUTED}" stroke-dasharray="3 3"/>'
    for s in series:
        d = " ".join(f"{'M' if i == 0 else 'L'}{X(x):.1f},{Y(y):.1f}" for i, (x, y) in enumerate(s["pts"]))
        b += f'<path d="{d}" fill="none" stroke="{s["color"]}" stroke-width="1.8"/>'
    lx = L + 8
    for s in series:
        b += rect(lx, 6, 10, 3, s["color"]) + text(lx + 14, 11, s["name"], 10, INK); lx += 14 + 6.2 * len(s["name"]) + 14
    b += text((L + w - R) / 2, h - 4, xlab, 10, anchor="middle") + text(4, Tp - 12, ylab, 10)
    return svg(w, h, b)

def digit(img, px=4, fill=INK):
    b = ""
    for r in range(8):
        for c in range(8):
            v = img[r * 8 + c] / 16.0
            if v > 0: b += f'<rect x="{c*px}" y="{r*px}" width="{px}" height="{px}" fill="{fill}" fill-opacity="{v:.2f}"/>'
    return b

# ---------------------------------------------------------------- recreate training with logging
def recreate():
    data = tr.load(); Xtr, ytr, Xte, yte = data
    def metrics(W1, W2):
        z = tr.forward(W1, W2, Xtr / 16.0)[1]; z = z - z.max(1, keepdims=True)
        p = np.exp(z) / np.exp(z).sum(1, keepdims=True)
        loss = float(-np.log(p[np.arange(len(ytr)), ytr] + 1e-12).mean())
        return loss, float((tr.forward(W1, W2, Xte / 16.0)[1].argmax(1) == yte).mean())
    base_log = []
    rng = np.random.default_rng(tr.SEED)
    W1 = rng.normal(0, np.sqrt(2 / tr.D_IN), (tr.D_IN, tr.D_H)); W2 = rng.normal(0, np.sqrt(2 / tr.D_H), (tr.D_H, tr.D_OUT))
    base = tr.train(W1, W2, Xtr, ytr, 150, 2e-3, seed=0, log=lambda e, a, b: base_log.append((e + 1, *metrics(a, b))))
    runs = {}
    for f in sorted(os.listdir(os.path.join(HERE, "models"))):
        if not f.startswith("model_tau"): continue
        m = json.load(open(os.path.join(HERE, "models", f)))
        lg = []
        r = tr.run(m["tau"], base, data, log=lambda e, a, b: lg.append((e + 1, *metrics(a, b))))
        if r["W1"] != m["W1"] or r["W2"] != m["W2"]:
            sys.exit(f"{f}: recreated weights differ from the committed model -- report not written")
        runs[m["tau"]] = (m, lg)
    return data, base, base_log, runs

# ---------------------------------------------------------------- panels
def tile_kept(W, n_out_pad):
    Wp = np.zeros((W.shape[0], n_out_pad)); Wp[:, :W.shape[1]] = W
    K = np.zeros((n_out_pad // 8, W.shape[0] // 8))
    for n in range(K.shape[0]):
        for k in range(K.shape[1]):
            t = Wp[k*8:(k+1)*8, n*8:(n+1)*8].T; e = (t ** 2).sum()
            K[n, k] = ((t * tr.mask_24(t)) ** 2).sum() / e if e > 0 else 1.0
    return K

def tile_map(m, K1, K2, cell=26):
    b = ""; y0 = 18
    b += text(0, 11, "layer 1 (32 neurons x 64 pixels)", 10, INK)
    for n in range(4):
        for k in range(8):
            sp = m["flags1"][n][k]
            b += rect(k * cell, y0 + n * cell, cell - 2, cell - 2, SPARSE if sp else DENSE,
                      title=f"L1 tile n{n} k{k}: {'2:4' if sp else 'dense'}, kept {K1[n,k]*100:.1f}%")
            b += text(k * cell + (cell - 2) / 2, y0 + n * cell + cell / 2 + 2, f"{K1[n,k]*100:.0f}", 9, "#fff", "middle")
    x2 = 8 * cell + 22
    b += text(x2, 11, "layer 2 (10 x 32)", 10, INK)
    for n in range(2):
        for k in range(4):
            sp = m["flags2"][n][k]
            b += rect(x2 + k * cell, y0 + n * cell, cell - 2, cell - 2, SPARSE if sp else DENSE,
                      title=f"L2 tile n{n} k{k}: {'2:4' if sp else 'dense'}, kept {K2[n,k]*100:.1f}%")
            b += text(x2 + k * cell + (cell - 2) / 2, y0 + n * cell + cell / 2 + 2, f"{K2[n,k]*100:.0f}", 9, "#fff", "middle")
    return svg(x2 + 4 * cell, y0 + 4 * cell + 2, b)

def confusion(pred, y, cell=24):
    C = np.zeros((10, 10), int)
    for a, b_ in zip(y, pred): C[a, b_] += 1
    b = text(10 * cell / 2 + 22, 10, "predicted", 10, anchor="middle")
    for i in range(10):
        b += text(22 + i * cell + cell / 2, 26, i, 10, anchor="middle") + text(14, 40 + i * cell + cell / 2, i, 10, anchor="middle")
        for j in range(10):
            v = C[i, j]
            if i == j: fill = f"rgba(47,111,189,{0.15 + 0.85 * v / 36:.2f})"
            elif v: fill = f"rgba(201,60,55,{min(1, 0.35 + 0.2 * v):.2f})"
            else: fill = "#f6f8fa"
            b += rect(22 + j * cell, 30 + i * cell, cell - 1, cell - 1, fill, title=f"true {i}, predicted {j}: {v}")
            if v: b += text(22 + j * cell + cell / 2, 30 + i * cell + cell / 2 + 4, v, 10, "#fff" if (i == j or v > 1) else INK, "middle")
    b += text(2, 22, "true", 10)
    return svg(22 + 10 * cell + 4, 34 + 10 * cell, b), C

def mistakes(X, y, pred, px=5):
    idx = [i for i in range(len(y)) if pred[i] != y[i]]
    b = ""; per = 10; w = 8 * px + 14
    for n, i in enumerate(idx):
        x0 = (n % per) * (w + 6); y0 = (n // per) * (8 * px + 26)
        b += f'<g transform="translate({x0},{y0})">' + rect(0, 0, 8 * px, 8 * px, "#f6f8fa") + digit(X[i], px) + "</g>"
        b += text(x0, y0 + 8 * px + 12, f"{y[i]} → {pred[i]}", 10, BAD)
    rows = (len(idx) + per - 1) // per
    return svg(per * (w + 6), max(1, rows) * (8 * px + 26), b), len(idx)

def neurons(W1, px=5):
    b = ""
    for j in range(W1.shape[1]):
        s = np.abs(W1[:, j]).max() or 1                  # per-neuron scale, so every pattern is visible
        x0 = (j % 16) * (8 * px + 6); y0 = (j // 16) * (8 * px + 6)
        for r in range(8):
            for c in range(8):
                v = W1[r * 8 + c, j] / s
                fill = f"rgba(47,111,189,{abs(v):.2f})" if v > 0 else (f"rgba(201,60,55,{abs(v):.2f})" if v < 0 else "#ffffff")
                b += rect(x0 + c * px, y0 + r * px, px, px, fill)
        b += rect(x0 - 0.5, y0 - 0.5, 8 * px + 1, 8 * px + 1, "none", GRID)
    return svg(16 * (8 * px + 6), 2 * (8 * px + 6), b)

def sweep_chart(rows, w=440, h=230):
    pts = [(float(r["cycles_per_image"]), float(r["accuracy_pct"]), r) for r in rows]
    L, R, Tp, Bm = 46, 16, 30, 36
    x0, x1 = min(p[0] for p in pts) - 100, max(p[0] for p in pts) + 100; y0, y1 = 90, 100
    X = lambda v: L + (v - x0) / (x1 - x0) * (w - L - R); Y = lambda v: h - Bm - (v - y0) / (y1 - y0) * (h - Tp - Bm)
    b = ""
    for v in (90, 92.5, 95, 97.5, 100):
        b += f'<line x1="{L}" x2="{w-R}" y1="{Y(v):.1f}" y2="{Y(v):.1f}" stroke="{GRID}" stroke-width="0.5"/>' + text(L - 6, Y(v) + 4, v, 10, anchor="end")
    for v in nice_ticks(x0, x1):
        if x0 <= v <= x1: b += text(X(v), h - Bm + 14, f"{v:g}", 10, anchor="middle")
    for cx, cy, r in pts:
        frac = int(r["sparse_tiles"].split("/")[0]) / 40
        b += f'<circle cx="{X(cx):.1f}" cy="{Y(cy):.1f}" r="5" fill="{SPARSE if frac > 0.5 else DENSE}" fill-opacity="{0.35 + 0.65 * frac:.2f}"><title>tau {r["tau"]}: {r["sparse_tiles"]} tiles 2:4, {cy}%, {cx:.0f} cycles/image</title></circle>'
    b += text((L + w - R) / 2, h - 4, "cycles per image (measured, simulated chip)", 10, anchor="middle") + text(4, Tp - 14, "accuracy %", 10)
    return svg(w, h, b)

# ---------------------------------------------------------------- page
def main():
    csv_path = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "..", "results", "nn_sweep.csv")
    data, base, base_log, runs = recreate()
    Xtr, ytr, Xte, yte = data
    taus = sorted(runs, reverse=True)
    dense_m = runs[taus[0]][0]; sparse_m = runs[taus[-1]][0]
    K1 = tile_kept(base[0], 32); K2 = tile_kept(base[1], 16)
    def ipred(m): return tr.int_forward(np.array(m["W1"]), np.array(m["W2"]), Xte.astype(np.int64)).argmax(1)
    pd_, ps_ = ipred(dense_m), ipred(sparse_m)
    cm_d, _ = confusion(pd_, yte); cm_s, _ = confusion(ps_, yte)
    mis_svg, nmis = mistakes(Xte.astype(int), yte, ps_)

    curve1 = line_chart([{"name": "training loss", "color": INK, "pts": [(e, l) for e, l, _ in base_log if e > 0]}], ylab="loss")
    curve2 = line_chart([{"name": "test accuracy", "color": DENSE, "pts": [(e, a * 100) for e, _, a in base_log]}], ylab="%", ymin=80, ymax=100)
    ft = [{"name": f"tau {t:g} ({runs[t][0]['sparse_tiles']}/40 2:4)", "color": c, "pts": [(e, a * 100) for e, _, a in runs[t][1]]}
          for t, c in ((taus[0], DENSE), (taus[-1], SPARSE))]
    ft_chart = line_chart(ft, ylab="test accuracy %", ymin=80, ymax=100, xlab="fine-tune epoch")

    maps = ""
    for t in taus:
        m = runs[t][0]
        maps += (f'<div class="card"><div class="cap">tau {t:g} &nbsp;·&nbsp; {m["sparse_tiles"]}/40 tiles 2:4 &nbsp;·&nbsp; '
                 f'{m["acc_int8"]*100:.2f}% (no fine-tune: {m["acc_int8_pruned_no_finetune"]*100:.2f}%)</div>{tile_map(m, K1, K2)}</div>')

    rows = list(csv.DictReader(open(csv_path))) if os.path.exists(csv_path) else []
    sweep = ""
    if rows:
        tab = "".join(f"<tr><td>{r['tau']}</td><td>{r['sparse_tiles']}</td><td>{r['accuracy_pct']}%</td><td>{r['cycles_per_image']}</td><td>{r['bit_exact']}</td></tr>" for r in rows)
        sweep = (f'<h2>Accuracy vs cycles (measured on the simulated chip)</h2><div class="row"><div>{sweep_chart(rows)}</div>'
                 f'<table><tr><th>tau</th><th>2:4 tiles</th><th>accuracy</th><th>cycles/image</th><th>chip = reference</th></tr>{tab}</table></div>'
                 f'<p class="note">From <code>{html.escape(os.path.relpath(csv_path))}</code> (<code>scripts/run_nn_sweep.sh</code>).</p>')
    else:
        sweep = '<p class="note">No sweep CSV found; run <code>sh scripts/run_nn_sweep.sh</code> first to add the measured accuracy-vs-cycles panel.</p>'

    page = f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>NeuroCore digits: what the network learned</title>
<style>
body{{font-family:system-ui,sans-serif;color:{INK};max-width:1000px;margin:24px auto;padding:0 16px;line-height:1.45}}
h1{{font-size:22px;margin-bottom:2px}} h2{{font-size:16px;margin-top:30px;border-bottom:1px solid {GRID};padding-bottom:4px}}
.sub,.note{{color:{MUTED};font-size:13px}} .row{{display:flex;flex-wrap:wrap;gap:20px;align-items:flex-start}}
.card{{border:1px solid {GRID};border-radius:6px;padding:10px;margin:6px 0}} .cap{{font-size:12px;color:{MUTED};margin-bottom:6px}}
.grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(330px,1fr));gap:8px}}
table{{border-collapse:collapse;font-size:13px}} td,th{{border-bottom:1px solid {GRID};padding:3px 10px;text-align:right}}
.key span{{display:inline-block;width:12px;height:12px;vertical-align:middle;margin:0 4px 0 12px;border-radius:2px}}
code{{background:#f6f8fa;padding:1px 4px;border-radius:3px}}
</style></head><body>
<h1>NeuroCore digits: what the network learned</h1>
<div class="sub">64 → 32 → 10 MLP, 8×8 digits, {len(ytr)} training / {len(yte)} test images. Recreated from <code>compiler/train.py</code>;
weights verified identical to the committed models in <code>compiler/models/</code>. Predictions are from the integer reference,
which the chip matches bit-exactly (360/360 at every tau).</div>

<h2>1. Training</h2>
<div class="row"><div>{curve1}</div><div>{curve2}</div></div>
<p class="note">Base training, 150 epochs (float model). Final test accuracy {base_log[-1][2]*100:.2f}%.</p>

<h2>2. Fine-tuning after the compiler fixes the 2:4 masks</h2>
<div class="row"><div>{ft_chart}</div><div class="card" style="max-width:420px;font-size:13px">
Epoch 0 is the network right after the masks are applied, before any fine-tuning (float).
In int8, with every tile 2:4, it starts at
{sparse_m["acc_int8_pruned_no_finetune"]*100:.1f}% (int8) and recovers to {sparse_m["acc_int8"]*100:.1f}%;
the dense baseline gets the same 40 epochs ({dense_m["acc_int8"]*100:.1f}%).</div></div>

<h2>3. The compiler's decision per weight tile</h2>
<p class="note">Each square is one 8×8 tile (rows: output-neuron groups, columns: input groups). The number is the % of the tile's
squared weight kept by its best 2:4 pattern (computed on the base model). A tile goes 2:4 when that is ≥ tau.
<span class="key"><span style="background:{DENSE}"></span>dense<span style="background:{SPARSE}"></span>2:4</span></p>
<div class="grid">{maps}</div>

<h2>4. Which digits get confused</h2>
<div class="row"><div class="card"><div class="cap">all dense ({dense_m["acc_int8"]*100:.2f}%)</div>{cm_d}</div>
<div class="card"><div class="cap">all 2:4 ({sparse_m["acc_int8"]*100:.2f}%)</div>{cm_s}</div></div>
<p class="note">Rows: true digit, columns: predicted. Blue diagonal = correct (36 per class); red = mistakes.</p>

<h2>5. The {nmis} test images the all-2:4 network gets wrong</h2>
{mis_svg}
<p class="note">true → predicted. These are 8×8, 17-level images, so several are ambiguous even to a person.</p>

<h2>6. First-layer weights: what each of the 32 hidden neurons looks for</h2>
<div class="card"><div class="cap">all dense</div>{neurons(np.array(dense_m["W1"], dtype=float))}</div>
<div class="card"><div class="cap">all 2:4 (white = pruned weight; every group of 4 pixels in a row keeps 2)</div>{neurons(np.array(sparse_m["W1"], dtype=float))}</div>
<p class="note">Each square is one neuron's 64 weights drawn as the 8×8 image it responds to, scaled per neuron.
Blue = positive (ink there raises the neuron's output), red = negative. With only 32 neurons and
8×8 inputs, most patterns are not clean strokes: each neuron mixes several regions, and the classes
are separated by combinations of them in layer 2.</p>

{sweep}
</body></html>"""
    out = os.path.join(HERE, "..", "results"); os.makedirs(out, exist_ok=True)
    path = os.path.join(out, "nn_report.html"); open(path, "w").write(page)
    print(f"wrote {os.path.relpath(path)} ({len(page)//1024} KB); recreated weights match all {len(runs)} committed models")

if __name__ == "__main__":
    main()
