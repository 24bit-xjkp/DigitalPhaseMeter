# 库映射：PhaseMeter 在顶层转成 blackbox，顶层其余逻辑用 sky130 HD 映射。
#
# 由 synth.ys / synth_padframe.ys 在 `synth -top ... -noabc` 之后用
# `tcl asic/synth/map.tcl` 调用。PhaseMeter 本身由 asic/synth/synth_macro.ys
# 单独综合成 HS 网表，这里只在实例处留一个端口壳（CLI 会另外写出
# phase_meter_blackbox.v 供 OpenROAD 读取）；顶层可能被 padframe 包一层。

# 综合固定用 ss_100C_1v60（慢 corner，最紧时序）
set HD_SYNTH_LIB build/asic/sky130_fd_sc_hd__ss_100C_1v60_synth.lib
set HD_CONSTR    asic/synth/abc.constr

# 顶层 HD 的可选 ABC pass/脚本。硬宏用 DPM_ABC_PASS/DPM_ABC_SCRIPT，顶层用
# 单独的 DPM_TOP_ABC_PASS/DPM_TOP_ABC_SCRIPT，避免把 HS 脚本误用到 HD 逻辑。
set TOP_ABC_PASS abc
if {[info exists ::env(DPM_TOP_ABC_PASS)] && [string trim $::env(DPM_TOP_ABC_PASS)] ne ""} {
    set TOP_ABC_PASS [string trim $::env(DPM_TOP_ABC_PASS)]
}
if {[lsearch -exact {abc abc_new} $TOP_ABC_PASS] < 0} {
    error "DPM_TOP_ABC_PASS 必须是 abc 或 abc_new，收到 $TOP_ABC_PASS"
}
set TOP_ABC_SCRIPT ""
if {[info exists ::env(DPM_TOP_ABC_SCRIPT)] && [string trim $::env(DPM_TOP_ABC_SCRIPT)] ne ""} {
    set TOP_ABC_SCRIPT [string trim $::env(DPM_TOP_ABC_SCRIPT)]
}
set TOP_ABC_EXTRA_ARGS ""
if {$TOP_ABC_SCRIPT ne ""} {
    set TOP_ABC_EXTRA_ARGS " -script \"$TOP_ABC_SCRIPT\""
}

# 当前综合顶层：普通流程是 DigitalPhaseMeterTop；--padframe 的 padframe+core
# 一起综合后顶层是 DigitalPhaseMeterPadFrame。
set top_design DigitalPhaseMeterTop
if {[info exists ::env(DPM_PADFRAME)] && [string trim $::env(DPM_PADFRAME)] eq "1"} {
    set top_design DigitalPhaseMeterPadFrame
}

puts "==> PhaseMeter：HS 硬宏（顶层 HD，PhaseMeter 转 blackbox，顶层 $top_design）"

# 先把 PhaseMeter 转成 blackbox（保留端口、清掉内部逻辑），顶层剩下的逻辑
# 只按 HD 映射一次。
yosys "select PhaseMeter$*"
yosys "blackbox"
# 顶层可能是 DigitalPhaseMeterTop，也可能是 --padframe 的
# DigitalPhaseMeterPadFrame（padframe + core 已展平）；两种模式都要把选择
# 放回顶层，后续 clockgate/ABC 才只映射顶层 HD 逻辑。
yosys "select $top_design"

# 自动时钟门控（ASIC 低功耗）：ICG 类型从 liberty 的
# clock_gating_integrated_cell 属性中选择，不需要手写 -pos/端口名。
# -min_net_size 2：只有 1 个存储位的 enable 组不插 ICG，由 dfflibmap 把 CE
# 折进 D 路径。
yosys "clockgate -liberty $HD_SYNTH_LIB -min_net_size 2"

# 时序单元映射（异步复位/置位 + 扫描型 DFF）
yosys "dfflibmap -liberty $HD_SYNTH_LIB"
yosys "read_liberty -lib $HD_SYNTH_LIB"

# ABC：PhaseMeter 已经是 blackbox，只映射顶层（50MHz 域），目标 20000ps。
yosys "$TOP_ABC_PASS -liberty $HD_SYNTH_LIB -constr $HD_CONSTR -D 20000$TOP_ABC_EXTRA_ARGS"
yosys "select -clear"
# abc_new 可能留下 $auto$rtlil_bufnorm 节点；标准 abc 路径这一步是 no-op。
yosys "opt_clean"
yosys "select -clear"

# 常量接到 HD 的 conb_1（HI/LO），供 OpenROAD repair_tie_fanout 拆分扇出。
yosys "hilomap -singleton -hicell sky130_fd_sc_hd__conb_1 HI -locell sky130_fd_sc_hd__conb_1 LO"
yosys "select -clear"
