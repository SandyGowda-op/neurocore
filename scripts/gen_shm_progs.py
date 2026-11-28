#!/usr/bin/env python3
"""Programs for shm_tb: the CPU's window onto the shared accelerator memory.
Descriptors (preloaded by the TB): 0 = sparse job, 1 = same job with FLAG_WRITEBACK
(result written to 0x1000_0400). Every program ends with ADDI x31, x0, 1.

  read_fmac    : run desc 0, read all 64 results with FMAC_READ  -> x20 (baseline)
  read_lw      : run desc 1, read all 64 results with LW from 0x1000_0400 -> x20
  haz_sw       : SW into operand A (0x1000_0000) right behind START; must wait for the job
  haz_lw       : LW from the result buffer right behind START, base register produced
                 by the instruction just before (address not known in ID)
    haz_lw_known : same, but the base register was set long before (address known in ID)
  queue3       : three STARTs of desc 1 back to back: the 2nd waits in the job queue,
                                  the 3rd must stall in ID until the queue frees; then LW all 64 results
  haz_qdesc    : START desc 1, START desc 1 again (queued), then SW a new dst (0x1000_0800)
                 into descriptor 1: the store must wait until the queued job has fetched it
Usage: gen_shm_progs.py OUTDIR"""
import os, sys

NOP = 0x13
def I(op, rd, rs1, imm, f3=0): return ((imm & 0xfff) << 20) | (rs1 << 15) | (f3 << 12) | (rd << 7) | op
def ADDI(rd, rs1, imm): return I(0x13, rd, rs1, imm)
def LW(rd, rs1, imm):   return I(0x03, rd, rs1, imm, 2)
def LUI(rd, imm20):     return ((imm20 & 0xfffff) << 12) | (rd << 7) | 0x37
def SW(rs2, rs1, imm):  return (((imm >> 5) & 0x7f) << 25) | (rs2 << 20) | (rs1 << 15) | (2 << 12) | ((imm & 0x1f) << 7) | 0x23
def CUST(f3, rd, rs1):  return 0x0B | (rd << 7) | (f3 << 12) | (rs1 << 15)
START = CUST(0, 0, 0)
def SETDESC(rs1): return CUST(3, 0, rs1)
def READ(rd, rs1): return CUST(2, rd, rs1)
assert SETDESC(1) == 0x0000b00b and START == 0x0000000b and READ(10, 2) == 0x0001250b
assert LW(1, 2, 4) == 0x00412083

PRE = [NOP] * 64                     # TB loads two descriptors meanwhile
END = [ADDI(31, 0, 1)] + [NOP] * 8
RESULT = 0x400                       # result buffer offset from 0x1000_0000

def read_fmac():
    p = PRE + [ADDI(7, 0, 0), SETDESC(7), START]
    for i in range(64):
        p += [ADDI(12, 0, i), READ(20, 12)]
    return p + END

def read_lw():
    p = PRE + [LUI(9, 0x10000), ADDI(7, 0, 1)] + [NOP] * 4 + [SETDESC(7), START]
    for i in range(64):
        p += [LW(20, 9, RESULT + 4 * i)]
    return p + END

def haz_sw():
    p = PRE + [LUI(9, 0x10000), ADDI(5, 0, 0x7FF), ADDI(7, 0, 0)] + [NOP] * 4
    p += [SETDESC(7), START, SW(5, 9, 0)]            # overwrite compressed A[0][0] right behind START
    for i in range(8):                               # read result row 0
        p += [ADDI(12, 0, i), READ(20 + i, 12)]
    return p + END

def haz_lw():
    p = PRE + [ADDI(7, 0, 1)] + [NOP] * 4
    p += [SETDESC(7), START, LUI(9, 0x10000), LW(20, 9, RESULT), LW(21, 9, RESULT + 4)]
    return p + END

def haz_lw_known():
    p = PRE + [LUI(9, 0x10000), ADDI(7, 0, 1)] + [NOP] * 4
    p += [SETDESC(7), START, LW(20, 9, RESULT), LW(21, 9, RESULT + 4)]
    return p + END

def queue3():
    p = PRE + [LUI(9, 0x10000), ADDI(7, 0, 1)] + [NOP] * 4
    p += [SETDESC(7), START, START, START]
    for i in range(64):
        p += [LW(20, 9, RESULT + 4 * i)]
    return p + END

def haz_qdesc():
    p = PRE + [LUI(9, 0x10000), ADDI(7, 0, 1), LUI(5, 0x10000), LUI(6, 0x2)] + [NOP] * 4
    p += [ADDI(5, 5, 0x400), ADDI(5, 5, 0x400)] + [NOP] * 4  # x5 = 0x1000_0800 (new dst), x6 = 0x2000 (table)
    p += [SETDESC(7), START, START, SW(5, 6, 1 * 32 + 3 * 4)]   # descriptor 1, word 3 (dst)
    for i in range(8):
        p += [LW(20, 9, RESULT + 4 * i)]
    return p + END

if __name__ == "__main__":
    out = sys.argv[1]; os.makedirs(out, exist_ok=True)
    for name, fn in [("read_fmac", read_fmac), ("read_lw", read_lw), ("haz_sw", haz_sw),
                     ("haz_lw", haz_lw), ("haz_lw_known", haz_lw_known), ("queue3", queue3), ("haz_qdesc", haz_qdesc)]:
        p = fn(); assert len(p) <= 1024, name
        open(os.path.join(out, name + ".mem"), "w").write("\n".join(f"{w & 0xffffffff:08x}" for w in p) + "\n")
    print("wrote read_fmac, read_lw, haz_sw, haz_lw, haz_lw_known, queue3, haz_qdesc")
