# 阶段 1（PhaseMeter 硬宏）：floorplan + 引脚 + tapcell + HS PDN
#
# 这个 block 只包含 sky130 HS 单元，所以可以直接用 initialize_floorplan 按
# unit site 建行——这正是把 PhaseMeter 做成硬宏的目的：HS 的 0.48/3.33um
# 行网格与顶层 HD 的 0.46/2.72um 网格互不兼容，拆成两个 block 后各自用
# 自己的网格。
#
# 输出 macro_01_floorplan.def / .odb；同时导出一份 LEF 抽象，顶层 floorplan
# 需要先用它把宏当作固定单元摆放。

source [file join [file dirname [info script]] config.tcl]

log_stage "读入 sky130 HS 库、ss/tt/ff 三个 corner 与 PhaseMeter 宏网表"
read_macro_lefs
read_macro_liberty
read_verilog $NETLIST
link_design $DESIGN
define_macro_scenes

log_stage "floorplan：unit site（0.48 x 3.33um），利用率 ${MACRO_UTILIZATION}%"
# core_space 取 0：宏的电源引脚在 met5 上延伸到 block 边界，顶层用
# -grid_over_boundary 的 macro grid 在边界上打孔连接；core 与 die 重合后
# PDN 条带正好铺到边界。
initialize_floorplan -utilization $MACRO_UTILIZATION \
                     -aspect_ratio 1.0 \
                     -core_space 0.0 \
                     -site $SITE
make_hs_tracks

# 宏的 10 个逻辑端口（bus 展开后 72 个信号 pin）分到右边和上边：
#   * 右边 36 个走 met3（水平），从上/下方向水平进入；
#   * 上边 36 个走 met2（垂直），从上方垂直进入。
# 这样 RMP 可以把宏压在 core 的左下角，把需要出线的右边/上边朝向内部 L 形
# 布线区；左下两条边只需要 PDN 间距，不再需要为信号 pin 留完整通道。
# 上边 pin 用 met2 而不是 met3：place_pins 要求 top/bottom 边使用垂直层。
set macro_ports {}
foreach port [get_ports *] {
    lappend macro_ports [get_property $port full_name]
}
set port_count [llength $macro_ports]
set half [expr {($port_count + 1) / 2}]
set_io_pin_constraint -region {right:*} -pin_names [lrange $macro_ports 0 [expr {$half - 1}]]
set_io_pin_constraint -region {top:*} -pin_names [lrange $macro_ports $half end]
place_pins -hor_layers met3 -ver_layers met2 -corner_avoidance 1.0

# 右边 pin 的 y 按 1.36um = 2 x 0.68um 重排；上边 pin 的 x 按 1.38um =
# 3 x 0.46um 重排，并在 x 方向加宽到 0.74um，保证顶层 HD 轨道穿过 pin。
# 两组 pin 各自落在同一个 HD 轨道偏移类上，RMP 在 x/y 两个方向各对齐一个
# pin 后，72 个 pin 全部对齐。
proc macro_top_slot_clear {center die_xmin die_xmax pin_half keepout stripe_offset stripe_pitch} {
    if {$center < $die_xmin + $pin_half + 1000} {
        return 0
    }
    if {$center > $die_xmax - $pin_half - 1000} {
        return 0
    }
    for {set stripe $stripe_offset} {$stripe <= $die_xmax} {set stripe [expr {$stripe + $stripe_pitch}]} {
        if {abs($center - $stripe) < $keepout} {
            return 0
        }
    }
    return 1
}

proc macro_align_topright_pins {hd_met3_pitch_um hd_met2_pitch_um pin_size_um} {
    set block [ord::get_db_block]
    set die [$block getDieArea]
    set met3_pitch [expr {round($hd_met3_pitch_um * 1000.0)}]
    set met2_pitch [expr {round($hd_met2_pitch_um * 1000.0)}]
    set met3_spacing [expr {2 * $met3_pitch}]
    set met2_spacing [expr {3 * $met2_pitch}]
    set pin_size [expr {round($pin_size_um * 1000.0)}]
    set right {}
    set top {}
    foreach bterm [$block getBTerms] {
        set sig_type [$bterm getSigType]
        if {$sig_type eq "POWER" || $sig_type eq "GROUND"} {
            continue
        }
        set met3_boxes {}
        set met2_boxes {}
        foreach bpin [$bterm getBPins] {
            foreach box [$bpin getBoxes] {
                set layer_name [[$box getTechLayer] getName]
                if {$layer_name eq "met3"} {
                    lappend met3_boxes [list $bpin $box]
                } elseif {$layer_name eq "met2"} {
                    lappend met2_boxes [list $bpin $box]
                }
            }
        }
        if {[llength $met3_boxes] == 1 && [llength $met2_boxes] == 0} {
            lassign [lindex $met3_boxes 0] bpin box
            set center [expr {([$box yMin] + [$box yMax]) / 2.0}]
            lappend right [list $bterm $bpin $box $center]
        } elseif {[llength $met2_boxes] == 1 && [llength $met3_boxes] == 0} {
            lassign [lindex $met2_boxes 0] bpin box
            set center [expr {([$box xMin] + [$box xMax]) / 2.0}]
            lappend top [list $bterm $bpin $box $center]
        } else {
            error "宏信号 pin [$bterm getName] 的 met3/met2 形状数量异常"
        }
    }
    if {[llength $right] == 0 || [llength $top] == 0} {
        error "宏右边/上边 pin 分组为空：right=[llength $right] top=[llength $top]"
    }

    proc macro_pin_order {a b} {
        set ca [lindex $a 3]
        set cb [lindex $b 3]
        if {$ca < $cb} {
            return -1
        }
        if {$ca > $cb} {
            return 1
        }
        return 0
    }
    set right [lsort -command macro_pin_order $right]
    set top [lsort -command macro_pin_order $top]

    set right_span [expr {([llength $right] - 1) * $met3_spacing}]
    set right_centers {}
    foreach entry $right {
        lappend right_centers [lindex $entry 3]
    }
    set right_center [expr {([::tcl::mathfunc::min {*}$right_centers] + [::tcl::mathfunc::max {*}$right_centers]) / 2.0}]
    set right_base [expr {round($right_center - $right_span / 2.0)}]
    set top_span [expr {([llength $top] - 1) * $met2_spacing}]
    set top_centers {}
    foreach entry $top {
        lappend top_centers [lindex $entry 3]
    }
    set top_center [expr {([::tcl::mathfunc::min {*}$top_centers] + [::tcl::mathfunc::max {*}$top_centers]) / 2.0}]
    set top_base [expr {round($top_center - $top_span / 2.0)}]

    # 顶边 met2 pin 要避开 HS PDN 的 met4/met5 条带与 via stack：条带与顶行
    # followpin 之间的 via stack 会生成 met2 的 DRCFILL（以条带中心为中点、
    # 沿 x 长 1.54um，即半长 0.77um），若与信号 pin 相交就会与电源/地短路，
    # 间距不足 0.14um 则触发 m2.2（宏 footprint 改变后条带相位随之变化，不能
    # 依赖固定偏移）。条带位置与 macro/pdn.tcl 的 met4 设置一致（offset
    # 13.57um，VDD/VSS 交替，间距 13.57um）。只移动真正冲突的 pin 到同网格
    # 上最近的空槽位，其余 pin 保持原位置，尽量不改变宏与顶层 RMP 的引脚
    # 对齐关系。
    # 顶边 pin 只有在伸进 core（yMin < coreYMax）时才可能碰到顶行电源
    # followpin 的 via stack；core 高度有余量时 pin 完全在 core 上方，保持
    # 原始等距位置，避免无谓地改动顶层 RMP 的对齐点。
    set core [$block getCoreArea]
    set top_box [lindex [lindex $top 0] 2]
    set top_centers_new {}
    if {[$top_box yMin] >= [$core yMax]} {
        for {set i 0} {$i < [llength $top]} {incr i} {
            lappend top_centers_new [expr {$top_base + $i * $met2_spacing}]
        }
    } else {
        set pdn_offset 13570
        set pdn_pitch 13570
        set top_pin_half [expr {$pin_size / 2}]
        # 与 DRCFILL 的半长 770、pin 半宽 370、m2 最小间距 140 相加，再留 20
        # 余量；只按 met4 条带半宽 800 判断会漏掉这些靠近条带的 pin。
        set pdn_keepout [expr {770 + $top_pin_half + 140 + 20}]
        set die_xmin [$die xMin]
        set die_xmax [$die xMax]
        set top_slots {}
        for {set k -40} {$k <= 40} {incr k} {
            set center [expr {$top_base + $k * $met2_spacing}]
            if {[macro_top_slot_clear $center $die_xmin $die_xmax $top_pin_half $pdn_keepout $pdn_offset $pdn_pitch]} {
                lappend top_slots $center
            }
        }
        if {[llength $top_slots] < [llength $top]} {
            error "宏顶边可用 pin 槽位不足：需要 [llength $top]，可用 [llength $top_slots]"
        }
        set used {}
        set moved {}
        for {set i 0} {$i < [llength $top]} {incr i} {
            set center [expr {$top_base + $i * $met2_spacing}]
            if {[macro_top_slot_clear $center $die_xmin $die_xmax $top_pin_half $pdn_keepout $pdn_offset $pdn_pitch]} {
                lappend top_centers_new $center
                lappend used $center
            } else {
                lappend top_centers_new ""
                lappend moved $i
            }
        }
        foreach index $moved {
            set old_center [expr {$top_base + $index * $met2_spacing}]
            set best ""
            set best_distance 1e18
            foreach slot $top_slots {
                if {[lsearch -exact $used $slot] >= 0} {
                    continue
                }
                set distance [expr {abs($slot - $old_center)}]
                if {$distance < $best_distance} {
                    set best_distance $distance
                    set best $slot
                }
            }
            if {$best eq ""} {
                error "找不到顶边 pin 的替代槽位：原位置 $old_center"
            }
            lset top_centers_new $index $best
            lappend used $best
            puts "==> 顶边 pin 与 PDN 条带冲突：x=$old_center 移到 x=$best"
        }
    }

    set count 0
    set index 0
    foreach entry $right {
        lassign $entry bterm bpin box _old_center
        set center [expr {$right_base + $index * $met3_spacing}]
        set new_bpin [odb::dbBPin_create $bterm]
        odb::dbBox_create $new_bpin [$box getTechLayer] \
            [$box xMin] [expr {$center - $pin_size / 2}] \
            [$box xMax] [expr {$center + $pin_size / 2}]
        $new_bpin setPlacementStatus [$bpin getPlacementStatus]
        odb::dbBPin_destroy $bpin
        incr count
        incr index
    }
    foreach entry $top center $top_centers_new {
        lassign $entry bterm bpin box _old_center
        set new_bpin [odb::dbBPin_create $bterm]
        odb::dbBox_create $new_bpin [$box getTechLayer] \
            [expr {$center - $pin_size / 2}] [$box yMin] \
            [expr {$center + $pin_size / 2}] [$box yMax]
        $new_bpin setPlacementStatus [$bpin getPlacementStatus]
        odb::dbBPin_destroy $bpin
        incr count
    }
    puts [format "==> 宏 pin 右侧/上侧布局：右边 %d 个 met3 pin（y 间距 %.2fum），上边 %d 个 met2 pin（x 间距 %.2fum），pin 尺寸 %.2fum" \
              [llength $right] [expr {$met3_spacing / 1000.0}] \
              [llength $top] [expr {$met2_spacing / 1000.0}] \
              [expr {$pin_size / 1000.0}]]
}
macro_align_topright_pins 0.68 0.46 0.74
log_stage "tapcell 与 HS PDN"
tapcell -distance $TAPCELL_DISTANCE -tapcell_master $TAPCELL_MASTER
source [file join $OR_DIR pdn.tcl]
pdngen

report_macro_stage "宏 floorplan"

write_def $FLOORPLAN_DEF
write_db $FLOORPLAN_DB
write_abstract_lef -bloat_factor 0 $MACRO_LEF
puts "阶段 1 完成：$FLOORPLAN_DB"
puts "宏 LEF 抽象：$MACRO_LEF"
