package DigitalPhaseMeter

import chisel3.*
import chisel3.experimental.Analog

class DigitalPhaseMeterPadFrame(using val cfg: Config) extends RawModule:
    require(cfg.platform == Platform.ASIC)
    val p = IO(new Bundle {
        val clock, resetn, dsp_clock, ext_sig1, ext_sig2, int_sig1, int_sig2, src_locked, uart_rx, uart_tx, interrupt =
            Analog(1.W)
    })

    val u_pad_vddio = Pdn.vddio()
    val u_pad_vddc = Pdn.vddc()
    val u_pad_vss = Pdn.vss()

    private val dpmTop = Module(DigitalPhaseMeterTop())
    private val ibMode = Gpio.InputBufferMode.ovt
    val u_pad_clock = Gpio.input(dpmTop.clock, p.clock, false, ibMode = ibMode)
    val u_pad_resetn = Gpio.input(dpmTop.resetn, p.resetn, false, ibMode = ibMode)
    val u_pad_dsp_clock = Gpio.input(dpmTop.dspClock, p.dsp_clock, false, ibMode = ibMode)
    val u_pad_ext_sig1 = Gpio.input(dpmTop.extSig.sig1, p.ext_sig1, false, ibMode = ibMode)
    val u_pad_ext_sig2 = Gpio.input(dpmTop.extSig.sig2, p.ext_sig2, false, ibMode = ibMode)
    val u_pad_int_sig1 = Gpio.input(dpmTop.intSig.sig1, p.int_sig1, false, ibMode = ibMode)
    val u_pad_int_sig2 = Gpio.input(dpmTop.intSig.sig2, p.int_sig2, false, ibMode = ibMode)
    val u_pad_src_locked = Gpio.input(dpmTop.srcLocked, p.src_locked, false, ibMode = ibMode)
    dpmTop.port.s_uart match
        case Some(s_uart) =>
            val u_pad_uart_rx = Gpio.input(s_uart.rx, p.uart_rx, false, ibMode = ibMode)
            val u_pad_uart_tx = Gpio.output(s_uart.tx, p.uart_tx, false)
            (u_pad_uart_rx, u_pad_uart_tx)
        case None => require(false)
    val u_pad_interrupt = Gpio.output(dpmTop.interrupt, p.interrupt, false)

object EmitDigitalPhaseMeterPadFrame extends Main(using Config.asic):
    protected def emit = emitSystemVerilog(DigitalPhaseMeterPadFrame())
