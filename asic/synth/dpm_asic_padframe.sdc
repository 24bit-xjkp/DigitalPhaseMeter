# DigitalPhaseMeterPadFrame（padframe 顶层）的时序约束
#
# pad 单元用 dpm-prepare-pdk 从 PDK LEF 生成到
# build/asic/sky130_fd_io_pads.lib 的最小 Liberty 模型（PAD->IN 与 OUT->PAD
# 两条组合弧），因此时钟和 UART 的边界直接放在顶层 p_* 端口上：
#   * clock/dspClock 在 p_clock / p_dsp_clock 上创建；dspClock 周期由
#     DPM_DSP_FREQ_MHZ 决定（--phasedet-macro 默认 675MHz，纯 padframe 450MHz）；
#   * UART RX 在 p_uart_rx 设 input delay，TX/中断在 p_uart_tx / p_interrupt
#     设 output delay。
# padframe 与 core 已由 Yosys 一起综合，padframe 内没有手工 clkbuf/buf；时钟树、
# 输入驱动和输出负载修复由 OpenROAD 的 CTS/repair 统一完成。pad 内部的真实延迟
# 以这个简化 Liberty 为准，不是 PDK 时序签核口径（见 asic/README.md 的
# 「Padframe 模式」）。

set_units -time ns -capacitance pF -resistance kOhm

set DSP_FREQ_MHZ 450
if {[info exists ::env(DPM_DSP_FREQ_MHZ)] && [string trim $::env(DPM_DSP_FREQ_MHZ)] ne ""} {
    set DSP_FREQ_MHZ [string trim $::env(DPM_DSP_FREQ_MHZ)]
}
if {![string is double -strict $DSP_FREQ_MHZ] || $DSP_FREQ_MHZ <= 0.0} {
    error "DPM_DSP_FREQ_MHZ 必须是正数（单位 MHz），收到 $DSP_FREQ_MHZ"
}
set DSP_PERIOD_PS [expr {round(1000000.0 / $DSP_FREQ_MHZ)}]

# pad 的时钟/IO 边界放在顶层 p_* 端口（pad 的 PAD 键合焊盘）上：
# build/asic/sky130_fd_io_pads.lib 给 IO pad 建了 PAD->IN 与 OUT->PAD 两条
# 组合弧，时钟可以穿过 pad 进入 core 的时钟网络，UART 的 input/output delay 也
# 落在 pad 上。pad 内部的真实延迟以这个简化 Liberty 为准，不是 PDK 时序签核。
create_clock -name clock -period 20.0 [get_ports p_clock]
create_clock -name dspClock -period [expr {$DSP_PERIOD_PS / 1000.0}] [get_ports p_dsp_clock]

set CLOCK_UNCERTAINTY 0.3
if {[info exists ::env(DPM_CLOCK_UNCERTAINTY)] && [string trim $::env(DPM_CLOCK_UNCERTAINTY)] ne ""} {
    set CLOCK_UNCERTAINTY [string trim $::env(DPM_CLOCK_UNCERTAINTY)]
}
if {![string is double -strict $CLOCK_UNCERTAINTY] || $CLOCK_UNCERTAINTY < 0.0} {
    error "DPM_CLOCK_UNCERTAINTY 必须是非负数（单位 ns），收到 $CLOCK_UNCERTAINTY"
}
set_clock_uncertainty -setup $CLOCK_UNCERTAINTY [get_clocks {clock dspClock}]
set_clock_uncertainty -hold 0.1 [get_clocks {clock dspClock}]
set_clock_transition 0.1 [get_clocks {clock dspClock}]

set_input_delay 2.0 -clock clock [get_ports p_uart_rx]
set_output_delay 2.0 -clock clock [get_ports {p_uart_tx p_interrupt}]
set_load 0.05 [get_ports {p_uart_tx p_interrupt}]

set_clock_groups -asynchronous -group [get_clocks clock] -group [get_clocks dspClock]
# extSig/intSig/srcLocked/resetn 在 core 内部先过同步链，且没有建时钟，
# 不作为普通输入路径检查。
