//==============================================================================
// power_tb : switching activity for power analysis
//   Streams back-to-back jobs of one kind (+SPARSE=1 for 2:4, else dense) through
//   accelerator_top, all with write-back (as in the NN programs), and dumps a
//   VCD of the accelerator for the steady-state window: from the 3rd to the
//   11th all_done (8 jobs). Operands are random small signed values.
//   Prints POWER_WINDOW <cycles> <jobs>; scripts/power_nangate.sh feeds the VCD
//   to OpenSTA on the synthesised netlist.
//==============================================================================
`timescale 1ns/1ps
import descriptor_pkg::*;
import dma_pkg::*;

module power_tb;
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

`ifdef GATE
    // gate-level netlist (-DGATE): only the ports the test drives or reads;
    // the CPU's shared-memory port is tied off
    accelerator_top dut (
        .clk(clk), .rst(rst), .run(run), .job_index_in(job_index_in),
        .all_done(all_done), .any_error(any_error), .accel_idle(accel_idle), .accel_full(accel_full),
        .cpu_we(cpu_we), .cpu_desc_idx(cpu_desc_idx),
        .cpu_word_offset(cpu_word_offset), .cpu_wdata(cpu_wdata),
        .result_read_index_in(result_read_index_in),
        .shm_rd_addr(32'd0), .shm_wr_en(1'b0), .shm_wr_addr(32'd0), .shm_wr_data(32'd0));
`else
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
        .desc_fetch_busy(fetch_busy));
`endif

    // ---------------------------------------------------------------- layout
    localparam logic [31:0] BASE = 32'h1000_0000;
    localparam int OFF_A0 = 'h1000, OFF_B0 = 'h1100, OFF_M0 = 'h1200, OFF_DST = 'h1400,
                   OFF_A1 = 'h1600, OFF_M1 = 'h1700, OFF_DST2 = 'h1A00;
    localparam logic [31:0] SENTINEL = 32'hDEAD_BEEF;

    integer errors = 0, seed = 1, seed_arg = 1;

    // ---------------------------------------------------------------- memory access
    // One shared memory now. Dense operands go in the dense region (+0x1_0000),
    // sparse operands in the sparse region (+0x0); the dst buffer follows the job.
    function automatic integer region(input bit sp);
        region = sp ? 0 : 'h1_0000;
    endfunction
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

    // ---------------------------------------------------------------- descriptors
    task automatic write_word(input logic [DESC_INDEX_WIDTH-1:0] idx,
                              input logic [WORD_COUNTER_WIDTH-1:0] off, input descriptor_mem_word_t d);
        @(posedge clk); cpu_we <= 1'b1; cpu_desc_idx <= idx; cpu_word_offset <= off; cpu_wdata <= d;
        @(posedge clk); cpu_we <= 1'b0;
    endtask
    task automatic load_desc(input logic [DESC_INDEX_WIDTH-1:0] idx,
                             input integer a, input integer b, input integer m, input integer dst,
                             input bit sparse, input bit wb);
        write_word(idx, DESC_WORD_SRCA,      BASE + a);
        write_word(idx, DESC_WORD_SRCB,      BASE + b);
        write_word(idx, DESC_WORD_METADATA,  sparse ? BASE + m : 32'h0);
        write_word(idx, DESC_WORD_DST,       BASE + dst);
        write_word(idx, DESC_WORD_ROWS_COLS, {16'd8, 16'd8});
        write_word(idx, DESC_WORD_K_STRIDEA, {16'd8, 16'd32});
        write_word(idx, DESC_WORD_STRIDEB_C, {16'd32, 16'd32});
        write_word(idx, DESC_WORD_FLAGS,     {16'd0, 8'd4, 1'b0, wb, 5'd0, sparse});
    endtask

    integer last_cycles;
    task automatic run_job(input logic [DESC_INDEX_WIDTH-1:0] idx);
        time t0;
        t0 = $time;
        job_index_in <= idx; run <= 1'b1;
        @(posedge clk); run <= 1'b0;
        wait (all_done);
        last_cycles = ($time - t0) / CLK_PERIOD;
        if (any_error) begin errors++; $display("  [FAIL] any_error on descriptor %0d", idx); end
        repeat (2) @(posedge clk);
    endtask

    // ---------------------------------------------------------------- operands + golden
    integer A0e [0:63], A1e [0:63], B0 [0:63];          // dense views (A expanded for sparse)
    integer A0c [0:31], A1c [0:31], M0 [0:15], M1 [0:15];

    function automatic integer rnd();
        rnd = $urandom_range(40, 0) - 20;
    endfunction

    integer dones = 0, t_on = 0, t_off = 0, cyc = 0;
    bit sp;
    always @(posedge clk) begin
        cyc++;
        if (all_done) begin
            dones++;
            if (dones == 3)  begin t_on = cyc;  $dumpvars(0, power_tb.dut); end
            if (dones == 11) begin
                t_off = cyc;
                $display("POWER_WINDOW %0d %0d %s", t_off - t_on, 8, sp ? "sparse" : "dense");
                $dumpflush;
                $finish;
            end
        end
    end

    initial begin
        string vcd;
        if (!$value$plusargs("VCD=%s", vcd)) vcd = "power.vcd";
        sp = $test$plusargs("SPARSE");
        $dumpfile(vcd);
        begin integer sd; sd = 7; void'($urandom(sd)); end
        repeat (5) @(posedge clk); rst = 1'b0; repeat (3) @(posedge clk);
        if (sp) begin
            for (int k = 0; k < 32; k++) poke(1, OFF_A0 + 4*k, rnd());
            for (int k = 0; k < 16; k++) poke(1, OFF_M0 + 4*k, $urandom_range(5, 0));
        end else
            for (int k = 0; k < 64; k++) poke(0, OFF_A0 + 4*k, rnd());
        for (int k = 0; k < 64; k++) poke(sp, OFF_B0 + 4*k, rnd());
        load_desc(10, region(sp) + OFF_A0, region(sp) + OFF_B0, region(sp) + OFF_M0, region(sp) + OFF_DST,  sp, 1'b1);
        load_desc(11, region(sp) + OFF_A0, region(sp) + OFF_B0, region(sp) + OFF_M0, region(sp) + 'h1800, sp, 1'b1);
        repeat (3) @(posedge clk);
        for (int j = 0; j < 14; j++) begin
            while (accel_full) @(posedge clk);
            job_index_in <= (j % 2) ? 11 : 10; run <= 1'b1; @(posedge clk); run <= 1'b0;
            repeat (2) @(posedge clk);
        end
        wait (0);
    end
    initial begin #(CLK_PERIOD * 100000); $display("POWER: TIMEOUT"); $finish; end
endmodule
