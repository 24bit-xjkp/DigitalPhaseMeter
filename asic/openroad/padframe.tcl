# Padframe 模式的 floorplan 辅助（由 01_floorplan.tcl source）。
#
# 目标：把 14 个 pad（11 个 OVTV2 信号 pad + HVC/LVC/HVC 地三个电源 pad）
# 分到 die 的四边，数字 core 放在中间；相比单边一行 1767x417.5 的布局，四边
# 环把 die 压到 667.5x726um（面积约 -34%）。pad 由 PDK 的 sky130_fd_io LEF
# 提供，OpenROAD 的 pad 模块负责按 IO site 摆放；pad 的电源连接在 pdn.tcl
# 里完成，pad 到 core PDN 的 strap 与四边电源环由本文件的 padframe_power_ring
# 补。
#
# 几何约定：
#   * 每个 pad 用 LEF 宽度（OVTV2 140、电源 pad 75）和 PAD_GAP 间距排列；
#     6um 是让 pad 单元 GDS 在边界伸出的 nwell/hvi/nsdm/m5 图形满足间距规则
#     的最小值（见 config.tcl 的 PAD_GAP 说明）。
#   * 南/北两行水平居中，两端各留 PAD_ROW_MARGIN；东/西两列竖直居中，
#     第一/最后一个 pad 离南/北行各 PAD_CORNER_GAP。角上 6um 就能清掉
#     dnwell.2，但北边 pad 的 tie/控制线要从东/西 pad 上方绕行，留 20um
#     给这段布线通道（配合 padframe_grt_pad_adjustments 的 pad keepout）。
#   * 所有内部几何用 DBU（1nm）；对 OpenROAD 的 floorplan/place_pad 接口
#     才换算成 um。
#   * 电源连接用局部坐标 (t, d)：t 是沿边方向的位置（南/北为 x，东/西为 y），
#     d 是离 die 边缘的距离。pad 的电源引脚带在所有边上都落在同样的 d：
#     VDDIO 175.565..180.215、VCCD 186.465..191.115、VSSIO 0..24.215 等。
#
# 电源网络：
#   * 每条边在引脚带位置铺 VDDIO / VDDC / VSS 的 met4 bus（VSS 为 5 个
#     引脚带）；bus 在 pad 之间连续，遇到不同域的电源 pad 断开。
#   * pad 之间的 6um 空隙里用 met3 径向 strap 把 bus 接到 core PDN ring：
#     met3 从 met4 bus 下方穿过其它域的 bus，只在目标层打 via4_5。
#   * VDDIO 还要在 pad 环内侧（d=202..204）围一圈 met4 ring，把四边的
#     VDDIO bus 连到 HVC 电源 pad；VDDC/VSS 直接接 core 的 pdngen ring，
#     再用 padframe_ring_to_grid 的桥补上 ring 与第一条 met4 stripe 之间的
#     空隙。

# 电源引脚带（DBU，从 die 边缘算起）。
set ::PF_BAND_VDDIO {175565 180215}
set ::PF_BAND_VDDC {186465 191115}
set ::PF_BAND_VSS {{0 24215} {137315 141765} {153765 158415} {159815 163265} {169515 174165}}
# VDDIO 环：pad 环内侧 2um，即 d=202..204um。
set ::PF_RING_D {202000 204000}

proc padframe_digital_area {} {
    set block [ord::get_db_block]
    set area 0.0
    foreach inst [$block getInsts] {
        set master [$inst getMaster]
        if {![$master isPad]} {
            # getWidth/getHeight 是 DBU；DBU=1nm 时 1e-6 换算成 um^2
            set area [expr {$area + [$master getWidth] * [$master getHeight] * 1e-6}]
        }
    }
    return $area
}

proc padframe_side_entries {side} {
    set out {}
    foreach entry $::PAD_RING {
        lassign $entry s name master width domain
        if {$s eq $side} {
            lappend out [list $name $master $width $domain]
        }
    }
    return $out
}

# 一行 pad 占用的长度（um，LEF 宽度 + 间距，不含行两端余量）。
proc padframe_side_span_um {side} {
    set entries [padframe_side_entries $side]
    set width 0.0
    foreach entry $entries {
        set width [expr {$width + [lindex $entry 2]}]
    }
    set gaps [expr {max(0, [llength $entries] - 1)}]
    return [expr {$width + $gaps * $::PAD_GAP}]
}

proc padframe_snap_um_5nm {value} {
    return [expr {round($value * 1000.0 / 5.0) * 5.0 / 1000.0}]
}

# 计算 die 尺寸并摆放 pad；结果写到 ::PF_W / ::PF_H / ::PF_SIDE_PADS（DBU）。
proc padframe_floorplan {} {
    set digital_area [padframe_digital_area]
    if {$digital_area <= 0.0} {
        error "padframe_floorplan: 数字单元面积为 0，检查综合网表是否按 DigitalPhaseMeterPadFrame 读入"
    }
    set core_side [expr {sqrt($digital_area * 100.0 / $::UTILIZATION)}]
    set inset [expr {$::PAD_DEPTH + $::PAD_CORE_GAP}]

    set span_s [padframe_side_span_um south]
    set span_n [padframe_side_span_um north]
    set span_e [padframe_side_span_um east]
    set span_w [padframe_side_span_um west]

    set w_um [padframe_snap_um_5nm [expr {max($core_side + 2.0 * $inset, \
                                                $span_s + 2.0 * $::PAD_ROW_MARGIN, \
                                                $span_n + 2.0 * $::PAD_ROW_MARGIN)}]]
    set h_um [padframe_snap_um_5nm [expr {max($core_side + 2.0 * $inset, \
                                                $span_e + 2.0 * ($::PAD_DEPTH + $::PAD_CORNER_GAP), \
                                                $span_w + 2.0 * ($::PAD_DEPTH + $::PAD_CORNER_GAP))}]]
    set ::PF_W [expr {int(round($w_um * 1000.0))}]
    set ::PF_H [expr {int(round($h_um * 1000.0))}]
    puts "==> padframe: 数字面积 [format %.1f $digital_area] um^2，core [format %.1f $core_side] um，\
die [format %.1f $w_um] x [format %.1f $h_um] um"

    # die 由 pad 环主导时，core 可以直接铺满 pad 环内侧的空区，降低布局密度
    # 和全局布线拥塞；core 由利用率主导时这个空区正好等于 core_side。
    set core_x0 [padframe_snap_um_5nm $inset]
    set core_y0 [padframe_snap_um_5nm $inset]
    set core_x1 [expr {$w_um - $core_x0}]
    set core_y1 [expr {$h_um - $core_y0}]
    puts "==> padframe: core 区域 [format %.1f $core_x0]..[format %.1f $core_x1] x \
[format %.1f $core_y0]..[format %.1f $core_y1] um（利用率 [format %.1f [expr {$digital_area * 100.0 / (($core_x1 - $core_x0) * ($core_y1 - $core_y0))}]]%）"
    initialize_floorplan \
        -die_area [list 0 0 $w_um $h_um] \
        -core_area [list $core_x0 $core_y0 $core_x1 $core_y1] \
        -site $::SITE

    # 1x1 的 fake site：pad 按 LEF 宽度首尾相接，间距由 place_pad 的 location
    # 显式控制。horizontal 与 vertical 用同一个 site 时，OpenROAD 会给东/西
    # 两列自动加 90 度旋转（MXR90）；再叠 R180 后四边朝向分别是 S/MY/R270/MYR90，
    # 即 pad 的 core 侧都朝向 die 内部。
    make_fake_io_site -name IO -width 1 -height 1
    make_io_sites \
        -horizontal_site IO \
        -vertical_site IO \
        -corner_site IO \
        -offset 0 \
        -rotation_horizontal R180 \
        -rotation_vertical R180 \
        -rotation_corner R180

    set ::PF_SIDE_PADS [dict create]
    foreach side {south north east west} {
        set entries [padframe_side_entries $side]
        set span_dbu [expr {int(round([padframe_side_span_um $side] * 1000.0))}]
        if {$side eq "south" || $side eq "north"} {
            set avail $::PF_W
        } else {
            set avail $::PF_H
        }
        # 行在 die 内居中；东/西两列的可用长度里已经扣掉 2*(PAD_DEPTH+
        # PAD_CORNER_GAP)，所以居中后自动留出角上的空隙。
        set t [expr {($avail - $span_dbu) / 2}]
        set pads {}
        foreach entry $entries {
            lassign $entry name master width domain
            set t0 $t
            set t1 [expr {$t0 + int(round($width * 1000.0))}]
            place_pad -row IO_[string toupper $side] -location [expr {$t0 / 1000.0}] $name
            lappend pads [list $name $master $width $domain $t0 $t1]
            set t [expr {$t1 + int(round($::PAD_GAP * 1000.0))}]
        }
        dict set ::PF_SIDE_PADS $side $pads
        puts "==> padframe: $side 边 [llength $pads] 个 pad，占 [format %.1f [expr {$span_dbu / 1000.0}]] um"
    }

    place_io_terminals -allow_non_top_layer u_pad_*/PAD
    remove_io_rows
}

# 在 pdn.tcl 里调用：把 pad 的供电脚按电源域接到 VDDIO / VDDC / VSS。
# OVTV2 的 VDDIO/VDDIO_Q/VDDA/VSWITCH 接 3.3V VDDIO，VCCD/VCCHIB 接 1.8V
# VDDC，所有 VSSIO/VSSD/VSSA/VSSIO_Q 接共用 VSS；电源 pad 的键合焊盘也按
# 实例名接到对应域，外部电源从电源 pad 进入。
proc padframe_global_connect {} {
    add_global_connection -net {VDDIO} -inst_pattern {.*} -pin_pattern {^(VDDIO|VDDIO_Q|VDDA|VSWITCH)$} -power
    add_global_connection -net {VDDC} -inst_pattern {.*} -pin_pattern {^(VCCD|VCCHIB)$} -power
    add_global_connection -net {VSS} -inst_pattern {.*} -pin_pattern {^(VSSIO|VSSIO_Q|VSSA|VSSD)$} -ground

    add_global_connection -net {VDDIO} -inst_pattern {u_pad_vddio} -pin_pattern {^(DRN_HVC|OGC_HVC)$}
    add_global_connection -net {VSS} -inst_pattern {u_pad_vddio} -pin_pattern {^SRC_BDY_HVC$}
    add_global_connection -net {VDDC} -inst_pattern {u_pad_vddc} -pin_pattern {^(DRN_LVC1|DRN_LVC2|OGC_LVC)$}
    add_global_connection -net {VSS} -inst_pattern {u_pad_vddc} -pin_pattern {^(SRC_BDY_LVC1|SRC_BDY_LVC2|BDY2_B2B)$}
    add_global_connection -net {VSS} -inst_pattern {u_pad_vss} -pin_pattern {^(DRN_HVC|OGC_HVC)$}
    add_global_connection -net {VSS} -inst_pattern {u_pad_vss} -pin_pattern {^SRC_BDY_HVC$}

    # 这些模拟总线脚在本设计不用；四边环里 pad 不再 abut，按 VSS 记录，
    # LVS 用 DEF SPECIALNETS 归并。
    foreach inst {u_pad_vddio u_pad_vddc u_pad_vss u_pad_ext_sig1} {
        add_global_connection -net {VSS} -inst_pattern $inst -pin_pattern {^AMUXBUS_[AB]$}
    }

    add_global_connection -net {VDDIO} -inst_pattern {u_pad_vddio} -pin_pattern {^(P_CORE|P_PAD)$}
    add_global_connection -net {VDDC} -inst_pattern {u_pad_vddc} -pin_pattern {^(P_CORE|P_PAD)$}
    add_global_connection -net {VSS} -inst_pattern {u_pad_vss} -pin_pattern {^(G_CORE|G_PAD)$}
}

# 用 (t, d) 局部坐标生成全局矩形（DBU）。
proc padframe_side_rect {side t1 t2 d1 d2} {
    set w $::PF_W
    set h $::PF_H
    switch -- $side {
        south { return [list $t1 $d1 $t2 $d2] }
        north { return [list $t1 [expr {$h - $d2}] $t2 [expr {$h - $d1}]] }
        west  { return [list $d1 $t1 $d2 $t2] }
        east  { return [list [expr {$w - $d2}] $t1 [expr {$w - $d1}] $t2] }
        default { error "padframe_side_rect: 未知 side $side" }
    }
}

# sky130 的制造网格是 5nm；PDN/stripe 端点来自计算，会带小数纳米，写进
# DEF 会触发 m3/m4/via 的 OFFGRID DRC。手工补的 box/via 坐标统一吸附。
proc padframe_snap_5nm {value} {
    return [expr {int(($value + 2.5) / 5.0) * 5}]
}

proc padframe_power_add_box {swire layer_name x1 y1 x2 y2 shape_type} {
    set tech [[ord::get_db_block] getTech]
    set layer [$tech findLayer $layer_name]
    return [odb::dbSBox_create $swire $layer [padframe_snap_5nm $x1] [padframe_snap_5nm $y1] \
                                [padframe_snap_5nm $x2] [padframe_snap_5nm $y2] $shape_type]
}

proc padframe_power_add_via {swire via_name x y shape_type} {
    set via [[ord::get_db_block] findVia $via_name]
    if {$via eq "NULL"} {
        error "padframe_power_add_via: 找不到 via $via_name"
    }
    return [odb::dbSBox_create $swire $via [padframe_snap_5nm $x] [padframe_snap_5nm $y] $shape_type]
}

# 在局部坐标 (t, d) 处打一个 met3-met4 via。
proc padframe_add_side_via {swire side t d} {
    lassign [padframe_side_rect $side $t $t $d $d] x1 y1 _ _
    padframe_power_add_via $swire $::PF_VIA $x1 $y1 $::PF_SHAPE
}

# side 上相邻 pad 的间距中心（DBU）。
proc padframe_gap_centers {side} {
    set pads [dict get $::PF_SIDE_PADS $side]
    set out {}
    for {set i 0} {$i < [llength $pads] - 1} {incr i} {
        lassign [lindex $pads $i] name master width domain t0 t1
        lassign [lindex $pads [expr {$i + 1}]] n2 m2 w2 d2 u0 u1
        lappend out [expr {($t1 + $u0) / 2}]
    }
    return $out
}

proc padframe_pad_supports {domain net} {
    switch -- $domain {
        io    { return [expr {$net eq "VDDIO" || $net eq "VDDC" || $net eq "VSS"}] }
        vddio { return [expr {$net eq "VDDIO" || $net eq "VSS"}] }
        vddc  { return [expr {$net eq "VDDC" || $net eq "VSS"}] }
        vss   { return [expr {$net eq "VSS"}] }
        default { error "padframe_pad_supports: 未知 domain $domain" }
    }
}

# 把一侧的 pad 按“是否接这个网络”切成连续 run，返回 {t0 t1} 列表（DBU）。
proc padframe_net_runs {side net} {
    set pads [dict get $::PF_SIDE_PADS $side]
    set runs {}
    set run_start -1
    set run_end -1
    foreach pad $pads {
        lassign $pad name master width domain t0 t1
        if {[padframe_pad_supports $domain $net]} {
            if {$run_start < 0} {
                set run_start $t0
            }
            set run_end $t1
        } elseif {$run_start >= 0} {
            lappend runs [list $run_start $run_end]
            set run_start -1
        }
    }
    if {$run_start >= 0} {
        lappend runs [list $run_start $run_end]
    }
    return $runs
}

# 某个 net 的 pdngen ring 在 side 上的中心 d（DBU，离 die 边缘）。
proc padframe_core_ring_d {net side} {
    # pdngen 的 ring 在四边由 met4/met5 交替组成：南/北两条水平边是 met5，
    # 东/西两条竖直边是 met4。取与 pad strap 同侧的那一条，S/N 用 met5、
    # E/W 用 met4。
    set use_met5 [expr {$side eq "south" || $side eq "north"}]
    set layer_name [expr {$use_met5 ? "met5" : "met4"}]
    set best ""
    foreach swire [$net getSWires] {
        foreach sbox [$swire getWires] {
            if {[$sbox isVia]} {
                continue
            }
            if {[[$sbox getTechLayer] getName] ne $layer_name} {
                continue
            }
            if {[$sbox getWireShapeType] ne "RING"} {
                continue
            }
            set dx [expr {[$sbox xMax] - [$sbox xMin]}]
            set dy [expr {[$sbox yMax] - [$sbox yMin]}]
            if {$use_met5} {
                if {$dx <= $dy} { continue }
                set v [expr {([$sbox yMin] + [$sbox yMax]) / 2}]
                if {$best eq "" || ($side eq "south" ? $v < $best : $v > $best)} {
                    set best $v
                }
            } else {
                if {$dy <= $dx} { continue }
                set v [expr {([$sbox xMin] + [$sbox xMax]) / 2}]
                if {$best eq "" || ($side eq "west" ? $v < $best : $v > $best)} {
                    set best $v
                }
            }
        }
    }
    if {$best eq ""} {
        error "padframe_core_ring_d: [$net getName] 在 $side 边没有 $layer_name RING"
    }
    switch -- $side {
        south { return $best }
        north { return [expr {$::PF_H - $best}] }
        west  { return $best }
        east  { return [expr {$::PF_W - $best}] }
    }
}

# 在 side 上给 net 选 gap 和 strap 的 t（DBU）。同一 gap 里多条 strap 按
# net 固定错开：VDDIO 0、VDDC +1.5um、VSS -1.5um。返回 {t used}。
proc padframe_pick_strap_t {side net ring_lo ring_hi used} {
    set runs [padframe_net_runs $side $net]
    # 同一 gap 里多条 strap 的固定错开量。VDDC 取 +1.4um 而不是 +1.5um：
    # via4_5 的 met3 enclosure 是 1.6um 宽，+1.5 时南/北边距下一个 pad 的
    # met3 图形只有 0.285um（m3.2 要求 0.3um）。+1.4 仍与 VDDIO/VSS strap
    # 保持 >=0.6um 间距。
    set offsets [dict create VDDIO 0 VDDC 1400 VSS -1500]
    set offset [dict get $offsets $net]
    set best ""
    set best_count 99
    set best_dist 1.0e18
    foreach center [padframe_gap_centers $side] {
        set in_run 0
        foreach run $runs {
            lassign $run r0 r1
            if {$center >= $r0 && $center <= $r1} {
                set in_run 1
                break
            }
        }
        if {!$in_run} {
            continue
        }
        if {$ring_lo ne "" && ($center < $ring_lo || $center > $ring_hi)} {
            continue
        }
        set count 0
        if {[dict exists $used $center]} {
            set count [dict get $used $center]
        }
        if {$ring_lo eq ""} {
            set dist 0
        } else {
            set dist [expr {abs($center - ($ring_lo + $ring_hi) / 2)}]
        }
        if {$count < $best_count || ($count == $best_count && $dist < $best_dist)} {
            set best $center
            set best_count $count
            set best_dist $dist
        }
    }
    if {$best eq ""} {
        error "padframe_pick_strap_t: $side 边 $net 没有落在 ring 范围内的 gap"
    }
    dict set used $best [expr {$best_count + 1}]
    return [list [expr {$best + $offset}] $used]
}

# 取一个 iterm 的所有几何矩形（全局 DBU），返回 {x1 y1 x2 y2} 列表。
proc padframe_iterm_rects {iterm} {
    set out {}
    foreach geom [$iterm getGeometries] {
        set rect [lindex $geom 1]
        set x1 [$rect xMin]
        set y1 [$rect yMin]
        set x2 [$rect xMax]
        set y2 [$rect yMax]
        lappend out [list $x1 $y1 $x2 $y2]
    }
    return $out
}

# 把全局矩形换算成 (d_min, d_max, t_min, t_max)。
proc padframe_rect_local_ranges {rect side} {
    lassign $rect x1 y1 x2 y2
    switch -- $side {
        south { return [list $y1 $y2 $x1 $x2] }
        north { return [list [expr {$::PF_H - $y2}] [expr {$::PF_H - $y1}] $x1 $x2] }
        west  { return [list $x1 $x2 $y1 $y2] }
        east  { return [list [expr {$::PF_W - $x2}] [expr {$::PF_W - $x1}] $y1 $y2] }
    }
}

# 四边电源 bus + strap + 电源 pad 引脚 via + VDDIO 环。在 pdngen 之后调用。
proc padframe_power_ring {} {
    set block [ord::get_db_block]
    set vddio [$block findNet VDDIO]
    set vddc [$block findNet VDDC]
    set vss [$block findNet VSS]
    if {$vddio eq "NULL" || $vddc eq "NULL" || $vss eq "NULL"} {
        error "padframe_power_ring: 找不到 VDDIO/VDDC/VSS 网络"
    }
    set ::PF_VIA via4_5_1600_480_1_4_400_400
    # met4-met5 用 0.8um cut 的 via5_6（1.6um cut 的变体会触发 via4.1）。
    set ::PF_VIA56 via5_6_1600_1600_1_1_1600_1600
    set ::PF_SHAPE STRIPE

    set template [lindex [$vddc getSWires] 0]
    set wire_type [$template getWireType]
    set vddio_swire [odb::dbSWire_create $vddio $wire_type]
    set vddc_swire [odb::dbSWire_create $vddc $wire_type]
    set vss_swire [odb::dbSWire_create $vss $wire_type]
    set swires [dict create VDDIO $vddio_swire VDDC $vddc_swire VSS $vss_swire]
    set ::PF_SWIRE_VDDIO $vddio_swire
    set ::PF_SWIRE_VDDC $vddc_swire
    set ::PF_SWIRE_VSS $vss_swire

    set bands [dict create \
        VDDIO [list $::PF_BAND_VDDIO] \
        VDDC  [list $::PF_BAND_VDDC] \
        VSS   $::PF_BAND_VSS]

    # 电源 pad 的 core 侧引脚在 met3，pad bus 在 met4，需要在重叠处打孔。
    set pad_pin [dict create \
        u_pad_vddio [list P_CORE VDDIO] \
        u_pad_vddc  [list P_CORE VDDC] \
        u_pad_vss   [list G_CORE VSS]]
    set pin_via_count 0

    foreach side {south north east west} {
        set d_vddc [padframe_core_ring_d $vddc $side]
        set d_vss [padframe_core_ring_d $vss $side]
        if {$side eq "south" || $side eq "north"} {
            set ring_lo $d_vddc
            set ring_hi [expr {$::PF_W - $d_vddc}]
        } else {
            set ring_lo $d_vddc
            set ring_hi [expr {$::PF_H - $d_vddc}]
        }

        # 1) bus：每个 net 的每个 run 在每个引脚带上铺一条 met4。
        foreach net {VDDIO VDDC VSS} {
            set swire [dict get $swires $net]
            foreach run [padframe_net_runs $side $net] {
                lassign $run t0 t1
                foreach band [dict get $bands $net] {
                    lassign $band d0 d1
                    # pad 单元的 met4 pin/OBS 在 band 边缘比 LEF 的 pin band
                    # 宽约 0.045um；贴边的 bus 会留下小于 m4.5ab 的窄缝。把
                    # VDDIO/VDDC bus 收窄到 band 中心 1.27um（仍与 pad 的
                    # pin strip 有重叠），离开 band 边缘的 pad 图形。
                    if {$net eq "VDDIO" || $net eq "VDDC"} {
                        set mid [expr {($d0 + $d1) / 2}]
                        set d0 [expr {$mid - 635}]
                        set d1 [expr {$mid + 635}]
                    }
                    lassign [padframe_side_rect $side [expr {$t0 - 1000}] [expr {$t1 + 1000}] $d0 $d1] \
                        x1 y1 x2 y2
                    padframe_power_add_box $swire met4 $x1 $y1 $x2 $y2 $::PF_SHAPE
                }
            }
        }

        # 2) VDDIO bus -> VDDIO ring（d=202..204）。
        set used [dict create]
        lassign [padframe_pick_strap_t $side VDDIO "" "" $used] t_vddio used
        lassign $::PF_BAND_VDDIO v0 v1
        set d_band [expr {($v0 + $v1) / 2}]
        set d_ring [expr {([lindex $::PF_RING_D 0] + [lindex $::PF_RING_D 1]) / 2}]
        lassign [padframe_side_rect $side $t_vddio $t_vddio $d_band $d_ring] vx1 vy1 vx2 vy2
        padframe_power_add_box $vddio_swire met3 [expr {$vx1 - 400}] [expr {$vy1 - 400}] \
                               [expr {$vx2 + 400}] [expr {$vy2 + 400}] $::PF_SHAPE
        padframe_add_side_via $vddio_swire $side $t_vddio $d_band
        padframe_add_side_via $vddio_swire $side $t_vddio $d_ring

        # 3) VDDC bus -> core VDDC ring。
        lassign [padframe_pick_strap_t $side VDDC $ring_lo $ring_hi $used] t_vddc used
        lassign $::PF_BAND_VDDC c0 c1
        set d_band [expr {($c0 + $c1) / 2}]
        lassign [padframe_side_rect $side $t_vddc $t_vddc $d_band $d_vddc] vx1 vy1 vx2 vy2
        padframe_power_add_box $vddc_swire met3 [expr {$vx1 - 400}] [expr {$vy1 - 400}] \
                               [expr {$vx2 + 400}] [expr {$vy2 + 400}] $::PF_SHAPE
        padframe_add_side_via $vddc_swire $side $t_vddc $d_band
        padframe_add_side_via $vddc_swire $side $t_vddc $d_vddc
        if {$side eq "south" || $side eq "north"} {
            lassign [padframe_side_rect $side $t_vddc $t_vddc $d_vddc $d_vddc] px py _ _
            padframe_power_add_via $vddc_swire $::PF_VIA56 $px $py $::PF_SHAPE
        }

        # 4) VSS bus -> core VSS ring：strap 横穿 5 个 VSS 引脚带并分别打孔。
        lassign [padframe_pick_strap_t $side VSS $ring_lo $ring_hi $used] t_vss used
        lassign [padframe_side_rect $side $t_vss $t_vss 0 $d_vss] vx1 vy1 vx2 vy2
        padframe_power_add_box $vss_swire met3 [expr {$vx1 - 400}] [expr {$vy1 - 400}] \
                               [expr {$vx2 + 400}] [expr {$vy2 + 400}] $::PF_SHAPE
        foreach band $::PF_BAND_VSS {
            lassign $band b0 b1
            padframe_add_side_via $vss_swire $side $t_vss [expr {($b0 + $b1) / 2}]
        }
        padframe_add_side_via $vss_swire $side $t_vss $d_vss
        if {$side eq "south" || $side eq "north"} {
            lassign [padframe_side_rect $side $t_vss $t_vss $d_vss $d_vss] px py _ _
            padframe_power_add_via $vss_swire $::PF_VIA56 $px $py $::PF_SHAPE
        }

        puts "==> padframe: $side 电源 strap（VDDIO t=[format %.1f [expr {$t_vddio / 1000.0}]]，\
VDDC t=[format %.1f [expr {$t_vddc / 1000.0}]] d=[format %.1f [expr {$d_vddc / 1000.0}]]，\
VSS t=[format %.1f [expr {$t_vss / 1000.0}]] d=[format %.1f [expr {$d_vss / 1000.0}]]）"

        # 5) 电源 pad 的 P_CORE/G_CORE（met3）接到对应 bus 的引脚带中心。
        foreach pad [dict get $::PF_SIDE_PADS $side] {
            lassign $pad name master width domain t0 t1
            if {![dict exists $pad_pin $name]} {
                continue
            }
            lassign [dict get $pad_pin $name] pin net
            set iterm [[$block findInst $name] findITerm $pin]
            if {$iterm eq "NULL"} {
                error "padframe_power_ring: $name 没有引脚 $pin"
            }
            set band [lindex [dict get $bands $net] end]
            lassign $band b0 b1
            set d_target [expr {($b0 + $b1) / 2}]
            set best_t ""
            set best_overlap -1
            foreach rect [padframe_iterm_rects $iterm] {
                lassign [padframe_rect_local_ranges $rect $side] r0 r1 rt0 rt1
                set overlap [expr {min($r1, $b1) - max($r0, $b0)}]
                if {$overlap > $best_overlap && $rt1 > $rt0} {
                    set best_overlap $overlap
                    set best_t [expr {($rt0 + $rt1) / 2}]
                }
            }
            if {$best_overlap < 0 || $best_t eq ""} {
                error "padframe_power_ring: $name/$pin 与 $net bus 没有重叠"
            }
            lassign [padframe_side_rect $side $best_t $best_t $d_target $d_target] px py _ _
            padframe_power_add_via [dict get $swires $net] $::PF_VIA $px $py $::PF_SHAPE
            incr pin_via_count
        }
    }

    # VDDIO 环：pad 环内侧 d=202..204 的 met4 矩形框，闭合四边。
    lassign $::PF_RING_D a b
    set w $::PF_W
    set h $::PF_H
    foreach box [list \
        [list $a $a [expr {$w - $a}] $b] \
        [list $a [expr {$h - $b}] [expr {$w - $a}] [expr {$h - $a}]] \
        [list $a $a $b [expr {$h - $a}]] \
        [list [expr {$w - $b}] $a [expr {$w - $a}] [expr {$h - $a}]]] {
        lassign $box x1 y1 x2 y2
        padframe_power_add_box $vddio_swire met4 $x1 $y1 $x2 $y2 $::PF_SHAPE
    }

    puts "==> padframe: 四边电源 bus/strap 完成（VDDIO ring d=[format %.1f [expr {$a / 1000.0}]]..[format %.1f [expr {$b / 1000.0}]]，\
电源 pad 引脚 via $pin_via_count 个）"

    padframe_ring_to_grid
}


# 在核心 PDN grid 里找某个 net 的第一条 met4 竖直 stripe 的中心 x（从 core
# 左边往右找），用来把 pad 侧的 ring 接进 grid。
#
# 硬宏模式下 pdngen 还会为宏的电源引脚生成局部 met4 STRIPE（从宏引脚高度
# 开始，只覆盖宏附近）；如果选到这种 strap，ring 到 grid 的桥会从 core 底部
# 一路向上穿过宏内部。这里只接受从 core 底部长到顶部的标准 stripe：它们由
# 顶层 grid 生成，宏占用的 x 段会被 pdngen 截短，因此不会落在宏上。
proc padframe_first_met4_stripe {net core} {
    set core_x0 [$core xMin]
    set core_y0 [$core yMin]
    set core_y1 [$core yMax]
    set best ""
    foreach swire [$net getSWires] {
        foreach sbox [$swire getWires] {
            if {[$sbox isVia]} {
                continue
            }
            if {[[$sbox getTechLayer] getName] ne "met4"} {
                continue
            }
            if {[$sbox getWireShapeType] ne "STRIPE"} {
                continue
            }
            set dx [expr {[$sbox xMax] - [$sbox xMin]}]
            set dy [expr {[$sbox yMax] - [$sbox yMin]}]
            if {$dy <= $dx} {
                continue
            }
            set xc [expr {([$sbox xMin] + [$sbox xMax]) / 2}]
            if {$xc <= $core_x0} {
                continue
            }
            # 标准 stripe 从 core 底部第一排 rail 附近开始；留 5um 余量吸收
            # core_area 的吸附误差。
            if {[$sbox yMin] > $core_y0 + 5000 || [$sbox yMax] < $core_y1 - 5000} {
                continue
            }
            if {$best eq "" || $xc < [lindex $best 0]} {
                set best [list $xc [$sbox yMin] [$sbox yMax]]
            }
        }
    }
    if {$best eq ""} {
        error "padframe_first_met4_stripe: [$net getName] 没有贯穿 core 的 met4 竖直 stripe"
    }
    return $best
}

# ring 与 core PDN grid 之间没有重叠（ring 在 core 外 2..6um，grid 的 met4
# stripe 从 core 边界开始），psm 会把 core grid 判成孤岛。南边的 ring 水平段
# 是 met5、VSS/VDDC ring 同心，用 met4 从 ring 下方穿过（南边 ring 没有 met4
# 水平段），在 stripe 端部与 met4 stripe 同层相接。
proc padframe_ring_to_grid {} {
    set block [ord::get_db_block]
    set core [$block getCoreArea]
    set y0 [$core yMin]
    set swires [dict create VDDIO $::PF_SWIRE_VDDIO VDDC $::PF_SWIRE_VDDC VSS $::PF_SWIRE_VSS]
    foreach netname {VDDC VSS} {
        set net [$block findNet $netname]
        set swire [dict get $swires $netname]
        set d_ring [padframe_core_ring_d $net south]
        lassign [padframe_first_met4_stripe $net $core] x_stripe stripe_y0 stripe_y1
        # ring(met5) -> met4 桥 -> 第一条 met4 stripe：stripe 的起点不在 core
        # 边界（从第一排 met1 rail 开始），桥要伸到 stripe 的实际 yMin 里面。
        padframe_power_add_box $swire met4 [expr {$x_stripe - 800}] [expr {$d_ring - 1000}] \
                               [expr {$x_stripe + 800}] [expr {$stripe_y0 + 800}] $::PF_SHAPE
        padframe_power_add_via $swire $::PF_VIA56 $x_stripe $d_ring $::PF_SHAPE
        puts "==> padframe: $netname ring -> core grid 桥（x=[format %.1f [expr {$x_stripe / 1000.0}]]，\
stripe y=[format %.1f [expr {$stripe_y0 / 1000.0}]]..[format %.1f [expr {$stripe_y1 / 1000.0}]]，\
ring d=[format %.1f [expr {$d_ring / 1000.0}]]）"
    }
}


# pad 单元是 PAD class 的 macro，放在 core 外面；OpenROAD 的 GRT/DRT 不会把
# PAD 的 OBS 当作障碍，tie/控制线会被布进 pad 内部并和 pad 内部 met1/met2
# 总线短路。这里在 GRT 里把每个 pad 靠 die 边缘的 160um 的布线容量降到 0，
# 只留靠 core 的 40um 给 IN/OUT/控制脚出线。该设置是 GRT 运行时状态，必须在
# global_route 的同一进程（04_grt.tcl）里调用。
proc padframe_grt_pad_adjustments {} {
    set block [ord::get_db_block]
    set die [$block getDieArea]
    set w [$die xMax]
    set h [$die yMax]
    set inner 40000
    set depth [expr {int($::PAD_DEPTH * 1000)}]
    set adjusted 0
    foreach inst [$block getInsts] {
        set master [$inst getMaster]
        if {![$master isPad]} {
            continue
        }
        set bb [$inst getBBox]
        set x1 [$bb xMin]
        set y1 [$bb yMin]
        set x2 [$bb xMax]
        set y2 [$bb yMax]
        set box ""
        if {$y1 <= 1000} {
            set box [list $x1 $y1 $x2 [expr {$y1 + $depth - $inner}]]
        } elseif {$y2 >= $h - 1000} {
            set box [list $x1 [expr {$y2 - $depth + $inner}] $x2 $y2]
        } elseif {$x1 <= 1000} {
            set box [list $x1 $y1 [expr {$x1 + $depth - $inner}] $y2]
        } elseif {$x2 >= $w - 1000} {
            set box [list [expr {$x2 - $depth + $inner}] $y1 $x2 $y2]
        } else {
            continue
        }
        set region [list [expr {[lindex $box 0] / 1000.0}] \
                         [expr {[lindex $box 1] / 1000.0}] \
                         [expr {[lindex $box 2] / 1000.0}] \
                         [expr {[lindex $box 3] / 1000.0}]]
        foreach layer_name {met1 met2 met3 met4 met5} {
            set_global_routing_region_adjustment $region -layer $layer_name -adjustment 1.0
        }
        incr adjusted
    }
    puts "==> padframe: $adjusted 个 pad 的 die 边缘侧 GRT 容量降为 0"
}
# 从 Yosys 网表继承下来的常量网络（OpenROAD 命名为 zero_ / u_core/zero_ 等）
# 是空特殊网络：没有 pin、没有金属，但 sigtype 是 GROUND，会让 TritonRoute
# 以 DRT-0305 拒绝继续。这里只删除完全空的特殊网络，VDDIO/VDDC/VSS 以及任何带
# 引脚/走线的网络都不动。所有模式都用。
proc remove_empty_special_nets {} {
    set block [ord::get_db_block]
    foreach net [$block getNets] {
        set type [$net getSigType]
        if {$type eq "SIGNAL" || $type eq "CLOCK"} {
            continue
        }
        if {[llength [$net getBTerms]] != 0 || [llength [$net getITerms]] != 0 || [llength [$net getSWires]] != 0} {
            continue
        }
        puts "==> padframe: 删除空特殊网络 [$net getName]（$type）"
        odb::dbNet_destroy $net
    }
}
