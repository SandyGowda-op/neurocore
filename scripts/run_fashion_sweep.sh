#!/bin/sh
# Fashion-MNIST on the chip: 960 test images for each model below, two at a time.
#   sh scripts/run_fashion_sweep.sh        (about 20-30 min on a laptop)
#   SKIP_RUN=1 sh scripts/run_fashion_sweep.sh   (table/CSV from the last run only)
# Writes results/fashion_chip.csv. Models come from compiler/fashion/train_fashion.py.
ROOT=$(cd "$(dirname "$0")/.." && pwd); cd "$ROOT" || exit 1
mkdir -p results
MODELS="fashion_magnitude_000 fashion_accuracy_081 fashion_magnitude_054 fashion_magnitude_108 \
        fashion_accuracy_noft_081 fashion_magnitude_noft_081"
set -- $MODELS
[ -n "$SKIP_RUN" ] && set --          # SKIP_RUN=1: only re-summarise existing results/fsweep_*.txt
while [ $# -gt 0 ]; do
  sh scripts/run_fashion.sh compiler/models/$1.json 120 > results/fsweep_$1.txt 2>&1 &
  [ $# -gt 1 ] && { sh scripts/run_fashion.sh compiler/models/$2.json 120 > results/fsweep_$2.txt 2>&1 & shift; }
  wait; shift
done
OUT=results/fashion_chip.csv
echo "model,policy,sparse_tiles,accuracy_pct,cycles_per_image,accel_busy_cycles,bit_exact" > "$OUT"
printf '%-28s %-10s %-11s %-14s %s\n' model "2:4 tiles" accuracy "cycles/image" "matches reference"
for m in $MODELS; do
  f=results/fsweep_$m.txt
  pol=$(grep -o "policy [a-z_]*" "$f" | cut -d' ' -f2)
  sp=$(grep -o "2:4 tiles [0-9]*/[0-9]*" "$f" | cut -d' ' -f3)
  acc=$(grep -o "NN_ACCURACY [0-9]*/[0-9]*" "$f" | cut -d' ' -f2)
  pct=$(echo "$acc" | awk -F/ '{printf "%.2f", 100*$1/$2}')
  cpi=$(grep -o "per_image [0-9]*" "$f" | cut -d' ' -f2)
  busy=$(grep -o "accel_busy [0-9]*" "$f" | cut -d' ' -f2)
  ok=$(grep -q "NN RESULT: PASS" "$f" && grep -o "reference : [0-9]*/[0-9]*" "$f" | cut -d' ' -f3 || echo FAIL)
  echo "$m,$pol,$sp,$pct,$cpi,$busy,$ok" >> "$OUT"
  printf '%-28s %-10s %-11s %-14s %s\n' "$m" "$sp" "$pct%" "$cpi" "$ok"
done
echo "csv: $OUT"
