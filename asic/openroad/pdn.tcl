# sky130 HD 的电源网络（PDN）配置，取自 OpenROAD sky130hd 平台配置。
#
# 标准单元区域的供电网格：met1 follow-pin + met4 / met5 条带，met1-met4、
# met4-met5 之间打孔连接；硬宏模式下再加一个 macro grid（见文件末尾）。

add_global_connection -net $CORE_POWER -inst_pattern {.*} -pin_pattern {^VDD$} -power
add_global_connection -net $CORE_POWER -inst_pattern {.*} -pin_pattern {^VDDPE$}
add_global_connection -net $CORE_POWER -inst_pattern {.*} -pin_pattern {^VDDCE$}
add_global_connection -net $CORE_POWER -inst_pattern {.*} -pin_pattern {VPWR}
add_global_connection -net $CORE_POWER -inst_pattern {.*} -pin_pattern {VPB}
add_global_connection -net {VSS} -inst_pattern {.*} -pin_pattern {^VSS$} -ground
add_global_connection -net {VSS} -inst_pattern {.*} -pin_pattern {^VSSE$}
add_global_connection -net {VSS} -inst_pattern {.*} -pin_pattern {VGND}
add_global_connection -net {VSS} -inst_pattern {.*} -pin_pattern {VNB}
if {$PADFRAME} {
    padframe_global_connect
}
global_connect
if {$PADFRAME} {
    # 让首尾相接的 pad 信号/电源总线按版图接触关系互连（AMUXBUS/ESD 等）。
    connect_by_abutment
}

set_voltage_domain -name {CORE} -power $CORE_POWER -ground {VSS}


define_pdn_grid -name {grid} -voltage_domains {CORE}
add_pdn_stripe -grid {grid} -layer {met1} -width {0.48} -pitch {5.44} -offset {0} -followpins
# met4 条带的 VDD/VSS 按半节距交错；硬宏模式下按宏右边缘反算相位，保证宏的
# met5 电源引脚与最近一条同网 met4 条纹有完整的 1.6um 搭接，不依赖宏 footprint。
set MET4_OFFSET [macro_top_met4_offset]
add_pdn_stripe -grid {grid} -layer {met4} -width {1.600} -pitch {27.140} -offset $MET4_OFFSET
# 硬宏模式下 met5 条带的相位要让开宏的电源引脚（见 macro_top_met5_offset）：
# 引脚靠沿 met5 向东生长到 met4 条带的方式连接，条带必须离开引脚两侧各
# 6.8um 才有 1.6um 同层间距的余量。
set MET5_OFFSET [macro_top_met5_offset]
add_pdn_stripe -grid {grid} -layer {met5} -width {1.600} -pitch {27.200} -offset $MET5_OFFSET
add_pdn_connect -grid {grid} -layers {met1 met4}
add_pdn_connect -grid {grid} -layers {met4 met5}
if {$PADFRAME} {
    # padframe 模式下核心在 pad 行上方；这个环给核心供电。-connect_to_pads
    # 只连正好对上的 pad 电源引脚；电源 pad 到 core ring 的横向 strap、以及
    # ring 到 core met4 stripe 的桥都由 padframe.tcl 的
    # padframe_pad_to_core_straps 显式补（pdngen 不会跨过 ring 与 stripe 的间隙）。
    add_pdn_ring -grid {grid} -layers {met4 met5} -widths {1.6 1.6} \
                 -spacings {1.6 1.6} -core_offsets {2 2 2 2} \
                 -connect_to_pads -connect_to_pad_layers {met4 met5}
}

# 在 PhaseMeter 宏边界上建一个 macro PDN grid。宏的 met5 电源引脚
# （write_abstract_lef 导出的 VDD/VSS）与顶层 met4/met5 条带不在同一位置，由
# pdngen 的 MacroEdgeConnectionStraps 把没打上孔的引脚沿 met5 长到最近的同网
# met4 条带上，因此这里只需要 met4-met5 的连接规则。
define_pdn_grid -name {macro_grid} -voltage_domains {CORE} -macro \
    -cells [list $::MACRO_DESIGN] -grid_over_boundary
add_pdn_connect -grid {macro_grid} -layers {met4 met5}
