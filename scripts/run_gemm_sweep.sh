#!/bin/sh
# Matrix-multiply scaling sweep: square sizes, dense vs 2:4, on the current build (DEFS).
#   sh scripts/run_gemm_sweep.sh [SIZES]        default "16 32 48 64 80 96"
# Writes results/gemm_sweep<_8lanes>.csv
ROOT=$(cd "$(dirname "$0")/.." && pwd)
SIZES=${1:-"16 32 48 64 80 96"}
case "$DEFS" in *WIDE_MAC*) SFX=_8lanes;; *) SFX=;; esac
mkdir -p "$ROOT/results"; CSV="$ROOT/results/gemm_sweep$SFX.csv"
echo "size,mode,jobs,macs,predicted,accel_busy,total_cycles,cycles_per_job,macs_per_cycle,c_words_ok,result" > "$CSV"
printf "%-6s %-7s %6s %10s %10s %8s %9s %s\n" size mode jobs busy predicted cyc/job MAC/cyc result
for s in $SIZES; do for m in dense sparse; do
  out=$(sh "$ROOT/scripts/run_gemm.sh" $s $s $s $m)
  jobs=$(echo "$out" | sed -n 's/.*jobs \([0-9]*\)  C at.*/\1/p')
  macs=$(echo "$out" | sed -n 's/^multiply-accumulates \([0-9]*\)/\1/p')
  pred=$(echo "$out" | sed -n 's/^PREDICTED accelerator cycles \([0-9]*\).*/\1/p')
  busy=$(echo "$out" | sed -n 's/.*accel_busy \([0-9]*\).*/\1/p')
  tot=$(echo "$out" | sed -n 's/.*GEMM_CYCLES total \([0-9]*\).*/\1/p')
  ok=$(echo "$out" | sed -n 's/.*reference : \([0-9]*\/[0-9]*\).*/\1/p')
  res=$(echo "$out" | sed -n 's/^GEMM RESULT: \([A-Z]*\).*/\1/p')
  cpj=$(awk -v b="$busy" -v j="$jobs" 'BEGIN{printf "%.1f", b/j}')
  mpc=$(awk -v m="$macs" -v t="$tot" 'BEGIN{printf "%.2f", m/t}')
  echo "$s,$m,$jobs,$macs,$pred,$busy,$tot,$cpj,$mpc,$ok,$res" >> "$CSV"
  printf "%-6s %-7s %6s %10s %10s %8s %9s %s\n" ${s}^3 $m $jobs $busy $pred $cpj $mpc "$res $ok"
done; done
echo "csv: results/gemm_sweep$SFX.csv"
