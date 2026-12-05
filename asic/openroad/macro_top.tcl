# 顶层（HD）+ PhaseMeter 硬宏（HS block）的 floorplan。
#
# 顶层网表里没有 HS 标准单元，只有一个 sky130 HS 实现的 PhaseMeter 宏
# （LEF CLASS BLOCK）。这里用 `initialize_floorplan` 建 unithd 行，然后决定宏位置：
#   1. 按“（HD 单元面积 + 宏 footprint）/ 利用率 + 宏四周通道”算 core 面积，
#      否则 initialize_floorplan 只按标准单元面积给宏留位置；
#   2. 建立 HD 的 0.46/0.34 轨道（宏内部用自己的 0.48/0.37 HS 网格）；
#   3. 用 Hier-RTLMP 自动摆放：默认 target_util 0.78 / 4um channel 得到 core
#      200um、die 204um；4um 是当前 PDN 下能收敛且无 PDN-0110 的点。宏模式
#      只保留这条 RMP 路径，不再提供手动摆放。
#
# 宏的电源引脚在 met5 上，顶层 pdn.tcl 用 macro grid 在宏边界/电源引脚上打孔
# 连接。
#
# 宏的 72 个信号 pin 分在右边（met3）和上边（met2），分别按 1.36um 和
# 1.38um 等距重排。RMP 的 snapper 在 x/y 各对齐一个 pin，两组 pin 会同时
# 落在顶层 HD 轨道上。摆放完成后 macro_top_check_pin_alignment 逐 pin
# 检查，不满足直接失败。

# 按 master 名找宏实例，避免依赖展平后的实例名（controller_phaseMeter）。
proc macro_top_instance {} {
    set block [ord::get_db_block]
    foreach inst [$block getInsts] {
        if {[[$inst getMaster] getName] eq $::MACRO_DESIGN} {
            return $inst
        }
    }
    error "顶层网表里没有 $::MACRO_DESIGN 宏实例"
}


# 顶层 met5 电源条带的偏移量（um，从 core 原点起算）。
#
# 顶层 met5 条带与宏的 met5 电源引脚都是 1.6um 宽、13.6um 交错排列，相位由
# 各自原点决定。默认偏移 13.6um 时两者中心只差 2.39um（边到边 0.79um）：宏的电源引脚靠
# MacroEdgeConnectionStraps 沿 met5 向东“长”到顶层 met4 条带上来连接，而这段
# 生长走线会落在离顶层 met5 条带 0.79um 的位置，被同层 1.6um 间距的
# obstruction 切掉，结果宏的 VSS 引脚一个都接不上（05_drt 的 check_power_grid
# 报 PSM-0069，PSM 的连通性从宏的孤立 met5 节点起步，于是整片都被判为不连通）。
#
# 把条带挪到相邻两个引脚的正中间（各偏 6.8um）后，生长走线两侧各有 5.2um
# 余量。引脚间距 13.6um 是宏 PDN 的固有节拍，6.8um 是该节拍下能取到的最大
# 间距，因此这里直接把相位算成“引脚中心 + 6.8um”，宏摆到哪里都成立。
proc macro_top_met5_offset {} {
    set block [ord::get_db_block]
    set inst [macro_top_instance]
    set core [$block getCoreArea]

    # 宏 met5 电源引脚在 master 坐标里的最小 y 中心（引脚按 13.6um 交错排列）
    set pin_y 0
    set first 1
    foreach mterm [[$inst getMaster] getMTerms] {
        set type [$mterm getSigType]
        if {$type ne "POWER" && $type ne "GROUND"} {
            continue
        }
        foreach mpin [$mterm getMPins] {
            foreach box [$mpin getGeometry] {
                if {[$box getTechLayer] eq "NULL"} {
                    continue
                }
                if {[[$box getTechLayer] getName] ne "met5"} {
                    continue
                }
                set center [expr {([$box yMin] + [$box yMax]) / 2}]
                if {$first || $center < $pin_y} {
                    set pin_y $center
                    set first 0
                }
            }
        }
    }
    if {$first} {
        error "宏 $::MACRO_DESIGN 没有 met5 电源引脚，无法计算顶层 met5 条带相位"
    }

    # 把 master 坐标里的引脚位置映射到摆放后的坐标（宏是正方形，
    # 对 y 做镜像的方向用 yMax 折算；旋转 90 度会把 y 映射到 x，不支持）。
    set bbox [$inst getBBox]
    switch -- [$inst getOrient] {
        R0 - MY {
            set pin_abs [expr {[$bbox yMin] + $pin_y}]
        }
        MX - R180 {
            set pin_abs [expr {[$bbox yMax] - $pin_y}]
        }
        default {
            error "宏方向 [$inst getOrient] 不支持 met5 条带相位计算（只支持 R0/MY/MX/R180）"
        }
    }
    # 条带中心 = core 原点 + offset + 13.6um * k；让最近的条带落在引脚中心
    # 两侧各 6.8um 处。offset 取 (13.6, 27.2) 区间，与平台默认 13.6 同一量级。
    set step 13600
    set gap 6800
    set offset [expr {($pin_abs - [$core yMin] + $gap) % $step}]
    if {$offset < 0} {
        set offset [expr {$offset + $step}]
    }
    set offset [expr {$offset + $step}]
    puts [format "==> 宏模式 met5 条带偏移：%.3fum（宏电源引脚中心 %.3fum，最近条带间距 %.1fum）" \
              [expr {$offset / 1000.0}] [expr {$pin_abs / 1000.0}] \
              [expr {($offset - ($pin_abs - [$core yMin])) / 1000.0}]]
    return [expr {$offset / 1000.0}]
}

# 顶层 met4 条带的偏移量（um，从 core 原点起算）。
#
# 宏的 met5 电源引脚是横跨整个宏宽度的长条，宏右侧边缘最近的一条顶层 met4
# 条纹负责把它接出去。顶层 met4 的 VDD/VSS 按半节距交错：VSS 中心 =
# core_xMin + offset + k*27.14，VDD 中心 = VSS + 13.57。如果宏右边缘正好落在
# 某条 VDD 条纹的内部（例如宏 footprint 从 108.4um 缩到 106.3um 后，右边缘
# 110.7um 落在 110.06..111.66um 的 VDD 条纹里），MacroEdgeConnectionStrap
# 只有 0.64um 的搭接宽度，放不下 1.6um 的 via，05_drt 的 check_power_grid
# 会报 PSM-0069。
#
# 这里不改宏的摆放，也不依赖具体 footprint：直接按宏右边缘反算 met4 相位，
# 让最近的一条 VDD 条纹整体位于宏右边缘外侧（西边留 0.05um），宏电源引脚
# 沿 met5 向东生长时能完整覆盖 1.6um 的条纹，via 自然放得下。offset 仍取
# [0, 27.14) 区间，顶层核心 PDN 的条带间距/覆盖率不变。
proc macro_top_met4_offset {} {
    set block [ord::get_db_block]
    set inst [macro_top_instance]
    set core [$block getCoreArea]
    set bbox [$inst getBBox]
    set edge [$bbox xMax]
    set core_x [$core xMin]

    # 与 pdn.tcl 的 met4 条带参数保持一致：pitch 27.14um、半节距 13.57um、
    # 条带宽度 1.6um；clearance 是宏边缘到 VDD 条纹西边缘的最小间距。
    set pitch 27140
    set half_pitch 13570
    set half_width 800
    set clearance 50
    set target [expr {$edge + $half_width + $clearance}]
    set offset [expr {($target - $core_x - $half_pitch) % $pitch}]
    if {$offset < 0} {
        set offset [expr {$offset + $pitch}]
    }
    puts [format "==> 宏模式 met4 条带偏移：%.3fum（宏右边缘 %.3fum，目标 VDD 条纹中心 %.3fum）" \
              [expr {$offset / 1000.0}] [expr {$edge / 1000.0}] [expr {$target / 1000.0}]]
    return [expr {$offset / 1000.0}]
}


# 顶层网表里宏实例的 bus 端口（io_response_bits_edgeCnt / phaseCnt）不会自动
# 连到 LEF 的逐位 pin（io_response_bits_edgeCnt[0] ...）：OpenROAD 对未定义模块
# 的实例按 LEF 建 iterm，但 Verilog 侧是 bus 端口，位映射需要自己补。这里按
# 网表里宏实例的端口连接（.port(net)）把每个 bit 连到 net[i]。
#
# 只影响硬宏模式；标量端口（clock/reset/io_request/...）由 OpenROAD 正常连上，
# 这个函数对已连接的 iterm 不做处理。
proc macro_connect_bus_pins {} {
    global NETLIST
    set block [ord::get_db_block]
    set inst ""
    foreach i [$block getInsts] {
        if {[[$i getMaster] getName] eq $::MACRO_DESIGN} {
            set inst $i
            break
        }
    }
    if {$inst eq ""} {
        error "顶层网表里没有 $::MACRO_DESIGN 宏实例"
    }
    set inst_name [$inst getName]

    # 从网表里截出宏实例的端口连接表：{port net}
    set fp [open $NETLIST r]
    set text [read $fp]
    close $fp
    set start [string first "$inst_name (" $text]
    if {$start < 0} {
        error "在 $NETLIST 里找不到宏实例 $inst_name 的端口连接"
    }
    set finish [string first "\n  );" $text $start]
    if {$finish < 0} {
        error "在 $NETLIST 里找不到宏实例 $inst_name 的结束括号"
    }
    set block_text [string range $text $start $finish]
    set port_net {}
    foreach {- port net} [regexp -all -inline {\.(\w+)\(([\w\[\]]+)\)} $block_text] {
        dict set port_net $port $net
    }
    if {[dict size $port_net] == 0} {
        error "没有解析到宏实例 $inst_name 的任何端口连接"
    }

    set connected 0
    set missing {}
    foreach it [$inst getITerms] {
        if {[$it getNet] ne "NULL"} {
            continue
        }
        # 电源/地引脚由 pdn.tcl 的 global_connect 处理，不在这里按信号连
        set sig [[$it getMTerm] getSigType]
        if {$sig eq "POWER" || $sig eq "GROUND"} {
            continue
        }
        set name [$it getName]
        set slash [string last "/" $name]
        set pin [string range $name [expr {$slash + 1}] end]
        if {[regexp {^(\w+)\[([0-9]+)\]$} $pin -> base bit]} {
            if {![dict exists $port_net $base]} {
                lappend missing $pin
                continue
            }
            set netname "[dict get $port_net $base]\[$bit\]"
        } else {
            if {![dict exists $port_net $pin]} {
                lappend missing $pin
                continue
            }
            set netname [dict get $port_net $pin]
        }
        set net [$block findNet $netname]
        if {$net eq "NULL"} {
            lappend missing "$pin->$netname"
            continue
        }
        odb::dbITerm_connect $it $net
        incr connected
    }
    if {[llength $missing] > 0} {
        error "宏实例 $inst_name 有 [llength $missing] 个引脚找不到对应 net：$missing"
    }
    puts "==> 宏实例 bus 引脚连接：$connected 个 iterm（netlist 里共 [dict size $port_net] 个端口）"
}

proc macro_top_floorplan {} {
    global MACRO_DESIGN
    set block [ord::get_db_block]

    # 统计标准单元面积（um²，不含宏）与宏 footprint
    set hd_area 0.0
    set macro_area 0.0
    set macro_inst ""
    set macro_w 0.0
    set macro_h 0.0
    foreach inst [$block getInsts] {
        set master [$inst getMaster]
        set area [expr {double([$master getWidth]) * double([$master getHeight]) / 1.0e6}]
        if {[$master getName] eq $MACRO_DESIGN} {
            set macro_inst $inst
            set macro_area $area
            set macro_w [expr {double([$master getWidth]) / 1000.0}]
            set macro_h [expr {double([$master getHeight]) / 1000.0}]
        } else {
            set hd_area [expr {$hd_area + $area}]
        }
    }
    if {$macro_inst eq ""} {
        error "顶层网表里没有 $MACRO_DESIGN 宏实例"
    }
    # 宏是 LEF 定义的 blackbox，bus 端口到逐位 pin 的连接要手动补；
    # RTLMP 需要这些连接关系来评估宏和标准单元的 affinity。
    macro_connect_bus_pins

    # 宏四周留 channel，供顶层布线进出引脚；再给 core 留 CORE_SPACE 边距。
    # 宏面积也计入利用率，避免只按 HD 面积算出的 core 在物理上不可行。
    # 默认 76 按当前网表（HD 单元面积 + 宏 footprint）取整得到 200um core
    # （die 204）；route 后利用率 71%、routability 0.8052，DRC/天线 0。
    set top_util [env_int DPM_MACRO_TOP_UTILIZATION 76]
    if {$top_util <= 0 || $top_util >= 100} {
        error "DPM_MACRO_TOP_UTILIZATION 必须在 (0,100)，收到 $top_util"
    }
    set util [expr {$top_util / 100.0}]
    set target [expr {($hd_area + $macro_area) / $util + 10.0 * ($macro_w + $macro_h) + 25.0}]
    set core_side [expr {ceil(sqrt($target) / 10.0) * 10.0}]
    set die_side [expr {$core_side + 2.0 * $::CORE_SPACE}]
    puts [format "==> 宏模式 floorplan：HD 单元面积 %.1fum²，宏 %.1f x %.1fum（%.1fum²），core %.1f x %.1fum，利用率目标 %.0f%%" \
              $hd_area $macro_w $macro_h $macro_area $core_side $core_side $top_util]

    initialize_floorplan -die_area [list 0 0 $die_side $die_side] \
                         -core_area [list $::CORE_SPACE $::CORE_SPACE \
                                          [expr {$die_side - $::CORE_SPACE}] \
                                          [expr {$die_side - $::CORE_SPACE}]] \
                         -site $::SITE
    # 轨道由调用方（01_floorplan.tcl）在三个 floorplan 分支之后统一建立。
    # 这里不要再 source tracks.tcl：重复 make_tracks 会为同一层加第二套
    # 完全相同的轨道，place_pins 因此得到两份坐标相同的 slot，匈牙利匹配
    # 把不同 pin 分到重复 slot，checkPinPlacement 报 PPL-0106/PPL-0107。
}

# 用 OpenROAD Hier-RTLMP 自动摆放宏。位置、朝向和 channel 全部由 RMP 决定；
# RMP 产生的宏 placement 是 LOCKED，并自带含 channel 的 soft blockage；这里
# 再补一个只覆盖宏本体的 hard blockage，避免 tapcell/filler 进入宏内部
# （soft blockage 的 halo 仍留给标准单元与布线）。
proc macro_top_place {} {
    global MACRO_DESIGN
    set block [ord::get_db_block]
    set inst [macro_top_instance]

    # RMP 的 target_util 是标准单元簇的目标利用率，不是最终整片利用率。
    # 本设计标准单元少、宏占比大，core 越小需要的 target_util 越高：
    # 200um core（默认）用 0.78 收敛（宏在 (4.4,5.1)，会有一条 MPL-0055
    # “把利用率调到 0.92”的提示，不是失败）；target_util 0.70 时虚拟利用率
    # 过高会报 MPL-0048。
    # 右侧/上侧 pin 布局下，200um core 时 14um channel 会因虚拟利用率
    # 过高报 MPL-0040；4um 可以收敛，且 PDN-0110 为 0。12/10/8/6um 虽能摆
    # 但分别出现 4/26/10/61 条 PDN-0110，2um 会报 PDN-0233。
    set target_util [env_float DPM_MACRO_TARGET_UTIL 0.78]
    # padframe 的 core 边界内有 2..6um 宽的 VDDC/VSS core ring；宏离边界
    # 4um 会压到 ring 上。padframe + 硬宏时默认 channel 加到 8um，普通宏
    # 模式仍用实测收敛的 4um。
    set default_channel 4.0
    if {$::PADFRAME} {
        set default_channel 8.0
    }
    set min_channel [env_float DPM_MACRO_MIN_CHANNEL $default_channel]
    if {$target_util <= 0.0 || $target_util >= 1.0} {
        error "DPM_MACRO_TARGET_UTIL 必须在 (0,1)，收到 $target_util"
    }
    if {$min_channel < 0.0} {
        error "DPM_MACRO_MIN_CHANNEL 必须 >= 0，收到 $min_channel"
    }
    set rmp_report [file join $::OR_BUILD rtlmp]
    file mkdir $rmp_report
    set macro_placement_tcl [file join $::OR_BUILD macro_placement.tcl]

    log_stage "RTLMP 自动摆放 PhaseMeter 宏（target_util ${target_util}，channel ${min_channel}um）"
    rtl_macro_placer -target_util $target_util \
                     -min_channel_size $min_channel \
                     -report_directory $rmp_report \
                     -write_macro_placement $macro_placement_tcl

    set bbox [$inst getBBox]
    set core [$block getCoreArea]
    if {[$bbox xMin] < [$core xMin] || [$bbox yMin] < [$core yMin] ||
        [$bbox xMax] > [$core xMax] || [$bbox yMax] > [$core yMax]} {
        error "RTLMP 把 $MACRO_DESIGN 摆到了 core 外：[$bbox xMin],[$bbox yMin] - [$bbox xMax],[$bbox yMax]"
    }

    # RMP 已自动生成 soft blockage；这里只补宏本体的 hard blockage。
    create_blockage -region [list [expr {[$bbox xMin] / 1000.0}] [expr {[$bbox yMin] / 1000.0}] \
                                    [expr {[$bbox xMax] / 1000.0}] [expr {[$bbox yMax] / 1000.0}]]
    puts [format "==> RTLMP 宏摆放：%s (%s) 于 (%.1f,%.1f)-(%.1f,%.1f)um" \
              [$inst getName] [$inst getPlacementStatus] \
              [expr {[$bbox xMin] / 1000.0}] [expr {[$bbox yMin] / 1000.0}] \
              [expr {[$bbox xMax] / 1000.0}] [expr {[$bbox yMax] / 1000.0}]]
    puts "==> RTLMP placement 文件：$macro_placement_tcl"
    macro_top_check_pin_alignment
}

# RMP 的 snapper 以“移动整个宏、让 pin 中心落到底层轨道”的方式对齐 pin；
# 它只能对齐同一层的同一偏移类。宏的右边 met3 pin 按 1.36um 等距、上边
# met2 pin 按 1.38um 等距，因此每层对齐一个 pin 后应当全部对齐。这里显式
# 检查 72 个信号 pin 的中心都在顶层 HD 对应层的轨道上，避免 MPL-0002 被忽略。
proc macro_top_check_pin_alignment {} {
    global MACRO_DESIGN
    set block [ord::get_db_block]
    set inst [macro_top_instance]
    set block_bbox [$inst getBBox]
    set met3_grid [$block findTrackGrid [[ord::get_db_tech] findLayer met3]]
    set met2_grid [$block findTrackGrid [[ord::get_db_tech] findLayer met2]]
    if {$met3_grid eq "NULL" || $met2_grid eq "NULL"} {
        error "顶层缺少 met3/met2 轨道，无法检查宏 pin 对齐"
    }
    set met3_tracks [$met3_grid getGridY]
    set met2_tracks [$met2_grid getGridX]
    set total 0
    set aligned 0
    set bad {}
    foreach it [$inst getITerms] {
        set sig [[$it getMTerm] getSigType]
        if {$sig eq "POWER" || $sig eq "GROUND"} {
            continue
        }
        incr total
        set bbox [$it getBBox]
        set cx [$bbox xCenter]
        set cy [$bbox yCenter]
        # 上边 pin 用 met2（VERTICAL，检查 x 轨道）；右边 pin 用 met3
        # （HORIZONTAL，检查 y 轨道）。阈值只需区分上边与右边两组。
        if {$cy > [$block_bbox yMax] - 2000} {
            if {[lsearch -exact -integer $met2_tracks $cx] >= 0} {
                incr aligned
            } else {
                lappend bad "[$it getName]@met2x=${cx}"
            }
        } else {
            if {[lsearch -exact -integer $met3_tracks $cy] >= 0} {
                incr aligned
            } else {
                lappend bad "[$it getName]@met3y=${cy}"
            }
        }
    }
    if {$total == 0} {
        error "宏 $MACRO_DESIGN 没有信号 iterm，无法检查 pin 对齐"
    }
    if {$aligned != $total} {
        error "宏 $MACRO_DESIGN 只有 $aligned/$total 个信号 pin 对齐顶层 HD 轨道：$bad"
    }
    puts "==> 宏信号 pin 对齐检查：$aligned/$total 个 pin 的中心在顶层 HD 对应层轨道上"
}

# 宏摆放自检：已锁定、在 core 内、且没有标准单元压在宏上。
proc macro_top_check_placement {} {
    global MACRO_DESIGN
    set inst [macro_top_instance]
    set block [ord::get_db_block]
    set bbox [$inst getBBox]
    set core [$block getCoreArea]
    set bad 0
    set status [$inst getPlacementStatus]
    if {$status ne "FIRM" && $status ne "LOCKED"} {
        puts "  宏实例 [$inst getName] 不是 FIRM/LOCKED（$status）"
        incr bad
    }
    if {[$bbox xMin] < [$core xMin] || [$bbox yMin] < [$core yMin] ||
        [$bbox xMax] > [$core xMax] || [$bbox yMax] > [$core yMax]} {
        puts "  宏实例 [$inst getName] 超出 core 区域"
        incr bad
    }
    foreach other [$block getInsts] {
        if {$other eq $inst} {
            continue
        }
        set ob [$other getBBox]
        if {[$ob xMin] < [$bbox xMax] && [$ob xMax] > [$bbox xMin] &&
            [$ob yMin] < [$bbox yMax] && [$ob yMax] > [$bbox yMin]} {
            puts "  标准单元 [$other getName] 与宏重叠"
            incr bad
        }
    }
    if {$bad > 0} {
        error "宏摆放检查失败（$bad 项）"
    }
    puts [format "==> 宏摆放检查通过：$MACRO_DESIGN %s 于 (%.1f,%.1f)，无单元重叠" \
              $status [expr {[$bbox xMin] / 1000.0}] [expr {[$bbox yMin] / 1000.0}]]
}
