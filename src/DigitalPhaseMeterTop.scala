package DigitalPhaseMeter

import chisel3.*

/** 数字相位计顶层实现（FPGA 与 ASIC 各生成一份）
  *
  * 把 PS 侧的 AXI4-Lite 从口、控制/结果寄存器堆、输入选择、测量控制器与中断连成一个 Vivado IP：
  *
  * {{{
  *   s_axi_lite ──► Axi4LiteSlave ──► ControlRegs ──► Controller ──► PhaseMeter（dspClock 域）
  *                                        ▲              ▲
  *                                        │              │ extSig_sig1/sig2（异步被测信号）
  *                                        │         SignalInputMux（主时钟域，门控 + 二选一）
  *                                        │              ▲        ▲
  *                                        └──────────────┘        │
  *                                          结果（4 个只读寄存器）  │
  *                                     intSig_sig1/intSig_sig2（MMCM 两路输出）  extSig_sig1/sig2（外部引脚）
  * }}}
  *
  * 数据通道就是寄存器本身（GPIO 式）：一次测量的结果只有 4 个字，`ControlRegs` 直接把最新结果锁存进 只读寄存器，PS 收到中断后读走即可，因此 IP 内部没有 BRAM，也只有一个 AXI4-Lite 从口。
  *
  * AXI4-Lite 从口固定为 32 位地址 / 32 位数据，不开放配置。寄存器堆只按 `addr[5:2]` 译码，因此 `Axi4LiteSlave` 只把低 6 位地址交给下游（`addrUsedWidth =
  * 6`）；数据通路是 32 位寄存器，写数据保持全宽（`dataUsedWidth = 32`）。
  *
  * 信号输入有两条来源，由 `SIG_CTRL` 在 PL 内切换（使能门控与二选一都在主时钟域，见 `SignalInputMux`）：
  *
  *   - **外部输入**：`extSig_sig1` / `extSig_sig2` 两个引脚（本仓库默认约束到 W18 / W19，LVCMOS33），异步信号由 测量核心的采样链同步；
  *   - **片内信号源**：PL 内 MMCM（`dpm_mmcm_src`，动态可重配置）以主时钟为参考产生**两路同频、相位差可调**的 时钟，频率与相位差都由 MMCM 的配置寄存器通过 DRP
  *     设定；两路时钟对测量域同样是异步输入，与外部引脚 共用同一条采样链。
  *
  * 时钟与复位：`clock` 是主时钟（低速域，PS 的 FCLK_CLK0，50MHz），`resetn` 是 PS 送来的低有效 异步复位。顶层只在主时钟域例化 一个 `ResetSynchronizer`：`resetn`
  * 异步置位、与 `clock` 同步释放，输出作为 `ControlRegs` / `Axi4LiteSlave` / `Controller` 的隐式复位。 高速域（`dspClock`）的复位同步器在 `PhaseMeter`
  * 内部：`Controller` 把本域的高有效 `reset` 接到 `PhaseMeter.reset`，由宏内的 `ResetSynchronizer` 按 `dspClock`
  * 再同步释放。复位释放必须与**消费它的时钟**同域：两个时钟都源自 MMCM、 相位关系不固定， 拿主时钟域的复位直接释放高速域的寄存器会在释放沿上违反建立/保持时间。
  *
  * 平台选择：`cfg.platform` 决定实现风格。`Config.fpga` 是默认的 FPGA 实现（DSP 计数器用 DSP48E1 累加器、复位为同步 `Bool`）；`Config.asic` 是 ASIC 实现（DSP
  * 计数器为 `asicDspCounterPipeline` 级分段流水线、复位为 `AsyncReset`）。平台由生成主类显式选择，同一份代码生成两份产物： `EmitDigitalPhaseMeterTop` →
  * `build/chisel/DigitalPhaseMeterTop/`， `EmitDigitalPhaseMeterTopA` → `build/chisel/DigitalPhaseMeterTopA/`；生成物里没有平台宏，
  * 也没有包装层或平台分支。
  *
  * @param cfg
  *   全局配置：平台与三个计数器位宽
  */
class DigitalPhaseMeterTop(using val cfg: Config) extends TopModule:
    // AXI4-Lite 端口固定 32 位地址 / 32 位数据；寄存器堆只按 addr[5:2] 译码，
    // 因此从口只把低 6 位地址交给下游，写数据保持全宽（数据通路是 32 位寄存器）
    private val axiAddrUsedWidth = 6
    private val axiDataUsedWidth = 32
    // 高速测量时钟
    val dspClock = IO(Input(Clock()))
    // 外部被测信号输入（异步）
    val extSig = IO(Input(PhaseMeterSignalPayload()))
    // 片内信号源：PL 内 MMCM 产生的两路同频、相位差可调的时钟（异步于测量时钟域）
    val intSig = IO(Input(PhaseMeterSignalPayload()))
    // 片内信号源 MMCM 的锁定指示（异步电平）
    val srcLocked = IO(Input(Bool()))
    // 控制/状态与结果寄存器从口
    val port = FlatIO(new Bundle:
        val (s_axi_lite, s_uart) = cfg.platform match
            case Platform.FPGA => (Some(Axi4LiteSlavePorts()), None)
            case Platform.ASIC => (None, Some(UartSlavePorts())))
    // 测量完成中断，高有效电平
    val interrupt = IO(Output(Bool()))

    private val controller = Module(Controller())
    controller.dspClock := dspClock

    private val controlRegs = Module(ControlRegs(axiAddrUsedWidth, axiDataUsedWidth))
    // MMCM 的 locked 异步于主时钟，同步后再进状态寄存器
    controlRegs.io.srcLocked := srcLocked

    // 输入选择在主时钟域完成（门控 + 二选一），输出作为异步被测信号进控制器；
    // 使能与选择位取自同一域的寄存器堆，因此写寄存器与切换同拍生效，不需要跨时钟域
    controller.io.sig := SignalInputMux(controlRegs.io.sigEnable, controlRegs.io.srcSelect, extSig, intSig)

    (port.s_axi_lite, port.s_uart) match
        case (Some(s_axi_lite), None) =>
            // 寄存器堆只按 `addr[5:2]` 译码，地址高位不参与任何逻辑，因此 AXI 从口只把低 6 位地址交给下游
            // （命令总线本身就是 6 位地址，不再零扩展）；数据通路是 32 位寄存器，写数据保持全宽。
            // 行为与全宽锁存完全一致，只是不再产生「未读寄存器位被 trim」的 Synth 8-3936 告警。
            val axiLiteSlave = Module(Axi4LiteSlave(axiAddrUsedWidth, axiDataUsedWidth))
            // AXI4-Lite 从口 ↔ 寄存器堆
            s_axi_lite :<>= axiLiteSlave.io.axi
            controlRegs.io.wr :<>= axiLiteSlave.io.wr
            controlRegs.io.rd :<>= axiLiteSlave.io.rd
            axiLiteSlave.io.rdData := controlRegs.io.rdData
        case (None, Some(s_uart)) =>
            val uartSlave = Module(UartSlave())
            // UART 从口 ↔ 寄存器堆
            s_uart :<>= uartSlave.io.uart
            controlRegs.io.wr :<>= uartSlave.io.wr
            controlRegs.io.rd :<>= uartSlave.io.rd
            uartSlave.io.rdData := controlRegs.io.rdData
        case _ => require(false, "AXI4-Lite 和 UART 从口应有且只有一个激活")

    // 寄存器堆 ↔ 控制器（测量请求/结果）
    controller.io.in := controlRegs.io.request
    controlRegs.io.response := controller.io.out
    controller.io.forceStop := controlRegs.io.forceStop

    interrupt := controlRegs.io.interrupt

object EmitDigitalPhaseMeterTop extends Main:
    protected def emit = emitSystemVerilog(DigitalPhaseMeterTop())

object EmitDigitalPhaseMeterTopA extends Main(using Config.asic):
    protected def emit = emitSystemVerilog(DigitalPhaseMeterTop())
