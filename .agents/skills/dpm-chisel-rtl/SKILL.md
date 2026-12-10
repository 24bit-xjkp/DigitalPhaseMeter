---
name: dpm-chisel-rtl
description: 'Use when: 在本仓库（DigitalPhaseMeter）新增、修改或重构 Chisel RTL（src/*.scala），或需要生成、更新供 Verilator 测试与综合使用的 SystemVerilog。覆盖模块与 Emit 主类写法、生成入口的正确调用形式（Verilator 测试目标构建时会自动调用）、产物目录（每个模块一份，仿真与综合共用）、filelist.f 的消费方式、时钟域与复位分配约定，以及 Chisel 信号名到 SV 端口名的映射。'
argument-hint: '要新增或修改的 RTL 模块（如 Controller、PhaseMeter）'
---

# DigitalPhaseMeter 的 Chisel RTL 与代码生成

## 适用场景

- 新增或修改 `src/` 下的模块、参数与端口（Mill 扁平布局：`.scala` 直接放在 `src/`，没有 `main/scala` 与包目录层级）。
- 重新生成 SystemVerilog，供 `test/` 下的 Verilator 测试或后续 Vivado 综合使用。
- 排查"测试看不到新端口""生成的 SV 是旧版本""输出文件位置不对"这类问题。

## 模块与生成主类

每个模块一个 `.scala` 文件，文件内包含模块定义与它的生成主类：

```scala
class Foo(using val cfg: Config) extends Module:
    // ...

object EmitFoo extends Main:
    protected def emit = emitSystemVerilog(Foo())

// 仅当该模块在 ASIC 平台有不同实现时才需要；生成到 build/chisel/FooA/
object EmitFooA extends Main(using Config.asic):
    protected def emit = emitSystemVerilog(Foo())
```

- `Main`（定义在 `Utils.scala`）提供显式 `main` 与 `emitSystemVerilog`：Scala 3 的 `App` 已废弃，JVM 入口 `main` 把命令行参数存进 `args` 后调用 `emit`，由 `emit` 调用 `emitSystemVerilog` 创建输出目录、调用 `ChiselStage.emitSystemVerilogFile`；`args` 原样转交给 `ChiselStage`（不再有 `--type` 之类被 `Main` 摘掉的选项，见下文）。
- **`Config` 是位宽、平台实现与复位风格的唯一来源**：`Utils.scala` 的 `case class Config(platform, asicDspCounterPipeline, gateCntWidth, edgeCntWidth, phaseCntWidth, clockFrequency, uartOverSample)` 由 `Main` 提供默认 `given`（独立生成时用 `Config.default`/`Config.fpga`），各模块通过 `(using cfg: Config)` 取得，不再把位宽等作为构造参数层层传递；`clockFrequency`/`uartOverSample` 是分频器与 UART 的时钟/过采样参数。`Config.platform` 选择实现：`Platform.FPGA`（默认）用 DSP48E1 单级累加器计数器、`ResetSynchronizer` 返回同步复位 `Bool`；`Platform.ASIC`（`Config.asic`）用 `asicDspCounterPipeline` 级分段流水线计数器、复位为 `AsyncReset`。平台差异由不同的生成主类（`EmitFoo` / `EmitFooA`）显式选择并落到不同目录；**模块名不带平台后缀**，同一目录里也没有平台分支文件。
- 输出目录为 `build/chisel/<Name>/`（每个平台的每个模块只有一份产物），`<Name>` 由主类名剥离 `Emit` 前缀得到（`EmitFoo` → `Foo`，`EmitFooA` → `FooA`）。需要与类名不同的目录名时显式传第二个参数。
- 传给 firtool 的固定选项是 `-disable-all-randomization`、
  `--lowering-options=emittedLineLength=120`、
  `--verification-flavor=sva`、`--warn-on-implicit-truncation` 与 `--warn-on-unprocessed-annotations`；
  `--split-verilog` 与 `--target-dir` 由 `emitSystemVerilog` 自动追加。**不要**加
  `-default-layer-specialization=enable`：它会把 `AssertProperty` 的断言直接内联到主 SV，丢失
  layer 提取，Vivado 综合会对每条并发断言报 `[Synth 8-2898]`（见下文「硬件断言与形式化」）。
  `emittedLineLength` 只改输出格式（单行代码上限放宽到 120 字符）。**保留 Chisel 默认的
  packed array**（不再加 `disallowPackedArrays`）：FSM 的状态转移表因此生成
  `state <= _GEN[state]`，slang 前端会把它降低成 `$bmux`；`$bmux` 不在 Yosys
  `fsm_detect`/`fsm_extract` 支持的 mux 树里，所以 ASIC 的三个综合脚本
  （`asic/synth/synth.ys` / `synth_macro.ys` / `synth_padframe.ys`）都在调用 `synth`
  之前显式 `proc` + `bmuxmap -pmux` 把它展开成 `$pmux`，标准 `synth` 的 coarse
  阶段才能按 `fsm_encoding` 提取并重编码状态机。**不要**改回
  `disallowPackedArrays`，也不要把 `bmuxmap` 换成默认的 `$mux` 树（功能等价，但
  实测顶层综合面积约 +1.9%）。packed array 是全局选项，改生成选项或 RTL 里的
  `Vec` 用法后要同时验证 FPGA（Vivado/Verilator/xsim 原生支持）与 ASIC 两条流程。
  位置注释保持
  firtool 默认的 `// <源文件> <行列>` 形式（没有开 `locationInfoStyle=wrapInAtSquareBracket`），
  路径按编译期系统属性 `chisel.project.root` 相对化。该项由 `build.mill` 设置：工程根同时写进该
  系统属性和编译选项（`-Xmacro-settings:...`），因此工程根变化、或沿用引入该设置之前编译出的旧
  class 产物时，Zinc 会全量重编译并恢复相对路径；生成物里不应出现检出路径。生成后可
  `grep -rF "$(pwd)" build/chisel` 复核（应无命中）。位置注释只影响生成物的可读性与可复现性，不
  影响逻辑。要改善生成物的可读性，优先从命名与层次入手。
- 参数合法性用 `require` 校验（elaboration 期，如 `require(n >= 2)`、`require(dataWidth % 8 == 0)`）；
  不要用 `assert`（那是硬件断言：常量条件会被优化掉，检查时机也不同）。现有模块统一用 `require`，
  例如 `DspCounter` 的位宽上限、`ResetSynchronizer` 的级数下限。
- `build/chisel/` 是构建产物，**不入库**（`.gitignore` 已覆盖 `build`）。改 RTL 只能改 `.scala` 后重新生成，不要手工编辑生成的 `.sv`。
- 跨模块共享的 FSM 枚举声明在模块外的顶层 `object`（如 `PhaseMeterStateEnum` 定义在 `PhaseMeter.scala`，被 `PhaseMeter` 与 `Controller` 共用）。改动枚举值/顺序会同时影响两个状态机，新增状态时确认两边的 `switch` 都覆盖到。
- 两个 state 寄存器都用 `addAttribute(state, "fsm_encoding = \"auto\"")` 显式要求综合器按自动策略重编码 FSM，**不要**再按平台加条件：Yosys 的 `fsm` 与 Vivado 的 FSM 提取都识别该属性（Vivado 对 `auto` 可自行选择 sequential/one-hot；曾用临时 `one_hot` 综合验证过属性确实生效）。属性是通用综合提示，不是 Yosys 专有语法。

## 生成入口

通过构建系统的代码生成入口执行生成主类（本项目当前是 Mill，命令在仓库根执行，用 `./mill` 启动脚本）：

```bash
./mill emit                                  # 生成全部 Emit<Name>（按内容缓存，未变化的跳过）
./mill emit Controller DigitalPhaseMeterTop  # 只生成指定模块
./mill emit --force Controller               # 强制重新生成
./mill emit --check                          # 只查询全部 Emit<Name> 是否需要重新生成（不生成、不写缓存）
./mill emit --check Controller               # 只查询指定模块（--check 与 --force 互斥）
./mill runMain DigitalPhaseMeter.EmitController   # 无条件运行单个主类
```

Mill 专属的注意点：

- **依赖版本**：`scalaVersion = "3.10.1"`、`chiselVersion = "latest.integration"`——总是解析到 snapshots 仓库里
  最新的 Chisel 快照，不钉死某个 `+<构建号>-<提交哈希>` 版本。Chisel 的正式发布只提供 Scala 2.13 构件
  （`chisel_2.13`），Scala 3 构件（`chisel_3` 与 `chisel-plugin_3.10.1`）只随快照发布，因此 `build.mill` 额外注册
  Sonatype Central Portal 的 snapshots 仓库（`https://central.sonatype.com/repository/maven-snapshots`）。
  Coursier 对快照元数据有 24h 缓存 TTL，需要立即刷新时用 `COURSIER_TTL=0s ./mill ...`；升级后编译产物与
  emit 缓存按键里的依赖标识（jar 路径 + 大小）自动失效。注意 `latest.integration` 会跟随 Chisel 的版本线，
  `scalaVersion` 必须与该快照发布编译器插件的 Scala 版本对应（当前 3.10.1）。
- **一条命令可传多个模块名**：`emit` 的位置参数就是模块名（可写 `Controller`、`EmitController` 或主类全名），
  需要生成多个模块时写在同一条命令里即可，不要拆成多条重复命令。
- **`--force` / `--check` 必须写在模块名之前**：模块名之后的选项不会被当作选项解析，必须写成
  `./mill emit --force Controller` / `./mill emit --check Controller`。
- **`--check` 只查询、不生成，且与 `--force` 互斥**：`./mill emit --check [模块名...]` 用与 `emit`
  相同的缓存判定（见下文「按内容缓存」）逐模块报告是否需要重新生成及原因（产物缺失 / 无缓存记录 /
  入口点或其传递依赖的字节码变化），不执行生成、不写 `build/chisel/.emit-cache/` 缓存、不改
  `build/chisel/` 下的产物；模块名写法与 `emit` 一致，省略时检查全部 `Emit<Name>` 入口点。
  全部最新时退出码为 0；有模块需要重新生成时逐条输出原因并打印汇总，以非零退出码失败
  （检查语义，类似 `./mill fix --check`）。`--check` 与 `--force` 同时使用会报错。
- **`runMain` 的主类名是位置参数**：`./mill runMain DigitalPhaseMeter.EmitController`，其余参数原样传给主类。
  JVM 参数由构建定义（`build.mill` 的 `forkArgs` / `forkEnv`）配置，不在命令行用 `--` 分隔。
- **生成入口会先编译**：`emit` / `runMain` / `emit --check` 都依赖编译产物（`--check` 的缓存键
  基于字节码闭包，同样先编译）；`-Werror` 下编译失败时 `emit` 不会生成，`--check` 也无法给出检查结果。
- **Verilator 测试目标会自动调用生成入口**：`xmake` 构建 `<Name>Verilator` 目标时先执行
  `./mill emit <Name>`（`script/rule.lua` 的 `mill.verilator.shared` 规则；需要时带 `--force`），
  因此跑 `xmake test` / `xmake run` 前不需要手工生成。手工跑生成入口用于：单独生成某个模块、
  为 xsim / Vivado 准备产物，或强制重生成。

### 按内容缓存（`emit`）

`emit` 只在入口点或其传递依赖变化时执行生成：

- **依赖判定取字节码闭包**：从入口主类的 `.class` 出发解析常量池里的类引用，沿项目 class 目录展开，对可达的
  `.class` 文件求 SHA-256，再叠加依赖 classpath 标识。判定看编译产物而不是源码文本：不改变字节码的编辑（例如在文件末尾追加注释）不会触发重跑。
- **缓存按主类隔离**：改 `PhaseMeter` 只会让 `EmitPhaseMeter` / `EmitPhaseMeterA` / `EmitController` /
  `EmitDigitalPhaseMeterTop` / `EmitDigitalPhaseMeterTopA` 重跑，与 `EmitSignalInputMux` 等入口点无关。
- **持久且不在 clean 范围**：缓存落在 `build/chisel/.emit-cache/`，跨会话有效；`./mill clean` 删的是 Mill 的
  构建缓存/产物 `out/`，不会清掉 `build/chisel/`。
- **带产物检查**：`Emit<Name>` 入口点还会检查约定产物 `build/chisel/<Name>/filelist.f`，缺失时重新生成
  （避免删掉产物后误跳过）。
- **`--check` 复用同一判定且无副作用**：`./mill emit --check [模块名...]` 不生成，只按同一缓存键
  （入口点字节码闭包 + 依赖 classpath 标识等）与 `filelist.f` 产物检查判断每个模块是否需要重新生成，
  并逐模块输出状态与原因；它不写 `build/chisel/.emit-cache/` 缓存、不改 `build/chisel/` 下的产物。
  全部最新时退出码为 0，有模块需要重新生成时以非零退出码失败（见上一节）。
- 需要无条件重跑时，用 `./mill runMain DigitalPhaseMeter.Emit<Name>`（单个主类）或
  `./mill emit --force <模块名>`。
- 实现见仓库根 `build.mill` 的 `emit` 任务；改动摘要或缓存键的构造方式时递增 `EmitCacheFormat`，
  避免旧缓存条目误命中。

排查「产物是不是最新 / 这次改 RTL 会不会触发重生成」或需要 CI 门禁时，先跑 `./mill emit --check`
（或带模块名只查本次改动涉及的入口点）：全部最新时退出码 0，需要重新生成时非零退出并给出原因；
只想确认、不想改动 `build/chisel/` 时用它，确实需要刷新产物再跑 `./mill emit`。

## 产物目录：每个平台各生成一份

`emitSystemVerilog` 对每个平台的每个模块只生成**一份**产物，同一平台内仿真与综合消费同一份 RTL：
复位同步由纯 RTL 的 `ResetSynchronizer`（`ResetSynchronizer.scala`）实现，产物里没有 XPM 原语，
Verilator 与 xsim / Vivado 都能直接编译。FPGA 与 ASIC 是两份独立产物，由生成主类显式选择
（`Emit<Name>` / `Emit<Name>A`），不是同一份产物里的 `ifdef` 分支。

| 消费方 | 读的目录 | 入口 |
| --- | --- | --- |
| Verilator 单元测试（FPGA） | `build/chisel/<Name>/` | `script/rule.lua` 的 `mill.verilator.shared` 规则（构建前先跑 `./mill emit <Name>`，再逐行读 `filelist.f`） |
| Verilator 单元测试（ASIC 变体） | `build/chisel/<Name>A/` | 同上；目标名带 `A`（`DspCounterA` / `PhaseMeterA`） |
| xsim 联调（真实 MMCM） | `build/chisel/DigitalPhaseMeterTop/`、`build/chisel/MmcmDrpController/` | `sim/run_handoff_tb.sh` |
| IP 打包 / 综合实现 | `build/chisel/<Name>/` | `vivado/package_ip.tcl`、`vivado/package_src_ip.tcl` |
| ASIC 实现 | `build/chisel/DigitalPhaseMeterTopA/` | `uv run dpm-asic-flow synth`（先生成，再改写其 `filelist.f`） |

**新增厂商原语前要先确认 Verilator 与 xsim 两侧都拿得到它的模型**，否则「一份产物」的前提就不成立
（历史上曾按 `--type=sim|syn` 生成两套产物，共用目录时先综合再跑 Verilator 会读到综合产物并报
`Cannot find file containing module: 'xpm_cdc_sync_rst'`；现在复位同步改成纯 RTL 后已删除双产物机制）。

## 平台选择：显式 emit target

`Utils.scala` 用 `enum Platform { case FPGA, ASIC }` 表示平台，`Config(platform = Platform.FPGA)`
是默认配置（`Config.fpga`/`Config.default`），`Config.asic = Config(platform = Platform.ASIC)`。
区别集中在：DSP 计数器实现（FPGA 单级 DSP48E1 累加器 / ASIC 按 `asicDspCounterPipeline` 分段流水线）、
`PhaseMeter` 的停止响应按流水线深度延后 `asicDspCounterPipeline - 1` 拍，以及 `ResetSynchronizer`
返回的复位类型（FPGA 同步 `Bool` / ASIC `AsyncReset`）。**没有平台选择宏、
没有包装层，也没有 `--top`。**

平台通过生成主类显式选择：

```scala
object EmitDspCounter extends Main:
    protected def emit = emitSystemVerilog(new DspCounter(32))

object EmitDspCounterA extends Main(using Config.asic):
    protected def emit = emitSystemVerilog(new DspCounter(32))
```

- `Emit...`：默认 `Config.fpga`，产物目录 `build/chisel/<Name>/`，给 Verilator（FPGA 目标）、
  xsim 与 Vivado 使用。
- `Emit...A`：`Config.asic`，产物目录 `build/chisel/<Name>A/`，当前用于
  `DigitalPhaseMeterTop`、`DspCounter`、`PhaseMeter`（测试目标 `DspCounterA` / `PhaseMeterA`）。
- 两个变体生成**同名模块**（`DigitalPhaseMeterTop`、`DspCounter`、`PhaseMeter`），因此不能编进同一个
  仿真库；Verilator 目标各自独立编译，xsim 与 Vivado 只消费 FPGA 目录，ASIC 流程只消费
  `DigitalPhaseMeterTopA`。
- 消费方不需要定义任何宏：目录里只有一份实现、一个顶层模块，Verilator 可自动识别顶层，xsim 与
  Vivado 直接按 `filelist.f` 编译。
- 新增平台相关逻辑时，在模块里按 `cfg.platform` 分支，并补 `Emit<Name>A` 与对应测试（见
  `dpm-verilator-testing`）；不要引入平台宏或按文件名后缀筛选产物。

## 生成结果的消费方式

`build/chisel/<Name>/` 下是 `--split-verilog` 拆出的多个 `.sv` 加一份 `filelist.f`。Verilator 测试目标由 `mill.verilator.shared` 规则逐行读取 `filelist.f`（见 `script/rule.lua`），因此：

- 不要手工维护源文件列表，也不要依赖目录 glob（源文件顺序由 firtool 决定）。
- 新模块没有出现在 `filelist.f` 中，说明生成没有跑到，或产物目录不对（见上一节的生成入口）。
- 文件顺序即 firtool 的拓扑顺序，`filelist.f` 就是权威列表。
- **生成入口不清空产物目录**：`emit` 只覆盖本次生成的文件，旧文件会留在 `build/chisel/<Name>/`。模块
  集合变小（例如顶层从 AXI4-Lite 从口换成 UART 从口）后，`appendVerificationBinds` 仍会把残留的
  `verification/**/layers-*.sv` 追加进 `filelist.f`，其中引用的 checker 可能指向已不存在的模块，
  Verilator 报 `NOTFOUNDMODULE`。遇到这种情况删除 `build/chisel/<Name>/` 后重新生成（`build/` 是
  构建产物，不入库）。
- **生成目录名、filelist 中的文件名与模块名不一定相同**：模块可用 `override def desiredName` 改名，
  例如 `EdgeDetector` 生成 `EdgeDetectorRising`/`EdgeDetectorBoth`——`filelist.f` 里列的是后者，而目录仍叫
  `build/chisel/EdgeDetector/`。消费方一律按 `filelist.f` 取文件与模块，不要按目录名
  推导；新增消费方时同样只认 `filelist.f`。**参数不同会改变端口宽度的共享子模块必须把参数编进
  `desiredName`**：`Axi4LiteSlave` 按 `Axi4LiteSlaveA<addrUsedWidth>D<dataUsedWidth>` 命名
  （如顶层 `Axi4LiteSlaveA6D32`、DRP 控制器 `Axi4LiteSlaveA12D16`；前缀里的 `A` 是 addr，不是 ASIC，
  文件名里没有下划线）。否则两个 IP 的生成文件被编进同一个仿真库时（`sim/run_handoff_tb.sh` 会把两个
  `filelist.f` 一起交给 xvlog）同名模块互相覆盖，xelab 报
  `[VRFC 10-3091] actual bit length ... differs from formal ...`、仿真行为全错。
- **模块层次与命名**：`MmcmDrpController` 直接 `extends TopModule`（`Utils.scala` 里的公共顶层：
  显式 `clock`/`resetn`，内部 `ResetSynchronizer(clock, resetn)` 同时作为 `ImplicitClock`/
  `ImplicitReset`），端口是 `clock`/`resetn`/`s_axi_lite_*`/`drp_*`/`mmcm_reset`，内部名没有
  `impl_` 前缀（如 `state`、`clkFbOut`、`loadPending`；子模块连线 `_axiLiteSlave_io_*`，复位同步器
  实例 `reset_synchronizer`）。`DigitalPhaseMeterTop` 同样直接 `extends TopModule`，没有包装层：
  生成 SV 的模块名就是 `DigitalPhaseMeterTop`，内部主复位实例
  `reset_synchronizer`，子模块实例 `controller`/`controlRegs`/`axiLiteSlave`。`PhaseMeter` 内部的
  dspClock 域复位实例是 `syncReset_synchronizer`（子模块名 `ResetSynchronizerP`）；`Controller`
  不再自己生成 dsp 域复位。写断言或看波形时按这些名字找。Chisel 快照的 `Counter`
  内部寄存器在生成 SV 里叫 `c_value` / `c_value_1`（Scala 2.13 版按 `val` 名生成 `gateCnt` / `idx` /
  `holdCntTrigger_c_value`）；端口与逻辑不变，看波形时按 `c_value` 找。
- 目录里可能残留上一次生成、这次已被删除（或改名）的模块 `.sv`：消费方都按 `filelist.f` 取文件，
  残留文件不参与编译，但排查"读到了旧模块"时先清掉整个 `build/chisel/` 再重新生成最省事。

## 端口命名：从 Chisel 到测试

生成器保留 Chisel 侧的名字，测试代码按下面的规则拼端口名：

| Chisel | 生成的 SV 端口 |
| --- | --- |
| `val clock = IO(Input(Clock()))` | `clock` |
| `val reset = IO(Input(Bool()))` | `reset` |
| `val dspClock = IO(Input(Clock()))` | `dspClock` |
| `val dstReset = IO(Input(Bool()))`（模块显式声明的复位端口，不在 `io` 里） | `dstReset` |
| `io.sig.extSig_sig1`（`Bundle` 嵌套） | `io_sig_sig1` |
| `io.in` 为 `Flipped(ValidIO(...))` | `io_in_valid`、`io_in_bits_targetGate` |
| `io.out` 为 `ValidIO(...)` | `io_out_valid`、`io_out_bits_gateCnt` |

即 `<bundle 路径用下划线连接>_<字段名>`，字段名保持 camelCase。`prefix("fsm")` 之类的 `prefix` 只影响内部信号名的前缀，不改变端口名。多 bit 端口在测试里必须用 `vector_slice<IData>`（`bit_slice<CData>` 只用于单 bit），详见 `dpm-verilator-testing`。

顶层 IP 的端口名还要满足 Vivado 的 AXI 接口推断约定：`val s_axi_lite = IO(new Axi4LiteSlavePorts(...))` 会生成
`s_axi_lite_awaddr` / `s_axi_lite_rvalid` 这类名字，`ipx::infer_bus_interfaces` 据此自动建立 `s_axi_lite`
从口（详见 `dpm-vivado-ip`）。当前顶层只有这一个 AXI 从口：控制/状态与测量结果都在它的寄存器里
（`ControlRegs`），没有片内存储。`DigitalPhaseMeterTop` 直接 `extends TopModule`，自己声明
`clock`/`resetn`/`dspClock`/被测信号/`s_axi_lite`/`interrupt` 端口，没有 `DigitalPhaseMeterTopIO`
包装层或 `FlatIO` 展开。`MmcmDrpController` 同样继承 `Utils.scala` 的 `TopModule`（`RawModule` +
`ImplicitClock`/`ImplicitReset`，提供 `clock` / `resetn` 与内部复位同步器）；子模块依赖父模块给的
隐式时钟复位，不要各自再派生一套。

## 顶层与 AXI 接口的实测陷阱

- **Chisel 是「后写优先」**：同一个寄存器在多个 `when` 分支里赋值时，写在后面的生效。
  在 valid/ready 数据寄存器上，若把「撤销 valid」写在「置位 valid」之后，
  同拍返回的新数据会被吃掉，表现为 `rvalid` 隔拍有效、最后一拍丢失、AXI 突发无法结束。
  正确顺序是先撤销、后置位（见 `Axi4LiteSlave` 的读通道）。
- **AXI 从口在复位期间必须拉低所有 ready**：模块内可以直接读隐式复位
  （`io.axi.arready := (...) && !reset.asBool`）。否则会出现「已握手却等不到响应」——
  主机发请求、从口收下地址，但 `rvalid` 被复位压住，主机永久挂起。
- **AXI4-Lite 端口固定 32 位，命令总线按下游实际使用位宽截断**：`Axi4LiteSlave` 的
  `addrWidth` / `dataWidth` 不可配置（固定 32 位地址 / 32 位数据），只保留 `addrUsedWidth` /
  `dataUsedWidth`（默认 32，即全宽）描述下游真正消费的位宽。写命令与读命令总线本身就按这些低位声明
  （`AxiLiteWritePayload` / `AxiLiteReadPayload` 的地址、数据、字节选通都是截断宽度），AXI 高位在从口处
  直接丢弃、不再零扩展回 32 位；读数据 `rdData` 仍保持 32 位（AXI `rdata` 全宽）。不这样做，综合器会把
  未读的寄存器高位 trim 掉并报 `[Synth 8-3936]`。新增/修改 AXI 从口时按下游实际译码位宽传参：本仓库
  `dpm_top` 只译码 `addr[5:2]`（`addrUsedWidth=6` / `dataUsedWidth=32`），`dpm_src_drp` 用
  `addr[11:0]`、写数据只用低 16 位（`addrUsedWidth=12` / `dataUsedWidth=16`）；下游模块的 payload
  宽度必须与从口参数一致（顶层 `ControlRegs` 按 6 位地址实例化，`MmcmDrpController` 的地址窗口译码只看
  `addr[11:0]`）。行为等价性：`MmcmDrpController` 的 Verilator 用例覆盖「真实基地址 + 页内偏移」；
  `dpm_top` 由顶层 Verilator 用例 `test/DigitalPhaseMeterTop.cpp` 按真实基地址 `0x43C0_0000 + 偏移` 驱动覆盖。
- **Chisel 7 有现成的位宽/方向表意写法，不必手写 helper**：内部命令总线用 `EnqIO`（等价
  `DecoupledIO`，从口产出命令）与 `DeqIO`（等价 `Flipped(DecoupledIO)`，寄存器堆消费命令）；
  位宽剪裁用 `take(n)`（取低 n 位）、零扩展用 `pad(w)`（`w` 不大于原位宽时返回原值，否则高位补 0）。
  它们生成的 SV 与手写切片/拼接完全一致（`Axi4LiteSlave` 与 `ControlRegs` 已按此写法重构）。
- **Bundle 构造参数不要叫 `width`**：与 Chisel `Aggregate.width` 冲突（要求 `override`），
  用 `dataWidth` 之类的名字。子类复用父 Bundle 的参数时要写 `override val`。
- **显式复位端口也是普通端口，测试不驱动就等于该域不复位**：模块自己声明的复位端口（不在 `io` 里，
  例如 `RawModule` 里显式写的 `resetn`）会生成同名端口。Verilator 里未驱动的输入保持 0，于是该时钟域的
  寄存器**永远不进入复位**、只拿到 `--x-assign unique` 的随机初值——测试可能时好时坏。给模块加复位
  端口时，`test/<Name>.cpp` 的 `port_t` 与每个用例的复位序列都要同步补上（见 `dpm-verilator-testing`）。
- **`ResetSynchronizer` 的极性由 `activeHigh` 参数显式给出**（不再只有低有效一种）：顶层
  `TopModule` 接 PS 的低有效 `resetn`，用 `ResetSynchronizer(clock, resetn, false)`；`PhaseMeter`
  内部把父域送来的**高有效**隐式 `reset` 再同步到 `clock`（dspClock），用
  `ResetSynchronizer(clock, reset, true)`，不能写成 `false`。极性接反时 RTL 能生成、能综合、时序也
  正常，但该域的寄存器会在**系统复位撤销后**被永久按在复位里。实测表现：Verilator 的
  `Controller` / `PhaseMeter` 用例超时（测量永远不返回），波形里内部同步器输出在主复位拉低后一直为 1。
  这类错误只能靠行为测试抓到。`cfg.platform` 只决定 `ResetSynchronizer` 返回 `Bool`（FPGA）还是
  `AsyncReset`（ASIC），极性规则不变；模块名由 `desiredName` 生成为
  `ResetSynchronizerP`（高有效）/ `ResetSynchronizerN`（低有效），同一份仿真库可以同时容纳两者。
- **`ExtModule` 的端口不走 `io`**（本仓库暂无厂商 `ExtModule` 实例，将来引入原语时会用到）：
  把端口直接声明成类的成员，例化后写 `ram.douta` 而不是 `ram.io.douta`。
  未连接的厂商原语输入端口没有 Verilog 默认值，必须显式驱动。
- **firtool 会删掉子模块里未被使用的端口**（例如 `Axi4LiteSlave.io.rd.valid` 因为寄存器堆
  只用地址而被优化掉），但**顶层模块的端口都会保留**，因此顶层可以放心暴露 IP-XACT 需要的
  全部端口（`awprot`、`awregion`、`awqos` 等即使当前不使用也在）。
- **「软件清标志」与「硬件置标志」同拍竞争时，用后写优先决定谁赢**：`ControlRegs` 里软件写
  `IRQ_STATUS` 清 `resultValid` 的块在前、`Controller.out.valid` 锁存新结果并置 `resultValid`/`irqPending`
  的块在后，因此同一拍按「新结果优先」处理，刚到达的结果与中断不会被软件的清除动作吃掉。顺序反过来会丢结果。
  `CTRL.clear` 反过来是**clear 优先**：它用 `WireDefault` 脉冲当拍生效（不挂起，无需 pending 状态），
  块写在结果锁存块之后，同拍到达的结果被丢弃、`busy` 仍按测量完成撤销；clear 只清结果区与标志，不动
  `busy` / `GATE_TARGET` / `SIG_CTRL`。
- **强制停止（`CTRL.b3`）必须单独撤销 `ControlRegs.busy`**：`busy` 只由 `response.fire` 撤销，而
  forceStop 中止测量时**不产生结果**；只在 `Controller`/`PhaseMeter` 里复位 FSM 而不清 `busy`，会让
  `STATUS.busy` 永久为 1、之后的 `START` 全被忽略（软件只能复位）。正确做法是 `ControlRegs` 用
  `RegNext(false.B, false.B)` 做一拍脉冲，并在该拍清 `busy`；`Controller` 同时用 `!io.forceStop` 门控
  `startRequestReceived`（强制停止优先于同拍启动，否则 request 已送出而两边 FSM 失配）与
  `finishMeasure`（中止的测量不锁存结果），`PhaseMeter` 门控启动/停止应答。复位后还要保证脉冲寄存器
  有确定初值，不能依赖 `--x-assign unique` 下的随机值。顶层用例要覆盖「源无边沿 → busy 卡死 →
  写 forceStop → busy 清零 → 重新启动测量成功」。
- **`PhaseMeter` 的 `phaseCntEnable` 必须随 `forceStop`/idle 同拍清零**：只在 `pulseSig2Valid` 清会让
  「sig1 沿之后、sig2 沿之前」被强制停止的使能残留；下一次测量若在下一个 sig2 沿之前启动，
  `clearCnt` 释放后相位计数器会从退出 idle 起就开窗，`phaseCnt` 多计「退出 idle → 第一个 sig1 沿」
  的间隙（最多接近一个参考周期）。现有 Controller/PhaseMeter 用例在 forceStop 后都等了超过一个
  sig2 周期才重启，碰不到这条。`PhaseMeter` 里的 `assert(!(isIdle && phaseCntEnable))` 守住它。
- **数据量只有几个字时不要引入片内存储**：一次测量的结果只有 4 个字，直接把结果锁存进可由 PS 读回的
  只读寄存器（GPIO 式数据通道）远比「BRAM + 独立 AXI4 突发口」简单——后者要 AXI4 全速从口、双口 RAM、
  突发/选通/`SLVERR` 处理与地址译码，前者只要几个寄存器加一次 `out.valid` 锁存。选通道先看数据量，
  不要为了「通用」上存储；只保留最新一条时配 `LOST_COUNT`（结果未被读走即被覆盖的次数）+ 自增
  `seq`，软件就能发现漏读。
- `Fill(n, value)` 是两个参数；`MuxCase(default, Seq(cond -> value))` 里的条件必须是 `Bool`
  （写 `(mode === 1.U) -> addr` 而不是 `mode -> addr`）。
- **高速域（当前 450MHz）只放「边沿检测 + 计数器/比较器 + 二级 FSM」**：频率/相位全部交给 MMCM，
  高速域不要放配置运算或分频逻辑。450MHz 下测量域自身最差 setup 路径余量在 **+0.3~0.6ns 量级**
  （2026-11-23 实测 +0.341ns 是 forceStop 未打拍时的路径；现在 forceStop 已加 `RegNext`，该路径应更短，
  FPGA 侧需重新签核）；**整体 WNS 受 clk_wiz Safe Clock Startup 内部路径限制（+0.271ns）**，
  不要拿整体 WNS 判断测量逻辑还剩多少优化空间。
- **450MHz 的 32 位计数器用 DSP48E1，不要用 fabric 进位链**：fabric 32 位计数器（8 个 CARRY4 串联）
  与「16 位低段 + 16 位高段」的分段计数器在该器件上都收敛不到正余量，固定开销在
  「FF → LUT → CARRY4 的 S 输入」与计数器 Q 的远端布线。DSP48E1 在 -1 速度等级的 FMAX 是
  464.25MHz（DS187 Table 66），450MHz 用掉约 97%，但 Vivado 会检查 DSP 内部路径与
  CARRYIN/CEP/RSTP 控制脚；本设计实现后计数器/控制路径余量在 +0.5ns 量级（具体值以
  `impl_stability.tcl` 的 `stability_a<N>_timing.rpt` 为准，随实现轮次略有变化）。
- **计数器的控制写法决定 DSP 映射**：`cnt := Mux(io.clear, 0.U, cnt + io.enable)` 会让综合器把使能
  推断成 DSP 的 CARRYIN（前面多一级 LUT）；写成
  `when(io.clear) { cnt := 0.U }.elsewhen(io.enable) { cnt := cnt + 1.U }` 才会映射成 DSP 的
  RSTP（同步复位）+ CEP（时钟使能），使能/清零由**寄存器直接**驱动控制脚。用
  `addAttribute(cnt, """use_dsp = "yes"""")` 显式要求 DSP，避免综合器换成 fabric 实现。
- **ASIC 分段计数器的 clear 走每段寄存器的异步复位端，并按段错开**：`DspCounter` 在
  `Platform.ASIC` 下把 clear 延迟链做成**低有效**：`lowClear = !io.clear`，链上存
  `lowClear`，block i 的 `RegInit` 用 `withReset((!clear).asAsyncReset)` 包一层
  （block0 仍直接用 `io.clear`；FPGA 用 `io.clear` 的同步复位，DSP48E1 只有 RSTP）。
  这样综合后链寄存器的 Q 直接接 `dfrtp` 的 `RESET_B`，每级不再需要一个反相器；
  sky130 HD 没有同步复位触发器，同步清零会被 `DFFLEGALIZE` 拆成「D 端清零 mux +
  `dfxtp`」，把 `clear` 的扇出压进每条计数器 D 路径。早期 450MHz 整片实验里
  `clearCnt → edgeCnt[18]` 是 D 路径最差；改成异步复位后 D 路径只剩段内加法器，
  `clear` 变成复位脚上的 recovery/removal 检查。675MHz 硬宏里如果同一个 `clear`
  同时驱动全部 16 段的 RESET_B，recovery 仍会与 FSM 路径并列成为最差
  （`clearCnt → cnt_23/RESET_B`，+0.068ns），所以 RTL 再把 clear 按段错开：block i
  的复位端接 `clear` 延迟 i 拍的版本（`ShiftRegisters`，depth-1 级）。
  **代价**：完整 32 位输出要等 `depth - 1` 拍才全部归零，测试/调用方不能按「clear 当拍归零」
  断言。进位寄存器用无复位的 `RegNext`，不清零；clear 在 idle 保持期间它们随段寄存器归零自然清零。
- **ASIC 分段计数器的 `io.value` 直接取段寄存器，没有输出对齐延迟链**：段间进位是寄存的，
  计数刚跨过段边界（每段 `ceil(cntWidth / depth)` 位）时高段晚一拍才收到进位，所以输出最多要
  `depth - 1` 拍才稳定到最终计数值。调用方必须在撤销使能后等 `depth - 1` 拍再读；连续计数、
  没有跨段进位时输出逐拍就是当前计数值。`PhaseMeter` 的停止响应延后 `depth - 1` 拍，且实际
  读数发生在慢时钟域的响应握手里（比进位传播晚得多），因此不需要延迟链。不要在 `io.value` 上
  再挂对齐用 `ShiftRegister`（旧实现），也不要在计数过程中直接断言完整输出等于已计拍数——
  跨段进位拍附近它会短暂偏低（只有最低段逐拍准确）。另外，分段 clear 让完整输出在 clear
  置起后也要 `depth - 1` 拍才归零，测试必须等满这段再断言 0（见 `dpm-verilator-testing`）。
  段宽决定段内加法器深度：16 段（2 位段）在 675MHz 宏里已收敛；再加级数会让进位寄存器
  （FF）变多，收益递减，且 `bitsPerBlock` 至少 2 位是 RTL 里的约束。
- **边沿检测器的组合触发要打一拍再进 FSM/使能译码**：3 级同步链最后一级 → 组合触发脉冲 → FSM 两级
  LUT 是一条 0.188~0.212ns 余量的路径。给**五条**边沿检测输出（sig1 / sig2 / request / responseReady /
  forceStop）统一加一级 `RegNext` 后：检测器输出只驱动本地触发器，FSM 输入来自寄存器。`forceStop`
  曾漏掉这一拍，在早期 450MHz 整片实验里成为 WNS -0.124ns 的路径（加寄存器后该路径消失）。因为五路整体晚 1 个高速周期，`pulseSig1Valid` / `pulseSig2Valid` / `phaseCntEnable`
  之间的相对时序与相位计数窗口长度不变，握手只是多 1 拍；计数器停止后冻结、慢域握手完成后才锁存，
  读数不变（顶层用例与加流水前逐条 diff 为空、Verilator Controller 用例全过）。
- **派生运算放到低速域，高速域只留「取寄存器 → 比较/计数」**：只要一个值在配置期算得出来，
  就不要留到高速域的每拍路径上（「取配置 → 减法 → 比较器 → 计数器」这种链在高速域必违约）。
  需要更低频率时把职责交回 MMCM 或换外部手段，不要在测量域里做数字分频。
- **寄存器堆往下游的输出必须真的被消费，否则整条通路会被 firtool 删掉**：本仓库曾在 `ControlRegs` 里
  用 `WireDefault(false.B)` 声明了一个「本拍写了配置」的标志，却在三个 `is(...)` 分支里只给它赋值、
  忘了用它置「配置待送出」标志。结果下游 `io.config.valid` 恒 0 → firtool 把**整条下游通路与端口
  全部优化掉**，顶层实例化里连端口都不剩。表现很有迷惑性：寄存器读写回读完全正常（`SIG_CTRL` 读回 3），
  但下游一直用默认配置（选择位恒 0）；而只测下游模块、绕过寄存器堆的 Verilator 单测**全绿**。
  防御手段有两个：生成后 `grep` 一下顶层 SV 里目标模块还有没有那组端口；以及**寄存器堆到下游的
  通路必须由顶层 Verilator 用例覆盖**（`test/DigitalPhaseMeterTop.cpp`，见 `dpm-verilator-testing`）。
- **Verilator 单测当前按默认告警集编译**：`test/xmake.lua` 只传
  `--trace-fst --x-assign unique --x-initial unique -Wno-SYMRSVDWORD
  -DENABLE_INITIAL_REG_`（不再注入平台宏；`-DENABLE_INITIAL_REG_` 让
  生成 SV 里的初始值块在仿真 0 时刻生效），没有 `-Wall`，
  也没有逐目标豁免表。下面两类告警因此不挡构建，但设计上仍要知道它们（临时加 `-Wall` 排查时会碰到）：
  - `UNUSEDSIGNAL`：主要是**接口固有未使用位**（`MmcmDrpController` 的 AXI4-Lite `awprot` /
    `wstrb` 高字节、截断后的地址高位等，本设计不用保护级与 >16 位数据，`SignalInputMux` 已内联、
    不再有未消费的域端口）。临时开 `-Wall` 时按需关掉这一条并写清原因，不要用 `-Wno-fatal`
    之类的整体开关。
  - `Bits of signal are not used: '_phaseShifted_T'[30:0]`：只用中间信号的最高位，其余位成了
    「未使用信号」。寄存器（`Reg`）的部分位不被使用不会告警，**`wire` 会**。做法是把「相位差值比较
    半个周期」改成两个独立累加器（`phase1` / `phase2`，初值 `-phaseWord`），而不是
    `phase - phaseWord` 后再取最高位；实在需要中间 wire 时，把它写进寄存器。

## ASIC padframe 顶层

`src/PadFrame.scala` 的 `DigitalPhaseMeterPadFrame` 是 `--padframe` 流程的顶层，
`src/Pad.scala` 提供 sky130 IO / 电源 pad 的 `ExtModule` 与连线辅助。要点：

- 顶层端口用 `Analog(1.W)` 声明（生成 `inout p_*`）；输入 pad 的 `IN` 经
  `.asClock` / `.asAsyncReset` 接到 core 的 `clock` / `resetn` / `dspClock`。
  现在 `Gpio.input` 直接接收 `Bool`/`Clock`/`AsyncReset` 目标并驱动它，返回
  pad 模块；顶层再写 `val u_pad_clock = Gpio.input(dpmTop.clock, p.clock, false)`。
  pad 实例最终要绑定到顶层 `val u_pad_*`：不要把辅助函数写成“先返回 Bool、
  再在 `dpmTop.clock := ...` 里赋值”，否则 firtool 会给实例名加
  `dpmTop_clock_` 之类的前缀，而 ASIC 流程的 `PAD_RING`、电源连接和签核脚本
  按 `u_pad_*` 名字查找 pad。
- `ExtModule` 只声明实际连接的端口（`PAD`、控制脚、输入 `IN`，以及本设计要用
  的 `TIE_HI_ESD`/`TIE_LO_ESD`）。未连接的 `Analog` inout 会被 firtool 生成
  悬空 wire；不声明 `AMUXBUS_*`/`PAD_A_*` 等未用端口就不会产生这些网络，
  OpenROAD 仍按 LEF 链接真实引脚。
- 电源/地 pad 在 Chisel 里没有逻辑端口。`synth_padframe.ys` 用
  `setattr -set keep 1` 保留它们，否则 `synth` / `opt_clean` 会把没有输出的
  黑盒实例删掉；电源/地 pad 的 Yosys 空壳由 `dpm-prepare-pdk` 生成到
  `build/asic/`，仓库里没有手写的 padframe Verilog。
- **控制脚的电平域**：`HLD_H_N`/`ENABLE_H` 在 VDDIO(3.3V) 域，
  `ENABLE_INP_H` 也要求 VDDIO 域电平；按 PDK `sky130_fd_io` user guide，这些
  脚必须接 I/O cell 自己的 `TIE_HI_ESD`/`TIE_LO_ESD`，不能用 VDDC(1.8V) 域的
  `conb_1` 常量。其余静态配置脚才用 `1'b0/1'b1`，交给 `hilomap` +
  `repair_tie_fanout`。
- **派生 LEF 的 TIE 引脚**：`prepare_pdk._collapse_gpio_pin_ports` 必须把
  `TIE_HI_ESD`/`TIE_LO_ESD` 和普通信号脚一样收成 core 侧 1um patch
  （`_GPIO_PAD_KEEP_PINS` 里不要保留它们）。保留原生长条会把 VDDIO 域的局部
  net 引到 pad 边缘的 GRT keepout 里，`04_grt.tcl` 的
  `global_route -end_incremental` 报 GRT-0116 拥塞，流程到不了详细布线与签核。
- `Gpio` 的参数不要叫 `name`：与 `BaseModule.name` 冲突，用 `padName`。

## 时钟域与复位分配

`Controller` 同时使用两个时钟：低速 `clock` 域（FSM、闸门计数）与高速 `dspClock` 域（测量核心）。新增逻辑时先确定它属于哪个域：

- `Controller` 同时使用两个时钟：低速 `clock` 域（FSM、闸门计数）与高速 `dspClock` 域（测量核心）。
  新增逻辑时先确定它属于哪个域。`PhaseMeter` 用 `withClock(dspClock)` 例化：它继承父域的
  **高有效**隐式 `reset`（低速域复位，跨到 dsp 域时不能直接消费），并在模块内部用自己的
  `ResetSynchronizer` 按 `dspClock` 重新同步（异步置位、同步释放）后作为 `implicitReset`。
  这样 dsp 域的复位释放与消费它的时钟同域，而且把 `PhaseMeter` 做成硬宏时同步链也落在宏内部。
  不要在高速域直接使用低速域的 `reset`。
- **每个时钟域一个复位同步器，复位释放必须与消费它的时钟同域**：`DigitalPhaseMeterTop` 例化主
  时钟域那个（`ResetSynchronizer(clock, resetn, false)`，与 `clock` 同步，接 PS 的低有效
  `resetn`，并作为本模块的 `ImplicitReset` 交给主时钟域子模块）；`MmcmDrpController` 里对应的是
  `TopModule.reset`。**dsp 域那个在 `PhaseMeter` 内部**（`ResetSynchronizer(clock, reset, true)`，
  与 `dspClock` 同步，输入是父域的高有效复位），其输出是 `PhaseMeter` 及其子模块的 `ImplicitReset`。
  原因是两个时钟都源自 MMCM、相位关系不固定，而
  `withClockAndReset(clk, reset)` 生成的复位在消费端与传入的复位类型一致（`Bool` 是同步复位，
  `AsyncReset` 是异步复位）：拿主时钟域的复位去释放高速域寄存器，会让释放沿落在 `dspClock` 的
  建立/保持窗口里。**曾经踩过**——把 `dspReset` 接到 `clock` 域的同步器上（照抄上一行），生成
  RTL 表面完全正常，实际是跨域释放。2026-11-23 当前 RTL 实测测量域最差 setup
  路径是 `forceStop` 边沿检测链 → PhaseMeter FSM 状态寄存器 D（+0.341ns；同类路径随布局布线浮动），
  整体 WNS 由 clk_wiz Safe Clock Startup 内部路径决定（+0.271ns）。
- `ResetSynchronizer` 是 `RawModule`，自己显式声明 `clock` / `asyncReset` / `reset`；`activeHigh`
  选择输入极性（`false` 表示低有效 `resetn`，`true` 表示高有效 `reset`），`desiredName` 生成为
  `ResetSynchronizerP` / `ResetSynchronizerN`，同一份仿真库可同时容纳两者。复位链直接复用
  `MyShiftRegister(false.B, n, true.B)`（`ShiftRegister.scala`），并且例化在
  `withClockAndReset(clock, (if activeHigh then asyncReset else !asyncReset.asBool).asAsyncReset)` 里，
  因此链上寄存器是**异步复位**的：置位立即生效，释放与传入的时钟对齐（n 级）。类本身的 `reset`
  输出始终是高有效 `Bool`；`ResetSynchronizer.apply` 再按 `cfg.platform` 决定返回类型：
  `Platform.FPGA` 时就是同步复位 `Bool`，`Platform.ASIC` 时转成 `AsyncReset`。消费端按 `cfg`
  统一即可，不要在模块里自行把 `Bool` 强转成 `AsyncReset` 或反过来。
- **同步链的寄存器要带 `ASYNC_REG`**：`MyShiftRegisters`/`MyShiftRegister`（`ShiftRegister.scala`）
  现在**不生成子模块**：它返回一个打包的 `UInt` 寄存器（`RegInit(Fill(n, init))`），按
  `pipeline := Cat(pipeline.take(n - 1), in)` 移位，`addAttribute` 加在这一个向量寄存器上——生成 SV
  是**一条** `(* ASYNC_REG = "TRUE" *) reg [n-1:0] ...`（父版本是逐位 `pipeline_i` 各一条）。
  `asBools` 返回**从最低位到最高位**：bit0 是最新采样、最高位最旧；`EdgeDetector` 用
  `pipeline(n-1)`/`pipeline(n-2)` 取最旧的两级。复位同步链、`EdgeDetector` 采样链与 `CdcLevel` 都
  复用它，不要在别处另写裸移位链。
  该属性只在**综合/实现期**起作用（工具据此把链上触发器放近、按异步输入处理），Verilator 与 xsim
  完全看不见——所以"属性还在不在"只能靠生成后 grep 生成的 SV，或综合后查
  `get_property ASYNC_REG [get_cells -hier -filter {ASYNC_REG == 1}]`。当前向量写法已在
  **2026-10-26 的 routed DCP 上逐位复核**：67 个同步链触发器（4 条边沿检测链、3 条复位链、
  2 处 `locked` 同步链、厂商 clk_wiz/MMCM 启动链）全部 `ASYNC_REG=1`，向量写法没有丢属性；
  后续 RTL 改动交付前按同样方式再复核一次。行为本身由 `test/ResetSynchronizer.cpp` 覆盖
  （异步置位 + 恰好 n 拍释放）。
- 跨域的控制信号沿用现有的握手约定（`Controller` 用 `request` / `response` 的 valid-ready 加 `EdgeDetector` 做脉冲展宽），不要新增裸的跨域电平信号。
- **软件写的配置位不要跨域**：`SIG_CTRL` 的使能/选择位与「输入门控 + 二选一」都放在主时钟域
  （和写它的寄存器堆同域，见 `SignalInputMux`），因此写寄存器与切换同拍生效，不需要任何跨域通路。
  **判断标准**：当一个跨域方案是为了消掉「目的域可能读到中间态」时，先问中间态本身有没有危害；
  没有危害就不要建通路，把两侧逻辑放进同一个域更简单（软件本来就只在 `STATUS.busy = 0` 时切换，
  中间态最多让一次测量作废，不会给出貌似合理的错值）。
- 真正需要跨域的信号分两类，各有现成写法：**事件/脉冲**用 `CdcToggleHandShake`
  （「电平翻转 + 同步链」，`EdgeDetector(both)` 收）；**准静态电平**用 `CdcLevel`
  （3 级 `ASYNC_REG` 移位链，例如 MMCM 的 `locked`）。两者都不要另写裸电平跨域。
- 跨域模块的目的域复位**由调用方给**（如 DSP 域复位由 `Controller` 产生、传给它例化的高速域模块），
  不要在模块内部用 `Module.reset` 重新派生一份——复位释放必须与消费它的时钟同域。
- 不要为了仿真方便改变寄存器的复位方式；测试侧通过复位序列获得确定初值（见 `dpm-verilator-testing`）。

## UART 收发器

- **接收端在停止位中点采样完成后立即回到空闲**：`UartRx` 的 16 倍过采样窗口相对位边界有几拍固定延迟（3 级同步链 + 触发相位）。若等到窗口末尾（`sampleCntOverflow`）才离开 `sStop`，背靠背帧（字节间隔约 1 个空闲周期）的下一帧起始沿会落在 `sStop` 里被漏掉，接收器随后把帧内的数据沿当成起始沿、整帧错位。115200 时约 28 拍的过采样相位掩盖了问题；921600 下位时只有 54 拍、过采样周期 3.375 拍，余量只剩几个周期，必须显式处理：用 `sampleCnt === overSample / 2 + 1` 判定三次中点采样已寄存完成，随即回空闲，`valid` 也在同一拍寄存输出（比帧尾提前约 6 个过采样周期）。`test/UartRx.cpp` 的连续帧用例（帧间 1 个空闲周期）与 `test/UartSlave.cpp` 的背靠背字节守门。
- 波特率提高后位时变短，**接收分频器的量化误差与固定延迟都要重新核算**：921600 @ 50MHz 时 `50MHz / (921600 × 16) = 3.3908`，4 位尾数把它量化为 3.375，16 个采样恰好 54 拍（比理想位时短 0.47%，仍在 UART 容限内）；发送端分频是 54.2534 → 平均 54.25 拍。测试的位时网格取 `floor(50MHz / 波特率)`，发送端整帧时长的期望值要用平均位时而不是 floor 值。

## 硬件断言与形式化

- 模块内的不变量用 `chisel3.ltl.AssertProperty(cond, "message")`（`require` 是 elaboration 期检查，
  不是硬件断言）。`AssertProperty` 默认使用内建的 `Verification.Assert` 层（`LayerConfig.Extract`）：
  firtool 把断言提取到 `build/chisel/<Name>/verification/assert/<Module>_Verification_Assert.sv`
  （checker）和 `layers-<Module>-Verification-Assert.sv`（bind），主 SV 里没有断言。
- `Utils.emitSystemVerilog` 在生成后把 `verification/` 下的 bind 文件补进 `filelist.f`；Verilator 与
  xsim 需要 checker+bind，并分别用 `test/xmake.lua` 的 `-I`、`sim/run_handoff_tb.sh` 的 `-i` 把
  `build/chisel/<Name>/verification` 加入 include 搜索路径。Vivado 的 `package_ip.tcl` /
  `package_src_ip.tcl` 按 `verification/` 前缀过滤 filelist，综合看不到断言，因此 0 warning。
- 只断言测试看不到的性质：跨模块协议/FSM 状态一致性、厂商 DRC、状态与控制标志的一致性（例如
  `PhaseMeter` 的 request 可接收状态、`MmcmDrpController` 的 RST 有效 + 只写、`ControlRegs` 的
  busy/结果一致性）。需要“上一拍”/时序性质时直接用 `chisel3.ltl` 的 `Property`/`Sequence`/`|=>`
  写 `AssertProperty`：checker 只进仿真，不占综合，也不需要再为断言引入只服务断言的触发器。当前 29 条：
  6 条组合条件 + 23 条时序（AXI `bvalid`/`rvalid` 保持、`rdata` 稳定、DRP `DEN` 单拍、`ClockDivider`
  的重载值与脉冲形状、`UartTx` 的起始位/ready/trigger 时序、`UartRx` 的起始/毛刺/采样/单周期 valid 与数据对齐）。
  需要“上一拍”数据时，把寄存器放进 `block(Verification.Assert)`（如 `Axi4LiteSlave` 的 `rDataLast`），
  它会随 checker 一起被提取，不会进综合。
- 断言里不要引用无复位值的寄存器（`Reg(Bool())` 在 xsim 复位后可能是 X）；用 `RegInit` 的寄存器。
- `AssertProperty` 会自动生成 `hasBeenResetReg` + `disable iff`：复位同步完成前不检查断言，因此**不需要**
  额外的原始复位端口。在 `+verilator+rand+reset+2` 下验证过：复位前不误报；复位撤销后断言生效
  （临时去掉 `phaseCntEnable` 的清零项会被 checker 抓住）。
- **无复位模块的默认 disable 会退化**：默认 `disable` 来自 `hasBeenReset`，模块没有复位时 firtool 会把
  断言提取成**空 checker**（UartRx 里 `ClockDivider(..., true.B)` 的过采样分频器就是这种情况，主 SV 里仍
  有 `verification/` 文件但 checker 没有断言）。这类模块要显式传 `disable = Some(reset.asDisable)`
  （无复位实例的 `reset` 是常量 `false`，即始终检查），并且只写对任意计数初值都成立的时序性质
  （如 `cntOverflow |=> ...`）；不要直接断言依赖仿真 0 时刻初值的“输出脉冲宽度”，单周期形状可由
  “溢出 → 下一拍输出”与“溢出不连续”两条推出。
- `chisel3.ltl` 的 `eventually/always` 需要 formal/BMC 流程（本仓库没有）；`|->`/`|=>` 在 Verilator
  与 xsim 都可用。需要完整形式化时用独立的 formal harness。

## 格式与检查

- Scala 代码用 `scalafmt` 格式化（配置见 `.scalafmt.conf`，`maxColumn = 120`、4 空格缩进）：`scalafmt` 就地格式化，`scalafmt --test` 只检查。提交前保证 `scalafmt --test` 通过。
- 静态分析工具链：Mill 的 Scalafix 插件（`com.goyeau::mill-scalafix`，规则与配置在 `.scalafix.conf`）+ 编译器 lint（`build.mill` 的 `scalacOptions`）。规则一句话：Scalafix 禁 `var` / `throw` / `null` / `while` / `return` 等语法（改用 Chisel 的 `Reg` / `Wire` / `require` 写法）并整理导入，编译器侧打开 `-Wunused:imports,privates,locals,patvars,implicits,explicits`，且 `-Werror` 让告警变成构建失败（Scala 3.10 已移除 Scala 2 时代的 `-Xlint` / `-Wdead-code` / `-Xcheckinit` / `-Ymacro-annotations`，不要加回来）。检查命令：`./mill compile`（编译器 lint）、`./mill fix --check`（Scalafix 检查）、自动修复 `./mill fix`、格式检查 `scalafmt --test`；标准都是 0 warning。
- 改完 RTL 先保证上述检查通过：`-Werror` 下任何告警都会让 `compile` 失败，带着告警去生成没有意义。跑 `xmake test` 时构建目标会自动调用生成入口；单独生成、或为 xsim / Vivado 准备产物时再手工跑 `./mill emit`。新增/重命名模块、调整导入时尤其注意未使用 import、非穷尽 match 与 nullary-unit 这几类告警（检查项与有意关闭的规则见 `dpm-pre-delivery-check` 第 2 节）。
- 注释遵循仓库根目录 `AGENTS.md` 的语言约定，风格为 Doxygen（`/** ... */`，参数用 `@param`）；公共模块类的文档注释要说明它在哪个时钟域、各参数含义。
- 新增模块后同步补齐：生成入口（`Emit<Name>`）、必要时 `test/<Name>.cpp`，并把新踩到的坑写回本 skill。
