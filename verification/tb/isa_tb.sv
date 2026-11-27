//==============================================================================
// isa_tb : RV32I integer ALU + branches on the pipeline vs a reference model
//   Program: "mem files/instruction_memory.mem"; golden x0..x31: exp.mem, both
//   from scripts/gen_isa_progs.py (its ISS is the reference).
//   Runs until x31 = 1, then compares all 32 registers.
//   Negative controls: -DNO_ALU_FUNCT3 (every OP/OP-IMM is an add) and
//   -DNO_BRANCH_FUNCT3 (every branch is a BEQ) -> must FAIL.
//==============================================================================
`timescale 1ns/1ps
module isa_tb;
    localparam time CLK_PERIOD = 10ns;
    reg clk = 1'b0, rst = 1'b1;
    always #(CLK_PERIOD/2) clk = ~clk;

    wire mmul_busy, mmul_done, dbg_accel_busy;
    wire [31:0] dbg_pc, dbg_instr, dbg_alu, dbg_dmem_load;
    wire [31:0] r1, r2, r3, r4, r5, r6, r7, r8, r9;

    riscv_pipeline dut (
        .clk(clk), .rst(rst), .mmul_busy(mmul_busy), .mmul_done(mmul_done),
        .dbg_pc(dbg_pc), .dbg_instr(dbg_instr), .dbg_alu(dbg_alu), .dbg_dmem_load(dbg_dmem_load),
        .dbg_r1(r1), .dbg_r2(r2), .dbg_r3(r3), .dbg_r4(r4), .dbg_r5(r5), .dbg_r6(r6), .dbg_r7(r7),
        .dbg_r8(r8), .dbg_r9(r9), .dbg_accel_busy(dbg_accel_busy),
        .desc_we(1'b0), .desc_idx(7'd0), .desc_word_off(3'd0), .desc_wdata(32'd0));

    reg [31:0] exp [0:31];
    integer cyc = 0, i, bad = 0, ninstr = 0;
    always @(posedge clk) if (!rst) cyc <= cyc + 1;
`ifdef ISA_TRACE
    // register writes in commit order, for diffing against the reference model
    always @(posedge clk) if (!rst && dut.wb_we && dut.wb_rd != 5'd0) $display("WB x%0d %08h", dut.wb_rd, dut.wb_data);
`endif

    reg [8*24-1:0] test;
    initial begin
        if (!$value$plusargs("TEST=%s", test)) test = "?";
        $readmemh("exp.mem", exp);
        repeat (4) @(posedge clk); rst = 1'b0;
        fork
            begin wait (dut.rf.regs[31] == 32'd1); end
            begin repeat (100000) @(posedge clk); $display("  [FAIL] TIMEOUT pc=%08h", dbg_pc); bad = bad + 1; end
        join_any
        disable fork;
        repeat (2) @(posedge clk);
`ifdef NO_ALU_FUNCT3
        $display("  (negative-control build: -DNO_ALU_FUNCT3)");
`endif
`ifdef NO_BRANCH_FUNCT3
        $display("  (negative-control build: -DNO_BRANCH_FUNCT3)");
`endif
        for (i = 1; i < 32; i = i + 1)
            if (dut.rf.regs[i] !== exp[i]) begin
                bad = bad + 1;
                if (bad <= 4) $display("  [FAIL] x%0d got %08h exp %08h", i, dut.rf.regs[i], exp[i]);
            end
        $display("  %0s: %0d/31 registers match reference, %0d cycles", test, 31 - bad, cyc);
        if (test == "argmax") $display("  argmax index x13 = %0d (expected 3)", dut.rf.regs[13]);
        if (bad == 0) $display("ISA RESULT: PASS"); else $display("ISA RESULT: FAIL (%0d)", bad);
        $finish;
    end
endmodule
