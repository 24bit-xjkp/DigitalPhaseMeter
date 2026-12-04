# DigitalPhaseMeterTop ASIC 流程公共配置（OpenROAD Tcl）
#
# 由 01_floorplan.tcl / 02_place.tcl / 03_cts.tcl / 04_grt.tcl / 05_drt.tcl /
# 06_report.tcl 依次 source。
# 04 是全局布线 + 布线前修复阶段（ORFS global_route），05 是详细布线阶段（ORFS
# detail_route），05 直接消费 04 写出的 guide，不再重新全局布线。
# 所有阶段都从仓库根执行，构建产物写到 build/asic/openroad/。

# ---------------------------------------------------------------------------
# 路径
# ---------------------------------------------------------------------------
set OR_DIR   [file normalize [file dirname [info script]]]
set ASIC_DIR [file normalize [file join $OR_DIR ..]]
set ROOT     [file normalize [file join $ASIC_DIR ..]]
set BUILD    [file join $ROOT build asic]
set OR_BUILD [file join $BUILD openroad]
file mkdir $OR_BUILD

# PDK 根目录：dpm-asic-flow 会导出 DPM_PDK，单独跑某个阶段时用下面的默认值
if {[info exists ::env(DPM_PDK)]} {
    set PDK $::env(DPM_PDK)
} else {
    set PDK /home/luo/skywater-pdk
}
set PDK_LIB [file join $PDK libraries sky130_fd_sc_hd latest]

set TECH_LEF [file join $BUILD sky130_fd_sc_hd.tlef]
set CELL_LEF [file join $BUILD sky130_fd_sc_hd_cells.lef]

# Padframe 模式（DPM_PADFRAME=1，由 `dpm-asic-flow --padframe` 导出）：综合顶层是
# Chisel 生成的 DigitalPhaseMeterPadFrame，11 个信号 pad 与 3 个电源/地 pad 分到
# die 的四边。padframe 与 core 在 Yosys 里一起综合，OpenROAD 直接读展开后的单层
# 网表；所有信号 pad 统一用 gpio_ovtv2（3.3V VDDIO + 1.8V VCCD 双电源，控制脚在
# met3），电源 pad 用 HVC 3.3V、LVC 1.8V 和 HVC 地。
set PADFRAME 0
if {[info exists ::env(DPM_PADFRAME)] && [string trim $::env(DPM_PADFRAME)] eq "1"} {
    set PADFRAME 1
}
set IO_PDK_LIB [file join $PDK libraries sky130_fd_io latest]
# top_power_hvc_wpadv2 在 vendor PDK 里只有 GDS/magic LEF、没有普通 LEF；
# dpm-asic-flow 会从 top_power_hvc_wpad.magic.lef 派生一份 CLASS PAD 的 LEF
# 写到 build/asic。
set IO_HVC_LEF [file join $BUILD sky130_fd_io__top_power_hvc_wpadv2.lef]
# OVTV2 的控制/OUT 引脚在原生 LEF 里是贯穿 pad 的长条；多个 pad 的控制脚同时
# 变成信号后，OpenROAD 26Q4 FlexPA 会触发 boost 几何 overlay 的排序断言。
# dpm-asic-flow 生成一份只把信号脚收成 1um patch 的派生 LEF 给 OpenROAD 布局
# 布线；GDS/DRC/LVS 仍用 PDK 原始 LEF/GDS。
set IO_OVTV2_LEF [file join $BUILD sky130_fd_io__top_gpio_ovtv2.lef]
set IO_LEFS [list \
    $IO_OVTV2_LEF \
    $IO_HVC_LEF \
    [file join $IO_PDK_LIB cells top_power_lvc_wpad sky130_fd_io__top_power_lvc_wpad.lef] \
    [file join $IO_PDK_LIB cells top_ground_hvc_wpad sky130_fd_io__top_ground_hvc_wpad.lef]]
set PADFRAME_TOP DigitalPhaseMeterPadFrame
# pad 环：14 个 pad 分到 die 的四边。每个 entry 是
#   {side name master width domain}
# side 取 south/north/east/west；domain 决定这个 pad 接哪些电源域：
#   io    = VDDIO(3.3V) + VDDC(1.8V) + VSS，所有 OVTV2 信号 pad 都是这个；
#   vddio = 只接 3.3V 域（HVC 电源 pad），vddc 只接 1.8V 域（LVC 电源 pad），
#   vss   只接地（HVC 地 pad）。
# 电源 pad 放在南、北两边；11 个信号 pad 按 3/4/2/2 分到南/北/东/西。
# 6um 间距让 pad 单元 GDS 在边界处伸出的 nwell/hvi/nsdm/m5 图形满足
# 1.27/0.7/0.38/1.6um 规则（140um 间距时这些图形只有 0.3um 间隔，会产生
# 75 条 KLayout DRC），同时给 pad 之间的电源 strap 留出空间。
set PAD_RING {
    {south u_pad_vss      sky130_fd_io__top_ground_hvc_wpad   75  vss}
    {south u_pad_vddio    sky130_fd_io__top_power_hvc_wpadv2  75  vddio}
    {south u_pad_ext_sig1 sky130_fd_io__top_gpio_ovtv2        140 io}
    {south u_pad_ext_sig2 sky130_fd_io__top_gpio_ovtv2        140 io}
    {south u_pad_clock    sky130_fd_io__top_gpio_ovtv2        140 io}
    {north u_pad_vddc     sky130_fd_io__top_power_lvc_wpad    75  vddc}
    {north u_pad_resetn   sky130_fd_io__top_gpio_ovtv2        140 io}
    {north u_pad_dsp_clock sky130_fd_io__top_gpio_ovtv2       140 io}
    {north u_pad_uart_rx  sky130_fd_io__top_gpio_ovtv2        140 io}
    {north u_pad_uart_tx  sky130_fd_io__top_gpio_ovtv2        140 io}
    {east  u_pad_int_sig1 sky130_fd_io__top_gpio_ovtv2        140 io}
    {east  u_pad_int_sig2 sky130_fd_io__top_gpio_ovtv2        140 io}
    {west  u_pad_src_locked sky130_fd_io__top_gpio_ovtv2      140 io}
    {west  u_pad_interrupt  sky130_fd_io__top_gpio_ovtv2      140 io}
}
set PAD_DEPTH 200.0
# pad 之间的间距（um）：必须 >= 6，见上面的 DRC 说明。
set PAD_GAP 6.0
# 南/北行两端到 die 边缘的余量。
set PAD_ROW_MARGIN 4.0
# 东/西行的第一/最后一个 pad 到相邻南/北行的间距：4um 时角上会出现
# dnwell.2；6um 才能让四个角干净。
set PAD_CORNER_GAP 20.0
# pad 区与 core 之间的空区（放 VDDIO 环、pad->core strap 和 core PDN 环）。
set PAD_CORE_GAP 40.0

# 硬宏模式（DPM_PHASEDET_MACRO=1，由 `dpm-asic-flow --phasedet-macro` 导出）：
# PhaseMeter 是一个独立的 HS block，顶层只读它的 LEF 抽象与接口 Liberty 模型，
# 不再读 HS 标准单元库、也不把 HS 单元摊进顶层。宏的构建产物由
# asic/openroad/macro/ 下的脚本生成。
set MACRO_MODE 0
if {[info exists ::env(DPM_PHASEDET_MACRO)] && [string trim $::env(DPM_PHASEDET_MACRO)] eq "1"} {
    set MACRO_MODE 1
}
set MACRO_LEF [file join $BUILD macro phase_meter_macro.lef]
# 宏的 ETM 按 corner 分别提取，顶层三个 scene 各用一份；这样宏接口的
# setup/hold 与 clock->output 弧带走对应 corner 的物理延迟。
set MACRO_LIB_SS [file join $BUILD macro phase_meter_macro_ss.lib]
set MACRO_LIB_TT [file join $BUILD macro phase_meter_macro_tt.lib]
set MACRO_LIB_FF [file join $BUILD macro phase_meter_macro_ff.lib]
set MACRO_LIBS [list $MACRO_LIB_SS $MACRO_LIB_TT $MACRO_LIB_FF]
set MACRO_DESIGN PhaseMeter

# ---------------------------------------------------------------------------
# MCMM：ss/tt/ff 三个 corner
# ---------------------------------------------------------------------------
# 三个 liberty 同时读入，ss/tt/ff 各建一个 scene。ss 是默认（优化主）场景，
# 也是 450MHz setup 的最慢 corner；tt/ff 覆盖 typical/fast 与 hold 检查。
# 三个 corner 的库由 `dpm-asic-flow synth` 调用 `dpm-prepare-pdk` 准备（默认全部三个）；
# 单独跑 OpenROAD 阶段时若缺库，下面有 file exists 检查给出明确错误。
# IO pad 的最小 Liberty 由 `dpm-prepare-pdk` 从 PDK 的 sky130_fd_io LEF 生成。
set IO_LIB [file join $BUILD sky130_fd_io_pads.lib]
set SS_LIB [file join $BUILD sky130_fd_sc_hd__ss_100C_1v60.lib]
set TT_LIB [file join $BUILD sky130_fd_sc_hd__tt_025C_1v80.lib]
set FF_LIB [file join $BUILD sky130_fd_sc_hd__ff_100C_1v95.lib]
# 顶层始终读 HD 库；硬宏模式再加宏的 ETM Liberty（按 corner 各一份），padframe 再加 OVTV2 pad
# 的最小 Liberty 模型（PAD->IN / OUT->PAD 组合弧，三个 corner 共用；电源 pad
# 没有时序弧，仍只从 LEF 链接）。padframe + 硬宏两种模式可以叠加，下面的
# 列表按需追加，不再二选一。
set SS_LIBS [list $SS_LIB]
set TT_LIBS [list $TT_LIB]
set FF_LIBS [list $FF_LIB]
set ALL_LIBS [list $SS_LIB $TT_LIB $FF_LIB]
if {$MACRO_MODE} {
    lappend SS_LIBS $MACRO_LIB_SS
    lappend TT_LIBS $MACRO_LIB_TT
    lappend FF_LIBS $MACRO_LIB_FF
    lappend ALL_LIBS {*}$MACRO_LIBS
}
if {$PADFRAME} {
    lappend SS_LIBS $IO_LIB
    lappend TT_LIBS $IO_LIB
    lappend FF_LIBS $IO_LIB
    lappend ALL_LIBS $IO_LIB
}
set MCMM_SCENES {ss tt ff}
set PRIMARY_SCENE ss
# 三个 scene 共用一个 SDC mode：约束只读一次，set_scene 切场景时都生效
set SDC_MODE dpm
set NETLIST  [file join $BUILD synth dpm_asic_synth.v]
# padframe 模式的顶层端口是 pad 的 PAD 引脚；IO pad 用 dpm-prepare-pdk 生成的
# build/asic/sky130_fd_io_pads.lib 最小 Liberty 模型，因此 SDC 把时钟和
# input/output delay 直接放在顶层 p_* 端口上。wrapper 里不再手插 clkbuf/buf，
# 时钟树和输入/输出修复交给 OpenROAD。
if {$PADFRAME} {
    set SDC [file join $ASIC_DIR synth dpm_asic_padframe.sdc]
} else {
    set SDC [file join $ASIC_DIR synth dpm_asic.sdc]
}

set FLOORPLAN_DB  [file join $OR_BUILD 01_floorplan.odb]
set FLOORPLAN_DEF [file join $OR_BUILD 01_floorplan.def]
set PLACE_DB      [file join $OR_BUILD 02_place.odb]
set CTS_DB        [file join $OR_BUILD 03_cts.odb]
set GRT_GUIDE     [file join $OR_BUILD 04_grt.guide]
set GRT_DB        [file join $OR_BUILD 04_grt.odb]
set DRC_RPT       [file join $OR_BUILD 05_drt_drc.rpt]
set MAZE_LOG      [file join $OR_BUILD 05_drt_maze.log]
set FINAL_DEF     [file join $OR_BUILD final.def]
set FINAL_DB      [file join $OR_BUILD final.odb]
set FINAL_NETLIST [file join $OR_BUILD final.v]
set FINAL_GDS     [file join $OR_BUILD dpm_asic.gds]

# ---------------------------------------------------------------------------
# 环境变量读取辅助：dpm-asic-flow 把命令行参数转成 DPM_*，单独跑 Tcl 阶段时
# 也可以直接 export。空字符串按未设置处理，避免误把空值传给 expr。
proc env_flag {name default} {
    if {![info exists ::env($name)] || [string trim $::env($name)] eq ""} {
        return $default
    }
    set text [string trim $::env($name)]
    if {![string is integer -strict $text] || ($text != 0 && $text != 1)} {
        error "$name 必须是 0 或 1，收到 $text"
    }
    return $text
}

proc env_int {name default} {
    if {![info exists ::env($name)] || [string trim $::env($name)] eq ""} {
        return $default
    }
    set text [string trim $::env($name)]
    if {![string is integer -strict $text]} {
        error "$name 必须是整数，收到 $text"
    }
    return $text
}

proc env_float {name default} {
    if {![info exists ::env($name)] || [string trim $::env($name)] eq ""} {
        return $default
    }
    set text [string trim $::env($name)]
    if {![string is double -strict $text]} {
        error "$name 必须是浮点数，收到 $text"
    }
    return $text
}

# ---------------------------------------------------------------------------
# 设计 / 工艺参数
# ---------------------------------------------------------------------------
set DESIGN      DigitalPhaseMeterTop
# 核心 1.8V 电源网络名。普通 HD/宏流程沿用 VDD；padframe 把 core 与 3.3V
# pad 域分开，core 用 VDDC，pad IO 域用 VDDIO。
set CORE_POWER VDD
if {$PADFRAME} {
    set DESIGN $PADFRAME_TOP
    set CORE_POWER VDDC
}
set SITE        unithd
# initialize_floorplan 的 -utilization 单位是百分比：60 即 0.6
set UTILIZATION 60
set CORE_SPACE  2.0

# IO 默认只摆左右两边：-hor_layers 的 pin 落在左右边（水平 pin），-ver_layers
# 的 pin 落在上下边（垂直 pin）；默认 IO_SIDES 只有 left/right，所以 pin 全在 met3。
set IO_HOR_LAYER met3
set IO_VER_LAYER met2
set IO_SIDES     {left right}

# 布局：目标密度略高于 floorplan 的 60%，给修复缓冲留一点空间
set PLACE_DENSITY 0.60
set SLEW_MARGIN   0.4
set CAP_MARGIN    0.3
set DETAIL_PAD    1

# 时序/功耗优化开关（默认开启 450MHz 收敛所用的 PnR 调优；需要关闭时逐项置 0 或用对应 CLI 的 --no-*）：
#   DPM_TIMING_DRIVEN_PLACE    global_placement -timing_driven（virtual CTS / 迭代 resynth 会隐含打开）
#   DPM_TIMING_DRIVEN_REPAIR   global_placement -timing_driven_repair_timing
#   DPM_VIRTUAL_CTS            global_placement -virtual_cts（默认 1）
#   DPM_VIRTUAL_CTS_MAX_SKEW   virtual CTS 最大插入延迟占周期比例（默认 0.05）
#   DPM_GRT_CRITICAL_NETS      global_route -critical_nets_percentage（默认 20，0 关闭）
#   DPM_USEFUL_SKEW            clock_tree_synthesis -useful_skew（默认 0）
#   DPM_REPAIR_SETUP_MARGIN    repair_timing -setup_margin（ns，默认 1.0）
#   DPM_REPAIR_HOLD_MARGIN     repair_timing -hold_margin（ns，默认 0.05）
#   DPM_GATE_CLONING           repair_timing 允许 gate cloning（默认 1）
#   DPM_PLACE_RESYNTH_ITERS    布局阶段迭代 resynth 次数（默认 2，0 关闭）
#   DPM_PLACE_RESYNTH_MODE     plain | anneal | genetic（默认 anneal）
#   DPM_PLACE_RESYNTH_TIMING_DRIVEN  增量布局 -timing_driven（默认 1）
set TIMING_DRIVEN_PLACE  [env_flag  DPM_TIMING_DRIVEN_PLACE 0]
set TIMING_DRIVEN_REPAIR [env_flag  DPM_TIMING_DRIVEN_REPAIR 0]
set VIRTUAL_CTS          [env_flag  DPM_VIRTUAL_CTS 1]
set VIRTUAL_CTS_MAX_SKEW [env_float DPM_VIRTUAL_CTS_MAX_SKEW 0.05]
set GRT_CRITICAL_NETS    [env_int   DPM_GRT_CRITICAL_NETS 20]
set GRT_CONGESTION_ITERS [env_int   DPM_GRT_CONGESTION_ITERS 100]
set USEFUL_SKEW          [env_flag  DPM_USEFUL_SKEW 0]
set REPAIR_SETUP_MARGIN  [env_float DPM_REPAIR_SETUP_MARGIN 1.0]
set REPAIR_HOLD_MARGIN   [env_float DPM_REPAIR_HOLD_MARGIN 0.05]
set ALLOW_GATE_CLONING   [env_flag  DPM_GATE_CLONING 1]

# 布局阶段的迭代重综合（默认 2 次）：初始全量布局 + detailed placement 之后，
# 重复 “resynth -> 增量 global_placement -> detailed_placement”。只对负 slack 的
# 目标频率有作用；slack 为正时 resynth 直接 no-op。
#   DPM_PLACE_RESYNTH_ITERS  迭代次数（默认 2，0 关闭）
#   DPM_PLACE_RESYNTH_MODE   plain | anneal | genetic（默认 anneal）
#   DPM_PLACE_RESYNTH_TIMING_DRIVEN  增量布局是否带 -timing_driven（默认 1）
#   DPM_RESYNTH_ITERS        每次 resynth 搜索的 ABC 脚本迭代数（默认 200）
#   DPM_RESYNTH_INITIAL_OPS  初始 ABC 脚本的操作数（默认 3）
#   DPM_RESYNTH_REVERT_AFTER 退火连续变差多少次后回退（默认 50）
#   DPM_RESYNTH_SEED         搜索随机种子（默认 1）
#   DPM_RESYNTH_TEMP         退火初始温度；不设则用最差端点的 required arrival time
#   DPM_RESYNTH_POPULATION_SIZE 遗传算法种群大小（默认 8）
set PLACE_RESYNTH_ITERS [env_int DPM_PLACE_RESYNTH_ITERS 2]
set PLACE_RESYNTH_MODE  [expr {[info exists ::env(DPM_PLACE_RESYNTH_MODE)] ? [string trim $::env(DPM_PLACE_RESYNTH_MODE)] : "anneal"}]
set PLACE_RESYNTH_TIMING_DRIVEN [env_flag DPM_PLACE_RESYNTH_TIMING_DRIVEN 1]
set RESYNTH_ITERS         [env_int DPM_RESYNTH_ITERS 200]
set RESYNTH_INITIAL_OPS   [env_int DPM_RESYNTH_INITIAL_OPS 3]
set RESYNTH_REVERT_AFTER  [env_int DPM_RESYNTH_REVERT_AFTER 50]
set RESYNTH_SEED          [env_int DPM_RESYNTH_SEED 1]
set RESYNTH_POPULATION_SIZE [env_int DPM_RESYNTH_POPULATION_SIZE 8]
set RESYNTH_TEMP ""
if {[info exists ::env(DPM_RESYNTH_TEMP)] && [string trim $::env(DPM_RESYNTH_TEMP)] ne ""} {
    set RESYNTH_TEMP [expr {double([string trim $::env(DPM_RESYNTH_TEMP)])}]
}

if {$GRT_CRITICAL_NETS < 0 || $GRT_CRITICAL_NETS > 100} {
    error "DPM_GRT_CRITICAL_NETS 必须在 0..100，收到 $GRT_CRITICAL_NETS"
}
if {$REPAIR_SETUP_MARGIN < 0.0} {
    error "DPM_REPAIR_SETUP_MARGIN 必须 >= 0，收到 $REPAIR_SETUP_MARGIN"
}
if {$REPAIR_HOLD_MARGIN < 0.0} {
    error "DPM_REPAIR_HOLD_MARGIN 必须 >= 0，收到 $REPAIR_HOLD_MARGIN"
}
if {$VIRTUAL_CTS_MAX_SKEW < 0.0 || $VIRTUAL_CTS_MAX_SKEW > 1.0} {
    error "DPM_VIRTUAL_CTS_MAX_SKEW 必须在 0..1，收到 $VIRTUAL_CTS_MAX_SKEW"
}
if {$PLACE_RESYNTH_ITERS < 0} {
    error "DPM_PLACE_RESYNTH_ITERS 必须 >= 0，收到 $PLACE_RESYNTH_ITERS"
}
if {$RESYNTH_ITERS <= 0} {
    error "DPM_RESYNTH_ITERS 必须 > 0，收到 $RESYNTH_ITERS"
}
if {$RESYNTH_INITIAL_OPS <= 0} {
    error "DPM_RESYNTH_INITIAL_OPS 必须 > 0，收到 $RESYNTH_INITIAL_OPS"
}
if {$RESYNTH_REVERT_AFTER < 0} {
    error "DPM_RESYNTH_REVERT_AFTER 必须 >= 0，收到 $RESYNTH_REVERT_AFTER"
}

# virtual CTS 与布局迭代 resynth 都只在 timing-driven 布局里生效；直接 export
# DPM_* 跑单个 Tcl 阶段时，这里补上隐含关系（dpm-asic-flow 导出的环境也做一次）。
if {$VIRTUAL_CTS || $PLACE_RESYNTH_ITERS > 0} {
    set TIMING_DRIVEN_PLACE 1
}
if {$RESYNTH_POPULATION_SIZE <= 0} {
    error "DPM_RESYNTH_POPULATION_SIZE 必须 > 0，收到 $RESYNTH_POPULATION_SIZE"
}
if {[lsearch -exact {plain anneal genetic} $PLACE_RESYNTH_MODE] < 0} {
    error "DPM_PLACE_RESYNTH_MODE 必须是 plain/anneal/genetic，收到 $PLACE_RESYNTH_MODE"
}
if {$VIRTUAL_CTS && !$TIMING_DRIVEN_PLACE} {
    puts "==> DPM_VIRTUAL_CTS=1 需要 timing-driven 布局，自动启用 DPM_TIMING_DRIVEN_PLACE"
    set TIMING_DRIVEN_PLACE 1
}

# 评估/调参用的环境变量覆盖（不设置时就是上面的交付默认值）：
#   DPM_UTILIZATION    floorplan 利用率百分比（60 即 0.6）
#   DPM_PLACE_DENSITY  global_placement -density（0.60）
#   DPM_SDC            替换默认 SDC（例如换 dspClock 周期的评估约束）
#   DPM_IO_SIDES       IO 摆放的边（空格或逗号分隔，例如 "top bottom"；
#                      check_pins.py 读同一个变量，两边必须一致）
if {[info exists ::env(DPM_UTILIZATION)]} {
    set UTILIZATION $::env(DPM_UTILIZATION)
}
if {[info exists ::env(DPM_PLACE_DENSITY)]} {
    set PLACE_DENSITY $::env(DPM_PLACE_DENSITY)
}
if {[info exists ::env(DPM_SDC)]} {
    set SDC $::env(DPM_SDC)
}
if {[info exists ::env(DPM_IO_SIDES)] && [string trim $::env(DPM_IO_SIDES)] ne ""} {
    set IO_SIDES [string map {, " "} [string trim $::env(DPM_IO_SIDES)]]
}
foreach side $::IO_SIDES {
    if {[lsearch -exact {top right bottom left} $side] < 0} {
        error "DPM_IO_SIDES 只接受 top/right/bottom/left，收到 $side"
    }
}

# 三个 corner 的 liberty 由 `dpm-prepare-pdk` 生成；缺失时给出明确提示，
# 避免跑完综合才发现 OpenROAD 找不到 tt/ff。
foreach lib $ALL_LIBS {
    if {![file exists $lib]} {
        error "缺少 MCMM 时序库 $lib。请先运行 `uv run dpm-asic-flow synth`，或直接运行 `uv run dpm-prepare-pdk` 生成三个 corner 的库。"
    }
}
if {$MACRO_MODE} {
    foreach path [concat [list $MACRO_LEF] $MACRO_LIBS] {
        if {![file exists $path]} {
            error "缺少 PhaseMeter 硬宏产物 $path。请先运行 `uv run dpm-asic-flow synth --phasedet-macro`（或 floorplan 阶段，它会自动构建宏）。"
        }
    }
}
if {![file exists $SDC]} {
    error "缺少 SDC：$SDC"
}

# 布线层与 RC
set SIGNAL_LAYERS met1-met5
set CLOCK_LAYERS  met3-met5

# 常用单元（顶层始终是 HD；PhaseMeter 的单元只在独立宏 block 里）
set TAPCELL_MASTER  sky130_fd_sc_hd__tapvpwrvgnd_1
set TAPCELL_DISTANCE 14
set TIE_LO  sky130_fd_sc_hd__conb_1/LO
set TIE_HI  sky130_fd_sc_hd__conb_1/HI
set DIODE_CELL      sky130_fd_sc_hd__diode_2
set FILLER_CELLS    sky130_fd_sc_hd__fill_*
# 写最终门级网表时去掉纯物理单元：它们只服务于制造/供电，不参与逻辑连接，
# 留在网表里会淹没真正的信号单元。天线二极管是真实器件（LVS 需要），保留。
set PHYSICAL_CELLS  [list $FILLER_CELLS $TAPCELL_MASTER]
set CTS_ROOT_BUF    sky130_fd_sc_hd__clkbuf_8
set CTS_BUF_LIST    {sky130_fd_sc_hd__clkbuf_4 sky130_fd_sc_hd__clkbuf_8 sky130_fd_sc_hd__clkbuf_16}
set CTS_CLUSTER_MAX_DIAMETER 100

set TIE_SEPARATION 5

# ---------------------------------------------------------------------------
# 通用设置
# ---------------------------------------------------------------------------
# 并行实验时用 DPM_THREADS 限制单次运行占用的核数；默认与交付基线一致用满 nproc。
set THREAD_COUNT [env_int DPM_THREADS 0]
if {$THREAD_COUNT <= 0} {
    set THREAD_COUNT [exec nproc]
}
if {$THREAD_COUNT < 1} {
    error "DPM_THREADS 必须 >= 1，收到 $THREAD_COUNT"
}
set_thread_count $THREAD_COUNT
# sta 的多线程在部分版本上不稳定，回归里固定单线程
sta::set_thread_count 1

# sky130 原始 LEF / liberty 已知的无害告警
suppress_message STA 1171
suppress_message ODB 0220
suppress_message DRT 0349

proc log_stage {message} {
    puts "\n========== $message =========="
}

# repair_timing 的公共选项：默认跳过 gate cloning（与交付基线一致），
# DPM_REPAIR_SETUP_MARGIN / DPM_REPAIR_HOLD_MARGIN 给 setup / hold 修复加正余量，
# 让修复在 slack 已经为正时仍继续优化（例如给最差路径留出互连/时钟余量）。
# hold margin 默认 0.05ns：450MHz 的 tt/ff hold 在 segmented-clear removal 路径上
# 只有 -2/-9ps；04 的 GRT 修复按 0 处理，05_drt 在详细布线前再做一次 hold 修复。
proc repair_timing_options {} {
    set opts {}
    if {!$::ALLOW_GATE_CLONING} {
        lappend opts -skip_gate_cloning
    }
    if {$::REPAIR_SETUP_MARGIN > 0.0} {
        lappend opts -setup_margin $::REPAIR_SETUP_MARGIN
    }
    if {$::REPAIR_HOLD_MARGIN > 0.0} {
        lappend opts -hold_margin $::REPAIR_HOLD_MARGIN
    }
    return $opts
}

# 时序驱动的全局布线选项。critical_nets_percentage > 0 时，GRT 会把最差 slack
# 的这部分 net 优先于拥塞优化；调用前需要先做一次 placement 寄生估计。
proc global_route_options {guide_file {verbose 0}} {
    set opts [list -guide_file $guide_file -congestion_iterations $::GRT_CONGESTION_ITERS]
    if {$::GRT_CRITICAL_NETS > 0} {
        lappend opts -critical_nets_percentage $::GRT_CRITICAL_NETS
    }
    if {$verbose} {
        lappend opts -verbose
    }
    return $opts
}

proc prepare_timing_driven_grt {} {
    if {$::GRT_CRITICAL_NETS > 0} {
        estimate_parasitics -placement
    }
}

# 读入 ss/tt/ff 三个 corner 的顶层 liberty（硬宏模式再加宏接口模型）。
# 注意：read_db 会建立/链接 STA 网络，之后再 read_liberty 会崩溃
# （OpenROAD 26Q4 实测 SIGSEGV），所以 02/03/04/05/06 阶段必须按
#
#     read_mcmm_liberty   ;# 先读库
#     read_db ...
#     define_mcmm_scenes  ;# 再读 SDC、建 scene
#
# 的顺序调用。
proc read_mcmm_liberty {} {
    foreach lib $::ALL_LIBS {
        read_liberty $lib
    }
    # 已知单元缺陷：sky130_fd_sc_hd__a2111oi_0 在本仓库的 PDK GDS 里有 magic
    # licon.8a 违规（open_pdks 已修订该单元版图；KLayout deck 不报这条规则）。
    # 综合库已把它去掉，这里再禁止 OpenROAD 的 sizing/repair 重新引入。
    if {[catch {set_dont_use [get_lib_cells sky130_fd_sc_hd__a2111oi_0]} err]} {
        puts "==> 提示：sky130_fd_sc_hd__a2111oi_0 不在已读 liberty 中，跳过 dont_use（$err）"
    }
}

# 建 ss/tt/ff 三个 scene 并读 SDC。
# 三个 scene 共用同一个 SDC mode：read_sdc -mode 只写一次，set_scene 切场景后
# 时钟/输入输出延迟/异步时钟组等约束在三个 scene 上都生效。每个 scene 使用
# 该 corner 的顶层 HD 库（硬宏模式再加宏接口模型）。
proc define_mcmm_scenes {} {
    read_sdc -mode $::SDC_MODE $::SDC
    define_scene ss -liberty $::SS_LIBS -mode $::SDC_MODE
    define_scene tt -liberty $::TT_LIBS -mode $::SDC_MODE
    define_scene ff -liberty $::FF_LIBS -mode $::SDC_MODE
    set_scene $::PRIMARY_SCENE
}

# 单场景 WNS/TNS。report_worst_slack / report_tns 在 MCMM 下给的是全场景最差值，
# 需要逐场景数值时用 OpenSTA 带 -scene 的接口。
proc scene_slack {scene min_max} {
    return [sta::worst_slack -scene $scene -$min_max]
}

proc scene_tns {scene min_max} {
    return [sta::total_negative_slack -scene $scene -$min_max]
}

proc set_sky130_wire_rc {} {
    source [file join $::ASIC_DIR openroad rc.tcl]
    set_wire_rc -signal -layer met2
    set_wire_rc -clock -layer met5
}

proc set_sky130_routing_layers {} {
    set_routing_layers -signal $::SIGNAL_LAYERS -clock $::CLOCK_LAYERS
    # 硬宏占掉 core 一角后剩余 L 形区域更紧，40% adjustment 会让 GRT 报
    # GRT-0116 拥塞；宏模式降到 0.2。
    # padframe 的 pad 行占掉 die 底部、core 上方还有大片空白，但信号从 pad 到
    # core 的扇入区较窄；降低 adjustment 给全局布线更多 met1-met5 容量。
    if {$::PADFRAME} {
        set adjustment 0.2
    } elseif {$::MACRO_MODE} {
        set adjustment 0.2
    } else {
        set adjustment 0.4
    }
    foreach layer {met1 met2 met3 met4 met5} {
        set_global_routing_layer_adjustment $layer $adjustment
    }
}

# 把顶层端口按名字顺序平均分成 |IO_SIDES| 组，分别约束到 IO_SIDES 指定的边。
# 不这样约束时 place_pins 会把所有 pin 压到一两条边上，达不到按边分配的效果。
proc place_io_pins {} {
    set ports {}
    foreach port [get_ports *] {
        lappend ports [get_property $port full_name]
    }
    set count [llength $ports]
    if {$count == 0} {
        error "place_io_pins: 设计没有端口"
    }
    set side_count [llength $::IO_SIDES]
    if {$side_count == 0} {
        error "place_io_pins: IO_SIDES 为空"
    }
    set per_side [expr {int(ceil(double($count) / $side_count))}]
    set side_index 0
    foreach side $::IO_SIDES {
        set lo [expr {$side_index * $per_side}]
        set hi [expr {min(($side_index + 1) * $per_side - 1, $count - 1)}]
        incr side_index
        if {$lo > $count - 1} {
            break
        }
        set group [lrange $ports $lo $hi]
        set_io_pin_constraint -pin_names $group -region ${side}:*
        puts "  IO $side: [llength $group] pins"
    }
    place_pins -hor_layers $::IO_HOR_LAYER \
               -ver_layers $::IO_VER_LAYER \
               -corner_avoidance 1.0
}

proc report_drc_file {} {
    if {![file exists $::DRC_RPT]} {
        return
    }
    set stream [open $::DRC_RPT r]
    set text [read $stream]
    close $stream
    if {[string trim $text] eq ""} {
        puts "详细布线 DRC：0 条（报告为空）"
    } else {
        puts "详细布线 DRC：报告 $::DRC_RPT 非空，请检查"
    }
}

proc report_stage {name} {
    log_stage "$name 结果"
    report_design_area
    puts "MCMM 各场景 WNS/TNS（ns）："
    foreach scene $::MCMM_SCENES {
        puts [format "  %-3s setup_wns %8.3f hold_wns %8.3f setup_tns %8.3f hold_tns %8.3f" \
                  $scene \
                  [scene_slack $scene max] [scene_slack $scene min] \
                  [scene_tns $scene max] [scene_tns $scene min]]
    }
    set_scene $::PRIMARY_SCENE
}

# 对 ss/tt/ff 分别报告 setup/hold 路径：summary 格式给出 startpoint/endpoint/slack。
# 06_report 从 final DB 重新读回后使用；另外对主场景再打一份完整路径。
proc report_mcmm_timing {} {
    log_stage "MCMM 时序：ss/tt/ff 的 setup/hold"
    foreach scene $::MCMM_SCENES {
        puts [format "\n--- scene %s: setup WNS %+.3f ns, hold WNS %+.3f ns ---" \
                  $scene [scene_slack $scene max] [scene_slack $scene min]]
        puts "setup paths:"
        report_checks -path_delay max -scenes $scene -format summary -digits 3
        puts "hold paths:"
        report_checks -path_delay min -scenes $scene -format summary -digits 3
    }
    set_scene $::PRIMARY_SCENE
}

# report_power 在 MCMM 下必须显式给 -scene，逐场景输出（leakage 随 corner 变化）。
proc report_mcmm_power {} {
    log_stage "MCMM 各场景功耗"
    foreach scene $::MCMM_SCENES {
        puts "\n--- scene $scene ---"
        report_power -scene $scene
    }
    set_scene $::PRIMARY_SCENE
}

