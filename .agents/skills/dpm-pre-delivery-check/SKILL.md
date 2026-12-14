---
name: dpm-pre-delivery-check
description: 'Use when: 在 DigitalPhaseMeter 中完成一处修改、准备提交或向用户报告结果之前，需要跑格式化、静态检查与回归测试。覆盖 C++（clang-format / clang-tidy）、Scala（scalafmt / Scalafix / 编译器 lint）与全量测试的检查命令、编译数据库的重新生成、交付范围的确认，以及验证结果的报告要求。'
argument-hint: '本次要交付的改动'
---

# 交付前检查

## 适用场景

- 改完 RTL 或测试，准备提交、交付或向用户汇报。
- 需要判断"跑哪些检查才算数"。

各步骤按顺序执行，任何一步不通过都不要进入下一步。

本仓库的 `.clang-format` / `.clang-tidy` / `.clangd` 与 `verilator_utils` 仓库中的同名配置完全一致，C++ 层面的检查约定可以对照 `~/verilator_utils/.agents/skills/verilator-utils-pre-delivery-check/SKILL.md`（该目录不被自动加载，需按路径直接读取）。

## 1. 格式化

| 语言 | 命令 |
| --- | --- |
| C++ | `clang-format -i <改动的 .cpp>`（配置 `.clang-format`，`ColumnLimit = 130`、4 空格缩进） |
| Scala | `scalafmt`（就地格式化）；`scalafmt --test` 只检查、不改文件 |

格式化范围包括 `src/**/*.scala` 与 Mill 构建定义 `build.mill`（两者都用 Scala 3，`.scalafmt.conf` 的 `runner.dialect = scala3`）；`build/`、`target/`、`out/` 等构建缓存/产物目录不参与格式检查。`scalafmt --test` 只检查不改文件，是提交前的最低要求；就地修复用 `scalafmt`。

## 2. 静态检查

C++ 用 clang-tidy，Scala 用 Scalafix + 编译器 lint；两侧的「误报」都只允许按精确抑制处理。

### C++：clang-tidy

配置在 `.clang-tidy`（`clang-analyzer-*`、`modernize-*`、`google-*`、`readability-*`、`cert-*`、`concurrency-*`、`bugprone-*`、`cppcoreguidelines-*` 等，含项目自定的若干关闭项）：

```bash
clang-tidy -p .vscode --config-file=.clang-tidy test/Controller.cpp
```

- `-p .vscode` 指向编译数据库 `.vscode/compile_commands.json`；它由 xmake 生成，需要重新生成时：

  ```bash
  xmake project -k compile_commands --lsp=clangd .vscode
  ```

- **标准是 0 warning**。新增告警要么改代码，要么在确实属于工具误报时按下一条处理。

#### 误报的处理约定

确认是误报时用行内 `NOLINT(<check>)` 精确抑制，并写清原因，不要整段关闭检查。当前的既有例子：`REQUIRE` 失败会终止用例，其后对 `std::optional` 的访问是安全的，但 clang-tidy 仍会报 `bugprone-unchecked-optional-access`：

```cpp
REQUIRE(after_reset.has_value());
// REQUIRE失败会终止当前用例，因此此处访问是安全的
const auto& result{after_reset.value()};  // NOLINT(bugprone-unchecked-optional-access)
```

当前代码里已按下述方式处理过这类告警，改动时不要重新引入：先判断后执行的循环用普通 `while` 而不是 `do-while`（`cppcoreguidelines-avoid-do-while`）；浮点转整用 `std::lround`（`bugprone-incorrect-roundings`）。

顶层测试（`test/DigitalPhaseMeterTop.cpp` / `test/DigitalPhaseMeterTop.cppm`）会包含 Verilator 生成的 `<Name>Verilator.h`，中断端口名是生成器给出的 `__SYM__interrupt`（对应 `-Wno-SYMRSVDWORD`）。clang-tidy 的 `cert-dcl37-c` 会把这个**生成代码里的保留标识符**报成 compiler error；这两个文件加 `--extra-arg=-Wno-reserved-identifier` 再跑，不要修改生成代码，也不要关掉其他检查。

### Scala：Scalafix + 编译器 lint

工具链分两层：Mill 的 Scalafix 插件（`com.goyeau::mill-scalafix`，规则与配置在 `.scalafix.conf`）负责语义级 lint 与自动修复；编译器 lint 由 `build.mill` 的 `scalacOptions` 打开。检查入口是构建系统的两个任务，标准都是 0 warning：

```bash
./mill fix --check                     # 只跑 Scalafix 规则检查
./mill compile                         # 只跑编译器 lint（-Werror 让告警变成构建失败）
```

自动修复与格式化（就地改文件，改完重新跑 `fix --check` 与 `compile`）：

```bash
./mill fix                             # 导入排序、删除未使用导入等可自动修的规则
scalafmt                               # 格式化；scalafmt --test 只检查不改文件
```

- **Scalafix 规则**（`.scalafix.conf`）：`OrganizeImports`（`targetDialect = Scala3`，通配导入输出 `*` 而不是 Scala 2 的 `_`、重命名输出 `as`；按 `groups` 分组排序；Scala 3 的 semanticdb 不提供足够信息让 `removeUnused = true` 安全运行，未使用导入交给编译器 `-Wunused:imports` 拦截）、`DisableSyntax`（禁 `var` / `throw` / `null` / `while` / `return` / `finalize` / XML）、`NoAutoTupling`、`NoValInForComprehension`、`LeakingImplicitClassVal`。
- **编译器规则**（`build.mill` 的 `scalacOptions`）：`-Wunused:imports,privates,locals,patvars,implicits,explicits`、`-Werror`，配合 `-deprecation` / `-feature`。硬件描述代码里的 `var` / `while` / `return` 要么不可综合、要么容易写出与预期不符的时序，统一用 Chisel 的 `Reg` / `Wire` / `require` 等价写法替代。
- **有意关闭 / 不启用的检查，不要加回来**：
  - 不加 Scala 2 时代的 lint 选项：Scala 3.10 已移除 `-Xlint`、`-Wdead-code`、`-Xcheckinit` 与 `-Ymacro-annotations`，这些选项会被编译器当作 bad option 忽略，在 `-Werror` 下直接导致编译失败。Chisel 匿名 `Bundle`/反射调用由 `-language:reflectiveCalls` 放行。
  - 不启用 `-Wsafe-init`：它是 Scala 3 里替代 `-Xcheckinit` 的静态初始化检查，但会把 Chisel `Module` 的构造模式大量误报成「未初始化对象」，本仓库每个模块都会告警。
  - 不启用 `-Wvalue-discard` 与 `-Wnonunit-statement`：Chisel 的 `when(...)` 返回 `WhenContext` 且几乎总在语句位置，这两条会把所有条件赋值误报成 unused value。
  - 保留 `-Wconf:msg=Internal error in extracting SemanticDB:s`：`./mill fix` 的 SemanticDB 编译复用 `scalacOptions`，而 Mill 1.4.1 只从该编译里剔除 `-Xfatal-warnings`、未剔除 Scala 3 中等价的 `-Werror`；Scala 3.10.1 的 SemanticDB 提取器在 Chisel 插件生成的匿名 `Bundle` 细化类型上会发工具内部告警，缺了这条会让 `./mill fix` 失败。它按消息精确匹配，普通 `compile` 不跑 SemanticDB 提取，其余告警仍由 `-Werror` 拦截；升级 Mill/Scala 后确认上游已修复时，可重新验证 `./mill fix` 再移除。
- **误报的处理约定**：确属误报时用行内 `// scalafix:off <Rule>` / `// scalafix:on <Rule>` 精确抑制并写清原因；编译器告警用 `@nowarn` 精确抑制，不要整体关闭规则或检查项。本仓库当前除上面的 SemanticDB 工具告警外没有需要抑制的告警。
- **覆盖范围**：Scalafix 只作用于 `src`（Mill 模块源码，Scala 3）。`build.mill` 是 Mill 构建定义（也用 Scala 3，由 Mill 自己编译），不在 Scalafix 规则范围内，其编译错误与格式问题要单独处理。
- 当前代码里已按下述方式处理过这类告警，改动时不要重新引入：5 处未使用 import 已删除，导入分组顺序统一交给 `OrganizeImports` 维护；`CdcToggleHandShake.Sender.send` 改成显式空参列表的 `def send(): Unit`（原 nullary-unit 写法容易被误当纯函数调用）；`EdgeDetector` 对 `Enumeration` 的 match 补 `case _` 覆盖 `both`（`Type` 不是 sealed 类型，行为不变）。

## 3. 回归测试

按改动范围选择回归入口，改了 AXI4 接口或顶层就要把 Verilator 全量（含顶层用例）跑齐：

```bash
xmake test -v              # Verilator：测量通路、复位同步与顶层 IP 的 AXI 寄存器通路
sim/run_handoff_tb.sh      # xsim：真实 MMCM 联调（SystemVerilog 激励，详见 dpm-vivado-ip）
```

- `xmake test` / `xmake run` 构建 `<Name>Verilator` 目标时会自动调用生成入口（`./mill emit <Name>`，
  见 `script/rule.lua` 的 `mill.verilator.shared`）：改完 RTL 不需要手工先跑 `./mill emit`；为 xsim /
  Vivado 准备产物时仍按各自入口生成（`sim/run_handoff_tb.sh` 自带生成入口，Vivado 流程需要先手工跑
  `./mill emit DigitalPhaseMeterTop MmcmDrpController`）。
- 当前共 14 个 Verilator 测试目标：`ClockDivider`、`Controller`、`DigitalPhaseMeterTop`、`DigitalPhaseMeterTopA`、
  `DspCounter`、`DspCounterA`、`EdgeDetector`、`MmcmDrpController`、`PhaseMeter`、`PhaseMeterA`、`ResetSynchronizer`、
  `UartRx`、`UartSlave`、`UartTx`。改了
  `Axi*.scala`、`ControlRegs.scala`、`DigitalPhaseMeterTop.scala`、`Utils.scala`（`Config` /
  `Platform`）或 `ResetSynchronizer.scala` 时，**必须**跑 `xmake test -v`（含 `DigitalPhaseMeterTop` /
  `DigitalPhaseMeterTopA` 顶层用例）：这些通路只有经过传输从口与寄存器堆的顶层用例覆盖得到，并把新寄存器
  纳入公共用例（`test/DigitalPhaseMeterTop.cppm`）。两个顶层目标验证的是同一份测量/控制逻辑的两种实现：
  FPGA 版走 AXI4-Lite 从口（同步复位），ASIC 版走 UART 从口（异步复位），用例本体共用；ASIC 侧其余
  `cfg.platform` 差异由 `DspCounterA` / `PhaseMeterA` 覆盖。改了平台相关逻辑
  （`Config` / `ResetSynchronizer` / `DspCounter` / `PhaseMeter`）时，FPGA 与 ASIC 变体的目标都要跑。
- 只改了测量通路（`Controller` / `PhaseMeter` / `EdgeDetector` / `DspCounter`）时，
  直接跑 `xmake test -v` 即可（构建测试目标时会自动生成产物）；但顶层的端口或行为变了也要把顶层用例跑齐。
- 改了 MMCM 寄存器编码（`MmcmDrpController` / `ps/include/dpm_regs.h`）或片内源联调通路时，
  还要跑 `sim/run_handoff_tb.sh`。
- 改了 `vivado/` 下的脚本、约束或 `vivado/rtl/dpm_mmcm_src.v` 时，至少重新执行对应阶段并确认
  没有 ERROR / CRITICAL WARNING；官方入口是 `uv run dpm-vivado-flow`（`--force` 强制全量）。
  它按内容哈希判断复用，改了 BD 源文件会触发全量重建；只手工跑综合/实现会复用旧 IP/旧 BD。
  交付目标是「全流程日志 0 Warnings / 0 Critical Warnings / 0 Errors」+ 实现 methodology 报告
  `Checks found: 0`（见 `dpm-vivado-flow` 输出的 `METHODOLOGY_*` 与 `runme.log` 计数）。
- 改了 `vivado/flow/` 的 Python/Tcl 时，还要跑：
  `uv run pytest vivado/flow/tests -v`、`uv run black --check vivado/flow`、
  `uv run isort --check-only vivado/flow`、`uv run mypy -n "$(nproc)" vivado/flow`，
  并至少做一次 warm 复用 + 一次 `--force` 全量验证。
- 改了 `asic/flow/` 的 Python（阶段编排、PDK 派生逻辑）时，还要跑：
  `uv run pytest asic/flow/tests -v`、`uv run black --check asic/flow`、
  `uv run isort --check-only asic/flow`、`uv run mypy -n "$(nproc)" asic/flow`；入口改动至少用 `uv run dpm-asic-flow gds`（或其它代价小的
  阶段）做一次真实调用，确认 console script、仓库根识别与 `DPM_PDK` 导出都正常。

- **每个平台的每个模块只有一份产物**：FPGA 在 `build/chisel/<Name>/`、ASIC 变体在
  `build/chisel/<Name>A/`（见 `dpm-chisel-rtl`）。同一平台内 Verilator、xsim 与 Vivado 消费的是
  同一份 RTL（复位同步是纯 RTL 的 `ResetSynchronizer`，没有 XPM 原语），因此各流水线可以按任意顺序
  交替跑。**新增厂商原语前先确认 Verilator 与 xsim 两侧都有它的仿真模型**，否则「一份产物」的前提
  就不成立。`xmake test` 会在构建测试目标时自动调用生成入口（只生成被构建的 Verilator 目标对应的
  模块），因此改了 RTL 直接跑测试即可；xsim / Vivado 侧仍按各自入口生成。

- 必须是**全量**：只跑单个目标或用例（`xmake run <Name> ...`）不能作为回归证据，它只用于定位问题。
- 运行参数（本项目为 `+verilator+rand+reset+2` 与 `-fc`）同时登记在 `test/xmake.lua` 的 target 级 `set_runargs` 与用例级 `add_tests` 的 `runargs` 里，`xmake run` 与 `xmake test` 都会带上。回归证据仍要用 `xmake test`（它会先构建目标并跑全部目标与用例）；`xmake run` 只用于定位单个目标或用例。
- 改动过 RTL 时直接跑测试即可（`xmake test` 构建目标时会自动生成，见 `script/rule.lua` 的 `mill.verilator.shared`）；只改了测试代码则不需要重新生成。
- `xmake test -v` 的通过判据是末尾的 `100% tests passed`；MMCM 联调的通过判据是日志里
  `HANDOFF_SUMMARY ... fails=0` 且 `HANDOFF_MEAS` 行数 = 2×点数（xsim 的退出码不足以判定，
  `$fatal` 也可能返回 0）。
- 报告里写明实际跑的目标、用例数与断言数（doctest 结尾会打印 `test cases / assertions / Status`）。

### Python（`host/` 上位机、`spec/` 校验脚本、`ps/` 工具与 `asic/flow`、`vivado/flow`）

环境由 **uv** 管理（`uv.lock` + `.venv`），不要手工 `pip install`；测试是 **pytest** 原生写法：

```bash
uv run pytest -q                       # 全量（testpaths = host/tests，仓库根或 host/ 下都能跑）
uv run mypy -n "$(nproc)"              # 全仓库 Python strict 类型检查（files/mypy_path 见 pyproject [tool.mypy]）
uv run black --check host/ spec/ ps/ asic/flow vivado/flow   # 全部 Python 脚本（行宽 140 来自 pyproject 的 [tool.black]）
uv run isort --check-only host/ spec/ ps/ asic/flow vivado/flow  # 导入顺序（profile/行宽来自 pyproject 的 [tool.isort]）
uv run python spec/selftest_spec.py    # 文档 ↔ 头文件 ↔ 金标准的一致性自检
uv run python host/tools/gui_smoke.py  # 改了 GUI 时跑：连接/测量/扫描 + 截图（QT_QPA_PLATFORM=offscreen 可无头）
```

- 格式化的范围是**整个 Python 脚本树**（`host/`、`spec/`、`ps/tests`、`ps/tools`、`asic/flow/dpm_asic_flow`、`asic/flow/tests`、`vivado/flow/dpm_vivado_flow`、`vivado/flow/tests`），不是只格式化改动的文件：`pyproject.toml` 里已配好 `[tool.black] line-length = 140` 与 `[tool.isort] profile = "black"`，两条命令不必带额外参数。这棵树应始终保持干净；提交前尽量把纯格式化改动与功能改动分开。
- 静态类型检查标准是 **mypy strict 0 error**：配置在 `pyproject.toml` 的 `[tool.mypy]`（`strict = true`、`explicit_package_bases = true`，`mypy_path` 显式映射 `host`、`asic/flow`、`vivado/flow`、`ps/tests` 四个包根，`files` 覆盖全部 Python 树），并行数由命令行 `-n "$(nproc)"` 指定，缓存目录 `.mypy_cache/` 已忽略。三个本地包（`dpm_host`、`dpm_asic_flow`、`dpm_vivado_flow`）带 `py.typed`，无存根依赖的第三方包（当前为 `pyserial`）通过根 `pyproject.toml` dev 组的存根包（`types-pyserial`）声明，`PySide6` / `klayout` 自带 `py.typed`；新增依赖时按同样方式保证类型可解析，不要手工 `pip install`。跨包根的测试模块不要重名（mypy 按 `mypy_path` 计算模块名，重名会报 Duplicate module）。确属工具误报才用精确 `# type: ignore[code]` 并写中文原因，不要整体放宽检查。
- **C 源码不做整体格式化**：`ps/**/*.c|h` 的风格与仓库根 `.clang-format` 并不完全一致，整体重排会
  淹没功能改动；只要求新增/改动处与周围风格一致，且交叉编译在 `-Wall -Wextra -Werror` 下零警告。

改了 C 服务端（`ps/`）还要重建验证台并跑端到端：

```bash
bash ps/build.sh && cmake --build ps/build/cmake -j8
ctest --test-dir ps/build/cmake --output-on-failure
bash ps/tools/onboard_accept_sim.sh                # 离线验收演练（C 验证台，80 点扫描）
```

改了固件命令处理的时间/超时口径时，另外确认：`DPM_WAIT_TIMEOUT_MS` 是**毫秒**界
（`50ms + 4 × 闸门时间（秒）`，协议约定见 `docs/ps-protocol.md` §3.0），`DPM_WAIT_POLL_LIMIT`
是**慢时钟周期**界，两者不要混用；`ps/tests/test_proto.c::test_wait_budget` 与
`ps/tests/test_server_selftest.py::test_long_gate_bounded_wait` 钉住这两条。

## 4. 交付范围

```bash
git diff --check      # 行尾空白等
git status --short    # 确认没有把不该提交的东西带进来
```

- 逐项确认 `git status --short` 里的文件都是本次改动**有意**产生的；哪些目录属于构建产物、不要提交，见仓库根目录 `AGENTS.md` 的"修改边界"。
- 特别注意仓库根目录有没有散落生成的 `.sv` / `filelist.f`：生成入口的产物固定落在 `build/chisel/<Name>/`，出现散落文件说明生成调用方式（模块名/参数）不对，这次生成不能作为依据（见 `dpm-chisel-rtl`）。

## 5. 报告

按仓库根目录 `AGENTS.md` 的"基本约定"报告（注明实际运行的目标与配置、区分已验证与未验证），另外：

- 报告里给出本次实际跑的目标、用例数与断言数（doctest 结尾会打印 `test cases / assertions / Status`）。
- 发现 skill 与项目/环境实际行为不一致时，在报告里指出，并把结论补回对应 skill。
