# PhaseMeter 硬宏（sky130 HS）物理流程的公共配置（OpenROAD Tcl）
#
# 由 asic/openroad/macro/ 下的 01_floorplan.tcl / 02_place.tcl /
# 03_cts.tcl / 04_grt.tcl / 05_drt.tcl / 06_report.tcl 依次 source（每个阶段
# 都是独立 OpenROAD 进程）。所有阶段都从仓库根执行，产物写到
# build/asic/macro/。
#
# 这个 block 与整片实现完全分离：
#   * 只有 sky130 HS 单元，site 是 unit（0.48 x 3.33um），轨道用 HS 的
#     0.48 / 0.37 / 0.74 / 0.96 / 3.33 网格；
#   * 宏的时钟端口名是 clock（PhaseMeter 的隐式时钟），频点与整片 dspClock
#     相同（DPM_DSP_FREQ_MHZ）；
#   * 宏导出 LEF 抽象、门级网表、GDS 与接口 Liberty 模型，供整片 HD 流程以
#     blackbox 方式例化。

set OR_DIR   [file normalize [file dirname [info script]]]
set ASIC_DIR [file normalize [file join $OR_DIR .. ..]]
set ROOT     [file normalize [file join $ASIC_DIR ..]]
set BUILD    [file join $ROOT build asic]
set MACRO_BUILD [file join $BUILD macro]
file mkdir $MACRO_BUILD

if {[info exists ::env(DPM_PDK)] && [string trim $::env(DPM_PDK)] ne ""} {
    set PDK $::env(DPM_PDK)
} else {
    set PDK /home/luo/skywater-pdk
}

# HS 技术 LEF 用 PDK 里的原始文件（含层/孔定义）；单元 LEF 用 dpm-prepare-pdk
# 摘出的 unit/unitdbl site 版本，与整片流程共用同一份文件。
set HS_TECH_LEF [file join $PDK libraries sky130_fd_sc_hs latest tech sky130_fd_sc_hs.tlef]
set HS_CELL_LEF [file join $BUILD sky130_fd_sc_hs_cells.lef]

set HS_SS_LIB [file join $BUILD sky130_fd_sc_hs__ss_100C_1v60.lib]
set HS_TT_LIB [file join $BUILD sky130_fd_sc_hs__tt_025C_1v80.lib]
set HS_FF_LIB [file join $BUILD sky130_fd_sc_hs__ff_100C_1v95.lib]

set DESIGN   PhaseMeter
set NETLIST  [file join $BUILD macro phase_meter_synth.v]
set SDC      [file join $ASIC_DIR synth phase_meter_macro.sdc]
set SITE     unit

set FLOORPLAN_DEF [file join $MACRO_BUILD macro_01_floorplan.def]
set FLOORPLAN_DB  [file join $MACRO_BUILD macro_01_floorplan.odb]
set PLACE_DB      [file join $MACRO_BUILD macro_02_place.odb]
set CTS_DB        [file join $MACRO_BUILD macro_03_cts.odb]
set GRT_DB        [file join $MACRO_BUILD macro_04_grt.odb]
set FINAL_DEF     [file join $MACRO_BUILD phase_meter_macro.def]
set FINAL_DB      [file join $MACRO_BUILD phase_meter_macro.odb]
set FINAL_NETLIST [file join $MACRO_BUILD phase_meter_macro.v]
set MACRO_LEF     [file join $MACRO_BUILD phase_meter_macro.lef]
set MACRO_LIB     [file join $MACRO_BUILD phase_meter_macro.lib]

set DETAIL_ROUTE_DRC [file join $MACRO_BUILD macro_drc.rpt]
set GLOBAL_ROUTE_GUIDE [file join $MACRO_BUILD macro_route.guide]

# 宏内标准单元 / 时钟树 / 填充
set TAPCELL_MASTER  sky130_fd_sc_hs__tapvpwrvgnd_1
set TAPCELL_DISTANCE 14
set FILLER_CELLS    sky130_fd_sc_hs__fill_*
set DIODE_CELL      sky130_fd_sc_hs__diode_2
set CTS_ROOT_BUF    sky130_fd_sc_hs__clkbuf_8
set CTS_BUF_LIST    {sky130_fd_sc_hs__clkbuf_4 sky130_fd_sc_hs__clkbuf_8 sky130_fd_sc_hs__clkbuf_16}
set TIE_LO          sky130_fd_sc_hs__conb_1/LO
set TIE_HI          sky130_fd_sc_hs__conb_1/HI
set TIE_SEPARATION  5

set SIGNAL_LAYERS met1-met5
set CLOCK_LAYERS  met3-met5

# 宏规模与布局：默认 60% 利用率、布局密度 0.58。接口时序约定见
# asic/synth/phase_meter_macro.sdc（所有接口异步，宏内只签核寄存器到寄存器）。
#
# 675MHz 扫描（宏 block 单独跑，ABC 目标 1.7x 周期）：50% -> footprint 118.7um /
# ss WNS +0.095ns / 8018um²；60% -> 108.4um / +0.115ns / 8010um²；
# 65% -> 104.9um / +0.084ns；70% -> 101.1um / +0.068ns。60% 是 footprint、
# 面积与 ss setup（≥0.1ns 的签核目标）同时成立的点，因此作为默认。
#
# 更小的 footprint（65%/70%）暂不采用：宏 block 自身能收敛，但 ss setup 掉到
# +0.084/+0.068ns，低于 0.1ns 的签核目标；而且顶层 core 尺寸与 RMP 的
# target_util 要重新调一遍。顶层的宏 PDN 相位由 macro_top_met5_offset 按宏的
# 实际位置实时计算，不依赖具体 footprint。
#
# 密度 0.55/0.58 得到相同布局（placer 会自行调整目标密度），0.62/0.66 变差，
# 因此保持 0.58。正 slack 时布局后 resynth 会直接 no-op。
set MACRO_UTILIZATION 60
set MACRO_DENSITY     0.58

# 布局阶段迭代 resynth（与整片流程共用 DPM_PLACE_RESYNTH_* 环境变量）：
# 初始布局 + repair_design 之后、CTS 之前执行，负 slack 时替换关键路径上的
# 逻辑 cloud，再用增量 global_placement 只摆放新单元。宏只有一个 ss 场景。
set PRIMARY_SCENE ss

proc macro_env_text {name default} {
    if {![info exists ::env($name)] || [string trim $::env($name)] eq ""} {
        return $default
    }
    return [string trim $::env($name)]
}

proc macro_env_int {name default} {
    if {![info exists ::env($name)] || [string trim $::env($name)] eq ""} {
        return $default
    }
    set text [string trim $::env($name)]
    if {![string is integer -strict $text]} {
        error "$name 必须是整数，收到 $text"
    }
    return $text
}

proc macro_env_float {name default} {
    if {![info exists ::env($name)] || [string trim $::env($name)] eq ""} {
        return $default
    }
    set text [string trim $::env($name)]
    if {![string is double -strict $text]} {
        error "$name 必须是浮点数，收到 $text"
    }
    return $text
}

set MACRO_UTILIZATION [macro_env_int DPM_MACRO_UTILIZATION $MACRO_UTILIZATION]
set MACRO_DENSITY [macro_env_float DPM_MACRO_DENSITY $MACRO_DENSITY]

# PnR 调优开关：默认值与交付基线一致，实验时用 DPM_MACRO_* 覆盖。
#   * DPM_MACRO_USEFUL_SKEW：CTS 用 useful skew 借时序（默认为 0，与整片流程的
#     DPM_USEFUL_SKEW 分开，因为宏只有一个时钟域、可直接受益）；
#   * DPM_MACRO_VIRTUAL_CTS：布局时建虚拟时钟树，用估计 clock latency 做时序
#     驱动布局（默认为 0，保持基线）；
#   * DPM_MACRO_REPAIR_SETUP_MARGIN / REPAIR_HOLD_MARGIN：repair_timing 的正
#     余量（默认 0.2 / 0，与基线一致）；
#   * DPM_MACRO_GRT_CRITICAL_NETS：global_route -critical_nets_percentage；
#   * DPM_MACRO_CTS_ROOT_BUF / CTS_BUF_LIST：时钟树驱动器集合。
set MACRO_USEFUL_SKEW [macro_env_int DPM_MACRO_USEFUL_SKEW 0]
set MACRO_VIRTUAL_CTS [macro_env_int DPM_MACRO_VIRTUAL_CTS 0]
set MACRO_VIRTUAL_CTS_MAX_SKEW [macro_env_float DPM_MACRO_VIRTUAL_CTS_MAX_SKEW 0.05]
set MACRO_CTS_CLUSTER_DIAMETER [macro_env_int DPM_MACRO_CTS_CLUSTER_DIAMETER 0]
set MACRO_REPAIR_SETUP_MARGIN [macro_env_float DPM_MACRO_REPAIR_SETUP_MARGIN 0.2]
set MACRO_REPAIR_HOLD_MARGIN [macro_env_float DPM_MACRO_REPAIR_HOLD_MARGIN 0.0]
set MACRO_GRT_CRITICAL_NETS [macro_env_int DPM_MACRO_GRT_CRITICAL_NETS 0]
set MACRO_CTS_ROOT_BUF [macro_env_text DPM_MACRO_CTS_ROOT_BUF $CTS_ROOT_BUF]
set MACRO_CTS_BUF_LIST [macro_env_text DPM_MACRO_CTS_BUF_LIST $CTS_BUF_LIST]

set MACRO_PLACE_RESYNTH_ITERS [macro_env_int DPM_PLACE_RESYNTH_ITERS 2]
set MACRO_PLACE_RESYNTH_TIMING_DRIVEN [macro_env_int DPM_PLACE_RESYNTH_TIMING_DRIVEN 1]
set MACRO_PLACE_RESYNTH_MODE [macro_env_text DPM_PLACE_RESYNTH_MODE anneal]
set MACRO_RESYNTH_ITERS [macro_env_int DPM_RESYNTH_ITERS 200]
set MACRO_RESYNTH_INITIAL_OPS [macro_env_int DPM_RESYNTH_INITIAL_OPS 3]
set MACRO_RESYNTH_REVERT_AFTER [macro_env_int DPM_RESYNTH_REVERT_AFTER 50]
set MACRO_RESYNTH_SEED [macro_env_int DPM_RESYNTH_SEED 1]
set MACRO_RESYNTH_POPULATION_SIZE [macro_env_int DPM_RESYNTH_POPULATION_SIZE 8]
set MACRO_RESYNTH_TEMP ""
if {[info exists ::env(DPM_RESYNTH_TEMP)] && [string trim $::env(DPM_RESYNTH_TEMP)] ne ""} {
    set MACRO_RESYNTH_TEMP [macro_env_float DPM_RESYNTH_TEMP 0.0]
    if {$MACRO_RESYNTH_TEMP <= 0.0} {
        error "DPM_RESYNTH_TEMP 必须 > 0，收到 $MACRO_RESYNTH_TEMP"
    }
}
if {$MACRO_UTILIZATION <= 0 || $MACRO_UTILIZATION >= 100} {
    error "DPM_MACRO_UTILIZATION 必须在 (0,100)，收到 $MACRO_UTILIZATION"
}
if {$MACRO_DENSITY <= 0.0 || $MACRO_DENSITY > 1.0} {
    error "DPM_MACRO_DENSITY 必须在 (0,1]，收到 $MACRO_DENSITY"
}
if {$MACRO_PLACE_RESYNTH_ITERS < 0} {
    error "DPM_PLACE_RESYNTH_ITERS 必须 >= 0，收到 $MACRO_PLACE_RESYNTH_ITERS"
}
if {[lsearch -exact {plain anneal genetic} $MACRO_PLACE_RESYNTH_MODE] < 0} {
    error "DPM_PLACE_RESYNTH_MODE 必须是 plain/anneal/genetic，收到 $MACRO_PLACE_RESYNTH_MODE"
}
if {$MACRO_RESYNTH_ITERS <= 0} {
    error "DPM_RESYNTH_ITERS 必须 > 0，收到 $MACRO_RESYNTH_ITERS"
}
if {$MACRO_RESYNTH_INITIAL_OPS <= 0} {
    error "DPM_RESYNTH_INITIAL_OPS 必须 > 0，收到 $MACRO_RESYNTH_INITIAL_OPS"
}
if {$MACRO_RESYNTH_REVERT_AFTER < 0} {
    error "DPM_RESYNTH_REVERT_AFTER 必须 >= 0，收到 $MACRO_RESYNTH_REVERT_AFTER"
}
if {$MACRO_RESYNTH_POPULATION_SIZE <= 0} {
    error "DPM_RESYNTH_POPULATION_SIZE 必须 > 0，收到 $MACRO_RESYNTH_POPULATION_SIZE"
}
if {$MACRO_USEFUL_SKEW != 0 && $MACRO_USEFUL_SKEW != 1} {
    error "DPM_MACRO_USEFUL_SKEW 必须是 0 或 1，收到 $MACRO_USEFUL_SKEW"
}
if {$MACRO_VIRTUAL_CTS != 0 && $MACRO_VIRTUAL_CTS != 1} {
    error "DPM_MACRO_VIRTUAL_CTS 必须是 0 或 1，收到 $MACRO_VIRTUAL_CTS"
}
if {$MACRO_VIRTUAL_CTS_MAX_SKEW < 0.0 || $MACRO_VIRTUAL_CTS_MAX_SKEW > 1.0} {
    error "DPM_MACRO_VIRTUAL_CTS_MAX_SKEW 必须在 0..1，收到 $MACRO_VIRTUAL_CTS_MAX_SKEW"
}
if {$MACRO_CTS_CLUSTER_DIAMETER < 0} {
    error "DPM_MACRO_CTS_CLUSTER_DIAMETER 必须 >= 0，收到 $MACRO_CTS_CLUSTER_DIAMETER"
}
if {$MACRO_REPAIR_SETUP_MARGIN < 0.0} {
    error "DPM_MACRO_REPAIR_SETUP_MARGIN 必须 >= 0，收到 $MACRO_REPAIR_SETUP_MARGIN"
}
if {$MACRO_REPAIR_HOLD_MARGIN < 0.0} {
    error "DPM_MACRO_REPAIR_HOLD_MARGIN 必须 >= 0，收到 $MACRO_REPAIR_HOLD_MARGIN"
}
if {$MACRO_GRT_CRITICAL_NETS < 0 || $MACRO_GRT_CRITICAL_NETS > 100} {
    error "DPM_MACRO_GRT_CRITICAL_NETS 必须在 0..100，收到 $MACRO_GRT_CRITICAL_NETS"
}

foreach path [list $HS_TECH_LEF $HS_CELL_LEF $HS_SS_LIB $HS_TT_LIB $HS_FF_LIB $NETLIST $SDC] {
    if {![file exists $path]} {
        error "缺少 $path。请先运行 `uv run dpm-asic-flow synth --phasedet-macro` 准备宏网表与 PDK 派生文件。"
    }
}

set THREAD_COUNT [macro_env_int DPM_THREADS 0]
if {$THREAD_COUNT <= 0} {
    set THREAD_COUNT [exec nproc]
}
set_thread_count $THREAD_COUNT
sta::set_thread_count 1

suppress_message STA 1171
suppress_message ODB 0220
suppress_message DRT 0349

proc log_stage {message} {
    puts "\n========== $message =========="
}

# repair_timing 的公共选项：setup/hold 正余量只在 >0 时传，0 表示按工具默认
# 修复到 0 slack（基线行为）。
proc macro_repair_timing_options {} {
    set opts {}
    if {$::MACRO_REPAIR_SETUP_MARGIN > 0.0} {
        lappend opts -setup_margin $::MACRO_REPAIR_SETUP_MARGIN
    }
    if {$::MACRO_REPAIR_HOLD_MARGIN > 0.0} {
        lappend opts -hold_margin $::MACRO_REPAIR_HOLD_MARGIN
    }
    return $opts
}

# global_route 选项：critical_nets_percentage > 0 时把最差 slack 的 net 优先于
# 拥塞优化布，需要先有 placement 寄生估计（调用方负责）。
proc macro_global_route_options {} {
    set opts [list -guide_file $::GLOBAL_ROUTE_GUIDE -congestion_iterations 100]
    if {$::MACRO_GRT_CRITICAL_NETS > 0} {
        lappend opts -critical_nets_percentage $::MACRO_GRT_CRITICAL_NETS
    }
    return $opts
}

proc read_macro_lefs {} {
    read_lef $::HS_TECH_LEF
    read_lef $::HS_CELL_LEF
}

# 顺序固定：先读 liberty 再 read_db（OpenROAD 26Q4 在 read_db 之后读 liberty
# 会崩溃，整片流程也遵循同一顺序）。
proc read_macro_liberty {} {
    read_liberty $::HS_SS_LIB
    read_liberty $::HS_TT_LIB
    read_liberty $::HS_FF_LIB
}

proc define_macro_scenes {} {
    read_sdc -mode macro $::SDC
    define_scene ss -liberty $::HS_SS_LIB -mode macro
    define_scene tt -liberty $::HS_TT_LIB -mode macro
    define_scene ff -liberty $::HS_FF_LIB -mode macro
    set_scene ss
}

proc scene_slack {scene min_max} {
    return [sta::worst_slack -scene $scene -$min_max]
}

proc scene_tns {scene min_max} {
    return [sta::total_negative_slack -scene $scene -$min_max]
}

proc set_macro_wire_rc {} {
    source [file join $::ASIC_DIR openroad rc.tcl]
    set_wire_rc -signal -layer met2
    set_wire_rc -clock -layer met5
}

proc set_macro_routing_layers {} {
    set_routing_layers -signal $::SIGNAL_LAYERS -clock $::CLOCK_LAYERS
    foreach layer {met1 met2 met3 met4 met5} {
        set_global_routing_layer_adjustment $layer 0.2
    }
}

proc make_hs_tracks {} {
    # sky130 HS 的轨道网格（与 OpenROAD-flow-scripts 的 sky130hs 平台一致）：
    # li1 0.48、met1 0.37、met2 0.48、met3 0.74、met4 0.96、met5 3.33。
    make_tracks li1  -x_offset 0.24  -x_pitch 0.48  -y_offset 0.185 -y_pitch 0.37
    make_tracks met1 -x_offset 0.185 -x_pitch 0.37  -y_offset 0.185 -y_pitch 0.37
    make_tracks met2 -x_offset 0.24  -x_pitch 0.48  -y_offset 0.24  -y_pitch 0.48
    make_tracks met3 -x_offset 0.37  -x_pitch 0.74  -y_offset 0.37  -y_pitch 0.74
    make_tracks met4 -x_offset 0.48  -x_pitch 0.96  -y_offset 0.48  -y_pitch 0.96
    make_tracks met5 -x_offset 1.85  -x_pitch 3.33  -y_offset 1.85  -y_pitch 3.33
}

# 阶段 2 只定义 ss 场景，报告前把阶段场景列表收窄到实际存在的 scene。
set MACRO_STAGE_SCENES {ss tt ff}

proc report_macro_stage {name} {
    log_stage "$name 结果"
    report_design_area
    puts "MCMM 各场景 WNS/TNS（ns）："
    foreach scene $::MACRO_STAGE_SCENES {
        puts [format "  %-3s setup_wns %8.3f hold_wns %8.3f setup_tns %8.3f hold_tns %8.3f" \
                  $scene [scene_slack $scene max] [scene_slack $scene min] \
                  [scene_tns $scene max] [scene_tns $scene min]]
    }
    set_scene ss
}

# ---------------------------------------------------------------------------
# 硬宏的接口 Liberty 模型
# ---------------------------------------------------------------------------
# PhaseMeter 的所有输入先进入同步链/边沿检测的第一级触发器，输出在整片里由
# 50MHz 域握手采样：宏的接口全部是异步跨域，因此模型只描述引脚（方向、电容、
# 时钟属性、面积），不含 setup/hold 或 clk->q 时序弧。宏内部的 dspClock 时序在
# 宏自己的流程里签核（见 06_report.tcl 的 MCMM 报告），整片 STA 只需要看到这个
# block 的物理/负载信息。
#
# 引脚名逐位给出（io_response_bits_edgeCnt[0] ...），与 LEF 抽象和顶层网表的
# bus bit 名一致；Liberty 允许用带引号的 ID 表示这类名字。
proc write_macro_liberty {} {
    set block [ord::get_db_block]
    set die [$block getDieArea]
    set area [expr {double([$die xMax] - [$die xMin]) * double([$die yMax] - [$die yMin]) / 1000000.0}]
    set fp [open $::MACRO_LIB w]
    puts $fp "/* PhaseMeter sky130 HS 硬宏的接口模型（由 asic/openroad/macro/05_drt.tcl 生成）。"
    puts $fp " * 只用于整片 STA/面积统计：宏接口全部是异步跨域，模型不含时序弧；"
    puts $fp " * 宏内部 dspClock 时序在宏自己的流程里签核。 */"
    puts $fp "library (phase_meter_macro) {"
    puts $fp "  delay_model : table_lookup ;"
    puts $fp "  time_unit : \"1ns\" ;"
    puts $fp "  voltage_unit : \"1V\" ;"
    puts $fp "  current_unit : \"1mA\" ;"
    puts $fp "  capacitive_load_unit (1,pF) ;"
    puts $fp "  leakage_power_unit : \"1nW\" ;"
    puts $fp "  default_max_transition : 0.5 ;"
    # 32 位计数结果按 bus 描述，Liberty 会展开成 io_response_bits_edgeCnt[0..31]，
    # 与 LEF 抽象和顶层 DEF 的 bus bit 名一致（逐位 pin 名与 LEF 链接不上）。
    puts $fp "  type (bus32) { base_type : array ; data_type : bit ; bit_width : 32 ; bit_from : 31 ; bit_to : 0 ; downto : true ; }"
    puts $fp "  cell (PhaseMeter) {"
    puts $fp [format "    area : %.3f ;" $area]
    set pins {}
    foreach bt [$block getBTerms] {
        set name [$bt getName]
        set io [$bt getIoType]
        if {$io ne "INPUT" && $io ne "OUTPUT" && $io ne "INOUT"} {
            continue
        }
        lappend pins [list $name [string tolower $io]]
    }
    set buses {}
    set scalars {}
    foreach pin $pins {
        lassign $pin name dir
        if {[regexp {^(.+)\[([0-9]+)\]$} $name -> base bit]} {
            if {![dict exists $buses $base]} {
                dict set buses $base [list $dir [list]]
            }
            set entry [dict get $buses $base]
            dict set buses $base [list [lindex $entry 0] [linsert [lindex $entry 1] end [list $bit $dir]]]
        } else {
            lappend scalars $pin
        }
    }
    dict for {base entry} $buses {
        set dir [lindex $entry 0]
        puts $fp "    bus ($base) {"
        puts $fp "      bus_type : bus32 ;"
        puts $fp "      direction : $dir ;"
        puts $fp "    }"
    }
    foreach pin $scalars {
        lassign $pin name dir
        puts $fp "    pin ($name) {"
        puts $fp "      direction : $dir ;"
        if {$dir eq "input"} {
            puts $fp "      capacitance : 0.01 ;"
        }
        if {$name eq "clock"} {
            puts $fp "      clock : true ;"
        }
        puts $fp "    }"
    }
    puts $fp "  }"
    puts $fp "}"
    close $fp
    puts "宏接口 Liberty 模型：$::MACRO_LIB（面积 [format %.1f $area]um²）"
}
