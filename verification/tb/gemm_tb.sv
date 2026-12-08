//==============================================================================
// gemm_tb : large matrix multiply on NeuroCore (CPU program + accelerator)
//   Inputs from compiler/gemm/gemm.py (run directory):
//     mem files/instruction_memory.mem  RISC-V program (streams every job through
//                                       descriptor-table entry 0)
//     gemm_shm.mem     shared-memory image (A and B tiles)
//     gemm_expect.mem  reference C tiles, one word per line, in memory order
//   +C_OFF=<byte offset of C>  +NWORDS=<words of C>
//   Checks every word of C against the reference; reports cycles.
//==============================================================================
`timescale 1ns/1ps
module gemm_tb;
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

    localparam integer GO_WORD = 'h1FC / 4, MAXW = 32768;
    integer C_OFF, NWORDS, i, bad = 0, jobs = 0, tmo;
    reg [31:0] expect_w [0:MAXW-1];
    integer cyc = 0, busy = 0;
    always @(posedge clk) if (!rst) begin
        cyc <= cyc + 1;
        if (!dut.accel_idle) busy <= busy + 1;
        if (dut.u_accelerator_top.launch) jobs <= jobs + 1;
    end
    function automatic [31:0] shm_word(input integer off);
        shm_word = {dut.u_accelerator_top.u_scheduler_engine.u_shared_memory.memory[off + 3],
                    dut.u_accelerator_top.u_scheduler_engine.u_shared_memory.memory[off + 2],
                    dut.u_accelerator_top.u_scheduler_engine.u_shared_memory.memory[off + 1],
                    dut.u_accelerator_top.u_scheduler_engine.u_shared_memory.memory[off]};
    endfunction

    initial begin
        if (!$value$plusargs("C_OFF=%d", C_OFF)) C_OFF = 0;
        if (!$value$plusargs("NWORDS=%d", NWORDS)) NWORDS = 0;
        tmo = 4000 * NWORDS + 100000;
        $readmemh("gemm_expect.mem", expect_w);
        #1 $readmemh("gemm_shm.mem", dut.u_accelerator_top.u_scheduler_engine.u_shared_memory.memory);
        dut.dmem.mem[GO_WORD] = 32'd0;
        repeat (4) @(posedge clk); rst = 1'b0;
        @(posedge clk); dut.dmem.mem[GO_WORD] = 32'd1;      // go
        fork
            wait (dut.rf.regs[31] == 32'd1);
            begin repeat (tmo) @(posedge clk); $display("  [FAIL] TIMEOUT pc=%08h", dbg_pc); bad = bad + 1; end
        join_any
        disable fork;
        repeat (4) @(posedge clk);
        for (i = 0; i < NWORDS; i = i + 1)
            if (shm_word(C_OFF + 4 * i) !== expect_w[i]) begin
                bad = bad + 1;
                if (bad <= 5) $display("  [FAIL] C word %0d got %08h expected %08h", i, shm_word(C_OFF + 4 * i), expect_w[i]);
            end
        $display("  C words matching the reference : %0d/%0d", NWORDS - bad, NWORDS);
        $display("  GEMM_CYCLES total %0d  jobs %0d  accel_busy %0d (%0d%%)  per_job %0d",
                 cyc, jobs, busy, (100 * busy) / cyc, busy / (jobs > 0 ? jobs : 1));
        if (bad == 0) $display("GEMM RESULT: PASS"); else $display("GEMM RESULT: FAIL");
        $finish;
    end
endmodule
