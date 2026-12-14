# PhaseMeter 硬宏的快速 PPA 评估（ABC 脚本搜索用，不是签核流程）。
#
# 由 `dpm-asic-abc-search` 调用：EVAL_NETLIST 指向候选综合网表。脚本复用
# asic/openroad/macro/config.tcl 的库/轨道/RC 设置，只做 floorplan、全局布局、
# repair_design 和详细布局，然后按 placement 寄生估计报面积与 ss setup WNS。
#
# 评估值只用于候选之间的相对排序；最终 PPA 仍以完整宏 PnR（01~06）为准。
# 不写 DEF/ODB，不插 tapcell/PDN，也不做 CTS/布线，因此单次约 4 秒。

source asic/openroad/macro/config.tcl
if {[info exists ::env(EVAL_NETLIST)] && [string trim $::env(EVAL_NETLIST)] ne ""} {
    set NETLIST [string trim $::env(EVAL_NETLIST)]
}
if {![file exists $NETLIST]} {
    error "评估网表不存在：$NETLIST"
}

read_macro_lefs
read_macro_liberty
read_verilog $NETLIST
link_design $DESIGN
define_macro_scenes

initialize_floorplan -utilization $MACRO_UTILIZATION -aspect_ratio 1.0 \
                     -core_space 0.0 -site $SITE
make_hs_tracks
set_macro_wire_rc
set_macro_routing_layers
place_pins -hor_layers met3 -ver_layers met2 -corner_avoidance 1.0

global_placement -density $MACRO_DENSITY -timing_driven
estimate_parasitics -placement
repair_design
detailed_placement
estimate_parasitics -placement

puts [format "EVAL_AREA %.4f" [expr {[rsz::design_area] * 1e12}]]
puts [format "EVAL_WNS %.4f" [sta::worst_slack -scene ss -max]]
