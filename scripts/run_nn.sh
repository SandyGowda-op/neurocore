#!/bin/sh
# Digit classification on NeuroCore, end to end (CPU program + accelerator).
#   sh scripts/run_nn.sh [MODEL] [NBATCH]
#     MODEL : compiler/models/model_tau<TAU>.json   (default: tau 0.85)
#     NBATCH: batches of 8 test images               (default: all 45 = 360 images)
# Retraining (needs numpy) is separate:  python3 compiler/train.py
ROOT=$(cd "$(dirname "$0")/.." && pwd)
SRC="${SRC:-$ROOT/src}"; TBD="${TBD:-$ROOT/verification/tb}"; MEM="$ROOT/mem files"
MODEL=${1:-$ROOT/compiler/models/model_tau0.85.json}; NB=${2:-45}
TAG=$(basename "$MODEL" .json)_$NB
W="$ROOT/build/nn_$TAG"; rm -rf "$W"; mkdir -p "$W/mem files" "$ROOT/results"
cp "$MEM"/*.mem "$W/mem files"/ 2>/dev/null; cp "$MEM"/*.mem "$W"/ 2>/dev/null
python3 "$ROOT/compiler/nncompile.py" "$MODEL" "$W" "$NB" > "$W/compile.txt" || { echo "compile failed"; exit 1; }
mv "$W/instruction_memory.mem" "$W/mem files/instruction_memory.mem"
PKGS=$(find "$SRC" -name '*_pkg.sv' | sort)
REST=$(find "$SRC" \( -name '*.sv' -o -name '*.v' \) ! -name '*_pkg.sv' | sort)
LOG="$ROOT/results/nn_$TAG.log"
( cd "$W" && iverilog -g2012 -D__ICARUS__ $DEFS -I "$SRC" -I "$TBD" -s nn_tb -o sim.vvp $PKGS $REST "$TBD/nn_tb.sv" \
    && vvp sim.vvp +NIMG=$((NB * 8)) ) > "$LOG" 2>&1
cat "$W/compile.txt"
grep -E "matching|NN_ACCURACY|NN_CYCLES|NN RESULT|\[FAIL\]" "$LOG" || echo "no result, see $LOG"
