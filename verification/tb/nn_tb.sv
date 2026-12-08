//==============================================================================
// nn_tb : digit classification on NeuroCore (CPU + accelerator), end to end
//   Inputs from compiler/nncompile.py (run directory):
//     mem files/instruction_memory.mem  RISC-V program
//     nn_shm.mem       shared-memory image (images, weight tiles)
//     nn_desc.mem      40 descriptors, loaded through the descriptor port
//     nn_golden_pred.mem, nn_labels.mem, nn_golden_out_last.mem
//   +NIMG=<n> number of images (multiple of 8).
//   Optional (Fashion-MNIST, compiler/fashion/fcompile.py; defaults = digits):
//     +NDESC=<n> descriptors, +OUT_OFF=<byte offset of the score tiles>,
//     +NCHUNK=<n>: images streamed in chunks nn_chunk_<c>.mem; the CPU clears the
//     go word after each chunk, the TB then loads the next chunk and sets it again.
//     +PACKED: predictions are packed 8 per word (4 bits each) instead of 1 per word.
//   Writes chip_pred.txt: the chip's prediction for every image (for the gallery).
//   Checks: every prediction = the bit-exact reference; the last batch's 10x8
//   output scores = reference; reports accuracy against the labels and cycles.
//==============================================================================
`timescale 1ns/1ps
module nn_tb;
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

    localparam integer MAXIMG = 1024;
    localparam integer PRED_WORD = 'h200 / 4, GO_WORD = 'h1FC / 4;
    integer OUT_OFF, ndesc, nchunk, c, fd;
    reg [31:0] desc [0:1023];
    reg [8*32-1:0] fname;
    reg [31:0] gold [0:MAXIMG-1];
    reg [31:0] lab  [0:MAXIMG-1];
    reg [31:0] gout [0:127];

    integer tmo;
    integer cyc = 0, busy = 0, nimg = 360, i, bad = 0, correct = 0, bad_out = 0;
    always @(posedge clk) if (!rst) begin
        cyc <= cyc + 1;
        if (!dut.accel_idle) busy <= busy + 1;
    end

    reg packed_preds;
    function automatic [31:0] chip_pred(input integer i);
        chip_pred = packed_preds ? ((dut.dmem.mem[PRED_WORD + i / 8] >> (4 * (i % 8))) & 32'hF)
                                 : dut.dmem.mem[PRED_WORD + i];
    endfunction
    function automatic [31:0] shm_word(input integer off);
        shm_word = {dut.u_accelerator_top.u_scheduler_engine.u_shared_memory.memory[off + 3],
                    dut.u_accelerator_top.u_scheduler_engine.u_shared_memory.memory[off + 2],
                    dut.u_accelerator_top.u_scheduler_engine.u_shared_memory.memory[off + 1],
                    dut.u_accelerator_top.u_scheduler_engine.u_shared_memory.memory[off]};
    endfunction

    initial begin
        if (!$value$plusargs("NIMG=%d", nimg)) nimg = 360;
        if (!$value$plusargs("NDESC=%d", ndesc)) ndesc = 40;
        packed_preds = $test$plusargs("PACKED");
        if (!$value$plusargs("NCHUNK=%d", nchunk)) nchunk = 0;          // 0: all images in nn_shm.mem
        if (!$value$plusargs("OUT_OFF=%d", OUT_OFF)) OUT_OFF = 'h19C00;
        if (!$value$plusargs("TIMEOUT=%d", tmo)) tmo = 20000 * nimg + 100000;
        $readmemh("nn_desc.mem", desc);
        $readmemh("nn_golden_pred.mem", gold);
        $readmemh("nn_labels.mem", lab);
        $readmemh("nn_golden_out_last.mem", gout);
        #1 $readmemh("nn_shm.mem", dut.u_accelerator_top.u_scheduler_engine.u_shared_memory.memory);
        if (nchunk > 0) $readmemh("nn_chunk_0.mem", dut.u_accelerator_top.u_scheduler_engine.u_shared_memory.memory);
        dut.dmem.mem[GO_WORD] = 32'd0;                // mailbox: CPU waits until this is 1
        repeat (4) @(posedge clk); rst = 1'b0;
        for (i = 0; i < 8 * ndesc; i = i + 1) begin    // descriptors through the CPU-side descriptor port
            @(posedge clk); desc_we <= 1; desc_idx <= i / 8; desc_word_off <= i % 8; desc_wdata <= desc[i];
        end
        @(posedge clk); desc_we <= 0;
        @(posedge clk); dut.dmem.mem[GO_WORD] = 32'd1;   // go
        fork
            begin
                for (c = 1; c < nchunk; c = c + 1) begin    // stream the remaining chunks
                    wait (dut.dmem.mem[GO_WORD] == 32'd0);
                    $sformat(fname, "nn_chunk_%0d.mem", c);
                    $readmemh(fname, dut.u_accelerator_top.u_scheduler_engine.u_shared_memory.memory);
                    // the chunk was written behind the accelerator's back (a host DMA in a
                    // real system would go through the window): drop the activation-reuse tags
                    for (int s = 0; s < 2; s++) for (int i = 0; i < 2; i++)
                        dut.u_accelerator_top.u_scheduler_engine.bt_v[s][i] = 1'b0;
                    @(posedge clk); dut.dmem.mem[GO_WORD] = 32'd1;
                end
                wait (dut.rf.regs[31] == 32'd1);
            end
            begin repeat (tmo) @(posedge clk); $display("  [FAIL] TIMEOUT pc=%08h", dbg_pc); bad = bad + 1; end
        join_any
        disable fork;
        repeat (4) @(posedge clk);
        fd = $fopen("chip_pred.txt", "w");
        for (i = 0; i < nimg; i = i + 1) $fdisplay(fd, "%0d", chip_pred(i));
        $fclose(fd);
        for (i = 0; i < nimg; i = i + 1) begin
            if (chip_pred(i) !== gold[i]) begin
                bad = bad + 1;
                if (bad <= 5) $display("  [FAIL] image %0d: chip says %0d, reference %0d", i, chip_pred(i), gold[i]);
            end
            if (chip_pred(i) == lab[i]) correct = correct + 1;
        end
        for (i = 0; i < 128; i = i + 1)
            if (shm_word(OUT_OFF + 4 * i) !== gout[i]) begin
                bad_out = bad_out + 1;
                if (bad_out <= 3) $display("  [FAIL] last batch score word %0d got %08h exp %08h", i, shm_word(OUT_OFF + 4 * i), gout[i]);
            end
        $display("  predictions matching the reference : %0d/%0d", nimg - bad, nimg);
        $display("  last batch scores matching         : %0d/128", 128 - bad_out);
        $display("  NN_ACCURACY %0d/%0d", correct, nimg);
        $display("  NN_CYCLES total %0d  per_image %0d  accel_busy %0d (%0d%%)",
                 cyc, cyc / nimg, busy, (100 * busy) / cyc);
        if (bad == 0 && bad_out == 0) $display("NN RESULT: PASS"); else $display("NN RESULT: FAIL");
        $finish;
    end
endmodule
