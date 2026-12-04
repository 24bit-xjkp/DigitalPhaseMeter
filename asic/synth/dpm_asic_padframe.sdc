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
# 低速时钟固定 50MHz（20ns），同时作为跨时钟域组合路径的延迟上限。
set SLOW_PERIOD 20.0
create_clock -name clock -period $SLOW_PERIOD [get_ports p_clock]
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

# 两个时钟相位关系固定不了，控制器用 CdcToggleHandShake 做跨域。PhaseMeter 的
# request / responseReady / forceStop 是单 bit 翻转握手，response 的
# edgeCnt / phaseCnt 则是 32+32 位多比特数据通路；慢域在 responseValid 同步到
# 之后才采样，数据必须在被采样前稳定。因此用 set_max_delay 把两个方向的跨域
# 组合路径都限制在一个低速时钟周期内，而不是整组 false path。
# -asynchronous -allow_paths 保留异步时钟组的声明，同时让跨域路径继续参与时序
# 分析（否则 max_delay 会被异步时钟组覆盖成 false path）。
set_clock_groups -asynchronous -allow_paths -group [get_clocks clock] -group [get_clocks dspClock]

# 慢 -> 快：PhaseMeter 的 request / responseReady / forceStop（以及准静态的输入
# 选择控制）在 dspClock 域的第一级同步触发器处被采样。
set_max_delay $SLOW_PERIOD -ignore_clock_latency \
    -from [get_clocks clock] -to [get_clocks dspClock]

# 快 -> 慢：PhaseMeter 的 responseValid 与多比特 edgeCnt / phaseCnt 结果在慢域
# 响应寄存器锁存。
set_max_delay $SLOW_PERIOD -ignore_clock_latency \
    -from [get_clocks dspClock] -to [get_clocks clock]

# 异步 CDC 的 hold 没有意义；set_max_delay 只替代 setup 要求，hold 单独关掉
# （对应 Vivado 的 set_max_delay -datapath_only）。
set_false_path -hold -from [get_clocks clock] -to [get_clocks dspClock]
set_false_path -hold -from [get_clocks dspClock] -to [get_clocks clock]
# extSig/intSig/srcLocked/resetn 在 core 内部先过同步链，且没有建时钟，
# 不作为普通输入路径检查。
