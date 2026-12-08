#!/usr/bin/env python3
"""Compile a Fashion-MNIST model (models/fashion_*.json) for NeuroCore.  Python stdlib only.

Same scheme as ../nncompile.py (H^T = W^T X^T, WRITEBACK / ACCUMULATE / RELU per
K-tile, layer 1's output tiles are layer 2's input tiles), sized for 196 -> 32 -> 10:
  layer 1: 4 output tiles x 25 K-tiles = 100 jobs, layer 2: 2 x 4 = 8 jobs  -> 108 descriptors
The test images do not all fit in the 128 KB shared memory, so they are streamed:
  memory : [ images of one chunk | layer-1 tiles | layer-2 tiles | H | OUT ]
  chunk  : as many batches of 8 as fit (15 here); the host writes the chunk, sets
           the go word (dmem 0x1FC) to 1; the CPU runs every batch of the chunk,
           then clears the go word and waits for the next chunk.
CPU program per batch: patch the 100 layer-1 srcB fields (SW), run the 108 jobs in
a SETDESC/START loop, argmax each image's 10 scores, and pack the 8 classes of the
batch into one word (4 bits each, image i in bits 4i..4i+3; SLL + OR) at dmem 0x200+.

Emits into OUTDIR: nn_shm.mem (weights), nn_chunk_<c>.mem (images), nn_desc.mem,
instruction_memory.mem, nn_golden_pred.mem, nn_labels.mem, nn_golden_out_last.mem,
nn_layout.txt (plusargs for nn_tb), nn_info.txt.
Usage: fcompile.py MODEL.json OUTDIR [NBATCH]   (default 120 batches = 960 images)
"""
import json, os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
from nncompile import (batch_cycles, T, MEM_BASE, F_WB, F_ACC, F_RELU, F_SPARSE, PRED_ADDR, GO_ADDR, U32, s32,
                       ADDI, SLLI, LW, ADD, SW, LUI, B, BGE, BLT, BEQ, START, SETDESC, NOP, li,
                       tiles, compress, order_jobs, JOB_ORDER)

MEM_SIZE, TILE = 0x20000, 0x100
def SLL(rd, rs1, rs2): return (rs2 << 20) | (rs1 << 15) | (1 << 12) | (rd << 7) | 0x33
def OR(rd, rs1, rs2):  return (rs2 << 20) | (rs1 << 15) | (6 << 12) | (rd << 7) | 0x33

def layout(n1, k1, n2, k2):
    wbytes = (n1 * k1 + n2 * k2) * TILE
    top = MEM_SIZE - (wbytes + k2 * TILE + n2 * TILE)          # weights, H (k2 tiles), OUT (n2 tiles)
    top &= ~0xFF
    L = {"X": 0, "W1": top, "W2": top + n1 * k1 * TILE}
    L["H"] = L["W2"] + n2 * k2 * TILE; L["OUT"] = L["H"] + k2 * TILE
    L["batch_bytes"] = k1 * TILE; L["cap"] = top // L["batch_bytes"]
    return L

def build(model, test, nbatch):
    W1, W2 = model["W1"], model["W2"]
    k1, n1, k2, n2 = len(W1) // T, len(W1[0]) // T, len(W2) // T, 2
    L = layout(n1, k1, n2, k2)
    bpc = max(d for d in range(1, L["cap"] + 1) if nbatch % d == 0)       # batches per chunk
    nchunk = nbatch // bpc
    X = test["X_test"]
    wmem, chunks, descs = {}, [dict() for _ in range(nchunk)], []
    def put(mem, off, v):
        for b in range(4): mem[off + b] = (v >> (8 * b)) & 0xff
    for b in range(nbatch):                                             # images: chunk-relative offsets
        c, bl = divmod(b, bpc)
        for k in range(k1):
            for r in range(T):
                for col in range(T):
                    put(chunks[c], L["X"] + bl * L["batch_bytes"] + k * TILE + r * 32 + col * 4, X[b * 8 + col][k * T + r])
    def jobs(W, n_out_pad, flags, w_off, src_b, dst_off, relu):
        nk = len(W) // T
        for n, k, sp, A in tiles(W, n_out_pad, flags):
            slot = w_off + (n * nk + k) * TILE
            if sp:
                vals, meta = compress(A)
                for i, v in enumerate(vals): put(wmem, slot + 4 * i, v)
                for i, m in enumerate(meta): put(wmem, slot + 0x80 + 4 * i, m)
            else:
                for r in range(T):
                    for i in range(T): put(wmem, slot + r * 32 + i * 4, A[r][i])
            fl = (F_WB if k == 0 else F_ACC) | (F_RELU if (k == nk - 1 and relu) else 0) | (F_SPARSE if sp else 0)
            descs.append({"n": n, "k": k, "sparse": sp, "A": A, "layer": 1 if w_off == L["W1"] else 2,
                          "words": [MEM_BASE + slot, MEM_BASE + src_b(k), (MEM_BASE + slot + 0x80) if sp else 0,
                                    MEM_BASE + dst_off + n * TILE, (8 << 16) | 8, (8 << 16) | 32,
                                    (32 << 16) | 32, (4 << 8) | fl]})
    jobs(W1, n1 * T, model["flags1"], L["W1"], lambda k: L["X"] + k * TILE, L["H"], True)
    nl1 = len(descs)
    jobs(W2, 16, model["flags2"], L["W2"], lambda k: L["H"] + k * TILE, L["OUT"], False)
    descs = order_jobs(descs[:nl1]) + order_jobs(descs[nl1:])     # jobs sharing an activation tile together
    assert len(descs) <= 128
    return L, bpc, nchunk, wmem, chunks, descs, (k1, n1)

def golden(X, nbatch, descs, L, k1):
    preds = []; out = None
    for b in range(nbatch):
        buf = {}
        for d in descs:
            w = d["words"]; fl = w[7] & 0xff; dst = w[3] - MEM_BASE
            if d["layer"] == 1:
                Bm = [[X[b * 8 + c][d["k"] * T + r] for c in range(T)] for r in range(T)]
            else:
                Bm = [[s32(v) for v in row] for row in buf[w[1] - MEM_BASE]]
            P = [[sum(d["A"][r][i] * Bm[i][c] for i in range(T)) for c in range(T)] for r in range(T)]
            old = buf.get(dst, [[0] * T for _ in range(T)])
            new = [[((old[r][c] if fl & F_ACC else 0) + P[r][c]) & U32 for c in range(T)] for r in range(T)]
            if fl & F_RELU: new = [[0 if v >> 31 else v for v in row] for row in new]
            buf[dst] = new
        out = buf[L["OUT"]] + buf[L["OUT"] + TILE]
        for c in range(T):
            best, bi = s32(out[0][c]), 0
            for cl in range(1, 10):
                if not (best >= s32(out[cl][c])): best, bi = s32(out[cl][c]), cl
            preds.append(bi)
    return preds, out

def program(L, bpc, nchunk, ndesc, k1, n1):
    p = []
    p += li(9, MEM_BASE + L["OUT"])              # x9  = output tiles
    p += li(22, PRED_ADDR)                       # x22 = prediction pointer
    p += li(29, L["batch_bytes"])                # x29 = bytes per batch of images
    p += [ADDI(19, 0, 10), ADDI(23, 0, 8), ADDI(21, 0, bpc), ADDI(28, 0, ndesc), ADDI(30, 0, 0)] + li(3, nchunk)
    if JOB_ORDER != "k":
        for n in range(n1):                      # x24.. = descriptor table base of layer-1 output tile n
            p += li(24 + n, 0x2000 + n * k1 * 32)
    top_chunk = len(p)
    p += [LW(4, 0, GO_ADDR), B(BEQ, 4, 0, -4)]  # wait for the host to load this chunk
    p += li(5, MEM_BASE + L["X"]) + [ADDI(20, 0, 0)]
    top_b = len(p)
    p += [ADDI(8, 5, 0)]                         # x8 = this batch's K-tile 0
    if JOB_ORDER == "k":                         # descriptors k*n1 .. k*n1+n1-1 use K-tile k
        p += li(24, 0x2000)                      # x24 = descriptor of (k, n = 0)
        for k in range(k1):
            for n in range(n1):
                p += [SW(8, 24, n * 32 + 4)]
            p += [ADDI(8, 8, TILE), ADDI(24, 24, n1 * 32)]
    else:
        for k in range(k1):                      # patch srcB (word 1) of the n1 descriptors using K-tile k
            for n in range(n1):
                p += [SW(8, 24 + n, k * 32 + 4)]
            p += [ADDI(8, 8, TILE)]
    p += [ADDI(7, 0, 0)]
    top_j = len(p)
    p += [SETDESC(7), START, ADDI(7, 7, 1)]      # run all jobs (START waits while the previous one runs)
    p += [B(BLT, 7, 28, (top_j - len(p)) * 4)]
    p += [ADDI(10, 0, 0), ADDI(2, 0, 0)]        # i = 0, x2 = packed classes of this batch
    top_i = len(p)
    p += [SLLI(11, 10, 2), ADD(12, 9, 11), LW(13, 12, 0), ADDI(14, 0, 0), ADDI(15, 0, 1)]
    top_c = len(p)
    p += [SLLI(16, 15, 5), ADD(17, 12, 16), LW(18, 17, 0),
          B(BGE, 13, 18, 12), ADDI(13, 18, 0), ADDI(14, 15, 0), ADDI(15, 15, 1)]
    p += [B(BLT, 15, 19, (top_c - len(p)) * 4)]
    p += [SLL(1, 14, 11), OR(2, 2, 1), ADDI(10, 10, 1)]     # x2 |= class << 4i  (x11 = 4i)
    p += [B(BLT, 10, 23, (top_i - len(p)) * 4)]
    p += [SW(2, 22, 0), ADDI(22, 22, 4)]
    p += [ADD(5, 5, 29), ADDI(20, 20, 1)]
    p += [B(BLT, 20, 21, (top_b - len(p)) * 4)]
    p += [SW(0, 0, GO_ADDR), ADDI(30, 30, 1)]    # chunk done: clear the go word
    p += [B(BLT, 30, 3, (top_chunk - len(p)) * 4)]
    p += [ADDI(31, 0, 1)] + [NOP] * 8
    assert len(p) <= 1024
    return p

def dump_mem(path, mem):
    with open(path, "w") as f:
        last = None
        for a in sorted(mem):
            if a != last: f.write(f"@{a:x}\n")
            f.write(f"{mem[a]:02x}\n"); last = a + 1

def main():
    model_path, out = sys.argv[1], sys.argv[2]
    model = json.load(open(model_path))
    test = json.load(open(os.path.join(os.path.dirname(model_path), "fashion_chip_test.json")))
    nbatch = int(sys.argv[3]) if len(sys.argv) > 3 else len(test["X_test"]) // 8
    os.makedirs(out, exist_ok=True)
    L, bpc, nchunk, wmem, chunks, descs, (k1, n1) = build(model, test, nbatch)
    preds, out_last = golden(test["X_test"], nbatch, descs, L, k1)
    y = test["y_test"][:8 * nbatch]
    acc = sum(int(a == b) for a, b in zip(preds, y)) / len(y)
    if nbatch * 8 == len(test["y_test"]):
        assert abs(acc - model["acc_int8"]) < 1e-9, (acc, model["acc_int8"])
    dump_mem(os.path.join(out, "nn_shm.mem"), wmem)
    for c, m in enumerate(chunks): dump_mem(os.path.join(out, f"nn_chunk_{c}.mem"), m)
    open(os.path.join(out, "nn_desc.mem"), "w").write("".join(f"{w:08x}\n" for d in descs for w in d["words"]))
    open(os.path.join(out, "instruction_memory.mem"), "w").write(
        "".join(f"{w & U32:08x}\n" for w in program(L, bpc, nchunk, len(descs), k1, n1)))
    open(os.path.join(out, "nn_golden_pred.mem"), "w").write("".join(f"{v:08x}\n" for v in preds))
    open(os.path.join(out, "nn_labels.mem"), "w").write("".join(f"{v:08x}\n" for v in y))
    open(os.path.join(out, "nn_golden_out_last.mem"), "w").write("".join(f"{v:08x}\n" for row in out_last for v in row))
    open(os.path.join(out, "nn_layout.txt"), "w").write(
        f"+NIMG={8 * nbatch} +NDESC={len(descs)} +NCHUNK={nchunk} +OUT_OFF={L['OUT']} +PACKED\n")
    nsp = sum(d["sparse"] for d in descs)
    pred = nbatch * batch_cycles(descs)          # load / compute pipeline model (nncompile)
    info = (f"model {os.path.basename(model_path)}  policy {model['policy']}  2:4 tiles {nsp}/{len(descs)}\n"
            f"images {8 * nbatch} ({nbatch} batches, {nchunk} chunks of {bpc})\n"
            f"reference accuracy {acc * 100:.2f}% on these images (10k test set: {model['acc_test_10k'] * 100:.2f}%)\n"
            f"PREDICTED accelerator cycles {pred} ({pred / (8 * nbatch):.0f}/image)\n")
    open(os.path.join(out, "nn_info.txt"), "w").write(info)
    print(info, end="")

if __name__ == "__main__":
    main()
