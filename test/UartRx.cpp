#include <verilator_fwd.hpp>
#include "doctest_macros.hpp"
import verilator_utils.full;
#include <UartRxVerilator.h>
#include <verilator_bwd.hpp>

#include <array>
#include <cstddef>
#include <cstdlib>
#include <format>

// UartRx 在 50MHz 主时钟下按 921600 波特率接收 8N1 帧：起始位 0、8 个数据位
// （LSB 在前）、停止位 1。生成入口 EmitUartRx 使用 Config.asic（UART 只出现在
// ASIC 顶层），时钟周期取 20ns 正好对应 clockFrequency = 50MHz。
//
// 接收端 16 倍过采样：50MHz / 921600 / 16 = 3.3908，4 位尾数步进
// round(0.3908 × 16) = 6，分频器平均 3 + 6/16 = 3.375 个输入时钟，16 个采样恰好
// 54 拍，与理想位时 54.2534 差 0.47%（UART 容限内），因此整个帧的采样漂移可以忽略。
// 测试用每个位时 54 个输入时钟（1.08us）的精确 8N1 波形驱动 io_sig。
//
// 数据输出是 ValidIO（没有 ready，也就是没有背压）：每帧在停止位中点采样为高时
// 给出一个单周期 valid 脉冲，下游必须在脉冲当拍取走数据。覆盖：
//   - 正常帧的数据位序、单周期 valid 与数据对齐；
//   - 连续两帧（帧间仅 1 个空闲周期，背靠背）都能各自产生一个 valid（接收不依赖下游握手）；
//   - 停止位为 0 的帧被丢弃，随后仍能接收正常帧；
//   - 线上短毛刺触发的假起始位被拒绝，接收器能恢复。

namespace
{
    using namespace verilator_utils;
    using dut_t = UartRxVerilator;
    using dut_context_t = dut_context<dut_t, VerilatedFstC>;

    /// 主时钟周期：20ns（50MHz），与 Config.asic.clockFrequency 对应
    constexpr auto period{20_ns};
    /// 波特率与分频参数（生成入口 EmitUartRx 的参数）
    constexpr double baud_rate{921600.0};
    constexpr auto clock_frequency{50'000'000.0};
    /// 每个位时包含的输入时钟周期数：floor(50MHz / 921600) = 54
    constexpr std::size_t bit_cycles{static_cast<std::size_t>(clock_frequency / baud_rate)};
    /// 一帧的位时数：起始位 + 8 个数据位 + 停止位
    constexpr std::size_t frame_bits{10zu};
    /// valid 出现的标称时刻：停止位中点采样完成后（9.5 个位时），不是帧结束
    constexpr std::size_t valid_cycle{frame_bits * bit_cycles - bit_cycles / 2zu};
    /// valid 相对上述标称时刻允许的偏差：1/4 位时，覆盖过采样相位与状态机延迟
    constexpr std::size_t valid_time_tolerance{bit_cycles / 4zu};

    struct port_t
    {
        bit_slice<CData> clock;
        bit_slice<CData> reset;
        bit_slice<CData> io_sig;
        bit_slice<CData> io_data_valid;
        vector_slice<CData> io_data_bits;

        explicit port_t(dut_t& dut) :
            clock{dut.clock}, reset{dut.reset}, io_sig{dut.io_sig}, io_data_valid{dut.io_data_valid},
            io_data_bits{dut.io_data_bits, 8zu, dec_unsigned}
        {
        }
    };

    struct frame_result
    {
        /// valid 为高的周期数（ValidIO 每帧应当恰好一拍）
        std::size_t valid_cycles{0zu};
        /// 从起始位下降沿算起，第一次看到 valid 的输入时钟周期数
        std::size_t first_valid_cycle{0zu};
        /// 第一次看到 valid 时 data.bits 的值
        unsigned data{0u};
        /// valid 期间 data.bits 是否保持不变
        bool data_stable{true};
    };

    /// 在 io_sig 上驱动一帧 8N1 波形，并在每个上升沿检查 valid 与数据。
    ///
    /// 调用前必须已经停在下降沿，起始位从这一刻开始。每个位时占 bit_cycles 个
    /// 上升沿；停止位之后可选地继续保持 stop_bit 电平 stop_hold_cycles 个周期
    /// （用于制造低停止位），再把线释放为高电平并继续观察 poll_after 个周期。
    ///
    /// @param port DUT 端口包装
    /// @param data_bits 8 个数据位，按 LSB 在前的顺序给出
    /// @param stop_bit 停止位电平（0 表示制造帧错误）
    /// @param stop_hold_cycles 停止位额外保持的周期数
    /// @param poll_after 释放高电平后继续观察的周期数
    task<frame_result> drive_frame(port_t& port,
                                   const std::array<unsigned, 8>& data_bits,
                                   unsigned stop_bit,
                                   std::size_t stop_hold_cycles,
                                   std::size_t poll_after)
    {
        frame_result result{};
        std::array<unsigned, frame_bits> levels{};
        levels[0] = 0;
        for(auto index{0zu}; index != data_bits.size(); ++index) { levels[index + 1zu] = data_bits[index]; }
        levels[frame_bits - 1zu] = stop_bit;

        std::size_t elapsed{0zu};
        const auto observe{[&] {
            if(port.io_data_valid == 1u)
            {
                if(result.valid_cycles == 0zu)
                {
                    result.first_valid_cycle = elapsed;
                    result.data = port.io_data_bits;
                }
                else if(static_cast<unsigned>(port.io_data_bits) != result.data) { result.data_stable = false; }
                ++result.valid_cycles;
            }
        }};

        port.io_sig = levels[0];
        for(auto bit{0zu}; bit != frame_bits; ++bit)
        {
            if(bit != 0zu)
            {
                co_await wait_stimulate(port.clock);
                port.io_sig = levels[bit];
            }
            for(auto cycle{0zu}; cycle != bit_cycles; ++cycle)
            {
                co_await wait_verify(port.clock);
                ++elapsed;
                observe();
            }
        }

        // 停止位额外保持；电平不改变，制造低停止位时这里继续压住低电平
        for(auto cycle{0zu}; cycle != stop_hold_cycles; ++cycle)
        {
            co_await wait_verify(port.clock);
            ++elapsed;
            observe();
        }

        // 释放为空闲高电平，再观察一段（帧错误后接收器应在这里回到空闲）
        co_await wait_stimulate(port.clock);
        port.io_sig = 1;
        for(auto cycle{0zu}; cycle != poll_after; ++cycle)
        {
            co_await wait_verify(port.clock);
            ++elapsed;
            observe();
        }
        co_return result;
    }
}  // namespace

TEST_SUITE("UartRx")
{
    TEST_CASE("8N1 frame is decoded with LSB-first data and a single-cycle valid")
    {
        // 改变复位后到起始沿之间的空闲周期数，等价于扫描接收分频器相对起始沿的相位
        const auto idle_cycles{GENERATE(0zu, 9zu, 18zu, 27zu)};

        dut_context_t ctx{
            {.coverage = true, .time_precision = verilator_time_unit::ns}
        };
        ctx.set_base_name(std::format("UartRx.good.{}", idle_cycles));
        port_t port{ctx.dut()};

        ctx.add_task(generate_clock(port.clock, period));

        constexpr std::array<unsigned, 8> data_bits{1u, 0u, 1u, 0u, 0u, 1u, 0u, 1u};
        constexpr unsigned expected_byte{0xA5u};

        const auto stimulate{[&] -> task<void> {
            port.reset = 1;
            port.io_sig = 1;

            co_await wait_stimulate(port.clock, 3zu);
            co_await verify_at(port.clock, [&] { CHECK_EQ(port.io_data_valid, 0u); });

            co_await wait_stimulate(port.clock);
            port.reset = 0;
            co_await wait_verify(port.clock);
            if(idle_cycles != 0zu) { co_await wait_verify(port.clock, idle_cycles); }

            // 从下降沿开始发送
            co_await wait_stimulate(port.clock);
            const auto result{co_await drive_frame(port, data_bits, 1u, 0zu, 20zu)};
            CAPTURE(result.valid_cycles);
            CAPTURE(result.first_valid_cycle);
            CAPTURE(result.data);

            // ValidIO 没有 ready：valid 必须恰好一拍，数据位序正确且脉冲内稳定
            CHECK_EQ(result.valid_cycles, 1zu);
            CHECK_EQ(result.data, expected_byte);
            CHECK(result.data_stable);
            // valid 在停止位中点采样完成后给出，即起始沿之后约 9.5 个位时；
            // 允许 ±1/4 位时覆盖过采样相位与流水线延迟
            CHECK_LE(
                static_cast<std::size_t>(std::abs(static_cast<long>(result.first_valid_cycle) - static_cast<long>(valid_cycle))),
                valid_time_tolerance);
            CHECK_EQ(port.io_data_valid, 0u);
            CHECK_EQ(port.io_sig, 1u);

            co_await wait_stimulate(port.clock, 2zu);
            co_await eval_finish();
        }};
        ctx.add_task(stimulate());

        ctx.loop_until_finish();
        MESSAGE(ctx.stats());
    }

    TEST_CASE("consecutive frames each produce one valid pulse without downstream handshake")
    {
        dut_context_t ctx{
            {.coverage = true, .time_precision = verilator_time_unit::ns}
        };
        ctx.set_base_name("UartRx.consecutive");
        port_t port{ctx.dut()};

        ctx.add_task(generate_clock(port.clock, period));

        constexpr std::array<unsigned, 8> first_bits{1u, 0u, 1u, 0u, 0u, 1u, 0u, 1u};
        constexpr std::array<unsigned, 8> second_bits{0u, 0u, 1u, 1u, 1u, 1u, 0u, 0u};
        constexpr unsigned first_byte{0xA5u};
        constexpr unsigned second_byte{0x3Cu};

        const auto stimulate{[&] -> task<void> {
            port.reset = 1;
            port.io_sig = 1;

            co_await wait_stimulate(port.clock, 3zu);
            co_await wait_stimulate(port.clock);
            port.reset = 0;
            co_await wait_verify(port.clock, 2zu);

            co_await wait_stimulate(port.clock);
            const auto first{co_await drive_frame(port, first_bits, 1u, 0zu, 0zu)};
            CAPTURE(first.valid_cycles);
            CAPTURE(first.data);
            CHECK_EQ(first.valid_cycles, 1zu);
            CHECK_EQ(first.data, first_byte);
            CHECK_EQ(port.io_data_valid, 0u);

            // 下一帧紧接停止位（帧间只有 1 个空闲周期）：接收端必须在停止位中点
            // 采样完就回到空闲，否则固定流水线延迟会让它错过紧接着的起始沿。
            co_await wait_stimulate(port.clock);
            const auto second{co_await drive_frame(port, second_bits, 1u, 0zu, 10zu)};
            CAPTURE(second.valid_cycles);
            CAPTURE(second.data);
            CHECK_EQ(second.valid_cycles, 1zu);
            CHECK_EQ(second.data, second_byte);
            CHECK_EQ(port.io_data_valid, 0u);

            co_await wait_stimulate(port.clock, 2zu);
            co_await eval_finish();
        }};
        ctx.add_task(stimulate());

        ctx.loop_until_finish();
        MESSAGE(ctx.stats());
    }

    TEST_CASE("frame with a low stop bit is discarded and the next frame is received")
    {
        dut_context_t ctx{
            {.coverage = true, .time_precision = verilator_time_unit::ns}
        };
        ctx.set_base_name("UartRx.framing_error");
        port_t port{ctx.dut()};

        ctx.add_task(generate_clock(port.clock, period));

        constexpr std::array<unsigned, 8> bad_bits{1u, 0u, 1u, 0u, 0u, 1u, 0u, 1u};
        constexpr std::array<unsigned, 8> good_bits{0u, 0u, 1u, 1u, 1u, 1u, 0u, 0u};
        constexpr unsigned good_byte{0x3Cu};

        const auto stimulate{[&] -> task<void> {
            port.reset = 1;
            port.io_sig = 1;

            co_await wait_stimulate(port.clock, 3zu);
            co_await wait_stimulate(port.clock);
            port.reset = 0;
            co_await wait_verify(port.clock, 2zu);
            co_await wait_stimulate(port.clock);

            // 停止位为 0：额外多保持一个位时，避免接收端窗口因过采样相位越过
            // 位边界时把释放后的空闲高电平误当成停止位
            const auto bad_result{co_await drive_frame(port, bad_bits, 0u, bit_cycles, 20zu)};
            CAPTURE(bad_result.valid_cycles);
            CHECK_EQ(bad_result.valid_cycles, 0zu);

            // 线路已回到空闲高电平，接收器应能继续接收下一帧
            co_await wait_verify(port.clock, 10zu);
            co_await wait_stimulate(port.clock);
            const auto good_result{co_await drive_frame(port, good_bits, 1u, 0zu, 20zu)};
            CAPTURE(good_result.valid_cycles);
            CAPTURE(good_result.first_valid_cycle);
            CAPTURE(good_result.data);
            CHECK_EQ(good_result.valid_cycles, 1zu);
            CHECK_EQ(good_result.data, good_byte);

            co_await wait_stimulate(port.clock, 2zu);
            co_await eval_finish();
        }};
        ctx.add_task(stimulate());

        ctx.loop_until_finish();
        MESSAGE(ctx.stats());
    }

    TEST_CASE("short glitch on the idle line is rejected")
    {
        dut_context_t ctx{
            {.coverage = true, .time_precision = verilator_time_unit::ns}
        };
        ctx.set_base_name("UartRx.glitch");
        port_t port{ctx.dut()};

        ctx.add_task(generate_clock(port.clock, period));

        constexpr std::array<unsigned, 8> data_bits{0u, 0u, 1u, 1u, 1u, 1u, 0u, 0u};
        constexpr unsigned expected_byte{0x3Cu};

        const auto stimulate{[&] -> task<void> {
            port.reset = 1;
            port.io_sig = 1;

            co_await wait_stimulate(port.clock, 3zu);
            co_await wait_stimulate(port.clock);
            port.reset = 0;
            co_await wait_verify(port.clock, 2zu);

            // 一个时钟周期的低电平毛刺：会被起始沿检测器看到，但起始位中点
            // 采样应为高，接收器应回到空闲而不是输出数据
            co_await wait_stimulate(port.clock);
            port.io_sig = 0;
            co_await wait_verify(port.clock);
            co_await wait_stimulate(port.clock);
            port.io_sig = 1;

            std::size_t false_valids{0zu};
            for(auto cycle{0zu}; cycle != 2zu * bit_cycles; ++cycle)
            {
                co_await wait_verify(port.clock);
                if(port.io_data_valid == 1u) { ++false_valids; }
            }
            CHECK_EQ(false_valids, 0zu);

            // 毛刺触发的假起始位处理完之后，正常帧仍能接收
            co_await wait_stimulate(port.clock);
            const auto result{co_await drive_frame(port, data_bits, 1u, 0zu, 20zu)};
            CAPTURE(result.valid_cycles);
            CAPTURE(result.data);
            CHECK_EQ(result.valid_cycles, 1zu);
            CHECK_EQ(result.data, expected_byte);

            co_await wait_stimulate(port.clock, 2zu);
            co_await eval_finish();
        }};
        ctx.add_task(stimulate());

        ctx.loop_until_finish();
        MESSAGE(ctx.stats());
    }
}
