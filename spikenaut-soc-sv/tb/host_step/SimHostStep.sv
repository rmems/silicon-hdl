// SPDX-License-Identifier: MIT OR Apache-2.0
// SimHostStep.sv
// Canonical source: spikenaut-soc-sv/tb/host_step
//
// Simulation-only stop-and-wait client of the Basys 3 v3 codec (#121).
// Counts committed sweeps, never UART characters or wall-clock intervals.
module SimHostStep (
    input  logic clk, rst_n,
    input  logic [7:0] cmd,
    input  logic stimuli_valid, stimuli_pending, route_resolved, entry_blocked,
    input  logic tick_done, tx_frame_active, tx_busy,
    output logic replay_mode, replay_busy, replay_reset, replay_advance,
    output logic replay_snapshot, header_active,
    output logic [7:0] header_byte
);
    localparam logic [7:0] ENTER   = 8'h01;
    localparam logic [7:0] RESET   = 8'h02;
    localparam logic [7:0] ADVANCE = 8'h03;
    localparam logic [7:0] OBSERVE = 8'h04;
    localparam logic [7:0] EXIT    = 8'h05;
    localparam logic [7:0] STAGED  = 8'hAA;

    logic [31:0] tick;
    logic [55:0] header;
    logic [2:0] bytes_left;
    logic advancing, exiting;
    logic enter_mode, reset_state, exit_mode, observe, staged, committed;
    logic ready;

    assign header_active = bytes_left != 0;
    assign header_byte = header[55:48];
    assign ready = !advancing && !header_active && !tx_frame_active && !tx_busy;
    // Never apply replay throttling to ordinary v3 traffic. Include the
    // final byte in flight, even after the serializer has handed it off.
    assign replay_busy = (replay_mode || exiting) && !ready;
    assign enter_mode = ready && !replay_mode && cmd == ENTER &&
                        !entry_blocked && !stimuli_pending;
    assign reset_state = ready && replay_mode && cmd == RESET;
    assign exit_mode = ready && replay_mode && cmd == EXIT;
    assign observe = ready && replay_mode && cmd == OBSERVE;
    assign staged = ready && replay_mode && stimuli_valid && !stimuli_pending;
    assign replay_advance = ready && replay_mode && cmd == ADVANCE &&
                            (!stimuli_pending || route_resolved) && !(&tick);
    assign committed = advancing && tick_done;
    assign replay_reset = enter_mode || reset_state || exit_mode;
    assign replay_snapshot = committed || observe;

    always_ff @(posedge clk) begin
        if (!rst_n) begin
            replay_mode <= 1'b0;
            advancing   <= 1'b0;
            exiting     <= 1'b0;
            tick        <= '0;
            bytes_left  <= '0;
            header      <= '0;
        end else begin
            if (enter_mode)
                replay_mode <= 1'b1;
            if (exit_mode) begin
                replay_mode <= 1'b0;
                exiting <= 1'b1;
            end else if (ready)
                exiting <= 1'b0;

            if (replay_advance)
                advancing <= 1'b1;
            if (committed) begin
                advancing <= 1'b0;
                tick <= tick + 1'b1;
            end else if (replay_reset)
                tick <= '0;

            // A7, version, accepted operation, big-endian committed tick.
            // ADVANCE and OBSERVE latch the v3 snapshot on this same edge.
            if (replay_reset || replay_snapshot || staged) begin
                bytes_left <= 3'd7;
                header <= {8'hA7, 8'h01, committed ? ADVANCE : (staged ? STAGED : cmd),
                           committed ? tick + 32'd1 : (replay_reset ? 32'd0 : tick)};
            end else if (header_active && !tx_busy) begin
                // Combinational send: UartTx samples this byte on this edge.
                header <= header << 8;
                bytes_left <= bytes_left - 1'b1;
            end
        end
    end
endmodule
