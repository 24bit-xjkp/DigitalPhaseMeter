# 阶段 7（PhaseMeter 硬宏）：从最终 ODB 提取 ETM Liberty
#
# 宏接口是异步跨域，但顶层仍然需要“一个慢时钟周期内到达”的物理延迟上限。
# 为了让整片 STA 能看到“慢域寄存器 -> 宏输入引脚 -> 宏内第一级触发器”和
# “宏内寄存器 -> 宏输出引脚 -> 慢域寄存器”的延迟，本阶段用 OpenROAD 的
# write_timing_model 从最终布线数据库提取 ETM：
#   * 输入引脚：setup/hold 弧（相对宏 clock）；
#   * 输出引脚：clock -> output 弧；
#   * 每个 corner 一份，顶层按 scene 选对应文件。
#
# 提取用 phase_meter_macro_etm.sdc（不 false-path 接口），而不是宏内部签核用的
# phase_meter_macro.sdc（接口全部异步）。最终网表/LEF 由 05_drt.tcl 写出。
#
# 与 06_report.tcl 一样从 final DB 新起进程并重新估计寄生：本脚本只负责模型，
# 不改变宏的最终 PPA 报告口径。

source [file join [file dirname [info script]] config.tcl]

log_stage "读入布线后数据库（fresh process）"
read_macro_liberty
read_db $FINAL_DB
read_sdc -mode etm $ETM_SDC
define_scene ss -liberty $HS_SS_LIB -mode etm
define_scene tt -liberty $HS_TT_LIB -mode etm
define_scene ff -liberty $HS_FF_LIB -mode etm
set_propagated_clock [all_clocks]
set_macro_wire_rc
set_macro_routing_layers

log_stage "最终寄生估计"
estimate_parasitics -global_routing

log_stage "提取 ETM Liberty（ss/tt/ff）"
foreach corner {ss tt ff} {
    set lib_var "MACRO_LIB_[string toupper $corner]"
    set lib [set ::$lib_var]
    write_timing_model -scene $corner \
        -library_name phase_meter_macro_$corner \
        -cell_name PhaseMeter $lib
    if {![file exists $lib] || [file size $lib] == 0} {
        error "ETM 提取失败：$lib 不存在或为空"
    }
    set fp [open $lib r]
    set text [read $fp]
    close $fp
    # 输入 setup/hold 与输出 clock->output 弧都必须存在，否则顶层 max_delay
    # 会重新变成“覆盖不到宏引脚”，不能静默通过。
    if {![string match "*setup_rising*" $text] || ![string match "*hold_rising*" $text]} {
        error "ETM 缺少输入 setup/hold 弧：$lib"
    }
    if {![string match "*timing_type : rising_edge*" $text]} {
        error "ETM 缺少 clock -> output 弧：$lib"
    }
    puts "ETM Liberty：$lib（[expr {[file size $lib] / 1024}] KiB）"
}
puts "阶段 7 完成（宏 ETM）：$MACRO_LIB_SS / $MACRO_LIB_TT / $MACRO_LIB_FF"
