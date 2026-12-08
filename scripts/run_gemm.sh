#!/bin/sh
# Large matrix multiply on NeuroCore, end to end (CPU program + accelerator).
#   sh scripts/run_gemm.sh M N K [dense|sparse] [SEED]      e.g. 96 96 96 sparse
# Every word of C is checked against a Python reference; the accelerator-busy
# cycles are compared with the compiler's cycle model.
ROOT=$(cd "$(dirname "$0")/.." && pwd)
SRC="${SRC:-$ROOT/src}"; TBD="${TBD:-$ROOT/verification/tb}"; MEM="$ROOT/mem files"
M=$1; N=$2; K=$3; MODE=${4:-dense}; SEED=${5:-1}
TAG=gemm_${M}x${N}x${K}_${MODE}
W="$ROOT/build/$TAG"; rm -rf "$W"; mkdir -p "$W/mem files" "$ROOT/results"
cp "$MEM"/*.mem "$W/mem files"/ 2>/dev/null; cp "$MEM"/*.mem "$W"/ 2>/dev/null
python3 "$ROOT/compiler/gemm/gemm.py" "$M" "$N" "$K" "$MODE" "$W" "$SEED" > "$W/compile.txt" || { echo "compile failed"; exit 1; }
mv "$W/instruction_memory.mem" "$W/mem files/instruction_memory.mem"
C_OFF=$(sed -n 's/^C_OFF \([0-9]*\) NWORDS.*/\1/p' "$W/compile.txt"); NW=$(sed -n 's/.*NWORDS \([0-9]*\)$/\1/p' "$W/compile.txt")
PKGS=$(find "$SRC" -name '*_pkg.sv' | sort)
REST=$(find "$SRC" \( -name '*.sv' -o -name '*.v' \) ! -name '*_pkg.sv' | sort)
LOG="$ROOT/results/$TAG.log"
( cd "$W" && iverilog -g2012 -D__ICARUS__ $DEFS -I "$SRC" -I "$TBD" -s gemm_tb -o sim.vvp $PKGS $REST "$TBD/gemm_tb.sv" \
    && vvp sim.vvp +C_OFF=$C_OFF +NWORDS=$NW ) > "$LOG" 2>&1
grep -v "^C_OFF" "$W/compile.txt"
grep -E "matching|GEMM_CYCLES|GEMM RESULT|\[FAIL\]" "$LOG" || echo "no result, see $LOG"
