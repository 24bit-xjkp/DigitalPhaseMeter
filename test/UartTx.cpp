#include <verilator_fwd.hpp>
#include "doctest_macros.hpp"
import verilator_utils.full;
#include <UartTxVerilator.h>
#include <verilator_bwd.hpp>

#include <array>
#include <cmath>
#include <cstddef>
#include <cstdlib>

// UartTx 在 50MHz 主时钟下按 921600 波特率串行发送 8N1 帧：起始位 0、8 个数据位
// （LSB 在前）、停止位 1。生成入口 EmitUartTx 使用 Config.default，时钟周期取
// 20ns 正好对应 clockFrequency = 50MHz。
//
// 分频参数为 50_000_000 / 921600 = 54.2534，4 位尾数步进 round(0.2534 × 16) = 4，
// 因此每个位时平均 54 + 4/16 = 54.25 个输入时钟（1.085us），按 4 拍尾数抖动。
// 测试按标称位中心（54 拍网格）采样输出线，既解码数据位序，也检查 ready 在整帧
// 期间保持为低；帧长（起始沿到 ready 重新拉高）应与 10 个平均位时的偏差不超过
// 2 个时钟周期。
//
// 连续两帧之间的间隔足够（先等 ready 拉高再发第二帧），同时验证发送器可以重复使用；
// 停止位完整发送完之前 ready 不能拉高，否则背靠背发送会挤掉停止位。

namespace
{
    using namespace verilator_utils;
    using dut_t = UartTxVerilator;
    using dut_context_t = dut_context<dut_t, VerilatedFstC>;

    /// 主时钟周期：20ns（50MHz），与 Config.default.clockFrequency 对应
    constexpr auto period{20_ns};
    /// 波特率与分频参数（生成入口 EmitUartTx 的参数）
    constexpr double baud_rate{921600.0};
    constexpr auto clock_frequency{50'000'000.0};
    /// 每个位时包含的输入时钟周期数：floor(50MHz / 921600) = 54
    constexpr std::size_t bit_cycles{static_cast<std::size_t>(clock_frequency / baud_rate)};
    /// 每个位时的平均时钟数（分数分频的稳态平均）：54 + round(0.2534 × 16)/16 = 54.25
    constexpr double average_bit_cycles{54.25};
    /// 采样点取位时中心（半个位时）
    constexpr std::size_t bit_center{bit_cycles / 2zu};
    /// 一帧的位时数：起始位 + 8 个数据位 + 停止位
    constexpr std::size_t frame_bits{10zu};

    struct port_t
    {
        bit_slice<CData> clock;
        bit_slice<CData> reset;
        bit_slice<CData> io_sig;
        bit_slice<CData> io_data_ready;
        bit_slice<CData> io_data_valid;
        vector_slice<CData> io_data_bits;

        explicit port_t(dut_t& dut) :
            clock{dut.clock}, reset{dut.reset}, io_sig{dut.io_sig}, io_data_ready{dut.io_data_ready},
            io_data_valid{dut.io_data_valid}, io_data_bits{dut.io_data_bits, 8zu, dec_unsigned}
        {
        }
    };
}  // namespace

TEST_SUITE("UartTx")
{
    TEST_CASE("8N1 frame, bit order and ready handshake")
    {
        dut_context_t ctx{
            {.coverage = true, .time_precision = verilator_time_unit::ns}
        };
        ctx.set_base_name("UartTx.921600_8N1");
        port_t port{ctx.dut()};

        ctx.add_task(generate_clock(port.clock, period));

        // 两个待发送字节，位序 LSB 在前：0xA5 = 1010_0101、0x3C = 0011_1100
        constexpr std::array<unsigned, 8> first_bits{1u, 0u, 1u, 0u, 0u, 1u, 0u, 1u};
        constexpr std::array<unsigned, 8> second_bits{0u, 0u, 1u, 1u, 1u, 1u, 0u, 0u};
        constexpr unsigned first_byte{0xA5u};
        constexpr unsigned second_byte{0x3Cu};

        // 从「数据握手那一拍」开始，按标称位中心采样一整帧：起始位、8 个数据位、
        // 停止位。返回停止位中心之后又等了几个时钟周期才看到 ready 重新拉高。
        const auto decode_frame{[&](const std::array<unsigned, 8>& data_bits) -> task<std::size_t> {
            co_await verify_at(port.clock, [&] { CHECK_EQ(port.io_sig, 0u); }, bit_center);

            for(const auto bit: data_bits)
            {
                co_await verify_at(
                    port.clock,
                    [&] {
                        CHECK_EQ(port.io_sig, bit);
                        CHECK_EQ(port.io_data_ready, 0u);
                    },
                    bit_cycles);
            }

            co_await verify_at(
                port.clock,
                [&] {
                    CHECK_EQ(port.io_sig, 1u);
                    CHECK_EQ(port.io_data_ready, 0u);
                },
                bit_cycles);

            // 正常情况下停止位之后再过半个位时 ready 就会拉高；给两个位时的
            // 上限，避免 ready 永远不拉高时无限挂住仿真
            std::size_t extra_cycles{0zu};
            while(port.io_data_ready == 0u && extra_cycles != 2zu * bit_cycles)
            {
                co_await wait_verify(port.clock);
                ++extra_cycles;
            }
            co_return extra_cycles;
        }};

        const auto stimulate{[&] -> task<void> {
            port.reset = 1;
            port.io_data_valid = 0;
            port.io_data_bits = 0;

            // 复位期间输出保持空闲高电平，ready 为高
            co_await wait_stimulate(port.clock, 3zu);
            co_await verify_at(port.clock, [&] {
                CHECK_EQ(port.io_sig, 1u);
                CHECK_EQ(port.io_data_ready, 1u);
            });

            // 在下降沿撤销复位
            co_await wait_stimulate(port.clock);
            port.reset = 0;
            co_await verify_at(port.clock, [&] {
                CHECK_EQ(port.io_sig, 1u);
                CHECK_EQ(port.io_data_ready, 1u);
            });

            // 第一帧：下降沿给数据与 valid，下一个上升沿握手并拉低起始位
            co_await wait_stimulate(port.clock);
            port.io_data_bits = first_byte;
            port.io_data_valid = 1;
            co_await verify_at(port.clock, [&] {
                CHECK_EQ(port.io_sig, 0u);
                CHECK_EQ(port.io_data_ready, 0u);
            });

            const auto first_extra{co_await decode_frame(first_bits)};
            CAPTURE(first_extra);
            // 停止位中心到 ready 拉高的标称间隔是半个位时；整帧标称 10 个平均位时
            // （542.5 拍），允许 2 个时钟周期的实现余量（握手延迟、输出寄存器等）
            const auto first_frame_cycles{bit_center + (frame_bits - 1zu) * bit_cycles + first_extra};
            CHECK_LE(std::abs(static_cast<double>(first_frame_cycles) - static_cast<double>(frame_bits) * average_bit_cycles),
                     2.0);

            // ready 拉高后线路保持空闲高电平，且可以在若干个周期后开始下一帧
            port.io_data_valid = 0;
            for(auto cycle{0zu}; cycle != 3zu; ++cycle)
            {
                co_await verify_at(port.clock, [&] {
                    CHECK_EQ(port.io_sig, 1u);
                    CHECK_EQ(port.io_data_ready, 1u);
                });
            }

            // 第二帧：验证发送器在上一帧结束后可重复使用
            co_await wait_stimulate(port.clock);
            port.io_data_bits = second_byte;
            port.io_data_valid = 1;
            co_await verify_at(port.clock, [&] {
                CHECK_EQ(port.io_sig, 0u);
                CHECK_EQ(port.io_data_ready, 0u);
            });

            const auto second_extra{co_await decode_frame(second_bits)};
            CAPTURE(second_extra);
            const auto second_frame_cycles{bit_center + (frame_bits - 1zu) * bit_cycles + second_extra};
            CHECK_LE(std::abs(static_cast<double>(second_frame_cycles) - static_cast<double>(frame_bits) * average_bit_cycles),
                     2.0);

            // 发送结束后线路回到空闲高电平
            port.io_data_valid = 0;
            co_await verify_at(
                port.clock,
                [&] {
                    CHECK_EQ(port.io_sig, 1u);
                    CHECK_EQ(port.io_data_ready, 1u);
                },
                2zu);

            co_await wait_stimulate(port.clock, 2zu);
            co_await eval_finish();
        }};
        ctx.add_task(stimulate());

        ctx.loop_until_finish();
        MESSAGE(ctx.stats());
    }
}
