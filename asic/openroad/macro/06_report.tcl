# 阶段 6（PhaseMeter 硬宏）：从最终数据库重新读入并做最终 PPA 报告
#
# 宏的路由拆成 04_grt.tcl（全局布线）/ 05_drt.tcl（详细布线）/ 06_report.tcl
# （最终报告）三个独立进程。本脚本从 05 写出的 final DB 重新读回，此时
# global route guide 完整，estimate_parasitics -global_routing 会走
# grt::have_routes → loadGuidesFromDB() 的全量重建路径，重算所有 pin 的 grid
# 位置，因此不再报 EST-0026。报告的 MCMM/功耗是宏的最终 PPA。
#
# 仍然不是 RCX/SPEF 签核：绝对数值依赖 global route 寄生估计；功耗无 VCD/SAIF，
# 使用默认活动率，只适合同口径相对比较。

source [file join [file dirname [info script]] config.tcl]

log_stage "读入布线后数据库（fresh process）"
read_macro_liberty
read_db $FINAL_DB
read_sdc -mode macro $SDC
define_scene ss -liberty $HS_SS_LIB -mode macro
define_scene tt -liberty $HS_TT_LIB -mode macro
define_scene ff -liberty $HS_FF_LIB -mode macro
set MACRO_STAGE_SCENES {ss tt ff}
set_scene ss
set_propagated_clock [all_clocks]
set_macro_wire_rc
set_macro_routing_layers

log_stage "最终寄生估计与时序"
estimate_parasitics -global_routing
report_macro_stage "宏最终（fresh DB）"
report_check_types -max_slew -max_capacitance -max_fanout -violators -digits 3
report_clock_skew -digits 3
puts "\nss 场景 setup 完整路径："
report_checks -path_delay max -scenes ss -format full_clock_expanded \
              -fields {input_pin slew capacitance} -digits 3
puts "\nff 场景 hold 完整路径："
report_checks -path_delay min -scenes ff -format full_clock_expanded \
              -fields {input_pin slew capacitance} -digits 3

log_stage "MCMM 各场景功耗"
foreach scene $::MACRO_STAGE_SCENES {
    puts "\n--- scene $scene ---"
    report_power -scene $scene
}
set_scene ss
report_floating_nets

if {[file exists $DETAIL_ROUTE_DRC]} {
    set stream [open $DETAIL_ROUTE_DRC r]
    set text [read $stream]
    close $stream
    if {[string trim $text] eq ""} {
        puts "宏详细布线 DRC：0 条（报告为空）"
    } else {
        puts "宏详细布线 DRC：报告 $DETAIL_ROUTE_DRC 非空，请检查"
    }
}
puts "阶段 6 完成（最终报告）：$FINAL_DB"
