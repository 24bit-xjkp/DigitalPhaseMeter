# 阶段 3（PhaseMeter 硬宏）：时钟树综合与 CTS 后修复
#
# 从 02_place 写出的 pre-CTS DB 开始，只读 ss 的 HS liberty：MCMM 把三个同名
# corner 都读进默认 network 时，TritonCTS 的 dummy-load 候选会选到未链接 LEF
# master 的 tt/ff 单元（CTS-0118）。ss 是宏的主场景。
#
# CTS 之后重新建立 propagated clock，做 setup/hold 与电气规则修复，写出
# $CTS_DB 给 04_grt。最终 MCMM/功耗报告由 06_report 从 final DB 重新读回。

source [file join [file dirname [info script]] config.tcl]

log_stage "读入布局数据库（ss corner）"
read_liberty $HS_SS_LIB
read_db $PLACE_DB
read_sdc -mode macro $SDC
define_scene ss -liberty $HS_SS_LIB -mode macro
set_scene ss
set_macro_wire_rc
set_macro_routing_layers

log_stage "时钟树综合（useful_skew $MACRO_USEFUL_SKEW，driver $MACRO_CTS_ROOT_BUF）"
repair_clock_inverters
set cts_args [list -root_buf $MACRO_CTS_ROOT_BUF -buf_list $MACRO_CTS_BUF_LIST -sink_clustering_enable]
if {$MACRO_CTS_CLUSTER_DIAMETER > 0} {
    lappend cts_args -sink_clustering_max_diameter $MACRO_CTS_CLUSTER_DIAMETER
}
if {$MACRO_USEFUL_SKEW} {
    lappend cts_args -useful_skew
}
clock_tree_synthesis {*}$cts_args
repair_clock_nets
detailed_placement

log_stage "CTS 后时序 / 电气规则修复"
set_propagated_clock [all_clocks]
estimate_parasitics -placement
repair_design -slew_margin 0.4 -cap_margin 0.3
repair_timing -setup -hold {*}[macro_repair_timing_options]
detailed_placement
check_placement -placeable

write_db $CTS_DB
puts "阶段 3 完成（CTS）：$CTS_DB"
