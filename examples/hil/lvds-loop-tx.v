`default_nettype none
// lvds-loop transmitter, Tang Nano 9K (GW1N-9C): drives the HDMI connector through OSER10 and
// ELVDS_OBUF for hil/lvds-loop-rx.v on a Tang Nano 20K. See the lvds-loop section of the Makefile.
//   - tmds_d[0] (9K 71/70 -> 20K 35/36, a GCLK pair): the clock, 10'b0101010101 (126 MHz)
//   - data lanes 0..2 on tmds_clk, tmds_d[1], tmds_d[2] (9K 69/68, 73/72, 75/74 -> 20K 33/34,
//     37/38, 39/40): 256-word frames, words 0 and 1 the sync 10'h0FA, 10'h305, words 2..255 a
//     15-bit LFSR (x^15+x^14+1) stepped 10 bits per word, with a different seed per lane.
module top (
    input  wire       clk,        // 27 MHz board clock
    output wire       tmds_clk_p,
    output wire       tmds_clk_n,
    output wire [2:0] tmds_d_p,
    output wire [2:0] tmds_d_n
);
    // Power-on reset (same pattern as examples/hil.v, no button needed)
    reg [3:0] por_cnt = 4'd0;
    wire rst = !por_cnt[3];
    always @(posedge clk)
        if (rst) por_cnt <= por_cnt + 4'd1;

    wire serial_clk, pixel_clk, pll_lock;
    PLL480 pll (.clkin(clk), .clkout(serial_clk), .lock(pll_lock));
    CLKDIV #(.DIV_MODE("5")) clk_div (
        .CLKOUT(pixel_clk), .HCLKIN(serial_clk), .RESETN(pll_lock)
    );

    wire pclk_rst = rst || !pll_lock;

    // Synchronize reset release into pixel_clk domain
    reg [2:0] prst_sr = 3'b111;
    always @(posedge pixel_clk or posedge pclk_rst)
        if (pclk_rst) prst_sr <= 3'b111;
        else          prst_sr <= {prst_sr[1:0], 1'b0};
    wire prst = prst_sr[2];

    function [14:0] lfsr15_step10(input [14:0] s);
        integer k;
        begin
            lfsr15_step10 = s;
            for (k = 0; k < 10; k = k + 1)
                lfsr15_step10 = {lfsr15_step10[13:0], lfsr15_step10[14] ^ lfsr15_step10[13]};
        end
    endfunction

    localparam [9:0] SYNC0 = 10'h0FA; // 0011111010
    localparam [9:0] SYNC1 = 10'h305; // 1100000101

    reg [7:0]  word_idx;
    reg [14:0] lfsr0, lfsr1, lfsr2;
    reg [9:0]  w0, w1, w2;

    always @(posedge pixel_clk) begin
        if (prst) begin
            word_idx <= 8'd0;
            lfsr0    <= 15'h5A3C;
            lfsr1    <= 15'h3C6A;
            lfsr2    <= 15'h6A53;
            w0       <= SYNC0;
            w1       <= SYNC0;
            w2       <= SYNC0;
        end else begin
            word_idx <= word_idx + 8'd1;
            if (word_idx == 8'd0) begin
                w0    <= SYNC0;
                w1    <= SYNC0;
                w2    <= SYNC0;
                lfsr0 <= 15'h5A3C;
                lfsr1 <= 15'h3C6A;
                lfsr2 <= 15'h6A53;
            end else if (word_idx == 8'd1) begin
                w0 <= SYNC1;
                w1 <= SYNC1;
                w2 <= SYNC1;
            end else begin
                w0    <= lfsr0[9:0];
                w1    <= lfsr1[9:0];
                w2    <= lfsr2[9:0];
                lfsr0 <= lfsr15_step10(lfsr0);
                lfsr1 <= lfsr15_step10(lfsr1);
                lfsr2 <= lfsr15_step10(lfsr2);
            end
        end
    end

    // Clock lane via OSER10 so its IOLOGIC path matches the data lanes
    wire ser_clk;
    OSER10 ser_clk_inst (
        .PCLK(pixel_clk), .FCLK(serial_clk), .RESET(prst),
        .D0(1'b1), .D1(1'b0), .D2(1'b1), .D3(1'b0), .D4(1'b1),
        .D5(1'b0), .D6(1'b1), .D7(1'b0), .D8(1'b1), .D9(1'b0),
        .Q(ser_clk)
    );
    ELVDS_OBUF clk_out (.I(ser_clk), .O(tmds_d_p[0]), .OB(tmds_d_n[0]));

    // data lane 0 leaves on the HDMI clock pair, lanes 1 and 2 on their own pairs
    wire [2:0] pad_p, pad_n;
    assign {tmds_d_p[2:1], tmds_clk_p} = pad_p;
    assign {tmds_d_n[2:1], tmds_clk_n} = pad_n;

    wire [2:0] ser_d;
    wire [9:0] w_lane [0:2];
    assign w_lane[0] = w0;
    assign w_lane[1] = w1;
    assign w_lane[2] = w2;

    genvar i;
    generate for (i = 0; i < 3; i = i + 1) begin : lane
        OSER10 ser_d_inst (
            .PCLK(pixel_clk), .FCLK(serial_clk), .RESET(prst),
            .D0(w_lane[i][0]), .D1(w_lane[i][1]), .D2(w_lane[i][2]), .D3(w_lane[i][3]), .D4(w_lane[i][4]),
            .D5(w_lane[i][5]), .D6(w_lane[i][6]), .D7(w_lane[i][7]), .D8(w_lane[i][8]), .D9(w_lane[i][9]),
            .Q(ser_d[i])
        );
        ELVDS_OBUF d_out (.I(ser_d[i]), .O(pad_p[i]), .OB(pad_n[i]));
    end endgenerate
endmodule
`resetall
