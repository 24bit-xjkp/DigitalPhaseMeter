#include <verilator_fwd.hpp>
#include "doctest_macros.hpp"
import verilator_utils.full;
#include <ClockDividerVerilator.h>
#include <verilator_bwd.hpp>

#include <cstddef>
#include <vector>

// ClockDivider 是一个「分频脉冲发生器」：输出在每个分频周期的最后一个输入时钟周期
// 拉高一次，宽度恰好一个输入时钟周期。生成入口 EmitClockDivider 固定
// divider = 33.333、mantissaWidth = 4，因此本测试针对这一份 RTL 设计激励。
//
// 时钟周期取 2ns：时间精度为 ns，半周期 1ns 是整数，不会像奇数纳秒周期那样被
// 截断。33.333 分频在硬件里只能取整数个时钟周期，实现用 4 位尾数累加器在
// 33 与 34 个周期之间抖动：
//   - mantissaStep = round(0.333 × 2^4) = 5；
//   - 每 16 个分频周期有 5 个长周期（34 个输入时钟）和 11 个短周期（33 个）；
//   - 长周期是计数器从 33 递减到 0，共 34 拍；短周期从 32 开始，共 33 拍。
// 测试用「数上升沿用到的输入时钟周期数」验证抖动范围和长期平均，而不是逐周期
// 复现计数器内部状态。

namespace
{
    using namespace verilator_utils;
    using dut_t = ClockDividerVerilator;
    using dut_context_t = dut_context<dut_t, VerilatedFstC>;

    /// 输入时钟周期：2ns（500MHz）。ns 精度下周期必须取偶数，半周期才能是整数纳秒
    constexpr auto period{2_ns};
    /// EmitClockDivider 的分频参数 33.333 的整数部分
    constexpr std::size_t divider_integer{33zu};
    /// 4 位尾数时每个分频周期的尾数步进：round((33.333 - 33) × 16) = 5
    constexpr std::size_t mantissa_step{5zu};
    /// 尾数累加器满量程：2^4
    constexpr std::size_t dither_period{1zu << 4zu};
    /// 长分频周期包含的输入时钟周期数：计数器从 divider_integer 递减到 0 是
    /// divider_integer + 1 拍
    constexpr std::size_t long_period_cycles{divider_integer + 1zu};
    /// 短分频周期：计数器从 divider_integer - 1 递减到 0，少一拍
    constexpr std::size_t short_period_cycles{long_period_cycles - 1zu};

    struct port_t
    {
        bit_slice<CData> clock;
        bit_slice<CData> reset;
        bit_slice<CData> io_out;

        explicit port_t(dut_t& dut) : clock{dut.clock}, reset{dut.reset}, io_out{dut.io_out} {}
    };
}  // namespace

TEST_SUITE("ClockDivider")
{
    TEST_CASE("output pulses for one cycle every dithered divide period")
    {
        dut_context_t ctx{
            {.coverage = true, .time_precision = verilator_time_unit::ns}
        };
        ctx.set_base_name("ClockDivider.divide_33_333");
        port_t port{ctx.dut()};

        ctx.add_task(generate_clock(port.clock, period));

        const auto stimulate{[&] -> task<void> {
            // 复位期间输出必须一直为低；复位至少保持几个完整的时钟周期
            port.reset = 1;
            co_await wait_stimulate(port.clock, 2zu);
            for(auto cycle{0zu}; cycle != 4zu; ++cycle)
            {
                co_await verify_at(port.clock, [&] { CHECK_EQ(port.io_out, 0u); });
            }

            // 在下降沿撤销复位，让下一个上升沿成为分频计数器的起点
            co_await wait_stimulate(port.clock);
            port.reset = 0;

            // 每个上升沿（评估完成后）采样输出，记录输出为高时的周期序号。
            // 多采两个分频周期的脉冲，才能得到下面要检查的完整抖动序列。
            constexpr std::size_t periods_to_check{dither_period * 2zu};
            // 正常情况下 32 个分频周期约 1078 个输入时钟；给两倍余量，同时避免
            // 输出被改坏（永不产生脉冲）时无限挂住仿真
            constexpr std::size_t max_cycles{periods_to_check * long_period_cycles * 2zu};
            std::vector<std::size_t> high_cycles;
            for(auto cycle{0zu}; cycle != max_cycles && high_cycles.size() <= periods_to_check; ++cycle)
            {
                co_await wait_verify(port.clock);
                if(port.io_out == 1u) { high_cycles.push_back(cycle); }
            }

            // 复位释放后，计数器从 mod1 = divider_integer - 1 开始递减，数满
            // divider_integer 个输入时钟周期后产生第一个输出脉冲
            REQUIRE_EQ(high_cycles.size(), periods_to_check + 1zu);
            CHECK_EQ(high_cycles.front(), divider_integer - 1zu);

            // 相邻脉冲的间隔只能是 33 或 34 个输入时钟周期。输出脉冲若宽于一个
            // 周期，会出现相邻的两次高电平采样，间隔 1 会在这里失败。
            std::size_t short_periods{0zu};
            std::size_t long_periods{0zu};
            for(auto index{1zu}; index != high_cycles.size(); ++index)
            {
                const auto interval{high_cycles[index] - high_cycles[index - 1zu]};
                CAPTURE(index);
                CAPTURE(interval);
                CHECK((interval == short_period_cycles || interval == long_period_cycles));
                if(interval == short_period_cycles) { ++short_periods; }
                else
                {
                    ++long_periods;
                }
            }

            // 4 位尾数累加器每 16 个周期进 5 次位，两个完整的尾数周期里恰好有
            // 10 个长周期、22 个短周期，总和 32 × 33 + 10 个输入时钟周期。
            // 平均分频比 = 33 + 5/16 = 33.3125，与 33.333 的差小于 1 个尾数 LSB。
            constexpr auto expected_long_periods{periods_to_check * mantissa_step / dither_period};
            CHECK_EQ(long_periods, expected_long_periods);
            CHECK_EQ(short_periods, periods_to_check - expected_long_periods);
            const auto total_cycles{high_cycles.back() - high_cycles.front()};
            CHECK_EQ(total_cycles, periods_to_check * divider_integer + expected_long_periods);

            // 避免波形被截断
            co_await wait_stimulate(port.clock, 2zu);
            co_await eval_finish();
        }};
        ctx.add_task(stimulate());

        ctx.loop_until_finish();
        MESSAGE(ctx.stats());
    }
}
