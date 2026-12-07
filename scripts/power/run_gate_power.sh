#!/bin/sh
# Gate-level activity + OpenSTA power for accelerator_top (Nangate45, 100 MHz).
#   1) sh scripts/synth_nangate.sh accelerator_top 10          (writes results/synth/accelerator_top/netlist.v)
#   2) sh scripts/power/run_gate_power.sh                       (dense and 2:4)
# For the 8-lane build: synthesise with SYN_DEFS="-D WIDE_MAC", then DEFS="-DWIDE_MAC" sh scripts/power/run_gate_power.sh
# Needs verilator (5.x), python3, OpenSTA as `sta` (or STA=...), LIB as for synthesis.
# The Verilator build of the netlist takes ~20-40 min and ~4 GB RAM (one compile job).
# Not counted: shared memory and descriptor table (behavioural models, no cells), clock tree (pre-CTS), wire parasitics.
set -e
ROOT=$(cd "$(dirname "$0")/../.." && pwd); S=$ROOT/results/synth/accelerator_top
LIB=$(realpath "${LIB:-$HOME/eda_libs/NangateOpenCellLibrary_typical.lib}"); STA=${STA:-sta}
W=$ROOT/build/power; mkdir -p $W
python3 $ROOT/scripts/power/lib2v.py $LIB > $W/cells.v
# simulation copy: MEM_BASE is a body parameter of the memory model (same value as its default)
sed 's/^ *\.MEM_BASE([^)]*),\{0,1\}$//' $S/netlist.v > $W/netlist_sim.v
# OpenSTA copy: no parameter overrides on the two behavioural black boxes
python3 - $S/netlist.v $W/netlist_sta.v <<'PY'
import re, sys
s = open(sys.argv[1]).read()
open(sys.argv[2], "w").write(re.sub(r"(descriptor_memory|main_memory_model)\s*#\((?:[^()]|\([^()]*\))*\)\s*", r"\1 ", s))
PY
PKGS=$(find $ROOT/src -name '*_pkg.sv' | sort)
cd $W
if [ ! -x obj_dir/pt ] || [ $S/netlist.v -nt obj_dir/pt ]; then
  rm -rf obj_dir
  verilator --cc --exe --main --timing --trace --trace-underscore -j 1 -Wno-fatal -Wno-lint -Wno-style -Wno-MULTIDRIVEN \
    -DGATE $DEFS -I$ROOT/src -I$ROOT/verification/tb --top-module power_tb -O1 -o pt \
    $PKGS $ROOT/src/main_memory_model.sv $ROOT/src/descriptor_memory.sv cells.v netlist_sim.v \
    $ROOT/verification/tb/power_tb.sv > build.log 2>&1 || { tail -20 build.log; exit 1; }
  make -C obj_dir -f Vpower_tb.mk VM_PARALLEL_BUILDS=1 -j 1 >> build.log 2>&1 || { tail -20 build.log; exit 1; }
fi
mkdir -p "mem files"; cp "$ROOT/mem files"/*.mem "mem files"/ 2>/dev/null || true; cp "$ROOT/mem files"/*.mem . 2>/dev/null || true
for MODE in dense sparse; do
  P=""; [ $MODE = sparse ] && P=+SPARSE
  obj_dir/pt $P +VCD=$W/act_$MODE.vcd | grep POWER_WINDOW | tee $W/window_$MODE.txt
  SCOPE=power_tb/dut; grep -q "scope module TOP " $W/act_$MODE.vcd && SCOPE=TOP/power_tb/dut
  cat > p_$MODE.tcl <<TCL
read_liberty $LIB
read_verilog $W/netlist_sta.v
link_design accelerator_top
create_clock -name clk -period 10 [get_ports clk]
read_vcd -scope $SCOPE $W/act_$MODE.vcd
report_activity_annotation
report_power -digits 6
TCL
  $STA -no_splash -exit p_$MODE.tcl 2>&1 | grep -v "^Warning" > power_$MODE.rpt
  echo "== $MODE"; grep -E "^(unannotated|Sequential|Combinational|Total) " power_$MODE.rpt
  rm -f $W/act_$MODE.vcd
done
