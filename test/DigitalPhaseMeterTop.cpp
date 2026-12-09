// DigitalPhaseMeterTop（FPGA 实现）的 Verilator 测试（顶层 IP：AXI4-Lite 寄存器通路 + 测量 + 输入源切换）
//
// 被测对象是 Chisel 生成的 DigitalPhaseMeterTop（build/chisel/DigitalPhaseMeterTop/，与综合、
// xsim 联调消费同一份 FPGA 产物）。生成入口按默认 Config.fpga 生成这一份同步复位实现：
// 没有平台宏、没有包装层，产物目录里只有 DigitalPhaseMeterTop 一个顶层，Verilator 自动识别。
//
// 用例本体（复位/寄存器默认值、测量与中断时序、结果覆盖与丢失计数、clear / forceStop、
// 信号源切换……）与 ASIC 版完全共用 test/DigitalPhaseMeterTop.cppm：两个实现是同一份 Chisel
// 代码、行为相同，只有 PS↔PL 的传输接口不同（这里用 AXI4-Lite，ASIC 版用 UART）。本文件只
// 提供：
//   - AXI4-Lite 的端口包装与 bus_t 实现（按 BD 里的真实基地址驱动、写地址/数据通道可交换）；
//   - bench_t（公共端口 + AXI 端口 + bus_t 实现）；
//   - DUT 类型、每个用例的 base name 与时钟集合；
//   - 传输接口特有的用例（写数据通道先到）。
//
// 无关 AXI 时序的覆盖都在公共模块里，这里不再重复；依赖真实 MMCME2_ADV 的联调仍在
// sim/tb_src_handoff.sv 里用 xsim 跑。
//
// 数据通道是 GPIO 式的寄存器：一次测量的结果只有 4 个字，锁存在 ControlRegs 的只读寄存器里，
// PS 收到中断后读走即可，IP 内部没有 BRAM，对外也只有 s_axi_lite 一个 AXI4-Lite 从口。

#include <verilator_fwd.hpp>
#include "doctest_macros.hpp"
import verilator_utils.full;
import DigitalPhaseMeterTopCommon;
#include <DigitalPhaseMeterTopVerilator.h>
#include <verilator_bwd.hpp>

namespace
{
    using namespace verilator_utils;
    using namespace dpm_top_test;
    using dut_t = DigitalPhaseMeterTopVerilator;
    using dut_context_t = dut_context<dut_t, VerilatedFstC>;

    /// IP 在 BD 里的基地址（`vivado/create_bd.tcl` 的 M00_AXI → 0x43C0_0000）。
    ///
    /// 激励必须按**真实地址**（基地址 + 偏移）驱动：AXI 互连不剥离基地址，slave 看到的是完整
    /// 32 位地址。按裸偏移（`offset`）驱动就测不出「窗口判断误用高位地址」这类缺陷。
    constexpr std::uint32_t ip_base{0x43C0'0000u};

    [[nodiscard]] constexpr std::uint32_t ip_addr(std::uint32_t offset) { return ip_base + offset; }

    /// AXI 单笔事务的握手超时（低速时钟周期数）
    constexpr std::size_t axi_timeout{32zu};

    /// AXI4-Lite 从口端口包装
    struct transport_port_t
    {
        vector_slice<IData> awaddr;
        vector_slice<CData> awprot;
        bit_slice<CData> awvalid;
        bit_slice<CData> awready;
        vector_slice<IData> wdata;
        vector_slice<CData> wstrb;
        bit_slice<CData> wvalid;
        bit_slice<CData> wready;
        vector_slice<CData> bresp;
        bit_slice<CData> bvalid;
        bit_slice<CData> bready;
        vector_slice<IData> araddr;
        vector_slice<CData> arprot;
        bit_slice<CData> arvalid;
        bit_slice<CData> arready;
        vector_slice<IData> rdata;
        vector_slice<CData> rresp;
        bit_slice<CData> rvalid;
        bit_slice<CData> rready;

        explicit transport_port_t(dut_t& dut) :
            awaddr{dut.s_axi_lite_awaddr, 32zu, dec_unsigned}, awprot{dut.s_axi_lite_awprot, 3zu, dec_unsigned},
            awvalid{dut.s_axi_lite_awvalid, boolean}, awready{dut.s_axi_lite_awready, boolean},
            wdata{dut.s_axi_lite_wdata, 32zu, dec_unsigned}, wstrb{dut.s_axi_lite_wstrb, 4zu, dec_unsigned},
            wvalid{dut.s_axi_lite_wvalid, boolean}, wready{dut.s_axi_lite_wready, boolean},
            bresp{dut.s_axi_lite_bresp, 2zu, dec_unsigned}, bvalid{dut.s_axi_lite_bvalid, boolean},
            bready{dut.s_axi_lite_bready, boolean}, araddr{dut.s_axi_lite_araddr, 32zu, dec_unsigned},
            arprot{dut.s_axi_lite_arprot, 3zu, dec_unsigned}, arvalid{dut.s_axi_lite_arvalid, boolean},
            arready{dut.s_axi_lite_arready, boolean}, rdata{dut.s_axi_lite_rdata, 32zu, dec_unsigned},
            rresp{dut.s_axi_lite_rresp, 2zu, dec_unsigned}, rvalid{dut.s_axi_lite_rvalid, boolean},
            rready{dut.s_axi_lite_rready, boolean}
        {
        }
    };

    /// 用 AXI4-Lite 从口实现 bus_t：每个寄存器访问都是一笔真实事务
    class axi_bus_t final : public bus_t
    {
    public:
        axi_bus_t(port_t& port, transport_port_t& transport) : port_{port}, transport_{transport} {}

        using bus_t::write;

        void idle() override
        {
            transport_.awaddr = 0;
            transport_.awprot = 0;
            transport_.awvalid = 0;
            transport_.wdata = 0;
            transport_.wstrb = 0;
            transport_.wvalid = 0;
            transport_.bready = 1;
            transport_.araddr = 0;
            transport_.arprot = 0;
            transport_.arvalid = 0;
            transport_.rready = 1;
        }

        [[nodiscard]] task<std::uint32_t> read(std::uint32_t offset) override
        {
            // 在下降沿等地址通道空闲，然后驱动；下一个上升沿握手（arready 被从口组合拉低）
            while(true)
            {
                co_await port_.stimulate();
                if(transport_.arready != 0u) { break; }
            }
            transport_.araddr = ip_addr(offset);
            transport_.arvalid = 1;

            std::uint32_t value{};
            bool received{};
            for(std::size_t i{0zu}; i != axi_timeout && !received; ++i)
            {
                co_await verify_at(port_.clock, [&] {
                    if(transport_.rvalid != 0u)
                    {
                        received = true;
                        value = static_cast<std::uint32_t>(transport_.rdata);
                        CHECK_EQ(static_cast<std::uint32_t>(transport_.rresp), 0u);
                    }
                });
            }
            co_await port_.stimulate();
            transport_.arvalid = 0;
            CHECK_MESSAGE(received, "AXI 读响应超时");
            co_return value;
        }

        task<void> write(std::uint32_t offset, std::uint32_t data, std::uint32_t strb) override
        {
            // 先写地址通道
            while(true)
            {
                co_await port_.stimulate();
                if(transport_.awready != 0u) { break; }
            }
            transport_.awaddr = ip_addr(offset);
            transport_.awvalid = 1;
            co_await wait_verify(port_.clock);
            co_await port_.stimulate();
            transport_.awvalid = 0;

            // 再写数据通道
            while(true)
            {
                co_await port_.stimulate();
                if(transport_.wready != 0u) { break; }
            }
            transport_.wdata = data;
            transport_.wstrb = strb;
            transport_.wvalid = 1;
            co_await wait_verify(port_.clock);
            co_await port_.stimulate();
            transport_.wvalid = 0;

            co_await wait_write_response();
        }

        /// 复位期间从口必须拉低所有 ready：若此时接受请求却无法给出响应，主机会永久挂起。
        /// 复位期间持续发请求，从口仍不得握手。
        [[nodiscard]] task<void> assert_reset_idle(port_t& port) override
        {
            CHECK_EQ(transport_.awready, 0u);
            CHECK_EQ(transport_.wready, 0u);
            CHECK_EQ(transport_.arready, 0u);
            CHECK_EQ(transport_.bvalid, 0u);
            CHECK_EQ(transport_.rvalid, 0u);

            transport_.arvalid = 1;
            transport_.awvalid = 1;
            co_await port.stimulate(4zu);
            CHECK_EQ(transport_.arready, 0u);
            CHECK_EQ(transport_.awready, 0u);
            co_await port.stimulate();
            transport_.arvalid = 0;
            transport_.awvalid = 0;
        }

        /// 写数据通道先到（AXI 允许的另一种顺序）：从口必须各自锁存，两个通道都到齐后生效。
        /// 这是 AXI 传输特有的时序，只有 FPGA 版需要测。
        task<void> write_data_first(std::uint32_t offset, std::uint32_t data)
        {
            while(true)
            {
                co_await port_.stimulate();
                if(transport_.wready != 0u) { break; }
            }
            transport_.wdata = data;
            transport_.wstrb = 0xFu;
            transport_.wvalid = 1;
            co_await wait_verify(port_.clock);
            co_await port_.stimulate();
            transport_.wvalid = 0;

            while(true)
            {
                co_await port_.stimulate();
                if(transport_.awready != 0u) { break; }
            }
            transport_.awaddr = ip_addr(offset);
            transport_.awvalid = 1;
            co_await wait_verify(port_.clock);
            co_await port_.stimulate();
            transport_.awvalid = 0;

            co_await wait_write_response();
        }

    private:
        /// 等写响应：bready 常为 1，bvalid 只保持一个低速周期，因此在上升沿之后评估时采样
        [[nodiscard]] task<void> wait_write_response() const
        {
            bool responded{};
            for(std::size_t i{0zu}; i != axi_timeout && !responded; ++i)
            {
                co_await verify_at(port_.clock, [&] {
                    if(transport_.bvalid != 0u)
                    {
                        responded = true;
                        CHECK_EQ(static_cast<std::uint32_t>(transport_.bresp), 0u);
                    }
                });
            }
            CHECK_MESSAGE(responded, "AXI 写响应超时");
        }

        port_t& port_;
        transport_port_t& transport_;
    };

    /// 公共用例的测试台：公共端口 + AXI 端口 + bus 实现
    struct bench_t
    {
        using dut_t = DigitalPhaseMeterTopVerilator;

        port_t port;
        transport_port_t transport;
        axi_bus_t bus;

        explicit bench_t(dut_t& dut) : port{dut}, transport{dut}, bus{port, transport} {}
    };
}  // namespace

TEST_SUITE("DigitalPhaseMeterTop")
{
    TEST_CASE("reset keeps the AXI slave idle and returns control/status registers to their defaults")
    { run_case<bench_t>("DigitalPhaseMeterTop.reset", all_clocks, &reset_defaults); }

    TEST_CASE("byte strobes, trigger-byte gating and unmapped offsets are handled correctly")
    { run_case<bench_t>("DigitalPhaseMeterTop.regs", all_clocks, &register_access); }

    TEST_CASE("GATE_TARGET accepts write-data-first ordering")
    {
        dut_context_t ctx{ctx_opt};
        ctx.set_base_name("DigitalPhaseMeterTop.data_first");
        bench_t bench{ctx.dut()};
        ctx.add_task(generate_clock(bench.port.clock, clock_period));
        ctx.add_task(generate_clock(bench.port.dsp_clock, dsp_period));
        ctx.add_task(generate_clock(bench.port.ext_sig1, external_period));
        ctx.add_task(generate_clock(bench.port.ext_sig2, external_period, external_offset));
        ctx.add_task(generate_clock(bench.port.int_sig1, internal_period));
        ctx.add_task(generate_clock(bench.port.int_sig2, internal_period, internal_offset));

        const auto scenario{[&] -> task<void> {
            co_await init_dut(bench.port, bench.bus);
            co_await bench.bus.write_data_first(reg_gate_target, gate_slow);
            const std::uint32_t value{co_await bench.bus.read(reg_gate_target)};
            CHECK_EQ(value, gate_slow);

            co_await bench.port.stimulate(2zu);
            co_await eval_finish();
        }};
        ctx.add_task(scenario());

        ctx.loop_until_finish(20_ms);
        MESSAGE(ctx.stats());
    }

    TEST_CASE("AXI read/write responses are held until the host accepts them")
    {
        // AXI 允许主机延迟接收 B/R 响应：valid 与数据必须保持到握手，不能丢响应、不能变数据。
        // 同时覆盖从口的两个 ready 输入为 0 时 valid 仍有效的情况。
        dut_context_t ctx{ctx_opt};
        ctx.set_base_name("DigitalPhaseMeterTop.backpressure");
        bench_t bench{ctx.dut()};
        ctx.add_task(generate_clock(bench.port.clock, clock_period));
        ctx.add_task(generate_clock(bench.port.dsp_clock, dsp_period));
        ctx.add_task(generate_clock(bench.port.ext_sig1, external_period));
        ctx.add_task(generate_clock(bench.port.ext_sig2, external_period, external_offset));
        ctx.add_task(generate_clock(bench.port.int_sig1, internal_period));
        ctx.add_task(generate_clock(bench.port.int_sig2, internal_period, internal_offset));

        const auto scenario{[&] -> task<void> {
            co_await init_dut(bench.port, bench.bus);
            auto& transport = bench.transport;

            // ---- 写响应背压：bready=0 时 bvalid/bresp 必须保持 ----
            transport.bready = 0;
            transport.awaddr = ip_addr(reg_gate_target);
            transport.awvalid = 1;
            transport.wdata = gate_slow;
            transport.wstrb = 0xF;
            transport.wvalid = 1;
            for(std::size_t i{0zu}; i != axi_timeout && transport.bvalid == 0u; ++i) { co_await bench.port.stimulate(); }
            CHECK_EQ(transport.bvalid, 1u);
            for(std::size_t i{0zu}; i != 4zu; ++i)
            {
                CHECK_EQ(transport.bvalid, 1u);
                CHECK_EQ(static_cast<std::uint32_t>(transport.bresp), 0u);
                co_await bench.port.stimulate();
            }
            transport.awvalid = 0;
            transport.wvalid = 0;
            transport.bready = 1;
            for(std::size_t i{0zu}; i != axi_timeout && transport.bvalid != 0u; ++i) { co_await bench.port.stimulate(); }
            CHECK_EQ(transport.bvalid, 0u);
            CHECK_EQ(co_await bench.bus.read(reg_gate_target), gate_slow);

            // ---- 读响应背压：rready=0 时 rvalid/rdata 必须保持 ----
            transport.rready = 0;
            transport.araddr = ip_addr(reg_gate_target);
            transport.arvalid = 1;
            for(std::size_t i{0zu}; i != axi_timeout && transport.rvalid == 0u; ++i) { co_await bench.port.stimulate(); }
            CHECK_EQ(transport.rvalid, 1u);
            const auto captured{static_cast<std::uint32_t>(transport.rdata)};
            CHECK_EQ(captured, gate_slow);
            for(std::size_t i{0zu}; i != 4zu; ++i)
            {
                CHECK_EQ(transport.rvalid, 1u);
                CHECK_EQ(static_cast<std::uint32_t>(transport.rdata), captured);
                co_await bench.port.stimulate();
            }
            transport.arvalid = 0;
            transport.rready = 1;
            for(std::size_t i{0zu}; i != axi_timeout && transport.rvalid != 0u; ++i) { co_await bench.port.stimulate(); }
            CHECK_EQ(transport.rvalid, 0u);

            co_await bench.port.stimulate(2zu);
            co_await eval_finish();
        }};
        ctx.add_task(scenario());

        ctx.loop_until_finish(20_ms);
        MESSAGE(ctx.stats());
    }

    TEST_CASE("a measurement raises busy, sets the interrupt and latches a valid record")
    { run_case<bench_t>("DigitalPhaseMeterTop.start", all_clocks, &measurement_record); }

    TEST_CASE("clearing the interrupt keeps resultValid and writes to read-only registers are ignored")
    { run_case<bench_t>("DigitalPhaseMeterTop.irq_clear", all_clocks, &irq_clear_readonly); }

    TEST_CASE("a second measurement with a shorter gate updates the result registers")
    { run_case<bench_t>("DigitalPhaseMeterTop.second", all_clocks, &second_measurement); }

    TEST_CASE("only the latest result is kept and overwrites increment LOST_COUNT")
    { run_case<bench_t>("DigitalPhaseMeterTop.lost", all_clocks, &latest_result_lost); }

    TEST_CASE("CTRL.clear resets the result area and restarts the sequence")
    { run_case<bench_t>("DigitalPhaseMeterTop.clear", all_clocks, &clear_result_area); }

    TEST_CASE("the interrupt pin is gated by irqEnable while the pending flag stays set")
    { run_case<bench_t>("DigitalPhaseMeterTop.irq_gate", all_clocks, &irq_gate); }

    TEST_CASE("the gate target is latched when the measurement starts")
    { run_case<bench_t>("DigitalPhaseMeterTop.gate_latch", all_clocks, &gate_latch); }

    TEST_CASE("a start request while busy is ignored")
    { run_case<bench_t>("DigitalPhaseMeterTop.double_start", all_clocks, &double_start); }

    TEST_CASE("the internal signal source can be selected and switched back to the external input")
    { run_case<bench_t>("DigitalPhaseMeterTop.signal_source", all_clocks, &signal_source); }

    TEST_CASE("CTRL.clear while busy resets the result area and the in-flight measurement completes")
    { run_case<bench_t>("DigitalPhaseMeterTop.busy_clear", all_clocks, &busy_clear); }

    TEST_CASE("CTRL.forceStop aborts a stuck measurement, clears busy and allows a new one")
    { run_case<bench_t>("DigitalPhaseMeterTop.force_stop", internal_clock_only, &force_stop); }

    TEST_CASE("a second reset returns status/configuration to their defaults but keeps measurement results")
    { run_case<bench_t>("DigitalPhaseMeterTop.second_reset", all_clocks, &second_reset); }
}
