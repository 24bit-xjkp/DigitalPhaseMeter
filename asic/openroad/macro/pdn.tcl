# PhaseMeter 硬宏的电源网络（sky130 HS）
#
# 与 OpenROAD-flow-scripts 的 sky130hs 平台一致：
#   met1 follow-pin（pitch 6.66 = 2 行）+ met4 / met5 条带；
#   met5 同时作为宏的电源引脚层（-pins {met5}），
#   顶层 PDN 的 macro grid 在这些引脚上打孔连接。
#
# 注意：全局连接的模式要同时覆盖 HS 单元的 VPWR/VGND/VPB/VNB 与
# 顶层可能出现的 VDD/VSS 别名。

add_global_connection -net {VDD} -inst_pattern {.*} -pin_pattern {^VPWR$} -power
add_global_connection -net {VDD} -inst_pattern {.*} -pin_pattern {^VPB$}
add_global_connection -net {VSS} -inst_pattern {.*} -pin_pattern {^VGND$} -ground
add_global_connection -net {VSS} -inst_pattern {.*} -pin_pattern {^VNB$}
global_connect

set_voltage_domain -name {CORE} -power {VDD} -ground {VSS}

define_pdn_grid -name {grid} -voltage_domains {CORE} -pins {met5}
add_pdn_stripe -grid {grid} -layer {met1} -width {0.48} -pitch {6.66} -offset {0} -followpins
add_pdn_stripe -grid {grid} -layer {met4} -width {1.600} -pitch {27.140} -offset {13.570}
# met5 条带同时是宏对外的电源引脚，必须一直铺到 die 边界：顶层 pdn.tcl 的
# macro grid 用 MacroEdgeConnectionStraps 把没打上孔的引脚沿自身长度方向“长”
# 出去接顶层的 met4 条带，而它只在“宏外侧留得最少”的那一端生长。引脚两端
# 都顶到 die 边界时两端都是出口，才会选到有顶层条带的那一侧（东侧）。
# 默认只铺到 core 边界（die 内缩 0.2um），东端仍差 0.4um 才到 die，生长方向
# 被固定成西侧——西侧紧贴 core 边界，没有任何可接的条带。这里补足 0.4um，
# 让两端都顶到 die 边界。
add_pdn_stripe -grid {grid} -layer {met5} -width {1.600} -pitch {27.200} -offset {13.600} -extend_by {0.4}
add_pdn_connect -grid {grid} -layers {met1 met4}
add_pdn_connect -grid {grid} -layers {met4 met5}
