# DigitalPhaseMeter

基于 **Chisel** 的数字相位计：测量两路同频信号的相位差。测量通路运行在高速时钟域（DSP 域，**450MHz**，由 PL 内 MMCM 从 50MHz 倍频得到），控制、闸门计数与 AXI4-Lite 接口运行在低速时钟域（50MHz）。

**工程状态：已完成并通过实测验收（2026-10-19）。** 测量与控制 RTL、PS↔PL 互联（AXI4-Lite 控制/状态与结果寄存器 + 测量完成中断）、Vivado IP 打包与 block design、PS 侧裸机软件与 PC 侧上位机均已实现；Verilator 单元测试与顶层用例、Vivado xsim 联调仿真、综合实现签核与上板验收均已跑通。本文件只描述当前设计与用法，历史验证记录不随仓库保留。

## 测量原理

高速时钟域内对两路信号分别做边沿检测，得到三个观测量：

| 输出       | 含义                                                    | 理论值                                                     |
| ---------- | ------------------------------------------------------- | ---------------------------------------------------------- |
| `gateCnt`  | 测量窗口内的低速时钟周期数                              | 由 `in.bits.targetGate` 指定，实际值略大（含停止握手开销） |
| `edgeCnt`  | 窗口内参考信号 `extSig_sig1` 的上升沿数                 | `gateCnt × T_clock / T_sig1`                               |
| `phaseCnt` | 每个参考周期内「参考沿 → 被测沿」的高速时钟周期数累加值 | `phaseOffset / T_dspClock × edgeCnt`                       |

`phaseCnt` 的分辨率就是一个高速时钟周期（450MHz 下 2.222ns），因此高速时钟频率越高、闸门时间越长，测量越精确。`phaseCnt / edgeCnt` 量的是从 `extSig_sig1` 上升到**下一个** `extSig_sig2` 上升沿的**无符号**间隔，因此 `0°~360°` 的相位差都与读数一一对应（`>180°` 同样可测；只有按有符号偏移解释时才需要 `|δ| < 180°`；`0°` 时两沿重合，读数按 1 个 DSP 周期的分辨率量化，判据按取模 360° 比较）。

各观测量的容限与精度下界见 [`.agents/skills/dpm-measurement-model`](.agents/skills/dpm-measurement-model/SKILL.md)。

## 模块结构

```text
DigitalPhaseMeterTop（顶层 TopModule：显式主时钟 / 低有效异步复位 / 高速时钟；FPGA 与 ASIC 各生成一份）
    ├── ResetSynchronizer    主时钟域复位：低有效 resetn 异步置位、与 clock 同步释放
    ├── Axi4LiteSlave        AXI4-Lite 从口 → 内部读写命令总线（控制/状态/结果寄存器）
    ├── ControlRegs          控制/状态寄存器堆（含片内源使能与输入选择）+ 结果锁存 + 中断
    ├── SignalInputMux       主时钟域输入选择：片内源使能门控 + 外部输入二选一（纯组合）
    └── Controller           低速域 FSM：闸门计数、与 PhaseMeter 握手、锁存结果
        ├── EdgeDetector ×2    请求 / 停止应答的边沿检测（Both）
        └── PhaseMeter         高速域测量核心（内部含 DSP 域 ResetSynchronizer）
            ├── ResetSynchronizer  DSP 域复位：从 Controller 的 reset 同步得到（异步置位、与 dspClock 同步释放）
            ├── EdgeDetector ×2  sig1 / sig2 的边沿检测（Rising；边沿检测输出再统一打一拍）
            └── DspCounter ×2  DSP 域计数器（FPGA 为 DSP48E1 累加器、ASIC 为分段流水线），分别累计 edgeCnt / phaseCnt（计数器主体由 clear 清零——FPGA 是同步清零、ASIC 接寄存器异步复位端；ASIC 的 `io.value` 直接取各段寄存器、没有输出对齐链，停止使能后等段间进位传播 `asicDspCounterPipeline - 1`（当前 15）拍再读，PhaseMeter 的停止响应按同样深度延后）

（片内无存储：数据通道就是寄存器本身，见下文「PS↔PL 互联」）
```

所有模块的计数器位宽与平台实现由 `Utils.scala` 的 `Config` 集中给出（默认闸门 28 位、边沿/相位 32 位）。`Config.platform` 选择平台：默认 `Platform.FPGA`（DSP 计数器用 DSP48E1 累加器、同步复位），`Config.asic` 为 `Platform.ASIC`（DSP 计数器改成 16 段、每段 2 位的分段流水线，异步复位）。平台由生成主类显式选择：`Emit<Name>` 生成到 `build/chisel/<Name>/`，需要 ASIC 变体的模块再加 `Emit<Name>A` 生成到 `build/chisel/<Name>A/`；同一目录里没有平台分支文件，模块名也不带 `S`/`A` 后缀。

片内信号源的 MMCM（`dpm_mmcm_src`，裸 `MMCME2_ADV` 薄封装）不在 IP 内，而是 BD 里的独立单元；PS 通过 AXI4-Lite 写 MMCM 的寄存器镜像，由单独的 `dpm_src_drp` IP 搬进 DRP 口（即「方案 A」）。

测量接口约定：`Controller.in.valid` 发起一次测量，`out.valid` 一次脉冲返回结果；`targetGate` 在启动的那一拍被 `Controller` 锁存，测量期间改写不影响本次测量（连续测量只需重复发起）。测量窗口会等到被测信号的下一个上升沿才关闭，因此实际 `gateCnt` 略大于目标值。

## 信号输入：外部引脚与片内信号源

测量核心之前有一个输入选择器（`SignalInputMux`，主时钟域，纯组合），两条候选通路：

| 通路       | 来源                                                                   | 约束/时基                                                                     |
| ---------- | ---------------------------------------------------------------------- | ----------------------------------------------------------------------------- |
| 外部输入   | `extSig_sig1` → 引脚 **W18**、`extSig_sig2` → 引脚 **W19**（LVCMOS33） | 异步输入，`set_false_path`；在测量域经 `EdgeDetector` 的 ASYNC_REG 采样链同步 |
| 片内信号源 | PL 内 MMCM（`dpm_mmcm_src`）的两路输出                                 | 频率/相位差由 PS 写 MMCM 寄存器镜像（`dpm_src_drp`）设定；同样按异步输入采样  |

两条通路共用同一条采样链：选择器本身在主时钟域，它的**输出**才进测量域，对测量域是一条异步被测信号（与外部引脚同一待遇）。使能与选择位来自同一域的 `SIG_CTRL`，因此不需要任何跨时钟域配置通路。

### 片内信号源：MMCM 的两路输出

```text
        ┌───────────────────────────────┐   clkOut1（f_sig，相位 φ0）──► dpm_top/intSig_sig1 ─┐
        │ dpm_mmcm_src（裸 MMCME2_ADV） │   clkOut2（f_sig，相位 φ1）──► dpm_top/intSig_sig2 ─┤
        │  参考时钟 = FCLK_CLK0 (50MHz) │                                                  ├─► SignalInputMux
        │  DRP ◄── dpm_src_drp（AXI 口）┼── PS：写 MMCM 寄存器镜像 → 写 LOAD → 等 locked   │   ↕ 外部引脚
        └───────────────────────────────┘                         │                        │
                                                                  └► locked ──► SIG_STATUS │
                                                                                            ▼
                                                       PhaseMeter 的异步采样链（与外部输入共用）
```

- **频率** = VCO / D，VCO = 50MHz × MULT / DIVCLK（VCO 必须落在 600～1200MHz），D 为 `CLKOUTx` 的整数分频（1..126），因此输出频率下限约 4.7MHz（600MHz ÷ 126）；实际可用上限受相位计采样率限制，验证覆盖到 50MHz。
- **相位差** = 两个输出各自的相位寄存器之差，步长为 1/8 VCO 周期（VCO 1000MHz 时 125ps，折算到输出是 `45/D` 度）。
- 两者都由 PS 算出 **MMCM 的 16 位寄存器值**，写进地址段 `0x43C1_0000` 的 `dpm_src_drp`（`0x08..0x24` 八个寄存器镜像 + `0x28` LOAD），控制器再按固定顺序搬进 MMCM 的 DRP 口。位域与编码规则（XAPP888）的权威参考实现是 `host/dpm_host/sig.py` 与 `ps/include/dpm_regs.h`（两者逐位一致，由 `host/tests/test_sig.py` / `ps/tests/test_sig.c` 对拍）。**改完写 LOAD 让 MMCM 重新锁定，期间两路输出会停止**（应在测量空闲时改）。
- **9 位相位码限制**：`m = round(相位 × D / 45000) ≤ 511`，因此可请求的相位上界为 `min(23017499/D, 359999)` 毫度；越界请求由固件显式回 `ERR_PARAM`（字段截断会让相位回绕）。`D ≤ 126`（HIGH_TIME + LOW_TIME 各 6 位）。
- **重配置必须先拉高 MMCM 的 `RST`**：`dpm_src_drp` 在收到 LOAD 后自动完成 `RST=1 → 8 笔 DRP 写 → RST=0 → 重新锁定`，软件只需轮询 `locked`。

### 切换与配置（PS 视角）

1. （可选）写 MMCM 寄存器镜像（`0x08..0x24`）设定片内源的频率与相位差，写 `0x28` LOAD 后等 `locked`；
2. 写 `SIG_CTRL = (1<<0) | (1<<1)`：使能片内源并把它接到测量核心（`1<<0` = enable，`1<<1` = srcSelect）；
3. 读 `SIG_STATUS` 确认 `srcLocked = 1`、`sourceReady = 1`。使能门控与二选一都在主时钟域、与写 `SIG_CTRL` 的寄存器堆同域，因此**写这一笔的同时切换就已经生效**；
4. 按常规流程启动测量。切回外部输入写 `SIG_CTRL = 0` 即可。

注意：

- **配置与切换都应在 `STATUS.busy = 0` 时进行**：切换输入源会让正在进行的测量作废；MMCM 重配置期间两路输出停止，正在等待边沿的测量会一直挂着。
- **选择片内源时必须让源真的产生边沿**：`SIG_CTRL.enable = 1` 且 MMCM 已锁定，否则两路输出恒低，测量会一直停在「等待参考沿」的状态（写 `CTRL.forceStop` 可直接中止并恢复，或切回有边沿的输入源）。`SIG_STATUS.sourceReady` 给出这个前提是否满足（选择外部输入时恒为 1，因为外部是否有信号无法在 PL 内判断——用一次测量的 `edgeCnt` 即可确认）。

## PS↔PL 互联与寄存器接口

```text
        ┌──────────────┐  M_AXI_GP0 (AXI3)   ┌───────────────────────┐
        │  Zynq-7000   ├────────────────────►│ axi_protocol_converter│
        │  PS7         │  50MHz              │   AXI3 → AXI4-Lite    │
        │  FCLK_CLK0   ├──┬─────────────────►└───────────┬───────────┘
        │  IRQ_F2P[0]  │  │  ┌────────────────────────┐    │ s_axi_lite
        └──────────────┘  └─►│ clk_wiz (MMCM)         ├──┐ ▼（4KB 寄存器区）
                        ▲    │ + Safe Clock Startup   │   │  dpm_top（本仓库打包的 IP）
                        │    └────────────────────────┘   │
                        │       450MHz DSP 域时钟 ────────┘
                        │
                    interrupt
```

**DSP 域时钟 450MHz**：Zynq-7000 的 PS `FCLK` 上限 250MHz（在 BD 里请求更高会被静默降到 250MHz），因此测量核心的高速时钟由 **PL 内的 `clk_wiz`** 从 `FCLK_CLK0`(50MHz) 倍频得到（VCO 1012.5MHz）。「MMCM 锁定前不来时钟」由 **clk_wiz 自带的 Safe Clock Startup** 保证。当前签核结果（xc7z010clg400-1，Vivado 2025.2，2026-11-23 用 HEAD 的 RTL 重跑 `uv run dpm-vivado-flow`）：**WNS = +0.271ns、WHS = +0.019ns、WPWS = +0.067ns，TNS = THS = 0、0 个失败端点**；methodology 0 新问题（13 条已 waive）、DRC 0、综合实现日志 0 warning。整体 WNS 的限制者仍是 clk_wiz 内部 Safe Clock Startup 路径；测量域自身最差 setup 路径余量 +0.341ns（`forceStop` 边沿检测链 → FSM 状态寄存器 D）。`impl_stability.tcl` 的 6/6 稳定性结论对应 2026-10-19 网表，RTL 改动后需重跑后再引用。详细策略、告警清理与签核方式见 [`vivado/README.md`](vivado/README.md) 与 [`.agents/skills/dpm-vivado-ip`](.agents/skills/dpm-vivado-ip/SKILL.md)。

- **所有数据都走 AXI4-Lite 寄存器（GPIO 式）**：一次测量的结果只有 4 个字，PL 侧直接把最新结果锁存在只读寄存器里，PS 收到中断后连续读 4 个寄存器即可拿到一条完整结果。IP 内部没有任何片内存储，对外也只有一个 AXI 从口。
- **中断**：结果锁存完成（或上一次结果被覆盖而丢失）后拉起 `interrupt`（高电平），经 `IRQ_F2P[0]` 通知 PS；软件写 `IRQ_STATUS` 清中断。
- **地址窗口**：`s_axi_lite` 占 4KB（0x43C0_0000），实际只用到前 0x34 字节；片内源的 MMCM 动态重配置口占另一段 4KB（0x43C1_0000）。

### 寄存器映射（`s_axi_lite`，基地址 0x43C0_0000）

| 偏移 | 名称           | 访问 | 说明                                                                                                                                                                                                           |
| ---- | -------------- | ---- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 0x00 | `CTRL`         | 混合 | [0] `start`：写 1 启动一次测量（自清脉冲，`busy` 期间忽略）；[1] `irqEnable`：中断使能；[2] `clear`：写 1 当拍复位结果寄存器与全部标志（不清 `busy`，在途测量继续完成并照常锁存结果）；[3] `forceStop`：写 1 强制中止在途测量并撤销 `busy`（不产生结果，不动结果区与标志）。读回时 bit0/bit2/bit3 恒为 0 |
| 0x04 | `STATUS`       | RO   | [0] `busy`：测量中；[1] `resultValid`：有未被读走的结果；[2] `lost`：有结果被覆盖丢失；[3] `irqPending`                                                                                                        |
| 0x08 | `GATE_TARGET`  | RW   | [27:0] 目标闸门计数（低速时钟周期数），按字节选通写入                                                                                                                                                          |
| 0x0C | `RESULT_GATE`  | RO   | 最新结果的 `gateCnt`，实际闸门计数（不复位，须 `resultValid=1`）                                                                                                                                                |
| 0x10 | `RESULT_EDGE`  | RO   | 最新结果的 `edgeCnt`，窗口内参考信号上升沿数（不复位，须 `resultValid=1`）                                                                                                                                     |
| 0x14 | `RESULT_PHASE` | RO   | 最新结果的 `phaseCnt`，相位计数（不复位，须 `resultValid=1`）                                                                                                                                                  |
| 0x18 | `RESULT_SEQ`   | RO   | 最新结果的记录序号（复位为 0，须 `resultValid=1`）                                                                                                                                                             |
| 0x1C | `LOST_COUNT`   | RO   | 结果未被读走即被覆盖的次数                                                                                                                                                                                     |
| 0x20 | `IRQ_STATUS`   | W1C  | [0] 中断挂起、[1] `resultValid`（写 1 表示结果已读走）、[2] 丢失计数：均写 1 清除                                                                                                                              |
| 0x24 | `VERSION`      | RO   | `0x4450_4D02`（"DPM2"）                                                                                                                                                                                        |
| 0x28 | `CAPS`         | RO   | [7:0] 每条结果字数 = 4；[15:8] 结果深度 = 1；[16] 数据通道为寄存器 = 1；[17] 带片内信号源与输入选择寄存器 = 1                                                                                                  |
| 0x2C | `SIG_CTRL`     | RW   | [0] `enable`：片内源使能（0 时两路输出恒低）；[1] `srcSelect`：0 = 外部引脚输入、1 = 片内信号源。整体按 bit0 字节写入                                                                                          |
| 0x30 | `SIG_STATUS`   | RO   | [0] `enable`；[1] `srcSelect`；[2] `srcLocked`：片内源 MMCM 已锁定；[3] `sourceReady`：当前选择在配置上可用（选外部恒为 1，选片内源要求使能且 MMCM 已锁定）                                                    |

`CTRL` 是「普通读写位 + 写 1 触发位」的混合：`irqEnable` 每次写 `CTRL` 都按 bit1 整体更新，因此启动测量时要写 `CTRL = (1<<1) | (1<<0)`。

`forceStop` 与 `clear` 分工不同：`clear` 只清结果区与标志、**不中止测量**（`busy` 保持，在途测量继续跑完）；`forceStop` **中止在途测量并撤销 `busy`**、不产生新结果，也不改动已有结果与标志。测量因为选中的输入源没有边沿而永远等不到参考沿时，写 `forceStop` 是直接的恢复手段（随后可重新配置源并启动下一次测量）。串口协议层对应 **`STOP`（0x0F）** 命令：PS 固件负责写这一位，CLI `dpm_host stop` 与 GUI 的 STOP 按钮调用它；连续模式下 `STOP` 会把模式退回 `single`。该位是写 1 触发脉冲，读回为 0；写 `CTRL` 时 bit1 仍按整字更新，需要保持中断使能时把 `(1<<1)` 一起写入。

### 数据交换流程（PS 视角）

0. （用片内源时）先用 MMCM 的 DRP 寄存器配置频率与相位差，再写 `SIG_CTRL` 选中它；
1. 写 `GATE_TARGET` 设定闸门时间；
2. 写 `CTRL = (1<<1) | (1<<0)`：保持中断使能并启动一次测量；
3. 等待 `IRQ_F2P[0]` 中断（也可以轮询 `STATUS.busy` 变 0）；
4. 依次读 `RESULT_GATE` / `RESULT_EDGE` / `RESULT_PHASE` / `RESULT_SEQ`，得到一条完整结果；
5. 写 `IRQ_STATUS = (1<<0) | (1<<1)`：清中断挂起位，同时告诉 PL「结果已读走」——否则下一次测量的结果会被记为丢失。

结果寄存器只保留最新一条：软件还没读走就再次测量，旧结果会被覆盖、`LOST_COUNT` 加一。结果寄存器**不复位**：在四个结果字中，系统复位只把 `RESULT_SEQ` 置 0，`RESULT_GATE`/`RESULT_EDGE`/`RESULT_PHASE` 保持复位前的值（上电后为未定义值），因此复位后、首次测量完成前以及任何 `resultValid = 0` 的时刻都不得解释这些字段；需要清零结果区时写 `CTRL` 的 `clear` 位。需要中止卡住的在途测量时发 `STOP` 命令（PS 写 `CTRL.forceStop`；`clear` 不清 `busy`、也不中止测量）。与 `Controller` 交互的时序要点：启动时锁存 `GATE_TARGET`（测量期间改写不影响本次测量）；结果在 `out.valid` 那一拍一次性锁存并置中断；「软件清标志」与「新结果到达」同拍时按新结果优先。

## 目录结构

```text
src/                                Chisel 源码，每个模块一个文件，附 Emit<Name>（FPGA）与需要时的 Emit<Name>A（ASIC）生成主类
test/                               Verilator C++ 测试（测量通路与顶层 IP）：每个 <Name>.cpp 自动注册一个测试目标（构建时自动生成对应 Chisel 产物），FPGA/ASIC 共用的测试逻辑放在 <Name>.cppm（如 DspCounterCommon）
sim/                                Vivado xsim 的 SystemVerilog 激励与运行脚本（只做真实 MMCM 联调）
vivado/                             Vivado IP 打包、block design、综合实现脚本与顶层约束
asic/                               Yosys + OpenROAD 的 sky130 HD ASIC 流程（read_slang、clockgate、floorplan、CTS、布线、GDS）
build/chisel/<Name>/                Chisel 生成的 SystemVerilog 与 filelist.f（FPGA 产物；ASIC 变体在 <Name>A/；构建产物，不入库）
ps/                                 PS 侧裸机 C 服务端（串口协议、AXI/DRP 驱动、startup/linker）
host/                               PC 侧 Python 上位机（协议、CLI、PySide6 GUI、仿真后端）
docs/                               串口协议与上板指南
spec/                               金标准向量、独立仿真服务端、规格自检与验证脚本
.agents/skills/                     项目级 skill：RTL 生成、测试、测量模型、AXI/Vivado、上位机协议、交付前检查
```

## 环境

| 依赖                                     | 用途                                            |
| ---------------------------------------- | ----------------------------------------------- |
| JDK + Mill                               | 由 Chisel 生成 SystemVerilog（用仓库根 `./mill`；使用系统 PATH 上的 JDK，Mill 版本在 `build.mill` 头部固定）；Verilator 测试目标构建时也会自动调用它 |
| xmake ≥ 3.1.1                            | 构建 Verilator 测试目标、运行测试；构建目标时自动调用 `./mill emit <模块名>` 生成/更新 SV |
| Verilator ≥ 5.050                        | 编译生成的 SystemVerilog（测量通路与顶层测试）  |
| clang（支持 C++20 模块，本项目用 C++26） | 编译测试代码，**不支持 gcc**                    |
| Vivado（本项目在 2025.2 上验证）         | 打包 IP、创建 block design、xsim 仿真、综合实现 |
| Yosys 0.71（含 `read_slang` / `clockgate`）+ OpenROAD 26Q4 | sky130 HD ASIC 实现；KLayout 可选用于导出 GDS |
| uv + Python ≥ 3.12                       | PC 侧上位机与 spec/ 验证脚本                    |

Verilator 测试目标在编译 SV 之前会自动调用下文「生成 SystemVerilog」里的生成入口（`script/rule.lua` 的 `mill.verilator.shared` 规则，逐目标执行 `./mill emit <模块名>`），所以跑 `xmake test` / `xmake run` 前不需要手工生成；JDK 与 Mill 因此也是跑这些测试的前提。

构建定义（`build.mill`）用 Scala 3（`scalaVersion = "3.10.1"`）与 Chisel 快照：`chiselVersion = "latest.integration"` 让 Coursier 始终解析到快照仓库里最新的 Chisel 快照，而不是钉死某个 `+<构建号>-<提交哈希>`。Chisel 的正式发布只有 Scala 2.13 构件，Scala 3 构件只随快照发布，因此额外注册了 Sonatype Central Portal 的 snapshots 仓库。解析结果受 Coursier 元数据缓存 TTL（默认 24h）约束，需要立即拉取最新快照时用 `COURSIER_TTL=0s ./mill compile`（或 `emit`）。

## 使用

### 生成 SystemVerilog（产物在 `build/chisel/<Name>/`）

```bash
./mill emit                                  # 全部 Emit<Name>（测量通路、顶层 IP、DRP 控制器等）
./mill emit Controller DigitalPhaseMeterTop  # 只生成指定模块（多个模块名写在一条命令里）
./mill emit --force Controller               # 强制重新生成（--force 必须写在模块名之前）
./mill emit --check                          # 只查询全部 Emit<Name> 是否需要重新生成（不生成、不写缓存）
./mill emit --check Controller               # 只查询指定模块（--check 与 --force 互斥）
./mill runMain DigitalPhaseMeter.EmitController  # 无条件运行单个主类
```

`emit` 按内容缓存：入口点（`Emit<Name>` 主类）及其传递依赖的字节码依赖闭包没有变化时直接跳过，变化时才执行一次（判定看编译产物、不看源码文本，不改变字节码的编辑不会触发重跑）；缓存按主类隔离，例如改 `PhaseMeter` 只会让依赖它的入口点重跑。缓存命中后还会检查约定产物 `build/chisel/<Name>/filelist.f` 是否存在，产物被删掉时会重新生成。缓存文件在 `build/chisel/.emit-cache/`，`./mill clean` 不会删 `build/chisel/`；需要无条件重跑时用上面的 `runMain`（单个主类）或 `--force`（`emit`）。构建定义与缓存实现见仓库根 `build.mill`。

`emit --check` 只查询、不生成：模块名写法与 `emit` 相同（省略时检查全部 `Emit<Name>` 入口点，多个模块名写在一条命令里），判定依据与 `emit` 的缓存完全一致——同一个缓存键（入口主类及其传递依赖的字节码闭包叠加依赖 classpath 标识等）加上产物 `build/chisel/<Name>/filelist.f` 的存在性检查。它逐模块输出是否需要重新生成及原因（产物缺失、无缓存记录、入口点或其传递依赖的字节码变化），但**不执行生成、不写 `build/chisel/.emit-cache/` 缓存、不改动 `build/chisel/` 下的产物**。全部模块已是最新时退出码为 0；只要有模块需要重新生成，就逐条输出原因并打印汇总，以非零退出码失败（检查语义，与 `./mill fix --check` 相同），适合在 CI 或提交前确认生成产物是否最新。`--check` 与 `--force` 互斥，同时使用会报错；两者都必须写在模块名之前。

每个平台的每个模块只生成**一份**产物：复位同步由纯 RTL 的 `ResetSynchronizer` 实现，同一平台内 Verilator、xsim 与综合共用同一份 RTL，没有 `--type=sim|syn` 的差别。FPGA 与 ASIC 是两份独立产物（不同目录、显式 emit），不是同一份产物里的 `ifdef` 分支。各消费入口对生成的处理不同：Verilator 测试目标的构建规则会在编译前自动执行 `./mill emit <模块名>`（需要时加 `--force`），所以改完 RTL 直接跑 `xmake test` / `xmake run` 即可；`sim/run_handoff_tb.sh` 默认也自带生成入口；Vivado 流程不会替你生成，改完 RTL 仍需先跑 `./mill emit DigitalPhaseMeterTop MmcmDrpController`（见 [`vivado/README.md`](vivado/README.md)）。生成入口的调用形式与陷阱见 [`.agents/skills/dpm-chisel-rtl`](.agents/skills/dpm-chisel-rtl/SKILL.md)。

平台由生成主类显式选择，不注入任何宏：`./mill emit <Name>` 用默认的 `Config.fpga`（同步复位）生成到 `build/chisel/<Name>/`；需要 ASIC 实现时用 `Emit<Name>A`（`Config.asic`，异步复位、DSP 计数器为分段流水线）生成到 `build/chisel/<Name>A/`。目前有 ASIC 变体的是 `DigitalPhaseMeterTop`、`DspCounter` 与 `PhaseMeter`。Verilator、xsim 与 Vivado 只消费 FPGA 目录，ASIC 流程只消费 `build/chisel/DigitalPhaseMeterTopA/`；产物里没有 `ifdef` 平台分支，消费方既不需要定义平台宏，也不需要 `--top`（产物目录里只有 `DigitalPhaseMeterTop` 一个顶层模块）。

模块名可以用 `override def desiredName` 与类名不同（例如 `EdgeDetector` 生成 `EdgeDetectorRising` / `EdgeDetectorBoth`，`Axi4LiteSlave` 把地址/数据位宽编进名字、生成 `Axi4LiteSlaveA6D32`，其中的 `A` 是 addr 而不是 ASIC）：`build/chisel/<Name>/` 下的文件名与 `filelist.f` 中的模块名以生成结果为准，`xmake`、xsim 与 Vivado 都按 `filelist.f` 取文件，不按目录名推导。

### 代码检查

```bash
./mill compile                 # 编译器 lint（-Werror），0 warning 门禁
./mill fix --check             # Scalafix 规则检查
./mill fix                     # 自动修复可修的规则（导入排序等）
scalafmt --test                # 格式检查（scalafmt 就地修复）
```

Scalafix 通过 Mill 的 scalafix 插件执行，规则与配置仍在 `.scalafix.conf`，只作用于 `src`。`src` 与 Mill 构建定义 `build.mill` 都用 Scala 3：`build.mill` 由 Mill 自己编译，不在 Scalafix 规则范围内，但同样要按 scalafmt 风格格式化；格式化用 scalafmt CLI，不是 Mill 任务。规则内容、有意关闭的检查项与验证报告要求见 [`.agents/skills/dpm-pre-delivery-check`](.agents/skills/dpm-pre-delivery-check/SKILL.md)。

### Verilator 测试（测量通路与顶层 IP）

```bash
xmake test -v                             # 全部测试
xmake run Controller                      # 单个测试目标（定位问题用）
```

构建测试目标前会自动调用生成入口：每个 `<Name>Verilator` 目标先执行 `./mill emit <Name>`（只生成该目标对应的模块；`test/xmake.lua` 用 `mill.verilator.shared` 规则接入，规则定义在 `script/rule.lua`），再把 `build/chisel/<Name>/filelist.f` 列出的 SV 交给 Verilator。因此改完 RTL 不需要先手工跑 `./mill emit`；要强制重新生成时用 `./mill emit --force <Name>`。顶层目标与其它目标走同一条规则，不需要额外指定 `--top` 或注入平台宏（产物目录里只有一份 FPGA 实现，`DigitalPhaseMeterTop` 是唯一顶层）；`DspCounterA` / `PhaseMeterA` / `DigitalPhaseMeterTopA` 目标分别生成并编译 `build/chisel/DspCounterA/`、`build/chisel/PhaseMeterA/` 与 `build/chisel/DigitalPhaseMeterTopA/` 的 ASIC 实现。

测试目标共 14 个：`ClockDivider`（33.333 小数分频，2ns 输入时钟，33/34 周期抖动与 4 位尾数平均分频比）、`Controller`（复位、闸门/相位计数、窗口跟随、连续测量一致性、强制停止中止在途测量）、`DigitalPhaseMeterTop` / `DigitalPhaseMeterTopA`（同一份测量/控制逻辑的 FPGA 与 ASIC 实现，共用 [`test/DigitalPhaseMeterTop.cppm`](test/DigitalPhaseMeterTop.cppm)；FPGA 走 AXI4-Lite、ASIC 走 UART）、`DspCounter` / `DspCounterA`（FPGA 单级 DSP 累加器与 ASIC 分段流水线计数器，共用 [`test/DspCounter.cppm`](test/DspCounter.cppm)）、`EdgeDetector`、`MmcmDrpController`、`PhaseMeter` / `PhaseMeterA`（FPGA 与 ASIC 实现，共用 [`test/PhaseMeter.cppm`](test/PhaseMeter.cppm)）、`ResetSynchronizer`、`UartRx` / `UartTx` / `UartSlave`（921600 8N1，20ns 时钟；数据位序、停止位时序、单周期 valid 与数据对齐、连续帧、帧错误与短毛刺，以及 UART→寄存器命令的地址/strb/小端数据与读响应）。顶层 IP 的 `DigitalPhaseMeterTop` / `DigitalPhaseMeterTopA`：FPGA 版用 AXI4-Lite BFM 按真实基地址 `0x43C0_0000 + 偏移` 驱动，ASIC 版按 UART 控制帧 + 4 字节小端数据帧访问同一套寄存器，覆盖复位/寄存器默认值（结果字 `RESULT_GATE/EDGE/PHASE` 不复位、`RESULT_SEQ` 复位为 0）、写数据先到（AXI）与字节选通、测量启动与中断时序、W1C 与只读寄存器写忽略、结果锁存与 `LOST_COUNT`、`CTRL.clear`、`CTRL.forceStop`（含「无沿卡住 → 强制停止 → busy 清零 → 重新测量」）、目标闸门锁存，以及片内源/外部输入切换。**顶层寄存器通路由这两个目标守门**：动 `Axi*.scala`、`ControlRegs.scala`、`DigitalPhaseMeterTop.scala` 或 `Utils.scala` 的 `Config`/`Platform` 必须跑 `xmake test -v`，并把新寄存器纳入 [`test/DigitalPhaseMeterTop.cppm`](test/DigitalPhaseMeterTop.cppm)。测试目标的注册方式、ASIC 变体与公共 `.cppm` 约定、时间精度与常见陷阱见 [`.agents/skills/dpm-verilator-testing`](.agents/skills/dpm-verilator-testing/SKILL.md)。

### xsim 仿真（MMCM 联调）

```bash
sim/run_handoff_tb.sh          # 片内源 ↔ 测量通路联调（真实 MMCM 行为模型 + 80 个测量点）
sim/run_handoff_tb.sh --no-gen # 跳过生成入口（RTL 已是最新时）
```

`sim/` 只保留依赖厂商 MMCM 原语（unisims_ver 的 `MMCME2_ADV`）的联调激励，判定依据是日志里出现 `HANDOFF_SUMMARY ... fails=0`（xsim 的退出码不足以判定失败）。激励覆盖内容与实测陷阱见 [`sim/README.md`](sim/README.md)。

### Vivado：打包 IP、创建 BD、综合实现

```bash
uv sync                                                 # 把 dpm-vivado-flow 装进根 .venv（一次性）
uv run dpm-vivado-flow                                  # 官方增量流程：只重跑变化的阶段/run
uv run dpm-vivado-flow --status                         # 查看 stamp/指纹/DCP/报告状态
uv run dpm-vivado-flow --force                          # 需要时全量重建
vivado -mode batch -source vivado/impl_stability.tcl -tclargs 6  # 同策略 6 次独立实现，验证余量稳定性
```

底层的 IP 打包 / BD 构造脚本仍可单独执行（`vivado/package_ip.tcl`、`vivado/package_src_ip.tcl`、
`vivado/create_bd.tcl`），但推荐用 `dpm-vivado-flow`，它会自动处理 IP → BD → 综合/实现的依赖顺序
并复用已完成的结果。流程细节、增量复用矩阵、地址映射与告警清理见
[`vivado/README.md`](vivado/README.md) 与 [`.agents/skills/dpm-vivado-ip`](.agents/skills/dpm-vivado-ip/SKILL.md)。

### ASIC 实现（Yosys + OpenROAD，sky130 HD）

```bash
uv run dpm-asic-flow --pdk /home/luo/skywater-pdk             # 综合 + floorplan + place + CTS + route + GDS
uv run dpm-asic-flow --pdk /home/luo/skywater-pdk floorplan   # 也可以只跑到某个阶段
DPM_DSP_FREQ_MHZ=300 uv run dpm-asic-flow all                 # 换目标频率（默认 450MHz）
uv run dpm-prepare-pdk                                         # 准备 ss/tt/ff 三个 corner 的 PDK 派生文件（默认全部）
```

`uv sync` 会把 `asic/flow`（`dpm-asic-flow`、`dpm-prepare-pdk`）与 `vivado/flow` 一起
装进根 `.venv`。`dpm-asic-flow synth` 先用 `./mill emit DigitalPhaseMeterTopA` 生成异步复位实现到
`build/chisel/DigitalPhaseMeterTopA/`，再把该目录的 `filelist.f` 改写成
`build/asic/synth/filelist.f`（`--padframe` 时改为生成
`DigitalPhaseMeterPadFrame` 并消费它的 `filelist.f`）。Yosys 前端用 `read_slang` 读这份文件（顶层
`DigitalPhaseMeterTop`，不定义任何平台宏），综合固定使用 `ss_100C_1v60`：
`clockgate` 从 ss liberty 自动选 ICG 做时钟门控，`dfflibmap`、`read_liberty` 与
ABC 分域时序映射也都用 ss。ABC 分域映射：顶层只有 50MHz 的 clock 域，`map.tcl` 固定 `-D 20000`；dspClock
域由 `synth_macro.ys` 按 `DPM_DSP_FREQ_MHZ`（默认 675MHz）单独映射。状态寄存器带
`fsm_encoding="auto"`；firtool 保留 packed array，ASIC 的三个综合脚本在 `synth`
前用 `proc` + `bmuxmap -pmux` 把状态转移表的 `$bmux` 展开成 `$pmux`，标准
`synth` 即可提取并重编码两个 FSM（Yosys 为 one-hot）。OpenROAD 在
`asic/openroad/config.tcl` 同时读入 ss/tt/ff
三套 liberty 并定义 ss/tt/ff 三个 scene（MCMM），`dpm-asic-flow synth` 会先准备三个
corner；floorplan 的 `-utilization 60` 即 0.6，UART 从口的 11 个 IO 按端口顺序
平均约束到芯片左右两边。另有实验性的 `--padframe` 四边 pad 环（11 个 OVTV2
信号 pad + 3.3V/1.8V/VSS 三个电源 pad 分到 die 四边，用 sky130_fd_io 库）。
Chisel 生成的 `DigitalPhaseMeterPadFrame` 与 core 由 Yosys 一起综合，不再依赖
手写 wrapper；pad 控制脚写成 0/1 后经 `hilomap -singleton` 和 OpenROAD
`repair_tie_fanout` 接成 tie cell；可完整跑到
详细布线与 GDS；纯 HD 版 die 667.5 x 726um。`--padframe --phasedet-macro` 还能把
675MHz 的 PhaseMeter HS 硬宏摆进 padframe core（die 694.8 x 726um）；两种 padframe
都 LVS match，KLayout DRC 为 0（OVTV2 pad 内部 m1.3ab 与宏 pin/PDN 均已在流程中修正），见
[`asic/README.md`](asic/README.md#padframe-模式padframe实验)。产物在 `build/asic/`。查看最终 GDS：

```bash
klayout -l build/asic/openroad/dpm_asic.lyp build/asic/openroad/dpm_asic.gds
```

图层含义、GDS 层号表与查看方法见 [`asic/README.md`](asic/README.md#查看-gds-与图层含义)；
约束、阶段划分、实测结果与限制也在该文件。综合用 `read_slang` 层次 + 按模块边界
分域 ABC（顶层 50MHz / PhaseMeter 450MHz），dspClock 频率由 `DPM_DSP_FREQ_MHZ`
控制（默认 450MHz，Yosys 与 OpenROAD 同源）。默认流程就是 450MHz + PnR 调优
（virtual CTS、GRT critical nets 20%、setup margin 1.0、gate cloning、2 次布局迭代
resynth），UART 顶层实测 ss setup **+0.196ns**、hold +0.239ns、面积 **22761um^2**，DRC 与
天线 0。450MHz 能收敛的关键是 ASIC 计数器用 16×2 位分段流水线（每段 2 位、段间进位
寄存），0.3ns uncertainty 下不依赖 retime。详见 [`asic/README.md`](asic/README.md)。

### PS 侧固件与上位机

```bash
bash ps/build.sh                          # 交叉编译裸机程序，并构建宿主机验证台
uv run pytest -q                          # PC 侧上位机与协议测试
uv run python -m dpm_host --help          # CLI
uv run python -m dpm_host gui             # PySide6 GUI
```

上板步骤（BD 串口参数、重建 bitstream、BOOT.bin、JTAG 加载、验收脚本）见 [`docs/bringup.md`](docs/bringup.md)；串口协议契约见 [`docs/ps-protocol.md`](docs/ps-protocol.md)；PS 侧与上位机侧细节分别见 [`ps/README.md`](ps/README.md)、[`host/README.md`](host/README.md)。

## 验证状态

工程已完成并通过实测验收（2026-10-19）。可复跑的验证入口：

| 层次         | 入口                                                           | 说明                                                               |
| ------------ | -------------------------------------------------------------- | ------------------------------------------------------------------ |
| RTL 单元     | `xmake test -v`                                                | Verilator：测量通路与复位/DRP 语义                                 |
| 顶层 AXI     | `xmake test -v`                                                | Verilator：顶层 IP 的寄存器读写、中断、结果锁存、输入源切换、强制停止 |
| MMCM 联调    | `sim/run_handoff_tb.sh`                                        | xsim：真实 MMCM 行为模型，80 点相位/频率比对                       |
| 协议与换算   | `uv run pytest -q`、`uv run python spec/selftest_spec.py`      | 上位机单测、C/Python/金标准三方一致性自检                          |
| 离线验收演练 | `bash ps/tools/onboard_accept_sim.sh`                          | C 验证台经 pty 跑完整验收流程（80 点扫描）                         |
| 综合实现签核 | `uv run dpm-vivado-flow` + `build/vivado` 下的时序报告         | 450MHz：WNS +0.271ns / WHS +0.019ns / 0 失败端点（稳定性需按 RTL 版本复跑） |
| 上板验收     | `uv run python ps/tools/onboard_accept.py --port /dev/ttyUSB0` | JTAG 冷启动 + 串口链路 + 协议 + 80 点扫描                          |
| ASIC 实现    | `uv run dpm-asic-flow`                                         | Yosys + OpenROAD sky130 HD：450MHz dspClock（ss setup +0.216ns、hold +0.213ns）、ss 综合、ss/tt/ff MCMM、利用率 60%、0 DRC/天线 |

> 上表的**综合实现签核**已于 2026-11-23 用当前 HEAD 的 RTL 重跑（单次实现，数据见
> [`vivado/README.md`](vivado/README.md)）；**上板验收**仍是 2026-10-19 的记录。
> `impl_stability.tcl 6` 的 6/6 稳定性结论对应 2026-10-19 网表，RTL 改动后需重跑后再引用。

报告验证结果时请注明实际运行的目标与配置、区分「已验证」与「未验证」，详见 [`.agents/skills/dpm-pre-delivery-check`](.agents/skills/dpm-pre-delivery-check/SKILL.md)。
