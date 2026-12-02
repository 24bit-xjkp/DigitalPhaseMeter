# 库映射：默认整片 sky130 HD；硬宏模式下 PhaseMeter 在顶层转成 blackbox。
#
# 由 synth.ys 在 `synth -top ... -noabc` 之后用 `tcl asic/synth/map.tcl` 调用。
# 环境变量 DPM_PHASEDET_MACRO=1（配合 --phasedet-macro）时：
#   PhaseMeter 不做库映射，直接转成 blackbox，顶层其余逻辑用 HD 映射。宏本身
#   由 asic/synth/synth_macro.ys 单独综合成 HS 网表，顶层只在实例处留一个
#   端口壳（CLI 会另外写出 phase_meter_blackbox.v 供 OpenROAD 读取）。
# 默认模式整片使用 HD，包括 PhaseMeter。

set macro_mode 0
if {[info exists ::env(DPM_PHASEDET_MACRO)] && [string trim $::env(DPM_PHASEDET_MACRO)] eq "1"} {
    set macro_mode 1
}

# 综合固定用 ss_100C_1v60（慢 corner，最紧时序）
set HD_SYNTH_LIB build/asic/sky130_fd_sc_hd__ss_100C_1v60_synth.lib
set HD_CONSTR    asic/synth/abc.constr

# 当前综合顶层：普通流程是 DigitalPhaseMeterTop；--padframe 的 padframe+core
# 一起综合后顶层是 DigitalPhaseMeterPadFrame。ABC 分域脚本也按这个名字选择顶层。
set top_design DigitalPhaseMeterTop
if {[info exists ::env(DPM_PADFRAME)] && [string trim $::env(DPM_PADFRAME)] eq "1"} {
    set top_design DigitalPhaseMeterPadFrame
}

if {$macro_mode} {
    puts "==> PhaseMeter：HS 硬宏（顶层 HD，PhaseMeter 转 blackbox）"
} elseif {$top_design eq "DigitalPhaseMeterPadFrame"} {
    puts "==> 整片 sky130 HD（padframe + core 一起综合，顶层 $top_design）"
} else {
    puts "==> 整片 sky130 HD（含 PhaseMeter）"
}

# 硬宏模式：先把 PhaseMeter 转成 blackbox（保留端口、清掉内部逻辑），
# 顶层剩下的逻辑只按 HD 映射一次。
if {$macro_mode} {
    yosys "select PhaseMeter$*"
    yosys "blackbox"
    # 顶层可能是 DigitalPhaseMeterTop，也可能是 --padframe 的
    # DigitalPhaseMeterPadFrame（padframe + core 已展平）；两种模式都要把选择
    # 放回顶层，后续 clockgate/ABC 才只映射顶层 HD 逻辑。
    yosys "select $top_design"
}

# 自动时钟门控（ASIC 低功耗）：ICG 类型从 liberty 的
# clock_gating_integrated_cell 属性中选择，不需要手写 -pos/端口名。
# -min_net_size 2：只有 1 个存储位的 enable 组不插 ICG，由 dfflibmap 把 CE
# 折进 D 路径。
if {$macro_mode} {
    yosys "clockgate -liberty $HD_SYNTH_LIB -min_net_size 2"
} else {
    yosys "select -clear"
    yosys "clockgate -liberty $HD_SYNTH_LIB -min_net_size 2"
}

# 时序单元映射（异步复位/置位 + 扫描型 DFF）
if {$macro_mode} {
    yosys "dfflibmap -liberty $HD_SYNTH_LIB"
    yosys "read_liberty -lib $HD_SYNTH_LIB"
} else {
    yosys "select -clear"
    yosys "dfflibmap -liberty $HD_SYNTH_LIB"
    yosys "read_liberty -lib $HD_SYNTH_LIB"
}

# ABC：硬宏模式下 PhaseMeter 已经是 blackbox，只映射顶层（50MHz 域），
# 目标 20000ps；默认模式按模块边界分别指定目标周期，逻辑在 abc_targets.tcl。
# padframe 的顶层是 DigitalPhaseMeterPadFrame，同样只把 50MHz 顶层和 PhaseMeter
# 分开映射。
if {$macro_mode} {
    yosys "abc -liberty $HD_SYNTH_LIB -constr $HD_CONSTR -D 20000"
} else {
    yosys "tcl asic/synth/abc_targets.tcl"
}
yosys "select -clear"

# 常量接到 HD 的 conb_1（HI/LO），供 OpenROAD repair_tie_fanout 拆分扇出。
yosys "hilomap -singleton -hicell sky130_fd_sc_hd__conb_1 HI -locell sky130_fd_sc_hd__conb_1 LO"
yosys "select -clear"
