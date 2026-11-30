package DigitalPhaseMeter

import scala.math.max

import chisel3.*
import chisel3.ltl.AssertProperty
import chisel3.util.*

/** 相位计输入信号，sig1为参考信号，sig2为被测信号
  */
class PhaseMeterSignalPayload extends Bundle:
    val sig1, sig2 = Bool()

/** 相位计响应负载
  *
  * @param cfg
  *   全局配置；`edgeCnt` / `phaseCnt` 的宽度分别取 `cfg.edgeCntWidth` / `cfg.phaseCntWidth`
  */
open class PhaseMeterResponsePayload(using val cfg: Config) extends Bundle:
    // 检测到参考信号的总边沿数
    val edgeCnt = UInt(cfg.edgeCntWidth.W)
    // 相位差计数
    val phaseCnt = UInt(cfg.phaseCntWidth.W)

/** 相位计状态机枚举
  */
object PhaseMeterStateEnum extends ChiselEnum:
    val sIdle, sWaitStart, sMeasuring, sWaitStop = Value

/** 相位计，工作在高速时钟域
  *
  * @param cfg
  *   全局配置：边沿/相位计数器位宽与平台实现（FPGA 为单级累加器、ASIC 为分段流水线）。ASIC 计数器的段间进位要传播 `asicDspCounterPipeline - 1`
  *   拍，本模块把停止响应延后同样拍数；实际读数发生在慢时钟域的响应握手里（远晚于进位传播完）， 因此计数器不需要输出对齐延迟链。`clear` 只在 `sIdle` 拉高，清零同拍生效。
  */
class PhaseMeter(using val cfg: Config) extends Module:
    val io = IO(new Bundle:
        // 输入信号
        val sig = Input(PhaseMeterSignalPayload())
        // 请求控制字
        val request = Input(Bool())
        // 响应控制字
        val response = EnqIO(PhaseMeterResponsePayload())
        // 强制结束测量
        val forceStop = Input(Bool()))
    // 复位同步器放在 PhaseMeter 内部：reset 是来自低速域的高有效复位，
    // 这里按 clock（dspClock）异步置位、同步释放，保证宏内所有高速寄存器
    // 的复位释放与它们的时钟同域。做硬宏时同步链也因此在宏内部，顶层只
    // 需要把 reset 当普通异步输入送进来。
    private val syncReset = ResetSynchronizer(clock, reset, true)
    protected override def implicitReset = syncReset

    // 四个跨域/异步输入都先经检测器的组合输出，再统一打一拍送进 FSM 与计数器控制逻辑。
    // 这一拍是 450MHz 时序的一部分：不寄存时「检测器最后一级 → 组合脉冲 → FSM/使能译码」
    // 是两级 LUT + 长布线（实测单条 0.188~0.212ns 余量）；寄存后检测器输出只驱动本地
    // 触发器，FSM 的输入来自寄存器，路径大幅缩短。
    //
    // 四个信号都延迟同样的 1 拍（包括 request/responseReady），因此：
    //   - 握手只是整体晚 1 个高速周期，协议（电平翻转 + 同步链）不受影响；
    //   - pulseSig1Valid/pulseSig2Valid/phaseCntEnable 之间的相对时序不变，
    //     相位计数窗口长度不变（测量语义不变）。
    private val pulseSig1 = RegNext(EdgeDetector(io.sig.sig1))
    private val pulseSig2 = RegNext(EdgeDetector(io.sig.sig2))

    private val request = RegNext(CdcToggleHandShake.receive(io.request))
    private val responseReady = RegNext(CdcToggleHandShake.receive(io.response.ready))
    private val responseValid = CdcToggleHandShake.send(io.response.valid)
    private val forceStop = RegNext(CdcToggleHandShake.receive(io.forceStop))

    import PhaseMeterStateEnum.*
    private val state = RegInit(sIdle)
    addAttribute(state, """fsm_encoding = "auto"""")
    switch(state):
        is(sIdle) { when(request) { state := sWaitStart } }
        is(sWaitStart) { when(pulseSig1) { state := sMeasuring } }
        is(sMeasuring) { when(request) { state := sWaitStop } }
        is(sWaitStop) { when(responseReady) { state := sIdle } }
    when(forceStop) { state := sIdle }
    private val isIdle = dontTouch(state === sIdle)
    // 请求只可能在 sIdle（启动）或 sMeasuring（停止）被接收；落到别的状态说明两侧 FSM 失配，
    // 该请求会被静默丢弃，随后握手永远等不到应答。依赖 50MHz/450MHz 下 CDC 往返短于一个慢周期。
    AssertProperty(
        !(request && !state.isOneOf(sIdle, sMeasuring)),
        "request in a state that cannot accept it"
    )
    private val isFPGA = cfg.platform == Platform.FPGA
    // 复位值取 true：空闲拍本来就会重新置位；给出确定初值，避免 xsim 复位后第一拍为 X
    private val needSendResponse = if isFPGA then RegInit(true.B) else Reg(Bool())
    when(isIdle) { needSendResponse := true.B }
    when(state === sWaitStart && pulseSig1) { responseValid.send() }
    // ASIC：停止响应再延后 depth - 3 拍，给计数器的段间进位传播留时间
    // state === sWaitStop会提 1 拍延迟，doResponseValidSend会提供 1 拍延迟
    private val delay = if isFPGA then 0 else max(cfg.asicDspCounterPipeline - 3, 0)
    private val isWaitStop = ShiftRegister(state === sWaitStop, delay)
    private val responseValidSendDelay = if isFPGA then 0 else 1
    private val doResponseValidSend = ShiftRegister(isWaitStop && pulseSig2 && needSendResponse, responseValidSendDelay)
    when(doResponseValidSend):
        responseValid.send()
        needSendResponse := false.B

    // 计数器控制脚全部寄存器化（450MHz 的关键路径）：clearCnt / pulseSig1Valid /
    // pulseSig2Valid / phaseCntEnable 都是寄存器，直接驱动计数器的控制脚——FPGA 下是
    // DSP48E1 的 RSTP/CEP，ASIC 下 clearCnt 驱动分段计数器的异步复位端（RESET_B），
    // 另两个是段内加数/使能。
    //
    // 置位与清零必须**用同一级延迟**（pulseSig1Valid / pulseSig2Valid）：相位计数的是
    // 「sig1 检测沿 → sig2 检测沿」之间的高速时钟周期数，两个边沿脉冲经同样的边沿检测
    // 流水线后相隔 K 拍，那么使能窗口也必须是 K 拍
    private val clearCnt = RegNext(isIdle)
    private val pulseSig1Valid = RegNext(state.isOneOf(sWaitStart, sMeasuring) && pulseSig1)
    private val pulseSig2Valid = RegNext(pulseSig2)
    // 无复位值在 xsim 里是 X，在第一次测量时经 `cnt + enable` 污染计数器
    private val phaseCntEnable = if isFPGA then RegInit(false.B) else Reg(Bool())
    // forceStop 必须与 idle 同拍撤销使能：否则「sig1 之后、sig2 之前」被中止时使能会残留，
    // 下一次测量在下一个 sig2 沿之前启动，相位计数器就会从退出 idle 起提前开窗，phaseCnt 偏大。
    when(forceStop || isIdle || pulseSig2Valid) { phaseCntEnable := false.B }
        .elsewhen(pulseSig1Valid) { phaseCntEnable := true.B }
    AssertProperty(!(isIdle && phaseCntEnable), "phaseCntEnable must be low while idle")

    io.response.bits.edgeCnt := DspCounter(cfg.edgeCntWidth, clearCnt, pulseSig1Valid)
    io.response.bits.phaseCnt := DspCounter(cfg.phaseCntWidth, clearCnt, phaseCntEnable)

object EmitPhaseMeter extends Main:
    protected def emit = emitSystemVerilog(PhaseMeter())

object EmitPhaseMeterA extends Main(using Config.asic):
    protected def emit = emitSystemVerilog(PhaseMeter())
