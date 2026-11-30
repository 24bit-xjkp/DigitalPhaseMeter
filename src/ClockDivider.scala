package DigitalPhaseMeter

import scala.math.round

import chisel3.*
import chisel3.ltl.AssertProperty
import chisel3.ltl.Sequence.BoolSequence
import chisel3.util.*

class ClockDividerIO extends Bundle:
    val out = Output(Bool())

class ClockDivider(val divider: Double, val mantissaWidth: Int = 4)(using val cfg: Config) extends Module:
    require(divider >= 2 && mantissaWidth > 0)
    val io = IO(ClockDividerIO())
    private val mod1 = divider.toInt - 1
    private val mod2 = mod1 + 1
    private val mantissaStep = round((divider - divider.toInt) * (1 << mantissaWidth))
    private val modSelect = WireInit(false.B)
    private val mod = Mux(modSelect, mod2.U, mod1.U)
    private val cntWidth = log2Ceil(mod2 + 1)
    private val cnt = Reg(UInt(cntWidth.W))
    private val mantissaAcc = RegInit(0.U(mantissaWidth.W))

    override def desiredName: String = s"ClockDividerI${cntWidth}M$mantissaWidth"
    private val cntOverflow = cnt === 0.U
    cnt := Mux(reset.asBool || cntOverflow, mod, cnt - 1.U)
    when(cntOverflow):
        val mantissaNext = mantissaAcc +& mantissaStep.U
        modSelect := mantissaNext.head(1)
        mantissaAcc := mantissaNext.tail(1)
    private val outReg = RegNext(cntOverflow, false.B)
    io.out := outReg

    // 显式用复位做 disable：自由运行的实例（UartRx 的过采样时钟）没有复位，
    // 默认的“复位完成后再检查”会退化成一直禁用，断言会被整段优化掉。
    // 下面三条在任意计数初值下都成立，不依赖仿真 0 时刻的寄存器初值。
    private val assertDisable = reset.asBool
    // 溢出后必须重新装载短周期或长周期的模值；若重载值被位宽截断/选错，
    // 平均分频比会整体偏移，UART 的位时随之漂移。
    AssertProperty(
        cntOverflow |=> (cnt === mod1.U || cnt === mod2.U),
        disable = Some(assertDisable.asDisable),
        label = Some("divider must reload with the short or long modulus after an overflow")
    )
    // 每个溢出都必须在下一拍产生一个输出脉冲：漏脉冲会让位时变长。
    AssertProperty(
        cntOverflow |=> io.out,
        disable = Some(assertDisable.asDisable),
        label = Some("every overflow must produce an output pulse")
    )
    // 重载值非零（divider >= 2 ⇒ mod1 >= 1），溢出不能连续发生；输出脉冲是
    // 溢出的寄存版本，因此脉冲不会连续两拍为高（UART 依赖单周期脉冲作位时基准）。
    AssertProperty(
        cntOverflow |=> !cntOverflow,
        disable = Some(assertDisable.asDisable),
        label = Some("divider overflow must not occur in consecutive cycles")
    )

object ClockDivider:
    def apply(divider: Double, enable: Bool, mantissaWidth: Int = 4)(using cfg: Config) =
        val reset = if cfg.platform == Platform.FPGA then !enable else (!enable).asAsyncReset
        val clkDiv = withReset(reset) { Module(new ClockDivider(divider, mantissaWidth)) }
        clkDiv.io.out

object EmitClockDivider extends Main:
    protected def emit: Unit = emitSystemVerilog(new ClockDivider(33.333))
