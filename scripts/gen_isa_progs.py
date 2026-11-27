#!/usr/bin/env python3
"""Programs + golden register state for isa_tb (RV32I integer ALU and branches).

A small instruction-set simulator (ISS) below is the reference: every program is
run here first and the final x0..x31 are written to <name>.exp. isa_tb runs the
same program on the pipeline and compares all registers.

  argmax       : 10 signed scores stored with SW, then a loop (SLLI, LW, BGE, BLT)
                 finds the index of the largest -> x13 (the "which digit" step)
  rand_<seed>  : random program: every OP / OP-IMM funct3 (incl. SUB, SRA, SRAI),
                 forward branches of all six types, counted loops closed by
                 BLT / BNE / BGE / BLTU / BGEU, SW/LW to private data memory,
                 and sources picked mostly from the last 1-3 results (forwarding
                 distances 1, 2, 3 and load-use).
Every program ends with ADDI x31, x0, 1.  Usage: gen_isa_progs.py OUTDIR [NSEEDS]
"""
import os, random, sys

M = 0xffffffff
def sx(v): v &= M; return v - (1 << 32) if v >> 31 else v

# ---------------------------------------------------------------- encoders
def R(f7, rs2, rs1, f3, rd):  return (f7 << 25) | (rs2 << 20) | (rs1 << 15) | (f3 << 12) | (rd << 7) | 0x33
def I(op, rd, rs1, imm, f3):  return ((imm & 0xfff) << 20) | (rs1 << 15) | (f3 << 12) | (rd << 7) | op
def S(rs2, rs1, imm):         return (((imm >> 5) & 0x7f) << 25) | (rs2 << 20) | (rs1 << 15) | (2 << 12) | ((imm & 0x1f) << 7) | 0x23
def B(f3, rs1, rs2, off):
    o = off & 0x1fff
    return (((o >> 12) & 1) << 31) | (((o >> 5) & 0x3f) << 25) | (rs2 << 20) | (rs1 << 15) | (f3 << 12) | \
           (((o >> 1) & 0xf) << 8) | (((o >> 11) & 1) << 7) | 0x63
def LUI(rd, imm20): return ((imm20 & 0xfffff) << 12) | (rd << 7) | 0x37
def ADDI(rd, rs1, imm): return I(0x13, rd, rs1, imm, 0)
def LW(rd, rs1, imm):   return I(0x03, rd, rs1, imm, 2)
NOP = 0x13
assert R(0x20, 3, 2, 0, 1) == 0x403100b3            # sub x1, x2, x3
assert B(4, 1, 2, 8) == 0x0020c463                  # blt x1, x2, +8
assert I(0x13, 5, 6, 0x400 | 3, 5) == 0x40335293    # srai x5, x6, 3
OP_NAMES = {0: "add", 1: "sll", 2: "slt", 3: "sltu", 4: "xor", 5: "srl", 6: "or", 7: "and"}
BR = {"beq": 0, "bne": 1, "blt": 4, "bge": 5, "bltu": 6, "bgeu": 7}

# ---------------------------------------------------------------- reference ISS
def alu(f3, a, b, alt):
    a &= M; b &= M; sh = b & 31
    if f3 == 0: return (a - b) if alt else (a + b)
    if f3 == 1: return a << sh
    if f3 == 2: return int(sx(a) < sx(b))
    if f3 == 3: return int(a < b)
    if f3 == 4: return a ^ b
    if f3 == 5: return (sx(a) >> sh) if alt else (a >> sh)
    if f3 == 6: return a | b
    return a & b

def run(prog, max_steps=200000, trace=None):
    x = [0] * 32; mem = {}; pc = 0; steps = 0
    while True:
        assert 0 <= pc < 4 * len(prog), f"pc out of program: {pc:#x}"
        w = prog[pc // 4]; op = w & 0x7f; rd = (w >> 7) & 31; f3 = (w >> 12) & 7
        rs1 = (w >> 15) & 31; rs2 = (w >> 20) & 31; alt = (w >> 30) & 1
        iimm = sx(w) >> 20; npc = pc + 4; v = None
        if op == 0x33:   v = alu(f3, x[rs1], x[rs2], alt)
        elif op == 0x13: v = alu(f3, x[rs1], iimm, alt if f3 == 5 else 0)
        elif op == 0x37: v = w & 0xfffff000
        elif op == 0x03:
            a = (x[rs1] + iimm) & M; assert a in mem, f"load of unwritten {a:#x}"; v = mem[a]
        elif op == 0x23:
            simm = (sx(w) >> 25 << 5) | ((w >> 7) & 31); mem[(x[rs1] + simm) & M] = x[rs2]
        elif op == 0x63:
            a, b = x[rs1] & M, x[rs2] & M
            t = {0: a == b, 1: a != b, 4: sx(a) < sx(b), 5: sx(a) >= sx(b), 6: a < b, 7: a >= b}[f3]
            off = (((w >> 31) & 1) << 12) | (((w >> 7) & 1) << 11) | (((w >> 25) & 0x3f) << 5) | (((w >> 8) & 0xf) << 1)
            off -= (off & 0x1000) << 1                # sign-extend 13 bits
            if t: npc = pc + off
        else: raise ValueError(f"unexpected opcode {op:#x}")
        if v is not None and rd:
            x[rd] = v & M
            if trace is not None: trace.append((pc, rd, x[rd]))
        pc = npc; steps += 1
        if rd == 31 and op == 0x13 and x[31] == 1: return x, steps
        assert steps < max_steps, "program does not terminate"

def emit(path, words): open(path, "w").write("".join(f"{w & M:08x}\n" for w in words))
END = [ADDI(31, 0, 1)] + [NOP] * 8

# ---------------------------------------------------------------- argmax
def li(rd, v):                    # load a 32-bit constant
    v &= M; lo = sx(v & 0xfff) if (v & 0x800) else (v & 0xfff); hi = ((v - lo) >> 12) & 0xfffff
    return ([LUI(rd, hi)] if hi else []) + [ADDI(rd, rd if hi else 0, lo)]

def argmax_prog():
    scores = [-37, 12, -5, 88, 41, -120, 87, 3, 0, -1]
    p = []
    for i, s in enumerate(scores):
        p += li(5, s) + [S(5, 0, 0x100 + 4 * i)]
    p += [ADDI(11, 0, 10),            # n
          LW(12, 0, 0x100),           # best value = score[0]
          ADDI(13, 0, 0),             # best index
          ADDI(10, 0, 1)]             # i = 1
    loop = len(p)
    p += [I(0x13, 14, 10, 2, 1),      # slli x14, x10, 2
          LW(15, 14, 0x100),          # x15 = score[i]
          B(BR["bge"], 12, 15, 12),   # if best >= v: skip the two updates
          ADDI(12, 15, 0),
          ADDI(13, 10, 0),
          ADDI(10, 10, 1)]            # i++
    p += [B(BR["blt"], 10, 11, (loop - len(p)) * 4)]
    p += [R(0x20, 15, 12, 0, 16)]     # x16 = best - last score (SUB)
    x, _ = run(p + END)
    assert x[13] == scores.index(max(scores)) == 3
    return p + END

# ---------------------------------------------------------------- random programs
EDGE = [0, 1, M, 0x7fffffff, 0x80000000, 0x7ff, 0xfffff800, 31, 32]
def rand_prog(seed):
    rnd = random.Random(seed)
    p = []
    for r in range(1, 31):                            # every register gets a value
        v = rnd.choice(EDGE) if rnd.random() < 0.3 else rnd.getrandbits(32)
        p += li(r, v)
    recent = list(range(1, 31))
    stored = []

    def src():                                        # mostly the last 1-3 results
        return rnd.choice(recent[-3:]) if rnd.random() < 0.6 else rnd.randrange(1, 31)

    def alu_instr(avoid):
        rd = rnd.choice([r for r in range(0, 31) if r not in avoid]) if rnd.random() > 0.03 else 0
        f3 = rnd.randrange(8)
        if rnd.random() < 0.5:
            alt = 1 if f3 in (0, 5) and rnd.random() < 0.5 else 0
            w = R(0x20 if alt else 0, src(), src(), f3, rd)
        else:
            if f3 in (1, 5):
                imm = rnd.randrange(32) | (0x400 if f3 == 5 and rnd.random() < 0.5 else 0)
            else:
                imm = rnd.choice([0, 1, -1, 2047, -2048]) if rnd.random() < 0.3 else rnd.randrange(-2048, 2048)
            w = I(0x13, rd, src(), imm, f3)
        if rd: recent.append(rd)
        return [w]

    def mem_instr(avoid):
        if stored and rnd.random() < 0.5:
            rd = rnd.choice([r for r in range(1, 31) if r not in avoid]); recent.append(rd)
            return [LW(rd, 0, rnd.choice(stored))]
        a = 4 * rnd.randrange(256); stored.append(a)
        return [S(src(), 0, a)]

    def block(n, avoid):                              # straight-line code with forward branches
        out = []
        while len(out) < n:
            k = rnd.random()
            if k < 0.15 and n - len(out) > 2:
                skip = rnd.randint(1, min(3, n - len(out) - 1))
                body = []
                for _ in range(skip): body += alu_instr(avoid)
                f3 = BR[rnd.choice(list(BR))]
                out += [B(f3, src(), src(), 4 * (len(body) + 1))] + body
            elif k < 0.27:
                out += mem_instr(avoid)
            else:
                out += alu_instr(avoid)
        return out

    for _ in range(rnd.randint(6, 9)):
        p += block(rnd.randint(8, 20), set())
        kind = rnd.choice(["blt", "bne", "bge", "bltu", "bgeu"])
        i, n, one = rnd.sample(range(1, 31), 3); avoid = {i, n, one}
        N = rnd.randint(1, 5)
        if kind in ("blt", "bltu"):
            p += [ADDI(i, 0, 0), ADDI(n, 0, N)]; top = len(p)
            p += block(rnd.randint(3, 8), avoid) + [ADDI(i, i, 1)]
            p += [B(BR[kind], i, n, (top - len(p)) * 4)]
        elif kind == "bne":
            p += [ADDI(i, 0, N)]; top = len(p)
            p += block(rnd.randint(3, 8), avoid) + [ADDI(i, i, -1)]
            p += [B(BR["bne"], i, 0, (top - len(p)) * 4)]
        elif kind == "bge":
            p += [ADDI(i, 0, N)]; top = len(p)
            p += block(rnd.randint(3, 8), avoid) + [ADDI(i, i, -1)]
            p += [B(BR["bge"], i, 0, (top - len(p)) * 4)]
        else:
            p += [ADDI(i, 0, N), ADDI(one, 0, 1)]; top = len(p)
            p += block(rnd.randint(3, 8), avoid) + [ADDI(i, i, -1)]
            p += [B(BR["bgeu"], i, one, (top - len(p)) * 4)]
        recent += [i, n, one]
    return p + END

if __name__ == "__main__":
    out = sys.argv[1]; nseeds = int(sys.argv[2]) if len(sys.argv) > 2 else 20
    os.makedirs(out, exist_ok=True)
    progs = [("argmax", argmax_prog())] + [(f"rand_{s}", rand_prog(s)) for s in range(1, nseeds + 1)]
    steps_tot = 0
    for name, p in progs:
        assert len(p) <= 1024, (name, len(p))
        x, steps = run(p); steps_tot += steps
        emit(os.path.join(out, name + ".mem"), p)
        emit(os.path.join(out, name + ".exp"), x)
    print(f"wrote {len(progs)} programs ({steps_tot} instructions executed in the reference model)")
