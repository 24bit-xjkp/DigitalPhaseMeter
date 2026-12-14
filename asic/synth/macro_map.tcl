# PhaseMeter 硬宏的 sky130 HS 映射（clockgate / dfflibmap / ABC / hilomap）。
#
# 由 asic/synth/synth_macro.ys 在 `synth -top PhaseMeter -noabc` 之后调用。
# 环境变量：
#   DPM_DSP_FREQ_MHZ  dspClock 频率（MHz，默认 450），与整片 SDC 同一套取整规则。
#
# 这里只允许 HS 单元出现在宏网表里；混进 HD 单元会让宏的 unit 行/0.48-0.37
# 轨道网格失效，物理实现阶段会直接报错，所以脚本最后做一次自检。
#
# 注意：Yosys 内置 Tcl 解释器只提供 `yosys <command>` 转发，Yosys 命令本身
# （select/clockgate/...）不能直接当 Tcl 命令调用。

set DSP_FREQ_MHZ 450
if {[info exists ::env(DPM_DSP_FREQ_MHZ)] && [string trim $::env(DPM_DSP_FREQ_MHZ)] ne ""} {
    set DSP_FREQ_MHZ [string trim $::env(DPM_DSP_FREQ_MHZ)]
}
if {![string is double -strict $DSP_FREQ_MHZ] || $DSP_FREQ_MHZ <= 0.0} {
    error "DPM_DSP_FREQ_MHZ 必须是正数（单位 MHz），收到 $DSP_FREQ_MHZ"
}
set DSP_PERIOD_PS [expr {round(1000000.0 / $DSP_FREQ_MHZ)}]

# ABC 目标延迟：基线的做法是直接用 dspClock 周期（DSP_PERIOD_PS）。宏流程在
# ABC 之前已经用 dfflibmap 把 FF 映射成 liberty 单元，ABC 因此看不到寄存器
# 边界（日志里的 “No matching clock domain found”），-D 只约束 PI→PO 路径，
# 真正签核的寄存器到寄存器路径由 OpenROAD 的 repair_timing 负责。把目标放宽到
# 周期的 1.7 倍（DPM_MACRO_ABC_TARGET_SCALE）会让 ABC 少做 upsizing、多做
# dnsize；675MHz 实测单元面积 -1.7%、路由后 WNS +14ps（见 asic/README.md）。
set ABC_TARGET_SCALE 1.7
if {[info exists ::env(DPM_MACRO_ABC_TARGET_SCALE)] && [string trim $::env(DPM_MACRO_ABC_TARGET_SCALE)] ne ""} {
    set ABC_TARGET_SCALE [string trim $::env(DPM_MACRO_ABC_TARGET_SCALE)]
}
if {![string is double -strict $ABC_TARGET_SCALE] || $ABC_TARGET_SCALE <= 0.0} {
    error "DPM_MACRO_ABC_TARGET_SCALE 必须是正数，收到 $ABC_TARGET_SCALE"
}
set ABC_D_PS [expr {round($DSP_PERIOD_PS * $ABC_TARGET_SCALE)}]

set HS_SYNTH_LIB build/asic/sky130_fd_sc_hs__ss_100C_1v60_synth.lib
set HS_CONSTR    asic/synth/abc_macro.constr

# 可选：用外部搜索得到的 ABC 脚本替换默认脚本。
#   DPM_ABC_PASS=abc      -> 标准 abc pass，脚本用 BLIF/ABC 命令（strash; ...; map）
#   DPM_ABC_PASS=abc_new  -> GIA/ABC9 前端，脚本用 GIA 命令（&st; &syn2; ...; &if ...）
# DPM_ABC_SCRIPT 为空时保持原来的 Yosys 默认 ABC 脚本，兼容既有流程。
set ABC_PASS abc
if {[info exists ::env(DPM_ABC_PASS)] && [string trim $::env(DPM_ABC_PASS)] ne ""} {
    set ABC_PASS [string trim $::env(DPM_ABC_PASS)]
}
if {[lsearch -exact {abc abc_new} $ABC_PASS] < 0} {
    error "DPM_ABC_PASS 必须是 abc 或 abc_new，收到 $ABC_PASS"
}
set ABC_SCRIPT ""
if {[info exists ::env(DPM_ABC_SCRIPT)] && [string trim $::env(DPM_ABC_SCRIPT)] ne ""} {
    set ABC_SCRIPT [string trim $::env(DPM_ABC_SCRIPT)]
}
set ABC_EXTRA_ARGS ""
if {$ABC_SCRIPT ne ""} {
    # 文件名可能含空格；`+...` 是 Yosys 的内联 ABC 命令行形式（分号分隔
    # 命令、逗号替换为空格），两种形式都要用双引号保护后交给 Yosys。
    set ABC_EXTRA_ARGS " -script \"$ABC_SCRIPT\""
}
puts "==> PhaseMeter 硬宏：HS 库，dspClock ${DSP_FREQ_MHZ}MHz（${DSP_PERIOD_PS}ps）-> ABC -D ${ABC_D_PS}ps（${ABC_TARGET_SCALE}x）"

yosys "select -clear"
# 自动时钟门控（与整片流程相同的策略：单存储位的 enable 组不插 ICG）。
yosys "clockgate -liberty $HS_SYNTH_LIB -min_net_size 2"

# 时序单元映射（异步复位/置位 + 扫描型 DFF）。
yosys "dfflibmap -liberty $HS_SYNTH_LIB"
yosys "read_liberty -lib $HS_SYNTH_LIB"

# 组合逻辑映射；-D 用上面按比例放大的目标。默认仍走标准 abc；搜索器可以
# 通过 DPM_ABC_PASS/DPM_ABC_SCRIPT 换成 abc_new + GIA 脚本。
yosys "$ABC_PASS -liberty $HS_SYNTH_LIB -constr $HS_CONSTR -D $ABC_D_PS$ABC_EXTRA_ARGS"
yosys "select -clear"

# abc_new（GIA/ABC9 前端）会在网表里留下 $auto$rtlil_bufnorm 之类的内部
# 缓冲节点，由 opt_clean 折掉；标准 abc 路径这一步是 no-op。
yosys "opt_clean"
yosys "select -clear"

# 常量接到 HS 的 conb_1（HI/LO），宏内部不出现 HD 单元。
yosys "hilomap -singleton -hicell sky130_fd_sc_hs__conb_1 HI -locell sky130_fd_sc_hs__conb_1 LO"

# 自检：宏网表里不能残留 HD 单元或未映射的内部单元。
yosys "select -assert-none t:sky130_fd_sc_hd__*"
yosys "select -assert-none t:\$*"
yosys "select -assert-none t:\$_*"
yosys "select -clear"
