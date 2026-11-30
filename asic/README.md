# ASIC 实现（Yosys + OpenROAD，sky130 HD，PhaseMeter 可做 HS 硬宏）

本目录把 Chisel 显式生成的 ASIC 变体 `DigitalPhaseMeterTopA` 从 SystemVerilog 做到
sky130 的 **routed DEF / ODB**，并可选用 KLayout 合并出 GDS。它是与 FPGA（Vivado）
流程并列的一条独立实现路径，不改动 `src/` 的 RTL。

两条交付路径：

* **450MHz / 整片 sky130 HD**（不带开关的默认路径）：`uv run dpm-asic-flow all`；
* **675MHz / PhaseMeter HS 硬宏 + 顶层 HD**：`uv run dpm-asic-flow all --phasedet-macro`。
  这是 675MHz 的默认流程，开关名保留 `--phasedet-macro`（`--no-phasedet-macro`
  回到纯 HD）。默认参数：宏利用率 60%（footprint 108.4um）、顶层 core 190um /
  die 194um、RMP `target_util` 0.78、宏 ABC 1.7× 周期；宏 ss setup **+0.115ns**、
  顶层 DRC/天线 0、`PDN-0110` 0。

`--phasedet-macro` 把 PhaseMeter 做成独立的 sky130 HS hard macro，顶层保持 HD，
通过 macro LEF 抽象与接口 Liberty 例化。宏和顶层各自用自己的行/轨道网格，两个
block 的详细布线、DRC 与天线都收敛；宏内部时序在宏自己的流程里按 `DPM_DSP_FREQ_MHZ`
签核。细节与限制见「PhaseMeter HS 硬宏（675MHz 默认流程）」。

当前纯 HD 交付基线为 **dspClock 450MHz、clock 50MHz**，与 FPGA 侧的测量域同频；
`--phasedet-macro` 混合流程默认 **dspClock 675MHz**、setup uncertainty **0.25ns**。综合固定
使用 `ss_100C_1v60`（时序感知），OpenROAD 用 ss/tt/ff 三个 corner 做 MCMM 时序检查。
默认开启 450MHz 收敛所用的 PnR 调优（虚拟 CTS、GRT critical nets、`repair_setup_margin
1.0` / `repair_hold_margin 0.05`、gate cloning、2 次布局迭代 resynth；宏 block 也复用
同一组 resynth 参数）。当前实现结果为 ss setup **+0.196ns**、hold **+0.222ns**、
面积 **20744um²**、DRC 与天线 0（详见「结果」）。

## 快速开始

`asic/flow` 是仓库根 uv workspace 的成员，入口装进同一个根 `.venv`（不单独建虚拟环境）：

```bash
# 仓库根，一次性
uv sync

uv run dpm-asic-flow                 # ss 综合 + floorplan + place + CTS + route + final report + GDS
uv run dpm-asic-flow synth           # 只跑到 ASIC 综合网表（会先执行 ./mill emit DigitalPhaseMeterTopA）
uv run dpm-asic-flow floorplan       # 从综合网表开始，floorplan + 左右两边 IO + tapcell + PDN
uv run dpm-asic-flow place
uv run dpm-asic-flow cts
uv run dpm-asic-flow route-opt       # 全局布线 + GRT 寄生修复 + 预布线天线修复
uv run dpm-asic-flow route           # antenna 后 hold 修复 + 详细布线 + 填充 + 最终报告
uv run dpm-asic-flow gds             # final.def + PDK 单元 GDS -> dpm_asic.gds

# 675MHz 默认流程：PhaseMeter 做成 HS hard macro，顶层 HD
# （floorplan 阶段会自动构建宏；宏利用率 60%、顶层 core 190um）
uv run dpm-asic-flow all --phasedet-macro
# 也可以分阶段：synth 同时产出宏与顶层网表，floorplan 先建宏再建顶层
uv run dpm-asic-flow synth --phasedet-macro
uv run dpm-asic-flow floorplan --phasedet-macro
uv run dpm-asic-flow place --phasedet-macro
uv run dpm-asic-flow cts --phasedet-macro
uv run dpm-asic-flow route-opt --phasedet-macro
uv run dpm-asic-flow route --phasedet-macro
uv run dpm-asic-flow gds --phasedet-macro

# 单独关闭某项调优（例如虚拟 CTS 与布局迭代 resynth）
uv run dpm-asic-flow all --no-virtual-cts --place-resynth-iters 0

# 换目标频率：dspClock 频率由 DPM_DSP_FREQ_MHZ 控制（纯 HD 默认 450，混合流程默认 675），
# 综合的 ABC 目标和 OpenROAD 的 SDC 都读同一个变量
DPM_DSP_FREQ_MHZ=300 uv run dpm-asic-flow all

uv run dpm-prepare-pdk                # 准备 HD/HS 的全部 corner（ss/tt/ff）
uv run dpm-prepare-pdk --corner ss_100C_1v60   # 也可以只准备指定的一个或多个 corner

# 激活根 .venv 后也可以直接调用
. .venv/bin/activate
dpm-asic-flow --help

# 调试入口
uv run python -m dpm_asic_flow --help
```

根 `pyproject.toml` 通过 `[tool.uv.workspace]`、`asic` 依赖组与
`[tool.uv.sources] dpm-asic-flow = { workspace = true }` 把它装进根 `.venv`；
`asic/flow/pyproject.toml` 只注册两个 console script，运行时无第三方依赖。

`uv run dpm-asic-flow synth` 会先运行 `./mill emit DigitalPhaseMeterTopA`，再把
`build/chisel/DigitalPhaseMeterTopA/filelist.f` 改写成本流程用的
`build/asic/synth/filelist.f`；同时用 `dpm-prepare-pdk` 准备
`ss_100C_1v60` / `tt_025C_1v80` / `ff_100C_1v95` 三个 corner 的 **HD 与 HS** liberty
（HS 只供 PhaseMeter 硬宏 block 使用）。综合只用 ss，OpenROAD 三个都读，分别建立
ss/tt/ff 三个 scene（MCMM）。

工艺库默认 `/home/luo/skywater-pdk`，可用 `--pdk` 覆盖：

```bash
uv run dpm-asic-flow --pdk /path/to/skywater-pdk
```

`--corner` 接受一个或多个 corner，默认准备流程需要的全部三个（`ss_100C_1v60` /
`tt_025C_1v80` / `ff_100C_1v95`）；`DPM_CORNER`（空格或逗号分隔）可覆盖这个默认列表。

评估/调参时用 `--utilization`（纯 HD floorplan 利用率百分比，默认 60）、
`--macro-core-utilization`（硬宏模式顶层 core 的面积利用率百分比，默认 76）、
`--place-density`（默认 0.60）、`--sdc`（替换 OpenROAD 用的默认 SDC）。
宏 block 另有三项：`--macro-utilization`（宏 floorplan 利用率，默认 60）、
`--macro-density`（宏布局密度，默认 0.58）、`--macro-abc-target-scale`
（宏 ABC `-D` 相对周期的倍数，默认 1.7）。
`dspClock` 的目标频率由环境变量 `DPM_DSP_FREQ_MHZ` 决定（MHz；纯 HD 默认
450，`--phasedet-macro` 混合流程默认 675）：`synth` 用它生成 Yosys 的分模块
ABC 目标，OpenROAD 的 SDC 也读同一个变量，两边用同一套 ps 取整规则
（纯 HD 450MHz -> 2222ps / 2.222ns；混合流程 675MHz -> 1481ps）。只跑
OpenROAD 阶段时要 export 与综合时相同的值。
`--utilization` / `--place-density` / `--sdc` 会转成 `DPM_UTILIZATION` /
`DPM_PLACE_DENSITY` / `DPM_SDC`，直接在环境里设置也仍然有效。IO 摆放的边由
`DPM_IO_SIDES` 控制（默认 `left right`；例如 `DPM_IO_SIDES="top bottom"`），
`config.tcl` 与 `check_pins.py` 都读它，两者必须一致。
其余调优开关见下文「PnR 调优开关与 PPA 扫描」，它们同样转成 `DPM_*`；优先级是
显式命令行参数 > 环境变量 > 内置默认值。

依赖：Yosys（带 `read_slang` 前端与 `clockgate` pass，本项目在 0.71+128 /
git 8759daead 上验证）、OpenROAD（本项目在 26Q4-2869-g9a6ae2e63d 上验证）、
Python 3.12+（流程入口，由 uv 管理）、Mill/JDK（生成 SV）。
KLayout 的 Python 包（`klayout.db`）只用于可选的 GDS/LYP 导出。

## 测试与格式

```bash
uv run pytest asic/flow/tests -v              # 路径、PDK 派生逻辑与参数解析（不启动 Yosys/OpenROAD）
uv run black --check asic/flow asic/openroad
uv run isort --check-only asic/flow asic/openroad
```

单元测试用临时目录里的假 PDK 覆盖 `dpm-prepare-pdk` 的符号链接、`lpflow_*` 过滤、
LEF 合并与天线属性补全；真实 PDK 与工具链验证仍按上面的阶段命令手工执行。

## 目录与产物

主流程和宏流程现在使用同一套阶段名：`01_floorplan` / `02_place` / `03_cts` /
`04_grt` / `05_drt` / `06_report`；主流程额外有 `07_gds.py`。宏流程的 02/03
分别在独立进程里做布局和 CTS，主流程的 05 在详细布线前完成 antenna 后的
hold 二次修复，两者最终 PPA 都由 06 从 final DB 重新读回。

```text
asic/
├── flow/                      # uv workspace 成员（dpm-asic-flow / dpm-prepare-pdk）
│   ├── pyproject.toml         # console script 注册（运行时无第三方依赖）
│   ├── tests/test_core.py     # 路径、PDK 派生逻辑与参数解析的纯 Python 测试
│   └── dpm_asic_flow/
│       ├── cli.py             # 按阶段编排 mill/Yosys/OpenROAD/KLayout
│       ├── prepare_pdk.py     # 各 corner liberty、合并 PDK LEF、补天线二极管属性
│       └── paths.py           # 仓库根识别、build/asic 目录与阶段列表
├── synth/
│   ├── synth.ys               # Yosys：read_slang + synth -noabc + 展平/命名，映射交给 map.tcl
│   ├── map.tcl                # HD 映射；硬宏模式把 PhaseMeter 转 blackbox
│   ├── check_libs.tcl         # 综合后自检：库使用、时钟门控、无残留内部单元
│   ├── abc_targets.tcl        # Yosys 内置 Tcl：读 DPM_DSP_FREQ_MHZ，算顶层/PhaseMeter 的 -D
│   ├── abc.constr             # HD ABC 时序约束（输入驱动 / 输出负载）
│   ├── abc_macro.constr       # HS 硬宏 ABC 时序约束
│   ├── synth_retime.ys        # 可选实验入口：ABC 跨寄存器 retime（仅纯 HD）
│   ├── abc_targets_retime.tcl # 与 synth_retime.ys 配套的 ABC 目标
│   ├── synth_macro.ys         # PhaseMeter HS 硬宏的综合入口（纯 HS）
│   ├── macro_map.tcl          # 硬宏的 HS clockgate/dfflibmap/ABC/hilomap 与自检
│   ├── phase_meter_macro.sdc  # 硬宏时序约束（单时钟 clock，接口异步）
│   └── dpm_asic.sdc           # 时钟、IO delay、异步时钟组与 false path
└── openroad/
    ├── config.tcl             # 公共路径、HD MCMM scene、按 IO_SIDES 摆 IO 的 proc
    ├── macro_top.tcl          # 硬宏模式顶层：core 估算、RTLMP 摆放宏、bus 引脚补连、摆放自检
    ├── tracks.tcl             # sky130 HD 轨道
    ├── rc.tcl                 # 层 RC 估计
    ├── pdn.tcl                # 标准单元 PDN（硬宏模式下追加 macro PDN grid）
    ├── 01_floorplan.tcl       # 纯 HD initialize_floorplan 或硬宏顶层 floorplan
    ├── 02_place.tcl           # 全局布局、修复、详细布局、可选迭代 resynth
    ├── 03_cts.tcl             # 时钟树、CTS 后修复
    ├── 04_grt.tcl             # 全局布线、GRT 寄生修复、预布线天线修复，保存带 guide 的 04_grt.odb
    ├── 05_drt.tcl             # antenna 后 hold 二次修复、详细布线、填充、写 final.v（不再全局布线）
    ├── 06_report.tcl          # fresh 读 final DB，最终 DRC/天线、MCMM 时序与功耗报告
    ├── 07_gds.py              # KLayout DEF + GDS 合并（含 LEF→GDS 层映射与 .lyp 生成）
    ├── check_pins.py          # 检查 IO 是否落在 IO_SIDES 指定的边
    └── macro/                 # PhaseMeter HS 硬宏的独立流程
        ├── config.tcl         # HS LEF/liberty、unit site、HS 轨道、宏 PDN 与 Liberty 模型生成
        ├── 01_floorplan.tcl   # unit site floorplan、左右 met3 引脚、tapcell、HS PDN、LEF 抽象
        ├── 02_place.tcl       # 宏内全局布局、修复、可选迭代 resynth
        ├── 03_cts.tcl         # 宏内 HS 时钟树、CTS 后修复
        ├── 04_grt.tcl         # 宏内全局布线、GRT 修复、预布线天线修复，写带 guide 的 macro_04_grt.odb
        ├── 05_drt.tcl         # fresh 读 04 的 DB，详细布线、天线、filler，导出 final DEF/ODB/LEF/Liberty/网表
        └── 06_report.tcl      # fresh 读 final DB，做最终 MCMM/功耗/DRC 报告
```

运行产物在 `build/asic/`（已被 `.gitignore` 忽略），ASIC SV 输入在
`build/chisel/DigitalPhaseMeterTopA/`。主要文件：

| 文件 | 内容 |
| ---- | ---- |
| `build/chisel/DigitalPhaseMeterTopA/filelist.f` | `./mill emit DigitalPhaseMeterTopA` 的 ASIC filelist（本流程的输入） |
| `build/asic/synth/filelist.f` | 去掉 `verification/`、路径相对 `filelist.f` 所在目录的综合 filelist（`read_slang -F` 读取） |
| `build/asic/synth/dpm_asic_synth.v` | 映射到 sky130 标准单元的综合网表 |
| `build/asic/synth/yosys.log` | Yosys 完整日志（clockgate 选择、单元统计） |
| `build/asic/openroad/01_floorplan.def` | floorplan 与左右两边 IO 的 DEF |
| `build/asic/openroad/03_cts.odb` | CTS 后数据库 |
| `build/asic/openroad/04_grt.odb` | 已完成全局布线、GRT 寄生修复与预布线天线修复的数据库（含完整 guide） |
| `build/asic/openroad/final.def` / `final.odb` | 布线后的最终数据库 |
| `build/asic/openroad/final.v` | 布线后的门级网表（保留信号名；已去掉 filler/tapcell） |
| `build/asic/openroad/06_report.log` | 最终 DRC/天线、MCMM 时序与功耗报告（fresh DB） |
| `build/asic/openroad/dpm_asic.gds` | 可选 GDS（需要 `klayout` 包；已按 sky130 层号映射） |
| `build/asic/openroad/dpm_asic.lyp` | 与 GDS 同时生成的 KLayout 图层配置（层名/可见性，颜色用 KLayout 默认调色板） |
| `build/asic/synth/filelist_macro.f` | PhaseMeter 硬宏的综合 filelist（来自 `build/chisel/PhaseMeterA/filelist.f`） |
| `build/asic/macro/phase_meter_synth.v` | PhaseMeter 硬宏的 HS 综合网表 |
| `build/asic/macro/phase_meter_macro.def` / `.odb` / `.v` | 宏布线后的 DEF/DB/门级网表 |
| `build/asic/macro/phase_meter_macro.lef` | 宏的 LEF 抽象（`-bloat_factor 0`，含精确 OBS 与宏 pin） |
| `build/asic/macro/phase_meter_macro.lib` | 宏的接口 Liberty 模型（无时序弧，见「PhaseMeter HS 硬宏」） |
| `build/asic/macro/phase_meter_macro.gds` | 宏单独合并的 GDS（顶层 GDS 会把 `PhaseMeter` 作为 block cell 引入） |

## Yosys：read_slang、ss 综合、按模块边界分域 ABC 与可读网表

`asic/synth/synth.ys` 的关键命令：

```text
read_slang --std 1800-2023 --single-unit --best-effort-hierarchy -F build/asic/synth/filelist.f
keep_hierarchy PhaseMeter$*              # 只保留 PhaseMeter 的模块边界
flatten -noscopeinfo -separator _        # 其余层次压进顶层，只剩 2 个模块
synth -top DigitalPhaseMeterTop -noabc
opt_dff
tcl asic/synth/map.tcl                   # 默认整片 HD；硬宏模式把 PhaseMeter 转 blackbox
opt -fast; setundef -zero; opt_clean
setattr -mod -unset keep_hierarchy PhaseMeter$*
flatten -noscopeinfo -separator _        # 合并回单层网表（STA 因此能看到 PhaseMeter 内部）
rename -wire; rename -unescape           # 按被驱动信号命名单元/清理转义名
tcl asic/synth/check_libs.tcl            # 自检 HD 库使用与 ICG
write_verilog -attr2comment -nohex -nodec -renameprefix u build/asic/synth/dpm_asic_synth.v
```

* **前端**固定用 `read_slang`，直接读 `build/asic/synth/filelist.f`。这份文件由
  `dpm-asic-flow synth` 从 `build/chisel/DigitalPhaseMeterTopA/filelist.f` 过滤得到：去掉
  `verification/` 下的断言，路径保持相对（`read_slang -F` 按 `filelist.f` 所在
  目录解析）。ASIC 产物是显式 emit 的独立目录，
  **没有平台宏、没有平台分支文件、也没有带 `A` 后缀的模块文件**；顶层就是
  `DigitalPhaseMeterTop`。
* **保留 PhaseMeter 模块边界**：默认的 `read_slang` 会把层次展平成单个模块；这里用
  `--best-effort-hierarchy` 保留层次，再用 `keep_hierarchy PhaseMeter$*` 给
  `PhaseMeter$DigitalPhaseMeterTop.controller.phaseMeter` 模块加属性。
  `flatten -noscopeinfo -separator _` 时该模块不展开，但它的子模块（DspCounter/EdgeDetector）
  照常压进 PhaseMeter，其余模块（Controller/ControlRegs/AXI）全部压进顶层，最终
  只剩顶层和 PhaseMeter 两个模块。脚本用 `select -assert-any PhaseMeter$*` 与
  `select -assert-mod-count 2 *` 断言展平结果，RTL 层次或实例名变化时会直接报错，
  而不是静默退回单模块。
* **顶层**固定为 `DigitalPhaseMeterTop`；`synth` 不加 `-flatten`，ABC 留到分模块阶段。
* **网表命名**：最终仍然展平成单模块（OpenROAD 直接消费），但两处 `flatten` 都加
  `-separator _`，把默认的 `\controlRegs.sigEnable` 变成普通标识符
  `controlRegs_sigEnable`，`\controller.phaseMeter...` 变成
  `controller_phaseMeter...`；不需要反斜杠转义，信号名也保留 RTL 的层次路径。
  展平后再执行 `rename -wire` 按被驱动的公共信号给单元命名（例如
  `axiLiteSlave_awHeld_sky130_fd_sc_hd__dfrtp_1`），`rename -unescape` 清理剩余的
  特殊字符。当前综合网表 1776 个单元里有 685 个因此得到可读名字；其余 1091 个是
  ABC/techmap 生成的私有组合节点，RTL 里本来就没有对应名字。
  `write_verilog -renameprefix u` 把私有线网和私有单元统一加 `u_` 前缀（线网
  `u_0704_`、单元 `u_1087_`），与具名信号/单元区分开；`-attr2comment` 再把
  `hdlname`/`src` 等属性写成注释，公共信号可以直接定位回
  `build/chisel/DigitalPhaseMeterTopA/*.sv` 的对应行，私有节点没有这些属性。
  也试过 ABC 的 `-dress`（按等价性转移名字）：本机 Yosys 0.71+128 / ABC 1.01 会把
  `-liberty` 映射后的 `.gate` 网络改写成 LUT/SOP 逻辑网络（Yosys 读回 `$lut`），
  最终只剩 FF 单元和 `assign` 表达式，不能作为 OpenROAD 输入，因此流程不使用它。
* **最终门级网表**：`05_drt.tcl` 在写出 `final.def`/`final.odb` 后，用
  `write_verilog -remove_cells $PHYSICAL_CELLS final.v` 输出布线后的门级网表。
  filler/tapcell 只服务于制造与供电，写网表时去掉；天线二极管是真实器件，保留。
  OpenROAD 会沿用综合网表里的信号名与单元名，并为 CTS/修复插入的 buffer 与新
  拆分的线网继续分配 `u_*`/`netN`/`splitnet_*` 等名字，因此 `final.v` 和
  `dpm_asic_synth.v` 可以按原有信号名对照，新增名字则对应实现阶段新插入的单元。
* **ss 时序感知综合**：`clockgate`、`dfflibmap`、`read_liberty` 与分域 ABC 使用
  `dpm-prepare-pdk` 生成的 `*_synth.lib`（去掉 `lpflow_*`）。默认整片用
  `sky130_fd_sc_hd__ss_100C_1v60_synth.lib`；硬宏的 HS 综合由 `synth_macro.ys`
  单独使用 `sky130_fd_sc_hs__ss_100C_1v60_synth.lib`。ss 是 450MHz setup 的最慢
  corner，综合与实现的最紧约束保持一致。
* **自动时钟门控**：先 `opt_dff` 把 mux 反馈提取成带 CE 的 FF，再由
  `clockgate -liberty` 按 liberty 里的 `clock_gating_integrated_cell` 自动选 ICG。
  `-min_net_size 2` 跳过只有 1 个 FF 的 enable 组：`controlRegs.irqEnable` 是
  CTRL 里唯一需要存储的位，单独插 ICG 比把它折成 D mux 更费面积；现在最小
  的组是 `sigEnable`/`srcSelect` 两个 FF，共 13 个 `dlclkp_1`。
* **ASIC 计数器流水线**：`Config.asicDspCounterPipeline` 为 16，32 位的 `edgeCnt` /
  `phaseCnt` 按 `ceil(cntWidth / depth)` 拆成 **16 段、每段 2 位**。段间进位寄存，
  每段只在本段内做 2 位加法，D 路径只剩「段内加法 + 进位寄存器」。`io.value` 直接取
  各段寄存器，**没有输出对齐延迟链**：段间进位是寄存的，撤销使能后要等
  `depth - 1 = 15` 拍输出才稳定到最终计数值（连续计数、没跨段进位时逐拍就是当前值）；
  调用方必须等这么久再读，`PhaseMeterA` 的停止响应同样延后 15 拍，而实际读数又发生在
  慢时钟域的响应握手里（远晚于进位传播完）。`clear` 接在每段计数寄存器的异步复位端，并按段
  **分段错开**：block0 用 `clear` 当拍，block i 用延迟 i 拍的 `clear`（`depth - 1` 级延迟链）。
  因此**完整 32 位输出要等 `depth - 1 = 15` 拍才全部归零**；clear 在 idle 保持期间进位寄存器
  随段寄存器归零而自然清零，调用方（以及测试）按这个延迟等待即可。分段的目的（675MHz 硬宏）
  是让同一个 `clear` 不再同时驱动 16 段（32 个 `dfrtp`）的 RESET_B，把 recovery 从宏内最差
  路径上挪开。
  段间进位是**无条件传播**的：只有 block0 的加数受 `enable` 门控，更高段直接加前一段
  的进位寄存器，这样 enable 撤销时不会丢掉最后一拍产生的进位。
  `DspCounter` 内部按 `cfg.platform` 选择实现：FPGA 用单个 DSP48E1 累加器，ASIC 用这条
  16×2 分段流水线；没有额外的“启用流水线”配置开关。`DspCounterA` / `PhaseMeterA` 两个
  Verilator 目标覆盖该 ASIC 实现（详见 `test/`）。
* **ABC 分域时序映射**：Yosys 的 `abc` 只有一个全局 `-D`；整片设计都用
  dspClock 的 2222ps 时，50MHz 的 `clock` 域也会被按 2.222ns 映射，整片都用
  20000ps 又会放松测量通路。PhaseMeter 的端口全部是寄存器边界（模块内所有 FF
  都在 `dspClock`；所有输出由 FF 驱动，输入只接 FF 的 D 和复位反相器），因此可以
  按模块分别设置 `-D`：`select DigitalPhaseMeterTop` 后用 20000ps（`clock`，
  50MHz），`select PhaseMeter$*` 后用 `DPM_DSP_FREQ_MHZ` 换算出的整数 ps
  （默认 450MHz -> 2222ps）。Yosys 原生 .ys 没有环境变量读取/替换，因此这段逻辑
  放在 `asic/synth/abc_targets.tcl`，由 `synth.ys` 用内置 `tcl` 命令调用；Tcl
  直接读环境变量，不需要 Python 生成脚本。它与 OpenROAD SDC 使用同一个周期。
  默认整片 HD 时，PhaseMeter 内部含 `dspClock` 域的复位同步链（4 个 FF），
  按 `DPM_DSP_FREQ_MHZ` 映射；它的输入 `reset` 来自 50MHz 复位，`resetn` 在
  SDC 里是 false path，ABC 不感知。硬宏模式下顶层不再有 `dspClock` 寄存器，
  复位同步链随 PhaseMeter 一起进宏。
* **`read_liberty -lib`**：为 `abc` 提供库单元的端口方向（否则会把所有引脚当成
  inout）。黑盒模块不会写进最终网表。
* **FSM pass**：`Utils.scala` 的 firtoolOpts 带 `disallowPackedArrays`，
  `switch(state)` 因此下降成 `casez`（RTLIL 里是 `$mux`/`$pmux`，不是 `$bmux`）；
  `Controller` / `PhaseMeter` 又给 state 寄存器加了
  `addAttribute(state, "fsm_encoding = \"auto\"")`。这两点对 FPGA 与 ASIC 两份
  显式产物都生效，标准 `synth` 的 coarse 阶段就会提取并重编码两个状态机
  （当前为 one-hot），不需要自定义 coarse 序列或 `bmuxmap`。
* **综合用 liberty**：`dpm-prepare-pdk` 生成去掉 `lpflow_*` 单元的副本。lpflow 是
  低功耗隔离单元，ABC 会把它们当普通逻辑使用，但其 SLEEP 控制/输出驱动不适合普通
  信号路径，容易在布线后留下 max transition 残余违例。
* **常量**：最后用 `hilomap -singleton` 接到 `sky130_fd_sc_hd__conb_1` 的 HI/LO，
  避免 OpenROAD 里出现不可布线的 `one_`/`zero_` 常量网；布局阶段再由
  `repair_tie_fanout` 拆分扇出。

当前综合网表共 1776 个标准单元，其中 262 个 `clkbuf_1`、215 个 `dfrtp_1`、
10 个 `dfstp_1`、354 个 `dfxtp_1`、13 个 `dlclkp_1`。脚本末尾有三条自检：
`select -assert-any t:sky130_fd_sc_hd__dlclkp_1` 确认门控确实发生，
`select -assert-none t:$dff ...` 确认没有残留内部 FF 单元，
`select -assert-none t:$_*` 确认分域 ABC 没有漏掉组合单元。

## PhaseMeter HS 硬宏（675MHz 默认流程）

这是 675MHz 的默认流程：`uv run dpm-asic-flow all --phasedet-macro`。
它把 PhaseMeter 单独综合、布局、布线成 sky130 HS 的 hard macro，顶层
`DigitalPhaseMeterTop` 仍是纯 HD，只把宏当 blackbox 例化。两个 block 各自用
自己的 site/轨道网格：

* 宏：`unit` site（0.48x3.33um），HS 轨道 li1 0.48 / met1 0.37 / met2 0.48 /
  met3 0.74 / met4 0.96 / met5 3.33；
* 顶层：`unithd` site（0.46x2.72um），HD 轨道 li1 0.46 / met1 0.34 / met2 0.46。

```bash
uv run dpm-asic-flow all --phasedet-macro
# 宏模式 core 尺寸由 --macro-core-utilization 控制，默认 76（core 190）；纯 HD 用 --utilization
```

`--phasedet-macro` 与 `--retime` 互斥（宏固定 HS、顶层固定 HD）。
宏的综合在 `synth` 阶段完成，`floorplan` 阶段会在建顶层之前自动完成宏的
floorplan/place/CTS/route 与 LEF/Liberty/GDS 导出；单独跑 `place`/`cts`/... 时要求
宏产物已存在。

### 宏的综合与物理实现

* 综合入口是 `./mill emit PhaseMeterA` + `asic/synth/synth_macro.ys`：顶层是
  `PhaseMeter`，`clockgate`/`dfflibmap`/ABC/`hilomap` 全部用 HS；
  `asic/synth/macro_map.tcl` 用 `DPM_DSP_FREQ_MHZ` 算周期，ABC 的 `-D` 取周期的
  `DPM_MACRO_ABC_TARGET_SCALE` 倍（默认 **1.7**，675MHz 时 2518ps），并在最后断言
  宏网表里没有 `sky130_fd_sc_hd__*` 或未映射的 `$_*` 单元。产物
  `build/asic/macro/phase_meter_synth.v`。
  放大 `-D` 的原因：宏在 ABC 之前已经 `dfflibmap`，ABC 看不到寄存器边界，`-D`
  只约束 PI→PO 路径；真正签核的寄存器到寄存器路径由 OpenROAD `repair_timing`
  负责。1.7 倍让 ABC 少做 upsizing、多做 dnsize：675MHz / util 60 实测综合网表
  面积 7152.8 → 7050.5um²（-1.4%），布线后单元面积 8147 → 8010um²（-1.7%），
  ss setup 从 +0.101 提到 **+0.115ns**（面积和时序同时变好）。
* 物理实现在 `asic/openroad/macro/`，三个阶段：
  - `01_floorplan.tcl`：读 HS 技术 LEF + `dpm-prepare-pdk` 摘出的 HS 单元 LEF，
    `initialize_floorplan -site unit`，安装 HS 轨道；宏的 10 个逻辑端口（两个
    32 位 bus 展开后是 72 个信号 pin）分到右边和上边：右边 36 个走 met3，
    上边 36 个走 met2；tapcell 用 `sky130_fd_sc_hs__tapvpwrvgnd_1`；PDN 是
    HS 的 met1 followpin + met4/met5 条带，并用 `-pins {met5}` 在边界留电源
    引脚。met5 条带用 `-extend_by 0.4` 铺到 die 边界（默认只到 core 边界）：
    顶层只能从“宏外侧留得最少”的那一端把引脚长出去，只有两端都顶到 die
    边界时才会选到东侧（有顶层条带的一侧）。`place_pins` 之后：
    - 右边 met3 pin 按 1.36um（2 x HD met3 pitch 0.68um）重排 y，高度 0.74um；
    - 上边 met2 pin 按 1.38um（3 x HD met2 pitch 0.46um）重排 x，宽度 0.74um。
    两组 pin 各自落在同一 HD 轨道偏移类上；RMP 的 snapper 在 x/y 各对齐
    一个 pin，72 个 pin 全部对齐；0.74um 的尺寸保证顶层轨道
    穿过 pin，消除 `DRT-0419`。
    pin 中心不再强求落在 HS 内部轨道上，宏内布线从相邻层打 via 到边界 pin。
  - `02_place.tcl`：只读 ss 的 HS liberty（避免 CTS-0118），全局布局、
    `repair_design`、与整片相同的布局后 resynth + 增量全局布局（负 slack 时）。
  - `03_cts.tcl`：读回 pre-CTS DB，`clock_tree_synthesis`
    （`sky130_fd_sc_hs__clkbuf_4/8/16`）、propagated clock 下的 setup/hold 修复。
  - `04_grt.tcl`：读 ss/tt/ff 三个 HS corner，全局布线、GRT 寄生下修复、预布线
    天线修复，写出带完整 guide 的 `macro_04_grt.odb`。
  - `05_drt.tcl`：从 04 的 DB 新起进程，做详细布线、详细布线后天线循环、filler；
    写出 `.def/.odb/.v`、LEF 抽象和接口 Liberty，不做最终时序/功耗报告。
  - `06_report.tcl`：再从 `final.odb` 新起进程，重新估计寄生并输出最终
    MCMM/功耗/DRC 报告；DB 的 guide 完整，EST-0026 为 0。
* 宏的 LEF 抽象用 `write_abstract_lef -bloat_factor 0`：默认 bloat 会把 met2 的
  边界区域合并成几乎实心的 OBS，顶层 DRT 在宏引脚上找不到 access point
  （`DRT-0073`）；精确 OBS 配合右边 1.36um/上边 1.38um 间距、0.74um 尺寸的
  met3/met2 pin 后，顶层 pin access 通过（`macroNoAp = 0`，`DRT-0419` 为 0），
  且 72/72 个信号 pin 都在 HD 对应层轨道上，`MPL-0002` 不再出现。
* 宏的接口 Liberty（`phase_meter_macro.lib`）只描述 pin/方向/电容/面积与 clock
  属性，不含时序弧：PhaseMeter 的所有输入先进入同步链或边沿检测的第一级触发器，
  输出在整片里由 50MHz 域在握手之后采样，接口全部是异步跨域。宏内部的 dspClock
  寄存器到寄存器时序在宏 block 内签核，整片 STA 通过接口模型看到引脚负载/面积。
  这不是 ETM；要做带内部时序弧的顶层 STA，需要额外的 ETM 提取，当前工具链没有。

混合流程默认 **675MHz / setup uncertainty 0.25ns**。默认宏利用率 **60%**、
宏布局密度 0.58（`MACRO_DENSITY`）、宏 ABC 目标 1.7× 周期
（`DPM_MACRO_ABC_TARGET_SCALE`）、顶层 `--macro-core-utilization 76`（core 190 /
die 194）、4um channel：

* 宏：综合 **435** 个 HS 单元（实例面积 7050.5um²）；布线后标准单元面积
  **8010um²（70%）**，footprint **108.4x108.4um（11750.6um²）**；详细布线
  DRC **0**、天线 **0**；
* 宏 MCMM（`06_report.log`，fresh process 从 final DB 重新读回）：ss setup
  **+0.115** / hold **+0.175**，tt +0.636 / +0.062，ff +0.821 / +0.022（ns），
  TNS 0。宏的 `reset` 端口由宏内部的 `ResetSynchronizerP` 重新同步到 `clock`
  （异步置位、同步释放）。ss 最差 setup 仍是 FSM 的 `request → state_3`。
  60% 利用率下 ss setup 比 50% 时（+0.096）更宽，是当前“ss setup ≥0.1ns、
  面积尽量小”的默认点。
* 宏功耗（`06_report.log` 的 `report_power`；无 VCD/SAIF，使用默认活动率，
  只适合相对比较）：ss **9.78mW**、tt **11.6mW**、ff **18.8mW**。
* 宏布局 resynth：`02_place.tcl` 在初始布局/repair 之后、CTS 之前执行与整片
  相同的 `resynth_annealing` + 增量 `global_placement` 循环（`DPM_PLACE_RESYNTH_*`）。
  本次 675MHz 宏在初始布局后 slack 已为正，resynth 没有插入新单元，循环提前结束；
  负 slack 时才会替换关键路径逻辑 cloud，所以本次面积/时序与未加 resynth 相同。
* 宏布局密度 0.58：0.55/0.58 得到同样的布局（placer 会自行调整目标密度），
  0.62/0.66 时序变差 30~50ps，因此保持 0.58。`repair_timing -effort high` 与顶层的
  `--timing-driven-repair` 对宏内恢复路径没有可测收益。
* 60% 是宏模式的默认利用率（footprint 108.4um）：这是“ss setup ≥0.1ns + 面积
  最小”同时成立的点，顶层 PDN 的连通性问题也已解决（见“宏 PDN 的 met5 相位”）。
  右侧/上侧 pin 布局在所有利用率下都使用同一套 1.36/1.38um 间距。宏自身的
  利用率扫描（50/60/65/70）见“PnR 调优开关与 PPA 扫描”；65% 以上 ss setup 掉到
  0.1ns 以下（+0.084/+0.068），不再满足签核目标。

顶层（同一轮 `all --phasedet-macro`）：

* core **190x190um**、die **194x194um**，宏固定在 (4.4,5.1)um（LOCKED/R0），
  4um channel，72/72 信号 pin 在顶层 HD 轨道上；
* route 后面积 **26296um²（74%）**，详细布线 DRC **0**、天线 **0**，
  `PDN-0110` **0**（旧默认宏 119.6um 时有 4 条 VSS 边界缺 via）；
  `check_power_grid` 报 VDD/VSS `PSM-0040`（全连通）；
* 顶层 MCMM：ss setup **10.612** / hold **0.353**，tt 15.203 / 0.123，
  ff 15.599 / **0.047**（ns）；顶层 setup 的 10ns 量级属正常：宏接口全部
  false path，宏内部路径在宏 block 内签核；
* 顶层功耗（不含宏内部）：ss **0.424mW**、tt 0.532mW、ff 0.676mW。

### EST-0026 与最终报告

宏路由现在是三个独立进程，最终报告不再复用布线进程的 GRT 状态：

* `04_grt.tcl`：full `global_route` + GRT 修复 + 预布线天线修复，写
  `macro_04_grt.odb` 与 guide；
* `05_drt.tcl`：从 04 的 DB 新起进程，`detailed_route` + 天线修复 + filler，
  写 `final.odb`；
* `06_report.tcl`：从 `final.odb` 再新起进程，`estimate_parasitics` 后报告。

拆分前 `03_route.tcl` 在同一进程里做完全部三步。最终
`estimate_parasitics -global_routing` 会先走 `grt::have_routes` →
`loadGuidesFromDB()`；该函数在 `routes_` 非空时直接返回。于是在进程里已经
full `global_route` 的情况下，它复用了旧的 route tree / pin 缓存，后续详细
布线、repair/antenna 改动过的 pin 找不到 grid node，`est::MakeWireParasitics`
按 pin 报 `EST-0026`（3 个 MCMM scene 各一次，实测 312 条 = 104 pin × 3）。
这不是布线失败（`design_is_routed`、DRC/天线均为 0），但报告建立在缺失寄生上。

新进程里 `routes_` 为空，`loadGuidesFromDB()` 从 DB 的完整 guide 重建所有 net
的 route，并 `ensurePinsPositions` 重算每个 pin 的 grid 位置；05 中详细布线后
`repair_antennas` 新增的二极管由 `IncrementalGRoute` 重布。因此 `05_drt` 和
`06_report` 都不再报 EST-0026，`06_report.log` 是宏唯一最终 PPA 来源。整片的
`06_report` 与 `05_drt` 的 hold 修复也采用同一模式（新进程读 DB）。

不要对已经 detailed-route 的 DB 再跑增量 `global_route`：实测会破坏完整 guide，
让 fresh read 重新报 EST-0026。同理，不要把 `06_report` 的报告段合并回
`05_drt`：05 虽然是新进程，但详细布线/天线修复后进程内的 `routes_` 已经非空，
最终 `estimate_parasitics` 不再全量读 guide；实测合并后重新出现 309 条
EST-0026，hold 也从 +0.178 降到 +0.164。最终报告必须留在 06 的新进程。

与分段复位前的宏（116.5x116.5um、8054um²、同进程 `03_route` ss +0.064ns）相比：
面积 +192um²（+2.4%），拆分前的同进程口径 ss setup +28ps（+44%）；当前
`06_report` 的绝对时序为 +0.096ns。旧版没有 fresh-read 数据，不能把 +0.096 与
+0.064 直接比较。

### 顶层的综合与实现

* `synth.ys` 的宏模式（`map.tcl` 里由 `DPM_PHASEDET_MACRO` 选择）：在映射前把
  PhaseMeter 模块 `blackbox` 掉，顶层其余逻辑仍用 HD 的 `clockgate`/`dfflibmap`/
  ABC（20000ps）/`hilomap`。Yosys 保留层次的模块名是
  `PhaseMeter$DigitalPhaseMeterTop.controller.phaseMeter`，CLI 在写完网表后把实例
  的模块名改写成 `PhaseMeter`，与 macro LEF 的 `MACRO PhaseMeter` 对齐。顶层网表
  里没有 HS 单元，也没有 PhaseMeter 的内部逻辑。
* `asic/openroad/macro_top.tcl`：
  - 按“(HD 单元面积 + 宏 footprint) / `--macro-core-utilization` + 宏四周 channel”算
    core，再用 `initialize_floorplan` 正常建 `unithd` 行；默认 76% 得到
    **190um core**（die 194）；
  - RMP 需要把 `DPM_MACRO_MIN_CHANNEL` 降到 **4um** 才能收敛。4um 时宏放在
    `(4.4,5.1)-(112.8,113.5)um`（`LOCKED`/R0），72/72 个信号 pin 都在对应层
    的顶层 HD 轨道上；190um core 上 RMP 会把 target_util 从 0.78 调到
    0.9728（`MPL-0055`，不是失败）。core 再小（180um）会报 `MPL-0040`
    （虚拟利用率 0.91），这是 die 194um 这条边界的来源；
  - `pdn.tcl` 为宏加一个 `-grid_over_boundary` 的 macro PDN grid。宏的 met5
    电源引脚与顶层 met5 条带都是 1.6um 宽、13.6um 交错排列，两者相位差
    0.79um 时引脚接不上（详见下文“宏 PDN 的 met5 相位”）；`macro_top_met5_offset`
    按宏的实际摆放位置把顶层 met5 条带挪到引脚正中间，pdngen 的
    `MacroEdgeConnectionStraps` 再把 7 根引脚沿 met5 向东长到顶层 met4 条带
    （最近 12um / 最远 26um）。`check_power_grid` 报 VDD/VSS `PSM-0040`
    （全连通），`PDN-0110` **0**；
  - `macro_connect_bus_pins` 兜底连接宏的 bus 引脚：OpenROAD 对未定义模块的实例
    按 LEF pin 建 iterm，但对 bus 端口不会自动做位映射；Liberty 里有对应 bus 定义
    时链接阶段会自动连上，这个函数处理剩余未连的 iterm（并校验没有遗漏）。
* 全局布线的 layer adjustment 在宏模式下从 0.4 降到 0.2：宏占掉 core 的一角后，
  剩余 L 形区域比纯 HD 更紧，40% 的 adjustment 会让 GRT 报 `GRT-0116` 拥塞。
* GDS 阶段把宏的独立 GDS（`phase_meter_macro.gds`）和 LEF 抽象传给
  `07_gds.py`，顶层 `dpm_asic.gds` 里 `PhaseMeter` 是一个真实的 block cell。

实测（顶层，混合流程默认 675MHz / uncertainty **0.25ns**，宏利用率 60% /
顶层 core 利用率 76% / `--place-density 0.6`）：

* core **190x190um**、die **194x194um**；HD 单元面积 13862.0um² + 宏
  footprint 11750.6um²，design utilization **74%**；
* 宏固定在 `(4.4,5.1)-(112.8,113.5)um`（`LOCKED`/R0），4um channel；
  信号 pin 在右侧/上侧，右/上仍有约 79um 给标准单元和布线；
* route 后面积 **26296um²（74%）**，详细布线 DRC **0**、天线 **0**，
  `DRT-0419` / `DRT-0073` / `GRT-0116` / `MPL-0002` 均为 **0**，
  `macroNoAp = 0`、`stdCellPinNoAp = 0`、`PDN-0110` **0**，
  `check_power_grid` 报 VDD/VSS `PSM-0040`（全连通）；
* 顶层 MCMM：ss setup **10.612** / hold **0.353**，tt 15.203 / 0.123，
  ff 15.599 / 0.047（ns）。顶层 setup 是 10.6ns 量级属正常：宏接口全部
  false path，整片 STA 只看到 blackbox 的引脚；宏内部路径由宏自己的
  `06_report.log` 签核。顶层 hold 最小 +0.047ns（ff），比 hold 二次修复之前
  （+0.017ns）更宽；
* 顶层功耗（`06_report.log` 的 `report_power`，黑盒宏内部功耗不计入）：
  ss **0.424mW**、tt 0.532mW、ff 0.676mW；
* GDS 从 die 194um 导出。

拥堵：placement 的 routability final weighted congestion 为 **0.8195**
（core 从 200um 收到 190um 后变紧）；全局布线与详细布线均无 `GRT-0116`
拥塞告警，详细布线一次通过。

### 已知限制（硬宏）

* 宏接口 Liberty 没有时序弧（原因见上），因此顶层 STA 不检查“宏输入到宏内部触发器”
  或“宏时钟到宏输出”的路径；宏内部 dspClock 时序在宏 block 内单独签核。要做完整
  层次化签核需要 ETM/Liberty 提取，当前流程没有实现。
* 宏与整片的 LVS/IR/EM 由 `uv run dpm-asic-signoff --design macro675` 覆盖
  （顶层连线级 LVS、psm IR/EM，口径见「签核分析」）；宏的 met5 电源引脚仍由
  pdngen 的 `MacroEdgeConnectionStraps` 沿 met5 长到顶层 met4 条带上（详见
  “宏 PDN 的 met5 相位”）。
* 宏的 bus 引脚连接依赖 `macro_connect_bus_pins` 的网表端口名匹配；如果 RTL 的
  PhaseMeter 端口改名/改位宽，需要同步检查这个函数与 LEF/Liberty 的 pin 名。
* 宏 footprint 108.4x108.4um（宏内标准单元 8010um²，70%），顶层 die
  194um；route 后利用率 74%。顶层只有 190um core 时 routability 0.82，
  再小一档（core 180um）会在 RMP 阶段报 MPL-0040；继续压缩 die 需要更激进的
  宏/单元布局或更深层的层次化划分。

## OpenROAD：floorplan、左右两边 IO 与利用率

`01_floorplan.tcl` 用：

```tcl
initialize_floorplan -utilization 60 -aspect_ratio 1.0 -core_space 2.0 -site unithd
```

注意 OpenROAD 的 `-utilization` 单位是**百分比**，所以 0.6 要写成 `60`。当前设计
配置得到：

* die：`182.000 x 182.000 um`（方芯片）
* core：`(2.300, 2.720) - (179.860, 179.520) um`，core 面积 `31392.608 um^2`
* floorplan 时的实例面积：`19010.733 um^2`，core 有效利用率 `60.6%`
  （`initialize_floorplan` 的目标是 60%，边界按 site/row 对齐后略有偏差）
* tapcell 402 个

IO 摆放不是 `place_pins` 的默认行为（默认会把 161 个 pin 压到一两条边上）。
`config.tcl` 里的 `place_io_pins` 按端口名顺序把端口平均分成 `IO_SIDES` 指定的组，
分别用 `set_io_pin_constraint -region left:*|right:*` 约束，再调用：

```tcl
place_pins -hor_layers met3 -ver_layers met2 -corner_avoidance 1.0
```

`-hor_layers` 用于左右边（水平 pin），`-ver_layers` 用于上下边（垂直 pin）。
当前 `IO_SIDES` 是 `{left right}`，161 个 pin 全部分到**左右两边（left 81 /
right 80）并落在 met3**；`-ver_layers met2` 只在把 IO 改到上下边时才会用到。
`check_pins.py` 在 floorplan 和 route 后各检查一次：`IO_SIDES` 指定的边必须有
pin，未指定的边不能有 pin，pin 也不能落在 die 内部。

需要换边时设 `DPM_IO_SIDES`（空格或逗号分隔，例如 `top bottom`），`config.tcl`
和 `check_pins.py` 读同一个环境变量，两者必须一致；`place_io_pins` 的分组数按
`llength($IO_SIDES)` 计算，不写死为四组。

布局阶段用 `global_placement -density 0.60 -timing_driven` 加虚拟 CTS，再做
`repair_design`、`repair_tie_fanout` 和详细布局；当前参数下虚拟 CTS 给 422 个
sink 设置了估计插入延迟。默认还会在初始布局后做最多 2 次 anneal resynth +
增量布局（`--place-resynth-iters 2`）；当前 450MHz 结果在第一次 resynth 时
端点 slack 已满足，工具直接 no-op。

CTS 用 `clkbuf_4/8/16`，当前布局后两棵时钟树为：`clock` 108 个 sink、
`dspClock` 172 个 sink，共 2 个 clock net；9 个 ICG 被拆成 41 份（按 sink
cluster 复制，加上未拆的 4 个共 45 个 clock gate），共插入 26 个时钟缓冲。
CTS 后 ss WNS +0.243ns、hold +0.042ns，面积 20533um²。

CTS 阶段只读 ss 一个 corner：MCMM 同时读入 ss/tt/ff 三份同名 liberty 时，
TritonCTS 的 dummy-load 候选会遍历所有 library，选到未链接到 LEF master 的
tt/ff 同名 cell 会报 `CTS-0118`。只读 ss 可以保留 dummy load 平衡（这是 03 阶段
唯一的 MCMM 差异）；04/05/06 阶段重新 `reload_timing` 读三个 corner，修复与
最终报告仍是 MCMM。
`04_grt.tcl` 对应 ORFS 的 global route 阶段：full `global_route` 后用 GRT
寄生做 `repair_design` / `repair_timing`，每次修复后用
`global_route -start_incremental` / `-end_incremental` 只重布改动过的 net、补齐
guide，再做预布线天线修复，最后写出带完整 guide 的 `04_grt.odb`。
`05_drt.tcl` 对应 ORFS 的 detail route 阶段：从该数据库先做 antenna 后的 hold
二次修复（重新 estimate + `repair_timing -hold` + 增量 GRT），再直接
`detailed_route`（不再重新全局布线），最后做详细布线后的天线修复循环和填充。
预布线天线修复必须在 04 完成：05 从数据库重载时 GRT 的运行时状态（NDR 关闭、
拥塞图）不会恢复，直接在 05 里 `repair_antennas` 会因残余拥塞报 `GRT-0232`。
05 在写完 `final.def`/`final.odb` 后用 `write_verilog -remove_cells $PHYSICAL_CELLS`
输出 `final.v`，最终 MCMM/功耗/DRC 报告由 `06_report.tcl` 从 final DB 新进程
读回后统一输出。

## 查看 GDS 与图层含义

最终版图在 `build/asic/openroad/dpm_asic.gds`，顶层单元是 `DigitalPhaseMeterTop`，
1nm 数据库单位，450MHz 纯 HD 版 die 为 `182.000um` 见方。用 KLayout 打开并加载与 GDS 同时生成的
图层配置：

```bash
klayout -l build/asic/openroad/dpm_asic.lyp build/asic/openroad/dpm_asic.gds
```

已经打开了 KLayout 时，用 `File -> Load Layer Properties` 选择
`build/asic/openroad/dpm_asic.lyp` 即可；右侧图层面板可以单独显示/隐藏每一层。配置文件里
默认显示 nwell、diff、tap、poly、li1、met1~met5 以及各层的接触孔/通孔，隐藏
implant、pin/label 和 cell 边界等辅助层。`.lyp` 只写层名和可见性，不指定颜色，
KLayout 会按默认调色板给每层分配颜色。

GDS 里的层号写作 `layer:datatype`。同一个 layer 号下不同 datatype 表示不同用途：
drawing（真实几何）用各自的工艺 datatype（本设计里以 20 为主），`5/16/59` 是
label/pin，`44` 多为 cut 或 implant，具体见下表（名称与含义取自 sky130 PDK 的
`docs/rules/gds_layers.csv`）。

| GDS | 名称 | 含义 |
| --- | --- | --- |
| `64:20` | nwell | N 阱 |
| `65:20` | diff | 有源区/扩散区 |
| `65:44` | tap | 与阱同型的扩散接触（N+/P+ tap） |
| `66:20` | poly | 多晶硅栅 |
| `66:44` | licon1 | 到 local interconnect 的接触孔 |
| `67:20` | li1 | 第一层局部互连 |
| `67:44` | mcon | li1 到 met1 的接触孔 |
| `68:20` | met1 | 金属 1 |
| `68:44` | via | met1 到 met2 的通孔 |
| `69:20` | met2 | 金属 2 |
| `69:44` | via2 | met2 到 met3 的通孔 |
| `70:20` | met3 | 金属 3 |
| `70:44` | via3 | met3 到 met4 的通孔 |
| `71:20` | met4 | 金属 4 |
| `71:44` | via4 | met4 到 met5 的通孔 |
| `72:20` | met5 | 金属 5（本设计的 PDN 顶层） |
| `93:44` | nsdm | N+ 源漏注入 |
| `94:20` | psdm | P+ 源漏注入 |
| `78:44` | hvtp | 高阈值 PMOS 注入 |
| `95:20` | npc | 氮化硅多晶硅切割（licon1 下方） |
| `66:15` | poly.short | 多晶硅短接标记（单元内部） |
| `81:4` | areaid.sc | 标准单元标识 |
| `81:23` | areaid.de | 二极管标识 |
| `64:5` / `67:5` / `68:5` | nwell/li1/met1 label | 版图文字标签 |
| `64:16` / `122:16` / `67:16` / `68:16` | nwell/pwell/li1/met1 pin | 端口标记（文本+数据） |
| `83:44` | text | 通用文字 |
| `236:0` | cell boundary | 单元 GDS 自带的边界/辅助层，不是工艺流程层 |

说明：

* `pwell` 在 sky130 里通常由衬底隐含，GDS 里没有独立的 pwell drawing 层；本设计只
  出现 pwell 的 label/pin（`64:59` / `122:16`）。
* `dpm_asic.lyp` 由 `07_gds.py` 用 `xml.etree.ElementTree` 生成，不是 PDK 自带文件：
  层号/名称来自 sky130 的 `gds_layers.csv`，文件里只写层名与可见性，颜色由 KLayout
  默认调色板分配；因此它和 sky130 HD 工艺绑定，换工艺或改层映射时要同步改
  `07_gds.py` 里的 `SKY130_LEF_TO_GDS` / `DISPLAY_LAYERS`。它只影响查看，不改变 GDS 数据。
* `07_gds.py` 里显式把 LEF 的 `li1/mcon/met1/via/.../met5` 映射到上表的 sky130 层号；
  如果不映射，KLayout 的 LEF/DEF 读取器会按 LEF 层顺序把 DEF 走线放到 `1:0`、`5:0`
  等回退层，和单元 GDS 的 `68:20` 等层分离，看起来就像“只有单元、没有连线”。
* GDS 默认写入 DEF 的 pin 金属（落在 drawing 层，而不是 KLayout 默认的 `xx/22`）：
  pin 是真实版图的一部分，不写会让宏 met3 pin 只剩走线残端、DRC 报最小面积。
  同时用同层金属填掉面积 < 0.2um² 的 met3 小孔（sky130 m3.7）。pin/label 文本、
  单元外框、obstruction/blockage 等辅助层仍然不写。
* 这个 GDS 的 layout DRC 用 `uv run dpm-asic-signoff` 跑 KLayout sky130 deck
  （FEOL/BEOL/offgrid 全开），结果 0 条；LVS 在 DEF 上做（见“签核分析”）。

## 约束与时钟

`asic/synth/dpm_asic.sdc`：

* `clock`：50MHz（20ns），对应 PS 的 `FCLK_CLK0`，固定不变；分模块 ABC 里顶层
  用 20000ps；
* `dspClock`：测量通路的 ASIC 频率，由环境变量 `DPM_DSP_FREQ_MHZ` 决定
  （纯 HD 默认 450MHz，混合流程默认 675MHz -> 1481ps）。`dpm-asic-flow` 与
  SDC 用同一套规则把频率取整到整数 ps，综合的 ABC `-D` 与 SDC 周期因此一致；
* setup uncertainty：纯 HD 默认 0.3ns，混合流程默认 0.25ns；hold uncertainty
  固定 0.1ns，时钟 transition 0.1ns；
* 两个时钟按异步时钟组处理（`set_clock_groups -asynchronous`）：控制器内部用
  `CdcToggleHandShake` 做跨域；
* `extSig_*` / `intSig_*` / `srcLocked` / `resetn` 是不与采样时钟固定相位的异步输入，
  设为 false path，测量核内部有自己的同步链；
* AXI4-Lite 数据端口按 `clock` 约束 2ns 输入/输出延迟，输出负载 0.05pF。

### MCMM 与三个 corner

`asic/openroad/config.tcl` 同时读入 `ss_100C_1v60` / `tt_025C_1v80` /
`ff_100C_1v95` 三套 HD liberty；硬宏模式再给每个 corner 加一份宏接口 Liberty，
用同一个 SDC mode 定义 `ss` / `tt` / `ff` 三个 scene，主优化场景为 `ss`。`dpm-asic-flow synth` 在综合前会用
`dpm-prepare-pdk`（默认准备全部三个 corner）生成这些库；只跑 OpenROAD
阶段时，`config.tcl` 会检查库是否存在并给出明确错误。`06_report.tcl` 的最终报告
逐场景输出 setup/hold WNS/TNS 与功耗。`04_grt.tcl` / `05_drt.tcl` /
`06_report.tcl` 在 `read_db` 后都执行 `set_propagated_clock [all_clocks]`，
最终报告使用 propagated clock（含时钟树延迟）。

## 结果（本机实测）

以下默认流程（整片 HD、450MHz + PnR 调优）完整跑完综合、floorplan、place、CTS、
route 与 GDS，关键结果如下（ss corner 为主场景；OpenROAD 26Q4-2869，16 线程）。

综合与实现规模：

* 综合网表：**1776** 个标准单元，其中 13 个 `dlclkp_1` 自动时钟门控；无 lpflow 单元。
  分模块 ABC 的顶层目标 20000ps、PhaseMeter 目标 2222ps。
* floorplan：die **182.000um** 见方，161 个 IO 左右分布 `left 81 / right 80`（全部
  在 met3），tapcell 402 个，floorplan 后面积 `19517um^2`（62%）。
* CTS：`clock` 域 100 个 sink、`dspClock` 域 157 个 sink，2 个 clock net；
  8 个 ICG 拆成 39 份（共 44 个 clock gate）；CTS 后 ss WNS +0.231ns / hold
  +0.052ns，面积 20632um^2。
* 布线：详细布线 DRC 0 条，最终天线违规 0；route 后面积 **20744um^2**（66%
  利用率）。

MCMM 时序（`06_report` 从 final DB 重新读回，`set_propagated_clock` 已生效；单位 ns）：

| scene | setup WNS | hold WNS | setup TNS | hold TNS |
| --- | --- | --- | --- | --- |
| ss | **+0.196** | **+0.222** | 0 | 0 |
| tt | +1.057 | +0.085 | 0 | 0 |
| ff | +1.313 | +0.053 | 0 | 0 |

450MHz 的 segmented-clear removal 路径（`clearPipeline_r_14` → `block15/RESET_B`）
在 04 第一次 `repair_timing` 后 tt/ff hold 只有 -0.002/-0.009ns（第一次 hold
修复只插入 1 个 buffer 并报 `RSZ-0064`）。05_drt 在详细布线前、antenna 修复
之后从 fresh DB 重新 estimate 寄生，执行 `repair_timing -hold -hold_margin 0.05`，
插入 3 个 buffer，最终 hold 为 +0.222/+0.085/+0.053ns；route 后面积
20744um²，ss setup +0.196ns（仍为正）。

主场景 ss 的最差 setup 是 dspClock 域的 segmented-clear recovery 路径
（`clearPipeline_r_3` → `block4_cntBlock_0/RESET_B`）；hold/removal 最差是
`forceStop` 边沿检测链到 `pulseSig2` 同步链的 RESET_B。两者都与布局/CTS 的
时钟偏斜有关，具体数值以当前 `06_report.log` 为准。

功耗（默认活动率，MCMM 逐场景）：

| scene | 总功耗 |
| --- | --- |
| ss | 5.29mW |
| tt | 6.72mW |
| ff | 8.40mW |

电气规则：最终 `report_check_types` 无 max slew / max cap 违例；详细布线与天线
本身都是 0 违例；`check_antennas` 最终为 0。

具体数字以 `build/asic/openroad/06_report.log` 的最终报告为准。网表命名步骤
（`flatten -separator`、`rename -wire` / `rename -unescape`）只改变最终 Verilog
的名字，不改变综合后的单元类型与数量。同一配置的多次独立运行会因多线程布局有
0.2ns 量级的波动，签核时要在这些数字之外留 margin。

日志里还有几类可解释的告警：`IFP-0028`（core 左下角按 site/row 对齐）、`GPL-0302`
（目标密度低于最小可行密度，placer 会自动调整）、`RSZ-0104`（AXI 高位地址与
`awprot`/`arprot` 悬空——RTL 只按 `addr[5:2]` 译码）、`STA-2402`（没有激励时功耗
活动率传播不收敛）。`RSZ-0062` / `RSZ-0064` 只出现在 04 的第一次修复：
antenna 修复后的 hold 由 05_drt 开头的独立修复补修，最终 06_report 的 setup/hold 都为正。
硬宏模式的信号 pin 分在右边 met3 + 上边 met2，分别重排到 HD met3/met2
兼容的 1.36um/1.38um 网格；默认 4um channel 的 RMP 摆放后 72/72 个 pin
都在对应层轨道上，因此没有 `MPL-0002`。190um core 上 RMP 会把 target_util
从 0.78 调整到 0.9728，留下 `MPL-0055` 一条信息性告警。PDN 的 `PDN-0110` 与
顶层 `DRT-0419` 在 190um core + 对齐 pin + met5 相位对齐后均为 0。

## PnR 调优开关与 PPA 扫描

默认值就是当前 PnR 调优组合（纯 HD 450MHz、混合流程 675MHz/0.25ns）；需要回到未调优配置时，用对应的 `--no-*` 或
零值逐项关闭（例如 `--no-virtual-cts --place-resynth-iters 0`）。优先级是显式命令行
参数 > `DPM_*` 环境变量 > 内置默认值。开关项统一成对出现（argparse 的
`BooleanOptionalAction`），例如 `--virtual-cts` / `--no-virtual-cts`。

| CLI | 环境变量 | 作用 | 默认 |
| --- | --- | --- | --- |
| `--timing-driven-place` / `--no-timing-driven-place` | `DPM_TIMING_DRIVEN_PLACE` | `global_placement -timing_driven` | 关（虚拟 CTS / 迭代 resynth 会自动打开） |
| `--timing-driven-repair` / `--no-timing-driven-repair` | `DPM_TIMING_DRIVEN_REPAIR` | 布局时保留时序修复（隐含 `--timing-driven-place`） | 关 |
| `--virtual-cts` / `--no-virtual-cts` | `DPM_VIRTUAL_CTS` | 布局时构建轻量虚拟时钟树，用估计 clock latency 参与时序驱动布局 | 开 |
| `--virtual-cts-max-skew-fraction` | `DPM_VIRTUAL_CTS_MAX_SKEW` | 虚拟时钟树最大插入延迟占周期比例 | 0.05 |
| `--grt-critical-nets` | `DPM_GRT_CRITICAL_NETS` | `global_route -critical_nets_percentage` | 20 |
| `--repair-setup-margin` | `DPM_REPAIR_SETUP_MARGIN` | `repair_timing -setup_margin`（ns） | 1.0 |
| `--repair-hold-margin` | `DPM_REPAIR_HOLD_MARGIN` | `repair_timing -hold_margin`（ns） | 0.05 |
| `--gate-cloning` / `--no-gate-cloning` | `DPM_GATE_CLONING` | 允许 `repair_timing` 做 gate cloning | 开 |
| `--place-resynth-iters` | `DPM_PLACE_RESYNTH_ITERS` | 布局阶段重复 resynth + 增量布局的次数（纯 HD 与宏 block） | 2 |
| `--place-resynth-mode` | `DPM_PLACE_RESYNTH_MODE` | 迭代 resynth 模式（plain/anneal/genetic） | anneal |
| `--resynth-iters` | `DPM_RESYNTH_ITERS` | 每次 resynth 搜索的 ABC 脚本迭代数 | 200 |
| `--resynth-initial-ops` | `DPM_RESYNTH_INITIAL_OPS` | 初始 ABC 脚本的操作数 | 3 |
| `--resynth-revert-after` | `DPM_RESYNTH_REVERT_AFTER` | 退火连续变差多少次后回退 | 50 |
| `--resynth-seed` | `DPM_RESYNTH_SEED` | 搜索随机种子 | 1 |
| `--resynth-temp` | `DPM_RESYNTH_TEMP` | 退火初始温度；不传则用最差端点的 required arrival time | — |
| `--resynth-population-size` | `DPM_RESYNTH_POPULATION_SIZE` | 遗传算法种群大小 | 8 |
| `--useful-skew` / `--no-useful-skew` | `DPM_USEFUL_SKEW` | `clock_tree_synthesis -useful_skew` | 关 |
| `--macro-utilization` | `DPM_MACRO_UTILIZATION` | 硬宏 block 的 floorplan 利用率（%） | 60 |
| `--macro-density` | `DPM_MACRO_DENSITY` | 硬宏 `global_placement -density` | 0.58 |
| `--macro-abc-target-scale` | `DPM_MACRO_ABC_TARGET_SCALE` | 硬宏 ABC `-D` 相对 dspClock 周期的倍数 | 1.7 |
| — | `DPM_MACRO_TARGET_UTIL` | 顶层 RMP 的标准单元目标利用率 | 0.78 |
| — | `DPM_MACRO_MIN_CHANNEL` | 顶层 RMP 的宏四周 channel（um） | 4.0 |
| — | `DPM_MACRO_USEFUL_SKEW` | 硬宏 CTS `-useful_skew`（0/1） | 0 |
| — | `DPM_MACRO_VIRTUAL_CTS` | 硬宏布局 `-virtual_cts`（0/1） | 0 |
| — | `DPM_MACRO_VIRTUAL_CTS_MAX_SKEW` | 硬宏虚拟时钟树最大 skew 占比 | 0.05 |
| — | `DPM_MACRO_REPAIR_SETUP_MARGIN` | 硬宏 `repair_timing -setup_margin`（ns） | 0.2 |
| — | `DPM_MACRO_REPAIR_HOLD_MARGIN` | 硬宏 `repair_timing -hold_margin`（ns） | 0 |
| — | `DPM_MACRO_GRT_CRITICAL_NETS` | 硬宏 `global_route -critical_nets_percentage` | 0 |
| — | `DPM_MACRO_CTS_ROOT_BUF` / `DPM_MACRO_CTS_BUF_LIST` | 硬宏 CTS 根 buffer / buffer 集合 | `clkbuf_8` / `4,8,16` |
| — | `DPM_MACRO_CTS_CLUSTER_DIAMETER` | 硬宏 `-sink_clustering_max_diameter`（um，0 不传） | 0 |
| `--retime` / `--no-retime` | `DPM_RETIME` | 使用 `synth_retime.ys` 做 ABC 跨寄存器 retime | 关 |
| `--threads` | `DPM_THREADS` | OpenROAD 线程数 | 0（自动） |
| `--phasedet-macro` / `--no-phasedet-macro` | `DPM_PHASEDET_MACRO` | 675MHz 默认流程：PhaseMeter 做 HS hard macro，顶层 HD | 关 |

单独跑某个 Tcl 阶段时也可以直接 `export DPM_*`；例如：

```bash
DPM_VIRTUAL_CTS=1 DPM_REPAIR_SETUP_MARGIN=0.5 \
    uv run dpm-asic-flow all
```

两个可选实验入口不参与交付基线：

* `--retime` 选择 `asic/synth/synth_retime.ys`：异步复位/置位 FF 与 `DspCounter`
  流水线在 ABC 前预映射成库单元，CE 交给 `abc -dff`。`DspCounter` 的流水线寄存器
  带 `abc_retime = "false"` 属性，避免 ABC 把分段流水线拆平。当前默认综合仍用
  `synth.ys`；450MHz 在 16×2 流水线 + 异步清零后已收敛，不依赖 retime。
* `--useful-skew` 在新 OpenROAD 上可用，但本设计全是标准单元、没有 macro sink，
  CTS 建的是扁平树，realization 没有可处理的 macro 层级，实际是 no-op；默认关闭。

### 675MHz 宏 block 的 PPA 扫描与默认取值（2026-11-28）

下表的最优点（util 60 + ABC 1.7×）就是当前 675MHz 流程的默认取值（宏
`MACRO_UTILIZATION 60` / 顶层 `--macro-core-utilization 76` / RMP
`DPM_MACRO_TARGET_UTIL 0.78` / `DPM_MACRO_ABC_TARGET_SCALE 1.7`）。

宏 block 单独跑（`01_floorplan` → `06_report`，675MHz / 0.25ns uncertainty，
最终报告从 final DB 重新读回）。同一配置重复跑得到逐位相同的结果，所以下表
小于 20ps 的差异也是真实的，不是布局噪声。

| 实验 | 布局参数 | 宏单元面积 um² | footprint um | ss setup | ss hold | 结论 |
| --- | --- | --- | --- | --- | --- | --- |
| 基线 | util 50 / dens 0.58 / ABC 1.0 | 8246 | 119.6 | +0.096 | +0.178 | — |
| util 60 | util 60 | 8147 | 109.2 | +0.101 | +0.179 | footprint -8.7%，时序不降 |
| util 65 | util 65 | 8205 | 104.9 | +0.084 | +0.179 | footprint -12.3%，时序 -12ps |
| util 70 | util 70 | 8205 | 101.1 | +0.068 | +0.175 | footprint -15.5%，时序 -28ps |
| dens 0.52 | util 60 / dens 0.52 | 8147 | 109.2 | +0.101 | +0.179 | 与 dens 0.58 逐位相同 |
| dens 0.64 | util 60 / dens 0.64 | 8161 | 109.2 | +0.053 | +0.171 | 时序 -48ps，变差 |
| ABC 1.7× | util 50 / ABC 2518ps | 8018 | 118.7 | +0.095 | +0.179 | 面积 -2.8%，时序持平 |
| **util 60 + ABC 1.7×** | **util 60 / ABC 2518ps** | **8010** | **108.4** | **+0.115** | **+0.175** | **采用**：面积 -1.7%、ss setup +14ps |
| ABC 0.54× | util 60 / ABC 800ps | 9502 | 115.6 | +0.060 | +0.178 | upsizing 面积 +17%，更差 |
| ABC 3000/5000ps | util 60 / `-D` 更大 | 8010 | 108.4 | +0.115 | +0.175 | 2500ps 以上已饱和，结果相同 |
| 无 FSM 重编码 | util 60 / `synth -nofsm` | 8246 | 108.7 | **-0.184** | +0.177 | 二进制 FSM 违约，不可用 |
| useful skew | util 60 / `-useful_skew` | 8147 | 109.2 | +0.101 | +0.179 | CTS 的 LP 预算为 0，实际 no-op |
| virtual CTS | util 60 / `-virtual_cts` | 8225 | 109.2 | +0.089 | +0.179 | 面积 +1%、时序 -12ps，更差 |
| repair margin | util 60 / setup margin 0.5 | 8893 | 109.2 | +0.097 | +0.181 | 面积 +9%、时序不变，更差 |
| GRT critical nets | util 60 / 20% | 8147 | 109.2 | +0.101 | +0.179 | 无拥塞，实际 no-op |
| CTS root buf 16 | util 60 / `clkbuf_16` | 8137 | 109.2 | +0.096 | +0.178 | 面积 -10um²、时序 -5ps，持平 |

可选编译顺序（`dfflibmap` 放在 ABC 之前 vs 之后）也扫过：把 `abc -dff` 放到
`dfflibmap` 之前能让 ABC 看到寄存器边界，但宏内 157 个 FF 分属 19 个异步复位
域，ABC 按域分别映射后共享逻辑被复制，单元数 435 → 884（默认 ABC 脚本；
ABC 的 `buffer` 会给每个寄存器 D 端插缓冲，需要自定义脚本去掉），面积接近翻倍，
因此不采用。

宏 block 的耗时特征：`01_floorplan` 3s、`02_place` 1s、`03_cts` 1s、`04_grt` 4s、
`05_drt` 20~40s、`06_report` 3s（16 线程，16 核机器）。

#### 宏 PDN 的 met5 相位（footprint 收缩的前置条件）

util 60 的宏本身时序更好，但旧流程在顶层 `05_drt` 的 `check_power_grid` 会
失败（`PSM-0069`，VDD 或 VSS 出现孤岛；`01_floorplan` 的 `pdngen` 不报
`PDN-0110`）。原因不是 footprint 本身，而是**宏的 met5 电源引脚与顶层 met5
条带的相对相位**：

* 两者都是 1.6um 宽、13.6um 交错排列；宏在 `(4.4,5.1)` 时引脚中心在
  18.71/32.31/…um，顶层条带在 16.32/29.92/…um，中心只差 2.39um（边到边
  0.79um）；
* 宏的引脚靠 pdngen 的 `MacroEdgeConnectionStraps` 连接：没打上孔的引脚沿
  自身长度（met5，向东）长到最近的同网 met4 条带。生长走线所在的那条 met5
  通道离顶层 met5 条带只有 0.79um，小于同层 1.6um 间距，会被当成 obstruction
  切掉，引脚就接不上；PSM 又从宏孤立的 met5 节点起步，于是整片都判为不连通
  （报出来的是顶层一片 li1 形状和器件，容易误判成顶层 PDN 坏了）。
* 两个修法缺一不可：宏的 met5 条带用 `-extend_by 0.4` 铺到 die 边界（让两端
  都是“出口”，生长方向才会选到东侧），顶层再用 `macro_top_met5_offset` 把
  met5 条带挪到引脚正中间（各 6.8um，生长通道两侧各留 5.2um）。该偏移按宏
  的实际摆放位置和方向实时计算，所以换 footprint/换 core 都不需要改常数。

修好后 util 60（footprint 108.4um）的顶层 `PDN-0110` 为 0、`PSM-0040` 全连通、
DRC/天线 0。顶层 core 也跟着压：180um core 会在 RMP 阶段报 `MPL-0040`，
所以 die 停在 194um（core 190，route 后利用率 74%、routability 0.82，
比 die 204um 的 66%/0.75 更紧但仍一次布通）。

## 签核分析（DRC / LVS / IR / EM）

`uv run dpm-asic-signoff`（实现 `asic/flow/dpm_asic_flow/signoff.py`）把流程产物送进
三套签核工具。所有输入都来自 `dpm-asic-flow`；`--design hd450` 分析 450MHz 整片，
`--design macro675` 同时分析 675MHz 顶层与宏 block（宏用 HS 库与宏自己的 DB）。

| 检查 | 工具与输入 | 口径 |
| ---- | ---------- | ---- |
| layout DRC | magic（sky130A tech，CIF 规则）+ KLayout `sky130A_mr.drc`（FEOL/BEOL/offgrid），输入 `dpm_asic.gds` / `phase_meter_macro.gds` | magic 给每单元计数并逐条列顶层规则；KLayout 写 RDB（规则/单元/坐标） |
| LVS | magic 从 `final.def` + LEF 提取顶层连线（单元/宏按 LEF blackbox），netgen 与 `final.v` 比对 | 只比对顶层连接；两侧 VNB/VPB 等 well pin 丢弃，不做单元内部晶体管级比对 |
| IR / EM | OpenROAD psm：读 `final.odb` + ss/tt/ff liberty，按 `--corner`（默认 ff）建 scene、`estimate_parasitics -global_routing` 后 `analyze_power_grid -source_type FULL` | 无 pad/bump，所有 met5 节点视为理想电源；`-enable_em` 输出每段电流 |

```bash
uv run dpm-asic-flow all                     # 450MHz 整片 HD
uv run dpm-asic-signoff --design hd450       # 分析 build/asic/openroad 下的当前产物

uv run dpm-asic-flow all --phasedet-macro    # 675MHz 宏流程
uv run dpm-asic-signoff --design macro675    # 顶层 + 宏 block

# 对保存下来的快照分析（本仓库的分析快照在 build/asic/signoff/<design>/）
uv run dpm-asic-signoff --design macro675 --run-dir build/asic/signoff/macro675
```

输出在 `build/asic/signoff/<design>/`：`top/`、`macro/` 下是原始日志与报告
（`magic_drc.log`、`klayout_drc.xml`、`netgen.log`/`netgen.out`、`power.log` 及
`*_voltage.csv`/`*_em.csv`），`summary.md` / `summary.json` 是汇总。magic/netgen 不在
PATH 时依次用 `DPM_MAGIC`/`DPM_NETGEN` 与 `~/Toolchains/...`；magic 的规则文件从
`--pdk-root`（默认 `~/open-pdks/sources`）取，LEF/liberty 从 `--pdk` 取。

### 结果（当前 RTL 快照，ff corner / 1.8V）

| 项目 | 450MHz 整片 HD | 675MHz 宏 block | 675MHz 顶层 |
| ---- | -------------- | --------------- | ----------- |
| magic DRC（顶层单元） | **0** | **0** | **0** |
| KLayout DRC | **0** | **0** | **0** |
| LVS | match（1623/1623 devices，1681/1681 nets） | match（438/438，442/442） | match（1177/1177，1297/1297） |
| IR 最差压降 VDD / VSS | 0.328mV / 0.144mV（0.018% / 0.008%） | 1.07mV / 0.572mV（0.06% / 0.03%） | 0.035mV / 0.022mV（0.002% / 0.001%） |
| psm 建模功耗 / `report_power` ff | 3.92mW / 8.40mW | 10.6mW / 18.8mW | 0.355mW / 0.676mW |
| EM 最大分段电流 VDD / VSS | 0.264mA / 0.157mA | 0.757mA / 0.457mA | 0.018mA / 0.020mA |

第一版签核暴露的问题已经修完，现在两个 block 的 GDS 级 DRC 都是 0，LVS 全部 match：

* **GDS 缺 pin 金属**：合并 GDS 时原先把 DEF pin 形状丢掉了，宏的 met3 pin 只剩
  0.3um 走线残端（magic/KLayout 报 `met3.6` 最小面积），顶层 HD 走线接 HS 宏 pin
  时还出现 `m2/m3` width/spacing 窄颈。现在 `07_gds.py` 默认把 DEF pin 按 drawing
  层写进 GDS（`--def-pins`；KLayout 默认会放到 `xx/22`，需要搬到 `xx/20`）。
* **met3 小孔**：两个右侧 macro pin 的 pin-access 走线围出了 0.18um² 的 met3 小孔
  （sky130 `m3.7` 要求孔面积 ≥ 0.2um²）。`07_gds.py` 的 `--fill-met3-holes` 用同层
  金属把 < 0.2um² 的孔填实；孔被同一块（同网络）金属完全包围，填实不改变连接。
* **PDK 单元缺陷**：magic 的 `licon.8a` 来自 `sky130_fd_sc_hd__a2111oi_0`
  （open_pdks 已修订该单元版图，本仓库的 PDK 快照仍是旧版）。`dpm-prepare-pdk`
  把它从综合 liberty 去掉，`config.tcl` 用 `set_dont_use` 禁止 OpenROAD 再引入；
  450 设计里它被 `a2111oi_1` 替代，代价是 ss setup +0.212→+0.196ns（仍为正）、
  面积 +105um²。

口径与限制：

* DRC 在合并 GDS（含 pin 金属与填孔）上做，KLayout 用官方 FEOL/BEOL/offgrid 全
  规则；magic 还会在 via 单元/LEF 抽象上保留 cell 级的“最小面积”计数，这些不是
  实例几何（顶层计数为 0），不作为设计违例。
* LVS 是顶层连线签核（单元/宏 blackbox），不覆盖单元内部晶体管级版图，也不检查
  well/substrate（VNB/VPB 两侧丢弃）。
* IR 用 `-source_type FULL`（所有 met5 节点理想电源），没有 pad/bump/封装模型；
  psm 的 Total power 只统计它建模的电流（比 `report_power` 低，例如宏 block
  10.6mW vs 18.8mW），IR 是乐观下界。签核级 IR 需要封装模型与 RCX 寄生。
* sky130 PDK 规则文件不提供 EM 电流密度 limit，psm 只输出最大/平均分段电流，
  本仓库不做 EM 违例判定；要签核 EM 需要 foundry 的电流密度规则。

## 已知限制

* 综合固定用 ss、OpenROAD 已覆盖 ss/tt/ff 三个 corner 的 MCMM 时序检查；没有更多
  工艺角、电压/温度点或模式组合。
* DRC/LVS 已可用且当前为 0：`uv run dpm-asic-signoff` 跑 magic/KLayout layout DRC
  与 magic+netgen 顶层 LVS（见「签核分析」）。仍有口径限制：LVS 不做单元内部
  晶体管级比对；magic 的 cell 级 via/LEF 抽象计数不在顶层计数里。
* 675MHz 混合流程（`--phasedet-macro`）两个 block 都收敛到 DRC/天线 0，但宏接口 Liberty
  没有时序弧（接口全部异步），顶层 STA 不覆盖宏内部路径；宏内部 dspClock 时序单独
  签核。另有宏 bus 引脚连接与宏 PDN 连接的限制，详见
  「PhaseMeter HS 硬宏（675MHz 默认流程）」的「已知限制」。
* IR/EM 由 `uv run dpm-asic-signoff` 用 OpenROAD psm 分析（`-source_type FULL`、
  psm 只建模部分电流、无封装模型、PDK 无 EM limit 可判），结果见「签核分析」；
  PDN 仍只是基本供电网格。
* 宏 footprint 在 util 60 上是 108.4um；更小的 footprint（65%/70%）宏 block
  自身能收敛，但 ss setup 掉到 0.084/0.068ns，低于 0.1ns 的签核目标，而且顶层
  的宏 PDN 相位要重新核对（顶层 met5 条带偏移按摆放位置实时算，理论上自洽，
  但 65% 以上未实测）。
* 最终时序用 `estimate_parasitics -global_routing` 估计互连寄生，没有接入签核级
  RCX/SPEF；换一种寄生估计方式 WNS 会有 0.1ns 量级的差别（互连占比 <0.5%），
  正式签核应使用校准后的 RCX/SPEF。
* route 阶段已用 propagated clock 做 MCMM 报告；当前默认流程 ss setup 余量
  +0.196ns、ff hold +0.053ns，上板/签核前仍需按实际时钟抖动与 OCV 复核。
* 计数器没有输出对齐延迟链，段间进位要传播 `depth - 1` 拍（当前 16 段 → 15 拍）：
  撤销使能后这段时间内读到的完整计数值可能偏低；当前 `PhaseMeter` 的停止响应延后同样
  拍数，实际读数又发生在慢时钟域的响应握手里，不会落在进位传播窗口内。如果后续加入更短
  的测量或直接观测 `DspCounter`，需要自己等够 `depth - 1` 拍。
* 综合是扁平网表，不保留模块层次；展平时用 `_` 把层次路径编进信号名
  （`controller_phaseMeter_...`），私有组合节点是 `u_NNNN_`。OpenROAD 的
  `final.v` 同样是扁平网表，只是去掉了 filler/tapcell。ASIC 流程不参与 Vivado
  的 IP 打包。

## 与 FPGA 流程的关系

平台由生成主类显式选择，不注入任何宏：

* `./mill emit DigitalPhaseMeterTop` 生成 FPGA 实现到 `build/chisel/DigitalPhaseMeterTop/`；
* `./mill emit DigitalPhaseMeterTopA` 生成 ASIC 实现到
  `build/chisel/DigitalPhaseMeterTopA/`。

Vivado/Verilator/xsim 消费前者，本目录消费后者；两份产物各自是独立的顶层模块，
没有平台分支文件，也没有模块名后缀。`disallowPackedArrays` 与 state 上的
`fsm_encoding` 是全局 firtool 选项 / RTL 属性，对两份产物都生效；两条流程各自按
自己读到的那份 RTL 综合，不需要定义平台宏。
