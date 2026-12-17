`default_nettype none

// Shadow SRAM (RAM16SDP4) self-test: one 16x4 RAM with non-zero INIT_0..3
// checked against a 16x4 flip-flop model initialized from the same constants,
// driven entirely from fabric logic.
//
// Phases:
//   init  (bit 0) read all 16 addresses with WRE=0, verify INIT_0..3
//   write (bit 1) write wdata1(a) to every address with fabric-gated WRE:
//                 even steps assert WRE=1 while reading a-1; odd steps hold
//                 WRE=0 with ~wdata1(a) on DI while reading a, so the next
//                 step's read of a catches any write leak during WRE=0
//   rdw   (bit 2) read-during-write at the same address (RAD==WAD): even
//                 steps assert WRE=1 with wdata2(a) = ~wdata1(a) (all 4 bits
//                 flip) and check DO still shows old wdata1(a) before the
//                 clock edge; odd steps hold WRE=0 and check DO now shows
//                 wdata2(a)
//   read  (bit 3) read all 16 addresses back with WRE=0
//   done  (bit 4) the sequence finished
//
// Each phase bit is set when that phase was checked at least once and never
// mismatched. Expected pass mask: 5'b11111 (0x1f).

module ssram_test (
	input wire clk,
	input wire rst,
	output wire [4:0] pass
);
	// Per-address 4-bit pattern: each bit depends on all four address bits
	// and yields a distinct, balanced 16-bit INIT_0..3 plane.
	function [3:0] pat(input [3:0] k);
		begin
			pat[0] = (^k) ^ (k[3] & ~k[0]);
			pat[1] = k[0] ^ k[2] ^ (k[3] & k[1]) ^ 1'b1;
			pat[2] = k[1] ^ k[3] ^ (~k[2] & k[0]);
			pat[3] = k[2] ^ (~k[3] & k[1]) ^ k[0] ^ 1'b1;
		end
	endfunction

	function [15:0] init_plane(input integer b);
		integer k;
		reg [3:0] p;
		begin
			init_plane = 0;
			for (k = 0; k < 16; k = k + 1) begin
				p = pat(k[3:0]);
				init_plane[k] = p[b];
			end
		end
	endfunction

	// Write patterns: both differ from pat(k) at every address and flip 8/16
	// times on each bit lane; wdata2 = ~wdata1 flips all 4 bits on every write.
	function [3:0] wdata1(input [3:0] k);
		wdata1 = pat(k ^ 4'h3) ^ 4'h1;
	endfunction

	function [3:0] wdata2(input [3:0] k);
		wdata2 = ~wdata1(k);
	endfunction

	localparam [15:0] INIT_0 = init_plane(0);
	localparam [15:0] INIT_1 = init_plane(1);
	localparam [15:0] INIT_2 = init_plane(2);
	localparam [15:0] INIT_3 = init_plane(3);

	localparam [2:0] P_INIT = 3'd0;
	localparam [2:0] P_WR   = 3'd1;
	localparam [2:0] P_RDW  = 3'd2;
	localparam [2:0] P_RD   = 3'd3;
	localparam [2:0] P_DONE = 3'd4;

	reg [2:0] phase;
	reg [4:0] step;

	reg [3:0] rad, wad, di;
	reg wre;
	wire [3:0] addr = step[4:1];

	always @* begin
		rad = 4'd0;
		wad = 4'd0;
		di  = 4'd0;
		wre = 1'b0;
		if (!rst) begin
			case (phase)
			P_INIT: begin
				rad = step[3:0];
				wad = ~step[3:0];
				di  = ~pat(step[3:0]);
				wre = 1'b0;
			end
			P_WR: begin
				wad = addr;
				if (!step[0]) begin
					wre = 1'b1;
					di  = wdata1(addr);
					rad = addr - 4'd1;
				end else begin
					wre = 1'b0;
					di  = ~wdata1(addr);
					rad = addr;
				end
			end
			P_RDW: begin
				wad = addr;
				rad = addr;
				if (!step[0]) begin
					wre = 1'b1;
					di  = wdata2(addr);
				end else begin
					wre = 1'b0;
					di  = wdata1(addr);
				end
			end
			P_RD: begin
				rad = step[3:0];
				wad = step[3:0] ^ 4'ha;
				di  = ~wdata2(step[3:0]);
				wre = 1'b0;
			end
			default: ;
			endcase
		end
	end

	wire [3:0] dout;
	RAM16SDP4 #(
		.INIT_0(INIT_0),
		.INIT_1(INIT_1),
		.INIT_2(INIT_2),
		.INIT_3(INIT_3)
	) ram (
		.DI(di),
		.WAD(wad),
		.RAD(rad),
		.WRE(wre),
		.CLK(clk),
		.DO(dout)
	);

	reg [3:0] model [0:15];
	reg [3:0] seen, fail;
	integer i;

	wire last_step = (phase == P_INIT || phase == P_RD) ? (step == 5'd15) : (step == 5'd31);

	always @(posedge clk) begin
		if (rst) begin
			phase <= P_INIT;
			step  <= 5'd0;
			seen  <= 4'd0;
			fail  <= 4'd0;
			for (i = 0; i < 16; i = i + 1)
				model[i] <= {INIT_3[i], INIT_2[i], INIT_1[i], INIT_0[i]};
		end else if (phase != P_DONE) begin
			seen[phase[1:0]] <= 1'b1;
			if (dout != model[rad])
				fail[phase[1:0]] <= 1'b1;
			if (wre)
				model[wad] <= di;
			if (last_step) begin
				step  <= 5'd0;
				phase <= phase + 3'd1;
			end else begin
				step <= step + 5'd1;
			end
		end
	end

	assign pass = {phase == P_DONE, seen & ~fail};
endmodule
