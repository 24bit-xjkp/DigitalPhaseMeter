# 阶段 4：全局布线、GRT 寄生下的修复与预布线天线修复
#
# 本阶段对应 ORFS 的 global_route.tcl：full global_route 后用 GRT 寄生做
# repair_design / repair_timing，每次修复后用 -start_incremental /
# -end_incremental 把改动 net 的 guide 补齐，再做预布线天线修复，写出带完整
# guide 的数据库。05_drt 因此可以直接详细布线（ORFS 的 5_1_grt.odb ->
# 5_2_route.odb 切分），不需要再次全局布线。
#
# 不用“修完再全量 global_route”：同一进程里已经 global_route 过的设计再次
# 布线会走增量路径，repair_design/repair_timing 新建的 pin 可能拿不到 guide，
# 后续 estimate_parasitics -global_routing 会报大量 EST-0026。显式的
# -start_incremental/-end_incremental 只重布 repair 改动过的 net，guide 完整。
#
# 预布线天线修复必须完成在本阶段：05_drt 从数据库重新读入时 GRT 的运行时
# 状态（NDR 关闭、拥塞图）不会恢复，在 05 里直接 repair_antennas 会因残余
# 拥塞报 GRT-0232。

source [file join [file dirname [info script]] config.tcl]

log_stage "读入 CTS 数据库"
read_mcmm_liberty
read_db $CTS_DB
define_mcmm_scenes
set_propagated_clock [all_clocks]
set_sky130_wire_rc
set_sky130_routing_layers

log_stage "全局布线（critical_nets $GRT_CRITICAL_NETS%）"
if {$PADFRAME} {
    # 所有信号 pad 都使用 top_gpio_ovtv2（OUT/控制脚在 met3），pin_access
    # 不再触发 gpiov2 的 met2 OUT 引脚上的 FlexPA/checkMetalSpacing 断言。
    # 四边 pad 环的控制脚 tie net 在 pad 附近很密，布线后再做增量 hold 修复
    # 会因 GRT-0232 失败；这里在全局布线前用 placement 寄生先修 hold，再
    # 做一次全局布线。布线后只做 repair_design 的电气规则修复（不修 hold）。
    source [file join $ASIC_DIR openroad padframe.tcl]
    padframe_grt_pad_adjustments
    log_stage "padframe 布线前 hold 修复"
    estimate_parasitics -placement
    repair_timing -hold -hold_margin $REPAIR_HOLD_MARGIN
    detailed_placement
    check_placement -placeable
    pin_access
    set grt_options [global_route_options $GRT_GUIDE]
    lappend grt_options -allow_congestion
    global_route {*}$grt_options
    estimate_parasitics -global_routing

    # 用 GRT 寄生做一次电气规则修复（max slew/cap/fanout）。padframe 的
    # GRT 分支不能像默认流程那样在布线后做增量 hold 修复（会 GRT-0232），
    # 但 repair_design 只改驱动/加 buffer，随后用 start/end_incremental 只
    # 重布改动的 net，不会触发大规模增量布线。
    log_stage "padframe GRT 寄生下的电气规则修复"
    repair_design -slew_margin $SLEW_MARGIN -cap_margin $CAP_MARGIN
    global_route -start_incremental
    detailed_placement
    check_placement -placeable
    global_route -end_incremental
    estimate_parasitics -global_routing

    write_guides $GRT_GUIDE
    write_db $GRT_DB
    puts "阶段 4 完成（padframe：pin_access + 允许 congestion 的全局布线 + GRT 电气修复）：$GRT_DB"
} else {
pin_access
prepare_timing_driven_grt
global_route {*}[global_route_options $GRT_GUIDE]
estimate_parasitics -global_routing

log_stage "GRT 寄生下的电气规则修复"
repair_design -slew_margin $SLEW_MARGIN -cap_margin $CAP_MARGIN
# repair_design 可能插入/改动单元，只重布这些 net，保证新 pin 有 guide
global_route -start_incremental
detailed_placement
global_route -end_incremental
estimate_parasitics -global_routing

log_stage "GRT 寄生下的时序修复"
repair_timing {*}[repair_timing_options]
global_route -start_incremental
detailed_placement
check_placement -placeable
global_route -end_incremental
estimate_parasitics -global_routing

log_stage "布线前天线修复"
repair_antennas $DIODE_CELL -iterations 5
puts "布线前天线违规数：[check_antennas]"

# 天线修复可能新增二极管/jumper，最后统一写出与数据库一致的 guide。
# antenna 修复后的 hold 二次修复放在 05_drt 的开头（新进程重新读 DB 并
# estimate 寄生），因为同一进程里 repair_antennas 之后直接调用 repair_timing
# 会报 EST-0104 "inconsistent parasitics state"。
write_guides $GRT_GUIDE

write_db $GRT_DB
puts "阶段 4 完成（全局布线）：$GRT_DB"
}
