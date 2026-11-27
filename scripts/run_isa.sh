#!/bin/sh
# RV32I integer ALU + branches vs the reference model in gen_isa_progs.py.
#   sh scripts/run_isa.sh [NSEEDS]       (default 20 random programs + argmax)
# Negative controls (must FAIL):
#   DEFS="-DNO_ALU_FUNCT3" sh scripts/run_isa.sh      DEFS="-DNO_BRANCH_FUNCT3" sh scripts/run_isa.sh
ROOT=$(cd "$(dirname "$0")/.." && pwd)
SRC="${SRC:-$ROOT/src}"; TBD="$ROOT/verification/tb"; MEM="$ROOT/mem files"; N=${1:-20}
PKGS=$(find "$SRC" -name '*_pkg.sv' | sort)
REST=$(find "$SRC" \( -name '*.sv' -o -name '*.v' \) ! -name '*_pkg.sv' | sort)
B="$ROOT/build/isa${TAGSUFFIX}"; PROGS="$B/progs"; rm -rf "$B"; mkdir -p "$PROGS" "$ROOT/results"
python3 "$ROOT/scripts/gen_isa_progs.py" "$PROGS" "$N" >/dev/null || { echo "generator failed"; exit 1; }
( cd "$B" && iverilog -g2012 -D__ICARUS__ $DEFS -I "$SRC" -I "$TBD" -I "$ROOT/verification" \
    -s isa_tb -o sim.vvp $PKGS $REST "$TBD/isa_tb.sv" ) > "$ROOT/results/isa_compile${TAGSUFFIX}.log" 2>&1 \
  || { echo "compile failed: results/isa_compile${TAGSUFFIX}.log"; exit 1; }
SUM="$ROOT/results/isa_summary${TAGSUFFIX}.log"; : > "$SUM"
pass=0; fail=0
for f in "$PROGS"/*.mem; do
  t=$(basename "$f" .mem); W="$B/run_$t"; mkdir -p "$W/mem files"
  cp "$MEM"/*.mem "$W/mem files"/ 2>/dev/null; cp "$MEM"/*.mem "$W"/ 2>/dev/null
  cp "$f" "$W/mem files/instruction_memory.mem"; cp "$PROGS/$t.exp" "$W/exp.mem"
  ( cd "$W" && vvp ../sim.vvp +TEST=$t ) > "$W/sim.log" 2>&1
  if grep -q "ISA RESULT: PASS" "$W/sim.log"; then pass=$((pass+1)); else fail=$((fail+1)); fi
  grep -E "registers match|argmax index|\[FAIL\]" "$W/sim.log" | head -3 >> "$SUM"
done
grep -E "argmax" "$SUM"
echo "isa: $pass passed, $fail failed  (argmax + $N random programs; details: results/isa_summary${TAGSUFFIX}.log)"
