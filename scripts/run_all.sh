#!/bin/sh
# Full NeuroCore regression with negative controls. Prints one line per check.
#   sh scripts/run_all.sh [SWEEP_SEEDS=50]
# A negative control re-runs a test with one fix compiled out (-DNO_...);
# it is EXPECTED to fail -- that proves the test can see the bug.
# Full logs: results/  (per-test logs) and results/run_all.txt (this summary)
ROOT=$(cd "$(dirname "$0")/.." && pwd); cd "$ROOT" || exit 1
SEEDS=${1:-50}
mkdir -p results; OUT=results/run_all.txt; : > "$OUT"
ok=0; bad=0
say() { printf '%-58s %s\n' "$1" "$2" | tee -a "$OUT"; }
check() {   # check <label> <expect PASS|FAIL> <got PASS|FAIL> [note]
  if [ "$2" = "$3" ]; then ok=$((ok+1)); say "$1" "ok ($3${4:+, $4})"
  else bad=$((bad+1)); say "$1" "MISMATCH: expected $2, got $3${4:+ ($4)}"; fi
}
t0=$(date +%s)

# 0. accelerator unit + integration testbenches (out-of-date ones are in verification/stale/)
unit() {   # unit <tb_module> <regex only a passing run prints>
  sh scripts/run_tb.sh "$1" >/dev/null 2>&1
  if grep -qE "$2" "results/$1.log" && ! grep -qE "\[FAIL\]|^FAIL|TIMEOUT|error:" "results/$1.log"
  then r=PASS; else r=FAIL; fi
  check "unit: $1" PASS "$r"
}
unit mac_unit_tb                          "OVERALL RESULT : PASS"
unit metadata_decoder_tb                  "Metadata Decoder Test PASSED"
unit scratchpad_tb                        "All Executed Tests PASSED"
unit scratchpad_controller_tb             "SCRATCHPAD CONTROLLER TEST PASSED"
unit scratchpad_sparse_tb                 "SCRATCHPAD SPARSE TEST COMPLETE"
unit scratchpad_controller_integration_tb "OVERALL RESULT : PASS"
unit tile_walker_tb                       "OVERALL RESULT : PASS"
unit compute_controller_tb                "OVERALL RESULT : PASS"
unit compute_controller_pipelined_tb      "COMPUTE CONTROLLER \(50 seeds.*PASS"
unit sparse_compute_controller_tb         "SPARSE COMPUTE CONTROLLER TEST PASSED"
unit sparse_datapath_wrapper_tb           "SPARSE DATAPATH WRAPPER TEST COMPLETE"

# 1. directed hazard tests T1-T4
n=$(sh scripts/run_directed.sh 2>&1 | grep -c "TEST [0-9] : PASS")
check "T1-T4 directed hazard tests ($n/4 pass)" PASS "$([ "$n" = 4 ] && echo PASS || echo FAIL)"

# 1b. T5: 64-bit result read back as two 32-bit halves (int32-overflowing element)
r=$(sh scripts/run_hiword_check.sh 2>&1 | grep -q "TEST 5 : PASS" && echo PASS || echo FAIL)
check "T5 64-bit result high/low word read" PASS "$r"

# 2. T7 distance-3 RAW, and its negative control
r=$(sh scripts/run_rawd3.sh 2>&1 | grep -o "T7 RESULT: [A-Z]*" | awk '{print $3}')
check "T7 distance-3 RAW" PASS "${r:-FAIL}"
r=$(DEFS="-DNO_RF_BYPASS" sh scripts/run_rawd3.sh 2>&1 | grep -o "T7 RESULT: [A-Z]*" | awk '{print $3}')
check "  neg. control: no register-file bypass" FAIL "${r:-PASS}"

# 3. T6 CPU-authored descriptors, and two negative controls
s=$(TAGSUFFIX=_ok sh scripts/run_swdesc.sh 2>&1)
n=$(echo "$s" | grep -c "T6 RESULT: PASS")
check "T6 CPU-authored descriptors ($n/7 pass)" PASS "$([ "$n" = 7 ] && echo PASS || echo FAIL)"
s=$(TAGSUFFIX=_nofwd DEFS="-DNO_STORE_FWD_FIX" sh scripts/run_swdesc.sh 2>&1)
r=$(echo "$s" | grep "^t6b" | grep -q "T6 RESULT: PASS" && echo PASS || echo FAIL)
check "  neg. control: no store-data forwarding (t6b)" FAIL "$r"
s=$(TAGSUFFIX=_noguard DEFS="-DNO_DESC_STORE_GUARD" sh scripts/run_swdesc.sh 2>&1)
n=$(echo "$s" | grep -E "^t6c[1245]" | grep -c "FAIL")
check "  neg. control: no store guard (t6c1/2/4/5)" FAIL "$([ "$n" = 4 ] && echo FAIL || echo PASS)" "$n/4 fail"

# 4. multi-job descriptor addressing
for args in "32 1" "64 7 +IDENT"; do
  s=$(sh scripts/run_multijob.sh $args 2>&1)
  r=$(echo "$s" | grep -q "MULTIJOB: PASS" && echo "$s" | grep -q "MEM_OOB beats: 0" && echo PASS || echo FAIL)
  check "multijob ($args)" PASS "$r"
done

# 5. full CPU + accelerator system test, and accelerator-level equivalence test
sh scripts/run_tb.sh riscv_pipeline_tb >/dev/null 2>&1
cyc=$(grep -o "total cycles: *[0-9]*" results/riscv_pipeline_tb.log | grep -o "[0-9]*$")
r=$(grep -q "TOP-TO-BOTTOM RUN : PASS" results/riscv_pipeline_tb.log && echo PASS || echo FAIL)
check "riscv_pipeline_tb (H1-H9)" PASS "$r" "total cycles ${cyc:-?}"
sh scripts/run_tb.sh accelerator_top_tb >/dev/null 2>&1
r=$(grep -q "RESEARCH RUN : PASS" results/accelerator_top_tb.log && echo PASS || echo FAIL)
check "accelerator_top_tb (sparse, dense, equivalence)" PASS "$r"

# 5b. result write-back + layer chaining (FLAG_WRITEBACK), 5 seeds, and its negative control
n=0
for sd in 1 2 3 4 5; do
  sh scripts/run_tb.sh writeback_tb +SEED=$sd >/dev/null 2>&1
  grep -q "WRITEBACK: PASS" results/writeback_tb.log && n=$((n+1))
done
check "write-back + chaining, dense and sparse ($n/5 seeds)" PASS "$([ "$n" = 5 ] && echo PASS || echo FAIL)"
DEFS="-DNO_WRITEBACK" sh scripts/run_tb.sh writeback_tb >/dev/null 2>&1
r=$(grep -q "WRITEBACK: PASS" results/writeback_tb.log && echo PASS || echo FAIL)
check "  neg. control: write-back disabled" FAIL "$r"
# 5b'. K-tile accumulation (FLAG_ACCUMULATE: dst += A x B), mixed dense/sparse tiles
n=0
for sd in 1 2 3 4 5; do
  sh scripts/run_tb.sh accumulate_tb +SEED=$sd >/dev/null 2>&1
  grep -q "ACCUMULATE: PASS" results/accumulate_tb.log && n=$((n+1))
done
check "K-tile accumulate, dense+sparse tiles ($n/5 seeds)" PASS "$([ "$n" = 5 ] && echo PASS || echo FAIL)"
DEFS="-DNO_ACCUMULATE" sh scripts/run_tb.sh accumulate_tb >/dev/null 2>&1
r=$(grep -q "ACCUMULATE: PASS" results/accumulate_tb.log && echo PASS || echo FAIL)
check "  neg. control: accumulate disabled" FAIL "$r"
# 5b''. fused ReLU at write-back (FLAG_RELU_ENABLE), single jobs and a 4-tile layer
n=0
for sd in 1 2 3 4 5; do
  sh scripts/run_tb.sh relu_tb +SEED=$sd >/dev/null 2>&1
  grep -q "RELU: PASS" results/relu_tb.log && n=$((n+1))
done
check "fused ReLU, single jobs + 4-tile layer ($n/5 seeds)" PASS "$([ "$n" = 5 ] && echo PASS || echo FAIL)"
DEFS="-DNO_RELU" sh scripts/run_tb.sh relu_tb >/dev/null 2>&1
r=$(grep -q "RELU: PASS" results/relu_tb.log && echo PASS || echo FAIL)
check "  neg. control: ReLU disabled" FAIL "$r"

# 5c. CPU window onto the shared accelerator memory, and its negative control
s=$(TAGSUFFIX=_ok sh scripts/run_shm.sh 2>&1)
n=$(echo "$s" | grep -c "SHM RESULT: PASS")
check "shared-memory window + job queue: LW/SW, hazards ($n/7 pass)" PASS "$([ "$n" = 7 ] && echo PASS || echo FAIL)"
s=$(TAGSUFFIX=_noguard DEFS="-DNO_SHM_GUARD" TESTS="haz_sw haz_lw haz_lw_known" sh scripts/run_shm.sh 2>&1)
n=$(echo "$s" | grep -E "^haz_" | grep -c "FAIL")
check "  neg. control: no window guard (haz_sw/lw/lw_known)" FAIL "$([ "$n" = 3 ] && echo FAIL || echo PASS)" "$n/3 fail"
s=$(TAGSUFFIX=_noqstall DEFS="-DNO_QUEUE_FULL_STALL" TESTS="queue3" sh scripts/run_shm.sh 2>&1)
r=$(echo "$s" | grep -q "SHM RESULT: PASS" && echo PASS || echo FAIL)
check "  neg. control: START not stalled on a full queue" FAIL "$r"
s=$(TAGSUFFIX=_noqdesc DEFS="-DNO_QDESC_GUARD" TESTS="haz_qdesc" sh scripts/run_shm.sh 2>&1)
r=$(echo "$s" | grep -q "SHM RESULT: PASS" && echo PASS || echo FAIL)
check "  neg. control: store to a queued job's descriptor not held" FAIL "$r"

# 5c'. job queue + background write-back: back-to-back pairs, 5 seeds, and its negative control
n=0
for sd in 1 2 3 4 5; do
  sh scripts/run_tb.sh overlap_tb +SEED=$sd >/dev/null 2>&1
  grep -q "OVERLAP: PASS" results/overlap_tb.log && n=$((n+1))
done
check "job queue + background write-back, pairs ($n/5 seeds)" PASS "$([ "$n" = 5 ] && echo PASS || echo FAIL)"
DEFS="-DNO_WB_RAW_GUARD" sh scripts/run_tb.sh overlap_tb >/dev/null 2>&1
r=$(grep -q "OVERLAP: PASS" results/overlap_tb.log && echo PASS || echo FAIL)
check "  neg. control: no read-after-write-back guard" FAIL "$r"
DEFS="-DSINGLE_OPERAND_BUFFER" sh scripts/run_tb.sh overlap_tb >/dev/null 2>&1
r=$(grep -q "OVERLAP: PASS" results/overlap_tb.log && echo PASS || echo FAIL)
check "  neg. control: single operand buffer (no load/compute overlap)" FAIL "$r"

# 5c''. activation (srcB) reuse: 48-job mixed stream + invalidation by write-back and by CPU store, 5 seeds
n=0
for sd in 1 2 3 4 5; do
  sh scripts/run_tb.sh reuse_tb +SEED=$sd >/dev/null 2>&1
  grep -q "REUSE: PASS" results/reuse_tb.log && n=$((n+1))
done
check "activation reuse: stream + invalidation ($n/5 seeds)" PASS "$([ "$n" = 5 ] && echo PASS || echo FAIL)" "$(grep -o 'B reused by [0-9]* jobs' results/reuse_tb.log)"
DEFS="-DNO_REUSE_INVALIDATE" sh scripts/run_tb.sh reuse_tb >/dev/null 2>&1
r=$(grep -q "REUSE: PASS" results/reuse_tb.log && echo PASS || echo FAIL)
check "  neg. control: reuse tags never invalidated" FAIL "$r"
DEFS="-DREUSE_WRONG_TARGET" sh scripts/run_tb.sh reuse_tb >/dev/null 2>&1
r=$(grep -q "REUSE: PASS" results/reuse_tb.log && echo PASS || echo FAIL)
check "  neg. control: B loaded into the computing job's buffer" FAIL "$r"
# descriptor prefetch: the queued job's descriptor is read while the previous job runs
DEFS="-DPREFETCH_WRONG_INDEX" sh scripts/run_tb.sh overlap_tb >/dev/null 2>&1
r=$(grep -q "OVERLAP: PASS" results/overlap_tb.log && echo PASS || echo FAIL)
check "  neg. control: prefetch reads the running job's descriptor" FAIL "$r"

# 5d. RV32I integer ALU + branches vs a reference model (argmax + 50 random programs)
s=$(TAGSUFFIX=_ok sh scripts/run_isa.sh 50 2>&1)
r=$(echo "$s" | grep -q "isa: 51 passed, 0 failed" && echo PASS || echo FAIL)
check "RV32I ALU + branches vs reference (argmax + 50 random)" PASS "$r"
s=$(TAGSUFFIX=_noalu DEFS="-DNO_ALU_FUNCT3" sh scripts/run_isa.sh 10 2>&1)
r=$(echo "$s" | grep -q " 0 passed" && echo FAIL || echo PASS)
check "  neg. control: ALU funct3 ignored (all adds)" FAIL "$r"
s=$(TAGSUFFIX=_nobr DEFS="-DNO_BRANCH_FUNCT3" sh scripts/run_isa.sh 10 2>&1)
r=$(echo "$s" | grep -q " 0 passed" && echo FAIL || echo PASS)
check "  neg. control: branch funct3 ignored (all BEQ)" FAIL "$r"

# 5e. digit classifier end to end (compiler -> CPU program + 40 descriptors/batch), 16 images
s=$(sh scripts/run_nn.sh compiler/models/model_tau0.85.json 2 2>&1)
r=$(echo "$s" | grep -q "NN RESULT: PASS" && echo PASS || echo FAIL)
check "digits MLP on chip, 16 images bit-exact vs reference" PASS "$r"
s=$(DEFS="-DNO_RELU" sh scripts/run_nn.sh compiler/models/model_tau0.85.json 2 2>&1)
r=$(echo "$s" | grep -q "NN RESULT: PASS" && echo PASS || echo FAIL)
check "  neg. control: digits MLP with ReLU disabled" FAIL "$r"

# 5f. Fashion-MNIST model (108 jobs/batch, streamed images, packed predictions), 16 images
s=$(sh scripts/run_fashion.sh compiler/models/fashion_accuracy_081.json 2 2>&1)
r=$(echo "$s" | grep -q "NN RESULT: PASS" && echo PASS || echo FAIL)
check "Fashion-MNIST on chip, 16 images bit-exact vs reference" PASS "$r"

# cycle-budget compiler output: chip cycles must equal the prediction and fit the budget (5000/image)
s=$(sh scripts/run_fashion.sh compiler/models/fashion_budget_accuracy_5000.json 2 2>&1)
pred=$(echo "$s" | sed -n 's/^PREDICTED accelerator cycles \([0-9]*\).*/\1/p')
busy=$(echo "$s" | sed -n 's/.*accel_busy \([0-9]*\).*/\1/p')
r=FAIL; echo "$s" | grep -q "NN RESULT: PASS" && [ -n "$busy" ] && [ "$busy" = "$pred" ] && [ "$busy" -le 80000 ] && r=PASS
check "cycle budget 5000/image: chip = model, within budget" PASS "$r" "busy $busy, predicted $pred, budget 80000"

# Large matrix multiply: all jobs streamed through ONE descriptor-table entry by the CPU.
# Every word of C bit-exact, and the accelerator-busy cycles must equal the model.
gemm_check() {   # gemm_check <label> <defs> <size> <mode>
  out=$(DEFS="$2" sh scripts/run_gemm.sh $3 $3 $3 $4 2>&1)
  pred=$(echo "$out" | sed -n 's/^PREDICTED accelerator cycles \([0-9]*\).*/\1/p')
  busy=$(echo "$out" | sed -n 's/.*accel_busy \([0-9]*\).*/\1/p')
  r=$(echo "$out" | grep -q "GEMM RESULT: PASS" && [ "$pred" = "$busy" ] && echo PASS || echo FAIL)
  check "$1" PASS "$r" "busy $busy, predicted $pred"
}
gemm_check "matrix multiply 32^3 2:4 (64 jobs, 1 entry): bit-exact, chip = model" "" 32 sparse
gemm_check "8 lanes: matrix multiply 64^3 dense (512 jobs): bit-exact, chip = model" "-DWIDE_MAC" 64 dense
# Streaming through one entry needs the descriptor-store guards: without both of them
# (or without the queued-job guard when there is no prefetch to cover it) C is wrong.
r=$(DEFS="-DNO_QDESC_GUARD -DNO_DESC_STORE_GUARD" sh scripts/run_gemm.sh 32 32 32 sparse 2>&1 | grep -q "GEMM RESULT: PASS" && echo PASS || echo FAIL)
check "  neg. control: matrix multiply, no descriptor-store guards" FAIL "$r"
r=$(DEFS="-DNO_QDESC_GUARD -DNO_DESC_PREFETCH" sh scripts/run_gemm.sh 32 32 32 sparse 2>&1 | grep -q "GEMM RESULT: PASS" && echo PASS || echo FAIL)
check "  neg. control: matrix multiply, no queued-descriptor guard, no prefetch" FAIL "$r"

# 8 MAC lanes per subsystem (-DWIDE_MAC, a separate build: the default stays 1 lane).
# Same functional checks; cycles must equal the pipeline model's 8-lane prediction.
W="-DWIDE_MAC"
for tb in accelerator_top_tb writeback_tb accumulate_tb relu_tb overlap_tb reuse_tb; do
  DEFS="$W" sh scripts/run_tb.sh $tb >/dev/null 2>&1
  r=$(grep -qE "RESEARCH RUN : PASS|: PASS$|RESULT: PASS" results/$tb.log && ! grep -qE "\[FAIL\]|TIMEOUT|error:|overwritten before" results/$tb.log && echo PASS || echo FAIL)
  check "8 lanes: $tb" PASS "$r"
done
DEFS="$W -DNO_WB_RAW_GUARD" sh scripts/run_tb.sh overlap_tb >/dev/null 2>&1
r=$(grep -q "OVERLAP: PASS" results/overlap_tb.log && echo PASS || echo FAIL)
check "  neg. control: 8 lanes, no read-after-write-back guard" FAIL "$r"
for m in compiler/models/model_tau0.85.json:run_nn compiler/models/fashion_accuracy_081.json:run_fashion; do
  s=$(DEFS="$W" sh scripts/${m#*:}.sh ${m%%:*} 2 2>&1)
  pred=$(echo "$s" | sed -n 's/^PREDICTED accelerator cycles \([0-9]*\).*/\1/p')
  busy=$(echo "$s" | sed -n 's/.*accel_busy \([0-9]*\).*/\1/p')
  r=FAIL; echo "$s" | grep -q "NN RESULT: PASS" && [ -n "$busy" ] && [ "$busy" = "$pred" ] && r=PASS
  check "8 lanes: $(basename ${m%%:*} .json), bit-exact, chip = model" PASS "$r" "busy $busy"
done

# 5g. job phase profile: DMA throughput (scratchpad takes one 64-bit beat per cycle)
sh scripts/run_tb.sh profile_tb >/dev/null 2>&1
r=$(grep -q "PROFILE RESULT: PASS" results/profile_tb.log && echo PASS || echo FAIL)
check "DMA < 2 cycles/beat; compute start-up <= 8 cycles" PASS "$r"
DEFS="-DSPAD_SERIAL_WRITE" sh scripts/run_tb.sh profile_tb >/dev/null 2>&1
r=$(grep -q "PROFILE RESULT: PASS" results/profile_tb.log && echo PASS || echo FAIL)
check "  neg. control: serial scratchpad write (3 cycles/beat)" FAIL "$r"
DEFS="-DSPARSE_READBACK" sh scripts/run_tb.sh profile_tb >/dev/null 2>&1
r=$(grep -q "PROFILE RESULT: PASS" results/profile_tb.log && echo PASS || echo FAIL)
check "  neg. control: 2:4 operands copied after the DMA (69 cycles)" FAIL "$r"

# 6. random-matrix sweep through the full system
if [ "$SEEDS" -gt 0 ]; then
  sh scripts/run_random_sweep.sh "$SEEDS" >/dev/null 2>&1
  line=$(head -1 results/sweep/summary.log 2>/dev/null)
  r=$(echo "$line" | grep -q " 0 failed" && echo PASS || echo FAIL)
  check "random sweep ($SEEDS seeds)" PASS "$r" "$line"
fi

say "----" ""
say "checks as expected: $ok   mismatches: $bad   ($(( $(date +%s) - t0 ))s)" ""
[ "$bad" = 0 ]
