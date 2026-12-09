module;
// 公共测试逻辑（FPGA / ASIC 两个 DigitalPhaseMeterTop 实现共用）。
//
// 两个实现是同一份 Chisel 代码的两份产物，测量与控制语义完全相同，只有 PS↔PL 的寄存器
// 传输接口不同（见 src/DigitalPhaseMeterTop.scala 的 `cfg.platform` 分支）：
//   - FPGA 版（build/chisel/DigitalPhaseMeterTop/）用 AXI4-Lite 从口；
//   - ASIC 版（build/chisel/DigitalPhaseMeterTopA/）用 UART 从口（控制帧 + 小端数据帧）。
// 因此本模块只依赖「按寄存器偏移读写一个字 + 复位期间接口保持空闲」这一层接口（bus_t），
// 各用例的激励与断言写成与具体传输无关的普通协程；两个测试文件各自实现 bus_t，只提供
// DUT 的 Verilator 类型与传输时序细节。
//
// 本模块**不包含 Verilator 生成头**。模板只出现在确实需要 DUT 类型的地方：`run_case`
// 要构造 `dut_context<dut_t>`，而 dut_t 只能由消费方的 bench_t 提供。port_t 的字段与
// DUT 类型无关，因此是普通结构体，只有构造函数是模板。
//
// 闸门时间取 200000 / 12000（FPGA 版原用例是 2000 / 500）：UART 从口的一笔事务是
// 控制帧 + 4 个数据字节，921600 波特率 @ 50MHz 下共 5 × 10 × 54 = 2700 个低速周期。
// 「刚启动就读 STATUS」「busy 期间改写寄存器」这类断言必须在测量结束前完成，最坏的一步是
// busy_clear：启动后要在 busy 窗口里先写 CTRL.clear，再把 4 个结果字逐个读出来，
// 总共约 2.4 万拍（4 笔写 + 2 次状态读 + 4 次结果读）。同一组闸门对 AXI 版同样成立，
// 只是仿真时间长一点，因此两个实现的用例保持完全相同。
//
// doctest 断言宏在这里展开（模块内部使用），因此公共模块的消费者仍需 import
// verilator_utils.full 以获得 doctest 实体。
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <doctest_macros.hpp>
export module DigitalPhaseMeterTopCommon;
import verilator_utils.full;

// 模块内部使用：下面不再写 verilator_utils:: 前缀（using 指令不导出，不影响消费者）。
using namespace verilator_utils;

export namespace dpm_top_test
{
    /// 主时钟 50MHz（低速域：寄存器堆、控制 FSM、闸门计数）
    constexpr inline auto clock_period{20_ns};
    /// 高速测量时钟。测试里取 250MHz；芯片实际是 450MHz，测量语义与两个时钟的周期比无关。
    /// 时间精度为 ns，周期必须取整数纳秒的偶数，半周期才不会被截断（5_ns 会变成 4ns）
    constexpr inline auto dsp_period{4_ns};

    /// 外部引脚上的被测信号：周期 400ns，sig2 上升沿滞后 sig1 120ns
    /// （两路都用 `generate_clock` 产生，`offset` 作为第三个参数即起始延时）
    constexpr inline auto external_period{400_ns};
    constexpr inline auto external_offset{120_ns};
    /// 片内信号源的两路输出（真实设计里是 MMCM 的两路同频、相位差可调时钟）：
    /// 周期 640ns、相位差 160ns（90°）。测试用理想时钟代替，IP 只需要它们的边沿
    constexpr inline auto internal_period{640_ns};
    constexpr inline auto internal_offset{160_ns};

    // 寄存器偏移（字对齐，字节地址）
    constexpr std::uint32_t reg_ctrl{0x00};
    constexpr std::uint32_t reg_status{0x04};
    constexpr std::uint32_t reg_gate_target{0x08};
    constexpr std::uint32_t reg_result_gate{0x0C};
    constexpr std::uint32_t reg_result_edge{0x10};
    constexpr std::uint32_t reg_result_phase{0x14};
    constexpr std::uint32_t reg_result_seq{0x18};
    constexpr std::uint32_t reg_lost_count{0x1C};
    constexpr std::uint32_t reg_irq_status{0x20};
    constexpr std::uint32_t reg_version{0x24};
    constexpr std::uint32_t reg_caps{0x28};
    constexpr std::uint32_t reg_sig_ctrl{0x2C};
    constexpr std::uint32_t reg_sig_status{0x30};

    // CTRL 位
    constexpr std::uint32_t ctrl_start{0};
    constexpr std::uint32_t ctrl_irq_enable{1};
    constexpr std::uint32_t ctrl_clear{2};
    constexpr std::uint32_t ctrl_force_stop{3};
    // STATUS 位
    constexpr std::uint32_t status_busy{0};
    constexpr std::uint32_t status_result{1};
    constexpr std::uint32_t status_lost{2};
    constexpr std::uint32_t status_irq{3};
    // IRQ_STATUS 位（写 1 清除）
    constexpr std::uint32_t irq_pending{0};
    constexpr std::uint32_t irq_result_ack{1};
    constexpr std::uint32_t irq_lost_clear{2};
    // SIG_CTRL 位
    constexpr std::uint32_t sig_enable{0};
    constexpr std::uint32_t sig_select{1};
    // SIG_STATUS 位
    constexpr std::uint32_t sig_status_enable{0};
    constexpr std::uint32_t sig_status_select{1};
    constexpr std::uint32_t sig_status_locked{2};
    constexpr std::uint32_t sig_status_ready{3};

    // 只读寄存器里的常量
    /// 版本号 "DPM2"，末尾 02 表示数据经寄存器（GPIO 式）传递
    constexpr std::uint32_t version_value{0x4450'4D02u};
    /// b[7:0] 每条结果字数 = 4、b[15:8] 结果深度 = 1、b16 数据通道为寄存器、b17 带片内源
    constexpr std::uint32_t caps_value{0x0003'0104u};

    /// 目标闸门计数（低速时钟周期）。见文件头：必须长到让 UART 从口的一笔事务能落在
    /// busy 窗口内，两个实现共用这一组值。
    constexpr std::uint32_t gate_slow{200'000u};
    constexpr std::uint32_t gate_fast{12'000u};
    /// 覆盖「结果只保留最新一条」用的三个不同闸门时间
    constexpr std::uint32_t gate_a{12'000u};
    constexpr std::uint32_t gate_b{16'000u};
    constexpr std::uint32_t gate_c{20'000u};

    /// 轮询 STATUS.busy 的最大读次数。UART 一次读约 2700 拍，测量窗口（gate_fast = 12000）
    /// 内只有几次读；AXI 每次读只有几个周期，需要足够多次才能覆盖整个窗口。
    constexpr std::uint32_t status_poll_reads{10'000u};

    [[nodiscard]] constexpr std::uint32_t bit_mask(std::uint32_t index) { return 1u << index; }

    /// 上下文选项：时间精度取 ns，所有等待时长都是整数纳秒。
    constexpr inline dut_context_option ctx_opt{.coverage = true, .time_precision = verilator_time_unit::ns};

    /// 用例需要的时钟集合（forceStop 用例故意不生成外部输入，用它的「无边沿」状态）。
    struct clock_set
    {
        bool external;
        bool internal;
    };

    constexpr inline clock_set all_clocks{true, true};
    constexpr inline clock_set internal_clock_only{false, true};

    /// DUT 的公共端口：两个时钟、两条输入通路、测量完成中断。
    /// 传输接口（AXI4-Lite / UART）的端口由各测试文件自己的 transport_port_t 绑定。
    /// 字段与 DUT 类型无关，所以这里不是模板；只有构造函数需要具体 DUT 类型。
    struct port_t
    {
        bit_slice<verilator::CData> clock;
        bit_slice<verilator::CData> resetn;
        bit_slice<verilator::CData> dsp_clock;
        bit_slice<verilator::CData> ext_sig1;
        bit_slice<verilator::CData> ext_sig2;
        bit_slice<verilator::CData> int_sig1;
        bit_slice<verilator::CData> int_sig2;
        bit_slice<verilator::CData> src_locked;
        // 测量完成中断（端口名命中 Verilator 的 C++ 常用词，生成代码里是 __SYM__interrupt）
        bit_slice<verilator::CData> interrupt;

        template <typename dut_t>
        explicit port_t(dut_t& dut) :
            clock{dut.clock}, resetn{dut.resetn}, dsp_clock{dut.dspClock, boolean}, ext_sig1{dut.extSig_sig1, boolean},
            ext_sig2{dut.extSig_sig2, boolean}, int_sig1{dut.intSig_sig1, boolean}, int_sig2{dut.intSig_sig2, boolean},
            src_locked{dut.srcLocked, boolean}, interrupt{dut.__SYM__interrupt, boolean}
        {
        }

        /// 在下降沿之后、DUT 评估之前设置激励
        [[nodiscard]] auto stimulate(std::size_t cycles = 1zu) const { return wait_stimulate(clock, cycles); }
    };

    /// 传输无关的寄存器访问接口。
    ///
    /// 两个实现的寄存器映射完全相同，差别只在「怎么把一个字送到寄存器堆」：AXI4-Lite 用
    /// 地址/数据通道，UART 用控制帧 + 4 字节小端数据帧。用例只通过这三个操作访问 DUT，
    /// 因此 `read` / `write` 是虚协程——它们由各测试文件按真实时序实现，其余逻辑在模块里
    /// 编译一次、两个目标共用。
    class bus_t
    {
    public:
        bus_t() = default;
        virtual ~bus_t() = default;
        bus_t(const bus_t&) = delete;
        bus_t& operator= (const bus_t&) = delete;
        bus_t(bus_t&&) = delete;
        bus_t& operator= (bus_t&&) = delete;

        /// 把传输接口的输入拉回空闲电平（复位前后都可调用）
        virtual void idle() = 0;

        /// 按寄存器字节偏移读一个字
        [[nodiscard]] virtual task<std::uint32_t> read(std::uint32_t offset) = 0;

        /// 按寄存器字节偏移写一个字；strb 为字节选通（AXI4-Lite 的 wstrb / UART 控制帧高 4 位）
        [[nodiscard]] virtual task<void> write(std::uint32_t offset, std::uint32_t data, std::uint32_t strb) = 0;

        /// 按寄存器字节偏移写整字（默认全字节选通）
        [[nodiscard]] task<void> write(std::uint32_t offset, std::uint32_t data) { return write(offset, data, 0xFu); }

        /// 复位期间传输接口必须保持空闲且不接受任何传输
        /// （AXI4-Lite：所有 ready 为低；UART：发送线保持空闲高电平）
        [[nodiscard]] virtual task<void> assert_reset_idle(port_t& port) = 0;
    };

    /// 复位并初始化传输接口：复位保持 8 个低速周期，释放后再等 8 个周期
    /// （覆盖 ResetSynchronizer 的 4 级同步释放与 Controller 内部 DSP 域复位的释放）
    task<void> init_dut(port_t& port, bus_t& bus)
    {
        bus.idle();
        port.src_locked = 0;

        port.resetn = 0;
        co_await port.stimulate(8zu);
        port.resetn = 1;
        co_await port.stimulate(8zu);
    }

    /// 一条测量结果（GPIO 式数据通道的 4 个寄存器）
    struct measurement_t
    {
        std::uint32_t gate_cnt{};
        std::uint32_t edge_cnt{};
        std::uint32_t phase_cnt{};
        std::uint32_t seq{};
    };

    /// 一条结果的理论预期：目标闸门、记录序号、所用信号源的周期与相位差
    struct expectation_t
    {
        std::uint32_t gate_target{};
        std::uint32_t seq{};
        femtosecond_t signal_period{external_period};
        femtosecond_t phase_offset{external_offset};
    };

    [[nodiscard]] expectation_t expect(std::uint32_t gate_target,
                                       std::uint32_t seq,
                                       femtosecond_t signal_period = external_period,
                                       femtosecond_t phase_offset = external_offset)
    { return expectation_t{gate_target, seq, signal_period, phase_offset}; }

    /// 读走最新一条测量结果
    task<measurement_t> read_record(bus_t& bus)
    {
        measurement_t record{};
        record.gate_cnt = co_await bus.read(reg_result_gate);
        record.edge_cnt = co_await bus.read(reg_result_edge);
        record.phase_cnt = co_await bus.read(reg_result_phase);
        record.seq = co_await bus.read(reg_result_seq);
        co_return record;
    }

    /// 边沿计数容限：窗口边界上可能多算或少算一个沿
    constexpr inline approx<std::uint64_t> edge_cnt_tolerance{2zu, 0.0};

    /// 用测量模型校验一条结果（容限推导见 .agents/skills/dpm-measurement-model）
    void check_record(const measurement_t& record, const expectation_t& expectation)
    {
        CAPTURE(record.gate_cnt);
        CAPTURE(record.edge_cnt);
        CAPTURE(record.phase_cnt);
        CAPTURE(record.seq);

        // 闸门计数：窗口要等到被测信号的下一个上升沿才关闭，因此最多多一个信号周期；
        // 再加上停止握手与结果锁存需要的几个低速周期
        const auto gate_tolerance{static_cast<std::uint64_t>(std::ceil(static_cast<double>(expectation.signal_period.rep) /
                                                                       static_cast<double>(clock_period.rep))) +
                                  8u};
        const approx<std::uint64_t> gate_cnt_tolerance{gate_tolerance, 0.0};
        CHECK_EQ(static_cast<std::uint64_t>(record.gate_cnt), gate_cnt_tolerance(expectation.gate_target));

        // 边沿计数：窗口长度除以参考信号周期，窗口边界上允许 ±2
        const auto expected_edge_cnt{
            static_cast<std::uint64_t>(std::llround(static_cast<double>(record.gate_cnt) * static_cast<double>(clock_period.rep) /
                                                    static_cast<double>(expectation.signal_period.rep)))};
        CHECK_EQ(static_cast<std::uint64_t>(record.edge_cnt), edge_cnt_tolerance(expected_edge_cnt));

        // 相位计数：每个参考周期累计 offset / T_dsp 个高速周期，容限为每周期 1 个高速周期
        const auto expected_phase_cnt{static_cast<std::uint64_t>(
            std::llround(static_cast<double>(record.edge_cnt) * static_cast<double>(expectation.phase_offset.rep) /
                         static_cast<double>(dsp_period.rep)))};
        const approx<std::uint64_t> phase_cnt_tolerance{record.edge_cnt, 0.0};
        CHECK_EQ(static_cast<std::uint64_t>(record.phase_cnt), phase_cnt_tolerance(expected_phase_cnt));

        CHECK_EQ(record.seq, expectation.seq);
    }

    /// STATUS 四个标志位
    void check_status(std::uint32_t status, bool busy, bool result_valid, bool lost, bool irq_pending)
    {
        CAPTURE(status);
        CHECK_EQ((status >> status_busy) & 1u, busy ? 1u : 0u);
        CHECK_EQ((status >> status_result) & 1u, result_valid ? 1u : 0u);
        CHECK_EQ((status >> status_lost) & 1u, lost ? 1u : 0u);
        CHECK_EQ((status >> status_irq) & 1u, irq_pending ? 1u : 0u);
    }

    /// IRQ_STATUS 三个可清标志位（写 1 清除）
    void check_irq_status(std::uint32_t value, bool pending, bool result_valid, bool lost)
    {
        CAPTURE(value);
        CHECK_EQ((value >> irq_pending) & 1u, pending ? 1u : 0u);
        CHECK_EQ((value >> irq_result_ack) & 1u, result_valid ? 1u : 0u);
        CHECK_EQ((value >> irq_lost_clear) & 1u, lost ? 1u : 0u);
    }

    /// SIG_STATUS 四个状态位（enable / srcSelect / srcLocked / sourceReady）
    void check_sig_status(std::uint32_t value, bool enable, bool select_internal, bool locked, bool source_ready)
    {
        CAPTURE(value);
        CHECK_EQ((value >> sig_status_enable) & 1u, enable ? 1u : 0u);
        CHECK_EQ((value >> sig_status_select) & 1u, select_internal ? 1u : 0u);
        CHECK_EQ((value >> sig_status_locked) & 1u, locked ? 1u : 0u);
        CHECK_EQ((value >> sig_status_ready) & 1u, source_ready ? 1u : 0u);
    }

    /// 只清中断挂起位（不动 resultValid）：让下一次 wait_interrupt 等的是新测量的完成
    task<void> clear_irq_pending(bus_t& bus) { co_await bus.write(reg_irq_status, bit_mask(irq_pending)); }

    /// 表示「结果已被软件读走」：同时清中断挂起位与 resultValid
    task<void> acknowledge_result(bus_t& bus)
    { co_await bus.write(reg_irq_status, bit_mask(irq_pending) | bit_mask(irq_result_ack)); }

    /// 设置闸门时间并启动一次测量（保留中断使能位），不等待完成
    task<void> start_measurement(bus_t& bus, std::uint32_t gate_target, bool irq_enable)
    {
        const auto ctrl_value{(irq_enable ? bit_mask(ctrl_irq_enable) : 0u) | bit_mask(ctrl_start)};
        co_await bus.write(reg_gate_target, gate_target);
        co_await bus.write(reg_ctrl, ctrl_value);
    }

    /// 等到中断拉高；返回是否在给定的低速周期数内看到中断
    task<bool> wait_interrupt(const port_t& port, std::uint32_t max_cycles)
    {
        for(std::uint32_t cycle{}; cycle != max_cycles; ++cycle)
        {
            co_await wait_verify(port.clock);
            if(port.interrupt != 0u) { co_return true; }
        }
        co_return false;
    }

    /// 轮询 STATUS.busy 直到测量结束（不看中断）
    task<bool> wait_not_busy(bus_t& bus, std::uint32_t max_reads)
    {
        for(std::uint32_t read{}; read != max_reads; ++read)
        {
            const auto status{co_await bus.read(reg_status)};
            if(((status >> status_busy) & 1u) == 0u) { co_return true; }
        }
        co_return false;
    }

    /// 一次完整测量：启动，然后等本次测量的完成中断
    task<bool> run_measurement(const port_t& port, bus_t& bus, std::uint32_t gate_target)
    {
        co_await clear_irq_pending(bus);
        co_await start_measurement(bus, gate_target, true);
        const auto interrupted{co_await wait_interrupt(port, 4u * gate_target + 200u)};
        co_return interrupted;
    }

    // ---- 用例：与传输接口无关的公共场景 ----

    task<void> reset_defaults(port_t& port, bus_t& bus)
    {
        bus.idle();
        port.src_locked = 0;
        port.resetn = 0;

        // ---- 1. 复位期间：无中断，且传输接口不接受任何传输 ----
        // 从设备在复位期间必须拉低所有 ready：若此时接受请求却无法给出响应，主机会永久挂起
        co_await verify_at(port.clock, [&] { CHECK_EQ(port.interrupt, 0u); }, 8zu);
        co_await bus.assert_reset_idle(port);

        // ---- 2. 复位释放：寄存器为默认值 ----
        co_await port.stimulate();
        port.resetn = 1;
        co_await port.stimulate(8zu);

        std::uint32_t value{co_await bus.read(reg_status)};
        check_status(value, false, false, false, false);
        value = co_await bus.read(reg_version);
        CHECK_EQ(value, version_value);
        value = co_await bus.read(reg_caps);
        CHECK_EQ(value, caps_value);
        value = co_await bus.read(reg_gate_target);
        CHECK_EQ(value, 0u);
        value = co_await bus.read(reg_lost_count);
        CHECK_EQ(value, 0u);
        value = co_await bus.read(reg_irq_status);
        check_irq_status(value, false, false, false);
        value = co_await bus.read(reg_ctrl);
        CHECK_EQ(value, 0u);
        value = co_await bus.read(reg_sig_ctrl);
        CHECK_EQ(value, 0u);
        // 默认选外部输入，因此 sourceReady 为 1（外部通路在配置上总是可用的）；此时 MMCM 未锁定
        value = co_await bus.read(reg_sig_status);
        check_sig_status(value, false, false, false, true);

        const auto record{co_await read_record(bus)};
        // RESULT_GATE/EDGE/PHASE 不复位：首次复位后是未定义值，不能当默认值检查；
        // RESULT_SEQ 随序号计数器复位为 0。结果只在 STATUS.resultValid = 1 时才可解释。
        CHECK_EQ(record.seq, 0u);

        co_await port.stimulate(2zu);
        co_await eval_finish();
    }

    task<void> register_access(port_t& port, bus_t& bus)
    {
        co_await init_dut(port, bus);

        // 整字读写
        co_await bus.write(reg_gate_target, gate_slow);
        std::uint32_t value{co_await bus.read(reg_gate_target)};
        CHECK_EQ(value, gate_slow);

        // 字节选通只改写被 strb 选中的字节
        co_await bus.write(reg_gate_target, 0u);
        co_await bus.write(reg_gate_target, 0x1122'3344u, 0x1u);
        value = co_await bus.read(reg_gate_target);
        CHECK_EQ(value, 0x44u);
        co_await bus.write(reg_gate_target, 0x5566'7788u, 0x3u);
        value = co_await bus.read(reg_gate_target);
        CHECK_EQ(value, 0x7788u);
        // 只写高字节（strb[0] = 0）同样只改被选中的字节
        co_await bus.write(reg_gate_target, 0xAABB'CCDDu, 0x2u);
        value = co_await bus.read(reg_gate_target);
        CHECK_EQ(value, 0xCC88u);
        // 整字写全 1 / 全 0：确认 32 位寄存器每一位都能写入并原样读回
        co_await bus.write(reg_gate_target, 0xFFFF'FFFFu);
        value = co_await bus.read(reg_gate_target);
        CHECK_EQ(value, 0xFFFF'FFFFu);
        co_await bus.write(reg_gate_target, 0u);
        value = co_await bus.read(reg_gate_target);
        CHECK_EQ(value, 0u);

        // CTRL / IRQ_STATUS / SIG_CTRL 的触发位都在字节 0：字节 0 未选通时整笔写被忽略，
        // 不能启动测量、不能清标志、不能改变输入选择
        co_await bus.write(reg_ctrl,
                           bit_mask(ctrl_start) | bit_mask(ctrl_irq_enable) | bit_mask(ctrl_clear) | bit_mask(ctrl_force_stop),
                           0x2u);
        value = co_await bus.read(reg_ctrl);
        CHECK_EQ(value, 0u);
        value = co_await bus.read(reg_status);
        check_status(value, false, false, false, false);

        co_await bus.write(reg_sig_ctrl, bit_mask(sig_enable) | bit_mask(sig_select), 0x2u);
        value = co_await bus.read(reg_sig_ctrl);
        CHECK_EQ(value, 0u);

        co_await bus.write(reg_irq_status, bit_mask(irq_pending) | bit_mask(irq_result_ack) | bit_mask(irq_lost_clear), 0x2u);
        value = co_await bus.read(reg_irq_status);
        check_irq_status(value, false, false, false);

        // 未映射的寄存器索引（0x34 / 0x38 / 0x3C）读回 0，而不是别名到相邻寄存器
        CHECK_EQ(co_await bus.read(0x34u), 0u);
        CHECK_EQ(co_await bus.read(0x38u), 0u);
        CHECK_EQ(co_await bus.read(0x3Cu), 0u);

        co_await port.stimulate(2zu);
        co_await eval_finish();
    }

    task<void> measurement_record(port_t& port, bus_t& bus)
    {
        co_await init_dut(port, bus);

        // CTRL 的 irqEnable 是普通读写位
        co_await bus.write(reg_ctrl, bit_mask(ctrl_irq_enable));
        std::uint32_t value{co_await bus.read(reg_ctrl)};
        CHECK_EQ(value, bit_mask(ctrl_irq_enable));

        // 启动一次长闸门测量：busy 置起，完成前 resultValid / 中断都不应出现
        co_await start_measurement(bus, gate_slow, true);
        co_await port.stimulate(2zu);
        value = co_await bus.read(reg_status);
        check_status(value, true, false, false, false);
        CHECK_EQ(port.interrupt, 0u);

        CHECK_MESSAGE(co_await wait_interrupt(port, 4u * gate_slow + 200u), "测量完成中断超时");
        CHECK_EQ(port.interrupt, 1u);

        value = co_await bus.read(reg_status);
        check_status(value, false, true, false, true);
        value = co_await bus.read(reg_lost_count);
        CHECK_EQ(value, 0u);

        const auto record{co_await read_record(bus)};
        check_record(record, expect(gate_slow, 0u));

        co_await port.stimulate(2zu);
        co_await eval_finish();
    }

    task<void> irq_clear_readonly(port_t& port, bus_t& bus)
    {
        co_await init_dut(port, bus);
        CHECK_MESSAGE(co_await run_measurement(port, bus, gate_slow), "测量完成中断超时");
        const auto snapshot{co_await read_record(bus)};

        // 只清中断挂起位：结果仍然有效（resultValid 保持），结果寄存器不被改动
        co_await clear_irq_pending(bus);
        CHECK_EQ(port.interrupt, 0u);
        std::uint32_t value{co_await bus.read(reg_irq_status)};
        check_irq_status(value, false, true, false);
        value = co_await bus.read(reg_status);
        check_status(value, false, true, false, false);
        const auto kept{co_await read_record(bus)};
        CHECK_EQ(kept.gate_cnt, snapshot.gate_cnt);
        CHECK_EQ(kept.edge_cnt, snapshot.edge_cnt);
        CHECK_EQ(kept.phase_cnt, snapshot.phase_cnt);
        CHECK_EQ(kept.seq, snapshot.seq);

        // 只读寄存器写忽略
        co_await bus.write(reg_result_gate, 0xDEAD'BEEFu);
        co_await bus.write(reg_version, 0xDEAD'BEEFu);
        value = co_await bus.read(reg_result_gate);
        CHECK_EQ(value, snapshot.gate_cnt);
        value = co_await bus.read(reg_version);
        CHECK_EQ(value, version_value);

        co_await port.stimulate(2zu);
        co_await eval_finish();
    }

    task<void> second_measurement(port_t& port, bus_t& bus)
    {
        co_await init_dut(port, bus);

        CHECK_MESSAGE(co_await run_measurement(port, bus, gate_slow), "第一次测量的中断超时");
        auto record{co_await read_record(bus)};
        check_record(record, expect(gate_slow, 0u));

        // 读走结果（同时清中断挂起与 resultValid），STATUS 回到全 0
        co_await acknowledge_result(bus);
        std::uint32_t value{co_await bus.read(reg_status)};
        check_status(value, false, false, false, false);

        // 第二次测量：更短的闸门时间，结果寄存器被更新、序号自增
        CHECK_MESSAGE(co_await run_measurement(port, bus, gate_fast), "第二次测量的中断超时");
        record = co_await read_record(bus);
        check_record(record, expect(gate_fast, 1u));
        co_await acknowledge_result(bus);

        co_await port.stimulate(2zu);
        co_await eval_finish();
    }

    task<void> latest_result_lost(port_t& port, bus_t& bus)
    {
        co_await init_dut(port, bus);

        // 连续 3 次测量都不读走结果：前两条被覆盖，LOST_COUNT 累加到 2
        CHECK_MESSAGE(co_await run_measurement(port, bus, gate_a), "测量 A 的中断超时");
        CHECK_MESSAGE(co_await run_measurement(port, bus, gate_b), "测量 B 的中断超时");
        CHECK_MESSAGE(co_await run_measurement(port, bus, gate_c), "测量 C 的中断超时");

        std::uint32_t value{co_await bus.read(reg_status)};
        check_status(value, false, true, true, true);
        value = co_await bus.read(reg_lost_count);
        CHECK_EQ(value, 2u);

        // 字节 0 未选通时 IRQ_STATUS 的 W1C 不生效：三个标志与丢失计数都保持
        co_await bus.write(reg_irq_status, bit_mask(irq_pending) | bit_mask(irq_result_ack) | bit_mask(irq_lost_clear), 0x2u);
        value = co_await bus.read(reg_status);
        check_status(value, false, true, true, true);
        value = co_await bus.read(reg_lost_count);
        CHECK_EQ(value, 2u);

        // 写 IRQ_STATUS.b2 清丢失计数：只清 LOST_COUNT / STATUS.lost，
        // 结果有效性与中断挂起位保持不变
        co_await bus.write(reg_irq_status, bit_mask(irq_lost_clear));
        value = co_await bus.read(reg_lost_count);
        CHECK_EQ(value, 0u);
        value = co_await bus.read(reg_status);
        check_status(value, false, true, false, true);
        value = co_await bus.read(reg_irq_status);
        check_irq_status(value, true, true, false);

        // 留下的只有最后一条（序号 2、闸门目标是 C 的 20000）
        const auto record{co_await read_record(bus)};
        check_record(record, expect(gate_c, 2u));

        co_await port.stimulate(2zu);
        co_await eval_finish();
    }

    task<void> clear_result_area(port_t& port, bus_t& bus)
    {
        co_await init_dut(port, bus);

        // 先留下一条未读结果 + 一次覆盖（LOST_COUNT=1），再写 CTRL.clear
        CHECK_MESSAGE(co_await run_measurement(port, bus, gate_slow), "第一次测量的中断超时");
        CHECK_MESSAGE(co_await run_measurement(port, bus, gate_slow), "第二次测量的中断超时");

        co_await bus.write(reg_ctrl, bit_mask(ctrl_irq_enable) | bit_mask(ctrl_clear));
        co_await port.stimulate(2zu);
        CHECK_EQ(port.interrupt, 0u);

        std::uint32_t value{co_await bus.read(reg_status)};
        check_status(value, false, false, false, false);
        value = co_await bus.read(reg_lost_count);
        CHECK_EQ(value, 0u);
        value = co_await bus.read(reg_irq_status);
        check_irq_status(value, false, false, false);

        const auto record{co_await read_record(bus)};
        CHECK_EQ(record.gate_cnt, 0u);
        CHECK_EQ(record.edge_cnt, 0u);
        CHECK_EQ(record.phase_cnt, 0u);
        CHECK_EQ(record.seq, 0u);

        // 序号重新计数：clear 之后的第一条结果序号为 0
        CHECK_MESSAGE(co_await run_measurement(port, bus, gate_fast), "clear 后测量的中断超时");
        const auto after_clear{co_await read_record(bus)};
        check_record(after_clear, expect(gate_fast, 0u));
        co_await acknowledge_result(bus);

        co_await port.stimulate(2zu);
        co_await eval_finish();
    }

    task<void> irq_gate(port_t& port, bus_t& bus)
    {
        co_await init_dut(port, bus);

        // 不使能中断时测量完成：引脚不拉高，但挂起位仍然置位
        co_await start_measurement(bus, gate_fast, false);
        co_await port.stimulate(2zu);
        std::uint32_t value{co_await bus.read(reg_status)};
        check_status(value, true, false, false, false);
        CHECK_MESSAGE(co_await wait_not_busy(bus, status_poll_reads), "测量结束超时");
        CHECK_EQ(port.interrupt, 0u);
        value = co_await bus.read(reg_status);
        check_status(value, false, true, false, true);
        value = co_await bus.read(reg_result_seq);
        CHECK_EQ(value, 0u);

        // 中断是电平：使能之后挂起的中断立刻出现在引脚上
        co_await bus.write(reg_ctrl, bit_mask(ctrl_irq_enable));
        CHECK_EQ(port.interrupt, 1u);
        co_await acknowledge_result(bus);
        CHECK_EQ(port.interrupt, 0u);

        co_await port.stimulate(2zu);
        co_await eval_finish();
    }

    task<void> gate_latch(port_t& port, bus_t& bus)
    {
        co_await init_dut(port, bus);

        // Controller 在启动的那一拍把 GATE_TARGET 锁存进自己的 targetGate 寄存器，
        // 测量期间改写寄存器不影响本次测量
        co_await clear_irq_pending(bus);
        co_await start_measurement(bus, gate_slow, true);
        std::uint32_t value{co_await bus.read(reg_status)};
        check_status(value, true, false, false, false);
        co_await bus.write(reg_gate_target, 8u);
        value = co_await bus.read(reg_gate_target);
        CHECK_EQ(value, 8u);

        CHECK_MESSAGE(co_await wait_interrupt(port, 4u * gate_slow + 200u), "测量完成中断超时");
        const auto record{co_await read_record(bus)};
        check_record(record, expect(gate_slow, 0u));
        // 本次测量确实按启动时锁存的大目标值完成，而不是按测量中写入的小值
        CHECK_GT(record.gate_cnt, 8u);

        co_await port.stimulate(2zu);
        co_await eval_finish();
    }

    task<void> double_start(port_t& port, bus_t& bus)
    {
        co_await init_dut(port, bus);

        // busy 期间重复写 start 被忽略：只产生一条结果、不累加 LOST_COUNT
        co_await clear_irq_pending(bus);
        co_await start_measurement(bus, gate_slow, true);
        co_await bus.write(reg_gate_target, gate_fast);
        co_await start_measurement(bus, gate_fast, true);

        CHECK_MESSAGE(co_await wait_interrupt(port, 4u * gate_slow + 200u), "测量完成中断超时");
        std::uint32_t value{co_await bus.read(reg_result_seq)};
        CHECK_EQ(value, 0u);
        value = co_await bus.read(reg_lost_count);
        CHECK_EQ(value, 0u);

        const auto record{co_await read_record(bus)};
        check_record(record, expect(gate_slow, 0u));

        co_await port.stimulate(2zu);
        co_await eval_finish();
    }

    task<void> signal_source(port_t& port, bus_t& bus)
    {
        co_await init_dut(port, bus);

        // MMCM 锁定指示异步于主时钟，先拉高再等几个周期让 CdcLevel 同步
        port.src_locked = 1;
        co_await port.stimulate(8zu);
        std::uint32_t value{co_await bus.read(reg_sig_status)};
        check_sig_status(value, false, false, true, true);  // 已锁定、仍选外部输入

        // 只选片内源、不让能：选择位生效，但两路输出被门成恒低，sourceReady 必须为 0
        co_await bus.write(reg_sig_ctrl, bit_mask(sig_select));
        value = co_await bus.read(reg_sig_ctrl);
        CHECK_EQ(value, bit_mask(sig_select));
        value = co_await bus.read(reg_sig_status);
        check_sig_status(value, false, true, true, false);

        // 使能片内源并切换到片内源
        co_await bus.write(reg_sig_ctrl, bit_mask(sig_enable) | bit_mask(sig_select));
        value = co_await bus.read(reg_sig_ctrl);
        CHECK_EQ(value, bit_mask(sig_enable) | bit_mask(sig_select));
        value = co_await bus.read(reg_sig_status);
        check_sig_status(value, true, true, true, true);  // 四个状态位全 1

        // 片内源（640ns / 160ns）与外部输入（400ns / 120ns）的理论值不同，
        // 因此两次测量能区分「切换生效」与「切换没生效」
        CHECK_MESSAGE(co_await run_measurement(port, bus, gate_slow), "片内源测量的中断超时");
        auto record{co_await read_record(bus)};
        check_record(record, expect(gate_slow, 0u, internal_period, internal_offset));
        co_await acknowledge_result(bus);

        // 切回外部输入：同一寄存器里的选择位清 0，外部引脚上的信号重新成为被测对象
        co_await bus.write(reg_sig_ctrl, 0u);
        value = co_await bus.read(reg_sig_ctrl);
        CHECK_EQ(value, 0u);
        value = co_await bus.read(reg_sig_status);
        check_sig_status(value, false, false, true, true);

        CHECK_MESSAGE(co_await run_measurement(port, bus, gate_slow), "外部输入测量的中断超时");
        record = co_await read_record(bus);
        check_record(record, expect(gate_slow, 1u));
        co_await acknowledge_result(bus);

        co_await port.stimulate(2zu);
        co_await eval_finish();
    }

    task<void> busy_clear(port_t& port, bus_t& bus)
    {
        co_await init_dut(port, bus);

        // 先留下一条未读结果（resultValid=1、序号 0），再启动一次长闸门的新测量
        CHECK_MESSAGE(co_await run_measurement(port, bus, gate_fast), "第一次测量的中断超时");
        std::uint32_t value{co_await bus.read(reg_status)};
        check_status(value, false, true, false, true);
        value = co_await bus.read(reg_result_seq);
        CHECK_EQ(value, 0u);

        // 只清中断挂起位（不动 resultValid），保证后面的 wait_interrupt 等的是本次测量完成
        co_await clear_irq_pending(bus);
        co_await start_measurement(bus, gate_slow, true);
        co_await port.stimulate(2zu);
        value = co_await bus.read(reg_status);
        check_status(value, true, true, false, false);

        // busy 期间写 CTRL.clear：当拍生效，只清结果区与标志，busy 保持为 1
        co_await bus.write(reg_ctrl, bit_mask(ctrl_irq_enable) | bit_mask(ctrl_clear));
        value = co_await bus.read(reg_status);
        check_status(value, true, false, false, false);
        value = co_await bus.read(reg_result_seq);
        CHECK_EQ(value, 0u);
        const auto cleared{co_await read_record(bus)};
        CHECK_EQ(cleared.gate_cnt, 0u);
        CHECK_EQ(cleared.edge_cnt, 0u);
        CHECK_EQ(cleared.phase_cnt, 0u);
        CHECK_EQ(cleared.seq, 0u);
        CHECK_EQ(port.interrupt, 0u);

        // 在途测量继续跑完：中断照常出现、结果照常锁存，序号从 0 重新开始
        CHECK_MESSAGE(co_await wait_interrupt(port, 4u * gate_slow + 200u), "在途测量的中断超时");
        CHECK_EQ(port.interrupt, 1u);
        value = co_await bus.read(reg_status);
        check_status(value, false, true, false, true);
        value = co_await bus.read(reg_lost_count);
        CHECK_EQ(value, 0u);
        const auto record{co_await read_record(bus)};
        check_record(record, expect(gate_slow, 0u));
        co_await acknowledge_result(bus);

        co_await port.stimulate(2zu);
        co_await eval_finish();
    }

    task<void> force_stop(port_t& port, bus_t& bus)
    {
        co_await init_dut(port, bus);
        port.src_locked = 1;
        co_await port.stimulate(8zu);

        // 空闲时写 forceStop 不应产生任何结果或标志（只有写 1 的那一拍有动作）
        co_await bus.write(reg_ctrl, bit_mask(ctrl_force_stop));
        co_await port.stimulate(2zu);
        std::uint32_t value{co_await bus.read(reg_status)};
        check_status(value, false, false, false, false);
        CHECK_EQ(port.interrupt, 0u);
        value = co_await bus.read(reg_ctrl);
        CHECK_EQ(value, 0u);  // forceStop 是自清位，读回为 0

        // 选中外部输入（默认），启动一次永远等不到参考沿的测量：busy 一直为 1。
        // 外部输入在本用例里没有生成时钟（clock_set::internal_clock_only），保持 0。
        co_await start_measurement(bus, gate_slow, true);
        co_await port.stimulate(4zu);
        value = co_await bus.read(reg_status);
        check_status(value, true, false, false, false);
        CHECK_EQ(port.interrupt, 0u);

        // 等 200 个低速周期确认它确实卡在等待边沿，而不是自己完成了
        co_await port.stimulate(200zu);
        value = co_await bus.read(reg_status);
        check_status(value, true, false, false, false);

        // 结果字不复位：先记录复位后的（未定义）值，用于验证 forceStop 不会改动结果区
        const auto result_before{co_await read_record(bus)};

        // CTRL.forceStop：撤销 busy，不产生结果、不置中断挂起位，也不改动结果区
        co_await bus.write(reg_ctrl, bit_mask(ctrl_irq_enable) | bit_mask(ctrl_force_stop));
        co_await port.stimulate(2zu);
        value = co_await bus.read(reg_status);
        check_status(value, false, false, false, false);
        CHECK_EQ(port.interrupt, 0u);
        value = co_await bus.read(reg_irq_status);
        check_irq_status(value, false, false, false);
        const auto result_after{co_await read_record(bus)};
        CHECK_EQ(result_after.gate_cnt, result_before.gate_cnt);
        CHECK_EQ(result_after.edge_cnt, result_before.edge_cnt);
        CHECK_EQ(result_after.phase_cnt, result_before.phase_cnt);
        CHECK_EQ(result_after.seq, result_before.seq);
        CHECK_EQ(result_after.seq, 0u);
        value = co_await bus.read(reg_lost_count);
        CHECK_EQ(value, 0u);

        // 强制停止后必须能重新启动：切到有边沿的片内源，完成一次正常测量
        co_await bus.write(reg_sig_ctrl, bit_mask(sig_enable) | bit_mask(sig_select));
        co_await port.stimulate(8zu);
        CHECK_MESSAGE(co_await run_measurement(port, bus, gate_fast), "强制停止后重新测量的中断超时");
        const auto record{co_await read_record(bus)};
        check_record(record, expect(gate_fast, 0u, internal_period, internal_offset));
        co_await acknowledge_result(bus);

        co_await port.stimulate(2zu);
        co_await eval_finish();
    }

    task<void> second_reset(port_t& port, bus_t& bus)
    {
        co_await init_dut(port, bus);

        // 先让 DUT 处于「有结果、片内源已选中」的非默认状态
        CHECK_MESSAGE(co_await run_measurement(port, bus, gate_fast), "测量的中断超时");
        const auto result_before{co_await read_record(bus)};
        co_await bus.write(reg_sig_ctrl, bit_mask(sig_enable) | bit_mask(sig_select));

        // 复位再次生效：中断清除、状态归零、传输接口重新不接受传输
        co_await port.stimulate();
        port.resetn = 0;
        port.src_locked = 0;
        co_await port.stimulate(4zu);
        CHECK_EQ(port.interrupt, 0u);
        co_await bus.assert_reset_idle(port);

        co_await port.stimulate();
        port.resetn = 1;
        co_await port.stimulate(8zu);

        std::uint32_t value{co_await bus.read(reg_status)};
        check_status(value, false, false, false, false);
        value = co_await bus.read(reg_gate_target);
        CHECK_EQ(value, 0u);
        // 结果字不复位：二次复位保留上一次测量值；只有 RESULT_SEQ 随序号计数器复位为 0
        const auto result_after{co_await read_record(bus)};
        CHECK_EQ(result_after.gate_cnt, result_before.gate_cnt);
        CHECK_EQ(result_after.edge_cnt, result_before.edge_cnt);
        CHECK_EQ(result_after.phase_cnt, result_before.phase_cnt);
        CHECK_EQ(result_after.seq, 0u);
        value = co_await bus.read(reg_version);
        CHECK_EQ(value, version_value);
        value = co_await bus.read(reg_sig_ctrl);
        CHECK_EQ(value, 0u);
        // 复位同样把 MMCM 的锁定指示拉低（测试模型：复位期间 locked = 0）
        value = co_await bus.read(reg_sig_status);
        check_sig_status(value, false, false, false, true);

        co_await port.stimulate(2zu);
        co_await eval_finish();
    }

    /// 用例入口：本模块唯一还需要 DUT 类型的地方。
    ///
    /// `bench_t` 由消费方定义，提供：
    ///   - `using dut_t = ...`（Verilator 生成的 DUT 类型）；
    ///   - `port_t port`（公共端口）；
    ///   - `bus_t& bus`（或派生自 bus_t 的成员，如 AXI/UART 实现）。
    template <typename bench_t>
    void run_case(std::string_view base_name, clock_set clocks, task<void> (*scenario)(port_t&, bus_t&))
    {
        dut_context<typename bench_t::dut_t, verilator::VerilatedFstC> ctx{ctx_opt};
        ctx.set_base_name(base_name);
        bench_t bench{ctx.dut()};

        ctx.add_task(generate_clock(bench.port.clock, clock_period));
        ctx.add_task(generate_clock(bench.port.dsp_clock, dsp_period));
        if(clocks.external)
        {
            ctx.add_task(generate_clock(bench.port.ext_sig1, external_period));
            ctx.add_task(generate_clock(bench.port.ext_sig2, external_period, external_offset));
        }
        if(clocks.internal)
        {
            ctx.add_task(generate_clock(bench.port.int_sig1, internal_period));
            ctx.add_task(generate_clock(bench.port.int_sig2, internal_period, internal_offset));
        }
        ctx.add_task(scenario(bench.port, bench.bus));
        ctx.loop_until_finish(20_ms);
        MESSAGE(ctx.stats());
    }
}  // namespace dpm_top_test
