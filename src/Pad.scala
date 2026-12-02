package DigitalPhaseMeter

import chisel3.*
import chisel3.experimental.Analog

class Sky130GpioOvtV2(using cfg: Config) extends ExtModule:
    require(cfg.platform == Platform.ASIC)
    override def desiredName: String = "sky130_fd_io__top_gpio_ovtv2"

    val input = FlatIO(Input(new Bundle {
        val OUT, OE_N, HLD_H_N, ENABLE_H, ENABLE_INP_H, ENABLE_VDDA_H, ENABLE_VDDIO, ENABLE_VSWITCH_H, INP_DIS,
            VTRIP_SEL, HYS_TRIM, SLOW, HLD_OVR, ANALOG_EN, ANALOG_SEL, ANALOG_POL, VINREF = Bool()
        val SLEW_CTL, IB_MODE_SEL = UInt(2.W)
        val DM = UInt(3.W)
    }))
    val inout = FlatIO(new Bundle { val PAD = Analog((1.W)) })
    val output = FlatIO(Output(new Bundle { val IN, IN_H, TIE_HI_ESD, TIE_LO_ESD = Bool() }))

object Gpio:
    enum DriveMode { case noBuffer, inputBuffer, wpuSpd, spuWpd, openDrainSpd, openDrainSpu, spuSpd, wpuWpd }
    enum InputBufferMode { case std, vcchib, ovt, ext }
    enum Direction { case Input, Output }

    def apply(
        direction: Gpio.Direction,
        slow: Boolean,
        driveMode: Gpio.DriveMode,
        ibMode: Gpio.InputBufferMode = Gpio.InputBufferMode.std,
        slewCtl: Int = 0
    )(using
        cfg: Config
    ): (Sky130GpioOvtV2, Bool, Analog) =
        require(cfg.platform == Platform.ASIC)
        require(slewCtl >= 0 && slewCtl <= 3)
        val sig = Wire(Bool())

        val gpio = Module(Sky130GpioOvtV2())
        val tieHi = gpio.output.TIE_HI_ESD
        val tieLo = gpio.output.TIE_LO_ESD

        direction match
            case Gpio.Direction.Input =>
                gpio.input.OUT := false.B
                gpio.input.OE_N := true.B
                gpio.input.INP_DIS := false.B
                sig := gpio.output.IN
            case Gpio.Direction.Output =>
                gpio.input.OUT := sig
                gpio.input.OE_N := false.B
                gpio.input.INP_DIS := true.B
                gpio.output.IN :<>= DontCare

        gpio.input.HLD_H_N := tieHi
        gpio.input.ENABLE_H := tieHi
        gpio.input.ENABLE_INP_H := tieLo
        gpio.input.ENABLE_VDDA_H := false.B
        gpio.input.ENABLE_VDDIO := true.B
        gpio.input.ENABLE_VSWITCH_H := false.B
        gpio.input.VTRIP_SEL := false.B
        gpio.input.HYS_TRIM := false.B
        gpio.input.SLOW := slow.B
        gpio.input.HLD_OVR := false.B
        gpio.input.ANALOG_EN := false.B
        gpio.input.ANALOG_SEL := false.B
        gpio.input.ANALOG_POL := false.B
        gpio.input.VINREF := false.B
        gpio.input.SLEW_CTL := slewCtl.U
        gpio.input.IB_MODE_SEL := ibMode.ordinal.U
        gpio.input.DM := driveMode.ordinal.U

        gpio.output.IN_H :<>= DontCare
        (gpio, sig, gpio.inout.PAD)

    def input(
        sig: Bool | AsyncReset | Clock,
        pad: Analog,
        slow: Boolean,
        withBuffer: Boolean = true,
        ibMode: InputBufferMode = InputBufferMode.std,
        slewCtl: Int = 0
    )(using cfg: Config): Sky130GpioOvtV2 =
        val driveMode = if withBuffer then DriveMode.inputBuffer else DriveMode.noBuffer
        val (gpio, gpioSig, gpioPad) = Gpio(Direction.Input, slow, driveMode, ibMode, slewCtl)
        sig match
            case _: Bool       => sig := gpioSig
            case _: AsyncReset => sig := gpioSig.asAsyncReset
            case _: Clock      => sig := gpioSig.asClock
        gpioPad :<>= pad
        gpio

    def output(
        sig: Bool,
        pad: Analog,
        slow: Boolean,
        driveMode: DriveMode = DriveMode.spuSpd,
        ibMode: InputBufferMode = InputBufferMode.std,
        slewCtl: Int = 0
    )(using cfg: Config): Sky130GpioOvtV2 =
        val (gpio, gpioSig, gpioPad) = Gpio(Direction.Output, slow, driveMode, ibMode, slewCtl)
        gpioSig := sig
        gpioPad :<>= pad
        gpio

class Sky130PowerHvcV2(using cfg: Config) extends ExtModule:
    require(cfg.platform == Platform.ASIC)
    override def desiredName: String = "sky130_fd_io__top_power_hvc_wpadv2"

class Sky130PowerLvc(using cfg: Config) extends ExtModule:
    require(cfg.platform == Platform.ASIC)
    override def desiredName: String = "sky130_fd_io__top_power_lvc_wpad"

class Sky130GroundHvc(using cfg: Config) extends ExtModule:
    require(cfg.platform == Platform.ASIC)
    override def desiredName: String = "sky130_fd_io__top_ground_hvc_wpad"

object Pdn:
    def vddio()(using cfg: Config): Sky130PowerHvcV2 = Module(Sky130PowerHvcV2())

    def vddc()(using cfg: Config): Sky130PowerLvc = Module(Sky130PowerLvc())

    def vss()(using cfg: Config): Sky130GroundHvc = Module(Sky130GroundHvc())
