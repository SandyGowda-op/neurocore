#!/usr/bin/env python3
"""Large matrix multiply on NeuroCore: C = A x B, int8 operands, int32 results.

  python3 compiler/gemm/gemm.py M N K MODE OUTDIR [SEED]
    M, N, K : multiples of 8 (3 x M*N*4 bytes or so must fit the 128 KB shared memory)
    MODE    : dense | sparse (A pruned 2:4 along K, every tile run on the 2:4 path)

One job = one 8x8x8 tile. Jobs run output-column tile outer, K-tile middle, row tile
inner, so consecutive jobs share their B tile (activation reuse) and every C tile
sees its K-tiles in order (write-back first, then accumulate). The CPU program
streams all (M/8)(N/8)(K/8) jobs through ONE descriptor-table entry: per job it
stores srcA (+ metadata) and dst, and srcB / flags once per K-tile. That is only
safe because the CPU's stores to the descriptor table wait while a job is queued
or a descriptor is being fetched (hazards 9, 13 and 16 of the hazard table).

Writes: gemm_shm.mem (A, B tiles), instruction_memory.mem, gemm_expect.mem
(C tiles, one word per line, in memory order), gemm_info.txt.
Memory: A tile (i,k) at A_OFF + (i*TK+k)*256 (2:4: 32 values, metadata at +0x80),
B tile (k,j) at B_OFF + (k*TN+j)*256, C tile (i,j) at C_OFF + (i*TN+j)*256, each
tile 8 rows of 8 words (32 bytes per row).
"""
import os, random, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from nncompile import (T, MEM_BASE, F_WB, F_ACC, F_SPARSE, GO_ADDR, U32, ADDI, ADD, SW, LW, B, BLT, BEQ,
                       START, SETDESC, NOP, li, compress, batch_cycles)

TILE = 0x100
SHM_BYTES = 128 * 1024

def build(M, N, K, mode, seed=1):
    assert M % T == 0 and N % T == 0 and K % T == 0 and mode in ("dense", "sparse")
    TM, TN, TK = M // T, N // T, K // T
    A_OFF = 0
    B_OFF = A_OFF + TM * TK * TILE
    C_OFF = B_OFF + TK * TN * TILE
    assert C_OFF + TM * TN * TILE <= SHM_BYTES, f"{M}x{N}x{K} does not fit 128 KB"
    rnd = random.Random(seed)
    A = [[rnd.randint(-128, 127) for _ in range(K)] for _ in range(M)]
    if mode == "sparse":                         # 2:4 along K: keep 2 of every 4
        for r in range(M):
            for g in range(0, K, 4):
                keep = rnd.sample(range(4), 2)
                for j in range(4):
                    if j not in keep: A[r][g + j] = 0
    Bm = [[rnd.randint(-128, 127) for _ in range(N)] for _ in range(K)]
    mem = {}
    def put(off, v):
        for b in range(4): mem[off + b] = (v >> (8 * b)) & 0xff
    for i in range(TM):
        for k in range(TK):
            slot = A_OFF + (i * TK + k) * TILE
            At = [[A[i * T + r][k * T + c] for c in range(T)] for r in range(T)]
            if mode == "sparse":
                vals, meta = compress(At)
                for n, v in enumerate(vals): put(slot + 4 * n, v)
                for n, m in enumerate(meta): put(slot + 0x80 + 4 * n, m)
            else:
                for r in range(T):
                    for c in range(T): put(slot + r * 32 + c * 4, At[r][c])
    for k in range(TK):
        for j in range(TN):
            for r in range(T):
                for c in range(T): put(B_OFF + (k * TN + j) * TILE + r * 32 + c * 4, Bm[k * T + r][j * T + c])
    # reference C (int32 wrap) in memory order
    expect = []
    for i in range(TM):
        for j in range(TN):
            for r in range(T):
                for c in range(T):
                    s = sum(A[i * T + r][kk] * Bm[kk][j * T + c] for kk in range(K))
                    expect.append(s & U32)
    sp = 1 if mode == "sparse" else 0
    descs = []                                   # issue order, for the cycle model
    for j in range(TN):
        for k in range(TK):
            for i in range(TM):
                a = MEM_BASE + A_OFF + (i * TK + k) * TILE
                fl = (F_WB if k == 0 else F_ACC) | (F_SPARSE if sp else 0)
                descs.append({"sparse": sp, "words": [a, MEM_BASE + B_OFF + (k * TN + j) * TILE,
                              (a + 0x80) if sp else 0, MEM_BASE + C_OFF + (i * TN + j) * TILE,
                              (8 << 16) | 8, (8 << 16) | 32, (32 << 16) | 32, (4 << 8) | fl]})
    return mem, descs, expect, (A_OFF, B_OFF, C_OFF, TM, TN, TK, sp)

def program(layout):
    A_OFF, B_OFF, C_OFF, TM, TN, TK, sp = layout
    p = [LW(4, 0, GO_ADDR), B(BEQ, 4, 0, -4)]    # wait for the host
    p += li(6, 0x2000)                           # x6 = descriptor table entry 0
    for off, v in ((16, (8 << 16) | 8), (20, (8 << 16) | 32), (24, (32 << 16) | 32)):
        p += li(1, v) + [SW(1, 6, off)]          # rows/cols, k/strideA, strideB/strideC: constant
    p += [SW(0, 6, 8)]                           # metadata pointer 0 (dense)
    p += [SETDESC(0)]                            # every job uses entry 0
    p += li(20, TK * TILE) + li(21, TN * TILE)   # row-tile steps in A and C
    p += li(22, MEM_BASE + A_OFF) + li(23, MEM_BASE + B_OFF) + li(24, MEM_BASE + C_OFF)
    p += li(26, TN) + li(27, TK) + li(28, TM)
    p += li(29, (4 << 8) | F_WB | (F_SPARSE if sp else 0)) + li(30, (4 << 8) | F_ACC | (F_SPARSE if sp else 0))   # 4 bytes per element
    p += [ADDI(10, 0, 0), ADDI(13, 23, 0), ADDI(16, 24, 0)]   # j = 0; &B(0,j); &C(0,j)
    top_j = len(p)
    p += [ADDI(11, 0, 0), ADDI(14, 13, 0), ADDI(17, 22, 0), ADDI(15, 29, 0)]   # k = 0; &B(k,j); &A(0,k); flags
    top_k = len(p)
    p += [SW(14, 6, 4), SW(15, 6, 28)]           # srcB, flags: same for every row tile
    p += [ADDI(12, 0, 0), ADDI(18, 17, 0), ADDI(19, 16, 0)]   # i = 0; &A(i,k); &C(i,j)
    top_i = len(p)
    p += [SW(18, 6, 0)]                          # srcA
    if sp:
        p += [ADDI(9, 18, 0x80), SW(9, 6, 8)]    # metadata
    p += [SW(19, 6, 12), START]                  # dst; start (waits while the queue is full)
    p += [ADD(18, 18, 20), ADD(19, 19, 21), ADDI(12, 12, 1)]
    p += [B(BLT, 12, 28, (top_i - len(p)) * 4)]
    p += [ADD(14, 14, 21), ADDI(17, 17, TILE), ADDI(15, 30, 0), ADDI(11, 11, 1)]
    p += [B(BLT, 11, 27, (top_k - len(p)) * 4)]
    p += [ADDI(13, 13, TILE), ADDI(16, 16, TILE), ADDI(10, 10, 1)]
    p += [B(BLT, 10, 26, (top_j - len(p)) * 4)]
    p += [LW(1, 24, 0)]                          # waits (window guard) until the last job is done
    p += [ADDI(31, 0, 1)] + [NOP] * 8
    assert len(p) <= 1024
    return p

def main():
    M, N, K, mode, out = int(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3]), sys.argv[4], sys.argv[5]
    seed = int(sys.argv[6]) if len(sys.argv) > 6 else 1
    os.makedirs(out, exist_ok=True)
    mem, descs, expect, layout = build(M, N, K, mode, seed)
    with open(os.path.join(out, "gemm_shm.mem"), "w") as f:
        last = None
        for a in sorted(mem):
            if a != last: f.write(f"@{a:x}\n")
            f.write(f"{mem[a]:02x}\n"); last = a + 1
    open(os.path.join(out, "gemm_expect.mem"), "w").write("".join(f"{v:08x}\n" for v in expect))
    open(os.path.join(out, "instruction_memory.mem"), "w").write("".join(f"{w & U32:08x}\n" for w in program(layout)))
    pred = batch_cycles(descs)
    macs = M * N * K if mode == "dense" else M * N * K // 2
    info = (f"GEMM {M}x{N}x{K} {mode}  jobs {len(descs)}  C at +0x{layout[2]:x} ({len(expect)} words)\n"
            f"multiply-accumulates {macs}\n"
            f"PREDICTED accelerator cycles {pred}  ({pred / len(descs):.1f}/job, from the load / compute pipeline model)\n"
            f"C_OFF {layout[2]} NWORDS {len(expect)}\n")
    open(os.path.join(out, "gemm_info.txt"), "w").write(info)
    print(info, end="")

if __name__ == "__main__":
    main()
