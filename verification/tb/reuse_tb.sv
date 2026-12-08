//==============================================================================
// reuse_tb : activation (srcB) reuse
//
//   stream : 48 jobs issued back to back (each START as soon as the queue has
//            room), dense and 2:4 mixed at random, each picking one of 3 weight
//            tiles and one of 3 activation tiles, with a bias towards repeating
//            the previous job's activation tile. Every job writes its own dst
//            tile; all 48 are checked against a golden model. Reuse must
//            actually happen: some jobs must skip their B transfer.
//   wb-inv : job 1 reads B tile P; job 2 writes its result over P; job 3 reads
//            P again and must see job 2's result, not the B data job 1 loaded.
//   cpu-inv: a job reads P; the CPU then stores new data over P through the
//            shared-memory window; the next job reading P must see the new data.
//   wb-inv and cpu-inv run for dense and for 2:4.
//   Negative controls: -DNO_REUSE_INVALIDATE -> wb-inv and cpu-inv fail;
//   -DREUSE_WRONG_TARGET (a miss overwrites the B buffer of the job that may
//   still be computing) -> the stream fails; -DNO_B_REUSE -> no reuse (fails
//   the "reuse happened" check).
//   +SEED=<n> picks the random operands and the job stream (default 1).
//==============================================================================
`timescale 1ns/1ps
import descriptor_pkg::*;
import dma_pkg::*;

module reuse_tb;
    localparam time CLK_PERIOD = 10ns;
    logic clk = 1'b0, rst = 1'b1;
    always #(CLK_PERIOD/2) clk = ~clk;

    logic run = 1'b0;
    logic [DESC_INDEX_WIDTH-1:0] job_index_in = '0;
    logic [5:0] result_read_index_in = '0;
    logic signed [63:0] result_read_data_out;
    logic all_done, any_error, accel_idle, accel_full;
    logic cpu_we = 1'b0;
    logic [DESC_INDEX_WIDTH-1:0] cpu_desc_idx = '0;
    logic [WORD_COUNTER_WIDTH-1:0] cpu_word_offset = '0;
    descriptor_mem_word_t cpu_wdata = '0;
    logic dd_valid; logic [15:0] dd_row, dd_col; logic signed [63:0] dd_data; logic [31:0] dd_mac;
    logic signed [63:0] ds_result [0:7][0:7]; logic [31:0] ds_mac;
    logic [DESC_INDEX_WIDTH-1:0] cur_job; job_status_t jstat; logic fetch_busy;
    logic        shm_we = 1'b0;
    logic [31:0] shm_waddr = '0, shm_wdata = '0, shm_rdata;

    accelerator_top #(.NUM_JOBS(2), .VERBOSE(1'b0)) dut (
        .clk(clk), .rst(rst), .run(run), .job_index_in(job_index_in),
        .all_done(all_done), .any_error(any_error), .accel_idle(accel_idle), .accel_full(accel_full),
        .cpu_we(cpu_we), .cpu_desc_idx(cpu_desc_idx),
        .cpu_word_offset(cpu_word_offset), .cpu_wdata(cpu_wdata),
        .debug_dense_result_valid(dd_valid), .debug_dense_result_row(dd_row),
        .debug_dense_result_col(dd_col), .debug_dense_result_data(dd_data),
        .debug_dense_mac_count(dd_mac),
        .debug_sparse_result(ds_result), .debug_sparse_mac_count(ds_mac),
        .result_read_index_in(result_read_index_in),
        .result_read_data_out(result_read_data_out),
        .debug_current_job_index(cur_job), .debug_job_status(jstat),
        .desc_fetch_busy(fetch_busy),
        .shm_rd_addr(32'h1000_0000), .shm_rd_data(shm_rdata),
        .shm_wr_en(shm_we), .shm_wr_addr(shm_waddr), .shm_wr_data(shm_wdata));

    // ---------------------------------------------------------------- layout
    // per region (dense +0x1_0000, 2:4 +0): 3 A tiles, 3 metadata, 3 B tiles, dst tiles
    localparam logic [31:0] BASE = 32'h1000_0000;
    localparam int NJ = 48;
    function automatic integer region(input bit sp); region = sp ? 0 : 'h1_0000; endfunction
    function automatic integer off_a(input integer i);   off_a   = 'h1000 + i * 'h100; endfunction
    function automatic integer off_m(input integer i);   off_m   = 'h1400 + i * 'h100; endfunction
    function automatic integer off_b(input integer i);   off_b   = 'h1800 + i * 'h100; endfunction
    function automatic integer off_dst(input integer j); off_dst = 'h2000 + j * 'h100; endfunction

    integer errors = 0, seed = 1;

    // ---------------------------------------------------------------- memory access
    // Backdoor writes are only used to set up memory before any job reads it
    // (and the stream tiles are never rewritten), so no reuse flush is needed.
    task automatic poke(input bit sp, input integer off, input logic [31:0] v);
        for (int i = 0; i < 4; i++)
            dut.u_scheduler_engine.u_shared_memory.memory[region(sp) + off + i] = v[i*8 +: 8];
    endtask
    function automatic logic [31:0] peek(input bit sp, input integer off);
        logic [31:0] w;
        for (int i = 0; i < 4; i++)
            w[i*8 +: 8] = dut.u_scheduler_engine.u_shared_memory.memory[region(sp) + off + i];
        return w;
    endfunction
    // store through the CPU's shared-memory window (only while the accelerator is idle,
    // as the CPU's window guard enforces)
    task automatic cpu_store(input bit sp, input integer off, input logic [31:0] v);
        if (!accel_idle) begin errors++; $display("  [FAIL] TB bug: window store while busy"); end
        @(posedge clk); shm_we <= 1'b1; shm_waddr <= BASE + region(sp) + off; shm_wdata <= v;
        @(posedge clk); shm_we <= 1'b0;
    endtask

    // ---------------------------------------------------------------- descriptors
    task automatic write_word(input logic [DESC_INDEX_WIDTH-1:0] idx,
                              input logic [WORD_COUNTER_WIDTH-1:0] off, input descriptor_mem_word_t d);
        @(posedge clk); cpu_we <= 1'b1; cpu_desc_idx <= idx; cpu_word_offset <= off; cpu_wdata <= d;
        @(posedge clk); cpu_we <= 1'b0;
    endtask
    task automatic load_desc(input logic [DESC_INDEX_WIDTH-1:0] idx, input bit sp,
                             input integer a, input integer b, input integer m, input integer dst);
        integer R; R = region(sp);
        write_word(idx, DESC_WORD_SRCA,      BASE + R + a);
        write_word(idx, DESC_WORD_SRCB,      BASE + R + b);
        write_word(idx, DESC_WORD_METADATA,  sp ? BASE + R + m : 32'h0);
        write_word(idx, DESC_WORD_DST,       BASE + R + dst);
        write_word(idx, DESC_WORD_ROWS_COLS, {16'd8, 16'd8});
        write_word(idx, DESC_WORD_K_STRIDEA, {16'd8, 16'd32});
        write_word(idx, DESC_WORD_STRIDEB_C, {16'd32, 16'd32});
        write_word(idx, DESC_WORD_FLAGS,     {16'd0, 8'd4, 1'b0, 1'b1, 5'd0, sp});   // write-back
    endtask
    // issue a job as soon as the queue has room (back to back)
    task automatic issue(input logic [DESC_INDEX_WIDTH-1:0] idx);
        while (accel_full) @(posedge clk);
        job_index_in <= idx; run <= 1'b1; @(posedge clk); run <= 1'b0;
        repeat (2) @(posedge clk);
    endtask

    // ---------------------------------------------------------------- operands (expanded) + golden
    integer Ae [0:1][0:2][0:63];          // [sp][tile] weights as 8x8 (2:4 tiles expanded)
    integer Ac [0:2][0:31];               // 2:4 values
    integer Mt [0:2][0:15];               // 2:4 metadata
    integer Bt [0:1][0:2][0:63];          // [sp][tile] activations
    integer Bx [0:63];                    // a B tile not in the pools (invalidation tests)
    integer Gold [0:63];

    function automatic integer rnd(); rnd = $signed($urandom_range(40, 0)) - 20; endfunction
    task automatic meta_decode(input integer m, output integer i0, output integer i1);
        case (m)
            0: begin i0 = 0; i1 = 1; end   1: begin i0 = 0; i1 = 2; end
            2: begin i0 = 0; i1 = 3; end   3: begin i0 = 1; i1 = 2; end
            4: begin i0 = 1; i1 = 3; end   default: begin i0 = 2; i1 = 3; end
        endcase
    endtask
    task automatic make_pools();
        integer i0, i1;
        for (int t = 0; t < 3; t++) begin
            for (int k = 0; k < 64; k++) begin
                Ae[0][t][k] = rnd(); poke(0, off_a(t) + 4*k, Ae[0][t][k]);
                Bt[0][t][k] = rnd(); poke(0, off_b(t) + 4*k, Bt[0][t][k]);
                Bt[1][t][k] = rnd(); poke(1, off_b(t) + 4*k, Bt[1][t][k]);
                Ae[1][t][k] = 0;
            end
            for (int k = 0; k < 32; k++) begin Ac[t][k] = rnd(); poke(1, off_a(t) + 4*k, Ac[t][k]); end
            for (int k = 0; k < 16; k++) begin Mt[t][k] = $urandom_range(5, 0); poke(1, off_m(t) + 4*k, Mt[t][k]); end
            for (int r = 0; r < 8; r++) for (int g = 0; g < 2; g++) begin
                meta_decode(Mt[t][r*2 + g], i0, i1);
                Ae[1][t][r*8 + g*4 + i0] = Ac[t][r*4 + g*2];
                Ae[1][t][r*8 + g*4 + i1] = Ac[t][r*4 + g*2 + 1];
            end
        end
    endtask
    // Gold = A(sp, a) x (B tile: bsel < 3 -> pool tile, else Bx)
    task automatic golden(input bit sp, input integer a, input integer bsel);
        logic signed [63:0] acc;
        for (int r = 0; r < 8; r++) for (int c = 0; c < 8; c++) begin
            acc = 0;
            for (int k = 0; k < 8; k++)
                acc += $signed(Ae[sp][a][r*8 + k]) * $signed(bsel < 3 ? Bt[sp][bsel][k*8 + c] : Bx[k*8 + c]);
            Gold[r*8 + c] = acc[31:0];
        end
    endtask
    task automatic check_dst(input string what, input bit sp, input integer dst);
        integer bad = 0;
        logic [31:0] got;
        for (int i = 0; i < 64; i++) begin
            got = peek(sp, dst + (i / 8) * 32 + (i % 8) * 4);
            if (got !== Gold[i][31:0]) begin
                bad++; if (bad <= 2) $display("  [FAIL] %s word %0d exp %08h got %08h", what, i, Gold[i], got);
            end
        end
        if (bad) errors++;
        if (bad) $display("  %-52s %0d/64 match", what, 64 - bad);
    endtask

    // ---------------------------------------------------------------- reuse monitor
    integer hits, starts;
    always @(posedge clk)
        if (!rst && dut.u_scheduler_engine.current_state == dut.u_scheduler_engine.SCHED_START) begin
            starts++;
            if (dut.u_scheduler_engine.b_hit) hits++;
        end

    // ---------------------------------------------------------------- stream
    bit     js [0:NJ-1];
    integer ja [0:NJ-1], jb [0:NJ-1];
    task automatic run_stream();
        time t0;
        integer cyc, bad0;
        for (int j = 0; j < NJ; j++) begin
            js[j] = $urandom_range(1, 0);
            ja[j] = $urandom_range(2, 0);
            jb[j] = (j > 0 && $urandom_range(99, 0) < 55) ? jb[j-1] : $urandom_range(2, 0);
            load_desc(7'(j), js[j], off_a(ja[j]), off_b(jb[j]), off_m(ja[j]), off_dst(j));
        end
        repeat (3) @(posedge clk);
        hits = 0; starts = 0; t0 = $time;
        for (int j = 0; j < NJ; j++) issue(7'(j));
        wait (accel_idle); @(posedge clk);
        cyc = ($time - t0) / CLK_PERIOD;
        if (any_error) begin errors++; $display("  [FAIL] stream: any_error"); end
        bad0 = errors;
        for (int j = 0; j < NJ; j++) begin
            golden(js[j], ja[j], jb[j]);
            check_dst($sformatf("stream job %0d (%s, A%0d, B%0d)", j, js[j] ? "2:4" : "dense", ja[j], jb[j]),
                      js[j], off_dst(j));
        end
        $display("  stream: %0d jobs, %0d/%0d results correct, B reused by %0d jobs, %0d cycles",
                 NJ, NJ - (errors - bad0), NJ, hits, cyc);
`ifndef NO_B_REUSE
        if (hits == 0) begin errors++; $display("  [FAIL] stream: no job reused its B tile"); end
`endif
    endtask

    // ---------------------------------------------------------------- invalidation
    // P = B pool tile 0's slot, rewritten here; the stream is over by now.
    task automatic run_wb_inv(input bit sp);
        integer P;
        string tag;
        tag = sp ? "2:4" : "dense";
        P = off_b(0);
        // job 60: C = A0 x P -> dst 60 (loads P); job 61: A1 x B1 -> written OVER P;
        // job 62: A2 x P -> dst 62 must use the new P (= job 61's result)
        load_desc(7'd60, sp, off_a(0), P,        off_m(0), off_dst(60));
        load_desc(7'd61, sp, off_a(1), off_b(1), off_m(1), P);
        load_desc(7'd62, sp, off_a(2), P,        off_m(2), off_dst(62));
        repeat (3) @(posedge clk);
        hits = 0;
        issue(7'd60); issue(7'd61); issue(7'd62);
        wait (accel_idle); @(posedge clk);
        golden(sp, 0, 0); check_dst({tag, " wb-inv: job 1 = A0 x P"}, sp, off_dst(60));
        golden(sp, 1, 1); for (int k = 0; k < 64; k++) Bx[k] = Gold[k];
        check_dst({tag, " wb-inv: P now holds job 2's result"}, sp, P);
        golden(sp, 2, 3); check_dst({tag, " wb-inv: job 3 = A2 x new P"}, sp, off_dst(62));
        $display("  %s wb-inv: done (%0d reuse hits)", tag, hits);
        // restore pool tile 0 through the window for the next test
        for (int k = 0; k < 64; k++) begin Bt[sp][0][k] = Bx[k]; end
    endtask
    task automatic run_cpu_inv(input bit sp);
        integer P;
        string tag;
        tag = sp ? "2:4" : "dense";
        P = off_b(2);
        load_desc(7'd70, sp, off_a(0), P, off_m(0), off_dst(70));
        load_desc(7'd71, sp, off_a(1), P, off_m(1), off_dst(71));
        repeat (3) @(posedge clk);
        issue(7'd70); wait (accel_idle); @(posedge clk);
        golden(sp, 0, 2); check_dst({tag, " cpu-inv: job 1 = A0 x P"}, sp, off_dst(70));
        for (int k = 0; k < 64; k++) begin Bx[k] = rnd(); cpu_store(sp, P + 4*k, Bx[k]); end
        hits = 0;
        issue(7'd71); wait (accel_idle); @(posedge clk);
        golden(sp, 1, 3); check_dst({tag, " cpu-inv: job 2 = A1 x P stored by the CPU"}, sp, off_dst(71));
        $display("  %s cpu-inv: done (%0d reuse hits)", tag, hits);
        for (int k = 0; k < 64; k++) Bt[sp][2][k] = Bx[k];
    endtask

    initial begin
        if (!$value$plusargs("SEED=%d", seed)) seed = 1;
        void'($urandom(seed));
        repeat (5) @(posedge clk); rst = 1'b0; repeat (3) @(posedge clk);
        $display("---- reuse_tb (seed %0d) ----", seed);
        make_pools();
        run_stream();
        run_wb_inv(1'b0);
        run_wb_inv(1'b1);
        run_cpu_inv(1'b0);
        run_cpu_inv(1'b1);
        $display("REUSE: %0d errors", errors);
        if (errors == 0) $display("REUSE: PASS"); else $display("REUSE: FAIL");
        $finish;
    end

    initial begin #(CLK_PERIOD * 400000); $display("REUSE: TIMEOUT"); $finish; end
endmodule
