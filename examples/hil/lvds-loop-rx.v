// lvds-loop receiver, Tang Nano 20K (GW2A-18C): the other end of hil/lvds-loop-tx.v on a
// Tang Nano 9K, over an HDMI cable. See the lvds-loop section of the Makefile.
//
// The 9K forwards its 126 MHz serial clock on tmds_d[0] (20K pins 35/36, a GCLK pair) and
// sends three data lanes, 10 bits per word, on tmds_clk, tmds_d[1] and tmds_d[2]. Per lane:
//   1. sweep the IODELAY taps 0..127, 512 words each, and look for the 20-bit sync and
//      the framed LFSR at every bit rotation; keep the longest run of clean taps (at
//      least MIN_EYE_TAPS) and park the IODELAY at its middle;
//   2. align again and count bit and word errors over 2^CHECK_LOG2 words, then keep
//      checking, with any later error sticky.
// Rows: lvds-loop 0 has one pass bit per lane; lvds-loop 1..3 are per lane
// {!done, !lock, !eye, word errors, bit errors}.
`default_nettype none

module lane_centered_checker #(
    parameter [14:0]  SEED          = 15'h5A3C,
    parameter integer USE_IODELAY   = 1,
    parameter integer SCAN_LOG2     = 9,       // 512 words = 5,120 bits per tap
    parameter integer MIN_EYE_TAPS  = 8,
    parameter integer CHECK_LOG2    = 20       // 2^20 words = 10,485,760 bits
)(
    input  wire        pclk,
    input  wire        rst,
    input  wire [9:0]  q,
    output reg         dly_sdtap,
    output wire        dly_setn,
    output reg         dly_value,
    output reg         done,
    output reg         eye_ok,
    output reg         locked,
    output reg         post_err,
    output reg  [31:0] bit_err,
    output reg  [31:0] word_err,
    output reg  [6:0]  best_mid,
    output reg  [7:0]  best_len_out
);
    assign dly_setn = 1'b0; // increment mode

    localparam [9:0] SYNC0 = 10'h0FA;
    localparam [9:0] SYNC1 = 10'h305;

    function [14:0] lfsr15_step10(input [14:0] s);
        integer k;
        begin
            lfsr15_step10 = s;
            for (k = 0; k < 10; k = k + 1)
                lfsr15_step10 = {lfsr15_step10[13:0], lfsr15_step10[14] ^ lfsr15_step10[13]};
        end
    endfunction

    function [3:0] popcount10(input [9:0] v);
        begin
            popcount10 = v[0] + v[1] + v[2] + v[3] + v[4]
                       + v[5] + v[6] + v[7] + v[8] + v[9];
        end
    endfunction

    reg [2:0] prst_sr;
    always @(posedge pclk or posedge rst)
        if (rst) prst_sr <= 3'b111;
        else     prst_sr <= {prst_sr[1:0], 1'b0};
    wire prst = prst_sr[2];

    reg [29:0] hist;
    wire [9:0] sync_hit;
    genvar s;
    generate for (s = 0; s < 10; s = s + 1) begin : sh
        assign sync_hit[s] = (hist[s +: 20] == {SYNC1, SYNC0});
    end endgenerate

    reg [3:0] hit_off;
    reg       any_hit;
    integer j;
    always @* begin
        any_hit = 1'b0;
        hit_off = 4'd0;
        for (j = 0; j < 10; j = j + 1) begin
            if (sync_hit[j]) begin
                any_hit = 1'b1;
                hit_off = j[3:0];
            end
        end
    end

    reg [3:0] bit_off;
    reg [9:0] cur_word;
    always @* begin
        case (bit_off)
            4'd0: cur_word = hist[10 +: 10];
            4'd1: cur_word = hist[11 +: 10];
            4'd2: cur_word = hist[12 +: 10];
            4'd3: cur_word = hist[13 +: 10];
            4'd4: cur_word = hist[14 +: 10];
            4'd5: cur_word = hist[15 +: 10];
            4'd6: cur_word = hist[16 +: 10];
            4'd7: cur_word = hist[17 +: 10];
            4'd8: cur_word = hist[18 +: 10];
            4'd9: cur_word = hist[19 +: 10];
            default: cur_word = 10'd0;
        endcase
    end

    reg [7:0]  word_idx;
    reg [14:0] lfsr;
    wire [9:0] exp_word = (word_idx == 8'd0) ? SYNC0 :
                          (word_idx == 8'd1) ? SYNC1 : lfsr[9:0];
    wire [9:0] diff_w   = cur_word ^ exp_word;
    wire [3:0] diff_b   = popcount10(diff_w);
    wire       word_bad = (diff_w != 10'd0);

    localparam [3:0]
        ST_SCAN_INIT   = 4'd0,
        ST_SCAN_SETTLE = 4'd1,
        ST_SCAN_SEARCH = 4'd2,
        ST_SCAN_CHECK  = 4'd3,
        ST_SCAN_STEP0  = 4'd4,
        ST_SCAN_STEP1  = 4'd5,
        ST_PARK_INIT   = 4'd6,
        ST_PARK_STEP0  = 4'd7,
        ST_PARK_STEP1  = 4'd8,
        ST_CHK_SETTLE  = 4'd9,
        ST_CHK_SEARCH  = 4'd10,
        ST_CHK_RUN     = 4'd11,
        ST_DONE        = 4'd12;

    reg [3:0]          st;
    reg [6:0]          tap;
    reg [6:0]          park_cnt;
    reg [CHECK_LOG2:0] cnt;
    reg                bad;

    reg [7:0]          cur_len, best_len;
    reg [6:0]          cur_start, best_start;

    wire       tap_pass_now = !bad && !word_bad;
    wire [7:0] nxt_cur_len  = tap_pass_now ? (cur_len + 8'd1) : 8'd0;
    wire [6:0] nxt_cur_st   = (cur_len == 8'd0) ? tap : cur_start;

    always @(posedge pclk or posedge rst) begin
        if (rst) begin
            st           <= USE_IODELAY ? ST_SCAN_INIT : ST_CHK_SETTLE;
            tap          <= 7'd0;
            park_cnt     <= 7'd0;
            cnt          <= 0;
            hist         <= 30'd0;
            bit_off      <= 4'd0;
            word_idx     <= 8'd0;
            lfsr         <= SEED;
            bad          <= 1'b0;
            cur_len      <= 8'd0;
            cur_start    <= 7'd0;
            best_len     <= 8'd0;
            best_start   <= 7'd0;
            best_mid     <= 7'd0;
            best_len_out <= 8'd0;
            dly_sdtap    <= 1'b0;
            dly_value    <= 1'b1;
            done         <= 1'b0;
            eye_ok       <= USE_IODELAY ? 1'b0 : 1'b1;
            locked       <= 1'b0;
            post_err     <= 1'b0;
            bit_err      <= 32'd0;
            word_err     <= 32'd0;
        end else if (!prst) begin
            hist <= {q, hist[29:10]};
            case (st)
                // Reset IODELAY to static tap 0 (SDTAP=0), then enable dynamic mode
                ST_SCAN_INIT: begin
                    dly_sdtap <= 1'b0;
                    dly_value <= 1'b1;
                    if (cnt[6]) begin
                        dly_sdtap <= 1'b1;
                        cnt       <= 0;
                        tap       <= 7'd0;
                        st        <= ST_SCAN_SETTLE;
                    end else begin
                        cnt <= cnt + 1'b1;
                    end
                end

                ST_SCAN_SETTLE: begin
                    if (cnt[6]) begin
                        cnt <= 0;
                        st  <= ST_SCAN_SEARCH;
                    end else begin
                        cnt <= cnt + 1'b1;
                    end
                end

                ST_SCAN_SEARCH: begin
                    if (any_hit) begin
                        bit_off  <= hit_off;
                        word_idx <= 8'd2;
                        lfsr     <= SEED;
                        bad      <= 1'b0;
                        cnt      <= 0;
                        st       <= ST_SCAN_CHECK;
                    end else if (cnt[9]) begin
                        // 512 PCLKs without sync -> fail this tap
                        cur_len <= 8'd0;
                        cnt     <= 0;
                        if (tap == 7'd127) begin
                            best_len_out <= best_len;
                            best_mid     <= best_start + (best_len >> 1);
                            eye_ok       <= (best_len >= MIN_EYE_TAPS);
                            st           <= ST_PARK_INIT;
                        end else begin
                            st <= ST_SCAN_STEP0;
                        end
                    end else begin
                        cnt <= cnt + 1'b1;
                    end
                end

                ST_SCAN_CHECK: begin
                    word_idx <= word_idx + 8'd1;
                    if (word_idx == 8'd0)
                        lfsr <= SEED;
                    else if (word_idx >= 8'd2)
                        lfsr <= lfsr15_step10(lfsr);
                    if (word_bad)
                        bad <= 1'b1;
                    if (cnt[SCAN_LOG2]) begin
                        cur_len <= nxt_cur_len;
                        if (tap_pass_now && cur_len == 8'd0)
                            cur_start <= tap;
                        if (tap_pass_now && (nxt_cur_len > best_len)) begin
                            best_len   <= nxt_cur_len;
                            best_start <= nxt_cur_st;
                        end
                        cnt <= 0;
                        if (tap == 7'd127) begin
                            if (tap_pass_now && (nxt_cur_len > best_len)) begin
                                best_len_out <= nxt_cur_len;
                                best_mid     <= nxt_cur_st + (nxt_cur_len >> 1);
                                eye_ok       <= (nxt_cur_len >= MIN_EYE_TAPS);
                            end else begin
                                best_len_out <= best_len;
                                best_mid     <= best_start + (best_len >> 1);
                                eye_ok       <= (best_len >= MIN_EYE_TAPS);
                            end
                            st <= ST_PARK_INIT;
                        end else begin
                            st <= ST_SCAN_STEP0;
                        end
                    end else begin
                        cnt <= cnt + 1'b1;
                    end
                end

                ST_SCAN_STEP0: begin
                    dly_value <= 1'b0;
                    if (cnt[2]) begin
                        cnt <= 0;
                        st  <= ST_SCAN_STEP1;
                    end else begin
                        cnt <= cnt + 1'b1;
                    end
                end

                ST_SCAN_STEP1: begin
                    dly_value <= 1'b1;
                    if (cnt[2]) begin
                        tap <= tap + 7'd1;
                        cnt <= 0;
                        st  <= ST_SCAN_SETTLE;
                    end else begin
                        cnt <= cnt + 1'b1;
                    end
                end

                // Reset IODELAY back to tap 0 before stepping to best_mid
                ST_PARK_INIT: begin
                    if (!eye_ok) begin
                        done <= 1'b1;
                        st   <= ST_DONE;
                    end else begin
                        dly_sdtap <= 1'b0;
                        dly_value <= 1'b1;
                        if (cnt[6]) begin
                            dly_sdtap <= 1'b1;
                            park_cnt  <= 7'd0;
                            cnt       <= 0;
                            st        <= (best_mid == 7'd0) ? ST_CHK_SETTLE : ST_PARK_STEP0;
                        end else begin
                            cnt <= cnt + 1'b1;
                        end
                    end
                end

                ST_PARK_STEP0: begin
                    dly_value <= 1'b0;
                    if (cnt[2]) begin
                        cnt <= 0;
                        st  <= ST_PARK_STEP1;
                    end else begin
                        cnt <= cnt + 1'b1;
                    end
                end

                ST_PARK_STEP1: begin
                    dly_value <= 1'b1;
                    if (cnt[2]) begin
                        cnt <= 0;
                        if (park_cnt + 7'd1 == best_mid) begin
                            park_cnt <= park_cnt + 7'd1;
                            st       <= ST_CHK_SETTLE;
                        end else begin
                            park_cnt <= park_cnt + 7'd1;
                            st       <= ST_PARK_STEP0;
                        end
                    end else begin
                        cnt <= cnt + 1'b1;
                    end
                end

                // Phase 2: settle at parked tap, lock sync, verify 2^CHECK_LOG2 words
                ST_CHK_SETTLE: begin
                    if (cnt[7]) begin
                        cnt <= 0;
                        st  <= ST_CHK_SEARCH;
                    end else begin
                        cnt <= cnt + 1'b1;
                    end
                end

                ST_CHK_SEARCH: begin
                    if (any_hit) begin
                        bit_off  <= hit_off;
                        word_idx <= 8'd2;
                        lfsr     <= SEED;
                        locked   <= 1'b1;
                        bit_err  <= 32'd0;
                        word_err <= 32'd0;
                        cnt      <= 0;
                        st       <= ST_CHK_RUN;
                    end else if (cnt[10]) begin
                        // 1024 PCLKs (4 frames) without sync
                        locked   <= 1'b0;
                        word_err <= 32'hFFFF_FFFF;
                        bit_err  <= 32'hFFFF_FFFF;
                        done     <= 1'b1;
                        st       <= ST_DONE;
                    end else begin
                        cnt <= cnt + 1'b1;
                    end
                end

                ST_CHK_RUN: begin
                    word_idx <= word_idx + 8'd1;
                    if (word_idx == 8'd0)
                        lfsr <= SEED;
                    else if (word_idx >= 8'd2)
                        lfsr <= lfsr15_step10(lfsr);
                    if (word_bad) begin
                        if (word_err != 32'hFFFF_FFFF)
                            word_err <= word_err + 32'd1;
                        if (bit_err[31:4] != 28'hFFF_FFFF)
                            bit_err <= bit_err + {28'd0, diff_b};
                        else
                            bit_err <= 32'hFFFF_FFFF;
                    end
                    if (cnt[CHECK_LOG2]) begin
                        done <= 1'b1;
                        st   <= ST_DONE;
                    end else begin
                        cnt <= cnt + 1'b1;
                    end
                end

                ST_DONE: begin
                    if (locked && eye_ok) begin
                        word_idx <= word_idx + 8'd1;
                        if (word_idx == 8'd0)
                            lfsr <= SEED;
                        else if (word_idx >= 8'd2)
                            lfsr <= lfsr15_step10(lfsr);
                        if (word_bad) begin
                            post_err <= 1'b1;
                            if (word_err != 32'hFFFF_FFFF)
                                word_err <= word_err + 32'd1;
                            if (bit_err[31:4] != 28'hFFF_FFFF)
                                bit_err <= bit_err + {28'd0, diff_b};
                            else
                                bit_err <= 32'hFFFF_FFFF;
                        end
                    end
                end

                default: st <= ST_DONE;
            endcase
        end
    end
endmodule

module top (
    input  wire       clk,
    input  wire       tmds_clk_p, tmds_clk_n,
    input  wire [2:0] tmds_d_p,   tmds_d_n,
    output wire       TXD
);

    // Power-on reset in 27 MHz board clock domain
    reg [4:0] por = 5'd0;
    always @(posedge clk) if (!por[4]) por <= por + 5'd1;
    wire rst_sys = !por[4];

    // Forwarded 126 MHz DDR clock on GCLK pair 35/36
    wire serial_clk;
    TLVDS_IBUF rx_clk_ibuf (.O(serial_clk), .I(tmds_d_p[0]), .IB(tmds_d_n[0]));

    wire pclk;
    CLKDIV #(.DIV_MODE("5")) rx_div (
        .HCLKIN(serial_clk), .RESETN(!rst_sys), .CALIB(1'b0), .CLKOUT(pclk)
    );

    wire [2:0]  data_raw, data_dly, sdtap, setn, value;
    wire [9:0]  q [0:2];
    wire [2:0]  done_p, eye_ok_p, locked_p, post_err_p;
    wire [31:0] bit_err_p [0:2];
    wire [31:0] word_err_p [0:2];
    wire [6:0]  best_mid_p [0:2];
    wire [7:0]  best_len_p [0:2];

    localparam [14:0] SEED0 = 15'h5A3C;
    localparam [14:0] SEED1 = 15'h3C6A;
    localparam [14:0] SEED2 = 15'h6A53;

    // data lane 0 arrives on the HDMI clock pair, lanes 1 and 2 on their own pairs
    wire [2:0] pad_p = {tmds_d_p[2:1], tmds_clk_p};
    wire [2:0] pad_n = {tmds_d_n[2:1], tmds_clk_n};

    genvar i;
    generate for (i = 0; i < 3; i = i + 1) begin : rx_lane
        TLVDS_IBUF rx_d (.O(data_raw[i]), .I(pad_p[i]), .IB(pad_n[i]));
        IODELAY #(.C_STATIC_DLY(0)) dly (
            .DI(data_raw[i]), .SDTAP(sdtap[i]), .SETN(setn[i]), .VALUE(value[i]),
            .DO(data_dly[i])
        );
        IDES10 #(.GSREN("false"), .LSREN("true")) ides (
            .D(data_dly[i]), .FCLK(serial_clk), .PCLK(pclk), .CALIB(1'b0), .RESET(rst_sys),
            .Q0(q[i][0]), .Q1(q[i][1]), .Q2(q[i][2]), .Q3(q[i][3]), .Q4(q[i][4]),
            .Q5(q[i][5]), .Q6(q[i][6]), .Q7(q[i][7]), .Q8(q[i][8]), .Q9(q[i][9])
        );
        lane_centered_checker #(
            .SEED((i == 0) ? SEED0 : (i == 1) ? SEED1 : SEED2)
        ) chk (
            .pclk(pclk), .rst(rst_sys), .q(q[i]),
            .dly_sdtap(sdtap[i]), .dly_setn(setn[i]), .dly_value(value[i]),
            .done(done_p[i]), .eye_ok(eye_ok_p[i]), .locked(locked_p[i]),
            .post_err(post_err_p[i]),
            .bit_err(bit_err_p[i]), .word_err(word_err_p[i]),
            .best_mid(best_mid_p[i]), .best_len_out(best_len_p[i])
        );
    end endgenerate

    reg [2:0]  done_s1, done_s2;
    reg [2:0]  eye_s1, eye_s2;
    reg [2:0]  lock_s1, lock_s2;
    reg [2:0]  perr_s1, perr_s2;
    reg [31:0] berr_s [0:2];
    reg [31:0] werr_s [0:2];

    always @(posedge clk) begin
        done_s1 <= done_p;     done_s2 <= done_s1;
        eye_s1  <= eye_ok_p;   eye_s2  <= eye_s1;
        lock_s1 <= locked_p;   lock_s2 <= lock_s1;
        perr_s1 <= post_err_p; perr_s2 <= perr_s1;
        berr_s[0] <= bit_err_p[0];   berr_s[1] <= bit_err_p[1];   berr_s[2] <= bit_err_p[2];
        werr_s[0] <= word_err_p[0];  werr_s[1] <= word_err_p[1];  werr_s[2] <= word_err_p[2];
    end

    wire [2:0] lane_pass;
    assign lane_pass[0] = done_s2[0] && eye_s2[0] && lock_s2[0] && !perr_s2[0] && (berr_s[0] == 32'd0);
    assign lane_pass[1] = done_s2[1] && eye_s2[1] && lock_s2[1] && !perr_s2[1] && (berr_s[1] == 32'd0);
    assign lane_pass[2] = done_s2[2] && eye_s2[2] && lock_s2[2] && !perr_s2[2] && (berr_s[2] == 32'd0);

    reg [3:0]      row;
    reg [8*20-1:0] row_name;
    reg [3:0]      row_num;
    reg [71:0]     row_val;
    reg            row_on;

    always @* begin
        row_on = 1'b0; row_name = 0; row_num = 4'd0; row_val = 72'd0;
        case (row)
            4'd0: begin
                row_on = 1'b1; row_name = "lvds-loop"; row_num = 4'd0;
                row_val = {69'd0, lane_pass};
            end
            4'd1: begin
                row_on = 1'b1; row_name = "lvds-loop"; row_num = 4'd1;
                row_val = {3'd0, !done_s2[0], 2'd0, !lock_s2[0], !eye_s2[0], werr_s[0], berr_s[0]};
            end
            4'd2: begin
                row_on = 1'b1; row_name = "lvds-loop"; row_num = 4'd2;
                row_val = {3'd0, !done_s2[1], 2'd0, !lock_s2[1], !eye_s2[1], werr_s[1], berr_s[1]};
            end
            4'd3: begin
                row_on = 1'b1; row_name = "lvds-loop"; row_num = 4'd3;
                row_val = {3'd0, !done_s2[2], 2'd0, !lock_s2[2], !eye_s2[2], werr_s[2], berr_s[2]};
            end
            default: ;
        endcase
    end

    wire uart_ready;
    reg uart_valid;
    reg [7:0] uart_data;
    corescore_emitter_uart #(.clk_freq_hz(27_000_000), .baud_rate(115200)) uart (
        .i_clk(clk), .i_rst(rst_sys), .i_data(uart_data), .i_valid(uart_valid),
        .o_ready(uart_ready), .o_uart_tx(TXD)
    );

    function [7:0] hex(input [3:0] v);
        hex = v < 10 ? "0" + v : "a" - 10 + v;
    endfunction

    reg [8*18-1:0] row_hex;
    integer k;
    always @*
        for (k = 0; k < 18; k = k + 1)
            row_hex[8*k +: 8] = hex(row_val[4*k +: 4]);

    localparam LINE = 46;
    reg [8*LINE-1:0] line;
    reg [5:0] left;
    wire [7:0] head = line[8*LINE-1 -: 8];
    localparam PAUSE = 27 * 250000;
    reg [23:0] pause;

    always @(posedge clk) begin
        uart_valid <= 1'b0;
        if (rst_sys) begin
            row <= 4'd0; left <= 6'd0; pause <= 24'd0;
        end else if (left) begin
            if (head == 0 || (uart_ready && !uart_valid)) begin
                uart_data <= head;
                uart_valid <= head != 0;
                line <= line << 8;
                left <= left - 6'd1;
            end
        end else if (row[3]) begin
            if (pause != PAUSE) begin
                pause <= pause + 24'd1;
            end else begin
                pause <= 24'd0;
                line <= "--- tick ---\n";
                left <= LINE;
                row <= 4'd0;
            end
        end else begin
            if (row_on) begin
                line <= {row_name, " ", "0" + row_num, " = 0x", row_hex, "\n"};
                left <= LINE;
            end
            row <= row + 4'd1;
        end
    end
endmodule
`resetall
