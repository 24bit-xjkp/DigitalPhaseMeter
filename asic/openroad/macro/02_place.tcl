# 阶段 2（PhaseMeter 硬宏）：全局布局、修复与布局后 resynth
#
# 从 01 的 floorplan DB 开始，只做布局与布局后优化，写出 pre-CTS 的
# $PLACE_DB；时钟树在 03_cts.tcl 的独立进程里做。与整片 02_place.tcl 的命名
# 和职责一致。
#
# CTS 阶段只读 ss 的 liberty（避免 MCMM 把三个同名 corner 都读进默认 network
# 时 TritonCTS 选到未链接 LEF master 的 tt/ff 单元，报 CTS-0118）；ss 是宏的
# 主场景。

source [file join [file dirname [info script]] config.tcl]

log_stage "读入 floorplan 数据库（ss corner）"
read_liberty $HS_SS_LIB
read_db $FLOORPLAN_DB
read_sdc -mode macro $SDC
define_scene ss -liberty $HS_SS_LIB -mode macro
set_scene ss
set_macro_wire_rc
set_macro_routing_layers

log_stage "全局布局（密度 ${MACRO_DENSITY}，virtual_cts ${MACRO_VIRTUAL_CTS}）"
set gpl_args [list -density $MACRO_DENSITY -timing_driven]
if {$MACRO_VIRTUAL_CTS} {
    lappend gpl_args -virtual_cts -virtual_cts_max_skew_fraction $MACRO_VIRTUAL_CTS_MAX_SKEW
}
global_placement {*}$gpl_args
detailed_placement
optimize_mirroring
repair_design
repair_tie_fanout -separation $TIE_SEPARATION $TIE_LO
repair_tie_fanout -separation $TIE_SEPARATION $TIE_HI
detailed_placement
check_placement -verbose

# 布局后 resynth（与整片 02_place.tcl 同一套机制）：负 slack 时用 resynth 替换
# 关键路径上的逻辑 cloud 并插入新单元；随后只对未摆放的新单元做增量全局布局，
# 最后 detailed_placement 合法化。正 slack 时 resynth 不会插入新单元，循环提前
# 结束。宏只有一个 ss 场景，resynth 以 ss 为 corner。
proc count_unplaced_instances {} {
    set block [ord::get_db_block]
    set count 0
    foreach inst [$block getInsts] {
        set status [$inst getPlacementStatus]
        if {$status eq "NONE" || $status eq "UNPLACED"} {
            incr count
        }
    }
    return $count
}

if {$MACRO_PLACE_RESYNTH_ITERS > 0} {
    estimate_parasitics -placement
    for {set iter 1} {$iter <= $MACRO_PLACE_RESYNTH_ITERS} {incr iter} {
        log_stage "宏布局迭代 $iter/$MACRO_PLACE_RESYNTH_ITERS：$MACRO_PLACE_RESYNTH_MODE resynth"
        if {$MACRO_PLACE_RESYNTH_MODE eq "anneal"} {
            set resynth_args [list -corner $PRIMARY_SCENE -iters $MACRO_RESYNTH_ITERS \
                                   -initial_ops $MACRO_RESYNTH_INITIAL_OPS \
                                   -revert_after $MACRO_RESYNTH_REVERT_AFTER -seed $MACRO_RESYNTH_SEED]
            if {$MACRO_RESYNTH_TEMP ne ""} {
                lappend resynth_args -temp $MACRO_RESYNTH_TEMP
            }
            resynth_annealing {*}$resynth_args
        } elseif {$MACRO_PLACE_RESYNTH_MODE eq "genetic"} {
            resynth_genetic -corner $PRIMARY_SCENE -iters $MACRO_RESYNTH_ITERS \
                -population_size $MACRO_RESYNTH_POPULATION_SIZE \
                -initial_ops $MACRO_RESYNTH_INITIAL_OPS -seed $MACRO_RESYNTH_SEED
        } else {
            resynth -corner $PRIMARY_SCENE
        }

        if {[count_unplaced_instances] == 0} {
            puts "==> 宏布局 resynth 未插入新单元（候选端点 slack 已满足），提前结束布局迭代"
            break
        }

        estimate_parasitics -placement
        set inc_args [list -incremental -routability_driven -density $MACRO_DENSITY]
        if {$MACRO_PLACE_RESYNTH_TIMING_DRIVEN} {
            lappend inc_args -timing_driven
        }
        log_stage "宏布局迭代 $iter：增量全局布局（timing_driven $MACRO_PLACE_RESYNTH_TIMING_DRIVEN）"
        global_placement {*}$inc_args
        estimate_parasitics -placement
        detailed_placement
    }
}

detailed_placement
check_placement -placeable
write_db $PLACE_DB
puts "阶段 2 完成（布局）：$PLACE_DB"
