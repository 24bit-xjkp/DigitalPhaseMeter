# 阶段 5：详细布线、天线修复循环、填充单元、最终数据库与门级网表
#
# 从 04_grt.tcl 产出的数据库开始。该数据库已经完成全局布线（guide 完整）、
# GRT 寄生下的 repair_design/repair_timing 和预布线天线修复，本阶段对应 ORFS 的
# detail_route.tcl：不再重新全局布线，直接在已有 guide 上做详细布线。
#
# 450MHz 的 segmented clear removal 路径在 04 的 antenna 修复后还可能有 tt/ff
# hold（-2/-9ps）。同一进程里 repair_antennas 之后直接 repair_timing 会报
# EST-0104 "inconsistent parasitics state"，所以本阶段在详细布线之前先做一次
# antenna 后的 hold 二次修复：从 04 的 DB 重新 estimate，repair_timing -hold，
# 再用增量全局布线把改动 net 的 guide 补回。DPM_REPAIR_HOLD_MARGIN=0 时跳过。
#
# sky130 原始 LEF 没有把天线二极管标成 ANTENNACELL，所以 repair_antennas 必须
# 显式给出二极管单元名；详细布线后仍可能新增天线违规，因此按参考流程再做一次
# "check -> repair -> reroute" 循环。预布线天线修复在 04 阶段完成（从数据库
# 重载后 GRT 运行时状态不完整，在这里修会报 GRT-0232）。
#
# 本阶段只写最终物理数据库/网表，不做最终时序/功耗报告；06_report 从
# final.odb 新进程读回后统一报告，避免复用本进程的 GRT 状态（EST-0026）。
#
# detailed_route 不传 -no_pin_access：04 阶段插入的天线二极管等新单元需要 DRT
# 自己补 pin access，这与 ORFS detail_route.tcl 一致。

source [file join [file dirname [info script]] config.tcl]

log_stage "读入已全局布线的数据库（antenna 修复后）"
read_mcmm_liberty
read_db $GRT_DB
define_mcmm_scenes
set_propagated_clock [all_clocks]
set_sky130_wire_rc
set_sky130_routing_layers

if {$REPAIR_HOLD_MARGIN <= 0.0} {
    puts "==> DPM_REPAIR_HOLD_MARGIN=0，跳过 antenna 后的 hold 二次修复"
} elseif {$PADFRAME} {
    # padframe 的 hold 已在 04_grt 的全局布线前修复；这里不再做增量 GRT
    # （四边 pad 环的控制脚 tie net 会在 pad 附近产生残余拥塞，触发 GRT-0232）。
    puts "==> padframe：hold 已在全局布线前修复，跳过 05 的二次修复"
} else {
    log_stage "antenna 后 hold 二次修复（margin $REPAIR_HOLD_MARGIN ns）"
    estimate_parasitics -global_routing
    repair_timing -hold -hold_margin $REPAIR_HOLD_MARGIN
    global_route -start_incremental
    detailed_placement
    check_placement -placeable
    global_route -end_incremental
    estimate_parasitics -global_routing
    write_guides $GRT_GUIDE
}

log_stage "详细布线"
detailed_route -output_drc $DRC_RPT \
               -output_maze $MAZE_LOG \
               -verbose 0

log_stage "详细布线后天线修复"
set antenna_iters 0
while {[check_antennas] && $antenna_iters < 5} {
    incr antenna_iters
    puts "天线修复第 $antenna_iters 轮"
    repair_antennas $DIODE_CELL
    detailed_route -output_drc $DRC_RPT \
                   -output_maze $MAZE_LOG \
                   -verbose 0
}
set antenna_errors [check_antennas]
puts "最终天线违规数：$antenna_errors"

if {![design_is_routed]} {
    error "布线未完成：仍有未布通的网络"
}

log_stage "填充单元"
filler_placement $FILLER_CELLS
check_placement -placeable

# 最终 PDN 连通性检查：宏的 met5 电源引脚由 pdn.tcl 的 macro grid 连接，
# 这里确认核心电源/VSS 在填充单元之后仍然是一个连通网络（不要求所有端子都被
# 显式打孔，宏/标准单元的电源引脚已由 global_connect 关联）。
if {$MACRO_MODE} {
    # 最终布线后再确认宏仍是 FIRM、没有被单元压住（宏内部由宏自己的流程签核）
    source [file join $ASIC_DIR openroad macro_top.tcl]
    macro_top_check_placement
}

log_stage "写出最终 DEF / DB / 网表"
write_def $FINAL_DEF
write_db $FINAL_DB
# 最终门级网表：保留综合阶段的可读信号名与布局/CTS/修复插入的单元名，
# 去掉 filler/tapcell 等纯物理单元。网表是布局布线后的真实连接关系，
# 可与 dpm_asic_synth.v 按信号名对照。
write_verilog -remove_cells $PHYSICAL_CELLS $FINAL_NETLIST
puts "最终网表：$FINAL_NETLIST（已去掉 filler/tapcell）"

# 最终 PDN 连通性检查放在写文件之后：padframe 的检查需要在内存里删掉 pad
# 实例（PSM 不建模旋转 pad 内部金属），删完就不再回写文件。
log_stage "PDN 连通性检查"
if {$PADFRAME} {
    # 四边 pad 环的量产检查口径与 signoff 一致：删掉 pad 实例，只检查
    # core ring + stripe + pad strap 是否连通。pad 内部 P_CORE/P_PAD 的
    # 连接不在 PSM 模型里，带 pad 检查会产生 PSM-0043/0069 误报。
    set block [ord::get_db_block]
    set removed 0
    foreach inst [$block getInsts] {
        if {[[$inst getMaster] isPad]} {
            odb::dbInst_destroy $inst
            incr removed
        }
    }
    puts "==> padframe PDN 自检：删除 $removed 个 pad 实例后检查 core PDN"
    foreach net [list $CORE_POWER VSS] {
        check_power_grid -net $net -floorplanning -dont_require_terminals
    }
} else {
    foreach net [list $CORE_POWER VSS] {
        check_power_grid -net $net -dont_require_terminals
    }
}

puts "阶段 5 完成（详细布线）：$FINAL_DEF / $FINAL_DB / $FINAL_NETLIST"
