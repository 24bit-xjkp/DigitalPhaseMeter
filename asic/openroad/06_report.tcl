# 阶段 6：最终 MCMM/功耗/DRC 报告
#
# 05_drt 已经写出 final.def / final.odb / final.v。本脚本从 final.odb 新起一个
# OpenROAD 进程，重新读入 MCMM 库与 scene，再 estimate_parasitics -global_routing。
# 新进程里 GRT 的 routes_ 为空，estimate 会从 DB 的完整 guide 全量重建并重算
# 所有 pin 的 grid 位置，因此不会再出现 05 进程内的 EST-0026。
#
# 这是整片唯一的最终 PPA 口径；05_drt 里的 DRC/天线检查只用于布线收敛，不作为
# 最终报告。仍然不是 RCX/SPEF 签核：绝对数值依赖 global route 寄生估计。

source [file join [file dirname [info script]] config.tcl]

log_stage "读入最终数据库（fresh process）"
read_mcmm_liberty
read_db $FINAL_DB
define_mcmm_scenes
set_propagated_clock [all_clocks]
set_sky130_wire_rc
set_sky130_routing_layers

log_stage "最终寄生估计与时序"
estimate_parasitics -global_routing
report_mcmm_timing
# 主场景（ss）再打一份完整路径，便于看最差 setup 的具体单元/走线
puts "\n主场景 $PRIMARY_SCENE 的 setup 完整路径："
report_checks -path_delay max -scenes $PRIMARY_SCENE -format full_clock_expanded \
              -fields {input_pin slew capacitance} -digits 3
report_stage "route"
report_check_types -max_slew -max_capacitance -max_fanout -violators -digits 3
report_clock_skew -digits 3
report_mcmm_power
report_floating_nets
report_drc_file
puts "最终天线违规数：[check_antennas]"
puts "阶段 6 完成（最终报告）：$FINAL_DB"
