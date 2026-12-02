package DigitalPhaseMeter

import chisel3.*
import chisel3.experimental.noPrefix
import chisel3.ltl.AssertProperty
import chisel3.ltl.Sequence.BoolSequence
import chisel3.util.*

class UartBundle extends Bundle:
    val sig = Output(Bool())
    val data = DeqIO(UInt(8.W))

class UartTx(using val cfg: Config) extends Module:
    private val mantissaWidth = cfg.uartClkDivMantissaWidth
    override def desiredName: String = s"UartTxM$mantissaWidth"
    val io = IO(UartBundle())
    // 移位寄存器末尾放两个停止位标记：第 9 个触发沿输出停止位，第 10 个触发沿
    // 把它移空并把 ready 拉高。这样 ready 在停止位完整发送完之前保持为假，
    // 背靠背发送时下一帧的起始位不会挤掉停止位。
    private val shiftReg = RegInit(0.U(10.W))
    private val ready = shiftReg === 0.U
    io.data.ready := ready
    private val sig = RegInit(true.B)
    io.sig := sig
    when(io.data.fire):
        shiftReg := Cat(true.B, true.B, io.data.bits)
        sig := false.B
    private val busy = RegNext(!ready, false.B)
    private val trigger = ClockDivider(cfg.clockFrequency.toDouble / cfg.uartBaudRate, busy, mantissaWidth)
    when(trigger):
        sig := shiftReg(0)
        shiftReg := shiftReg >> 1.U

    // 握手后必须立即进入起始位：下一个周期线上为低。若触发器与握手同拍、或
    // 加载通路被后写的触发器分支覆盖，起始位会被吞掉，整帧数据错位。
    AssertProperty(io.data.fire |=> !io.sig, label = Some("start bit must follow a data handshake"))
    // 只有帧在途时才允许分频器脉冲；空闲时出现脉冲会把发送线错误拉低，
    // 下游会把它当成一个假起始位。
    AssertProperty(trigger |-> busy, label = Some("divider pulse only while a frame is in flight"))
    // 接收一个字节后 ready 至少保持一拍为低：一帧的停止位还没移完时若又接收
    // 新数据，后写的触发器分支会把新帧的起始位挤掉。
    AssertProperty(io.data.fire |=> !io.data.ready, label = Some("ready must drop after accepting a byte"))
    // 空闲且没有新数据时，发送线保持空闲高电平。
    AssertProperty(io.data.ready && !io.data.fire |=> io.sig, label = Some("line must idle high"))

class UartRx(using val cfg: Config) extends Module:
    private val mantissaWidth = cfg.uartClkDivMantissaWidth
    private val overSample = cfg.uartOverSample
    override def desiredName: String = s"UartRxM${mantissaWidth}O$overSample"
    require(overSample >= 8)
    val io = IO(Flipped(UartBundle()))
    private val pipeline = noPrefix(MyShiftRegisters(io.sig, 3, true.B))
    private val sig = pipeline.last
    // 采样时钟常开：接收不能依赖下游是否 ready，否则下游未就绪时整帧都会漏采。
    // 下游的背压只影响 data.valid 何时被消费，不影响线上的采样。
    private val trigger =
        ClockDivider(cfg.clockFrequency.toDouble / cfg.uartBaudRate / overSample, true.B, mantissaWidth)

    private object StateEnum extends ChiselEnum { val sIdle, sStart, sSampling, sStop = Value }
    import StateEnum.*
    private val state = RegInit(sIdle)
    private val isIdle = dontTouch(state === sIdle)

    private val sampleCounter = Counter(0 until overSample, trigger, isIdle)
    private val (sampleCnt, sampleCntOverflow) = sampleCounter
    sampleCnt.suggestName("sampleCnt")
    sampleCntOverflow.suggestName("sampleCntOverflow")
    private def genSample =
        val samples = Reg(Vec(3, Bool()))
        val middleIndex = overSample / 2 - 1
        val sampleIndexes = Seq((middleIndex - 1).U, middleIndex.U, (middleIndex + 1).U)
        samples.zip(sampleIndexes).foreach((sample, index) => when(sampleCnt === index) { sample := sig })
        samples(0) & samples(1) | samples(0) & samples(2) | samples(1) & samples(2)
    private val sample = noPrefix(genSample)

    private val startDetector = pipeline.last && !pipeline.init.last
    private val isSampling = dontTouch(state === sSampling)
    private val bitCounter = Counter(0 until 8, sampleCntOverflow, !isSampling)
    private val (bitCnt, bitCntOverflow) = bitCounter
    bitCnt.suggestName("bitCnt")
    bitCntOverflow.suggestName("bitCntOverflow")
    switch(state):
        is(sIdle) { when(startDetector) { state := sStart } }
        is(sStart) { when(sampleCntOverflow) { state := Mux(sample, sIdle, sSampling) } }
        is(sSampling) { when(bitCntOverflow) { state := sStop } }
        is(sStop) { when(sampleCntOverflow) { state := sIdle } }
    private val shiftReg = ShiftRegisters(sample, 8, isSampling && sampleCntOverflow)
    io.data.bits := Cat(shiftReg)
    private val valid = RegInit(false.B)
    private val isStop = dontTouch(state === sStop)
    when(isStop && sampleCntOverflow && sample) { valid := true.B }.elsewhen(io.data.fire) { valid := false.B }
    io.data.valid := valid

    // 空闲时检测到起始沿，下一个周期必须进入起始位状态，否则整帧会在空闲态被丢掉。
    AssertProperty(
        isIdle && startDetector |=> state === sStart,
        label = Some("start edge must launch the start-bit state")
    )
    // 起始位中点采样为高说明是线上毛刺：必须回到空闲，不能进入数据采样。
    AssertProperty(
        state === sStart && sampleCntOverflow && sample |=> isIdle,
        label = Some("false start bit must return to idle")
    )
    AssertProperty(
        state === sStart && sampleCntOverflow && !sample |=> state === sSampling,
        label = Some("confirmed start bit must enter data sampling")
    )
    // 数据采样期间，帧内的数据沿不能重启接收状态；只有位计数满时才离开采样态。
    AssertProperty(
        isSampling && !bitCntOverflow |=> isSampling,
        label = Some("mid-frame edge must not restart sampling")
    )
    // valid 拉高后必须保持到握手，避免下游还没取走就被撤销。
    AssertProperty(io.data.valid && !io.data.fire |=> io.data.valid, label = Some("valid must hold until consumed"))

object EmitUartTx extends Main:
    protected def emit: Unit = emitSystemVerilog(UartTx())

object EmitUartRx extends Main:
    protected def emit: Unit = emitSystemVerilog(UartRx())
