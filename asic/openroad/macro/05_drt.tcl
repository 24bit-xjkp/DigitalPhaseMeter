# 阶段 5（PhaseMeter 硬宏）：详细布线 + 布线后天线修复 + filler + 导出
#
# 从 04_grt.tcl 写出的 macro_04_grt.odb 新起一个进程：全局布线 guide 已完整，
# 这里只做详细布线，不再重新全局布线。详细布线后的天线修复循环与整片
# 05_drt.tcl 同口径；filler 之后写出 final DEF/ODB、LEF 抽象和门级网表；接口 ETM
# 由 07_etm.tcl 从 final DB 提取。最终 MCMM/功耗报告在 06_report.tcl 里从 final DB 重新读回。
#
# 注意：这个脚本不调用 estimate_parasitics。把寄生估计留到 06 的新进程，避免
# 在本进程里复用详细布线/天线修复后的 GRT 状态（EST-0026 的根因）。不要把
# 06 的报告段合并回本脚本：实测会重新报 309 条 EST-0026，hold 也会变差。

source [file join [file dirname [info script]] config.tcl]

log_stage "读入全局布线数据库（fresh process）"
read_macro_liberty
read_db $GRT_DB
read_sdc -mode macro $SDC
define_scene ss -liberty $HS_SS_LIB -mode macro
define_scene tt -liberty $HS_TT_LIB -mode macro
define_scene ff -liberty $HS_FF_LIB -mode macro
set_scene ss
set_propagated_clock [all_clocks]
set_macro_wire_rc
set_macro_routing_layers

log_stage "详细布线"
detailed_route -output_drc $DETAIL_ROUTE_DRC -verbose 0

log_stage "详细布线后天线修复"
set antenna_iters 0
while {[check_antennas] && $antenna_iters < 5} {
    incr antenna_iters
    puts "天线修复第 $antenna_iters 轮"
    repair_antennas $DIODE_CELL
    detailed_route -output_drc $DETAIL_ROUTE_DRC -verbose 0
}
set antenna_errors [check_antennas]
puts "最终天线违规数：$antenna_errors"

if {![design_is_routed]} {
    error "宏布线未完成：仍有未布通的网络"
}

log_stage "填充单元"
filler_placement $FILLER_CELLS
check_placement -placeable

log_stage "写出宏的最终数据库与视图"
write_def $FINAL_DEF
write_db $FINAL_DB
write_abstract_lef -bloat_factor 0 $MACRO_LEF
write_verilog -remove_cells $FILLER_CELLS $FINAL_NETLIST
puts "详细布线 DRC 报告：$DETAIL_ROUTE_DRC"
puts "阶段 5 完成（详细布线）：$FINAL_DEF / $FINAL_DB / $MACRO_LEF / $FINAL_NETLIST"
