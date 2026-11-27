#!/bin/sh
# Accuracy vs cycles: every model in compiler/models, all 360 test images, on the chip.
#   sh scripts/run_nn_sweep.sh            (runs the models in parallel; a few minutes)
# Writes results/nn_sweep.csv and prints a table. Models come from compiler/train.py.
ROOT=$(cd "$(dirname "$0")/.." && pwd); cd "$ROOT" || exit 1
mkdir -p results; OUT=results/nn_sweep.csv
for m in compiler/models/model_tau*.json; do
  sh scripts/run_nn.sh "$m" 45 > "results/sweep_$(basename "$m" .json).txt" 2>&1 &
done
wait
echo "tau,sparse_tiles,accuracy_pct,cycles_per_image,accel_busy_cycles,bit_exact" > "$OUT"
printf '%-6s %-10s %-10s %-14s %s\n' tau "2:4 tiles" accuracy "cycles/image" "matches reference"
for f in $(ls results/sweep_model_tau*.txt | sort -r); do
  tau=$(grep -o "tau [0-9.]*" "$f" | head -1 | cut -d' ' -f2)
  sp=$(grep -o "2:4 tiles [0-9]*/40" "$f" | cut -d' ' -f3)
  acc=$(grep -o "NN_ACCURACY [0-9]*/[0-9]*" "$f" | cut -d' ' -f2)
  pct=$(echo "$acc" | awk -F/ '{printf "%.2f", 100*$1/$2}')
  cpi=$(grep -o "per_image [0-9]*" "$f" | cut -d' ' -f2)
  busy=$(grep -o "accel_busy [0-9]*" "$f" | cut -d' ' -f2)
  ok=$(grep -q "NN RESULT: PASS" "$f" && grep -o "reference : [0-9]*/[0-9]*" "$f" | cut -d' ' -f3 || echo FAIL)
  echo "$tau,$sp,$pct,$cpi,$busy,$ok" >> "$OUT"
  printf '%-6s %-10s %-10s %-14s %s\n' "$tau" "$sp" "$pct%" "$cpi" "$ok"
done
echo "csv: $OUT"
