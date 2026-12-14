# ASIC 实现（Yosys + OpenROAD，sky130 HD 顶层 + PhaseMeter HS 硬宏，675MHz）

本目录把 Chisel 显式生成的 ASIC 变体 `DigitalPhaseMeterTopA` 从 SystemVerilog 做到
sky130 的 **routed DEF / ODB**，并可选用 KLayout 合并出 GDS。它是与 FPGA（Vivado）
流程并列的一条独立实现路径，不改动 `src/` 的 RTL。

两条交付路径：

* **675MHz / PhaseMeter HS 硬宏 + 顶层 HD**（默认）：`uv run dpm-asic-flow all`。
  默认参数：宏利用率 60%、顶层 core 200um / die 204um、RMP `target_util` 0.78、
  宏 ABC 1.7× 周期；默认综合先搜索/复用硬宏与顶层 HD 的 ABC 脚本（缓存分别在
  `build/asic/abc_search/` 与 `build/asic/abc_search_top/`）：宏搜索脚本下
  ss setup **+0.156ns**、宏最终设计面积 **8070um²**；顶层按综合面积搜索后
  最终设计面积 **27332um²**、ss setup **+11.980ns**、hold **+0.402ns**，
  两个 block 的详细布线 DRC/天线均为 0；
* **675MHz + 四边 padframe**：`uv run dpm-asic-flow all --padframe`。
  在 675MHz 宏流程外面再套一层 `--padframe` 的四边 pad 环，PhaseMeter 宏由
  RTLMP 摆进 padframe 的 core，宏电源经 macro PDN grid 接到 `VDDC`/`VSS`。
  die 686.6 x 726um，KLayout DRC 0、LVS match。
  细节与结果见「Padframe 模式」。

PhaseMeter 固定做成独立的 sky130 HS hard macro，顶层保持 HD，通过 macro LEF 抽象与
接口 Liberty 例化。宏和顶层各自用自己的行/轨道网格，两个 block 的详细布线、DRC 与
天线都收敛；宏内部时序在宏自己的流程里按 `DPM_DSP_FREQ_MHZ` 签核（675MHz /
0.25ns uncertainty）。综合固定使用 `ss_100C_1v60`（时序感知），OpenROAD 用 ss/tt/ff
三个 corner 做 MCMM 时序检查。

## 快速开始

`asic/flow` 是仓库根 uv workspace 的成员，入口装进同一个根 `.venv`（不单独建虚拟环境）：

```bash
# 仓库根，一次性
uv sync

uv run dpm-asic-flow                 # 675MHz 宏流程：综合 + floorplan + place + CTS + route + final report + GDS
uv run dpm-asic-flow synth           # 只跑到 ASIC 综合网表（会先执行 ./mill emit DigitalPhaseMeterTopA / PhaseMeterA）
uv run dpm-asic-flow floorplan       # 从综合网表开始，先建宏，再 floorplan + IO + tapcell + PDN
uv run dpm-asic-flow place
uv run dpm-asic-flow cts
uv run dpm-asic-flow route-opt       # 全局布线 + GRT 寄生修复 + 预布线天线修复
uv run dpm-asic-flow route           # antenna 后 hold 修复 + 详细布线 + 填充 + 最终报告
uv run dpm-asic-flow gds             # final.def + PDK 单元 GDS -> dpm_asic.gds

# 默认综合流程会自动搜索/复用硬宏与顶层 HD 的 ABC 脚本：缓存元数据分别在
# build/asic/abc_search/cache.json 与 build/asic/abc_search_top/cache.json，
# 命中时跳过搜索并打印报告
uv run dpm-asic-flow synth
uv run dpm-asic-flow synth --force-abc-search   # 忽略硬宏缓存强制重搜
uv run dpm-asic-flow synth --no-abc-search      # 硬宏回到标准 abc
uv run dpm-asic-flow synth --force-top-abc-search  # 忽略顶层缓存强制重搜
uv run dpm-asic-flow synth --no-top-abc-search     # 顶层回到标准 abc
uv run dpm-asic-flow synth --abc-search-iters 60 --abc-search-seed 2  # 改超参数触发重搜

# 也可以单独运行搜索器（与默认流程共用同一个缓存目录）
uv run dpm-asic-abc-search
uv run dpm-asic-abc-search --metric synth --iters 120   # 只按综合面积搜索，更快
uv run dpm-asic-abc-search --force                      # 忽略缓存强制搜索
uv run dpm-asic-abc-search --target top                 # 顶层 HD，固定按综合面积搜索
uv run dpm-asic-abc-search --target top --force

# 675MHz + 四边 padframe：PhaseMeter HS 硬宏摆进 padframe core
uv run dpm-asic-flow all --padframe
uv run dpm-asic-flow synth --padframe
uv run dpm-asic-flow floorplan --padframe
uv run dpm-asic-flow place --padframe
uv run dpm-asic-flow cts --padframe
uv run dpm-asic-flow route-opt --padframe
uv run dpm-asic-flow route --padframe
uv run dpm-asic-flow gds --padframe

# 单独关闭某项调优（例如虚拟 CTS 与布局迭代 resynth）
uv run dpm-asic-flow all --no-virtual-cts --place-resynth-iters 0

# 换目标频率：dspClock 频率由 DPM_DSP_FREQ_MHZ 控制（默认 675MHz），
# 宏综合的 ABC 目标和 OpenROAD 的 SDC 都读同一个变量
DPM_DSP_FREQ_MHZ=600 uv run dpm-asic-flow all

uv run dpm-prepare-pdk                # 准备 HD/HS 的全部 corner（ss/tt/ff）
uv run dpm-prepare-pdk --corner ss_100C_1v60   # 也可以只准备指定的一个或多个 corner
# padframe 的 IO 派生 LEF 与最小 Liberty 由 dpm-asic-flow --padframe 生成到 build/asic

# 激活根 .venv 后也可以直接调用
. .venv/bin/activate
dpm-asic-flow --help

# 调试入口
uv run python -m dpm_asic_flow --help
```

根 `pyproject.toml` 通过 `[tool.uv.workspace]`、`asic` 依赖组与
`[tool.uv.sources] dpm-asic-flow = { workspace = true }` 把它装进根 `.venv`；
`asic/flow/pyproject.toml` 注册 `dpm-asic-flow` / `dpm-asic-abc-search` /
`dpm-prepare-pdk` / `dpm-asic-signoff` 四个 console script，运行时无第三方依赖。

`uv run dpm-asic-flow synth` 会先运行 `./mill emit DigitalPhaseMeterTopA`（padframe
模式是 `DigitalPhaseMeterPadFrame`）和 `./mill emit PhaseMeterA`，再把
`build/chisel/<Top>/filelist.f` 改写成本流程用的 `build/asic/synth/filelist.f`；
同时用 `dpm-prepare-pdk` 准备 `ss_100C_1v60` / `tt_025C_1v80` / `ff_100C_1v95`
三个 corner 的 **HD 与 HS** liberty（HS 只供 PhaseMeter 硬宏 block 使用）。
综合只用 ss，OpenROAD 三个都读，分别建立 ss/tt/ff 三个 scene（MCMM）。

工艺库默认 `/home/luo/skywater-pdk`，可用 `--pdk` 覆盖：

```bash
uv run dpm-asic-flow --pdk /path/to/skywater-pdk
```

`--corner` 接受一个或多个 corner，默认准备流程需要的全部三个（`ss_100C_1v60` /
`tt_025C_1v80` / `ff_100C_1v95`）；`DPM_CORNER`（空格或逗号分隔）可覆盖这个默认列表。

评估/调参时用 `--utilization`（padframe 数字 core 的 floorplan 利用率百分比，默认 60）、
`--macro-core-utilization`（顶层 core 的面积利用率百分比，默认 76）、
`--place-density`（默认 0.60）、`--sdc`（替换 OpenROAD 用的默认 SDC）。
宏 block 另有三项：`--macro-utilization`（宏 floorplan 利用率，默认 60）、
`--macro-density`（宏布局密度，默认 0.58）、`--macro-abc-target-scale`
（宏 ABC `-D` 相对周期的倍数，默认 1.7）。
`dspClock` 的目标频率由环境变量 `DPM_DSP_FREQ_MHZ` 决定（默认 675MHz）：
宏综合用它生成 Yosys 的 ABC 目标，OpenROAD 的 SDC 也读同一个变量，两边用同一套
ps 取整规则（675MHz -> 1481ps）。只跑 OpenROAD 阶段时要 export 与综合时相同的值。
其余调优开关见下文「PnR 调优开关」，它们同样转成 `DPM_*`；优先级是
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
LEF 合并、天线属性补全与 padframe IO Liberty 派生；真实 PDK 与工具链验证仍按上面的
阶段命令手工执行。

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
│   ├── tests/test_abc_search.py # ABC 脚本搜索的纯 Python 测试
│   └── dpm_asic_flow/
│       ├── cli.py             # 按阶段编排 mill/Yosys/OpenROAD/KLayout
│       ├── abc_search.py      # 硬宏/顶层 HD 的 GIA ABC 脚本搜索（模拟退火）与 PPA 评估
│       ├── prepare_pdk.py     # 各 corner liberty、合并 PDK LEF、补天线二极管属性、padframe IO 派生 LEF/Liberty 与电源 blackbox
│       └── paths.py           # 仓库根识别、build/asic 目录与阶段列表
├── synth/
│   ├── synth.ys               # Yosys：read_slang + synth -noabc + 展平/命名，映射交给 map.tcl
│   ├── synth_padframe.ys      # padframe+core 一起综合；Chisel 顶层，pad 作 blackbox、常量走 hilomap
│   ├── map.tcl                # HD 映射；硬宏模式把 PhaseMeter 转 blackbox
│   ├── check_libs.tcl         # 综合后自检：库使用、时钟门控、无残留内部单元
│   ├── abc.constr             # HD ABC 时序约束（输入驱动 / 输出负载）
│   ├── abc_macro.constr       # HS 硬宏 ABC 时序约束
│   ├── abc_eval_macro.tcl     # 候选脚本的快速 PPA 评估（floorplan + GPL + 布局）
│   ├── synth_macro.ys         # PhaseMeter HS 硬宏的综合入口（纯 HS）
│   └── macro_map.tcl          # 硬宏的 HS clockgate/dfflibmap/ABC/hilomap 与自检
├── padframe/                  # README 用的 padframe 版图截图（IO 最小 Liberty 由
│   ├── floorplan.svg          # dpm-prepare-pdk 从 PDK LEF 生成到 build/asic；padframe
│   └── floorplan675.svg       # 顶层由 Chisel 生成：src/PadFrame.scala、src/Pad.scala
│                              # 与 EmitDigitalPhaseMeterPadFrame）
└── openroad/
    ├── config.tcl             # 公共路径、HD MCMM scene、按 IO_SIDES 摆 IO 的 proc
    ├── macro_top.tcl          # 顶层 HD + 宏：core 估算、RTLMP 摆放、bus 引脚补连、
    │                          # met4/met5 条带相位、摆放/引脚对齐自检
    ├── tracks.tcl             # sky130 HD 轨道
    ├── rc.tcl                 # 层 RC 估计
    ├── pdn.tcl                # 标准单元 PDN（macro PDN；padframe 追加 pad 电源连接）
    ├── padframe.tcl           # padframe：四边 pad 环/核心尺寸、place_pad、四边电源 bus/strap/ring
    ├── 01_floorplan.tcl       # 顶层 HD + 宏 / padframe floorplan
    ├── 02_place.tcl           # 全局布局、修复、详细布局、可选迭代 resynth
    ├── 03_cts.tcl             # 时钟树、CTS 后修复
    ├── 04_grt.tcl             # 全局布线、GRT 寄生修复、预布线天线修复，保存带 guide 的 04_grt.odb
    ├── 05_drt.tcl             # antenna 后 hold 二次修复、详细布线、填充、写 final.v（不再全局布线）
    ├── 06_report.tcl          # fresh 读 final DB，最终 DRC/天线、MCMM 时序与功耗报告
    ├── 07_gds.py              # KLayout DEF + GDS 合并（含 LEF→GDS 层映射与 .lyp 生成）
    ├── check_pins.py          # 检查 IO 是否落在 IO_SIDES 指定的边（--padframe 检查四边 pad 环）
    ├── dpm_asic.sdc           # 时钟、IO delay、跨域 max_delay 与 false path
    ├── dpm_asic_padframe.sdc  # padframe 顶层：p_* pad 端口上的时钟/UART/跨域约束
    ├── phase_meter_macro.sdc  # 硬宏内部签核约束（单时钟 clock，接口异步）
    ├── phase_meter_macro_etm.sdc # 硬宏 ETM 提取约束（不 false-path 接口）
    └── macro/                 # PhaseMeter HS 硬宏的独立流程
        ├── config.tcl         # HS LEF/liberty、unit site、HS 轨道、宏 PDN 与 ETM 路径
        ├── 01_floorplan.tcl   # unit site floorplan、左右 met3 引脚、tapcell、HS PDN、LEF 抽象
        ├── 02_place.tcl       # 宏内全局布局、修复、可选迭代 resynth
        ├── 03_cts.tcl         # 宏内 HS 时钟树、CTS 后修复
        ├── 04_grt.tcl         # 宏内全局布线、GRT 修复、预布线天线修复，写带 guide 的 macro_04_grt.odb
        ├── 05_drt.tcl         # fresh 读 04 的 DB，详细布线、天线、filler，导出 final DEF/ODB/LEF/网表
        ├── 06_report.tcl      # fresh 读 final DB，做最终 MCMM/功耗/DRC 报告
        └── 07_etm.tcl         # fresh 读 final DB，提取 ss/tt/ff 三份 ETM Liberty
```

运行产物在 `build/asic/`（已被 `.gitignore` 忽略），ASIC SV 输入在
`build/chisel/DigitalPhaseMeterTopA/`。主要文件：

| 文件 | 内容 |
| ---- | ---- |
| `build/chisel/DigitalPhaseMeterTopA/filelist.f` | `./mill emit DigitalPhaseMeterTopA` 的 ASIC filelist（本流程的输入） |
| `build/asic/synth/filelist.f` | 去掉 `verification/`、路径相对 `filelist.f` 所在目录的综合 filelist（`read_slang -F` 读取） |
| `build/asic/synth/dpm_asic_synth.v` | 映射到 sky130 标准单元的综合网表 |
| `build/asic/synth/yosys.log` | Yosys 完整日志（clockgate 选择、单元统计） |
| `build/asic/abc_search/best.abc` | ABC 脚本搜索得到的最优硬宏脚本（可直接给 `--abc-script`） |
| `build/asic/abc_search/results.jsonl` | 搜索每个候选的脚本、面积、WNS、score 与日志路径 |
| `build/asic/abc_search_top/best.abc` | ABC 脚本搜索得到的最优顶层 HD 脚本（可直接给 `--top-abc-script`） |
| `build/asic/abc_search_top/results.jsonl` | 顶层搜索每个候选的脚本、面积与日志路径 |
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
| `build/asic/macro/phase_meter_macro_ss.lib` / `_tt.lib` / `_ff.lib` | 宏的 ETM Liberty（输入 setup/hold + clock→output 弧，按 corner 分开） |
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
  单独使用 `sky130_fd_sc_hs__ss_100C_1v60_synth.lib`。ss 是 675MHz 宏 setup 的
  最慢 corner，综合与实现的最紧约束保持一致。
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
* **ABC 分域时序映射**：顶层只有 50MHz 的 `clock` 域，`map.tcl` 对顶层统一用
  `abc -D 20000`；PhaseMeter 在映射前转成 blackbox，由 `synth_macro.ys` 单独综合，
  宏内部按 `DPM_DSP_FREQ_MHZ`（默认 675MHz -> 1481ps，ABC 目标再乘 1.7×）映射。
  这样顶层和宏各自用自己的时序目标，不再需要按模块选择 `-D` 的 Tcl 脚本。
* **`read_liberty -lib`**：为 `abc` 提供库单元的端口方向（否则会把所有引脚当成
  inout）。黑盒模块不会写进最终网表。
* **FSM pass**：`Utils.scala` 的 firtoolOpts 保留 Chisel 默认的 packed array，
  因此 FSM 的状态转移表会生成 `state <= _GEN[state]`，寄存器堆读 mux 也是
  `_GEN_0[addr]`；slang 前端把这些查找表降低成 `$bmux`。`fsm_detect` /
  `fsm_extract` 不认 `$bmux`，不处理时状态机不会被提取（日志里的
  “Doesn't look like a proper FSM”）。三个综合脚本（`synth.ys` /
  `synth_macro.ys` / `synth_padframe.ys`）因此在调用 `synth` 前显式做
  `proc` + `bmuxmap -pmux`，把 `$bmux` 展开成 `$pmux`；`synth` 的 coarse 阶段
  随后按 state 寄存器上的 `addAttribute(state, "fsm_encoding = \"auto\"")`
  提取并重编码两个状态机（当前为 one-hot）。用 `-pmux` 而不是默认的 `$mux`
  树，是为了保留并行 case 语义：两者功能等价，但 `$mux` 树会改变逻辑共享，
  实测顶层综合面积比 `-pmux` 多约 1.9%。
* **综合用 liberty**：`dpm-prepare-pdk` 生成去掉 `lpflow_*` 单元的副本。lpflow 是
  低功耗隔离单元，ABC 会把它们当普通逻辑使用，但其 SLEEP 控制/输出驱动不适合普通
  信号路径，容易在布线后留下 max transition 残余违例。
* **常量**：最后用 `hilomap -singleton` 接到 `sky130_fd_sc_hd__conb_1` 的 HI/LO，
  避免 OpenROAD 里出现不可布线的 `one_`/`zero_` 常量网；布局阶段再由
  `repair_tie_fanout` 拆分扇出。

当前综合网表共 1598 个 HD 标准单元（另有 1 个 PhaseMeter 宏实例），其中 304 个
`clkbuf_1`、155 个 `dfrtp_1`、9 个 `dfstp_1`、274 个 `dfxtp_1`、21 个
`dlclkp_1`。脚本末尾有三条自检：
`select -assert-any t:sky130_fd_sc_hd__dlclkp_1` 确认门控确实发生，
`select -assert-none t:$dff ...` 确认没有残留内部 FF 单元，
`select -assert-none t:$_*` 确认分域 ABC 没有漏掉组合单元。

## ABC 脚本搜索（`dpm-asic-abc-search`）

底层 `macro_map.tcl` / `map.tcl` 仍支持 Yosys 标准 `abc` pass 和它内置的
BLIF 脚本；`dpm-asic-flow` 的默认综合流程会分别自动搜索/复用硬宏与顶层 HD
的 ABC 脚本，再把 `abc_new` + 搜索结果交给对应映射。Yosys 的 `abc_new` pass 把设计
写成 XAIGER，用 GIA 命令 `&st` / `&dch` / `&syn2` / `&if` / `&synch2` 做
逻辑综合与标准单元映射，默认 "speed" 脚本为：

```text
&st; &dch -r; &nf; (&st; &syn2; &if -g -K 6; &synch2 -r; &nf) x 5
```

它和 OpenROAD `resynth` 的 GIA 操作集同源（见 OpenROAD 的
`rmp/src/gia.cpp`）。为了确认“脚本搜索”能否改善 PPA，本流程提供
`dpm-asic-abc-search`：搜索器本身是纯 Python，候选脚本交给 Yosys
`abc_new` 综合；硬宏再用 OpenROAD 做一次快速的 floorplan + 全局布局 +
`repair_design` + 详细布局评估，顶层 HD 则直接按综合网表的 HD 标准单元
面积评估（顶层时钟是 50MHz，时序余量很大，面积是主要目标）。搜索算法是
模拟退火（加/删/交换操作），与 OpenROAD `resynth_annealing` 的邻域和接受
规则一致。

每个候选的脚本、网表、Yosys/OpenROAD 日志与指标都写到
`build/asic/abc_search/`（硬宏）或 `build/asic/abc_search_top/`（顶层）。
硬宏目标函数为

```text
score = WNS - area_weight * 面积 - target_penalty * max(0, target_wns - WNS)
```

默认 `area_weight = 1e-4`（100um² 折 10ps）、`target_wns = 0.1ns`。顶层固定
`metric = synth`，没有 WNS 项，目标函数为 `score = -area_weight * 面积`，
最终脚本按 score（即综合面积）排序。

### 默认流程、缓存与失效

`dpm-asic-flow` 的默认 `synth`/`all` 在写完 filelist 后分别调用
`ensure_search_result`：硬宏在宏综合前（`DPM_ABC_PASS=abc_new` +
`best.abc`，缓存位于 `build/asic/abc_search/`），顶层 HD 在顶层综合前
（`DPM_TOP_ABC_PASS=abc_new` + `best.abc`，缓存位于
`build/asic/abc_search_top/`）。两个缓存目录都包含：

* `best.abc`：搜索结果脚本；
* `cache.json`：缓存元数据，包含搜索超参数（`target`、`metric`、`iters`、
  `seed`、`initial_ops`、`temperature`、`revert_after`、`max_body`、
  `area_weight`、`target_wns`、`target_penalty`、`timeout`、种子脚本
  路径/内容哈希、`search_version`）和评估上下文。硬宏上下文包含
  `dsp_freq_mhz`、`clock_uncertainty_ns`、`macro_utilization`、
  `macro_density`、`macro_abc_target_scale` 与宏 RTL/综合/评估脚本的设计
  指纹；顶层上下文包含 `padframe` 标志与顶层 RTL/综合脚本的设计指纹。
  两种缓存都记录结果、基线、脚本 SHA-256 与生成时间。

判定规则：

* `best.abc` 存在且 `cache.json` 的超参数、评估上下文、脚本哈希都一致：
  跳过搜索并打印脚本路径、超参数、面积/WNS/score、基线、生成时间与强制选项；
* 缺少脚本/元数据、超参数或评估上下文变化、脚本内容被改动、搜索算法版本
  变化：打印具体原因（例如 `hyperparameters.iters`）并重新搜索；
* `--force-abc-search` / `--force-top-abc-search`（或搜索器 CLI 的
  `--force`）强制重新搜索对应目标；
* `--no-abc-search` / `--no-top-abc-search` 关闭对应目标的自动搜索并回到
  标准 `abc`；
* 显式 `--abc-pass`/`--abc-script` 或 `DPM_ABC_PASS`/`DPM_ABC_SCRIPT`、
  `--top-abc-pass`/`--top-abc-script` 或 `DPM_TOP_ABC_PASS`/
  `DPM_TOP_ABC_SCRIPT` 视为人工覆盖，跳过对应目标的自动搜索并直接使用指定
  脚本；强制重搜选项不能与对应目标的显式覆盖同时使用。

硬宏搜索超参数导出为 `DPM_ABC_SEARCH_*`，顶层导出为
`DPM_TOP_ABC_SEARCH_*`（流程 CLI 的 `--abc-search-*` 同时设置两者，顶层
固定 `metric=synth`）；改变其中任意一项都会让旧缓存失效。默认流程的缓存
命中只检查文件/元数据，不调用 Yosys/OpenROAD，因此重复综合几乎没有搜索
开销。首次无缓存或超参数变化时会真正执行搜索：硬宏默认 40 次迭代、1 个
基线 + 11 个种子约 4 分钟（单候选约 4.5 秒）；顶层只跑 Yosys，约 46 个
去重候选约 39 秒（单候选约 0.8 秒）。搜索只在 `synth`/`all` 阶段执行；
`floorplan` 等后续阶段复用已有综合网表。

```bash
# 默认综合：先检查缓存，命中则跳过并报告
uv run dpm-asic-flow synth

# 强制重新搜索，或关闭自动搜索
uv run dpm-asic-flow synth --force-abc-search
uv run dpm-asic-flow synth --no-abc-search
uv run dpm-asic-flow synth --force-top-abc-search
uv run dpm-asic-flow synth --no-top-abc-search

# 修改搜索超参数会自动触发重搜
uv run dpm-asic-flow synth --abc-search-iters 60 --abc-search-seed 2

# 单独调用搜索器（与默认流程共用 build/asic/abc_search/ 缓存）
uv run dpm-asic-abc-search
uv run dpm-asic-abc-search --force
uv run dpm-asic-abc-search --metric synth --iters 120

# 顶层 HD 搜索（与默认流程共用 build/asic/abc_search_top/ 缓存）
uv run dpm-asic-abc-search --target top
uv run dpm-asic-abc-search --target top --force
```

顶层 HD 逻辑用独立的 `DPM_TOP_ABC_PASS` / `DPM_TOP_ABC_SCRIPT`，两者互不串用
（宏是 HS 库，顶层是 HD 库；默认由顶层搜索决定）。例如显式覆盖顶层为
`abc_new` 的默认脚本：

```bash
DPM_TOP_ABC_PASS=abc_new uv run dpm-asic-flow synth
```

### 搜索结论（本机 675MHz / 宏利用率 60%）

在相同 RTL、相同 PDK、相同宏约束下，用 `abc`（默认）与
`abc_new` + 搜索确认的 LUT-6 脚本各跑一次 `synth` + `floorplan`（宏 block 完整
floorplan/place/CTS/GRT/DRT/06_report），结果：

| 指标 | 默认 `abc` | `abc_new` + 脚本 | 变化 |
| ---- | ---------- | ---------------- | ---- |
| 宏综合面积（`phase_meter_synth.v`） | 7429.4um² | 6836.4um² | **-8.0%** |
| 宏 die 尺寸 | 111.275um | 106.740um | **-4.1%** |
| 宏最终设计面积（06_report） | 8334um² | 8070um² | **-3.2%** |
| 宏 ss setup WNS | +0.123ns | +0.156ns | **+33ps** |
| 宏 ss 功耗 | 9.91mW | 8.97mW | **-9.5%** |
| 宏详细布线 DRC / 天线 | 0 / 0 | 0 / 0 | 不变 |

上表是本轮在当前 RTL/PDK 与当前物理脚本下重新跑的同条件结果；README 中较早的
PPA 快照（例如 padframe 与布局扫描章节）记录的是当时不同的综合/物理条件，
不能与上表逐项直接比较。

`dpm-asic-abc-search --force --iters 40` 共评估 51 个候选（1 个基线 + 11 个种子 +
40 次退火），约 234 秒；搜索没有找到比 `abc_new` 内置 speed 脚本更优的操作
序列。增加的轮次（6/7/8 轮）、`&dc2`/`&syn3`/`&syn4`/`&retime` 等一因子变体
也都只能得到相同或略差的面积/WNS，因此本仓库把搜索结论固化到默认搜索缓存
脚本，并由默认流程复用。

顶层 HD（非 padframe）在同一轮 RTL/PDK/物理参数下，用标准 `abc`、
`abc_new` 默认 speed 脚本与顶层 ABC 搜索结果各跑一次完整 PnR（synth 到
route，GDS 导出不参与 PPA）：

| 指标 | 默认 `abc` | `abc_new` 默认脚本 | 顶层 ABC 搜索 | 搜索相对 `abc_new` |
| ---- | ---------- | ------------------ | ------------- | ------------------ |
| HD 综合面积（`dpm_asic_synth.v`） | 15750.1um² | 14620.3um² | **14146.1um²** | **-474.2um²（-3.2%）** |
| 顶层最终设计面积（06_report） | 28870um² | 27923um² | **27332um²** | **-591um²（-2.1%）** |
| 顶层 ss setup WNS | +10.326ns | +14.019ns | **+11.980ns** | -2.039ns（仍为正） |
| 顶层 ss hold WNS | +0.364ns | +0.389ns | **+0.402ns** | +0.013ns |
| 详细布线 DRC / 天线 | 0 / 0 | 0 / 0 | 0 / 0 | 不变 |

搜索结果脚本是一条比默认 speed 更短的 GIA 序列（`&sopb -R 10 -C 4` 后接
`&st; &syn2; &dch -r; &nf` 与固定映射尾）。搜索主要按面积换取时序余量：
ss setup WNS 比 `abc_new` 默认脚本略降，但在 50MHz 时钟下仍保持
**+11.980ns**；面积与 hold 均改善，详细布线 DRC/天线保持 0。顶层搜索默认
40 次迭代、1 个基线 + 11 个种子，去重后实际评估 46 个候选，约 39 秒。

本轮对比的 06_report 已保存到 `build/asic/abc_search/validation/`
（`macro_baseline_06_report.log` / `macro_abc_new_06_report.log` /
`top_baseline_06_report.log` / `top_abc_new_06_report.log` /
`top_search_06_report.log`）。

宏 footprint 变小后，顶边 met2 信号 pin 会与 HS PDN met4 条带在顶行的 via
stack 重合，并与 via stack 生成的 met2 DRCFILL 相交或间距不足（106.74um 宏上
表现为多处 met2 short 和 1 条 m2.2）。`macro/01_floorplan.tcl` 的
`macro_align_topright_pins` 现在按 `pdn.tcl` 的条带相位和 DRCFILL 尺寸取
1.30um keepout，只把冲突的顶边 pin 移到同网格最近的空槽位，其余 pin 和 HD
轨道偏移保持不变；修复后 675MHz 宏的 DRC 为 0。详见“宏 pin 与 PDN 条带的避让”。

> 说明：`abc_new` 是 Yosys 的实验特性，会打印 “Feature 'abc_new' is
> experimental” 警告；它已经通过宏综合的库自检（无 HD 单元、无未映射
> `$*` 单元）和完整 PnR。默认流程对硬宏与顶层都使用缓存搜索结果；需要
> 回到标准 `abc` 时分别用 `--no-abc-search` / `--no-top-abc-search`，或
> 显式 `--abc-pass`/`--abc-script` / `--top-abc-pass`/`--top-abc-script`
> 覆盖。

## PhaseMeter HS 硬宏（675MHz 默认流程）

这是 675MHz 的默认流程：`uv run dpm-asic-flow all`。
它把 PhaseMeter 单独综合、布局、布线成 sky130 HS 的 hard macro，顶层
`DigitalPhaseMeterTop` 仍是 HD，只把宏当 blackbox 例化。两个 block 各自用
自己的 site/轨道网格：

* 宏：`unit` site（0.48x3.33um），HS 轨道 li1 0.48 / met1 0.37 / met2 0.48 /
  met3 0.74 / met4 0.96 / met5 3.33；
* 顶层：`unithd` site（0.46x2.72um），HD 轨道 li1 0.46 / met1 0.34 / met2 0.46。

```bash
uv run dpm-asic-flow all
# 顶层 core 尺寸由 --macro-core-utilization 控制，默认 76（core 200）
```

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
  负责。1.7 倍让 ABC 少做 upsizing、多做 dnsize；当前 675MHz / util 60 的
  综合网表面积 **7429.4um²**、布线后宏面积 **8334um²**、ss setup **+0.123ns**。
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
    写出 `.def/.odb/.v` 和 LEF 抽象，不做最终时序/功耗报告。
  - `06_report.tcl`：再从 `final.odb` 新起进程，重新估计寄生并输出最终
    MCMM/功耗/DRC 报告；DB 的 guide 完整，EST-0026 为 0。
  - `07_etm.tcl`：同样从 `final.odb` 新起进程，用 `write_timing_model` 提取
    ss/tt/ff 三份 ETM Liberty（输入 setup/hold 与 clock→output 弧），供顶层
    按 corner 使用。

### 宏 pin 与 PDN 条带的避让

宏的 HS PDN 在 core 顶部有 met1 followpin，met4 条带通过 via stack 落到顶行
met1。`macro/pdn.tcl` 的 met4 条带按 13.57um 间距从 13.57um 相位开始（VDD/VSS
交替），而顶边 met2 信号 pin 按 1.38um 间距排布；宏 footprint 改变后两者的
相对相位会变化。via stack 会在 met2 上生成以条带中心为中点、沿 x 半长 0.77um
的 DRCFILL；pin 半宽 0.37um，与 DRCFILL 的最小 m2 间距 0.14um，因此 keepout
至少需要 0.77 + 0.37 + 0.14 = 1.28um，否则会出现短路（重叠）或 `m2.2`
（间距不足）。旧实现只按 met4 条带半宽 0.8um 判断，漏掉了靠近条带的 pin。

`macro/01_floorplan.tcl` 的 `macro_align_topright_pins` 先检查顶边 pin 是否
伸进 core；core 高度有余量时（基线 111.275um 宏）pin 完全在 core 上方，保持
原等距位置不动。只有当 pin 伸进 core 时，才按 `pdn.tcl` 的条带相位检查每个
pin 槽位；keepout 取 1.30um（覆盖 0.77um DRCFILL 半长、0.37um pin 半宽、
0.14um m2 最小间距并留 0.02um 余量），同时覆盖短路与间距不足。只把冲突的
pin 移到同一条 1.38um 网格上最近的空槽位；未冲突的 pin 保持原位置，因此所有
顶边 pin 仍共享同一个 HD met2 轨道偏移，RMP 的逐 pin 对齐检查不变。当前
675MHz 宏（106.74um）移动了 5 个 pin，宏详细布线 DRC 为 0。

* 宏的 LEF 抽象用 `write_abstract_lef -bloat_factor 0`：默认 bloat 会把 met2 的
  边界区域合并成几乎实心的 OBS，顶层 DRT 在宏引脚上找不到 access point
  （`DRT-0073`）；精确 OBS 配合右边 1.36um/上边 1.38um 间距、0.74um 尺寸的
  met3/met2 pin 后，顶层 pin access 通过（`macroNoAp = 0`，`DRT-0419` 为 0），
  且 72/72 个信号 pin 都在 HD 对应层轨道上，`MPL-0002` 不再出现。
* 宏的接口 Liberty 现在是 `07_etm.tcl` 用 OpenROAD `write_timing_model` 从
  最终布线 DB 提取的 ETM（`phase_meter_macro_ss/tt/ff.lib`）：输入引脚带
  setup/hold 弧、输出引脚带 clock→output 弧，顶层 STA 因此能看到宏接口路径。
  PhaseMeter 的输入在宏内先进入同步链/边沿检测的第一级触发器，输出由 50MHz
  域在握手之后采样，所以接口仍是异步跨域：顶层的 `max_delay` 用一个慢时钟周期
  约束这些弧，而不是逐沿同步检查。宏内部的 dspClock 寄存器到寄存器时序仍在宏
  block 内按 `phase_meter_macro.sdc` 签核。

宏流程默认 **675MHz / setup uncertainty 0.25ns**。默认宏利用率 **60%**、
宏布局密度 0.58（`MACRO_DENSITY`）、宏 ABC 目标 1.7× 周期
（`DPM_MACRO_ABC_TARGET_SCALE`）、顶层 `--macro-core-utilization 76`（core 200 /
die 204）、4um channel：

* 宏：综合 **377** 个 HS 单元（实例面积 6774.0um²）；布线后标准单元面积
  **7703um²（70%）**，footprint **106.3x106.3um（11290.1um²）**；详细布线
  DRC **0**、天线 **0**；
* 宏 MCMM（`06_report.log`，fresh process 从 final DB 重新读回）：ss setup
  **+0.110** / hold **+0.177**，tt +0.628 / +0.064，ff +0.822 / +0.023（ns），
  TNS 0。宏的 `reset` 端口由宏内部的 `ResetSynchronizerP` 重新同步到 `clock`
  （异步置位、同步释放）。ss 最差 setup 是 FSM 的 `forceStop → state_3`。
  60% 利用率下 ss setup 比 50% 时（+0.096）更宽，是当前“ss setup ≥0.1ns、
  面积尽量小”的默认点。
* 宏功耗（`06_report.log` 的 `report_power`；无 VCD/SAIF，使用默认活动率，
  只适合相对比较）：ss **9.42mW**、tt **11.2mW**、ff **18.2mW**。
* 宏布局 resynth：`02_place.tcl` 在初始布局/repair 之后、CTS 之前执行与整片
  相同的 `resynth_annealing` + 增量 `global_placement` 循环（`DPM_PLACE_RESYNTH_*`）。
  本次 675MHz 宏在初始布局后 slack 已为正，resynth 没有插入新单元，循环提前结束；
  负 slack 时才会替换关键路径逻辑 cloud，所以本次面积/时序与未加 resynth 相同。
* 宏布局密度 0.58：0.55/0.58 得到同样的布局（placer 会自行调整目标密度），
  0.62/0.66 时序变差 30~50ps，因此保持 0.58。`repair_timing -effort high` 与顶层的
  `--timing-driven-repair` 对宏内恢复路径没有可测收益。
* 60% 是宏模式的默认利用率（footprint 106.3um）：这是“ss setup ≥0.1ns + 面积
  最小”同时成立的点，顶层 PDN 的连通性问题也已解决（见“宏 PDN 的 met4 / met5 相位”）。
  右侧/上侧 pin 布局在所有利用率下都使用同一套 1.36/1.38um 间距。宏自身的
  利用率扫描（50/60/65/70）见“PnR 调优开关与 PPA 扫描”；65% 以上 ss setup 掉到
  0.1ns 以下（+0.084/+0.068），不再满足签核目标。

顶层（同一轮 675MHz 宏流程）：

* core **200x200um**、die **204x204um**，宏固定在 (4.4,5.2)um（LOCKED/R0），
  4um channel，72/72 信号 pin 在顶层 HD 轨道上；
* floorplan 时 HD 单元面积 15762.6um² + 宏 footprint 11290.1um²（合计
  27052.7um²），route 后总面积 **27643um²（70%）**；详细布线 DRC **0**、天线 **0**，
  `PDN-0110` **0**，`check_power_grid` 全连通；
* 顶层 MCMM：ss setup **10.270** / hold **0.353**，tt 14.832 / 0.133，
  ff 16.580 / **0.050**（ns）；顶层 setup 的 10ns 量级属正常：宏接口由
  `max_delay 20ns` 约束，宏内部路径仍在宏 block 内签核；
* 顶层功耗（不含宏内部）：ss **0.476mW**、tt 0.593mW、ff 0.763mW。

### EST-0026 与最终报告

宏路由现在是四个独立进程，最终报告与 ETM 提取都不复用布线进程的 GRT 状态：

* `04_grt.tcl`：full `global_route` + GRT 修复 + 预布线天线修复，写
  `macro_04_grt.odb` 与 guide；
* `05_drt.tcl`：从 04 的 DB 新起进程，`detailed_route` + 天线修复 + filler，
  写 `final.odb`；
* `06_report.tcl`：从 `final.odb` 再新起进程，`estimate_parasitics` 后报告；
* `07_etm.tcl`：同样从 `final.odb` 新起进程，用 `write_timing_model` 提取
  ss/tt/ff 的 ETM Liberty。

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
    core，再用 `initialize_floorplan` 正常建 `unithd` 行；默认 76% 对当前网表得到
    **200um core**（die 204）；
  - RMP 需要把 `DPM_MACRO_MIN_CHANNEL` 降到 **4um** 才能收敛。4um 时宏放在
    `(4.4,5.1)-(112.8,113.5)um`（`LOCKED`/R0），72/72 个信号 pin 都在对应层
    的顶层 HD 轨道上；200um core 上 RMP 会把 target_util 从 0.78 调到
    0.9205（`MPL-0055`，不是失败）。更小的 core 需要重新做 RMP/利用率扫描；
  - `pdn.tcl` 为宏加一个 `-grid_over_boundary` 的 macro PDN grid。宏的 met5
    电源引脚与顶层 met5 条带都是 1.6um 宽、13.6um 交错排列，两者相位差
    0.79um 时引脚接不上（详见下文“宏 PDN 的 met4 / met5 相位”）；`macro_top_met5_offset`
    按宏的实际摆放位置把顶层 met5 条带挪到引脚正中间，pdngen 的
    `MacroEdgeConnectionStraps` 再把 7 根引脚沿 met5 向东长到顶层 met4 条带
    （最近 12um / 最远 26um）。`check_power_grid` 报 VDD/VSS `PSM-0040`
    （全连通），`PDN-0110` **0**；
  - `macro_connect_bus_pins` 兜底连接宏的 bus 引脚：OpenROAD 对未定义模块的实例
    按 LEF pin 建 iterm，但对 bus 端口不会自动做位映射；Liberty 里有对应 bus 定义
    时链接阶段会自动连上，这个函数处理剩余未连的 iterm（并校验没有遗漏）。
* 全局布线的 layer adjustment 在宏模式下从 0.4 降到 0.2：宏占掉 core 的一角后，
  剩余 L 形区域更紧，40% 的 adjustment 会让 GRT 报 `GRT-0116` 拥塞。
* GDS 阶段把宏的独立 GDS（`phase_meter_macro.gds`）和 LEF 抽象传给
  `07_gds.py`，顶层 `dpm_asic.gds` 里 `PhaseMeter` 是一个真实的 block cell。

实测（顶层，宏流程默认 675MHz / uncertainty **0.25ns**，宏利用率 60% /
RMP 目标 `--macro-core-utilization 76`）：

* core **200x200um**、die **204x204um**；floorplan 时 HD 单元面积 15762.6um² +
  宏 footprint 11290.1um²（合计 27052.7um²），route 后总面积 **27643um²（70%）**；
* 宏固定在 `(4.4,5.2)-(110.7,111.5)um`（`LOCKED`/R0），4um channel；
  信号 pin 在右侧/上侧，右/上仍有约 79um 给标准单元和布线；
* 详细布线 DRC **0**、天线 **0**，
  `DRT-0419` / `DRT-0073` / `GRT-0116` / `MPL-0002` 均为 **0**，
  `macroNoAp = 0`、`stdCellPinNoAp = 0`、`PDN-0110` **0**，
  `check_power_grid` 全连通；
* 顶层 MCMM：ss setup **10.270** / hold **0.353**，tt 14.832 / 0.133，
  ff 16.580 / **0.050**（ns）。顶层 setup 是 10.4ns 量级属正常：宏接口由
  `max_delay 20ns` 约束，整片 STA 通过 ETM 看到接口弧；宏内部路径由宏
  自己的 `06_report.log` 签核。顶层 hold 最小 +0.055ns（ff），三 corner 均为正；
* 顶层功耗（`06_report.log` 的 `report_power`，黑盒宏内部功耗不计入）：
  ss **0.476mW**、tt 0.593mW、ff 0.763mW；
* GDS 从 die 204um 导出。

拥堵：placement 的 routability final weighted congestion 为 **0.8052**；全局布线与
详细布线均无 `GRT-0116` 拥塞告警，详细布线一次通过。

### 已知限制（硬宏）

* ETM 的 setup/hold 弧对应宏内第一级同步触发器，不是要求顶层按同步时钟逐沿
  检查；顶层用 `dpm_asic.sdc` 的 `max_delay` 限制“慢域 → 宏输入”和
  “宏输出 → 慢域”的物理延迟（一个慢时钟周期）。宏内部 dspClock 的寄存器到
  寄存器时序仍在宏 block 内单独签核。
* 宏与整片的 LVS/IR/EM 由 `uv run dpm-asic-signoff --design macro675` 覆盖
  （顶层连线级 LVS、psm IR/EM，口径见「签核分析」）；宏的 met5 电源引脚仍由
  pdngen 的 `MacroEdgeConnectionStraps` 沿 met5 长到顶层 met4 条带上（详见
  “宏 PDN 的 met4 / met5 相位”）。
* 宏的 bus 引脚连接依赖 `macro_connect_bus_pins` 的网表端口名匹配；如果 RTL 的
  PhaseMeter 端口改名/改位宽，需要同步检查这个函数与 LEF/Liberty 的 pin 名。
* 宏 footprint 106.3x106.3um（宏内标准单元 7703um²，70%），顶层 die
  204um；route 后利用率 70%、routability 0.8052。当前 200um core 是默认 76%
  按实际单元面积取整后的结果；继续压缩 die 需要重新做利用率/RMP 扫描，并可能
  需要更激进的宏/单元布局或更深层的层次化划分。

## 顶层 floorplan 与 IO（HD + 宏）

非 padframe 模式走 `macro_top_floorplan`：按 HD 单元面积 + 宏 footprint 估算
core（默认 **200x200um**，die **204x204um**），建 HD 轨道，读宏 LEF，然后
`macro_top_place` 用 RTLMP 摆宏（默认 `target_util 0.78`、4um channel）。宏固定
后 `macro_top_check_pin_alignment` 检查 72 个信号 pin 都落在顶层 HD 轨道上。
IO 由 `place_io_pins` 按 `DPM_IO_SIDES` 把 11 个 top pin 分到左右边（left 6 /
right 5，met3）；padframe 模式改走 `padframe_floorplan`，IO 由四边 pad 环提供。
换边时设 `DPM_IO_SIDES`（空格或逗号分隔，例如 `top bottom`），`config.tcl` 与
`check_pins.py` 读同一个环境变量。

布局阶段用 `global_placement -density 0.60 -timing_driven` + 虚拟 CTS，再做
`repair_design`、`repair_tie_fanout` 和详细布局；宏占掉 core 一角后 layer
adjustment 固定 0.2（避免 `GRT-0116`）。默认在初始布局后做最多 2 次 anneal
resynth + 增量布局（`--place-resynth-iters 2`），正 slack 时自动 no-op。

CTS 只读 ss 一个 corner（MCMM 同时读 ss/tt/ff 时 TritonCTS 的 dummy-load 候选
可能选到未链接到 LEF master 的 tt/ff 同名 cell，报 `CTS-0118`）；04/05/06 阶段
重新 `reload_timing` 读三个 corner，修复与最终报告仍是 MCMM。`04_grt.tcl` 做
full `global_route` + GRT 寄生修复 + 预布线天线修复；`05_drt.tcl` 从 04 的 DB
先做 antenna 后 hold 二次修复，再 `detailed_route`，写 `final.def`/`final.odb`/
`final.v`；最终 MCMM/功耗/DRC 报告由 `06_report.tcl` 从 final DB 新进程读回。

## Padframe 模式（`--padframe`，实验）

UART 从口版本只有 11 个信号端口，因此新增了一个可选的 **四边 pad 环** 顶层：
Chisel 的 `DigitalPhaseMeterPadFrame`（`src/PadFrame.scala` + `src/Pad.scala`，
`./mill emit DigitalPhaseMeterPadFrame`）把 11 个信号 pad 和 3 个电源/地 pad
分到 die 的四边，数字核心 `DigitalPhaseMeterTop` 放在中间：

* 11 个信号 pad 统一用 `sky130_fd_io__top_gpio_ovtv2`。OVTV2 的 `OUT` 和
  控制脚在 met3，避开 GPV2 的 met2 `OUT` 在 OpenROAD 26Q4 `pin_access` 中
  触发的 `FlexPA`/`checkMetalSpacing` 排序断言；同时它支持 3.3V VDDIO 与
  1.8V VCCD 双电源，适合本项目的 IO/core 分域。
* 3 个电源/地 pad：
  * `u_pad_vddio`：`sky130_fd_io__top_power_hvc_wpadv2`，把外部 3.3V 接到
    `VDDIO`；
  * `u_pad_vddc`：`sky130_fd_io__top_power_lvc_wpad`，把外部 1.8V 接到
    core 的 `VDDC`；
  * `u_pad_vss`：`sky130_fd_io__top_ground_hvc_wpad`，IO/core 共用的 `VSS`。
  `top_power_hvc_wpadv2` 在 vendor PDK 里只有 GDS/magic LEF，没有普通 LEF；
  `dpm-asic-flow` 在每次 padframe 运行时用
  `prepare_pdk.prepare_padframe_io()` 从 `top_power_hvc_wpad.magic.lef` 派生
  一份 `CLASS PAD` 的 LEF 到 `build/asic/`。
* 分边：南边 3 个信号（ext_sig1/ext_sig2/clock）+ VSS/HVC 两个电源 pad；
  北边 4 个信号（resetn/dsp_clock/uart_rx/uart_tx）+ LVC；东边
  int_sig1/int_sig2；西边 src_locked/interrupt。
* 电源域：`VDDIO=3.3V` 只给 pad 的 `VDDIO/VDDIO_Q/VDDA/VSWITCH`；
  `VDDC=1.8V` 给 core 标准单元和 pad 的 `VCCD/VCCHIB`；`VSS=0V` 两者共用。
  `HLD_H_N`/`ENABLE_H` 在 VDDIO 域，`ENABLE_INP_H` 也要求 VDDIO 域电平；
  按 PDK I/O user guide，这三个脚接到 I/O cell 自己的
  `TIE_HI_ESD`/`TIE_LO_ESD`，不能用 VDDC 域的 `conb_1` 常量驱动。其余静态
  配置脚仍写成 `1'b0/1'b1`：综合时 `hilomap -singleton` 映成
  `sky130_fd_sc_hd__conb_1`，OpenROAD 在 place/CTS 阶段用
  `repair_tie_fanout` 拆成就近的 tie cell。
* padframe 与 core 一起综合：`dpm-asic-flow --padframe` 先用
  `./mill emit DigitalPhaseMeterPadFrame` 生成 padframe，再由
  `asic/synth/synth_padframe.ys` 读入它的 `filelist.f`，`flatten` 后顶层是
  `DigitalPhaseMeterPadFrame`；OpenROAD 只读这一份单层网表，不再依赖手写的
  wrapper Verilog。padframe 内不再手工插 `clkbuf`/`buf`，时钟树、输入驱动和
  输出负载修复交给 OpenROAD。pad 实例名由 Chisel 的 `val` 名固定为 `u_pad_*`；
  三个电源/地 pad 在 Chisel 里没有逻辑端口，综合脚本用 `keep` 属性保留它们，
  电源/地引脚的 Yosys 空壳由 `dpm-prepare-pdk` 生成到 `build/asic/`。

![padframe floorplan](padframe/floorplan.svg)

```bash
# 综合 → floorplan → place → CTS → 全局布线 → 详细布线 → 最终报告 → GDS
uv run dpm-asic-flow all --padframe
# 也可以分阶段
uv run dpm-asic-flow synth --padframe
uv run dpm-asic-flow floorplan --padframe
uv run dpm-asic-flow place --padframe
uv run dpm-asic-flow cts --padframe
uv run dpm-asic-flow route-opt --padframe
uv run dpm-asic-flow route --padframe
uv run dpm-asic-flow gds --padframe
```

实现要点：

* **四边排布**：南/北两行水平居中，东/西两列竖直居中；南/北行两端各留
  `PAD_ROW_MARGIN=4um`，东/西列第一/最后一个 pad 离南/北行
  `PAD_CORNER_GAP=20um`。pad 之间统一 6um。当前 675MHz 宏 + pad 环的 die
  **686.6 x 726.0um**（约 **0.498mm²**），core **206.6 x 246.0um**（约
  50.4% 利用率）。
* **6um 间距不是余量而是 DRC 下限**：OVTV2 pad 的 GDS 在 LEF 边界外还伸出
  约 1.46um（nwell/hvi/nsdm/met5），140um 间距（abut）时这些图形只剩
  0.3um 间隔，触发 `hvi.2a`（0.7um）、`nwell.2a`（1.27um）、`nsdm.1`
  （0.38um）、`m5.2`（1.6um）。6um 间距让所有 pad 间边界规则清零，也
  给 pad 之间的 met3 电源 strap 留出空间。
* **20um 角间隙**：北边 pad 的 tie/控制线要从 core 越过东/西 pad 到北边。
  OpenROAD 的 GRT/DRT 不会把 core 外 PAD macro 的 OBS 当障碍，路径会钻进
  pad 内部并与 pad 的 met2 总线短路；`padframe.tcl` 在 GRT 里把每个 pad
  靠 die 边缘 160um 的布线容量降为 0，并留 20um 角间隙给北/南边的控制线
  绕行。
* IO site 用 1x1 的 fake site，`place_pad` 按 LEF 宽度显式定位；horizontal
  与 vertical 用同一个 site 时 OpenROAD 会给东/西列自动加 90 度，再叠
  `R180` 后四边朝向分别是 S（南）/`FN`（北）/E（东）/`FE`（西），pad 的
  core 侧都朝向 die 内部。
* 电源网络（`padframe.tcl` 的 `padframe_power_ring`）：
  * 每条边按 pad 旋转后的真实引脚带铺 met4 bus：`VDDIO`
    d=175.565..180.215um、`VCCD` d=186.465..191.115um、`VSS` 五条带
    （0..24.215、137.315..141.765、153.765..158.415、159.815..163.265、
    169.515..174.165um）。bus 在 pad 之间连续，遇到不同域的电源 pad 断开；
    `VDDIO` bus 收窄到 band 中心 1.27um，避免与 pad 内部 met4 图形留下
    0.045um 窄缝（`m4.5ab`）。
  * pad 之间 6um 空隙里用 met3 径向 strap 把 bus 接到 core PDN：`VDDIO`
    接到 pad 环内侧 d=202..204um 的 met4 环，`VDDC`/`VSS` 直接接 core
    的 `pdngen` ring；met3 从 met4 bus 下方穿过其它域，只在目标层打
    `via4_5`，接 met5 ring 的地方再叠 `via5_6`。
  * `pdngen` 的 ring 与第一条 core met4 stripe 之间有空隙；南边用 met4
    桥 + `via5_6` 把 `VDDC`/`VSS` ring 接到 grid（桥伸到 stripe 的实际
    yMin，stripe 不是从 core 边界开始）。
  * 裸电源 pad 的 `P_CORE`/`G_CORE`（met3）在 bus 与引脚重叠处补
    `via4_5`；HVC 接 3.3V、LVC 接 1.8V、地 pad 的 HVC 钳位脚接 `VSS`。
* `build/asic/sky130_fd_io_pads.lib` 是给 STA 用的最小 Liberty 模型，
  由 `dpm-prepare-pdk`（`--padframe` 时由 `dpm-asic-flow` 调用）从 PDK
  `sky130_fd_io` 的单元 LEF 生成：引脚名/方向/面积取自 LEF，对
  `top_gpio_ovtv2` 只建模 `PAD->IN`/`PAD->IN_H` 与 `OUT->PAD` 两条组合弧，
  弧值仅为占位（GPV2 一并生成，便于替换 pad 类型）。时钟和 UART 的
  input/output delay 放在顶层 `p_*` 端口上。它不是 PDK 的时序签核模型，
  也不入库。
* OVTV2 原生 LEF 的控制/`OUT` 脚是贯穿 pad 的 0.3um 宽长条；多个 pad 的
  控制脚同时成为信号后，OpenROAD 26Q4 FlexPA 会在
  `checkMetalSpacing` 的几何 overlay 里触发排序断言。`prepare_pdk` 另外
  生成一份只给 P&R 的 OVTV2 LEF：把信号脚（含 `TIE_HI_ESD`/`TIE_LO_ESD`）
  收成 pad 朝 core 侧边界处 1um 高的 patch。TIE 脚必须一起收：保留原生长条
  会把 VDDIO 域的局部 net 引到 pad 边缘的 GRT keepout 里，`04_grt.tcl` 的
  `global_route -end_incremental` 报 GRT-0116。patch 完全落在真实 GDS 金属
  内；P&R 用派生 LEF，LVS 用 PDK 的 `.magic.lef` 抽象。GDS 合并时另外修正
  OVTV2 pad 子单元自带的 m1.3ab（见下一条）。
* **OVTV2 pad 内部 m1.3ab 修正**：PDK GDS 的
  `sky130_fd_io__gpio_ovtv2_pdpredrvr_strong_i2c_fix_leak_fix` 子单元里，竖向
  m1 窄条右边缘 (34.005um) 与宽 m1 台阶边缘 (34.205um) 只隔 0.2um，小于
  `m1.3ab` 的 0.28um 要求；窄条上的 via 又要求 0.085um 的 m1 包围，单纯收窄
  会触发 `via.4a`/`via.5a`。`07_gds.py` 的 `fix_pad_cell_m1_spacing`
  （`dpm-asic-flow gds --padframe` 传入 `--fix-pad-m1-spacing`）在合并 GDS
  时把窄条右边缘收到 33.900um、宽 m1 矩形顶边降到 22.025um，并去掉宽 m1
  多边形的 (34.205,22.065) 顶点；连接关系与 via/mcon 包围不变。四个旋转方向
  共用同一个子单元，一处修正即可清零，不需要 waiver。
* `asic/openroad/check_pins.py --padframe` 检查 14 个 pad 都贴在 die 的
  某条边上（`--pad-side any`），并检查 11 个顶层 `p_*` pin 都在 die 内。

当前只保留 675MHz 宏 + 四边 pad 环的 padframe 实现，见下节。

### 675MHz 宏 + 四边 padframe

在 675MHz 宏流程外面再套四边 padframe：`DigitalPhaseMeterTop`（PhaseMeter 已
转成 HS 硬宏 blackbox）放在 Chisel 生成的 `DigitalPhaseMeterPadFrame` 里一起
综合，顶层仍是 `DigitalPhaseMeterPadFrame`。实现上复用了三套现有机制：

* **综合**：`synth_padframe.ys` 读 padframe + core 后只保留 `PhaseMeter` 层次，
  `map.tcl` 在宏模式下把 `PhaseMeter` 转 blackbox、其余逻辑按 HD 映射；宏本身由
  `synth_macro.ys` 用 HS 库单独综合。`map.tcl` 的顶层选择改成 `$top_design`，
  普通顶层与 `DigitalPhaseMeterPadFrame` 都适用。
* **布局/电源**：`padframe_floorplan` 建四边 pad 环和 core 后，`macro_top_place`
  用 RTLMP 把 106.7 x 106.7um 的宏摆进 core（默认 channel 8um，避开 core
  边界外侧的 VDDC/VSS ring），`pdn.tcl` 的 macro grid 用 met4/met5 把宏电源
  接到 `VDDC`/`VSS`。`padframe_first_met4_stripe` 只选贯穿 core 的标准 met4
  stripe，避免 ring→grid 桥从 core 底部穿过宏；VDDC 的 met3 strap 偏移改成
  +1.4um，让 `via4_5` 的 1.6um met3 图形与 pad 的 met3 保持 >=0.3um（m3.2）。
* **签核**：`dpm-asic-signoff --design padframe` 从 `final.def` 的 COMPONENTS
  识别 PhaseMeter，自动补宏的 LEF/ETM Liberty 并按 675MHz 口径做 LVS/IR/EM。

![675MHz padframe floorplan](padframe/floorplan675.svg)

本机实测（`all --padframe`，OpenROAD 26Q4 / sky130 HD+HS）：

* floorplan：die **686.6 x 726.0um**（约 **0.498mm²**），core **206.6 x 246.0um**
  （floorplan 利用率 50.4%）；宏 LOCKED 于 (244.6,246.6)-(351.3,353.4)um，
  72/72 个信号 pin 对齐顶层 HD 轨道；`check_pins.py --padframe` 通过。
* 面积：标准单元/物理单元后设计面积 **29273um²**（最终报告 59%）；
  `repair_tie_fanout` 最终拆成 **230** 个 tie cell（186 + 44）。
* 宏 block（675MHz）：ss setup/hold **+0.137/+0.178ns**、tt
  **+0.630/+0.068ns**、ff **+0.819/+0.021ns**；宏 DRT DRC 0。
* 顶层（50MHz 为主）：ss **+11.833/+0.294ns**、tt **+13.068/+0.177ns**、ff
  **+13.553/+0.068ns**；`dspClock` 在顶层只出现在跨域 `max_delay` 路径上，
  675MHz 的寄存器到寄存器路径在宏 block 内签核（ETM 只提供接口弧）。
* DRT DRC **0**、天线 **0**；`check_power_grid` 通过（core-only 口径，删 pad 后）。
* 功耗：顶层 ss/tt/ff **0.432/0.535/0.681mW**（不含宏）；宏 block
  **9.27/10.8/18.0mW**。
* 签核（`dpm-asic-signoff --design padframe`）：KLayout DRC **0**、LVS **match**
  （devices 1571/1571，nets 1953/1953）、IR/EM core-only（VDDC 0.0111mV /
  VSS 0.0152mV，psm 功耗 0.225mW，EM 最大分段电流 12.9uA）。
* GDS：`build/asic/openroad/dpm_asic.gds`（32.6MB），顶层
  `DigitalPhaseMeterPadFrame`，bbox 约 **687.4 x 726.8um**，宏单元
  `PhaseMeter` 以真实版图例化。

限制/口径：

* `dspClock` 在 padframe 顶层只有宏 clock pin 一个 sink，TritonCTS 不建树
  （`CTS-0041`），所以顶层 675MHz 没有可报告的 reg-to-reg slack；675MHz
  时序以宏 block 的 +0.115ns（ss）为准。顶层时钟穿过 GPIO pad，pad 模型的
  `PAD->IN` 延迟是 1.0ns；真实芯片的 675MHz 时钟应使用专用高速时钟输入或
  片内 PLL，不能用普通 GPIO（见下面的电气模型限制）。
* 顶层 PSM 不建模宏的电流（ETM Liberty 的功耗为 0），宏的 IR/EM 以宏 block
  自己的签核为准；顶层 IR/EM 只覆盖 padframe + HD 逻辑。
* `pdngen` 在 VDDC/VSS core ring 的左边界报 22 条 `PDN-0110`（ring 的
  met4/met5 在该处没有插 via）；PSM 仍判定 VDDC/VSS 所有形状连通，DRT/DRC 0。

### 已知限制（padframe）

* **PSM 只签核 core PDN**：`05_drt` 的 padframe 自检在内存里删掉 pad 实例，
  用 `-floorplanning` 只检查 core ring/stripe/pad strap；这与 signoff 的
  `dpm-asic-signoff --design padframe` 口径一致（signoff 也会删 pad）。
  PSM 不建模 pad 内部 `P_CORE`/`P_PAD` 的连接。
* **LVS 的 pad 电源脚抽象**：magic 只用几何给提取网表起名，core 的
  `VPWR/VGND` 会变成 `u_2698_/*` 局部名，pad 的电源脚也会各自成 net。
  `relabel_layout_special_nets` 在提取后按 DEF `SPECIALNETS` 把它们改回
  `VDDIO`/`VDDC`/`VSS`，再做 netgen 比对；pad 单元内部仍是 blackbox。
* **电气模型是简化口径**：IO Liberty 只有两条组合弧，没有 pad 的输入电容/
  slew/驱动能力；`dspClock` 是 675MHz（宏 clock），直接进 GPIO pad，而
  `sky130_fd_io` GPIO 的输入缓冲标称上限约 66MHz，真实芯片应使用专用高速
  时钟输入或片内 PLL/时钟源。675MHz 的四边 padframe 是“流程/物理实现可用”
  的验证，不是可量产的 675MHz 时钟输入方案。
* **tie cell 数量**：264 个 tie cell 是 `repair_tie_fanout` 一拍一负载的
  结果；四边环把控制脚分到四边后，pad 附近 tie net 密度比单边高，是本设计
  布线拥塞的主要来源。当前用 20um 角间隙 + GRT pad keepout 收敛。
* **675MHz 叠加的限制**：顶层只有宏 clock pin 一个 `dspClock` sink，不做
  reg-to-reg 签核（675MHz 时序以宏 block 为准）；顶层 PSM 不建模宏电流；
  `pdngen` 在 core ring 左边界有 22 条 `PDN-0110`（仍连通）。详见上一节。

## 查看 GDS 与图层含义

最终版图在 `build/asic/openroad/dpm_asic.gds`，顶层单元是
`DigitalPhaseMeterTop`（padframe 为 `DigitalPhaseMeterPadFrame`），1nm 数据库单位；
非 padframe 顶层 die 为 `204um` 见方；padframe 顶层约 `686.6 x 726um`。用 KLayout 打开并加载与 GDS 同时生成的
图层配置：

```bash
klayout -l build/asic/openroad/dpm_asic.lyp build/asic/openroad/dpm_asic.gds
```

已经打开了 KLayout 时，用 `File -> Load Layer Properties` 选择
`build/asic/openroad/dpm_asic.lyp` 即可；右侧图层面板可以单独显示/隐藏每一层。配置
文件覆盖流程合并的三类库（HD、HS 硬宏、IO pad）中出现过的全部层，默认显示 nwell、
diff、tap、poly、li1、met1~met5、pad 以及各层的接触孔/通孔，隐藏 implant、
pin/label/short、areaid、单元边界和 placement blockage 等辅助层。`.lyp` 只写层名和
可见性，不指定颜色，KLayout 会按默认调色板给每层分配颜色。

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
| `125:44` | lvtn | 低阈值 NMOS 注入（HS 库单元） |
| `64:18` | dnwell | 深 N 阱（IO 单元） |
| `75:20` | hvi | 5V 厚栅氧区域（IO 单元） |
| `76:20` | pad | 钝化层开窗（IO pad） |
| `81:20` | padCenter | pad 中心标记 |
| `81:6` / `81:8` / `81:19` / `81:63` | areaid.sf/sr/ed/hl | pad 的信号扩散/信号金属、ESD 器件与高压阱标识 |
| `82:64` | capacitor | 交指电容标识（IO 单元） |
| `95:20` | npc | 氮化硅多晶硅切割（licon1 下方） |
| `66:15` | poly.short | 多晶硅短接标记（单元内部） |
| `65:13` / `65:14` | diff.resistor / diff.cut | 扩散电阻与扩散切割标记（IO 单元） |
| `66:9` / `66:13` / `66:14` | poly.gate / poly.resistor / poly.cut | 多晶硅栅/电阻/切割标记（IO 单元） |
| `67:15` / `68:15` / `69:15` / `70:15` / `71:15` / `72:15` | li1/met1~met5.short | 金属短接标记（IO 单元内部） |
| `69:5` / `70:5` / `71:5` / `72:5` | met2~met5.label | 金属文字标签 |
| `66:16` / `69:16` / `70:16` / `71:16` / `72:16` | poly/met2~met5.pin | 端口标记（文本+数据） |
| `72:10` | met5.block | 金属 5 的禁止布线标记（IO 单元） |
| `81:4` | areaid.sc | 标准单元标识 |
| `81:23` | areaid.de | 二极管标识 |
| `66:5` / `64:5` / `67:5` / `68:5` | poly/nwell/li1/met1 label | 版图文字标签 |
| `64:16` / `122:16` / `67:16` / `68:16` | nwell/pwell/li1/met1 pin | 端口标记（文本+数据） |
| `83:44` | text | 通用文字 |
| `236:0` | cell.boundary | 单元 GDS 自带的边界/辅助层，不是工艺流程层 |
| `14:0` | placement.blockage | KLayout 从 DEF 带出的宏 keepout/放置阻挡，不是工艺流程层 |

说明：

* `pwell` 在 sky130 里通常由衬底隐含，GDS 里没有独立的 pwell drawing 层；本设计只
  出现 pwell 的 label/pin（`64:59` / `122:16`）。
* `dpm_asic.lyp` 由 `07_gds.py` 用 `xml.etree.ElementTree` 生成，不是 PDK 自带文件：
  层号/名称来自 sky130 的 `gds_layers.csv`，文件里只写层名与可见性，颜色由 KLayout
  默认调色板分配。`DISPLAY_LAYERS` 登记的是 HD/HS/IO 三个库实际用到的层的并集，
  宏单独出的 `phase_meter_macro.lyp` 与顶层 GDS 的 `.lyp` 都用同一张表（只会写出
  当前 GDS 里实际存在的层）；表里没有的层仍会以 `layer/datatype` 的形式补一个默认
  隐藏的条目。它只影响查看，不改变 GDS 数据；换工艺或改层映射时要同步改
  `07_gds.py` 里的 `SKY130_LEF_TO_GDS` / `DISPLAY_LAYERS`。
* `07_gds.py` 里显式把 LEF 的 `li1/mcon/met1/via/.../met5` 映射到上表的 sky130 层号；
  如果不映射，KLayout 的 LEF/DEF 读取器会按 LEF 层顺序把 DEF 走线放到 `1:0`、`5:0`
  等回退层，和单元 GDS 的 `68:20` 等层分离，看起来就像“只有单元、没有连线”。
* GDS 默认写入 DEF 的 pin 金属（落在 drawing 层，而不是 KLayout 默认的 `xx/22`）：
  pin 是真实版图的一部分，不写会让宏 met3 pin 只剩走线残端、DRC 报最小面积。
  同时用同层金属填掉面积 < 0.2um² 的 met3 小孔（sky130 m3.7）。pin/label 文本、
  单元外框、LEF obstruction/fill 等辅助层不写；DEF 的 placement blockage 会以
  `14:0` 留在 GDS 里（查看配置里名为 `placement.blockage`，默认隐藏）。
* 这个 GDS 可用 `uv run dpm-asic-signoff --design padframe` 跑 KLayout sky130
  deck（FEOL/BEOL/offgrid 全开）。padframe 的 magic DRC 会跳过 `sky130_fd_io`
  pad 单元，layout DRC 以 KLayout 结果为准，详见「签核分析」。

## 约束与时钟

`asic/openroad/dpm_asic.sdc`：

* `clock`：50MHz（20ns），对应 PS 的 `FCLK_CLK0`，固定不变；分模块 ABC 里顶层
  用 20000ps；
* `dspClock`：PhaseMeter 宏的 ASIC 频率，由环境变量 `DPM_DSP_FREQ_MHZ` 决定
  （默认 675MHz -> 1481ps）。`dpm-asic-flow` 与 SDC 用同一套规则把频率取整到
  整数 ps，宏综合的 ABC `-D` 与 SDC 周期因此一致；
* setup uncertainty：默认 0.25ns；hold uncertainty 固定 0.1ns，时钟 transition
  0.1ns；
* 两个时钟相位关系不固定，控制器用 `CdcToggleHandShake` 做跨域；时钟组用
  `set_clock_groups -asynchronous -allow_paths` 声明，但跨域路径不能整组
  false path。两个方向都用 `set_max_delay -ignore_clock_latency 20ns`（一个低速
  时钟周期）限制数据路径：
  - 慢→快：`request` / `responseReady` / `forceStop` 的翻转握手，以及准静态的
    输入选择控制，在 `dspClock` 域第一级同步触发器处被采样；
  - 快→慢：`responseValid` 与 32+32 位 `edgeCnt` / `phaseCnt` 结果在慢域响应
    寄存器锁存。

  `-ignore_clock_latency` 只量单元 + 布线延迟，不把两棵时钟树的插入延迟算进
  20ns；异步 CDC 的 hold 没有意义，用 `set_false_path -hold` 单独关掉
  （对应 Vivado 的 `set_max_delay -datapath_only 20ns`）。硬宏模式下 PhaseMeter
  是 blackbox，但顶层会按 corner 读入 `07_etm.tcl` 提取的 ETM（输入 setup/hold
  与 clock→output 弧），所以这两条 max_delay 同样覆盖宏引脚路径；宏内部
  dspClock 时序仍在宏 block 内签核。
* `extSig_*` / `intSig_*` / `srcLocked` / `resetn` 是不与采样时钟固定相位的异步输入，
  设为 false path，测量核内部有自己的同步链；
* UART 从口按 `clock` 约束 2ns 输入/输出延迟，输出负载 0.05pF。

### MCMM 与三个 corner

`asic/openroad/config.tcl` 同时读入 `ss_100C_1v60` / `tt_025C_1v80` /
`ff_100C_1v95` 三套 HD liberty；硬宏模式再给每个 corner 加一份宏 ETM Liberty，
用同一个 SDC mode 定义 `ss` / `tt` / `ff` 三个 scene，主优化场景为 `ss`。`dpm-asic-flow synth` 在综合前会用
`dpm-prepare-pdk`（默认准备全部三个 corner）生成这些库；只跑 OpenROAD
阶段时，`config.tcl` 会检查库是否存在并给出明确错误。`06_report.tcl` 的最终报告
逐场景输出 setup/hold WNS/TNS 与功耗。`04_grt.tcl` / `05_drt.tcl` /
`06_report.tcl` 在 `read_db` 后都执行 `set_propagated_clock [all_clocks]`，
最终报告使用 propagated clock（含时钟树延迟）。

## 结果（本机实测）

当前交付基线：675MHz PhaseMeter HS 硬宏 + HD 顶层，ss uncertainty 0.25ns。

* 宏 block：面积 **8070um²**（71% 利用率），ss setup **+0.156ns**、hold
  **+0.176ns**，ss 功耗 **8.97mW**；宏 DRC/天线 0。
* 顶层：面积 **27332um²**（77%），DRC/天线 0；顶层 `clock`（50MHz）域 setup
  WNS **+11.980ns**、hold **+0.402ns**（`dspClock` 路径在宏内部签核）。
* PDN：宏电源引脚与顶层 met4/met5 条带的相位按宏的实际边缘/引脚位置实时计算
  （`macro_top_met4_offset` / `macro_top_met5_offset`）；本轮 `PDN-0110` 0、
  `check_power_grid` 通过。

宏 block 的关键扫描结论（详见本轮宏流程日志）：util 60% + ABC 1.7× 周期是
footprint、面积与 ss setup 同时成立的点；util 65/70% 的 footprint 更小，但
ss setup 降到 +0.084/+0.068ns，低于 0.1ns 的签核目标。宏 block 的耗时特征：
`01_floorplan` 3s、`02_place` 1s、`03_cts` 1s、`04_grt` 4s、`05_drt` 20~40s、
`06_report` 3s（16 线程，16 核机器）。

ABC 脚本搜索（`abc_new` + GIA 搜索脚本）已接入默认综合：硬宏与顶层 HD
各自搜索/复用缓存结果。同一轮 RTL/PDK 下，宏综合面积从 7429.4 降到
6836.4um²、宏 die 从 111.275 降到 106.740um、完整宏 PnR 的 ss setup 从
+0.123 提到 +0.156ns；顶层 HD 综合面积相对 `abc_new` 默认脚本从
14620.3 降到 14146.1um²，完整 PnR 面积从 27923 降到 27332um²，时序余量
与 DRC/天线保持通过。详细对比与复现命令见「ABC 脚本搜索」。

## PnR 调优开关

所有开关都转成 `DPM_*` 环境变量；单独跑某个 Tcl 阶段时也可以直接 export。
优先级：显式命令行参数 > 环境变量 > 内置默认值。

| 开关 | 环境变量 | 作用 | 默认 |
| --- | --- | --- | --- |
| `--utilization` | `DPM_UTILIZATION` | padframe 数字 core 的 floorplan 利用率百分比 | 60 |
| `--macro-core-utilization` | `DPM_MACRO_TOP_UTILIZATION` | 顶层 core 的面积利用率百分比 | 76 |
| `--place-density` | `DPM_PLACE_DENSITY` | 顶层 `global_placement -density` | 0.60 |
| `--macro-utilization` | `DPM_MACRO_UTILIZATION` | 宏 floorplan 利用率百分比 | 60 |
| `--macro-density` | `DPM_MACRO_DENSITY` | 宏 `global_placement -density` | 0.58 |
| `--macro-abc-target-scale` | `DPM_MACRO_ABC_TARGET_SCALE` | 宏 ABC `-D` 相对周期的倍数 | 1.7 |
| `--abc-search` / `--no-abc-search` | `DPM_ABC_SEARCH` | 默认流程先搜索/复用硬宏 ABC 脚本 | 开 |
| `--force-abc-search` | `DPM_FORCE_ABC_SEARCH` | 忽略缓存强制重新搜索 | 关 |
| `--abc-search-dir` | `DPM_ABC_SEARCH_DIR` | ABC 搜索缓存目录 | `build/asic/abc_search` |
| `--abc-search-metric` | `DPM_ABC_SEARCH_METRIC` | 候选评估指标（`place`/`synth`） | `place` |
| `--abc-search-iters` | `DPM_ABC_SEARCH_ITERS` | 退火迭代次数 | 40 |
| `--abc-search-seed` | `DPM_ABC_SEARCH_SEED` | 搜索随机种子 | 1 |
| `--abc-search-initial-ops` | `DPM_ABC_SEARCH_INITIAL_OPS` | 随机种子操作数 | 3 |
| `--abc-search-temperature` | `DPM_ABC_SEARCH_TEMPERATURE` | 退火初始温度 | 0.03 |
| `--abc-search-revert-after` | `DPM_ABC_SEARCH_REVERT_AFTER` | 连续变差回退阈值 | 15 |
| `--abc-search-max-body` | `DPM_ABC_SEARCH_MAX_BODY` | 候选脚本最大操作数 | 30 |
| `--abc-search-area-weight` | `DPM_ABC_SEARCH_AREA_WEIGHT` | 面积折算时序权重 | 1e-4 |
| `--abc-search-target-wns` | `DPM_ABC_SEARCH_TARGET_WNS` | 目标 ss setup WNS（ns） | 0.1 |
| `--abc-search-target-penalty` | `DPM_ABC_SEARCH_TARGET_PENALTY` | 低于目标 WNS 的扣分 | 2.0 |
| `--abc-search-timeout` | `DPM_ABC_SEARCH_TIMEOUT` | 单次评估超时（s） | 180 |
| `--abc-search-candidate-script` | `DPM_ABC_SEARCH_CANDIDATE_SCRIPTS` | 额外搜索种子脚本 | 无 |
| `--top-abc-search` / `--no-top-abc-search` | `DPM_TOP_ABC_SEARCH` | 默认流程先搜索/复用顶层 HD 的 ABC 脚本 | 开 |
| `--force-top-abc-search` | `DPM_FORCE_TOP_ABC_SEARCH` | 忽略顶层缓存强制重新搜索 | 关 |
| `--top-abc-search-dir` | `DPM_TOP_ABC_SEARCH_DIR` | 顶层 ABC 搜索缓存目录 | `build/asic/abc_search_top` |
| `--abc-pass` | `DPM_ABC_PASS` | 显式宏 ABC pass，会跳过自动搜索（`abc`/`abc_new`） | 自动搜索决定 |
| `--abc-script` | `DPM_ABC_SCRIPT` | 显式宏 ABC 脚本，会跳过自动搜索 | 自动搜索决定 |
| `--top-abc-pass` | `DPM_TOP_ABC_PASS` | 显式顶层 HD 的 ABC pass，会跳过自动搜索（`abc` / `abc_new`） | 自动搜索决定 |
| `--top-abc-script` | `DPM_TOP_ABC_SCRIPT` | 显式顶层 HD 的 ABC 脚本，会跳过自动搜索 | 自动搜索决定 |
| `--padframe` | `DPM_PADFRAME` | 换成四边 padframe 顶层 | 关 |
| `--sdc` | `DPM_SDC` | 替换 OpenROAD 默认 SDC | 按 padframe 选择 |
| `--timing-driven-place` | `DPM_TIMING_DRIVEN_PLACE` | 顶层 `global_placement -timing_driven` | 由 virtual CTS/resynth 隐含 |
| `--timing-driven-repair` | `DPM_TIMING_DRIVEN_REPAIR` | 顶层 `-timing_driven_repair_timing` | 关 |
| `--virtual-cts` | `DPM_VIRTUAL_CTS` | 顶层 `-virtual_cts` | 开 |
| `--virtual-cts-max-skew-fraction` | `DPM_VIRTUAL_CTS_MAX_SKEW` | virtual CTS 最大插入延迟占周期比例 | 0.05 |
| `--grt-critical-nets` | `DPM_GRT_CRITICAL_NETS` | `global_route -critical_nets_percentage` | 20 |
| `--useful-skew` | `DPM_USEFUL_SKEW` | CTS `-useful_skew` | 关 |
| `--repair-setup-margin` | `DPM_REPAIR_SETUP_MARGIN` | `repair_timing -setup_margin` | 1.0 |
| `--repair-hold-margin` | `DPM_REPAIR_HOLD_MARGIN` | `repair_timing -hold_margin` | 0.05 |
| `--gate-cloning` | `DPM_GATE_CLONING` | 允许 gate cloning | 开 |
| `--place-resynth-iters` | `DPM_PLACE_RESYNTH_ITERS` | 布局阶段 resynth+增量布局次数 | 2 |
| `--place-resynth-mode` | `DPM_PLACE_RESYNTH_MODE` | resynth 模式（plain/anneal/genetic） | anneal |
| `--resynth-iters` | `DPM_RESYNTH_ITERS` | 每次 resynth 的 ABC 脚本迭代数 | 200 |
| `--resynth-initial-ops` | `DPM_RESYNTH_INITIAL_OPS` | 初始 ABC 脚本操作数 | 3 |
| `--resynth-revert-after` | `DPM_RESYNTH_REVERT_AFTER` | 退火连续变差多少次后回退 | 50 |
| `--resynth-seed` | `DPM_RESYNTH_SEED` | resynth 随机种子 | 1 |
| `--resynth-temp` | `DPM_RESYNTH_TEMP` | 退火初始温度 | 由 required arrival time 推导 |
| `--resynth-population-size` | `DPM_RESYNTH_POPULATION_SIZE` | 遗传算法种群大小 | 8 |
| `--threads` | `DPM_THREADS` | OpenROAD 线程数 | 0（用满 nproc） |

顶层 ABC 搜索与硬宏共用 `--abc-search-*` 超参数（流程会把它们导出到
`DPM_TOP_ABC_SEARCH_*`），但顶层固定 `metric=synth`、只按综合面积排序。

### 宏 PDN 的 met4 / met5 相位（footprint 变化时自动处理）

宏的 met5 电源引脚是横跨宏宽度的长条，顶层 met4 条纹负责把它接出去；两层
都按固定节距排列，但宏的 footprint 会随宏面积变化。旧流程只处理了 met5 相位，
宏 footprint 从 108.4um 缩到 106.3um 后，宏右边缘落进一条 VDD met4 条纹内部，
`MacroEdgeConnectionStrap` 的搭接宽度只有 0.64um，放不下 1.6um 的 via，05 的
`check_power_grid` 报 `PSM-0069`。现在两个相位都由宏的实际几何实时计算：

* `macro_top_met5_offset`：读宏 met5 电源引脚的最小 y 中心，把顶层 met5 条纹
  放到引脚中心两侧各 6.8um，给 `MacroEdgeConnectionStrap` 的生长通道留出同层
  间距；宏的 met5 条纹用 `-extend_by 0.4` 顶到 die 边界，保证生长方向朝有
  顶层条纹的一侧。
* `macro_top_met4_offset`：读宏的右边缘，按顶层 met4 的 VDD/VSS 半节距交错
  （VSS 中心 = `core_xMin + offset + k*27.14`，VDD = VSS + 13.57）反算 offset，
  让最近一条 VDD 条纹的西边缘落在宏右边缘以东 0.05um：宏引脚向东生长时能
  完整覆盖 1.6um 的条纹，via 不再因搭接不足而失败。
* 两个函数都只依赖宏实例的 bbox / LEF 引脚几何与顶层 PDN 的固定节距，不依赖
  具体 footprint；换宏面积、换 core 尺寸都不需要改常数。

## 签核分析（DRC / LVS / IR / EM）

`uv run dpm-asic-signoff`（实现 `asic/flow/dpm_asic_flow/signoff.py`）把流程产物送进
三套签核工具。所有输入都来自 `dpm-asic-flow`；`--design macro675` 同时分析
675MHz 顶层与宏 block（宏用 HS 库与宏自己的 DB），`--design padframe` 分析
`DigitalPhaseMeterPadFrame`（IO pad 从 `sky130_fd_io` 读取，LVS 用
`.magic.lef` 抽象，IR/EM 用 padframe SDC 与本地 IO Liberty；schematic 侧把
`VDDIO`/`VDDC` 分开，电源 pad 的 `P_CORE/P_PAD` 按 HVC/LVC 实例类型落到对应
域）。两种设计都会自动补宏的 LEF/Liberty 并按 675MHz 口径分析。

| 检查 | 工具与输入 | 口径 |
| ---- | ---------- | ---- |
| layout DRC | magic（sky130A tech，CIF 规则）+ KLayout `sky130A_mr.drc`（FEOL/BEOL/offgrid），输入 `dpm_asic.gds` / `phase_meter_macro.gds` | magic 给每单元计数并逐条列顶层规则；KLayout 写 RDB（规则/单元/坐标） |
| LVS | magic 从 `final.def` + LEF 提取顶层连线（单元/宏按 LEF blackbox），netgen 与 `final.v` 比对 | 只比对顶层连接；两侧 VNB/VPB 等 well pin 丢弃，不做单元内部晶体管级比对 |
| IR / EM | OpenROAD psm：读 `final.odb` + ss/tt/ff liberty，按 `--corner`（默认 ff）建 scene、`estimate_parasitics -global_routing` 后 `analyze_power_grid -source_type FULL` | 无 pad/bump，所有 met5 节点视为理想电源；`-enable_em` 输出每段电流；padframe 在内存里删掉 pad 实例，只分析 core PDN |

padframe 的 magic DRC 会跳过：`sky130_fd_io` 的 pad 单元含 magic sky130A tech
不覆盖的高压器件层，直接对整片 GDS 跑 magic 会把 pad 内部判成数万条单元级
违例，不能作为顶层签核依据；padframe 的 layout DRC 以 KLayout 官方
`sky130A_mr.drc` 为准。

```bash
uv run dpm-asic-flow all    # 675MHz 宏流程
uv run dpm-asic-signoff --design macro675    # 顶层 + 宏 block

uv run dpm-asic-flow all --padframe          # 四边 IO + 电源 pad
uv run dpm-asic-signoff --design padframe    # padframe 顶层

# 对保存下来的快照分析（本仓库的分析快照在 build/asic/signoff/<design>/）
uv run dpm-asic-signoff --design macro675 --run-dir build/asic/signoff/macro675
```

输出在 `build/asic/signoff/<design>/`：`top/`、`macro/` 下是原始日志与报告
（`magic_drc.log`、`klayout_drc.xml`、`netgen.log`/`netgen.out`、`power.log` 及
`*_voltage.csv`/`*_em.csv`），`summary.md` / `summary.json` 是汇总。magic/netgen 不在
PATH 时依次用 `DPM_MAGIC`/`DPM_NETGEN` 与 `~/Toolchains/...`；magic 的规则文件从
`--pdk-root`（默认 `~/open-pdks/sources`）取，LEF/liberty 从 `--pdk` 取。

### 结果（上一轮 675MHz 快照，ff corner / 1.8V）

下表来自上一轮宏 footprint（108.4um）的 `--design macro675` 快照；当前宏
footprint 已缩到 106.3um，签核需要复跑。

| 项目 | 675MHz 宏 block | 675MHz 顶层 |
| ---- | --------------- | ----------- |
| magic DRC（顶层单元） | **0** | **0** |
| KLayout DRC | **0** | **0** |
| LVS | match（438/438，442/442） | match（1371/1371，1441/1441） |
| IR 最差压降 VDD / VSS | 1.07mV / 0.572mV（0.06% / 0.03%） | 0.014mV / 0.023mV（0% / 0%） |
| psm 建模功耗 / `report_power` ff | 10.6mW / 18.8mW | 0.285mW / 0.769mW |
| EM 最大分段电流 VDD / VSS | 0.757mA / 0.457mA | 0.0184mA / 0.0185mA |

padframe 当前签核（675MHz 宏 + 四边 pad 环，`--design padframe`，ff corner；
core `VDDC=1.8V`，IO `VDDIO=3.3V`；几何/面积与 LVS/IR/EM 均来自本轮
686.6um die 的产物）：

| 项目 | 结果 | 说明 |
| ---- | ---- | ---- |
| die / core | **686.6 x 726.0um / 206.6 x 246.0um** | 四边 pad 环 + 106.7um PhaseMeter 宏；约 0.498mm² |
| KLayout DRC | **0 条** | OVTV2 pad 内部 predriver 的 `m1.3ab`（`07_gds.py --fix-pad-m1-spacing`）与宏顶边 pin/PDN 的 `m2.2`（`macro/01_floorplan.tcl` keepout）均已修复；宏边界、pad 间 6um 边界、电源 bus/strap/ring、core 标准单元区均为 0 |
| magic DRC | 跳过 | pad 单元含 sky130A magic tech 不覆盖的高压器件层；强制跑会把 pad 内部判成数万条单元级违例 |
| LVS | **match**（devices 1571/1571，nets 1953/1953） | 顶层连线唯一匹配；宏按 LEF blackbox；控制脚由 tie cell 连接，pad 电源脚按 DEF `SPECIALNETS` 归到 `VDDIO`/`VDDC`/`VSS` |
| IR / EM | core-only：VDDC 0.0111mV / VSS 0.0152mV，psm 功耗 0.225mW | 内存里删掉 14 个 pad 实例；宏电流不在顶层 PSM 模型里；EM 最大分段电流 12.9uA |

padframe 的 LVS 已收敛，DRT DRC/天线都是 0，KLayout DRC 为 **0**；pad 间 6um
间距、pad 单元内部 predriver 的 m1.3ab 修正和宏顶边 pin/PDN 避让共同使整片
无 DRC 违例，与 `macro675` 同为“DRC/LVS 0”。

第一版签核暴露的问题已经修完，现在 `macro675` 的 GDS 级 DRC 为 0、LVS match：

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
  流程用 `a2111oi_1` 替代它。
* **HS 单元 CLK pin LEF/GDS 不一致**：`sky130_fd_sc_hs__dfrtp_1` 的 CLK 引脚
  GDS 是 L 形（x<2.045um、y>1.64um 的左上角没有 li1），LEF 却给完整矩形。
  OpenROAD 按 LEF 在缺口处放 L1M1 via 时，via 的 li1 焊盘会与单元内部 li1
  只隔 0.085um，触发 `li.3`（0.17um）。`dpm-prepare-pdk` 合并 HS LEF 时把该
  pin 改成与 GDS 一致的两块矩形，OpenROAD 自动把 via 移到合法位置。
* **OVTV2 pad 内部 m1.3ab**：PDK pad 子单元的窄条与宽 m1 只隔 0.2um；GDS 合并
  时由 `07_gds.py --fix-pad-m1-spacing` 修正，细节见「Padframe 模式」的
  「实现要点」。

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
* `macro675` 的 DRC/LVS 已可用且当前为 0：`uv run dpm-asic-signoff`
  跑 magic/KLayout layout DRC 与 magic+netgen 顶层 LVS（见「签核分析」）。
  padframe 的签核已接入，LVS 为 **match**（1571/1571 devices，1953/1953
  nets），KLayout DRC 为 **0**（OVTV2 pad 内部 m1.3ab、宏顶边 pin/PDN 的
  m2.2 与 HS CLK pin LEF 均已修复）。LVS 仅比对顶层连线，不做单元内部
  晶体管级比对；magic 的 cell 级 via/LEF 抽象计数不在顶层计数里。
* 675MHz 宏流程两个 block 都收敛到 DRC/天线 0；顶层
  现在通过宏 ETM 看到接口的 setup/hold 与 clock→output 弧，并用 `max_delay`
  约束宏接口；宏内部 dspClock 时序仍在宏 block 内单独签核。另有宏 bus 引脚连接
  与宏 PDN 连接的限制，详见「PhaseMeter HS 硬宏（675MHz 默认流程）」的「已知限制」。
* IR/EM 由 `uv run dpm-asic-signoff` 用 OpenROAD psm 分析（`-source_type FULL`、
  psm 只建模部分电流、无封装模型、PDK 无 EM limit 可判），结果见「签核分析」；
  PDN 仍只是基本供电网格。
* 宏 footprint 在 util 60 上是 106.3um；更小的 footprint（65%/70%）宏 block
  自身能收敛，但 ss setup 掉到 0.084/0.068ns，低于 0.1ns 的签核目标，而且顶层
  的宏 PDN 相位要重新核对（顶层 met5 条带偏移按摆放位置实时算，理论上自洽，
  但 65% 以上未实测）。
* 最终时序用 `estimate_parasitics -global_routing` 估计互连寄生，没有接入签核级
  RCX/SPEF；换一种寄生估计方式 WNS 会有 0.1ns 量级的差别（互连占比 <0.5%），
  正式签核应使用校准后的 RCX/SPEF。
* route 阶段已用 propagated clock 做 MCMM 报告；当前宏 block ss setup
  **+0.110ns**、顶层 ff hold **+0.050ns**，上板/签核前仍需按实际时钟抖动
  与 OCV 复核。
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
没有平台分支文件，也没有模块名后缀。packed array 与 state 上的 `fsm_encoding`
对两份产物都生效；FPGA 侧工具链原生支持 packed array，ASIC 侧由 Yosys 脚本里的
`proc` + `bmuxmap -pmux` 展开，两条流程各自按自己读到的那份 RTL 综合，不需要
定义平台宏。
