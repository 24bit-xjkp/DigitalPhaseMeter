# 按模块边界给顶层和 PhaseMeter 分别设置 ABC 目标延迟。
#
# 由 map.tcl 通过 Yosys 内置的 `tcl` 命令调用。Yosys 原生的 .ys 语法没有环境
# 变量读取/替换，这里用内置 Tcl 直接读环境变量，避免 Python 生成脚本：
#   * DPM_DSP_FREQ_MHZ 决定 PhaseMeter 的 ABC -D（周期按整数 ps 取整，与
#     asic/synth/dpm_asic.sdc 的 round(1e6 / f) 使用同一规则）；
#   * 顶层和 PhaseMeter 都映射到 sky130 HD。
#
# 顶层只包含 50MHz 的 clock 域和 PhaseMeter 边界之外的逻辑，映射到 sky130 HD，
# 目标固定 20000ps。

set DSP_FREQ_MHZ 450
if {[info exists ::env(DPM_DSP_FREQ_MHZ)] && [string trim $::env(DPM_DSP_FREQ_MHZ)] ne ""} {
    set DSP_FREQ_MHZ [string trim $::env(DPM_DSP_FREQ_MHZ)]
}
if {![string is double -strict $DSP_FREQ_MHZ] || $DSP_FREQ_MHZ <= 0.0} {
    error "DPM_DSP_FREQ_MHZ 必须是正数（单位 MHz），收到 $DSP_FREQ_MHZ"
}
set DSP_PERIOD_PS [expr {round(1000000.0 / $DSP_FREQ_MHZ)}]

set HD_LIB    build/asic/sky130_fd_sc_hd__ss_100C_1v60_synth.lib
set HD_CONSTR asic/synth/abc.constr

# 普通流程的顶层是 DigitalPhaseMeterTop；--padframe 把 padframe 和 core 一起
# 综合后，顶层变为 DigitalPhaseMeterPadFrame，但 50MHz 逻辑仍然在顶层。
set TOP_DESIGN DigitalPhaseMeterTop
if {[info exists ::env(DPM_PADFRAME)] && [string trim $::env(DPM_PADFRAME)] eq "1"} {
    set TOP_DESIGN DigitalPhaseMeterPadFrame
}

puts "==> dspClock ${DSP_FREQ_MHZ}MHz -> PhaseMeter(HD) ABC -D ${DSP_PERIOD_PS}ps; top=$TOP_DESIGN"

# 不要加 -dress：ABC 的 dress 按等价性转移名字，但在 Yosys 0.71+128 / ABC 1.01
# 上会把 -liberty 映射后的 .gate 网络改写成 LUT/SOP 逻辑网络（Yosys 读回 $lut），
# 最终网表只剩 FF 单元和 assign 表达式，无法交给 OpenROAD。可读性靠 synth.ys 里的
# flatten -separator / rename -wire / rename -unescape 解决。

# select 不带 -add/-del 时会替换当前选择，两个模块各跑一次 abc。
yosys "select $TOP_DESIGN"
yosys "abc -liberty $HD_LIB -constr $HD_CONSTR -D 20000"
yosys {select PhaseMeter$*}
yosys "abc -liberty $HD_LIB -constr $HD_CONSTR -D $DSP_PERIOD_PS"
