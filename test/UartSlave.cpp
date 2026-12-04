#include <verilator_fwd.hpp>
#include "doctest_macros.hpp"
import verilator_utils.full;
#include <UartSlaveVerilator.h>
#include <verilator_bwd.hpp>

#include <array>
#include <cstddef>
#include <cstdlib>
#include <optional>

// UartSlave 把 UART 上的 8N1 帧翻译成 AXI4-Lite 从口的内部命令总线：
//   - 第一帧是控制帧：低 4 位是字节地址（省略末尾 2 位），高 4 位是 strb；
//     strb 为 0 表示读，非 0 表示写。
//   - 写：随后连续接收 4 字节数据（小端），向 io_wr 送出一笔命令；
//   - 读：向 io_rd 送出地址，收到 io_rdData 后把 4 字节数据（小端）连续发回。
//
// 生成入口 EmitUartSlave 使用 Config.default，时钟周期取 20ns 正好对应
// Config.default 的 clockFrequency = 50MHz。UART 位时取 54 个输入时钟周期
// （50MHz / 921600 = 54.2534：接收端 16 倍过采样经 4 位尾数量化后恰好 54 拍，
// 发送端平均 54.25 拍，10 个位时内与测试采样网格最多差 3 拍），
// 与已有的 UartRx / UartTx 用例保持同一套时序常数。
//
// 覆盖：
//   - 复位期间两路命令均无效、uart_tx 保持空闲高电平；
//   - 写命令的地址 / strb / 小端数据组装，以及 io_wr 的 valid 保持与握手；
//   - 读命令的地址转发、io_rd 的 valid 保持，以及 4 字节响应的字节序；
//   - 一笔事务完成后回到空闲：线路保持高电平，不得自动重发读响应；
//   - 同一会话内可以连续执行多笔同类型或不同类型的事务。

namespace
{
    using namespace verilator_utils;
    using dut_t = UartSlaveVerilator;
    using dut_context_t = dut_context<dut_t, VerilatedFstC>;

    /// 主时钟周期：20ns（50MHz），与 Config.default.clockFrequency 对应
    constexpr auto period{20_ns};
    /// 波特率与分频参数（生成入口 EmitUartSlave 的参数）
    constexpr double baud_rate{921600.0};
    constexpr auto clock_frequency{50'000'000.0};
    /// 每个位时包含的输入时钟周期数：floor(50MHz / 921600) = 54
    constexpr std::size_t bit_cycles{static_cast<std::size_t>(clock_frequency / baud_rate)};
    /// 位时中心，用于解码 uart_tx
    constexpr std::size_t bit_center{bit_cycles / 2zu};
    /// 一帧的位时数：起始位 + 8 个数据位 + 停止位
    constexpr std::size_t frame_bits{10zu};

    struct port_t
    {
        bit_slice<CData> clock;
        bit_slice<CData> reset;
        bit_slice<CData> io_uart_rx;
        bit_slice<CData> io_uart_tx;
        bit_slice<CData> io_wr_ready;
        bit_slice<CData> io_wr_valid;
        vector_slice<CData> io_wr_bits_addr;
        vector_slice<IData> io_wr_bits_data;
        vector_slice<CData> io_wr_bits_strb;
        bit_slice<CData> io_rd_ready;
        bit_slice<CData> io_rd_valid;
        vector_slice<CData> io_rd_bits_addr;
        vector_slice<IData> io_rdData;

        explicit port_t(dut_t& dut) :
            clock{dut.clock}, reset{dut.reset}, io_uart_rx{dut.io_uart_rx}, io_uart_tx{dut.io_uart_tx},
            io_wr_ready{dut.io_wr_ready}, io_wr_valid{dut.io_wr_valid}, io_wr_bits_addr{dut.io_wr_bits_addr, 6zu, hex},
            io_wr_bits_data{dut.io_wr_bits_data, 32zu, hex}, io_wr_bits_strb{dut.io_wr_bits_strb, 4zu, hex},
            io_rd_ready{dut.io_rd_ready}, io_rd_valid{dut.io_rd_valid}, io_rd_bits_addr{dut.io_rd_bits_addr, 6zu, hex},
            io_rdData{dut.io_rdData, 32zu, hex}
        {
        }
    };

    /// 在 io_uart_rx 上驱动一帧 8N1 波形（LSB 在前）。
    ///
    /// 调用前必须停在下降沿附近；函数从下一个下降沿开始驱动起始位。返回时
    /// 停止位的最后一个位时刚好走完，线路仍保持停止位的高电平。连续调用时
    /// 字节之间只有约 1 个空闲周期（背靠背发送），接收端必须在停止位中点就
    /// 回到空闲才能接住下一帧的起始沿。
    task<void> send_byte(port_t& port, unsigned byte)
    {
        std::array<unsigned, frame_bits> levels{};
        levels[0] = 0u;
        for(auto index{0zu}; index != 8zu; ++index) { levels[index + 1zu] = (byte >> index) & 1u; }
        levels[frame_bits - 1zu] = 1u;

        co_await wait_stimulate(port.clock);
        port.io_uart_rx = levels[0];
        for(auto bit{0zu}; bit != frame_bits; ++bit)
        {
            if(bit != 0zu)
            {
                co_await wait_stimulate(port.clock);
                port.io_uart_rx = levels[bit];
            }
            for(auto cycle{0zu}; cycle != bit_cycles; ++cycle) { co_await wait_verify(port.clock); }
        }
    }

    /// 从 io_uart_tx 上解码一帧 8N1（LSB 在前）；等不到起始位时返回空。
    task<std::optional<unsigned>> receive_byte(const port_t& port, std::size_t max_wait_cycles)
    {
        std::size_t waited{0zu};
        while(port.io_uart_tx == 1u && waited != max_wait_cycles)
        {
            co_await wait_verify(port.clock);
            ++waited;
        }
        if(port.io_uart_tx != 0u) { co_return std::nullopt; }

        // 起始位中心
        co_await verify_at(port.clock, [&] { CHECK_EQ(port.io_uart_tx, 0u); }, bit_center);

        unsigned byte{0u};
        for(auto bit{0zu}; bit != 8zu; ++bit)
        {
            co_await wait_verify(port.clock, bit_cycles);
            byte |= (port.io_uart_tx == 1u ? 1u : 0u) << bit;
        }
        // 停止位
        co_await verify_at(port.clock, [&] { CHECK_EQ(port.io_uart_tx, 1u); }, bit_cycles);
        co_return byte;
    }

    /// 解码一笔读响应：4 个字节，LSB 在前（第一个字节是 io_rdData 的最低字节）。
    task<std::optional<std::array<unsigned, 4>>> receive_word(const port_t& port)
    {
        std::array<unsigned, 4> bytes{};
        for(auto& byte: bytes)
        {
            const auto received{co_await receive_byte(port, 4zu * bit_cycles)};
            if(!received.has_value()) { co_return std::nullopt; }
            byte = *received;
        }
        co_return bytes;
    }
}  // namespace

TEST_SUITE("UartSlave")
{
    TEST_CASE("reset keeps both command channels idle and the UART line high")
    {
        dut_context_t ctx{
            {.coverage = true, .time_precision = verilator_time_unit::ns}
        };
        ctx.set_base_name("UartSlave.reset");
        port_t port{ctx.dut()};

        ctx.add_task(generate_clock(port.clock, period));

        const auto stimulate{[&] -> task<void> {
            port.reset = 1;
            port.io_uart_rx = 1;
            port.io_wr_ready = 0;
            port.io_rd_ready = 0;
            port.io_rdData = 0;

            // 复位期间两路命令都不能有效，UART 发送线保持空闲高电平
            co_await wait_stimulate(port.clock, 3zu);
            co_await verify_at(port.clock, [&] {
                CHECK_EQ(port.io_wr_valid, 0u);
                CHECK_EQ(port.io_rd_valid, 0u);
                CHECK_EQ(port.io_uart_tx, 1u);
            });
            co_await verify_at(
                port.clock,
                [&] {
                    CHECK_EQ(port.io_wr_valid, 0u);
                    CHECK_EQ(port.io_rd_valid, 0u);
                    CHECK_EQ(port.io_uart_tx, 1u);
                },
                4zu);

            // 撤销复位后保持空闲，不能因为寄存器初值随机而冒出命令
            co_await wait_stimulate(port.clock);
            port.reset = 0;
            for(auto cycle{0zu}; cycle != 20zu; ++cycle)
            {
                co_await verify_at(port.clock, [&] {
                    CHECK_EQ(port.io_wr_valid, 0u);
                    CHECK_EQ(port.io_rd_valid, 0u);
                    CHECK_EQ(port.io_uart_tx, 1u);
                });
            }

            co_await wait_stimulate(port.clock, 2zu);
            co_await eval_finish();
        }};
        ctx.add_task(stimulate());

        ctx.loop_until_finish();
        MESSAGE(ctx.stats());
    }

    TEST_CASE("write command assembles address, strobe and little-endian data")
    {
        dut_context_t ctx{
            {.coverage = true, .time_precision = verilator_time_unit::ns}
        };
        ctx.set_base_name("UartSlave.write");
        port_t port{ctx.dut()};

        ctx.add_task(generate_clock(port.clock, period));

        // 控制帧高 4 位是 strb、低 4 位是字地址；随后 4 个数据字节 LSB 在前
        constexpr unsigned first_control{0xF2u};  // strb = 0xF, addr = 0x2 → 字节地址 0x08
        constexpr std::array<unsigned, 4> first_data{0x11u, 0x22u, 0x33u, 0x44u};
        constexpr unsigned first_word{0x44332211u};
        // 最后一笔写的最高字节取 0x00：控制帧判断靠 rxData.bits 的高 4 位，
        // 若读命令错误地按空闲电平而不是「收到控制帧」触发，这个最高字节会被
        // 误当成读控制帧，响应发完后 rd_valid 会一直留在高电平。
        constexpr unsigned second_control{0x3Fu};  // strb = 0x3, addr = 0xF → 字节地址 0x3C
        constexpr std::array<unsigned, 4> second_data{0x11u, 0x22u, 0x33u, 0x00u};
        constexpr unsigned second_word{0x00332211u};

        // 发送控制帧和 4 个数据字节，返回 wr.valid 拉高前等待的周期数
        const auto send_write{[&](unsigned control, const std::array<unsigned, 4>& data) -> task<std::size_t> {
            co_await send_byte(port, control);
            for(auto index{0zu}; index != data.size(); ++index)
            {
                co_await send_byte(port, data[index]);
                // 4 个字节收齐之前不能提前给出写命令
                if(index + 1zu != data.size()) { CHECK_EQ(port.io_wr_valid, 0u); }
            }

            std::size_t waited{0zu};
            while(port.io_wr_valid == 0u && waited != 2zu * bit_cycles)
            {
                co_await wait_verify(port.clock);
                ++waited;
            }
            co_return waited;
        }};

        const auto stimulate{[&] -> task<void> {
            port.reset = 1;
            port.io_uart_rx = 1;
            port.io_wr_ready = 0;  // 先压住写命令，验证 valid 与负载保持
            port.io_rd_ready = 0;
            port.io_rdData = 0;

            co_await wait_stimulate(port.clock, 3zu);
            co_await wait_stimulate(port.clock);
            port.reset = 0;
            co_await wait_verify(port.clock, 2zu);

            // 第一笔写：检查地址、字节选通与小端组装
            const auto first_waited{co_await send_write(first_control, first_data)};
            CAPTURE(first_waited);
            CHECK_EQ(port.io_wr_valid, 1u);
            CHECK_EQ(static_cast<unsigned>(port.io_wr_bits_addr), 0x08u);
            CHECK_EQ(static_cast<unsigned>(port.io_wr_bits_strb), 0xFu);
            CHECK_EQ(static_cast<unsigned>(port.io_wr_bits_data), first_word);
            // 写通路不产生读命令，也不驱动发送线
            CHECK_EQ(port.io_rd_valid, 0u);
            CHECK_EQ(port.io_uart_tx, 1u);

            // 下游未 ready 时 valid 与负载必须保持
            for(auto cycle{0zu}; cycle != 5zu; ++cycle)
            {
                co_await verify_at(port.clock, [&] {
                    CHECK_EQ(port.io_wr_valid, 1u);
                    CHECK_EQ(static_cast<unsigned>(port.io_wr_bits_addr), 0x08u);
                    CHECK_EQ(static_cast<unsigned>(port.io_wr_bits_strb), 0xFu);
                    CHECK_EQ(static_cast<unsigned>(port.io_wr_bits_data), first_word);
                    CHECK_EQ(port.io_uart_tx, 1u);
                });
            }

            // 握手后 valid 撤销，状态机回到空闲
            co_await wait_stimulate(port.clock);
            port.io_wr_ready = 1;
            co_await verify_at(port.clock, [&] { CHECK_EQ(port.io_wr_valid, 0u); });
            co_await wait_stimulate(port.clock);
            port.io_wr_ready = 0;

            // 第二笔写：换一组地址 / strb / 数据，验证可以连续执行
            const auto second_waited{co_await send_write(second_control, second_data)};
            CAPTURE(second_waited);
            CHECK_EQ(port.io_wr_valid, 1u);
            CHECK_EQ(static_cast<unsigned>(port.io_wr_bits_addr), 0x3Cu);
            CHECK_EQ(static_cast<unsigned>(port.io_wr_bits_strb), 0x3u);
            CHECK_EQ(static_cast<unsigned>(port.io_wr_bits_data), second_word);
            CHECK_EQ(port.io_rd_valid, 0u);
            CHECK_EQ(port.io_uart_tx, 1u);

            co_await wait_stimulate(port.clock);
            port.io_wr_ready = 1;
            co_await verify_at(port.clock, [&] { CHECK_EQ(port.io_wr_valid, 0u); });

            // 空闲后不应自发产生新的命令（尤其不能把末字节 0x00 误判成读命令）
            std::size_t idle_wr_valid_cycles{0zu};
            std::size_t idle_rd_valid_cycles{0zu};
            std::size_t tx_low_cycles{0zu};
            for(auto cycle{0zu}; cycle != 2zu * bit_cycles; ++cycle)
            {
                co_await wait_verify(port.clock);
                if(port.io_wr_valid == 1u) { ++idle_wr_valid_cycles; }
                if(port.io_rd_valid == 1u) { ++idle_rd_valid_cycles; }
                if(port.io_uart_tx == 0u) { ++tx_low_cycles; }
            }
            CHECK_EQ(idle_wr_valid_cycles, 0zu);
            CHECK_EQ(idle_rd_valid_cycles, 0zu);
            CHECK_EQ(tx_low_cycles, 0zu);

            co_await wait_stimulate(port.clock, 2zu);
            co_await eval_finish();
        }};
        ctx.add_task(stimulate());

        ctx.loop_until_finish();
        MESSAGE(ctx.stats());
    }

    TEST_CASE("read command forwards the address and returns the word LSB-first")
    {
        dut_context_t ctx{
            {.coverage = true, .time_precision = verilator_time_unit::ns}
        };
        ctx.set_base_name("UartSlave.read");
        port_t port{ctx.dut()};

        ctx.add_task(generate_clock(port.clock, period));

        // 读控制帧的 strb 恒为 0，低 4 位是字地址
        constexpr unsigned first_control{0x04u};  // addr = 0x4 → 字节地址 0x10
        constexpr unsigned first_word{0x44332211u};
        constexpr unsigned second_control{0x0Eu};  // addr = 0xE → 字节地址 0x38
        constexpr unsigned second_word{0x01020304u};

        // 发送一笔读控制帧并等 rd.valid；返回等待的周期数
        const auto send_read{[&](unsigned control) -> task<std::size_t> {
            co_await send_byte(port, control);
            std::size_t waited{0zu};
            while(port.io_rd_valid == 0u && waited != 2zu * bit_cycles)
            {
                co_await wait_verify(port.clock);
                ++waited;
            }
            co_return waited;
        }};

        const auto stimulate{[&] -> task<void> {
            port.reset = 1;
            port.io_uart_rx = 1;
            port.io_wr_ready = 0;
            port.io_rd_ready = 0;  // 先压住读命令，验证 valid 与地址保持
            port.io_rdData = first_word;

            co_await wait_stimulate(port.clock, 3zu);
            co_await wait_stimulate(port.clock);
            port.reset = 0;
            co_await wait_verify(port.clock, 2zu);

            // 第一笔读：地址转发正确，未握手前不开始发送
            const auto first_waited{co_await send_read(first_control)};
            CAPTURE(first_waited);
            CHECK_EQ(port.io_rd_valid, 1u);
            CHECK_EQ(static_cast<unsigned>(port.io_rd_bits_addr), 0x10u);
            CHECK_EQ(port.io_wr_valid, 0u);
            for(auto cycle{0zu}; cycle != 5zu; ++cycle)
            {
                co_await verify_at(port.clock, [&] {
                    CHECK_EQ(port.io_rd_valid, 1u);
                    CHECK_EQ(static_cast<unsigned>(port.io_rd_bits_addr), 0x10u);
                    CHECK_EQ(port.io_uart_tx, 1u);
                });
            }

            // 握手：rdData 被取走，valid 撤销，随后按小端发送 4 字节
            co_await wait_stimulate(port.clock);
            port.io_rd_ready = 1;
            co_await verify_at(port.clock, [&] { CHECK_EQ(port.io_rd_valid, 0u); });

            const auto first_bytes{co_await receive_word(port)};
            CHECK(first_bytes.has_value());
            if(first_bytes.has_value())
            {
                CHECK_EQ((*first_bytes)[0], 0x11u);
                CHECK_EQ((*first_bytes)[1], 0x22u);
                CHECK_EQ((*first_bytes)[2], 0x33u);
                CHECK_EQ((*first_bytes)[3], 0x44u);
            }

            // 响应发完后回到空闲：不能自动重发读响应，线路与两路命令都要安静
            std::size_t idle_rd_valid_cycles{0zu};
            std::size_t idle_wr_valid_cycles{0zu};
            std::size_t tx_low_cycles{0zu};
            for(auto cycle{0zu}; cycle != 3zu * bit_cycles; ++cycle)
            {
                co_await wait_verify(port.clock);
                if(port.io_rd_valid == 1u) { ++idle_rd_valid_cycles; }
                if(port.io_wr_valid == 1u) { ++idle_wr_valid_cycles; }
                if(port.io_uart_tx == 0u) { ++tx_low_cycles; }
            }
            CHECK_EQ(idle_rd_valid_cycles, 0zu);
            CHECK_EQ(idle_wr_valid_cycles, 0zu);
            CHECK_EQ(tx_low_cycles, 0zu);

            // 第二笔读：换地址与读数据，验证状态机可以重复使用
            co_await wait_stimulate(port.clock);
            port.io_rd_ready = 0;
            port.io_rdData = second_word;
            const auto second_waited{co_await send_read(second_control)};
            CAPTURE(second_waited);
            CHECK_EQ(port.io_rd_valid, 1u);
            CHECK_EQ(static_cast<unsigned>(port.io_rd_bits_addr), 0x38u);

            co_await wait_stimulate(port.clock);
            port.io_rd_ready = 1;
            co_await verify_at(port.clock, [&] { CHECK_EQ(port.io_rd_valid, 0u); });

            const auto second_bytes{co_await receive_word(port)};
            CHECK(second_bytes.has_value());
            if(second_bytes.has_value())
            {
                CHECK_EQ((*second_bytes)[0], 0x04u);
                CHECK_EQ((*second_bytes)[1], 0x03u);
                CHECK_EQ((*second_bytes)[2], 0x02u);
                CHECK_EQ((*second_bytes)[3], 0x01u);
            }

            // 第二笔响应结束后同样不应自发继续
            std::size_t repeat_rd_valid_cycles{0zu};
            std::size_t repeat_tx_low_cycles{0zu};
            for(auto cycle{0zu}; cycle != 2zu * bit_cycles; ++cycle)
            {
                co_await wait_verify(port.clock);
                if(port.io_rd_valid == 1u) { ++repeat_rd_valid_cycles; }
                if(port.io_uart_tx == 0u) { ++repeat_tx_low_cycles; }
            }
            CHECK_EQ(repeat_rd_valid_cycles, 0zu);
            CHECK_EQ(repeat_tx_low_cycles, 0zu);

            co_await wait_stimulate(port.clock, 2zu);
            co_await eval_finish();
        }};
        ctx.add_task(stimulate());

        ctx.loop_until_finish();
        MESSAGE(ctx.stats());
    }

    TEST_CASE("read and write transactions can be interleaved in one session")
    {
        dut_context_t ctx{
            {.coverage = true, .time_precision = verilator_time_unit::ns}
        };
        ctx.set_base_name("UartSlave.mixed");
        port_t port{ctx.dut()};

        ctx.add_task(generate_clock(port.clock, period));

        constexpr unsigned read_control{0x02u};  // addr = 0x2 → 字节地址 0x08
        constexpr unsigned read_word{0x12345678u};
        constexpr unsigned write_control{0xB5u};  // strb = 0xB, addr = 0x5 → 字节地址 0x14
        constexpr std::array<unsigned, 4> write_data{0x9Au, 0xBCu, 0xDEu, 0xF0u};
        constexpr unsigned write_word{0xF0DEBC9Au};
        constexpr unsigned last_read_control{0x0Fu};  // addr = 0xF → 字节地址 0x3C
        constexpr unsigned last_read_word{0xA5A5A5A5u};

        const auto stimulate{[&] -> task<void> {
            port.reset = 1;
            port.io_uart_rx = 1;
            port.io_wr_ready = 0;
            port.io_rd_ready = 0;
            port.io_rdData = read_word;

            co_await wait_stimulate(port.clock, 3zu);
            co_await wait_stimulate(port.clock);
            port.reset = 0;
            co_await wait_verify(port.clock, 2zu);

            // 先读：地址转发、握手、4 字节小端响应
            co_await send_byte(port, read_control);
            std::size_t waited{0zu};
            while(port.io_rd_valid == 0u && waited != 2zu * bit_cycles)
            {
                co_await wait_verify(port.clock);
                ++waited;
            }
            CHECK_EQ(port.io_rd_valid, 1u);
            CHECK_EQ(static_cast<unsigned>(port.io_rd_bits_addr), 0x08u);
            co_await wait_stimulate(port.clock);
            port.io_rd_ready = 1;
            co_await verify_at(port.clock, [&] { CHECK_EQ(port.io_rd_valid, 0u); });
            const auto read_bytes{co_await receive_word(port)};
            CHECK(read_bytes.has_value());
            if(read_bytes.has_value())
            {
                CHECK_EQ((*read_bytes)[0], 0x78u);
                CHECK_EQ((*read_bytes)[1], 0x56u);
                CHECK_EQ((*read_bytes)[2], 0x34u);
                CHECK_EQ((*read_bytes)[3], 0x12u);
            }
            co_await wait_stimulate(port.clock);
            port.io_rd_ready = 0;

            // 然后写：读事务之后写命令通路仍能正常发出
            co_await send_byte(port, write_control);
            for(const auto byte: write_data) { co_await send_byte(port, byte); }
            waited = 0zu;
            while(port.io_wr_valid == 0u && waited != 2zu * bit_cycles)
            {
                co_await wait_verify(port.clock);
                ++waited;
            }
            CHECK_EQ(port.io_wr_valid, 1u);
            CHECK_EQ(static_cast<unsigned>(port.io_wr_bits_addr), 0x14u);
            CHECK_EQ(static_cast<unsigned>(port.io_wr_bits_strb), 0xBu);
            CHECK_EQ(static_cast<unsigned>(port.io_wr_bits_data), write_word);
            CHECK_EQ(port.io_rd_valid, 0u);
            co_await wait_stimulate(port.clock);
            port.io_wr_ready = 1;
            co_await verify_at(port.clock, [&] { CHECK_EQ(port.io_wr_valid, 0u); });
            co_await wait_stimulate(port.clock);
            port.io_wr_ready = 0;

            // 最后再读一笔：写事务之后读命令与响应都正常
            port.io_rdData = last_read_word;
            co_await send_byte(port, last_read_control);
            waited = 0zu;
            while(port.io_rd_valid == 0u && waited != 2zu * bit_cycles)
            {
                co_await wait_verify(port.clock);
                ++waited;
            }
            CHECK_EQ(port.io_rd_valid, 1u);
            CHECK_EQ(static_cast<unsigned>(port.io_rd_bits_addr), 0x3Cu);
            co_await wait_stimulate(port.clock);
            port.io_rd_ready = 1;
            co_await verify_at(port.clock, [&] { CHECK_EQ(port.io_rd_valid, 0u); });
            const auto last_bytes{co_await receive_word(port)};
            CHECK(last_bytes.has_value());
            if(last_bytes.has_value())
            {
                CHECK_EQ((*last_bytes)[0], 0xA5u);
                CHECK_EQ((*last_bytes)[1], 0xA5u);
                CHECK_EQ((*last_bytes)[2], 0xA5u);
                CHECK_EQ((*last_bytes)[3], 0xA5u);
            }

            // 一轮读 / 写 / 读之后回到空闲，不再自发产生任何命令
            std::size_t idle_wr_valid_cycles{0zu};
            std::size_t idle_rd_valid_cycles{0zu};
            std::size_t tx_low_cycles{0zu};
            for(auto cycle{0zu}; cycle != 2zu * bit_cycles; ++cycle)
            {
                co_await wait_verify(port.clock);
                if(port.io_wr_valid == 1u) { ++idle_wr_valid_cycles; }
                if(port.io_rd_valid == 1u) { ++idle_rd_valid_cycles; }
                if(port.io_uart_tx == 0u) { ++tx_low_cycles; }
            }
            CHECK_EQ(idle_wr_valid_cycles, 0zu);
            CHECK_EQ(idle_rd_valid_cycles, 0zu);
            CHECK_EQ(tx_low_cycles, 0zu);

            co_await wait_stimulate(port.clock, 2zu);
            co_await eval_finish();
        }};
        ctx.add_task(stimulate());

        ctx.loop_until_finish();
        MESSAGE(ctx.stats());
    }
}
