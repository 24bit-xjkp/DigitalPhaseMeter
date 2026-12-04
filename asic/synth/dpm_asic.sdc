# DigitalPhaseMeterTop ASIC（sky130 HD）时序约束
#
# 时钟说明：RTL 不规定频率。FPGA 版本里 dspClock 由 PL 内 MMCM 从 50MHz 倍频到
# 450MHz；ASIC 默认与 FPGA 同频（450MHz / 2.222ns），两个时钟分别为：
#   * clock    : 50MHz（20ns），对应 PS 的 FCLK_CLK0，固定不变；
#   * dspClock : 测量通路的 ASIC 频率，由环境变量 DPM_DSP_FREQ_MHZ 决定
#                （默认 450MHz）。`dpm-asic-flow` 用同一个变量、同一套取整规则
#                算出 Yosys ABC 的 -D（整数 ps），所以综合与 OpenROAD 始终一致。
# 要评估其他频率只 export 这个变量即可，不需要改本文件。

set_units -time ns -capacitance pF -resistance kOhm

set DSP_FREQ_MHZ 450
if {[info exists ::env(DPM_DSP_FREQ_MHZ)] && [string trim $::env(DPM_DSP_FREQ_MHZ)] ne ""} {
    set DSP_FREQ_MHZ [string trim $::env(DPM_DSP_FREQ_MHZ)]
}
if {![string is double -strict $DSP_FREQ_MHZ] || $DSP_FREQ_MHZ <= 0.0} {
    error "DPM_DSP_FREQ_MHZ 必须是正数（单位 MHz），收到 $DSP_FREQ_MHZ"
}
# 周期按整数 ps 取整，与 `dpm-asic-flow` 生成给 ABC 的 -D 数值一致
set DSP_PERIOD_PS [expr {round(1000000.0 / $DSP_FREQ_MHZ)}]

# 低速时钟固定 50MHz（20ns）。这个周期同时是跨时钟域组合路径的延迟上限：
# 跨域数据在源域寄存器里至少保持一个慢周期，目的域只要在一个慢周期内收到即可。
set SLOW_PERIOD 20.0
create_clock -name clock -period $SLOW_PERIOD [get_ports clock]
create_clock -name dspClock -period [expr {$DSP_PERIOD_PS / 1000.0}] [get_ports dspClock]

# setup uncertainty 可由 DPM_CLOCK_UNCERTAINTY 覆盖；单独跑 Tcl 时默认 0.3ns，
# `dpm-asic-flow --phasedet-macro` 混合流程默认 0.25ns；hold 固定 0.1ns。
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

# UART 从口按主时钟约束，留 2ns 外部延迟（约一个周期的 10%）
set_input_delay 2.0 -clock clock [get_ports s_uart_rx]
set_output_delay 2.0 -clock clock [get_ports {s_uart_tx interrupt}]
set_load 0.05 [all_outputs]

# 两个时钟分别来自 PS 和 PL 内 MMCM，相位关系固定不了，控制器内部用
# CdcToggleHandShake 做跨域。不能把整组时钟直接 false path：PhaseMeter 的
# request / responseReady / forceStop 虽是单 bit 翻转握手，response 的
# edgeCnt / phaseCnt 却是 32+32 位多比特数据通路——慢域在 responseValid 同步到
# 之后才采样，数据必须在被采样前稳定。因此两个方向的跨域组合路径都用有界的
# set_max_delay 限制在一个低速时钟周期内，保留对单元/布线延迟的检查。
#
# -asynchronous -allow_paths：仍声明为异步时钟组（不推导同步沿关系），但让
# 跨域路径继续参与时序分析；否则异步时钟组会把下面的 set_max_delay 覆盖成
# false path。
set_clock_groups -asynchronous -allow_paths -group [get_clocks clock] -group [get_clocks dspClock]

# 慢 -> 快：PhaseMeter 的 request / responseReady / forceStop（以及准静态的输入
# 选择控制）在 dspClock 域的第一级同步触发器处被采样。
# -ignore_clock_latency 只量数据路径（单元 + 布线），不把两棵时钟树的插入延迟
# 算进 20ns 预算。
set_max_delay $SLOW_PERIOD -ignore_clock_latency \
    -from [get_clocks clock] -to [get_clocks dspClock]

# 快 -> 慢：PhaseMeter 的 responseValid 与多比特 edgeCnt / phaseCnt 结果在慢域
# 响应寄存器锁存。
set_max_delay $SLOW_PERIOD -ignore_clock_latency \
    -from [get_clocks dspClock] -to [get_clocks clock]

# 异步 CDC 没有有意义的 hold 关系。set_max_delay 只替代 setup 要求，hold 单独
# 关掉（对应 Vivado 的 set_max_delay -datapath_only）。
set_false_path -hold -from [get_clocks clock] -to [get_clocks dspClock]
set_false_path -hold -from [get_clocks dspClock] -to [get_clocks clock]

# 外部被测信号 / MMCM 源 / locked / 异步复位本来就没有相对采样时钟的固定关系，
# 在测量核内部先过同步链，因此不作为普通输入路径检查。
set_false_path -from [get_ports {
    extSig_sig1 extSig_sig2 intSig_sig1 intSig_sig2 srcLocked
}]
set_false_path -from [get_ports resetn]
