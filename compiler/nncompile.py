#!/usr/bin/env python3
"""Compile a trained model (models/model_tau*.json) for NeuroCore.  Python stdlib only.

Emits, into OUTDIR:
  nn_shm.mem      shared-memory image (byte addresses, $readmemh with @offsets):
                  test images as X^T tiles, weight tiles (dense, or compressed 2:4
                  values + metadata), buffers for hidden and output activations
  nn_desc.mem     40 descriptors x 8 words (32 for layer 1, 8 for layer 2)
  instruction_memory.mem
                  RISC-V program: per batch of 8 images, patch the layer-1 srcB
                  fields with SW, SETDESC + START the 40 jobs, then argmax each
                  image's 10 outputs (LW / SLLI / BGE / BLT) and SW the class
  nn_golden_pred.mem, nn_labels.mem, nn_golden_out_last.mem, nn_info.txt
                  bit-exact integer reference (same 32-bit wrap / ReLU / argmax
                  tie rule as the hardware) for the testbench to compare against

Layer schedule per batch, for each output tile (8 neurons):
  K-tile 0 : FLAG_WRITEBACK          dst  = W^T X^T tile
  K-tile i : FLAG_ACCUMULATE         dst += ...
  last     : FLAG_ACCUMULATE (+ FLAG_RELU_ENABLE in layer 1)
Layer 1's dst tiles are exactly layer 2's B tiles: no data is moved by the CPU.

Usage: nncompile.py MODEL.json OUTDIR [NBATCH]   (default: all 45 batches = 360 images)
"""
import json, os, sys

T = 8
MEM_BASE = 0x1000_0000
X_OFF, W1_OFF, W2_OFF, H_OFF, OUT_OFF = 0x00000, 0x17000, 0x19000, 0x19800, 0x19C00
BATCH_BYTES = 0x800              # 8 K-tiles x 256 B
F_SPARSE, F_ACC, F_RELU, F_WB = 0x01, 0x10, 0x20, 0x40
PRED_ADDR = 0x200                # CPU private data memory, one word per image
META = {(0, 1): 0, (0, 2): 1, (0, 3): 2, (1, 2): 3, (1, 3): 4, (2, 3): 5}
U32 = 0xffffffff
def s32(v): v &= U32; return v - (1 << 32) if v >> 31 else v

# ---------------------------------------------------------------- RISC-V encoders
def I(op, rd, rs1, imm, f3): return ((imm & 0xfff) << 20) | (rs1 << 15) | (f3 << 12) | (rd << 7) | op
def ADDI(rd, rs1, imm): return I(0x13, rd, rs1, imm, 0)
def SLLI(rd, rs1, sh): return I(0x13, rd, rs1, sh, 1)
def LW(rd, rs1, imm): return I(0x03, rd, rs1, imm, 2)
def ADD(rd, rs1, rs2): return (rs2 << 20) | (rs1 << 15) | (rd << 7) | 0x33
def SW(rs2, rs1, imm): return (((imm >> 5) & 0x7f) << 25) | (rs2 << 20) | (rs1 << 15) | (2 << 12) | ((imm & 0x1f) << 7) | 0x23
def LUI(rd, imm20): return ((imm20 & 0xfffff) << 12) | (rd << 7) | 0x37
def B(f3, rs1, rs2, off):
    o = off & 0x1fff
    return (((o >> 12) & 1) << 31) | (((o >> 5) & 0x3f) << 25) | (rs2 << 20) | (rs1 << 15) | (f3 << 12) | \
           (((o >> 1) & 0xf) << 8) | (((o >> 11) & 1) << 7) | 0x63
BGE, BLT = 5, 4
def CUST(f3, rd, rs1): return 0x0B | (rd << 7) | (f3 << 12) | (rs1 << 15)
START = CUST(0, 0, 0)
def SETDESC(rs1): return CUST(3, 0, rs1)
NOP = 0x13
def li(rd, v):
    v &= U32; lo = v & 0xfff; lo = lo - 0x1000 if lo & 0x800 else lo; hi = ((v - lo) >> 12) & 0xfffff
    return ([LUI(rd, hi)] if hi else []) + [ADDI(rd, rd if hi else 0, lo)]

# ---------------------------------------------------------------- model -> tiles
def tiles(W, n_out_pad, flags):
    """W: in x out ints. Yields (n, k, sparse, A rows 8x8 = W^T tile)."""
    n_in = len(W)
    for n in range(n_out_pad // T):
        for k in range(n_in // T):
            A = [[(W[k * T + i][n * T + r] if n * T + r < len(W[0]) else 0) for i in range(T)] for r in range(T)]
            yield n, k, flags[n][k], A

def compress(A):
    vals, meta = [], []
    for r in range(T):
        for g in range(2):
            grp = A[r][4 * g:4 * g + 4]
            nz = [j for j in range(4) if grp[j] != 0]
            assert len(nz) <= 2, "tile marked 2:4 is not 2:4"
            for j in range(4):                       # pad to exactly two kept positions
                if len(nz) == 2: break
                if j not in nz: nz.append(j)
            i0, i1 = sorted(nz)
            vals += [grp[i0], grp[i1]]; meta.append(META[(i0, i1)])
    return vals, meta

def compile_model(model, test, nbatch):
    X, y = test["X_test"], test["y_test"]
    assert len(X) >= 8 * nbatch
    mem = {}                                         # byte offset -> byte
    def put_word(off, v):
        for b in range(4): mem[off + b] = (v >> (8 * b)) & 0xff
    # test images as X^T tiles: batch b, K-tile k: rows = pixels 8k..8k+7, cols = images
    for b in range(nbatch):
        for k in range(T):
            for r in range(T):
                for c in range(T):
                    put_word(X_OFF + b * BATCH_BYTES + k * 0x100 + r * 32 + c * 4, X[b * 8 + c][k * T + r])
    descs = []
    def tile_jobs(W, n_out_pad, flags, w_off, src_b, dst_off, relu):
        nk = len(W) // T
        for n, k, sp, A in tiles(W, n_out_pad, flags):
            slot = w_off + (n * nk + k) * 0x100
            if sp:
                vals, meta = compress(A)
                for i, v in enumerate(vals): put_word(slot + 4 * i, v)
                for i, m in enumerate(meta): put_word(slot + 0x80 + 4 * i, m)
            else:
                for r in range(T):
                    for i in range(T): put_word(slot + r * 32 + i * 4, A[r][i])
            fl = F_WB if k == 0 else F_ACC
            if k == nk - 1 and relu: fl |= F_RELU
            if sp: fl |= F_SPARSE
            descs.append({"n": n, "k": k, "sparse": sp, "A": A,
                          "words": [MEM_BASE + slot, MEM_BASE + src_b(k), (MEM_BASE + slot + 0x80) if sp else 0,
                                    MEM_BASE + dst_off + n * 0x100, (8 << 16) | 8, (8 << 16) | 32,
                                    (32 << 16) | 32, (4 << 8) | fl]})
    tile_jobs(model["W1"], 32, model["flags1"], W1_OFF, lambda k: X_OFF + k * 0x100, H_OFF, True)    # srcB patched per batch
    n1 = len(descs)
    tile_jobs(model["W2"], 16, model["flags2"], W2_OFF, lambda k: H_OFF + k * 0x100, OUT_OFF, False)
    assert len(descs) == 40
    return mem, order_jobs(descs[:n1]) + order_jobs(descs[n1:])

# ---------------------------------------------------------------- job order
# Within a layer, the jobs that share an activation tile (same K-tile k, so the
# same srcB) run back to back: K-tile outer, output tile inner. The hardware then
# loads each activation tile once per subsystem and reuses it (scheduler_engine).
# Each output tile still sees its K-tiles in order (WRITEBACK first, ReLU last).
# JOB_ORDER=n restores the old order (output tile outer).
JOB_ORDER = os.environ.get("JOB_ORDER", "k")
def order_jobs(layer):
    return sorted(layer, key=(lambda d: (d["k"], d["n"])) if JOB_ORDER == "k" else (lambda d: (d["n"], d["k"])))

# ---------------------------------------------------------------- bit-exact reference
def golden(model, test, nbatch, descs):
    X = test["X_test"]; preds = []; out_last = None
    for b in range(nbatch):
        buf = {}                                     # dst offset -> 8x8 words (u32)
        def bmat(off):
            if off >= H_OFF: return buf[off]
            k = (off - X_OFF) // 0x100
            return [[X[b * 8 + c][k * T + r] for c in range(T)] for r in range(T)]
        for d in descs:
            w = d["words"]; fl = w[7] & 0xff; dst = w[3] - MEM_BASE
            srcb = (X_OFF + d["k"] * 0x100) if dst < OUT_OFF else (w[1] - MEM_BASE)
            Bm = [[s32(v) for v in row] for row in bmat(srcb)]
            P = [[sum(d["A"][r][i] * Bm[i][c] for i in range(T)) for c in range(T)] for r in range(T)]
            old = buf.get(dst, [[0] * T for _ in range(T)])
            new = [[((old[r][c] if fl & F_ACC else 0) + P[r][c]) & U32 for c in range(T)] for r in range(T)]
            if fl & F_RELU: new = [[0 if v >> 31 else v for v in row] for row in new]
            buf[dst] = new
        out = buf[OUT_OFF] + buf[OUT_OFF + 0x100]    # 16 rows (classes) x 8 images
        for c in range(T):
            best, bi = s32(out[0][c]), 0
            for cl in range(1, 10):
                if not (best >= s32(out[cl][c])): best, bi = s32(out[cl][c]), cl
            preds.append(bi)
        out_last = out
    return preds, out_last

# ---------------------------------------------------------------- CPU program
GO_ADDR = 0x1FC                  # mailbox: the host writes 1 here once the descriptors are loaded
BEQ = 0
def program(nbatch, descs):
    p = [LW(4, 0, GO_ADDR), B(BEQ, 4, 0, -4)]  # wait for the host
    p += li(5, MEM_BASE + X_OFF)                 # x5  = this batch's X^T base
    p += li(6, 0x2000)                           # x6  = descriptor table
    p += li(9, MEM_BASE + OUT_OFF)               # x9  = output tiles
    p += [ADDI(20, 0, 0)] + li(21, nbatch)       # x20 = batch, x21 = number of batches
    p += li(22, PRED_ADDR)                       # x22 = prediction pointer
    p += [ADDI(19, 0, 10), ADDI(23, 0, 8)]       # x19 = 10 classes, x23 = 8 images
    top_b = len(p)
    idx = {(d["n"], d["k"]): i for i, d in enumerate(descs[:32])}    # layer-1 descriptor index
    for k in range(T):                           # patch layer-1 srcB (word 1) of the 4 descriptors using K-tile k
        p += [ADDI(8, 5, k * 0x100)]
        for n in range(4):
            p += [SW(8, 6, idx[(n, k)] * 32 + 4)]
    for d in range(40):                          # run the 40 jobs (START waits while the previous one runs)
        p += [ADDI(7, 0, d), SETDESC(7), START]
    p += [ADDI(10, 0, 0)]                        # i = 0 (image)
    top_i = len(p)
    p += [SLLI(11, 10, 2), ADD(12, 9, 11),       # x12 = &out[class 0][image i]
          LW(13, 12, 0), ADDI(14, 0, 0), ADDI(15, 0, 1)]   # best value, best class, class = 1
    top_c = len(p)
    p += [SLLI(16, 15, 5), ADD(17, 12, 16), LW(18, 17, 0),  # x18 = out[class][i] (32 B per class row)
          B(BGE, 13, 18, 12), ADDI(13, 18, 0), ADDI(14, 15, 0),
          ADDI(15, 15, 1)]
    p += [B(BLT, 15, 19, (top_c - len(p)) * 4)]
    p += [SW(14, 22, 0), ADDI(22, 22, 4), ADDI(10, 10, 1)]
    p += [B(BLT, 10, 23, (top_i - len(p)) * 4)]
    p += [ADDI(5, 5, 1024), ADDI(5, 5, 1024), ADDI(20, 20, 1)]   # next batch: +0x800
    p += [B(BLT, 20, 21, (top_b - len(p)) * 4)]
    p += [ADDI(31, 0, 1)] + [NOP] * 8
    assert len(p) <= 1024
    return p

# ---------------------------------------------------------------- predicted cycles (from measured per-job costs)
JOB_CYCLES = {(0, 0): 766, (1, 0): 502}          # (sparse, -) -> cycles of a write-back job run on its own (profile_tb
                                                 # total; earlier 890 / 674, then 771 / 570, then 771 / 504 as the DMA,
                                                 # the 2:4 start-up and the job sequencing were changed)
# Pipeline timing (measured: nn_tb trace, overlap_tb pairs). Each job is loaded
# (descriptor fetch, dispatch, DMA into a free operand buffer) while the previous
# job computes; its compute starts one cycle after both its load and the
# previous compute are done; its write-back runs in the background.
#   first load starts START_LAT cycles after the accelerator leaves idle;
#   the next load starts FETCH_GAP cycles after a job enters the compute stage;
#   LOAD = select -> operands loaded; COMPUTE = compute-stage cycles;
#   a write-back ends WB_LEN cycles after its compute; the accelerator is idle
#   TAIL cycles after the last compute.
# A job whose operands overlap a pending result (the job computing, or a
# write-back in flight) is held at select until that write-back has ended.
START_LAT, FETCH_GAP, WB_LEN, TAIL = 22, 27, 64, 65
LOAD    = {0: 97, 1: 88}                         # dense, 2:4
COMPUTE = {0: 581, 1: 326}                       # 1 MAC lane per subsystem (default build)
COMPUTE_WIDE = {0: 84, 1: 46}                    # -DWIDE_MAC: 8 lanes
assert all(START_LAT + LOAD[k] + 1 + COMPUTE[k] + TAIL == JOB_CYCLES[(k, 0)] for k in (0, 1))
WIDE = "WIDE_MAC" in os.environ.get("DEFS", "")  # the run scripts pass the build's defines in DEFS
# Activation reuse: a job whose srcB tile is still in one of its subsystem's two B
# buffers skips the B transfer (measured: reuse_tb). Tags as in scheduler_engine:
# a miss loads into the buffer the subsystem's previous job did not use; a
# write-back that overlaps a tile drops its tag.
LOAD_HIT = {0: 51, 1: 42}                        # dense, 2:4 (B transfer skipped)
REUSE = "NO_B_REUSE" not in os.environ.get("DEFS", "")
WB_SNAPSHOT = "NO_WB_SNAPSHOT" not in os.environ.get("DEFS", "")   # 8 lanes: 2:4 write-back reads a copy
# Descriptor prefetch: the queued job's descriptor is read while the previous job
# runs, so the next load starts 8 cycles after a hand-over instead of 27.
PREFETCH = "NO_DESC_PREFETCH" not in os.environ.get("DEFS", "")
FETCH_GAP_PF = 8

def _ranges(d):
    w = d["words"]
    sa, sb, sc = w[5] & 0xffff, w[6] >> 16, w[6] & 0xffff
    src = [(w[0], 8 * sa), (w[1], 8 * sb)] + ([(w[2], 64)] if d["sparse"] else [])
    return src, (w[3], 8 * sc)

def batch_cycles(descs, wide=None, reuse=None):
    """Accelerator-busy cycles for one batch of write-back jobs issued back to back.
    Event model: a job's load starts at `sel`; it enters the compute stage at `ho`
    once loaded and the stage is free; its write-back launches at `wl` when the
    compute is done and the write-back engine is free (busy WB_LEN + 1 cycles)."""
    wide = WIDE if wide is None else wide
    reuse = REUSE if reuse is None else reuse
    comp = COMPUTE_WIDE if wide else COMPUTE
    sel, prev_wl, wb_free, last_sp_free = START_LAT, None, 0, 0
    pending = []                                 # (dst range, write-back end) for the guard
    tags, b_last = {0: [None, None], 1: [None, None]}, {0: 0, 1: 0}   # B tile (start, bytes) per buffer
    for d in descs:
        sp = d["sparse"]
        src, dst = _ranges(d)
        for (lo, n), wb_end in pending:
            if wb_end > sel and any(a < lo + n and lo < a + m for a, m in src):
                sel = wb_end                     # read-after-write-back guard
        btile = (d["words"][1], 256)             # 8x8 tile of 4-byte elements
        hit = reuse and btile in tags[sp]
        if hit:
            b_last[sp] = tags[sp].index(btile)
        else:
            b_last[sp] = 1 - b_last[sp]
            tags[sp][b_last[sp]] = btile
        lo, n = dst                              # this job's write-back drops overlapping tags
        for s_ in (0, 1):
            tags[s_] = [t if t is None or not (t[0] < lo + n and lo < t[0] + t[1]) else None for t in tags[s_]]
        ready = max(sel + (LOAD_HIT if hit else LOAD)[sp], prev_wl if prev_wl is not None else 0)
        if wide and sp and not WB_SNAPSHOT:
            ready = max(ready, last_sp_free - 1) # 8-lane 2:4 without the result copy: no compute while a 2:4 write-back reads
        ho = ready + 1
        cd = ho + comp[sp]
        wl = max(cd, wb_free)                    # write-back launch (engine free)
        wb_free = wl + WB_LEN + 1
        if sp: last_sp_free = wb_free
        pending = [p for p in pending if p[1] > ho] + [(dst, wl + WB_LEN)]
        prev_wl = wl
        sel = ho + (FETCH_GAP_PF if PREFETCH else FETCH_GAP)
    return wb_free

def main():
    model_path, out = sys.argv[1], sys.argv[2]
    model = json.load(open(model_path))
    test = json.load(open(os.path.join(os.path.dirname(model_path), "test_set.json")))
    nbatch = int(sys.argv[3]) if len(sys.argv) > 3 else len(test["X_test"]) // 8
    os.makedirs(out, exist_ok=True)
    mem, descs = compile_model(model, test, nbatch)
    preds, out_last = golden(model, test, nbatch, descs)
    y = test["y_test"][:8 * nbatch]
    acc = sum(int(a == b) for a, b in zip(preds, y)) / len(y)
    if nbatch * 8 == len(test["y_test"]):
        assert abs(acc - model["acc_int8"]) < 1e-9, (acc, model["acc_int8"])   # same as train.py's integer model
    with open(os.path.join(out, "nn_shm.mem"), "w") as f:
        last = None
        for a in sorted(mem):
            if a != last: f.write(f"@{a:x}\n")
            f.write(f"{mem[a]:02x}\n"); last = a + 1
    open(os.path.join(out, "nn_desc.mem"), "w").write("".join(f"{w:08x}\n" for d in descs for w in d["words"]))
    open(os.path.join(out, "instruction_memory.mem"), "w").write("".join(f"{w & U32:08x}\n" for w in program(nbatch, descs)))
    open(os.path.join(out, "nn_golden_pred.mem"), "w").write("".join(f"{v:08x}\n" for v in preds))
    open(os.path.join(out, "nn_labels.mem"), "w").write("".join(f"{v:08x}\n" for v in y))
    open(os.path.join(out, "nn_golden_out_last.mem"), "w").write("".join(f"{v:08x}\n" for row in out_last for v in row))
    nsp = sum(d["sparse"] for d in descs)
    pred_cyc = nbatch * batch_cycles(descs)
    info = (f"model {os.path.basename(model_path)}  tau {model['tau']}\n"
            f"images {8 * nbatch} ({nbatch} batches)  2:4 tiles {nsp}/40\n"
            f"reference accuracy {acc * 100:.2f}%  (train.py int8: {model['acc_int8'] * 100:.2f}%)\n"
            f"PREDICTED accelerator cycles {pred_cyc} ({pred_cyc / (8 * nbatch):.0f}/image, from the load / compute pipeline model)\n")
    open(os.path.join(out, "nn_info.txt"), "w").write(info)
    print(info, end="")

if __name__ == "__main__":
    main()
