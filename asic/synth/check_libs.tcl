# 纯 HD 综合结果自检。由 synth.ys 在 rename 之后调用。
#
# 网表里只能出现 HD 单元；时钟门控必须确实发生；不能残留内部 FF/组合单元。
# 硬宏模式下 PhaseMeter 已转成 blackbox，顶层仍然是 HD，同样适用。

yosys "select -assert-any t:sky130_fd_sc_hd__df*"
yosys "select -assert-any t:sky130_fd_sc_hd__dlclkp_1"
yosys "select -assert-none t:sky130_fd_sc_hs__*"
yosys "select -assert-none t:\$dff t:\$dffe t:\$adff t:\$adffe t:\$aldff t:\$sdff"
yosys "select -assert-none t:\$_*"
