---
name: dpm-verilator-testing
description: 'Use when: 为 DigitalPhaseMeter 的 Chisel 模块或顶层 IP 编写、修改、运行或调试 Verilator C++ 测试（test/<Name>.cpp），或需要解读测试目标的注册方式、构建前的自动生成、ASIC 变体与公共 .cppm 约定、运行目录与覆盖率/波形产物。覆盖测试目标的自动注册与自动生成、运行入口、顶层 IP（AXI4-Lite 寄存器通路）测试、时间精度陷阱、未初始化寄存器、set_base_name 与多 bit 端口等本项目实测的坑。'
argument-hint: '要测试的模块或用例（如 Controller 的相位测量精度、DigitalPhaseMeterTop 的寄存器通路）'
---

# DigitalPhaseMeter 的 Verilator 单元测试

## 适用场景

- 在 `test/` 下新增或修改 C++ 测试（模块单元测试或顶层 IP 测试）。
- 运行测试、传 doctest 参数、看波形与覆盖率产物。
- 排查"频率/周期与设定不符""读到随机值""覆盖率文件互相覆盖""端口宽度不匹配"之类的问题。

框架本身的用法（协程调度、`dut_context`、信号包装、断言风格）以 `~/verilator_utils/.agents/skills/verilator-utils-unit-testing/SKILL.md` 为准。这些 skill **不在本仓库的 skill 根目录下，不会被自动加载**，需要按路径直接读取。本 skill 只记录本仓库特有的接线方式与实测陷阱。

## 测试目标的注册方式

`test/xmake.lua` 会遍历 `test/*.cpp`，为每个文件自动注册两个目标：

| 目标 | 作用 |
| --- | --- |
| `<Name>Verilator` | 用 `mill.verilator.shared` 规则：构建时先 `./mill emit <Name>` 生成该模块的 SV，再编译 `build/chisel/<Name>/filelist.f` 列出的文件 |
| `<Name>` | 编译 `<Name>.cpp`，链接 `verilator_utils`（组件 `main`，提供 doctest main）与 `doctest_module`（组件 `core`），依赖 `<Name>Verilator` |

要点：

- **新增测试通常只需新增 `test/<Name>.cpp`**，不要为每个测试手工加目标；`<Name>` 必须与 `build/chisel/<Name>/` 的目录名一致（即 Chisel 模块名或 `Emit<Name>A` 对应的目录名，如 `DspCounterA`）。
- 当前共 14 个测试目标：`ClockDivider`、`Controller`、`DigitalPhaseMeterTop`、`DigitalPhaseMeterTopA`、`DspCounter`、`DspCounterA`、`EdgeDetector`、`MmcmDrpController`、`PhaseMeter`、`PhaseMeterA`、`ResetSynchronizer`、`UartRx`、`UartSlave`、`UartTx`。其中 `DspCounterA` / `PhaseMeterA` / `DigitalPhaseMeterTopA` 是 ASIC 变体，构建时会自动执行 `./mill emit DspCounterA` / `./mill emit PhaseMeterA` / `./mill emit DigitalPhaseMeterTopA`，读 `build/chisel/DspCounterA/`、`build/chisel/PhaseMeterA/`、`build/chisel/DigitalPhaseMeterTopA/`。`ClockDivider` 用 2ns 时钟验证 33.333 分频的 33/34 周期抖动，`UartRx` / `UartTx` / `UartSlave` 用 20ns 时钟验证 921600 8N1 收发；`UartSlave` 在 8N1 帧上再做一层协议解码，检查写命令的地址 / strb / 小端数据、读命令的地址转发与 4 字节响应，以及事务结束后不自动重发读响应。
- 测试用例通过 `add_tests("rtl", { runargs = { "+verilator+rand+reset+2", "-fc" } })` 声明；`-fc` 让 doctest 强制彩色输出。
- **SV 编译选项**是 `--trace-fst --x-assign unique --x-initial unique -Wno-SYMRSVDWORD
  -DENABLE_INITIAL_REG_`，另外按目标追加
  `-I build/chisel/<Name>/verification` 与 `-I build/chisel/<Name>/verification/assert`
  （`chisel3.ltl.AssertProperty` 的 checker/bind 文件在这个目录下；没有断言的模块该目录不存在，
  Verilator 会忽略）（没有开 `-Wall`，生效的是 Verilator 默认告警集；`SYMRSVDWORD` 是默认开启的
  告警，顶层端口 `interrupt` 命中 C++ 常用词，所以全局关掉这一条）：波形为 FST，
  **寄存器在复位前的取值是随机的**（见下文"未初始化寄存器"）。**没有平台宏**：FPGA 与 ASIC 是两份
  不同目录的产物，由目标名选择，不需要 `-D` 选分支；`-DENABLE_INITIAL_REG_` 让生成 SV 里的初始值块
  在仿真 0 时刻生效（测试用它获得确定的初始状态，不参与 Vivado 综合）。
- **源文件由构建规则自动生成**：`<Name>Verilator` 目标构建时先执行 `./mill emit <Name>`（只生成该目标对应的模块；目标被重建（如 `xmake -r`）、或 `build.mill` 比 `filelist.f` 新时带 `--force`），再把 `filelist.f` 里的 `.sv` 加进编译。`emit` 自身按内容缓存，未变化时直接跳过。改完 RTL 直接跑 `xmake test` / `xmake run` 即可，不要手工先跑生成入口；生成入口本身的用法见 `dpm-chisel-rtl`。
- **没有逐目标告警豁免表**：接口固有未使用位（`awprot` / `wstrb` 高位等）与复位同步器结构（同一根复位既做本域同步复位、又做同步链的异步复位端）在默认告警集下不会报出，因此不需要按目标关闭检查项。若临时加 `-Wall` 排查，先按 `dpm-chisel-rtl` 的说明处理这两类告警，不要用 `-Wno-fatal` 之类的整体开关。
- **目录名、目标名与生成模块名可能不同**：模块可用 `desiredName` 改名（`EdgeDetector` 生成
  `EdgeDetectorRising`/`EdgeDetectorBoth`，`Axi4LiteSlave` 生成 `Axi4LiteSlaveA6D32` 这类带位宽的名字），
  `build/chisel/EdgeDetector/filelist.f` 里是前者，但 target 仍按 `.cpp` 文件名 `EdgeDetector`
  注册。`verilator.shared` 规则（由 `mill.verilator.shared` 接入）用 `--prefix <Name>Verilator`，
  默认不传 `--top-module`，由 Verilator 自动选目录里唯一的顶层模块（例如 `DspCounter` 目录里只有
  `DspCounter`，`DigitalPhaseMeterTop` 目录里只有 `DigitalPhaseMeterTop`），所以
  `test/EdgeDetector.cpp` 里的 `<EdgeDetectorVerilator.h>` 与 `EdgeDetectorVerilator` 类型仍然成立。
  **顶层 IP 不需要 `--top` 或平台宏**：`build/chisel/DigitalPhaseMeterTop/` 只有一份 FPGA 实现，
  `DigitalPhaseMeterTop` 是唯一顶层。用 AXI4-Lite BFM 按真实基地址驱动，覆盖寄存器堆到测量通路的
  整条通路（见下文「顶层 IP 测试」）。

### ASIC 变体与公共 `.cppm`

- ASIC 变体与 FPGA 版生成**同名模块**（`DspCounter` / `PhaseMeter` / `DigitalPhaseMeterTop`），只是目录带
  `A` 后缀；因此各自放在独立目标里编译，不要尝试把两个目录的 SV 编进同一个仿真库。
- 两个实现的端口相同、测试逻辑也基本相同时，把公共逻辑写进 `test/<Name>.cppm`（如
  `test/DspCounter.cppm` → `export module DspCounterCommon`，`test/PhaseMeter.cppm` →
  `export module PhaseMeterCommon`，`test/DigitalPhaseMeterTop.cppm` →
  `export module DigitalPhaseMeterTopCommon`）。`test/xmake.lua` 扫描 `test/*.cppm`，为每个文件自动创建
  `<Name>Common` object 目标；所有名字以 `<Name>` 开头的 `.cpp` 目标会自动依赖该公共模块
  （`DspCounter.cpp` / `DspCounterA.cpp` 前缀匹配 `DspCounter`，共用 `DspCounterCommon`）。
- 两个实现的**端口或传输方式不同**时（如 `DigitalPhaseMeterTop` 用 AXI4-Lite、`DigitalPhaseMeterTopA`
  用 UART），把差异收敛到公共模块里的一个非模板接口（如 `bus_t` 的 `read` / `write` /
  `assert_reset_idle`），用例协程只依赖这个接口，仍保持为普通函数；`bus_t` 的读/写实现是
  **虚协程**，由各测试文件按真实时序实现。这样模板只出现在 `run_case<bench_t>`（需要 DUT 类型），
  消费方只提供自己的 `transport_port_t` / `bus_t` 实现与 `bench_t`。
- 公共 `.cppm` **不包含 Verilator 生成头**，并且只有确实依赖 DUT 类型的部分才写成模板——公共模块
  编译一次、被两个测试目标链接，模板体则会在每个消费方按各自的 `dut_t` 重新实例化：
  - `struct port_t` 是**普通结构体**（字段与 DUT 类型无关），只有构造函数是
    `template <typename dut_t> explicit port_t(dut_t&)`；使用处写 `port_t port{ctx.dut()}`；
  - 激励与断言是**普通函数/协程**（`task<void> xxx(port_t&, 参数…)`），只操作 `port_t`，不依赖 DUT 类型；
  - `run_<用例>` 是唯一需要 DUT 类型的模板入口（`dut_context` 是模板），只负责构造上下文、`set_base_name`、
    注册时钟与激励任务、`loop_until_finish` 并打印统计，主体逻辑不放在这里。
- 模块内部用一条非导出的 `using namespace verilator_utils;`（放在 `export module` 之后、`export namespace`
  之前），之后不再写 `verilator_utils::` 前缀；不要为了这两条规则把整个测试体套进多层 `namespace detail`。
- 需要 doctest 断言的公共模块在内部 `#include <doctest_macros.hpp>`，消费方仍要 `import verilator_utils.full`。
  具体 `.cpp` 负责 `#include <XxxVerilator.h>`、`import XxxCommon`，只提供 `dut_t` 与实现差异常量
  （如 ASIC 的输出延迟 `asicDspCounterPipeline - 1`）。
- ASIC 与 FPGA 的行为差异（例如流水线计数器输出晚 `asicDspCounterPipeline - 1` 拍、响应相应延后）
  通过 `run_<用例>` 的参数或 `.cpp` 里的独立常量表达；不要为迁就实现差异放宽断言或改 RTL 掩盖。
- ASIC 分段计数器的 clear **按段错开**（block0 当拍、block i 延迟 i 拍），不是输出对齐链：
  完整 32 位输出要等 `asicDspCounterPipeline - 1` 拍才全部归零。测试不能在 clear 当拍/次拍断言
  输出为 0，应让 clear 保持（或随后等待）足够的 `clear_edges` 拍，再检查归零。`DspCounterA` 的
  公共用例把这个拍数作为参数传入（当前 15），FPGA 传 1；`PhaseMeterA` 的 forceStop 用例同样要
  把 `clear_latency` 设成 `asicDspCounterPipeline - 1`（当前 15）来延长清零观测窗口。

## 测试代码风格

- **标准库头文件交给模块导入**：`import verilator_utils.full;` 已经导出 `std` 与 `std.compat`，
  测试文件不需要再 `#include` C++ 标准库头文件（`<array>`、`<cstddef>`、`<cstdint>`、`<cstdlib>`、
  `<cmath>`、`<format>`、`<optional>`、`<vector>` 等）。除 Verilator 前后置头、Verilator 生成头与
  `"doctest_macros.hpp"` 外不再保留其他头文件；公共 `.cppm` 的全局模块片段同样只保留
  `#include <doctest_macros.hpp>`。
- **函数局部 `constexpr` 要加 `static`**：函数、lambda 与 `TEST_CASE` 体内的 `constexpr` 局部常量
  写成 `constexpr static`（限定符顺序与仓库 `.clang-format` 一致），避免编译器把常量复制到栈上。
  命名空间作用域的常量不需要 `static`。
- **合并等价的等待语句**：同一时钟、同一评估阶段的连续等待要合并成一次带周期数的调用，例如

  ```cpp
  co_await wait_stimulate(port.clock, 3zu);
  co_await wait_stimulate(port.clock);
  ```

  应写为

  ```cpp
  co_await wait_stimulate(port.clock, 4zu);
  ```

  固定次数且循环体只有等待的 `for` 循环改为一次 `wait_…(clock, N)`，条件追加的同类等待按总周期数
  合并。跨不同时钟或不同边沿/评估阶段的等待（`wait_verify` 与 `wait_stimulate` 的默认阶段不同）
  是否等价取决于当前时钟相位，不要仅凭周期数相加就合并。

## 运行入口

用构建系统的运行入口运行测试目标（为什么必须走入口见仓库根目录 `AGENTS.md` 的"运行约定"）：

```bash
xmake test -v                                                     # 全部测试目标与用例
xmake run Controller "-ts=Controller"                             # 一个测试目标
xmake run Controller "-ts=Controller" "-tc=*gate count matches*"  # 一个用例（doctest 通配）
```

`-ts=` 指定 TEST_SUITE，`-tc=` 指定 TEST_CASE（支持通配）。产物与运行目录是 `build/<plat>/<arch>/<mode>/<Name>/`：可执行文件、FST 波形与覆盖率 `.dat` 都写在这里；`mode` 以 `.xmake/` 的当前配置为准（本机当前为 `release`，该配置不入库）。

## 覆盖率报告（verilator_coverage）

`test/xmake.lua` 的 Verilator 选项含 `--coverage`，每个用例按 base name 在
`build/<plat>/<arch>/<mode>/<Name>/<base>.dat` 写一份数据（同一用例的 `GENERATE` 参数各一组）。
读报告时把目标目录下的所有 `.dat` 一起交给 `verilator_coverage`：

```bash
cd <仓库根>
verilator_coverage --report summary,hier build/linux/x86_64/release/Controller/*.dat
rm -rf /tmp/cov && verilator_coverage --annotate /tmp/cov --annotate-min 1 \
    build/linux/x86_64/release/Controller/*.dat
```

- **从仓库根运行**：`.dat` 里的源码路径是相对仓库根的 `build/chisel/...`，在产物目录里运行会报
  `Can't read annotation file`。
- `--annotate` 行首的空格 / `%` / `~` 是相对 `--annotate-min`（默认 10）的阈值，不是“是否覆盖”：
  默认阈值下很多已覆盖行也带 `%`。要看零命中必须加 `--annotate-min 1`，或直接聚合 `.dat` 里每个
  `C '...' <count>` 记录的计数（`count == 0` 才是未覆盖；记录里的 `t` 字段区分 line/branch/expr/toggle，
  `n`/`o` 标识具体 coverpoint）。
- **先排除结构性不可达点，再判断测试效果**：
  - `-DENABLE_INITIAL_REG_` 让每个寄存器在仿真 0 时刻的 `initial` 块执行一次；块内
    `if (reset/clear)` 的另一个分支在同一仿真里不会再执行。生成 SV 的 `initial begin` 到
    `end // initial` 之间的未覆盖分支/行属于**初始化块伪覆盖**（无复位模块的默认断言 disable 同理），
    不是功能缺口。DspCounterA / PhaseMeterA / ResetSynchronizer 等目标报告里的低 branch 覆盖率
    大多来自这里。
  - `verification/assert/` 中 `hasBeenResetReg === 0` 的 disable 分支只在复位前成立；测试约定先复位，
    因此这个表达式点不可达。
  - toggle 覆盖率的残余通常来自：宽计数器高位（翻转 bit N 需要约 `2^(N+1)` 拍，回归不可行）、
    常量输出/tie（如 AXI `bresp`/`rresp` 恒 0）、下游未消费的总线高位与保护位、常量分数分频
    累加器的低位（如 `divider = 54.25` 时步进 4，accumulator 的 bit0/bit1 恒 0）。这些不应作为
    补测试的判据；报告时把“可达但未覆盖”与“结构性不可达”分开。
- 覆盖率文件按 base name 命名：新增 `TEST_CASE` 或 `GENERATE` 分支时仍要 `ctx.set_base_name(...)`，
  否则新数据会覆盖旧文件，看不出各参数组合的贡献。

## 实测陷阱

### 1. 时间精度统一为 `ns`，所有等待时长必须是整数纳秒（本项目用 `ns`）

```cpp
constexpr dut_context_option ctx_opt{.time_precision = verilator_time_unit::ns};
dut_context_t ctx{ctx_opt};
```

框架的 `register_wait` 把等待时长换算成时间精度单位时做的是**整数除法**（`~/verilator_utils/src/scheduler.cppm` 的 `register_wait`：`time_to_wait.rep / time_precision_fs_`）。于是任何不能整除等待时长的精度都会**静默截断**。本项目的测试统一把 `.time_precision` 取成 `ns`（与默认的 `time_unit` 相同），因此：

- 传给 `generate_clock` / `wait_time` / `generate_async_reset` / `loop_until_finish` 的时间都必须是**整数纳秒**；
- 生成 50% 占空比时钟时，`generate_clock` 内部等待的是**半个周期**，所以周期必须取整数纳秒的**偶数**：`5_ns` 的半周期 2.5ns 会被截成 2ns（实际时钟变成 4ns/250MHz），`1_ns` 的半周期会被截成 **0**（时钟根本不翻转）；
- 在 `period/4` 等分点翻转的激励，周期还要能被 4 整除（`EdgeDetector` 与 `ResetSynchronizer` 都取 20ns）；
- `wait_verify` / `wait_stimulate` / `wait_posedge` 的 `edge_to_wait` 不能为 0（框架会抛异常）；用 `GENERATE` 扫描空闲周期等参数时若包含 0，要在调用前判断跳过。

危险之处在于它不报错，只会让所有"理论值 vs 实测值"的对比悄悄偏掉。新增测试时先按"精度能整除所有等待时长"选值：本项目固定用 `ns`，并只用整数纳秒的时间常数（`Controller` / `DigitalPhaseMeterTop` 的 DSP 测试时钟取 4ns/250MHz，低速时钟取 20ns/50MHz，被测信号周期与相位差也都取整数纳秒）。

`time_in_time_precision()` 返回的是**时间精度单位**下的计数（`ns` 精度下 1 个单位 = 1ns），换算到飞秒要乘 `1'000'000zu`，且它是协程 awaiter，必须 `co_await`：

```cpp
const auto now{static_cast<std::uint64_t>(co_await time_in_time_precision()) * 1'000'000zu};  // ns 单位 → fs
```

换用别的时间精度时这个乘数要跟着改。涉及周期的整数运算统一在飞秒域做，避免二次截断。

### 2. 不要依赖寄存器上电初值

DUT 以 `--x-assign unique --x-initial unique` 编译，测试声明的 `runargs` 含 `+verilator+rand+reset+2`，两者叠加的结果是**仿真 0 时刻寄存器是随机值**：直接读 `out.bits.*` 会拿到 230841764、2950827459 这类数字。

- 任何用例都先走 `co_await generate_reset(port.reset, port.clock)` 再开始激励。
- 只检查"复位期间无输出"的用例区分度有限（`RegInit(false.B)` 本来就保证 0）；稳妥的做法是复位释放后**真的跑一次测量**，确认复位没有把功能一起关掉。
- 反向也要注意：只在 `xmake run` 下通过的用例不足以说明问题，用 `xmake test` 复核（那是项目约定的运行参数）。

### 3. 多个 TEST_CASE / GENERATE 迭代要设置 base name

一个 `.cpp` 里出现多个 `TEST_CASE`，或一个用例里用 doctest 的 `GENERATE` 扫参数时，波形与覆盖率文件按 base name 命名，同名会互相覆盖。在 `ctx.loop_until_finish()` **之前**调用：

```cpp
ctx.set_base_name(std::format("Controller.gate.{}_{}", sig1_period_ns, sig2_period_ns));
```

把 `GENERATE` 的参数写进名字，产出的文件带后缀、互不覆盖（如 `Controller.gate.100_200.fst`）。第一个不带 base name 的版本可能已在产物目录留下无后缀的旧文件，它们不参与后续运行，也不会被自动清理。

### 4. 端口宽度与类型

- 单 bit 端口用 `bit_slice<CData>`；多 bit 端口按 **Verilator 的实际类型**选 `vector_slice<T>`：
  ≤8 位是 `CData`、≤16 位是 `SData`、≤32 位是 `IData`。**16 位端口必须写 `vector_slice<SData>`**，
  写成 `vector_slice<IData>` 会编译失败（`no matching constructor ... SData to IData&`）。
- 端口构造建议集中在一个 `port_t` 结构体里，顺便在这里指定宽度与显示进制（如 `{dut.io_out_bits_gateCnt, 28zu, dec_unsigned}`），避免宽度散落在断言里。
- 宽度要和 Chisel 侧一致（`Controller` 的 `gateCnt` 28 位、`edgeCnt` / `phaseCnt` 32 位）。

### 5. 窄脉冲激励要跨过一个上升沿再撤销

在下降沿驱动、上升沿采样之后，`co_await wait_stimulate(port.clock)` 会一直停在**下降沿**。若写成
「置 1 → 等一个下降沿 → 清零」，脉冲只存在半个时钟周期，正好落在两个上升沿之间，**永远采不到**
（本仓库在验证相位字写入时踩过：改了相位字但输出没变）。正确写法是让脉冲跨过一个上升沿：

```cpp
port.io_reload = 1;
co_await wait_stimulate(port.clock);   // 对齐到下降沿
co_await wait_verify(port.clock);      // 上升沿采到 1
port.io_reload = 0;                    // 上升沿之后撤销，恰好一拍
```

### 6. 被改动模块的下游端口不会因为「没驱动」而报错

DUT 新增输入端口后，`port_t` 里没写的端口在 Verilator 里保持 0（不是 X），因此旧测试会静默地
继续跑「默认配置」那条分支。给 DUT 加端口时，`port_t` 与各用例里的初始化要显式补上新端口；
真正验证新通路的用例必须显式驱动它们。

**复位端口尤其要注意**：模块用成员端口（不在 `io` 里）显式声明复位时（`RawModule` 的 `resetn`，
或跨域模块由调用方给的目的域复位），漏驱动不会报错，只会让该寄存器**从不复位**、拿到
`--x-assign unique` 的随机初值，表现为用例时好时坏。做法是在 `port_t` 里加
`bit_slice<CData> dst_reset{dut.dstReset, boolean}`，并在每个用例里与主复位一起驱动：

```cpp
ctx.add_task(generate_reset(port.reset, port.clock));
ctx.add_task(generate_reset(port.dst_reset, port.dst_clock));   // 目的域自己的复位
```

手写复位序列的用例（直接 `port.reset = 1/0`）要同样成对设置目的域复位。

**域内同步产生的复位不要额外驱动**：dsp 域复位由 `PhaseMeter` 模块内部的 `ResetSynchronizer` 从父域
高有效复位同步得到（`Controller` 不再自己生成），`port_t` 里只有 `reset`（主复位），测试不必（也无法）
单独驱动它——但**主复位撤销后 dsp 域还要等 `resetDepth`（默认 4）拍 `dspClock` 才退出复位**，测试的
等待时间要覆盖这段延迟。注意 `PhaseMeter` 内部同步器的输入是**高有效** `reset`，模块名
`ResetSynchronizerP`；顶层是低有效 `resetn` 驱动的 `ResetSynchronizerN`，两者不要混淆。
这类"模块自己产生复位"的结构一旦极性接反（见 `dpm-chisel-rtl` 的极性陷阱），表现是所有用例超时；
反过来，只要测试全绿就说明该域的复位确实被撤销了——这是行为测试相对静态检查的价值所在。

### 7. 波形与仿真结束

- 激励最后用 `wait_stimulate` 多等几个周期再 `eval_finish()`，避免波形被截断。
- 每个用例结束时 `MESSAGE(ctx.stats())` 打印仿真时间与速度，便于判断闸门时间是否合理。

### 8. AXI 激励必须按**真实地址**驱动（基地址 + 偏移）

AXI 互连**不剥离基地址**，从口看到的是完整 32 位地址。测 AXI 从口时如果按「裸偏移」
（`word_index * 4`）驱动，就测不出「窗口判断误用高位地址」这类缺陷——本项目踩过：
`MmcmDrpController` 早期按 `addr[31:6] == 0` 判窗口，Verilator 用例按裸偏移能过，
上板时真实地址 `0x43C1_0008` 被判为窗口外，所有 DRP 读写被丢弃、`SET_SIG` 恒回 `ERR_BUSY`。
现在 `test/MmcmDrpController.cpp` 用 `kIpBase + word*4` 驱动，并有一条专门的地址译码用例。
顶层用例同理：`test/DigitalPhaseMeterTop.cpp` 用 BD 里 `dpm_top` 的地址段 `0x43C0_0000` 作基地址
加偏移驱动，而不是裸偏移。

### 9. AXI BFM 的握手采样顺序

从口在握手那一拍的下一个周期就会拉低 `awready`/`wready`（地址/数据被锁存），因此
**不能**写成「等 AW 握手 → 等 W 握手」：第二个 `while (!(wvalid && wready))` 会永远等不到。
要么把两个通道同拍举起、在 `@(posedge clk)` **之前**判断握手，要么按
`test/DigitalPhaseMeterTop.cpp` 的顺序（下降沿驱动、上升沿之后评估采样：AW 握手 → 撤销 →
W 握手 → 撤销 → 等 B）。本项目 `sim/tb_src_handoff.sv` 早期版本因为这条把整条联调卡死在第一笔写。

### 10. Chisel `assert` 与 `+verilator+rand+reset+2` 的复位前误报

`chisel3.ltl.AssertProperty` 使用内建的 `Verification.Assert` 层，firtool 把断言提取到
`verification/assert/` 的 checker + bind 文件；`Utils.emitSystemVerilog` 把 bind 文件补进
`filelist.f`，`test/xmake.lua` 再给每个目标加 `-I`，Verilator 就会像普通源文件一样编译它们（bind
由 Verilator 的 bind 支持应用）。`AssertProperty` 自带 `hasBeenResetReg` + `disable iff`：复位同步
完成前不检查，因此不需要额外的复位保护端口；在 `+verilator+rand+reset+2` 下验证过复位前不误报；复位撤销后断言生效（临时删掉 `phaseCntEnable` 清零项会被 checker 抓住）。详细约定见
`dpm-chisel-rtl` 的“硬件断言与形式化”。

### 11. UART 用例要覆盖背靠背帧

`UartRx` 的采样窗口相对位边界有固定延迟，帧间留出的空闲周期数直接决定它能不能接住下一帧的起始沿。
测试里请让字节/帧背靠背（`test/UartRx.cpp` 的连续帧用例只留 1 个空闲周期，`test/UartSlave.cpp` 的
`send_byte` 连续调用同样只留约 1 拍）；把间隔拉到 8 拍以上时，即使接收端等到停止位窗口末尾才回空闲
也能通过，测不出「高波特率下漏掉下一帧起始沿」这类缺陷。

## 顶层 IP 测试（`test/DigitalPhaseMeterTop.cpp` / `test/DigitalPhaseMeterTopA.cpp`）

`DigitalPhaseMeterTop` 目标是**寄存器堆到测量通路的守门人**：其它用例直接驱动子模块端口，不经过
传输从口与 `ControlRegs`，只有这两个目标能抓到「寄存器堆往下游的输出接错/被优化掉」这类缺陷。
两个实现（FPGA 用 AXI4-Lite、ASIC 用 UART）的测量与控制语义相同，用例本体都放在
`test/DigitalPhaseMeterTop.cppm`（`export module DigitalPhaseMeterTopCommon`）：`port_t` 只含公共
端口，传输差异由 `bus_t` 的 `read` / `write` / `assert_reset_idle` 虚协程表达。两个 `.cpp` 只提供
传输实现、`bench_t` 与 base name；新增用例应加在公共模块里，让两个目标一起回归。

- FPGA 版按 BD 里的**真实基地址** `0x43C0_0000 + 偏移` 驱动 AXI4-Lite（不是裸偏移），与上板时
  PS 看到的地址一致；ASIC 版按 `src/UartSlave.scala` 的帧格式访问同一套寄存器：控制帧低 4 位是
  字地址、高 4 位是 strb（0 = 读、非 0 = 写），写/读数据都是 4 字节小端。
- `DigitalPhaseMeterTopA` 的 UART 是 921600 @ 50MHz，一笔事务（控制帧 + 4 个数据帧）要 2700 个
  低速周期。公共用例的闸门时间按这个量级取（`gate_slow = 200000` / `gate_fast = 12000`），保证
  「刚启动就读 STATUS」「busy 期间写 `CTRL.clear` 后读 4 个结果字」都落在测量完成之前；这些是
  **接口时延参数**，不是行为差异，不要为 ASIC 版放宽断言。
- 读响应几乎与读控制帧的停止位同时开始（从设备在控制字节停止位采样后立刻发送）。UART 测试的
  读控制帧在停止位期间轮询 `s_uart_tx` 的下降沿来对齐响应起始位，不能照搬「等线路空闲再等起始沿」
  的常规接收写法：等线路空闲时响应帧已经在发送，采到的会是一帧的中间。
- 覆盖：复位期间从口不握手 / UART 发送线保持空闲高电平，释放后控制/状态寄存器默认值（结果字
  `RESULT_GATE/EDGE/PHASE` 不复位、`RESULT_SEQ` 复位为 0）；`GATE_TARGET` 字节选通（AXI 版额外
  测写数据通道先到）；测量启动的 `busy` / `resultValid` / 中断时序与
  `gateCnt` / `edgeCnt` / `phaseCnt` 结果校验；`IRQ_STATUS` W1C 与只读寄存器写忽略；第二次更短
  闸门测量；结果只保留最新一条与 `LOST_COUNT`；`CTRL.clear` 复位结果区与序号；中断使能门控；
  目标闸门在启动拍锁存；busy 期间重复 start 被忽略；片内源（用 `generate_clock` 产生的
  640ns/160ns 理想时钟代替 MMCM 输出）与外部输入（400ns/120ns）切换；busy 期间 `CTRL.clear`
  当拍生效而在途测量继续跑完；`CTRL.forceStop` 中止源无边沿、永远完不成的测量（busy 清零、无
  结果、结果区不变），随后切到片内源重新测量成功；第二次复位回到默认值（结果字除外：
  `RESULT_GATE/EDGE/PHASE` 保留原值、`RESULT_SEQ` 复位为 0）。
- 理想信号源直接用 `generate_clock(port.sig, period, offset)`：第三个参数是**起始延时**，两路之间
  的延时差就是相位差；不要为周期信号另写方波 helper。带上误差容限的判据用 `verilator_utils::approx`
  表达（与 `test/Controller.cpp` 的闸门/边沿/相位容限同一套写法）。
- 改 `Axi*.scala` / `ControlRegs.scala` / `DigitalPhaseMeterTop.scala` 时必须跑 `xmake test -v`，
  并把新寄存器纳入这个用例（读回、字节选通、复位默认值——结果字按「不复位」语义检查——以及
  「配置真的改变了测量结果」）。

该目标不需要逐目标 Verilator 豁免：`test/xmake.lua` 只全局关掉 `SYMRSVDWORD`（顶层端口名
`interrupt`，理由见上文「测试目标的注册方式」），其余按 Verilator 默认告警集编译。

## 验证取向：把被测模块当仪表，而不是复刻它的时序

本项目的测试约定是**黑盒精度验证**：用 `verilator_utils::approx` 把测量结果与理论值对比，检查偏差是否落在容限内，而不逐周期建模内部状态机。

- 容限写成"物理量 + 余量"的形式，并在注释里说明余量的来源（握手多等一个信号周期、窗口边界少算/多算一个沿、每个参考周期的量化下界……）。
- 用 doctest 的 `GENERATE` 扫描频率与相位等参数，覆盖多个工作点。
- 闸门时间取足够长（本项目 2000 个低速周期，约 40µs，覆盖数十到上千个信号周期），让量化误差在长时间窗内相互抵消。
- 被测信号必须是**自由运行的周期信号**：控制器在等待停止时需要被测信号的下一个上升沿，一次性脉冲会丢失并挂住握手。
- 具体的观测量定义、理论公式与容限推导见 `dpm-measurement-model`，写断言前先读它。

## 交付前

格式化与静态检查的完整流程见 `dpm-pre-delivery-check`：C++ 侧用 `clang-format` 与 `clang-tidy`（`checks` 与 `NOLINT` 约定按仓库配置），并用 `xmake test -v` 做全量回归。
