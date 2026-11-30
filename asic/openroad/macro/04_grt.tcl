# 阶段 4（PhaseMeter 硬宏）：全局布线 + GRT 寄生修复 + 预布线天线修复
#
# 宏的路由拆成三个独立进程：
#   04_grt.tcl    全局布线 + GRT 寄生下修复 + 预布线天线修复，写出带 guide 的
#                 macro_04_grt.odb；
#   05_drt.tcl    从 04 的 DB 重新读入，详细布线 + 布线后天线修复 + filler，
#                 写出 final DEF/ODB/LEF/Liberty/网表；
#   06_report.tcl 从 final DB 重新读入，做最终 MCMM/功耗/DRC 报告。
#
# 这样 05/06 都从 DB 的完整 guide 全量重建 GRT 状态，不会复用 04 进程里已经
# 过期的内存 route tree / pin 缓存，因此不会再出现同进程最终 estimate 的
# EST-0026（原因见 asic/README.md 的「EST-0026 与最终报告」）。
#
# 本脚本只负责把设计做到“guide 完整、可交给详细布线”的状态，不做详细布线，
# 也不做最终报告。

source [file join [file dirname [info script]] config.tcl]

log_stage "读入 CTS 数据库（ss/tt/ff 三个 corner）"
read_macro_liberty
read_db $CTS_DB
read_sdc -mode macro $SDC
define_scene ss -liberty $HS_SS_LIB -mode macro
define_scene tt -liberty $HS_TT_LIB -mode macro
define_scene ff -liberty $HS_FF_LIB -mode macro
set_scene ss
set_propagated_clock [all_clocks]
set_macro_wire_rc
set_macro_routing_layers

log_stage "全局布线前修复"
estimate_parasitics -placement
repair_timing -setup -hold {*}[macro_repair_timing_options]
detailed_placement

log_stage "全局布线（critical_nets $MACRO_GRT_CRITICAL_NETS%）"
if {$MACRO_GRT_CRITICAL_NETS > 0} {
    estimate_parasitics -placement
}
global_route {*}[macro_global_route_options]

log_stage "GRT 寄生下修复"
estimate_parasitics -global_routing
repair_timing -setup -hold {*}[macro_repair_timing_options]
# repair_timing 会 resize / 插入单元，pin 位置变化后旧 guide 不再覆盖这些 pin；
# 必须像整片 04_grt.tcl 一样做增量全局布线，否则本进程内后续 estimate
# 会对每个未被 guide 覆盖的 pin 报 EST-0026。
global_route -start_incremental
detailed_placement
check_placement -placeable
global_route -end_incremental
estimate_parasitics -global_routing

log_stage "预布线天线修复"
repair_antennas $DIODE_CELL
puts "预布线天线违规数：[check_antennas]"
# repair_antennas 插入的二极管由内部 IncrementalGRoute 重布；写 guide 后再做
# detailed_placement，保持与拆分前 03_route 相同的顺序。
write_guides $GLOBAL_ROUTE_GUIDE
detailed_placement

log_stage "写出全局布线数据库"
write_db $GRT_DB
puts "阶段 4 完成（全局布线）：$GRT_DB / $GLOBAL_ROUTE_GUIDE"
