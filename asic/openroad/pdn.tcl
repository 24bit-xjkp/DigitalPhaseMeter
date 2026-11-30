# sky130 HD 的电源网络（PDN）配置，取自 OpenROAD sky130hd 平台配置。
#
# 标准单元区域的供电网格：met1 follow-pin + met4 / met5 条带，met1-met4、
# met4-met5 之间打孔连接；硬宏模式下再加一个 macro grid（见文件末尾）。

add_global_connection -net {VDD} -inst_pattern {.*} -pin_pattern {^VDD$} -power
add_global_connection -net {VDD} -inst_pattern {.*} -pin_pattern {^VDDPE$}
add_global_connection -net {VDD} -inst_pattern {.*} -pin_pattern {^VDDCE$}
add_global_connection -net {VDD} -inst_pattern {.*} -pin_pattern {VPWR}
add_global_connection -net {VDD} -inst_pattern {.*} -pin_pattern {VPB}
add_global_connection -net {VSS} -inst_pattern {.*} -pin_pattern {^VSS$} -ground
add_global_connection -net {VSS} -inst_pattern {.*} -pin_pattern {^VSSE$}
add_global_connection -net {VSS} -inst_pattern {.*} -pin_pattern {VGND}
add_global_connection -net {VSS} -inst_pattern {.*} -pin_pattern {VNB}
global_connect

set_voltage_domain -name {CORE} -power {VDD} -ground {VSS}


define_pdn_grid -name {grid} -voltage_domains {CORE}
add_pdn_stripe -grid {grid} -layer {met1} -width {0.48} -pitch {5.44} -offset {0} -followpins
add_pdn_stripe -grid {grid} -layer {met4} -width {1.600} -pitch {27.140} -offset {13.570}
# 硬宏模式下 met5 条带的相位要让开宏的电源引脚（见 macro_top_met5_offset）：
# 引脚靠沿 met5 向东生长到 met4 条带的方式连接，条带必须离开引脚两侧各
# 6.8um 才有 1.6um 同层间距的余量。
set MET5_OFFSET 13.600
if {$::MACRO_MODE} {
    set MET5_OFFSET [macro_top_met5_offset]
}
add_pdn_stripe -grid {grid} -layer {met5} -width {1.600} -pitch {27.200} -offset $MET5_OFFSET
add_pdn_connect -grid {grid} -layers {met1 met4}
add_pdn_connect -grid {grid} -layers {met4 met5}

# 硬宏模式：在 PhaseMeter 宏边界上建一个 macro PDN grid。宏的 met5 电源引脚
# （write_abstract_lef 导出的 VDD/VSS）与顶层 met4/met5 条带不在同一位置，由
# pdngen 的 MacroEdgeConnectionStraps 把没打上孔的引脚沿 met5 长到最近的同网
# met4 条带上，因此这里只需要 met4-met5 的连接规则。
if {$::MACRO_MODE} {
    define_pdn_grid -name {macro_grid} -voltage_domains {CORE} -macro \
        -cells [list $::MACRO_DESIGN] -grid_over_boundary
    add_pdn_connect -grid {macro_grid} -layers {met4 met5}
}
