package DigitalPhaseMeter

import chisel3.*

/** 复位同步器：异步置位、同步释放
  *
  * @param activeHigh
  *   是否为高电平有效
  * @param n
  *   同步释放的延迟级数
  */
class ResetSynchronizer(val activeHigh: Boolean = false, val n: Int = 4) extends RawModule:
    require(n >= 2)
    val clock = IO(Input(Clock()))
    // 异步复位输入
    val asyncReset = IO(Input(AsyncReset()))
    // 与 clock 同步的复位输出，高有效
    val reset = IO(Output(Bool()))
    override def desiredName: String = s"ResetSynchronizer${if activeHigh then "P" else "N"}"

    // 复位链的寄存器用异步复位：resetn 拉低时立即清零，输出随之置位
    reset := withClockAndReset(clock, if activeHigh then asyncReset else (!asyncReset.asBool).asAsyncReset):
        MyShiftRegister(false.B, n, true.B)

object ResetSynchronizer:
    /** 例化复位同步器，并按 `cfg.platform` 选择输出类型
      *
      * 同步链本身只产生与 `clock` 对齐的高有效 `Bool`；`cfg.platform = Platform.ASIC` 时把它转成 `AsyncReset`，`Platform.FPGA` 时保持同步复位
      * `Bool`。
      *
      * @return
      *   `AsyncReset` 或 `Bool` 类型的高有效复位
      */
    def apply(clock: Clock, asyncReset: Reset, activeHigh: Boolean, n: Int = 4)(using cfg: Config): Reset =
        val synchronizer = Module(new ResetSynchronizer(activeHigh, n))
        synchronizer.clock := clock
        synchronizer.asyncReset := asyncReset.asAsyncReset
        cfg.platform match
            case Platform.FPGA => synchronizer.reset
            case Platform.ASIC => synchronizer.reset.asAsyncReset

object EmitResetSynchronizer extends Main:
    protected def emit = emitSystemVerilog(new ResetSynchronizer)
