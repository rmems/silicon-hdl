// SPDX-License-Identifier: MIT OR Apache-2.0
// tb_HostStep.sv
// Canonical source: spikenaut-soc-sv/tb/host_step
// Run via python3 scripts/test_host_step.py. Only UART, switches and BTNC
// drive the DUT. White-box checks supplement the independent wire trace.
`timescale 1ns/1ps
module tb_HostStep;
    localparam int BIT_CLKS = 100_000_000 / 115_200;
    localparam int PERIOD = 100_000;
    localparam logic [7:0] ENTER = 1, RESET = 2, ADVANCE = 3, OBSERVE = 4, EXIT = 5;
    localparam logic [15:0] SWITCHES = 16'h1234; // SW14 learning off
    localparam logic [15:0] SW0_FLIPPED = SWITCHES ^ 16'h0001;
    logic [15:0] switches = SWITCHES;
    logic clk = 0, button = 1, rx = 1;
    logic tx;
    logic [15:0] leds;
    spikenaut_soc_basys3_top dut (
        .clk, .rst_n(button), .uart_rx(rx), .uart_tx(tx), .sw(switches), .led(leds)
    );
    always #5 clk = ~clk;

    int cycles, commits, launches;
    time exit_time = 0;
    time first_exit_step = 0;
    always @(posedge clk)
        if (dut.replay_reset && dut.replay_cmd == EXIT)
            exit_time = $time;
    // Capture even an early pulse while the main thread waits for the ACK.
    always @(posedge dut.step_en)
        if (exit_time != 0 && first_exit_step == 0)
            first_exit_step = $time;
    logic [271:0] frozen;
    always @(negedge clk) begin
        cycles++;
        if (cycles > 40_000_000)
            $fatal(1, "replay watchdog");
        if (dut.wram_we || dut.thresh_we || dut.leak_we || dut.aer_cfg_we ||
            dut.stdp_busy || dut.learn_en)
            $fatal(1, "reference bank must stay read-only");
        if (dut.replay_reset) begin
            frozen = '0;
            commits = 0;
            launches = 0;
        end else if (dut.replay_mode) begin
            if (dut.step_en)
                launches++;
            if (dut.lif_tick_done) begin
                commits++;
                frozen = {dut.spike_bitmap, dut.membrane_potentials};
            end
            if (dut.step_cnt != 0 || launches < commits || launches > commits + 1)
                $fatal(1, "divider drift or overlapping sweep");
            if (launches == commits && {dut.spike_bitmap, dut.membrane_potentials} !== frozen)
                $fatal(1, "neural state changed while paused");
        end
    end

    // Independent 8N1 decoder stays live even during simultaneous host TX.
    logic [7:0] wire_bytes [0:2047];
    int captured, consumed;
    initial forever begin
        @(negedge tx);
        repeat (BIT_CLKS/2) @(negedge clk);
        if (tx !== 0 || captured >= 2048)
            $fatal(1, "bad UART start or unexpected output volume");
        for (int b = 0; b < 8; b++) begin
            repeat (BIT_CLKS) @(negedge clk);
            wire_bytes[captured][b] = tx;
        end
        repeat (BIT_CLKS) @(negedge clk);
        if (tx !== 1)
            $fatal(1, "bad UART stop");
        captured++;
    end

    task automatic send_byte(input logic [7:0] value, input int gap = 0);
        logic [9:0] bits;
        bits = {1'b1, value, 1'b0};
        repeat (gap) @(negedge clk);
        for (int b = 0; b < 10; b++) begin
            rx = bits[b];
            repeat (BIT_CLKS) @(negedge clk);
        end
    endtask

    task automatic control(input logic [7:0] op, input int gap = 0);
        send_byte(8'hA5, gap);
        send_byte(8'hFE, gap);
        send_byte(8'h01, gap);
        send_byte(op, gap);
        send_byte(~op, gap);
    endtask

    task automatic stimulus(input logic [15:0] mask, input int gap = 0);
        send_byte(8'hAA, gap);
        for (int i = 0; i < 16; i++) begin
            // Both sync bytes are legal data. Magnitude/sign do not matter.
            send_byte(mask[i] ? 8'hA5 : 8'h00, gap);
            send_byte(mask[i] ? 8'hAA : 8'h00, gap);
        end
    endtask

    logic [287:0] snapshot;
    task automatic expect_ack(input logic [7:0] op, input int tick,
                              input logic [15:0] expected_aux = SWITCHES);
        logic [55:0] header;
        int size;
        size = (op == ADVANCE || op == OBSERVE) ? 43 : 7;
        wait (captured >= consumed + size);
        repeat (BIT_CLKS) @(negedge clk);
        if (captured != consumed + size || dut.bridge_tx_busy || dut.tx_frame_active)
            $fatal(1, "unexpected response length for op %h", op);
        header = '0;
        for (int i = 0; i < 7; i++)
            header = {header[47:0], wire_bytes[consumed+i]};
        if (header !== {8'hA7, 8'h01, op, tick} || tick != commits || launches != commits)
            $fatal(1, "op %h tick %0d: header %h, %0d launches %0d commits",
                   op, tick, header, launches, commits);
        if (size == 43) begin
            for (int i = 0; i < 36; i++)
                snapshot[287-i*8 -: 8] = wire_bytes[consumed+7+i];
            if (snapshot[15:0] !== expected_aux)
                $fatal(1, "op %h tick %0d: expected aux %h, got %h",
                       op, tick, expected_aux, snapshot[15:0]);
        end
        consumed += size;
    endtask

    task automatic expect_silence();
        repeat (PERIOD + 32) @(negedge clk);
        if (captured != consumed || dut.bridge_tx_busy || dut.tx_frame_active)
            $fatal(1, "invalid or premature request produced output");
    endtask

    task automatic check_zero();
        control(OBSERVE);
        expect_ack(OBSERVE, 0);
        if (snapshot[287:16] !== '0 || dut.stimuli_pending ||
            dut.pending_lane_mask != 0 || dut.route_resolved || dut.response_armed ||
            dut.u_status_leds.tick_cnt != 0)
            $fatal(1, "reset leaked neural, lane or counter state");
    endtask

    task automatic replay(input int schedule);
        int gap;
        logic [287:0] prior;
        gap = schedule == 0 ? 0 : 3_000;
        for (int tick = 1; tick <= 8; tick++) begin
            // A pause spans several free-running ticks on schedule 1.
            if (schedule == 1)
                repeat (2*PERIOD + tick*193) @(negedge clk);
            case (tick)
                1: stimulus(16'h0001, gap);
                3: stimulus(16'h0016, gap); // lanes 1,2,4 on ticks 3,4,5
                6: stimulus(16'h0000, gap); // explicit zero frame
                7: stimulus(16'h0004, gap);
                8: stimulus(16'h0005, gap); // leave lane 2 pending at RESET
                default: ; // idle advance at 2, continue staged lanes at 4,5
            endcase
            if (tick != 2 && tick != 4 && tick != 5)
                expect_ack(8'hAA, tick-1);
            control(ADVANCE, gap);
            if (tick == 2 && schedule == 1) begin
                // Sync received under backpressure, last byte AFTER the
                // response. Reject the entire command, not only its prefix.
                repeat (40*10*BIT_CLKS) @(negedge clk);
                control(ADVANCE);
            end
            if (tick == 4 && schedule == 1) begin
                // A second command and a new frame while our TX is busy
                // must neither enqueue a step nor overwrite lane 4.
                control(ADVANCE);
                stimulus(16'h0001);
            end
            expect_ack(ADVANCE, tick);
            $display("TRACE %0d %0d %072x", schedule, tick, snapshot);
            if (tick == 3) begin
                prior = snapshot;
                stimulus(16'h8000); // unconsumed mask cannot be replaced
                expect_silence();
                control(OBSERVE, gap);
                expect_ack(OBSERVE, tick);
                if (snapshot !== prior)
                    $fatal(1, "OBSERVE changed the snapshot with stable switches");

                // Change SW0 between snapshots. Restore it after the first
                // header byte so sampling aux late at TX would also fail.
                switches = SW0_FLIPPED;
                control(OBSERVE, gap);
                wait (captured > consumed);
                @(negedge clk);
                switches = SWITCHES;
                expect_ack(OBSERVE, tick, SW0_FLIPPED);
                if (snapshot[287:16] !== prior[287:16])
                    $fatal(1, "switch change altered committed neural state");
            end
        end
        if (dut.pending_lane_mask !== 16'h0004)
            $fatal(1, "reset case needs a pending lane");
    endtask

    initial begin
        repeat (5) @(negedge clk);
        button = 0;
        control(ADVANCE); // no negotiation
        expect_silence();
        if (dut.replay_mode)
            $fatal(1, "unsolicited entry");
        control(ENTER);
        expect_ack(ENTER, 0);
        check_zero();

        control(8'hFF);
        control(ENTER); // duplicate
        send_byte(8'hA5); send_byte(8'hFE); send_byte(2); send_byte(3); send_byte(8'hFC);
        send_byte(8'hA5); send_byte(8'hFE); send_byte(1); send_byte(3); send_byte(0);
        send_byte(8'hA5); send_byte(8'hFE); send_byte(1); // truncated
        expect_silence();
        send_byte(8'hA5); send_byte(0); send_byte(0); send_byte(8'hAA); send_byte(8'hA5);
        send_byte(8'hA6); send_byte(0); send_byte(0); send_byte(0); send_byte(1);
        expect_silence();

        for (int schedule = 0; schedule < 2; schedule++) begin
            if (schedule == 1) begin
                control(RESET);
                expect_ack(RESET, 0);
                check_zero();
            end
            replay(schedule);
        end
        control(EXIT);
        expect_ack(EXIT, 0);
        if (dut.replay_mode || dut.stimuli_pending || dut.membrane_potentials !== '0)
            $fatal(1, "EXIT must clear pending work and leave replay");
        wait (first_exit_step != 0);
        if (first_exit_step - exit_time != PERIOD * 10)
            $fatal(1, "first step after EXIT at %0t, expected %0t",
                   first_exit_step, exit_time + PERIOD * 10);
        $display("TB_HOST_STEP: ALL TESTS PASSED");
        $finish;
    end
endmodule
