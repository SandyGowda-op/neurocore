#!/bin/sh
# CPU window onto the shared accelerator memory.   sh scripts/run_shm.sh
# Negative control (haz_* expected to FAIL):  DEFS="-DNO_SHM_GUARD" sh scripts/run_shm.sh
ROOT=$(cd "$(dirname "$0")/.." && pwd)
SRC="${SRC:-$ROOT/src}"; TBD="$ROOT/verification/tb"; MEM="$ROOT/mem files"
PKGS=$(find "$SRC" -name '*_pkg.sv' | sort)
REST=$(find "$SRC" \( -name '*.sv' -o -name '*.v' \) ! -name '*_pkg.sv' | sort)
B="$ROOT/build/shm${TAGSUFFIX}"; PROGS="$B/progs"; mkdir -p "$PROGS" "$ROOT/results"
python3 "$ROOT/scripts/gen_shm_progs.py" "$PROGS" >/dev/null || exit 1
( cd "$B" && iverilog -g2012 -D__ICARUS__ $DEFS -I "$SRC" -I "$TBD" -I "$ROOT/verification" \
    -s shm_tb -o sim.vvp $PKGS $REST "$TBD/shm_tb.sv" ) > "$ROOT/results/shm_compile${TAGSUFFIX}.log" 2>&1 \
  || { echo "compile failed: results/shm_compile${TAGSUFFIX}.log"; exit 1; }
SUM="$ROOT/results/shm_summary${TAGSUFFIX}.log"; : > "$SUM"
for t in ${TESTS:-read_fmac read_lw haz_sw haz_lw haz_lw_known queue3 haz_qdesc}; do
  W="$B/$t"; rm -rf "$W"; mkdir -p "$W/mem files"
  cp "$MEM"/*.mem "$W/mem files"/ 2>/dev/null; cp "$MEM"/*.mem "$W"/ 2>/dev/null
  cp "$PROGS/$t.mem" "$W/mem files/instruction_memory.mem"
  LOG="$ROOT/results/shm_$t${TAGSUFFIX}.log"
  ( cd "$W" && vvp ../sim.vvp +TEST=$t ) > "$LOG" 2>&1
  R=$(grep -E "SHM RESULT" "$LOG" | head -1); C=$(grep -o "READOUT_CYCLES [0-9]*" "$LOG")
  printf "%-13s %s %s\n" "$t" "${R:-NO RESULT (see $LOG)}" "$C" | tee -a "$SUM"
done
