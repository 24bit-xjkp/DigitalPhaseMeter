# PhaseMeter 硬宏（sky130 HS）的时序约束
#
# 宏把 PhaseMeter 作为独立 block 实现：唯一的时钟是端口 clock（RTL 里的隐式
# 时钟，展平/综合后就是 clock），频点与整片 dspClock 相同（DPM_DSP_FREQ_MHZ，
# 默认 450MHz）。
#
# 接口约定：
#   * 宏的所有输入（reset、sig1/sig2、request、response_ready、forceStop）
#     在 RTL 里先进入同步链/边沿检测的第一级触发器，源域分别是外部引脚或
#     50MHz 域，跨域关系不固定。与整片 SDC 对 extSig/resetn 的处理一致，这里
#     把输入端口声明为异步，不做 setup/hold 检查；宏内部的同步链之后才是
#     450MHz 的真实时序路径。
#   * 输出（valid 与 32+32 位计数结果）在整片里由 50MHz 域的响应寄存器在
#     握手之后采样，属于异步跨域接收；与输入一样不做同频路径检查。若给输出
#     设 output_delay，CTS 之后宏内时钟树插入延迟（约 0.65ns）会计入路径，
#     与“异步接收”的实际语义不符；因此宏内只把 450MHz 的寄存器到寄存器路径
#     作为签核口径。
#
# 本文件只用于宏内部签核。ETM 提取用 phase_meter_macro_etm.sdc：它不
# false-path 接口，让 write_timing_model 能提取输入 setup/hold 与
# clock -> output 弧，供整片顶层用 max_delay 约束宏接口。

set_units -time ns -capacitance pF -resistance kOhm

set DSP_FREQ_MHZ 450
if {[info exists ::env(DPM_DSP_FREQ_MHZ)] && [string trim $::env(DPM_DSP_FREQ_MHZ)] ne ""} {
    set DSP_FREQ_MHZ [string trim $::env(DPM_DSP_FREQ_MHZ)]
}
if {![string is double -strict $DSP_FREQ_MHZ] || $DSP_FREQ_MHZ <= 0.0} {
    error "DPM_DSP_FREQ_MHZ 必须是正数（单位 MHz），收到 $DSP_FREQ_MHZ"
}
set DSP_PERIOD_PS [expr {round(1000000.0 / $DSP_FREQ_MHZ)}]

create_clock -name clock -period [expr {$DSP_PERIOD_PS / 1000.0}] [get_ports clock]
# setup uncertainty 可由 DPM_CLOCK_UNCERTAINTY 覆盖；单独跑 Tcl 时默认 0.3ns，
# `dpm-asic-flow --phasedet-macro` 混合流程默认 0.25ns；hold 固定 0.1ns。
set CLOCK_UNCERTAINTY 0.3
if {[info exists ::env(DPM_CLOCK_UNCERTAINTY)] && [string trim $::env(DPM_CLOCK_UNCERTAINTY)] ne ""} {
    set CLOCK_UNCERTAINTY [string trim $::env(DPM_CLOCK_UNCERTAINTY)]
}
if {![string is double -strict $CLOCK_UNCERTAINTY] || $CLOCK_UNCERTAINTY < 0.0} {
    error "DPM_CLOCK_UNCERTAINTY 必须是非负数（单位 ns），收到 $CLOCK_UNCERTAINTY"
}
set_clock_uncertainty -setup $CLOCK_UNCERTAINTY [get_clocks clock]
set_clock_uncertainty -hold 0.1 [get_clocks clock]
set_clock_transition 0.1 [get_clocks clock]

# 异步输入：端口到第一级同步触发器/边沿检测器不按同频路径检查。
set_false_path -from [get_ports {
    reset io_sig_sig1 io_sig_sig2 io_request io_response_ready io_forceStop
}]

# 输出是异步跨域接收（50MHz 域在握手之后采样）：不按 450MHz 同频路径检查。
set_false_path -to [all_outputs]
set_load 0.05 [all_outputs]
