# PhaseMeter 硬宏的 ETM（extracted timing model）提取约束
#
# 只给 asic/openroad/macro/07_etm.tcl 使用，不是宏的签核约束：
#   * 宏内部时序签核仍用 phase_meter_macro.sdc（接口按异步跨域 false path）；
#   * OpenROAD 的 write_timing_model 需要看到接口路径，才能提取输入 setup/hold
#     与 clock -> output 弧；因此本文件**不设接口 false path**，只创建时钟并给
#     输入/输出加 0 延迟，把路径种出来。
#
# set_input_delay / set_output_delay / set_load 不会写进 ETM，这里只影响路径搜索。
# 提取出的 setup/hold 弧对应宏内第一级同步触发器，顶层仍按异步 CDC 处理：用
# dpm_asic.sdc 的 set_max_delay（一个低速时钟周期）约束宏接口，不做逐沿同步检查。
#
# 不设 clock uncertainty / transition：ETM 只描述宏内部到引脚的物理延迟，
# 顶层按自己的 corner 加不确定性；max_delay 20ns 保留了足够裕量。

set_units -time ns -capacitance pF -resistance kOhm

set DSP_FREQ_MHZ 675
if {[info exists ::env(DPM_DSP_FREQ_MHZ)] && [string trim $::env(DPM_DSP_FREQ_MHZ)] ne ""} {
    set DSP_FREQ_MHZ [string trim $::env(DPM_DSP_FREQ_MHZ)]
}
if {![string is double -strict $DSP_FREQ_MHZ] || $DSP_FREQ_MHZ <= 0.0} {
    error "DPM_DSP_FREQ_MHZ 必须是正数（单位 MHz），收到 $DSP_FREQ_MHZ"
}
set DSP_PERIOD_PS [expr {round(1000000.0 / $DSP_FREQ_MHZ)}]

create_clock -name clock -period [expr {$DSP_PERIOD_PS / 1000.0}] [get_ports clock]

# 0 延迟只用于让 write_timing_model 找到“端口 -> 第一级触发器”和
# “时钟 -> 输出端口”的路径；真实时序要求由顶层的 max_delay 给出。
set_input_delay 0.0 -clock clock [get_ports {
    reset io_sig_sig1 io_sig_sig2 io_request io_response_ready io_forceStop
}]
set_output_delay 0.0 -clock clock [all_outputs]
