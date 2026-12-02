// DigitalPhaseMeterTopA（ASIC 实现）的 Verilator 测试（顶层：UART 寄存器通路 + 测量 + 输入源切换）
//
// 被测对象是 Chisel 生成的 DigitalPhaseMeterTop（build/chisel/DigitalPhaseMeterTopA/，由
// `EmitDigitalPhaseMeterTopA` 按 Config.asic 生成）。它与 FPGA 版是同一份 Chisel 代码、行为
// 相同，只有 PS↔PL 的传输接口不同：ASIC 版用 UART 从口（`s_uart_rx` / `s_uart_tx`），FPGA
// 版用 AXI4-Lite 从口。因此用例本体全部来自 test/DigitalPhaseMeterTop.cppm，本文件只实现：
//   - UART 端口包装与 bus_t 实现（115200 8N1 帧，控制帧 + 4 字节小端数据，见 src/UartSlave.scala）；
//   - bench_t（公共端口 + UART 端口 + bus_t 实现）；
//   - DUT 类型、每个用例的 base name 与时钟集合。
//
// UART 帧语义（与 src/UartSlave.scala 一致）：
//   - 控制帧：低 4 位是字地址（字节地址 / 4），高 4 位是 strb；strb = 0 表示读，非 0 表示写；
//   - 写：随后连续发送 4 字节数据（小端），第 4 个字节接收完时产生寄存器写；
//   - 读：从设备在控制字节停止位采样后立刻进入发送态，连续发回 4 字节（小端）。
//
// 时间基准：Config.asic 沿用默认的 clockFrequency = 50MHz、uartBaudRate = 115200，因此每个
// 位时是 floor(50MHz / 115200) = 434 个输入时钟周期，与 UartRx / UartTx / UartSlave 的用例
// 使用同一组常数。一笔事务（控制帧 + 4 个数据帧）是 5 × 10 × 434 = 21700 个低速周期，
// 公共用例的闸门时间已经按这个量级取值（见 test/DigitalPhaseMeterTop.cppm 文件头）。
//
// 读响应的起始位几乎与我们的控制帧停止位同时开始（从设备在停止位采样后就发送），此时我们的
// 发送协程还在停止位里，不能像普通 UART 接收端那样「等线路空闲 → 等起始沿」。因此读控制帧的
// 发送在停止位期间就轮询 `s_uart_tx` 的下降沿，捕获响应起始位后再按位中心采样；后续 3 个
// 字节背靠背，按常规「等起始沿」同步。这样测试与具体响应延迟（只要小于两个位时）无关。

#include <verilator_fwd.hpp>
#include "doctest_macros.hpp"
import verilator_utils.full;
import DigitalPhaseMeterTopCommon;
#include <DigitalPhaseMeterTopAVerilator.h>
#include <verilator_bwd.hpp>

#include <array>
#include <cstddef>
#include <optional>

namespace
{
    using namespace verilator_utils;
    using namespace dpm_top_test;
    using dut_t = DigitalPhaseMeterTopAVerilator;
    using dut_context_t = dut_context<dut_t, VerilatedFstC, false>;

    /// 主时钟周期：20ns（50MHz），与 Config.asic 的 clockFrequency 对应
    constexpr auto period{20_ns};
    /// 波特率与分频参数（与 UartSlave 的生成入口一致）
    constexpr double baud_rate{115200.0};
    constexpr auto clock_frequency{50'000'000.0};
    /// 每个位时包含的输入时钟周期数：floor(50MHz / 115200) = 434
    constexpr std::size_t bit_cycles{static_cast<std::size_t>(clock_frequency / baud_rate)};
    /// 位时中心，用于对齐起始位并采样数据位
    constexpr std::size_t bit_center{bit_cycles / 2zu};
    /// 一帧的位时数：起始位 + 8 个数据位 + 停止位
    constexpr std::size_t frame_bits{10zu};

    static_assert(period == clock_period, "UART 测试的主时钟必须与公共用例的时钟一致");

    /// UART 从口端口包装
    struct transport_port_t
    {
        bit_slice<CData> rx;
        bit_slice<CData> tx;

        explicit transport_port_t(dut_t& dut) : rx{dut.s_uart_rx, boolean}, tx{dut.s_uart_tx, boolean} {}
    };

    /// 在 `rx` 上驱动一帧完整 8N1（LSB 在前）。返回时停止位的最后一个位时刚好走完，
    /// 线路仍保持停止位的高电平。
    task<void> send_byte(transport_port_t& transport, const bit_slice<CData>& clock, unsigned byte)
    {
        std::array<unsigned, frame_bits> levels{};
        levels[0] = 0u;
        for(auto index{0zu}; index != 8zu; ++index) { levels[index + 1zu] = (byte >> index) & 1u; }
        levels[frame_bits - 1zu] = 1u;

        co_await wait_stimulate(clock);
        transport.rx = levels[0];
        for(auto bit{0zu}; bit != frame_bits; ++bit)
        {
            if(bit != 0zu)
            {
                co_await wait_stimulate(clock);
                transport.rx = levels[bit];
            }
            for(auto cycle{0zu}; cycle != bit_cycles; ++cycle) { co_await wait_verify(clock); }
        }
    }

    /// 读到起始位下降沿之后，从起始位中心开始采样一整帧（起始位 + 8 数据位 + 停止位）。
    /// 调用时线路必须刚进入起始位（检测误差不超过一个时钟周期）。
    task<unsigned> receive_aligned_byte(const transport_port_t& transport, const bit_slice<CData>& clock)
    {
        co_await wait_verify(clock, bit_center - 1zu);
        CHECK_EQ(transport.tx, 0u);

        unsigned byte{0u};
        for(auto bit{0zu}; bit != 8zu; ++bit)
        {
            co_await wait_verify(clock, bit_cycles);
            byte |= (transport.tx == 1u ? 1u : 0u) << bit;
        }
        // 停止位
        co_await wait_verify(clock, bit_cycles);
        CHECK_EQ(transport.tx, 1u);
        co_return byte;
    }

    /// 等线路出现起始位下降沿，再按位中心接收一整帧；两个位时内没有起始沿时返回空。
    task<std::optional<unsigned>> receive_byte(const transport_port_t& transport, const bit_slice<CData>& clock)
    {
        std::size_t waited{0zu};
        while(transport.tx == 1u && waited != 2zu * bit_cycles)
        {
            co_await wait_verify(clock);
            ++waited;
        }
        if(transport.tx != 0u) { co_return std::nullopt; }

        co_return co_await receive_aligned_byte(transport, clock);
    }

    /// 发送读控制帧（strb = 0），并在控制帧停止位期间等待从设备的响应起始位。
    /// 返回时线路刚进入响应起始位。
    task<void> send_read_control(transport_port_t& transport, const bit_slice<CData>& clock, unsigned control)
    {
        // 起始位 + 8 个数据位（LSB 在前）
        co_await wait_stimulate(clock);
        transport.rx = 0u;
        for(auto cycle{0zu}; cycle != bit_cycles; ++cycle) { co_await wait_verify(clock); }
        for(auto index{0zu}; index != 8zu; ++index)
        {
            co_await wait_stimulate(clock);
            transport.rx = (control >> index) & 1u;
            for(auto cycle{0zu}; cycle != bit_cycles; ++cycle) { co_await wait_verify(clock); }
        }

        // 停止位：保持高电平，同时在停止位窗口内等响应的起始位。从设备在控制字节的停止位
        // 采样后立刻开始发送，因此起始沿通常就在停止位里；给两个位时的余量。
        transport.rx = 1u;
        bool start_seen{};
        for(std::size_t cycle{}; cycle != 2zu * bit_cycles; ++cycle)
        {
            co_await wait_verify(clock);
            if(transport.tx == 0u)
            {
                start_seen = true;
                break;
            }
        }
        CHECK_MESSAGE(start_seen, "UART 读响应没有起始位");
    }

    /// 用 UART 从口实现 bus_t：每个寄存器访问都是一笔真实的帧事务
    class uart_bus_t final : public bus_t
    {
    public:
        uart_bus_t(port_t& port, transport_port_t& transport) : port_{port}, transport_{transport} {}

        using bus_t::write;

        void idle() override { transport_.rx = 1; }

        [[nodiscard]] task<std::uint32_t> read(std::uint32_t offset) override
        {
            // 控制帧：strb = 0 表示读，低 4 位是字地址
            const auto control{(offset >> 2u) & 0xFu};
            co_await send_read_control(transport_, port_.clock, control);

            std::uint32_t value{};
            const auto first{co_await receive_aligned_byte(transport_, port_.clock)};
            value |= static_cast<std::uint32_t>(first);
            for(auto index{1zu}; index != 4zu; ++index)
            {
                const auto byte{co_await receive_byte(transport_, port_.clock)};
                CHECK_MESSAGE(byte.has_value(), "UART 读响应的数据字节超时");
                if(!byte.has_value()) { break; }
                value |= static_cast<std::uint32_t>(*byte) << (8zu * index);
            }

            // 等响应最后一帧发完、从设备回到空闲，再允许下一笔事务
            co_await wait_verify(port_.clock, bit_cycles);
            co_return value;
        }

        task<void> write(std::uint32_t offset, std::uint32_t data, std::uint32_t strb) override
        {
            // 控制帧：高 4 位是 strb，低 4 位是字地址；strb 非 0 表示写
            const auto control{((strb & 0xFu) << 4u) | ((offset >> 2u) & 0xFu)};
            co_await send_byte(transport_, port_.clock, control);
            for(auto index{0zu}; index != 4zu; ++index)
            {
                co_await send_byte(transport_, port_.clock, (data >> (8zu * index)) & 0xFFu);
            }

            // UART 没有写响应：寄存器写发生在最后一个数据字节的停止位采样之后，
            // 留几拍让写入落到寄存器堆再返回。
            co_await wait_verify(port_.clock, 8zu);
        }

        /// 复位期间 UART 发送线必须保持空闲高电平，且不能再发出任何字节
        [[nodiscard]] task<void> assert_reset_idle(port_t& port) override
        {
            transport_.rx = 1;
            for(auto cycle{0zu}; cycle != 8zu; ++cycle)
            {
                co_await wait_verify(port.clock);
                CHECK_EQ(transport_.tx, 1u);
            }
        }

    private:
        port_t& port_;
        transport_port_t& transport_;
    };

    /// 公共用例的测试台：公共端口 + UART 端口 + bus 实现
    struct bench_t
    {
        using dut_t = DigitalPhaseMeterTopAVerilator;

        port_t port;
        transport_port_t transport;
        uart_bus_t bus;

        explicit bench_t(dut_t& dut) : port{dut}, transport{dut}, bus{port, transport} {}
    };
}  // namespace

TEST_SUITE("DigitalPhaseMeterTopA")
{
    TEST_CASE("reset keeps the UART slave idle and returns control/status registers to their defaults")
    { run_case<bench_t>("DigitalPhaseMeterTopA.reset", all_clocks, &reset_defaults); }

    TEST_CASE("GATE_TARGET accepts byte strobes")
    { run_case<bench_t>("DigitalPhaseMeterTopA.regs", all_clocks, &register_access); }

    TEST_CASE("a measurement raises busy, sets the interrupt and latches a valid record")
    { run_case<bench_t>("DigitalPhaseMeterTopA.start", all_clocks, &measurement_record); }

    TEST_CASE("clearing the interrupt keeps resultValid and writes to read-only registers are ignored")
    { run_case<bench_t>("DigitalPhaseMeterTopA.irq_clear", all_clocks, &irq_clear_readonly); }

    TEST_CASE("a second measurement with a shorter gate updates the result registers")
    { run_case<bench_t>("DigitalPhaseMeterTopA.second", all_clocks, &second_measurement); }

    TEST_CASE("only the latest result is kept and overwrites increment LOST_COUNT")
    { run_case<bench_t>("DigitalPhaseMeterTopA.lost", all_clocks, &latest_result_lost); }

    TEST_CASE("CTRL.clear resets the result area and restarts the sequence")
    { run_case<bench_t>("DigitalPhaseMeterTopA.clear", all_clocks, &clear_result_area); }

    TEST_CASE("the interrupt pin is gated by irqEnable while the pending flag stays set")
    { run_case<bench_t>("DigitalPhaseMeterTopA.irq_gate", all_clocks, &irq_gate); }

    TEST_CASE("the gate target is latched when the measurement starts")
    { run_case<bench_t>("DigitalPhaseMeterTopA.gate_latch", all_clocks, &gate_latch); }

    TEST_CASE("a start request while busy is ignored")
    { run_case<bench_t>("DigitalPhaseMeterTopA.double_start", all_clocks, &double_start); }

    TEST_CASE("the internal signal source can be selected and switched back to the external input")
    { run_case<bench_t>("DigitalPhaseMeterTopA.signal_source", all_clocks, &signal_source); }

    TEST_CASE("CTRL.clear while busy resets the result area and the in-flight measurement completes")
    { run_case<bench_t>("DigitalPhaseMeterTopA.busy_clear", all_clocks, &busy_clear); }

    TEST_CASE("CTRL.forceStop aborts a stuck measurement, clears busy and allows a new one")
    { run_case<bench_t>("DigitalPhaseMeterTopA.force_stop", internal_clock_only, &force_stop); }

    TEST_CASE("a second reset returns status/configuration to their defaults but keeps measurement results")
    { run_case<bench_t>("DigitalPhaseMeterTopA.second_reset", all_clocks, &second_reset); }
}
