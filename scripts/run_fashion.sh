#!/bin/sh
# Fashion-MNIST (14x14) on NeuroCore, end to end, images streamed in chunks.
#   sh scripts/run_fashion.sh [MODEL] [NBATCH]
#     MODEL : compiler/models/fashion_<policy>_<n>.json   (default: accuracy-aware, 81/108 tiles 2:4)
#     NBATCH: batches of 8 images (default 120 = 960 images, ~10 min)
# Data/training (numpy) are separate:  python3 compiler/fashion/fetch_fashion.py
#                                      python3 compiler/fashion/train_fashion.py
ROOT=$(cd "$(dirname "$0")/.." && pwd)
SRC="${SRC:-$ROOT/src}"; TBD="$ROOT/verification/tb"; MEM="$ROOT/mem files"
MODEL=${1:-$ROOT/compiler/models/fashion_accuracy_081.json}; NB=${2:-120}
TAG=$(basename "$MODEL" .json)_$NB
W="$ROOT/build/nn_$TAG"; rm -rf "$W"; mkdir -p "$W/mem files" "$ROOT/results"
cp "$MEM"/*.mem "$W/mem files"/ 2>/dev/null; cp "$MEM"/*.mem "$W"/ 2>/dev/null
python3 "$ROOT/compiler/fashion/fcompile.py" "$MODEL" "$W" "$NB" > "$W/compile.txt" || { echo "compile failed"; exit 1; }
mv "$W/instruction_memory.mem" "$W/mem files/instruction_memory.mem"
PKGS=$(find "$SRC" -name '*_pkg.sv' | sort)
REST=$(find "$SRC" \( -name '*.sv' -o -name '*.v' \) ! -name '*_pkg.sv' | sort)
LOG="$ROOT/results/nn_$TAG.log"
( cd "$W" && iverilog -g2012 -D__ICARUS__ $DEFS -I "$SRC" -I "$TBD" -s nn_tb -o sim.vvp $PKGS $REST "$TBD/nn_tb.sv" \
    && vvp sim.vvp $(cat nn_layout.txt) ) > "$LOG" 2>&1
cp "$W/chip_pred.txt" "$ROOT/results/chip_pred_$TAG.txt" 2>/dev/null
cat "$W/compile.txt"
grep -E "matching|NN_ACCURACY|NN_CYCLES|NN RESULT|\[FAIL\]" "$LOG" || echo "no result, see $LOG"
