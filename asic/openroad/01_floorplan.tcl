# 阶段 1：floorplan + IO 摆放 + tapcell + PDN
#
# 关键点：
#   * 默认是纯 HD floorplan；硬宏模式下顶层仍是 HD，只额外读入 PhaseMeter
#     宏的 LEF 抽象，并把宏交给 OpenROAD RTLMP 自动摆放；
#   * place_io_pins 把 top 端口平均分到 IO_SIDES 指定的边（默认 left/right）；
#   * 输出 01_floorplan.def 供 check_pins.py 验证配置的边上都有 pin。

source [file join [file dirname [info script]] config.tcl]

log_stage "读入 sky130 HD 工艺库、ss/tt/ff 三个 corner 与综合网表"
read_lef $TECH_LEF
read_lef $CELL_LEF
if {$MACRO_MODE} {
    read_lef $MACRO_LEF
}
if {$PADFRAME} {
    foreach lef $IO_LEFS {
        read_lef $lef
    }
}
read_mcmm_liberty
read_verilog $NETLIST
link_design $DESIGN
define_mcmm_scenes

source [file join $ASIC_DIR openroad padframe.tcl]
# 宏模式的辅助 proc（宏实例查找、met5 条带相位、RTLMP 摆放）在 padframe +
# 硬宏叠加时也要用；先 source，具体 floorplan 分支再按模式执行。
if {$MACRO_MODE} {
    source [file join $ASIC_DIR openroad macro_top.tcl]
}
if {$PADFRAME} {
    log_stage "padframe floorplan（四边 pad 环 + 中间数字 core）"
    padframe_floorplan
    source [file join $ASIC_DIR openroad tracks.tcl]
} elseif {$MACRO_MODE} {
    log_stage "顶层 HD + PhaseMeter 硬宏 floorplan"
    macro_top_floorplan
    source [file join $ASIC_DIR openroad tracks.tcl]
} else {
    log_stage "纯 HD floorplan"
    initialize_floorplan -utilization $UTILIZATION \
                         -aspect_ratio 1.0 \
                         -core_space $CORE_SPACE \
                         -site $SITE
    source [file join $ASIC_DIR openroad tracks.tcl]
}
if {!$PADFRAME} {
    place_io_pins
}
if {$MACRO_MODE} {
    # IO pin 位置确定后，RTLMP 才能把宏和相关的标准单元/IO 放在一起。
    macro_top_place
}

log_stage "tapcell 与 PDN"
tapcell -distance $TAPCELL_DISTANCE -tapcell_master $TAPCELL_MASTER
source [file join $ASIC_DIR openroad pdn.tcl]
pdngen -failed_via_report [file join $OR_BUILD pdn_failed_vias.rpt]
if {$PADFRAME} {
    log_stage "padframe 四边电源 bus -> core PDN ring"
    padframe_power_ring
}
remove_empty_special_nets
report_stage "floorplan"
if {$MACRO_MODE} {
    macro_top_check_placement
}

write_def $FLOORPLAN_DEF
write_db $FLOORPLAN_DB
puts "阶段 1 完成：$FLOORPLAN_DB"
