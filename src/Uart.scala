package DigitalPhaseMeter

import chisel3.*
import chisel3.experimental.noPrefix
import chisel3.ltl.AssertProperty
import chisel3.ltl.Sequence.BoolSequence
import chisel3.util.*

class UartTxBundle extends Bundle:
    val sig = Output(Bool())
    val data = DeqIO(UInt(8.W))

class UartRxBundle extends Bundle:
    val sig = Input(Bool())
    val data = ValidIO(UInt(8.W))

class UartTx(using val cfg: Config) extends Module:
    private val mantissaWidth = cfg.uartClkDivMantissaWidth
    override def desiredName: String = s"UartTxM$mantissaWidth"
    val io = IO(new UartTxBundle)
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
    val io = IO(new UartRxBundle)
    private val pipeline = noPrefix(MyShiftRegisters(io.sig, 3, true.B))
    private val sig = pipeline.last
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
    private val shiftReg = withReset(isIdle) { RegInit(0x100.U(9.W)) }
    private val isStop = dontTouch(state === sStop)
    // 停止位中点的三次采样全部寄存完成即可判定停止位，
    // 此时立即回到空闲：停止位还剩半个位时，背靠背发送的下一帧起始沿也能被检测到。
    private val sampleReady = sampleCnt === (overSample / 2).U
    private val stopBitSampled = isStop && sampleReady && sample
    switch(state):
        is(sIdle) { when(startDetector) { state := sStart } }
        is(sStart) { when(sampleCntOverflow) { state := Mux(sample, sIdle, sSampling) } }
        is(sSampling) { when(shiftReg(0)) { state := sStop } }
        is(sStop) { when(sampleReady) { state := sIdle } }
    // ValidIO 只保证 valid 有效期间 bits 有效：停止位采样后状态立即回到空闲，
    // ASIC 变体会把 shiftReg 异步清回起始标记，因此数据要先寄存一拍再与 valid 对齐。
    private val valid = RegNext(stopBitSampled, false.B)
    io.data.valid := valid
    when(isSampling && sampleCntOverflow) { shiftReg := Cat(sample, shiftReg.head(8)) }
    io.data.bits := shiftReg.head(8)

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
    // 数据采样期间，帧内的数据沿不能重启接收状态；只有 8 个数据位都移入、起始
    // 标记到达最低位后才离开采样态。
    AssertProperty(
        isSampling && !shiftReg(0) |=> isSampling,
        label = Some("mid-frame edge must not restart sampling")
    )

object EmitUartTx extends Main:
    protected def emit: Unit = emitSystemVerilog(UartTx())

object EmitUartRx extends Main:
    protected def emit: Unit = emitSystemVerilog(UartRx())
