//==============================================================================
// shm_tb : the CPU's window onto the shared accelerator memory (0x1000_0000+)
//   +TEST=read_fmac | read_lw | haz_sw | haz_lw | haz_lw_known | queue3 | haz_qdesc   (program from gen_shm_progs.py)
//   Descriptor 0: sparse job (window 0 operands). Descriptor 1: same job with
//   FLAG_WRITEBACK, result written to 0x1000_0400.
//   Golden: gold_arrays.svh (same sparse result as riscv_pipeline_tb).
//   Negative control: -DNO_SHM_GUARD -> the three haz_* tests must FAIL.
//==============================================================================
`timescale 1ns/1ps
module shm_tb;
    localparam time CLK_PERIOD = 10ns;
    reg clk = 1'b0, rst = 1'b1;
    always #(CLK_PERIOD/2) clk = ~clk;

    reg desc_we = 1'b0; reg [6:0] desc_idx = 0; reg [2:0] desc_word_off = 0; reg [31:0] desc_wdata = 0;
    wire mmul_busy, mmul_done, dbg_accel_busy;
    wire [31:0] dbg_pc, dbg_instr, dbg_alu, dbg_dmem_load;
    wire [31:0] r1, r2, r3, r4, r5, r6, r7, r8, r9;

    riscv_pipeline dut (
        .clk(clk), .rst(rst), .mmul_busy(mmul_busy), .mmul_done(mmul_done),
        .dbg_pc(dbg_pc), .dbg_instr(dbg_instr), .dbg_alu(dbg_alu), .dbg_dmem_load(dbg_dmem_load),
        .dbg_r1(r1), .dbg_r2(r2), .dbg_r3(r3), .dbg_r4(r4), .dbg_r5(r5), .dbg_r6(r6), .dbg_r7(r7),
        .dbg_r8(r8), .dbg_r9(r9), .dbg_accel_busy(dbg_accel_busy),
        .desc_we(desc_we), .desc_idx(desc_idx), .desc_word_off(desc_word_off), .desc_wdata(desc_wdata));

    reg signed [63:0] exp_sp [0:63];
    reg signed [63:0] exp_de [0:63];
`include "gold_arrays.svh"

    task automatic wword(input [6:0] idx, input [2:0] off, input [31:0] d);
        begin @(posedge clk); desc_we <= 1; desc_idx <= idx; desc_word_off <= off; desc_wdata <= d;
              @(posedge clk); desc_we <= 0; end
    endtask
    task automatic load_sparse_desc(input [6:0] idx, input [7:0] flags);
        begin
            wword(idx, 0, 32'h1000_0000); wword(idx, 1, 32'h1000_0100); wword(idx, 2, 32'h1000_0200);
            wword(idx, 3, 32'h1000_0400); wword(idx, 4, {16'd8, 16'd8}); wword(idx, 5, {16'd8, 16'd32});
            wword(idx, 6, {16'd32, 16'd32}); wword(idx, 7, {16'd0, 8'd4, flags});
        end
    endtask

    // ---------------------------------------------------------------- monitors
        integer cyc = 0, t_run = -1, t_end = -1, n20 = 0, errs = 0;
    integer n_run = 0, n_done = 0, lost = 0, t_run3 = -1, t_done1 = -1, t_run2 = -1, n_launch = 0, t_launch2 = -1;
    reg signed [31:0] got20 [0:63];
    always @(posedge clk) if (!rst) begin
        cyc <= cyc + 1;
                if (dut.accelerator_run && t_run < 0) t_run = cyc;
        if (dut.accelerator_run) begin
            n_run = n_run + 1;
            if (n_run == 2) t_run2 = cyc;
            if (n_run == 3) t_run3 = cyc;
            if (dut.accel_full) lost = lost + 1;      // queue already full: this job is dropped
        end
                if (dut.accelerator_all_done) begin n_done = n_done + 1; if (n_done == 1) t_done1 = cyc; end
        if (dut.u_accelerator_top.launch) begin n_launch = n_launch + 1; if (n_launch == 2) t_launch2 = cyc; end
        if (dut.wb_we && dut.wb_rd == 5'd20 && n20 < 64) begin got20[n20] = dut.wb_data; n20 = n20 + 1; end
        if (dut.wb_we && dut.wb_rd == 5'd31 && t_end < 0) t_end = cyc;
    end

    task automatic chk(input [511:0] what, input signed [31:0] got, input signed [31:0] exp);
        begin
            if (got !== exp) begin errs = errs + 1; $display("  [FAIL] %0s got %0d exp %0d", what, got, exp); end
            else $display("  [ OK ] %0s = %0d", what, got);
        end
    endtask

        function [31:0] shm_word(input integer off);
        shm_word = {dut.u_accelerator_top.u_scheduler_engine.u_shared_memory.memory[off + 3],
                    dut.u_accelerator_top.u_scheduler_engine.u_shared_memory.memory[off + 2],
                    dut.u_accelerator_top.u_scheduler_engine.u_shared_memory.memory[off + 1],
                    dut.u_accelerator_top.u_scheduler_engine.u_shared_memory.memory[off]};
    endfunction
    reg [8*16-1:0] test;
    integer i, bad;
    initial begin
        if (!$value$plusargs("TEST=%s", test)) test = "read_lw";
        repeat (4) @(posedge clk); rst = 1'b0;
        load_sparse_desc(0, 8'h01);          // sparse
        load_sparse_desc(1, 8'h41);          // sparse + FLAG_WRITEBACK
        fork
            begin wait (dut.rf.regs[31] == 32'd1); end
            begin repeat (30000) @(posedge clk); $display("  [FAIL] TIMEOUT pc=%08h", dbg_pc); errs = errs + 1; end
        join_any
        disable fork;
        repeat (8) @(posedge clk);
        $display("---- shm_tb %0s ----", test);
`ifdef NO_SHM_GUARD
        $display("  (negative-control build: -DNO_SHM_GUARD)");
`endif
        if (test == "read_fmac" || test == "read_lw") begin
            bad = 0;
            for (i = 0; i < 64; i = i + 1)
                if (got20[i] !== exp_sp[i][31:0]) begin
                    bad = bad + 1; if (bad <= 3) $display("  [FAIL] C[%0d] got %0d exp %0d", i, got20[i], exp_sp[i]);
                end
            errs = errs + bad + (n20 != 64);
            $display("  %0d/64 results correct (%0d reads seen)", 64 - bad, n20);
            $display("  READOUT_CYCLES %0d  (first START to end of program)", t_end - t_run);
                end else if (test == "queue3") begin
            bad = 0;
            for (i = 0; i < 64; i = i + 1)
                if (got20[i] !== exp_sp[i][31:0]) bad = bad + 1;
            chk("results read back after three jobs (of 64)", 64 - bad, 64);
            chk("START pulses reaching the accelerator", n_run, 3);
            chk("jobs completed (all_done pulses)", n_done, 3);
            chk("STARTs lost to a full queue", lost, 0);
            chk("2nd START queued while job 1 runs (1 = yes)", (t_run2 < t_done1), 1);
                        chk("3rd START held until the queue freed (1 = yes)", (t_run3 >= t_launch2 && t_run3 > t_run2 + 100), 1);
            $display("  READOUT_CYCLES %0d  (first START to end of program)", t_end - t_run);
                end else if (test == "haz_qdesc") begin
            bad = 0;
            for (i = 0; i < 64; i = i + 1)
                if (shm_word('h800 + 4 * i) !== 32'h0) bad = bad + 1;
            chk("result at the old dst (C[0])", shm_word('h400), exp_sp[0]);
            chk("words written at the new dst (must be 0)", bad, 0);
            chk("jobs completed", n_done, 2);
            chk("descriptor 1 dst after the program", dut.u_accelerator_top.u_descriptor_memory.mem[1*8 + 3], 32'h1000_0800);
        end else if (test == "haz_sw") begin
            for (i = 0; i < 8; i = i + 1) chk("row 0 result unaffected by the store", dut.rf.regs[20 + i], exp_sp[i]);
            chk("the store still happened (after the job)",
                {dut.u_accelerator_top.u_scheduler_engine.u_shared_memory.memory[3],
                 dut.u_accelerator_top.u_scheduler_engine.u_shared_memory.memory[2],
                 dut.u_accelerator_top.u_scheduler_engine.u_shared_memory.memory[1],
                 dut.u_accelerator_top.u_scheduler_engine.u_shared_memory.memory[0]}, 32'h7FF);
        end else begin
            chk("LW of C[0] right after START", dut.rf.regs[20], exp_sp[0]);
            chk("LW of C[1] right after START", dut.rf.regs[21], exp_sp[1]);
        end
        if (errs == 0) $display("SHM RESULT: PASS"); else $display("SHM RESULT: FAIL (%0d)", errs);
        $finish;
    end
endmodule
