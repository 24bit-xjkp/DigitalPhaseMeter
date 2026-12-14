"""`dpm-asic-flow` 命令行入口：DigitalPhaseMeter 的 675MHz ASIC 流程（sky130 HD 顶层 + PhaseMeter HS 硬宏）。

用法::

    uv run dpm-asic-flow                 # 综合 + floorplan + place + CTS + route + GDS
    uv run dpm-asic-flow synth           # 只跑综合
    uv run dpm-asic-flow floorplan       # 从综合网表开始，floorplan + 左右两边 IO + tapcell + PDN
    uv run dpm-asic-flow place
    uv run dpm-asic-flow cts
    uv run dpm-asic-flow route-opt       # 全局布线 + GRT 寄生修复 + 预布线天线修复
    uv run dpm-asic-flow route           # 详细布线 + antenna 后 hold 修复 + 填充 + 最终报告
    uv run dpm-asic-flow gds             # 从 final.def 导出 GDS（需要 KLayout Python 模块）

流程固定把 PhaseMeter 做成 sky130 HS 硬宏：PhaseMeter 先用 ``./mill emit PhaseMeterA`` +
``asic/synth/synth_macro.ys`` 单独综合，再在 ``asic/openroad/macro/`` 里按 HS 的
unit site/轨道完成 floorplan、CTS、布线与 DRC；顶层 HD 网表把 PhaseMeter 当
blackbox，只读宏的 LEF 抽象与接口 Liberty 模型。宏和顶层各自用自己的行/轨道网格，
两个 block 的详细布线、DRC 与天线都收敛；宏内部时序在宏自己的流程里按
``DPM_DSP_FREQ_MHZ`` 签核（默认 675MHz / 0.25ns uncertainty）。

``--padframe`` 在 675MHz 宏流程外面再套一层四边 pad 环：11 个 OVTV2 信号 pad +
3.3V HVC / 1.8V LVC / 共用 VSS 三个电源 pad，顶层是 Chisel 生成的
``DigitalPhaseMeterPadFrame``（``./mill emit DigitalPhaseMeterPadFrame``）。
padframe 和 core 由 ``synth_padframe.ys`` 一起综合；宏由 RTLMP 摆进 padframe 的
core，电源经 macro PDN grid 接到 ``VDDC``/``VSS``。细节见 ``asic/README.md``。

工艺库、利用率、布局密度、SDC 与 PnR 调优项见 ``uv run dpm-asic-flow --help``；
默认值由 :class:`argparse.ArgumentDefaultsHelpFormatter` 打印。开关项统一用
``--foo`` / ``--no-foo`` 成对给出（例如 ``--virtual-cts`` / ``--no-virtual-cts``）。

所有选项都会转成 ``DPM_*`` 环境变量，单独跑某个 Tcl 阶段时也可以直接 export。
优先级：显式命令行参数 > 环境变量 > 内置默认值。

dspClock 的目标频率由环境变量 ``DPM_DSP_FREQ_MHZ`` 决定（默认 675MHz）；Yosys 宏综合的
ABC 目标与 OpenROAD 的 SDC 都读同一个变量。只跑 OpenROAD 阶段时记得 export 与综合时
相同的值，例如降到 300MHz：

    DPM_DSP_FREQ_MHZ=300 uv run dpm-asic-flow all

PnR 调优默认开启：布局阶段 2 次 anneal resynth、virtual CTS（skew 上限 0.05）、
GRT critical nets 20%、``repair_timing -setup_margin 1.0 -hold_margin 0.05`` 与
gate cloning，resynth 搜索 200 次；宏 block 也复用同一组布局 resynth 参数。
需要回到未调优配置时，用对应的 ``--no-*`` 或零值逐项关闭
（例如 ``--no-virtual-cts --place-resynth-iters 0``）。

宏 block 另有三个独立旋钮（``--macro-utilization`` / ``--macro-density`` /
``--macro-abc-target-scale``）：宏单独综合、单独布局，它的利用率与 ABC 目标
和整片流程无关。具体调优结论见 ``asic/README.md`` 的“PnR 调优开关与 PPA 扫描”。

默认综合会先搜索/复用硬宏与顶层 HD 的 ABC 脚本：硬宏缓存位于
``build/asic/abc_search/cache.json``，顶层缓存位于
``build/asic/abc_search_top/cache.json``；超参数和评估上下文一致时跳过搜索
并报告。``--force-abc-search`` / ``--force-top-abc-search`` 强制重搜，
``--no-abc-search`` / ``--no-top-abc-search`` 回到标准 ``abc``；显式
``--abc-pass``/``--abc-script`` 或 ``--top-abc-pass``/``--top-abc-script``
（及对应环境变量）会覆盖自动搜索。搜索超参数用 ``--abc-search-*`` 选项或
``DPM_ABC_SEARCH_*`` / ``DPM_TOP_ABC_SEARCH_*`` 环境变量调整；顶层搜索固定
按综合面积评估。

本入口只负责按阶段调用现有工具，不重新实现综合/布局算法；每个阶段的日志写到
``build/asic/`` 下，便于和 OpenROAD 的数据库一起检查。
"""

from __future__ import annotations

import argparse
import importlib.util
import math
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from .abc_search import SCRIPT_FILENAME, TOP_SEARCH_DIRNAME, SearchConfig, ensure_search_result
from .paths import CORNERS, DEFAULT_PDK, STAGES, RepoPaths, find_repo_root
from .prepare_pdk import prepare_many, prepare_padframe_io

# dspClock 的默认目标频率（MHz）；可用环境变量 DPM_DSP_FREQ_MHZ 覆盖。
# 现流程固定 675MHz 宏实现，默认 setup uncertainty 0.25ns。
DEFAULT_DSP_FREQ_MHZ = 675.0
DEFAULT_CLOCK_UNCERTAINTY_NS = 0.25

# PhaseMeter 的模块名，同时也是 macro LEF、Liberty cell 与顶层 blackbox
# 实例的 master 名。
PHASE_METER_MACRO = "PhaseMeter"

RESYNTH_MODES = ("plain", "anneal", "genetic")


def _env_text(name: str, default: str) -> str:
    """读取环境变量；未设置或为空字符串时返回默认值。"""
    return os.environ.get(name, "").strip() or default


def _env_int(name: str, default: int) -> int:
    text = _env_text(name, "")
    if not text:
        return default
    assert text.lstrip("+-").isdigit(), f"{name} 必须是整数，收到 {text!r}"
    return int(text)


def _env_float(name: str, default: float | None) -> float | None:
    text = _env_text(name, "")
    if not text:
        return default
    try:
        return float(text)
    except ValueError:
        raise AssertionError(f"{name} 必须是浮点数，收到 {text!r}") from None


def _env_bool(name: str, default: bool) -> bool:
    text = _env_text(name, "")
    if not text:
        return default
    assert text in ("0", "1"), f"{name} 必须是 0 或 1，收到 {text!r}"
    return text == "1"


def _env_path(name: str, default: str | Path) -> Path:
    return Path(_env_text(name, str(default))).expanduser()


def _env_path_list(name: str) -> list[Path]:
    text = _env_text(name, "")
    if not text:
        return []
    return [Path(part).expanduser() for part in text.split(os.pathsep) if part.strip()]


def read_dsp_freq_mhz() -> float:
    """从环境变量 ``DPM_DSP_FREQ_MHZ`` 读取 dspClock 频率，未设置时用默认值。"""
    text = os.environ.get("DPM_DSP_FREQ_MHZ", "").strip()
    if not text:
        return DEFAULT_DSP_FREQ_MHZ
    try:
        freq_mhz = float(text)
    except ValueError:
        raise AssertionError(f"DPM_DSP_FREQ_MHZ 必须是数字（单位 MHz），收到 {text!r}") from None
    assert math.isfinite(freq_mhz) and freq_mhz > 0.0, f"DPM_DSP_FREQ_MHZ 必须是正数（单位 MHz），收到 {text!r}"
    return freq_mhz


def log(message: str) -> None:
    print(f"==> {message}", flush=True)


def need_tool(name: str) -> None:
    if shutil.which(name) is None:
        raise SystemExit(f"缺少工具：{name}")


def need_file(path: Path) -> None:
    if not path.is_file():
        raise SystemExit(f"缺少 {path}，请先运行前一个阶段（uv run dpm-asic-flow <stage>）")


def stream(command: list[str], cwd: Path, log_path: Path | None = None) -> None:
    """在 ``cwd`` 下执行命令，同时把输出写到终端和 ``log_path``。"""
    printable = " ".join(str(part) for part in command)
    print(f"+ {printable}", flush=True)

    stream_out = None
    if log_path is not None:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        stream_out = log_path.open("w", encoding="utf-8")

    returncode = 1
    try:
        process = subprocess.Popen(
            command,
            cwd=cwd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            env=os.environ,
        )
        assert process.stdout is not None
        for line in process.stdout:
            sys.stdout.write(line)
            sys.stdout.flush()
            if stream_out is not None:
                stream_out.write(line)
                stream_out.flush()
        returncode = process.wait()
    finally:
        if stream_out is not None:
            stream_out.close()

    if returncode != 0:
        raise SystemExit(f"命令失败（退出码 {returncode}）：{printable}")


def openroad(paths: RepoPaths, script: str, log_path: Path) -> None:
    stream(
        ["openroad", "-no_init", "-exit", str(paths.openroad_script_dir / script)],
        paths.root,
        log_path,
    )


def write_synth_filelist(paths: RepoPaths) -> Path:
    """把 Chisel filelist 过滤成 ``build/asic/synth/filelist.f``。

    去掉 ``verification/`` 下的断言，并写成相对 ``filelist.f`` 所在目录的路径；
    synth.ys 用 ``read_slang -F`` 读取，Yosys 会按该文件位置解析这些路径。
    """
    top_dir = paths.pad_frame_rtl_dir if padframe_mode() else paths.rtl_dir
    top_filelist = top_dir / "filelist.f"
    if not top_filelist.is_file():
        raise SystemExit(f"找不到 {top_filelist}")
    paths.synth_dir.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    for line in top_filelist.read_text(encoding="utf-8").splitlines():
        name = line.strip()
        if not name or name.startswith("verification/"):
            continue
        relative = os.path.relpath(top_dir / name, paths.synth_dir)
        lines.append(Path(relative).as_posix())
    path = paths.synth_dir / "filelist.f"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def padframe_mode() -> bool:
    """当前进程是否处于 padframe 模式（由 `--padframe` 导出）。"""
    return os.environ.get("DPM_PADFRAME", "").strip() == "1"


def write_macro_filelist(paths: RepoPaths) -> Path:
    """把 PhaseMeterA 的 Chisel filelist 过滤成 ``build/asic/synth/filelist_macro.f``。

    与顶层 filelist 一样去掉 ``verification/`` 断言，路径相对 filelist 所在目录。
    """
    top_dir = paths.phase_meter_rtl_dir
    filelist = top_dir / "filelist.f"
    if not filelist.is_file():
        raise SystemExit(f"找不到 {filelist}")
    lines: list[str] = []
    for line in filelist.read_text(encoding="utf-8").splitlines():
        name = line.strip()
        if not name or name.startswith("verification/"):
            continue
        relative = os.path.relpath(top_dir / name, paths.synth_dir)
        lines.append(Path(relative).as_posix())
    path = paths.synth_dir / "filelist_macro.f"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def run_macro_synth(paths: RepoPaths) -> None:
    """综合 PhaseMeter 硬宏（HS 库），输出 build/asic/macro/phase_meter_synth.v。"""
    log("Yosys 综合 PhaseMeter 硬宏（sky130 HS）")
    stream(
        [
            "yosys",
            "-l",
            str(paths.macro_dir / "yosys_macro.log"),
            "-s",
            str(paths.synth_script_dir / "synth_macro.ys"),
        ],
        paths.root,
    )
    need_file(paths.macro_dir / "phase_meter_synth.v")


def rewrite_macro_instance(netlist: Path) -> None:
    """把顶层网表里 PhaseMeter 的保留层次模块名改写成 ``PhaseMeter``。

    ``read_slang --best-effort-hierarchy`` 会把 PhaseMeter 模块命名成
    ``PhaseMeter$DigitalPhaseMeterTop.controller.phaseMeter``，``blackbox`` 之后
    实例仍然引用这个长名字；OpenROAD 需要它和 macro LEF 的 MACRO 名一致。
    """
    text = netlist.read_text(encoding="utf-8")
    pattern = re.compile(r"\\" + re.escape(PHASE_METER_MACRO) + r"\$[^\s]+")
    updated, count = pattern.subn(PHASE_METER_MACRO, text)
    assert count == 1, f"顶层网表里应当恰好有一个 {PHASE_METER_MACRO} blackbox 实例，实际替换 {count} 处"
    netlist.write_text(updated, encoding="utf-8")


def build_macro(paths: RepoPaths, pdk: Path) -> None:
    """构建 PhaseMeter 硬宏：floorplan、布局、CTS、全局布线、详细布线、最终报告、ETM 提取。"""
    need_file(paths.macro_dir / "phase_meter_synth.v")
    log("构建 PhaseMeter 硬宏（HS：floorplan / 布局 / CTS / 全局布线 / 详细布线 / 最终报告 / ETM 提取）")
    for script in (
        "01_floorplan.tcl",
        "02_place.tcl",
        "03_cts.tcl",
        "04_grt.tcl",
        "05_drt.tcl",
        "06_report.tcl",
        "07_etm.tcl",
    ):
        stream(
            ["openroad", "-no_init", "-exit", str(paths.openroad_script_dir / "macro" / script)],
            paths.root,
            paths.macro_dir / f"{Path(script).stem}.log",
        )
    for name in (
        "phase_meter_macro.def",
        "phase_meter_macro.lef",
        "phase_meter_macro.v",
        "phase_meter_macro_ss.lib",
        "phase_meter_macro_tt.lib",
        "phase_meter_macro_ff.lib",
    ):
        need_file(paths.macro_dir / name)
    export_macro_gds(paths, pdk)


def export_macro_gds(paths: RepoPaths, pdk: Path) -> None:
    """用 KLayout 把宏的 DEF + HS 单元 GDS 合并成 phase_meter_macro.gds。"""
    if importlib.util.find_spec("klayout") is None:
        print("==> 跳过宏 GDS：当前 Python 没有 KLayout 的 klayout 包", flush=True)
        return
    log("KLayout：宏 DEF + HS 单元 GDS -> phase_meter_macro.gds")
    stream(
        [
            sys.executable,
            str(paths.openroad_script_dir / "07_gds.py"),
            "--def",
            str(paths.macro_dir / "phase_meter_macro.def"),
            "--output",
            str(paths.macro_dir / "phase_meter_macro.gds"),
            "--tech-lef",
            str(pdk / "libraries" / "sky130_fd_sc_hs" / "latest" / "tech" / "sky130_fd_sc_hs.tlef"),
            "--cells-lef",
            str(paths.build_dir / "sky130_fd_sc_hs_cells.lef"),
            "--cells-dir",
            str(pdk / "libraries" / "sky130_fd_sc_hs" / "latest" / "cells"),
            # pin 金属是版图的一部分（不写会让宏 met3 pin 只剩走线残端，DRC 报
            # 最小面积）；小孔是 pin 与 pin-access 走线围出的，用同层金属填实。
            "--def-pins",
            "--fill-met3-holes",
        ],
        paths.root,
    )


def run_synth(paths: RepoPaths, pdk: Path, freq_mhz: float) -> None:
    if padframe_mode():
        log("生成 SystemVerilog（./mill emit DigitalPhaseMeterPadFrame）")
        stream([str(paths.root / "mill"), "emit", "DigitalPhaseMeterPadFrame"], paths.root)
    else:
        log("生成 SystemVerilog（./mill emit DigitalPhaseMeterTopA）")
        stream([str(paths.root / "mill"), "emit", "DigitalPhaseMeterTopA"], paths.root)
    log("生成 PhaseMeter 宏的 SystemVerilog（./mill emit PhaseMeterA）")
    stream([str(paths.root / "mill"), "emit", "PhaseMeterA"], paths.root)

    # Yosys 用 ss 做时序感知综合；OpenROAD 需要 ss/tt/ff 三个 corner 做 MCMM。
    log(f"准备 PDK 派生文件（{' / '.join(CORNERS)}）")
    prepare_many(CORNERS, pdk=pdk, build_dir=paths.build_dir)

    # ASIC 入口只生成一份异步复位的 DigitalPhaseMeterTop（没有平台分支文件）；
    # verification/ 下的 assert 不参与综合。filelist 写成相对路径，synth.ys 用
    # read_slang -F 按 filelist.f 所在目录解析。
    write_synth_filelist(paths)
    write_macro_filelist(paths)

    # 默认先搜索/复用硬宏 ABC 脚本；缓存命中时只报告，不重新评估候选。
    if os.environ.get("DPM_ABC_AUTO_SEARCH", "0") == "1":
        search_dir_text = os.environ.get("DPM_ABC_SEARCH_DIR", "").strip()
        if search_dir_text:
            search_dir = Path(search_dir_text).expanduser()
            if not search_dir.is_absolute():
                search_dir = paths.root / search_dir
        else:
            search_dir = paths.build_dir / "abc_search"
        search_config = SearchConfig.from_env()
        ensure_search_result(
            paths,
            search_dir,
            search_config,
            force=os.environ.get("DPM_FORCE_ABC_SEARCH", "0") == "1",
            force_hint="--force-abc-search",
        )
        best_script = (search_dir / SCRIPT_FILENAME).resolve()
        os.environ["DPM_ABC_PASS"] = "abc_new"
        os.environ["DPM_ABC_SCRIPT"] = str(best_script)
        log(f"使用 ABC 搜索脚本：{best_script}")
    elif os.environ.get("DPM_ABC_SEARCH", "0") == "1":
        log("检测到显式 ABC pass/脚本覆盖，跳过自动 ABC 脚本搜索")

    # 顶层 HD 逻辑同样先搜索/复用 ABC 脚本；顶层固定按综合面积评估
    # （metric=synth，50MHz 时序余量很大），缓存与硬宏的缓存目录分开。
    if os.environ.get("DPM_TOP_ABC_AUTO_SEARCH", "0") == "1":
        search_dir_text = os.environ.get("DPM_TOP_ABC_SEARCH_DIR", "").strip()
        if search_dir_text:
            top_search_dir = Path(search_dir_text).expanduser()
            if not top_search_dir.is_absolute():
                top_search_dir = paths.root / top_search_dir
        else:
            top_search_dir = paths.build_dir / TOP_SEARCH_DIRNAME
        top_search_config = SearchConfig.from_env("top")
        ensure_search_result(
            paths,
            top_search_dir,
            top_search_config,
            force=os.environ.get("DPM_FORCE_TOP_ABC_SEARCH", "0") == "1",
            force_hint="--force-top-abc-search",
        )
        top_best_script = (top_search_dir / SCRIPT_FILENAME).resolve()
        os.environ["DPM_TOP_ABC_PASS"] = "abc_new"
        os.environ["DPM_TOP_ABC_SCRIPT"] = str(top_best_script)
        log(f"使用顶层 ABC 搜索脚本：{top_best_script}")
    elif os.environ.get("DPM_TOP_ABC_SEARCH", "0") == "1":
        log("检测到显式顶层 ABC pass/脚本覆盖，跳过自动顶层 ABC 脚本搜索")

    run_macro_synth(paths)

    # 顶层用 synth.ys（或 padframe 的 synth_padframe.ys）：PhaseMeter 在
    # map.tcl 里转成 blackbox，其余逻辑按 HD 映射。padframe 与 core 一起读入、
    # 展平、映射；pad 控制脚的 1'b0/1'b1 由 hilomap 映成 conb_1，OpenROAD 的
    # repair_tie_fanout 再拆分。
    synth_script = "synth_padframe.ys" if padframe_mode() else "synth.ys"
    if padframe_mode():
        synth_note = "padframe + core 一起综合，PhaseMeter 用 HS 硬宏（blackbox），pad 控制脚由 hilomap/repair_tie_fanout 处理；"
    else:
        synth_note = "PhaseMeter 用 HS 硬宏（顶层 HD，blackbox）；"
    abc_script = os.environ.get("DPM_ABC_SCRIPT", "").strip()
    abc_pass = os.environ.get("DPM_ABC_PASS", "abc").strip() or "abc"
    abc_note = f"ABC {abc_pass}" + (f"（脚本 {abc_script}）" if abc_script else "（默认脚本）")
    top_abc_pass = os.environ.get("DPM_TOP_ABC_PASS", "abc").strip() or "abc"
    top_abc_script = os.environ.get("DPM_TOP_ABC_SCRIPT", "").strip()
    top_abc_note = f"ABC {top_abc_pass}" + (f"（脚本 {top_abc_script}）" if top_abc_script else "（默认脚本）")
    log("Yosys 综合（read_slang + clockgate + 分模块 ABC；" + synth_note + f"dspClock {freq_mhz:g}MHz）")
    log(f"硬宏映射：{abc_note}")
    log(f"顶层映射：{top_abc_note}")
    stream(
        [
            "yosys",
            "-l",
            str(paths.synth_dir / "yosys.log"),
            "-s",
            str(paths.synth_script_dir / synth_script),
        ],
        paths.root,
    )
    rewrite_macro_instance(paths.synth_dir / "dpm_asic_synth.v")


def run_floorplan(paths: RepoPaths, pdk: Path) -> None:
    need_file(paths.synth_dir / "dpm_asic_synth.v")
    build_macro(paths, pdk)
    if padframe_mode():
        log("OpenROAD floorplan（padframe：四边 pad 环，数字 core 在中间，PhaseMeter HS 硬宏由 RTLMP 摆放）")
    else:
        log(
            f"OpenROAD floorplan（宏利用率 {os.environ.get('DPM_MACRO_TOP_UTILIZATION', '76')}%，"
            f"IO 沿 {os.environ.get('DPM_IO_SIDES', 'left right')} 摆放）"
        )
    openroad(paths, "01_floorplan.tcl", paths.openroad_dir / "01_floorplan.log")
    check_pins_command = [
        sys.executable,
        str(paths.openroad_script_dir / "check_pins.py"),
        str(paths.openroad_dir / "01_floorplan.def"),
    ]
    if padframe_mode():
        check_pins_command.append("--padframe")
    stream(check_pins_command, paths.root)


def run_place(paths: RepoPaths) -> None:
    need_file(paths.openroad_dir / "01_floorplan.odb")
    log("OpenROAD placement")
    openroad(paths, "02_place.tcl", paths.openroad_dir / "02_place.log")


def run_cts(paths: RepoPaths) -> None:
    need_file(paths.openroad_dir / "02_place.odb")
    log("OpenROAD CTS")
    openroad(paths, "03_cts.tcl", paths.openroad_dir / "03_cts.log")


def run_route_opt(paths: RepoPaths) -> None:
    need_file(paths.openroad_dir / "03_cts.odb")
    log("OpenROAD 全局布线 + GRT 寄生修复 + 预布线天线修复")
    openroad(paths, "04_grt.tcl", paths.openroad_dir / "04_grt.log")


def run_route(paths: RepoPaths) -> None:
    need_file(paths.openroad_dir / "04_grt.odb")
    log("OpenROAD 详细布线（antenna 后 hold 修复 + DRT + 填充）")
    openroad(paths, "05_drt.tcl", paths.openroad_dir / "05_drt.log")
    log("OpenROAD 最终 MCMM/功耗/DRC 报告（fresh DB）")
    openroad(paths, "06_report.tcl", paths.openroad_dir / "06_report.log")
    need_file(paths.final_netlist)
    check_pins_command = [
        sys.executable,
        str(paths.openroad_script_dir / "check_pins.py"),
        str(paths.openroad_dir / "final.def"),
    ]
    if padframe_mode():
        check_pins_command.append("--padframe")
    stream(check_pins_command, paths.root)


def run_gds(paths: RepoPaths, pdk: Path) -> None:
    need_file(paths.openroad_dir / "final.def")
    if importlib.util.find_spec("klayout") is None:
        print("==> 跳过 GDS：当前 Python 没有 KLayout 的 klayout 包", flush=True)
        return

    log("KLayout：DEF + PDK 单元 GDS（HD + PhaseMeter 宏）-> dpm_asic.gds")
    # 这里故意用 PDK 里的真实技术 LEF 路径：KLayout 的 LEF/DEF 读取器对指向
    # 技术 LEF 的符号链接解析有偏差，会把 via 定义当成未知名字。
    command = [
        sys.executable,
        str(paths.openroad_script_dir / "07_gds.py"),
        "--def",
        str(paths.openroad_dir / "final.def"),
        "--output",
        str(paths.openroad_dir / "dpm_asic.gds"),
        "--tech-lef",
        str(pdk / "libraries" / "sky130_fd_sc_hd" / "latest" / "tech" / "sky130_fd_sc_hd.tlef"),
        "--cells-lef",
        str(paths.build_dir / "sky130_fd_sc_hd_cells.lef"),
        "--cells-dir",
        str(pdk / "libraries" / "sky130_fd_sc_hd" / "latest" / "cells"),
        "--def-pins",
        "--fill-met3-holes",
    ]
    if padframe_mode():
        io_root = pdk / "libraries" / "sky130_fd_io" / "latest" / "cells"
        # top_power_hvc_wpadv2 的普通 LEF 由 dpm-asic-flow 从 magic LEF 派生到
        # build/asic；其余 IO cell 直接读 PDK 的 LEF。
        io_lefs = {
            "top_gpio_ovtv2": io_root / "top_gpio_ovtv2" / "sky130_fd_io__top_gpio_ovtv2.lef",
            "top_power_hvc_wpadv2": paths.build_dir / "sky130_fd_io__top_power_hvc_wpadv2.lef",
            "top_power_lvc_wpad": io_root / "top_power_lvc_wpad" / "sky130_fd_io__top_power_lvc_wpad.lef",
            "top_ground_hvc_wpad": io_root / "top_ground_hvc_wpad" / "sky130_fd_io__top_ground_hvc_wpad.lef",
        }
        for lef in io_lefs.values():
            command += ["--io-lef", str(lef)]
        # 07_gds.py 的 --cells-dir 约定是“单元目录的父目录”，会 glob
        # <dir>/*/*.gds；IO 库的每个 pad 是一个 leaf cell，因此传 cells 根。
        command += ["--cells-dir", str(io_root)]
        # PDK 的 OVTV2 pad 内部 predriver 自带 m1.3ab，合并 GDS 时修正。
        command.append("--fix-pad-m1-spacing")
    # 顶层 GDS 需要宏的 LEF 抽象与独立生成的宏 GDS；不读 HS 标准单元库。
    command += [
        "--macro-lef",
        str(paths.macro_dir / "phase_meter_macro.lef"),
        "--macro-gds",
        str(paths.macro_dir / "phase_meter_macro.gds"),
    ]
    stream(command, paths.root)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dpm-asic-flow",
        description="DigitalPhaseMeterTop 的 Yosys + OpenROAD ASIC 流程（sky130 HD + HS）",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("stage", nargs="?", default="all", choices=STAGES, help="要运行的阶段")
    parser.add_argument("--repo-root", type=Path, help="仓库根目录；省略时从当前目录或包位置向上查找")
    parser.add_argument("--pdk", type=Path, default=_env_path("DPM_PDK", DEFAULT_PDK), help="skywater-pdk 根目录")
    parser.add_argument(
        "--utilization", type=int, default=_env_int("DPM_UTILIZATION", 60), help="padframe 数字 core 的 floorplan 利用率百分比"
    )
    parser.add_argument(
        "--macro-core-utilization",
        type=int,
        metavar="P",
        default=_env_int("DPM_MACRO_TOP_UTILIZATION", 76),
        help="顶层 core 的 floorplan 利用率百分比",
    )
    parser.add_argument(
        "--place-density", type=float, default=_env_float("DPM_PLACE_DENSITY", 0.60), help="global_placement -density（0..1）"
    )
    parser.add_argument(
        "--macro-utilization",
        type=int,
        metavar="P",
        default=_env_int("DPM_MACRO_UTILIZATION", 60),
        help="PhaseMeter 硬宏 floorplan 利用率百分比（宏 block 自己的 footprint）",
    )
    parser.add_argument(
        "--macro-density",
        type=float,
        default=_env_float("DPM_MACRO_DENSITY", 0.58),
        help="硬宏 global_placement -density（0..1）",
    )
    parser.add_argument(
        "--macro-abc-target-scale",
        type=float,
        metavar="F",
        default=_env_float("DPM_MACRO_ABC_TARGET_SCALE", 1.7),
        help="硬宏 ABC -D 相对 dspClock 周期的倍数（宏在 ABC 前已 dfflibmap，-D 只约束 PI→PO）",
    )
    parser.add_argument(
        "--abc-pass",
        choices=("abc", "abc_new"),
        default=None,
        help="硬宏 ABC pass；显式指定后跳过自动脚本搜索并覆盖搜索结果（默认由搜索决定）",
    )
    parser.add_argument(
        "--abc-script",
        type=Path,
        default=None,
        help="硬宏 ABC 脚本文件；显式指定后跳过自动脚本搜索并覆盖搜索结果",
    )
    parser.add_argument(
        "--abc-search",
        action=argparse.BooleanOptionalAction,
        default=_env_bool("DPM_ABC_SEARCH", True),
        help="默认流程先搜索/复用 ABC 脚本（关闭后回到标准 abc 或显式 --abc-pass/--abc-script）",
    )
    parser.add_argument(
        "--force-abc-search",
        action=argparse.BooleanOptionalAction,
        default=_env_bool("DPM_FORCE_ABC_SEARCH", False),
        help="忽略缓存，强制重新搜索 ABC 脚本",
    )
    parser.add_argument(
        "--abc-search-dir",
        type=Path,
        default=_env_path("DPM_ABC_SEARCH_DIR", "") if _env_text("DPM_ABC_SEARCH_DIR", "") else None,
        help="ABC 搜索缓存目录；默认 build/asic/abc_search",
    )
    parser.add_argument(
        "--abc-search-metric",
        choices=("place", "synth"),
        default=_env_text("DPM_ABC_SEARCH_METRIC", "place"),
        help="ABC 搜索候选评估指标",
    )
    parser.add_argument(
        "--abc-search-iters",
        type=int,
        default=_env_int("DPM_ABC_SEARCH_ITERS", 40),
        help="ABC 搜索退火迭代次数",
    )
    parser.add_argument(
        "--abc-search-seed",
        type=int,
        default=_env_int("DPM_ABC_SEARCH_SEED", 1),
        help="ABC 搜索随机种子",
    )
    parser.add_argument(
        "--abc-search-initial-ops",
        type=int,
        default=_env_int("DPM_ABC_SEARCH_INITIAL_OPS", 3),
        help="ABC 搜索随机种子的操作数",
    )
    parser.add_argument(
        "--abc-search-temperature",
        type=float,
        default=_env_float("DPM_ABC_SEARCH_TEMPERATURE", 0.03),
        help="ABC 搜索退火初始温度",
    )
    parser.add_argument(
        "--abc-search-revert-after",
        type=int,
        default=_env_int("DPM_ABC_SEARCH_REVERT_AFTER", 15),
        help="ABC 搜索连续变差多少次后回退",
    )
    parser.add_argument(
        "--abc-search-max-body",
        type=int,
        default=_env_int("DPM_ABC_SEARCH_MAX_BODY", 30),
        help="ABC 候选脚本最大操作数",
    )
    parser.add_argument(
        "--abc-search-area-weight",
        type=float,
        default=_env_float("DPM_ABC_SEARCH_AREA_WEIGHT", 1e-4),
        help="ABC 搜索目标函数中每 um² 折算的时序价值",
    )
    parser.add_argument(
        "--abc-search-target-wns",
        type=float,
        default=_env_float("DPM_ABC_SEARCH_TARGET_WNS", 0.1),
        help="ABC 搜索目标 ss setup WNS（ns）",
    )
    parser.add_argument(
        "--abc-search-target-penalty",
        type=float,
        default=_env_float("DPM_ABC_SEARCH_TARGET_PENALTY", 2.0),
        help="ABC 搜索低于目标 WNS 时的额外扣分",
    )
    parser.add_argument(
        "--abc-search-timeout",
        type=float,
        default=_env_float("DPM_ABC_SEARCH_TIMEOUT", 180.0),
        help="ABC 搜索单次 Yosys/OpenROAD 评估超时秒数",
    )
    parser.add_argument(
        "--abc-search-candidate-script",
        type=Path,
        action="append",
        default=None,
        metavar="PATH",
        help="额外的 ABC 搜索种子脚本（可重复；覆盖 DPM_ABC_SEARCH_CANDIDATE_SCRIPTS）",
    )
    parser.add_argument(
        "--top-abc-search",
        action=argparse.BooleanOptionalAction,
        default=_env_bool("DPM_TOP_ABC_SEARCH", True),
        help="默认流程先搜索/复用顶层 HD 的 ABC 脚本（固定按综合面积评估）",
    )
    parser.add_argument(
        "--force-top-abc-search",
        action=argparse.BooleanOptionalAction,
        default=_env_bool("DPM_FORCE_TOP_ABC_SEARCH", False),
        help="忽略缓存，强制重新搜索顶层 ABC 脚本",
    )
    parser.add_argument(
        "--top-abc-search-dir",
        type=Path,
        default=_env_path("DPM_TOP_ABC_SEARCH_DIR", "") if _env_text("DPM_TOP_ABC_SEARCH_DIR", "") else None,
        help="顶层 ABC 搜索缓存目录；默认 build/asic/abc_search_top",
    )
    parser.add_argument(
        "--top-abc-pass",
        choices=("abc", "abc_new"),
        default=None,
        help="顶层 HD 逻辑的 ABC pass；显式指定后跳过自动脚本搜索并覆盖搜索结果",
    )
    parser.add_argument(
        "--top-abc-script",
        type=Path,
        default=None,
        help="顶层 HD 的 ABC 脚本文件；显式指定后跳过自动脚本搜索并覆盖搜索结果",
    )
    parser.add_argument(
        "--padframe",
        action=argparse.BooleanOptionalAction,
        default=_env_bool("DPM_PADFRAME", False),
        help=(
            "ASIC 顶层换成 Chisel 生成的 DigitalPhaseMeterPadFrame：11 个 OVTV2 "
            "信号 pad + 3.3V/1.8V/VSS 三个电源 pad，分到 die 的四边，数字核心在中间"
        ),
    )
    parser.add_argument(
        "--sdc",
        type=Path,
        default=None,
        help="OpenROAD 时序约束文件；省略时按 --padframe 选择 dpm_asic.sdc / dpm_asic_padframe.sdc",
    )
    parser.add_argument(
        "--timing-driven-place",
        action=argparse.BooleanOptionalAction,
        default=_env_bool("DPM_TIMING_DRIVEN_PLACE", False),
        help="global_placement -timing_driven（virtual CTS 与布局迭代 resynth 会自动打开）",
    )
    parser.add_argument(
        "--timing-driven-repair",
        action=argparse.BooleanOptionalAction,
        default=_env_bool("DPM_TIMING_DRIVEN_REPAIR", False),
        help="global_placement -timing_driven_repair_timing（隐含 --timing-driven-place）",
    )
    parser.add_argument(
        "--virtual-cts",
        action=argparse.BooleanOptionalAction,
        default=_env_bool("DPM_VIRTUAL_CTS", True),
        help="global_placement -virtual_cts（隐含 --timing-driven-place）",
    )
    parser.add_argument(
        "--virtual-cts-max-skew-fraction",
        type=float,
        metavar="F",
        default=_env_float("DPM_VIRTUAL_CTS_MAX_SKEW", 0.05),
        help="virtual_cts 最大插入延迟占周期比例（0..1）",
    )
    parser.add_argument(
        "--grt-critical-nets",
        type=int,
        metavar="P",
        default=_env_int("DPM_GRT_CRITICAL_NETS", 20),
        help="global_route -critical_nets_percentage（0..100，0 关闭）",
    )
    parser.add_argument(
        "--useful-skew",
        action=argparse.BooleanOptionalAction,
        default=_env_bool("DPM_USEFUL_SKEW", False),
        help="clock_tree_synthesis -useful_skew",
    )
    parser.add_argument(
        "--repair-setup-margin",
        type=float,
        metavar="NS",
        default=_env_float("DPM_REPAIR_SETUP_MARGIN", 1.0),
        help="repair_timing -setup_margin（ns）",
    )
    parser.add_argument(
        "--repair-hold-margin",
        type=float,
        metavar="NS",
        default=_env_float("DPM_REPAIR_HOLD_MARGIN", 0.05),
        help="repair_timing -hold_margin（ns）",
    )
    parser.add_argument(
        "--gate-cloning",
        action=argparse.BooleanOptionalAction,
        default=_env_bool("DPM_GATE_CLONING", True),
        help="允许 repair_timing 做 gate cloning",
    )
    parser.add_argument(
        "--place-resynth-iters",
        type=int,
        metavar="N",
        default=_env_int("DPM_PLACE_RESYNTH_ITERS", 2),
        help="布局阶段在初始全量布局后重复 resynth+增量布局的次数（0 关闭，隐含 --timing-driven-place）",
    )
    parser.add_argument(
        "--place-resynth-mode",
        choices=RESYNTH_MODES,
        default=_env_text("DPM_PLACE_RESYNTH_MODE", "anneal"),
        help="布局迭代 resynth 模式",
    )
    parser.add_argument(
        "--resynth-iters",
        type=int,
        metavar="N",
        default=_env_int("DPM_RESYNTH_ITERS", 200),
        help="每次 resynth 搜索的 ABC 脚本迭代数",
    )
    parser.add_argument(
        "--resynth-initial-ops",
        type=int,
        metavar="N",
        default=_env_int("DPM_RESYNTH_INITIAL_OPS", 3),
        help="初始 ABC 脚本的操作数",
    )
    parser.add_argument(
        "--resynth-revert-after",
        type=int,
        metavar="N",
        default=_env_int("DPM_RESYNTH_REVERT_AFTER", 50),
        help="退火连续变差多少次后回退到当前最优",
    )
    parser.add_argument(
        "--resynth-seed",
        type=int,
        metavar="N",
        default=_env_int("DPM_RESYNTH_SEED", 1),
        help="resynth 搜索随机种子",
    )
    parser.add_argument(
        "--resynth-temp",
        type=float,
        metavar="T",
        default=_env_float("DPM_RESYNTH_TEMP", None),
        help="退火初始温度；不给时用最差端点的 required arrival time",
    )
    parser.add_argument(
        "--resynth-population-size",
        type=int,
        metavar="N",
        default=_env_int("DPM_RESYNTH_POPULATION_SIZE", 8),
        help="遗传算法种群大小",
    )
    parser.add_argument(
        "--threads",
        type=int,
        default=_env_int("DPM_THREADS", 0),
        help="OpenROAD 线程数（0 表示自动）",
    )
    return parser


def apply_options(args: argparse.Namespace, paths: RepoPaths | None = None) -> tuple[Path, float]:
    """把命令行选项转成 ``DPM_*`` 环境变量，返回 (PDK 路径, dspClock 频率 MHz)。

    优先级：显式命令行参数 > 环境变量 > 内置默认值；非法参数直接 assert。
    ``paths`` 省略时按当前目录解析相对 ``--sdc``。
    """
    pdk = args.pdk.expanduser().resolve()
    os.environ["DPM_PDK"] = str(pdk)

    skew_fraction = args.virtual_cts_max_skew_fraction
    assert 0 <= skew_fraction <= 1, f"--virtual-cts-max-skew-fraction 必须在 0..1，收到 {skew_fraction}"
    assert 0 <= args.grt_critical_nets <= 100, f"--grt-critical-nets 必须在 0..100，收到 {args.grt_critical_nets}"
    assert args.repair_setup_margin >= 0, f"--repair-setup-margin 必须 >= 0，收到 {args.repair_setup_margin}"
    assert args.repair_hold_margin >= 0, f"--repair-hold-margin 必须 >= 0，收到 {args.repair_hold_margin}"
    assert args.place_resynth_iters >= 0, f"--place-resynth-iters 必须 >= 0，收到 {args.place_resynth_iters}"
    mode = args.place_resynth_mode
    assert mode in RESYNTH_MODES, f"--place-resynth-mode 必须是 {'/'.join(RESYNTH_MODES)}，收到 {mode!r}"
    assert args.resynth_iters >= 1, f"--resynth-iters 必须 >= 1，收到 {args.resynth_iters}"
    assert args.resynth_initial_ops >= 1, f"--resynth-initial-ops 必须 >= 1，收到 {args.resynth_initial_ops}"
    assert args.resynth_revert_after >= 0, f"--resynth-revert-after 必须 >= 0，收到 {args.resynth_revert_after}"
    assert args.resynth_population_size >= 1, f"--resynth-population-size 必须 >= 1，收到 {args.resynth_population_size}"
    assert args.resynth_temp is None or args.resynth_temp > 0, f"--resynth-temp 必须 > 0，收到 {args.resynth_temp}"
    assert args.threads >= 0, f"--threads 必须 >= 0，收到 {args.threads}"

    os.environ["DPM_UTILIZATION"] = str(args.utilization)
    assert 0 < args.macro_core_utilization < 100, f"--macro-core-utilization 必须在 (0,100)，收到 {args.macro_core_utilization}"
    os.environ["DPM_MACRO_TOP_UTILIZATION"] = str(args.macro_core_utilization)
    assert 0 < args.macro_utilization < 100, f"--macro-utilization 必须在 (0,100)，收到 {args.macro_utilization}"
    os.environ["DPM_MACRO_UTILIZATION"] = str(args.macro_utilization)
    assert 0.0 < args.macro_density <= 1.0, f"--macro-density 必须在 (0,1]，收到 {args.macro_density}"
    os.environ["DPM_MACRO_DENSITY"] = str(args.macro_density)
    assert args.macro_abc_target_scale > 0.0, f"--macro-abc-target-scale 必须 > 0，收到 {args.macro_abc_target_scale}"
    os.environ["DPM_MACRO_ABC_TARGET_SCALE"] = str(args.macro_abc_target_scale)

    # ABC 搜索：默认优先搜索/复用缓存脚本；显式 --abc-pass/--abc-script
    # （或对应的 DPM_ABC_* 环境变量）视为人工覆盖，跳过自动搜索。
    assert args.abc_search_iters >= 0, f"--abc-search-iters 必须 >= 0，收到 {args.abc_search_iters}"
    assert args.abc_search_initial_ops >= 1, f"--abc-search-initial-ops 必须 >= 1，收到 {args.abc_search_initial_ops}"
    assert args.abc_search_temperature > 0.0, f"--abc-search-temperature 必须 > 0，收到 {args.abc_search_temperature}"
    assert args.abc_search_revert_after >= 0, f"--abc-search-revert-after 必须 >= 0，收到 {args.abc_search_revert_after}"
    assert args.abc_search_max_body >= 1, f"--abc-search-max-body 必须 >= 1，收到 {args.abc_search_max_body}"
    assert args.abc_search_area_weight >= 0.0, f"--abc-search-area-weight 必须 >= 0，收到 {args.abc_search_area_weight}"
    assert args.abc_search_target_penalty >= 0.0, f"--abc-search-target-penalty 必须 >= 0，收到 {args.abc_search_target_penalty}"
    assert args.abc_search_timeout > 0.0, f"--abc-search-timeout 必须 > 0，收到 {args.abc_search_timeout}"
    env_abc_pass = _env_text("DPM_ABC_PASS", "")
    env_abc_script = _env_text("DPM_ABC_SCRIPT", "")
    abc_pass = args.abc_pass if args.abc_pass is not None else (env_abc_pass or None)
    abc_script = args.abc_script if args.abc_script is not None else (Path(env_abc_script).expanduser() if env_abc_script else None)
    explicit_abc = abc_pass is not None or abc_script is not None
    assert not (
        args.force_abc_search and not args.abc_search
    ), "--force-abc-search 需要启用 --abc-search（不能与 --no-abc-search 同时使用）"
    assert not (
        args.force_abc_search and explicit_abc
    ), "--force-abc-search 不能与显式 --abc-pass/--abc-script（或 DPM_ABC_PASS/DPM_ABC_SCRIPT）同时使用"
    os.environ["DPM_ABC_SEARCH"] = "1" if args.abc_search else "0"
    os.environ["DPM_FORCE_ABC_SEARCH"] = "1" if args.force_abc_search else "0"
    assert args.abc_search_metric in ("place", "synth"), f"--abc-search-metric 必须是 place/synth，收到 {args.abc_search_metric!r}"
    os.environ["DPM_ABC_SEARCH_METRIC"] = args.abc_search_metric
    os.environ["DPM_ABC_SEARCH_ITERS"] = str(args.abc_search_iters)
    os.environ["DPM_ABC_SEARCH_SEED"] = str(args.abc_search_seed)
    os.environ["DPM_ABC_SEARCH_INITIAL_OPS"] = str(args.abc_search_initial_ops)
    os.environ["DPM_ABC_SEARCH_TEMPERATURE"] = str(args.abc_search_temperature)
    os.environ["DPM_ABC_SEARCH_REVERT_AFTER"] = str(args.abc_search_revert_after)
    os.environ["DPM_ABC_SEARCH_MAX_BODY"] = str(args.abc_search_max_body)
    os.environ["DPM_ABC_SEARCH_AREA_WEIGHT"] = str(args.abc_search_area_weight)
    os.environ["DPM_ABC_SEARCH_TARGET_WNS"] = str(args.abc_search_target_wns)
    os.environ["DPM_ABC_SEARCH_TARGET_PENALTY"] = str(args.abc_search_target_penalty)
    os.environ["DPM_ABC_SEARCH_TIMEOUT"] = str(args.abc_search_timeout)
    if args.abc_search_dir is not None:
        search_dir = args.abc_search_dir.expanduser()
        search_root = paths.root if paths is not None else Path.cwd()
        os.environ["DPM_ABC_SEARCH_DIR"] = str((search_dir if search_dir.is_absolute() else search_root / search_dir).resolve())
    candidate_scripts = (
        list(args.abc_search_candidate_script) if args.abc_search_candidate_script else _env_path_list("DPM_ABC_SEARCH_CANDIDATE_SCRIPTS")
    )
    resolved_candidate_scripts: list[str] = []
    for candidate in candidate_scripts:
        candidate = candidate.expanduser()
        assert candidate.is_file(), f"--abc-search-candidate-script 指向的文件不存在：{candidate}"
        resolved_candidate_scripts.append(str(candidate.resolve()))
    if resolved_candidate_scripts:
        os.environ["DPM_ABC_SEARCH_CANDIDATE_SCRIPTS"] = os.pathsep.join(resolved_candidate_scripts)
    else:
        os.environ.pop("DPM_ABC_SEARCH_CANDIDATE_SCRIPTS", None)
    if explicit_abc:
        os.environ["DPM_ABC_PASS"] = abc_pass or "abc"
        if abc_script is None:
            os.environ.pop("DPM_ABC_SCRIPT", None)
        else:
            script = abc_script.expanduser()
            assert script.is_file(), f"--abc-script 指向的文件不存在：{script}"
            os.environ["DPM_ABC_SCRIPT"] = str(script.resolve())
        os.environ["DPM_ABC_AUTO_SEARCH"] = "0"
    elif args.abc_search:
        os.environ["DPM_ABC_AUTO_SEARCH"] = "1"
        os.environ.pop("DPM_ABC_PASS", None)
        os.environ.pop("DPM_ABC_SCRIPT", None)
    else:
        os.environ["DPM_ABC_AUTO_SEARCH"] = "0"
        os.environ["DPM_ABC_PASS"] = "abc"
        os.environ.pop("DPM_ABC_SCRIPT", None)

    # 顶层 ABC 搜索：与硬宏搜索共用超参数，但单独开关/缓存目录，且固定按
    # 综合面积评估（顶层 50MHz，时序余量很大）。显式 --top-abc-pass/--top-abc-script
    # （或 DPM_TOP_ABC_PASS/DPM_TOP_ABC_SCRIPT）跳过自动搜索。
    env_top_abc_pass = _env_text("DPM_TOP_ABC_PASS", "")
    env_top_abc_script = _env_text("DPM_TOP_ABC_SCRIPT", "")
    top_abc_pass = args.top_abc_pass if args.top_abc_pass is not None else (env_top_abc_pass or None)
    top_abc_script = (
        args.top_abc_script if args.top_abc_script is not None else (Path(env_top_abc_script).expanduser() if env_top_abc_script else None)
    )
    explicit_top_abc = top_abc_pass is not None or top_abc_script is not None
    assert not (
        args.force_top_abc_search and not args.top_abc_search
    ), "--force-top-abc-search 需要启用 --top-abc-search（不能与 --no-top-abc-search 同时使用）"
    assert not (
        args.force_top_abc_search and explicit_top_abc
    ), "--force-top-abc-search 不能与显式 --top-abc-pass/--top-abc-script（或 DPM_TOP_ABC_PASS/DPM_TOP_ABC_SCRIPT）同时使用"
    os.environ["DPM_TOP_ABC_SEARCH"] = "1" if args.top_abc_search else "0"
    os.environ["DPM_FORCE_TOP_ABC_SEARCH"] = "1" if args.force_top_abc_search else "0"
    top_metric = _env_text("DPM_TOP_ABC_SEARCH_METRIC", "synth")
    assert top_metric == "synth", f"顶层 ABC 搜索固定按综合面积评估（metric=synth），收到 {top_metric!r}"
    os.environ["DPM_TOP_ABC_SEARCH_METRIC"] = top_metric
    os.environ["DPM_TOP_ABC_SEARCH_ITERS"] = str(args.abc_search_iters)
    os.environ["DPM_TOP_ABC_SEARCH_SEED"] = str(args.abc_search_seed)
    os.environ["DPM_TOP_ABC_SEARCH_INITIAL_OPS"] = str(args.abc_search_initial_ops)
    os.environ["DPM_TOP_ABC_SEARCH_TEMPERATURE"] = str(args.abc_search_temperature)
    os.environ["DPM_TOP_ABC_SEARCH_REVERT_AFTER"] = str(args.abc_search_revert_after)
    os.environ["DPM_TOP_ABC_SEARCH_MAX_BODY"] = str(args.abc_search_max_body)
    os.environ["DPM_TOP_ABC_SEARCH_AREA_WEIGHT"] = str(args.abc_search_area_weight)
    os.environ["DPM_TOP_ABC_SEARCH_TARGET_WNS"] = str(args.abc_search_target_wns)
    os.environ["DPM_TOP_ABC_SEARCH_TARGET_PENALTY"] = str(args.abc_search_target_penalty)
    os.environ["DPM_TOP_ABC_SEARCH_TIMEOUT"] = str(args.abc_search_timeout)
    if args.top_abc_search_dir is not None:
        top_search_dir = args.top_abc_search_dir.expanduser()
        top_search_root = paths.root if paths is not None else Path.cwd()
        os.environ["DPM_TOP_ABC_SEARCH_DIR"] = str(
            (top_search_dir if top_search_dir.is_absolute() else top_search_root / top_search_dir).resolve()
        )
    else:
        os.environ.pop("DPM_TOP_ABC_SEARCH_DIR", None)
    if resolved_candidate_scripts:
        os.environ["DPM_TOP_ABC_SEARCH_CANDIDATE_SCRIPTS"] = os.pathsep.join(resolved_candidate_scripts)
    else:
        os.environ.pop("DPM_TOP_ABC_SEARCH_CANDIDATE_SCRIPTS", None)
    if explicit_top_abc:
        os.environ["DPM_TOP_ABC_PASS"] = top_abc_pass or "abc"
        if top_abc_script is None:
            os.environ.pop("DPM_TOP_ABC_SCRIPT", None)
        else:
            top_script = top_abc_script.expanduser()
            assert top_script.is_file(), f"--top-abc-script 指向的文件不存在：{top_script}"
            os.environ["DPM_TOP_ABC_SCRIPT"] = str(top_script.resolve())
        os.environ["DPM_TOP_ABC_AUTO_SEARCH"] = "0"
    elif args.top_abc_search:
        os.environ["DPM_TOP_ABC_AUTO_SEARCH"] = "1"
        os.environ.pop("DPM_TOP_ABC_PASS", None)
        os.environ.pop("DPM_TOP_ABC_SCRIPT", None)
    else:
        os.environ["DPM_TOP_ABC_AUTO_SEARCH"] = "0"
        os.environ["DPM_TOP_ABC_PASS"] = "abc"
        os.environ.pop("DPM_TOP_ABC_SCRIPT", None)
    os.environ["DPM_PLACE_DENSITY"] = str(args.place_density)
    if args.sdc is not None:
        sdc = args.sdc
    elif _env_text("DPM_SDC", ""):
        sdc = Path(_env_text("DPM_SDC", ""))
    elif args.padframe:
        sdc = Path("asic/openroad/dpm_asic_padframe.sdc")
    else:
        sdc = Path("asic/openroad/dpm_asic.sdc")
    sdc = sdc.expanduser()
    sdc_root = paths.root if paths is not None else Path.cwd()
    os.environ["DPM_SDC"] = str((sdc if sdc.is_absolute() else sdc_root / sdc).resolve())
    os.environ["DPM_PADFRAME"] = "1" if args.padframe else "0"
    os.environ["DPM_TIMING_DRIVEN_PLACE"] = "1" if args.timing_driven_place else "0"
    os.environ["DPM_TIMING_DRIVEN_REPAIR"] = "1" if args.timing_driven_repair else "0"
    os.environ["DPM_VIRTUAL_CTS"] = "1" if args.virtual_cts else "0"
    os.environ["DPM_VIRTUAL_CTS_MAX_SKEW"] = str(skew_fraction)
    os.environ["DPM_GRT_CRITICAL_NETS"] = str(args.grt_critical_nets)
    os.environ["DPM_USEFUL_SKEW"] = "1" if args.useful_skew else "0"
    os.environ["DPM_REPAIR_SETUP_MARGIN"] = str(args.repair_setup_margin)
    os.environ["DPM_REPAIR_HOLD_MARGIN"] = str(args.repair_hold_margin)
    os.environ["DPM_GATE_CLONING"] = "1" if args.gate_cloning else "0"
    os.environ["DPM_PLACE_RESYNTH_ITERS"] = str(args.place_resynth_iters)
    os.environ["DPM_PLACE_RESYNTH_MODE"] = mode
    os.environ["DPM_RESYNTH_ITERS"] = str(args.resynth_iters)
    os.environ["DPM_RESYNTH_INITIAL_OPS"] = str(args.resynth_initial_ops)
    os.environ["DPM_RESYNTH_REVERT_AFTER"] = str(args.resynth_revert_after)
    os.environ["DPM_RESYNTH_SEED"] = str(args.resynth_seed)
    if args.resynth_temp is None:
        os.environ.pop("DPM_RESYNTH_TEMP", None)
    else:
        os.environ["DPM_RESYNTH_TEMP"] = str(args.resynth_temp)
    os.environ["DPM_RESYNTH_POPULATION_SIZE"] = str(args.resynth_population_size)
    if args.threads:
        os.environ["DPM_THREADS"] = str(args.threads)
    else:
        os.environ.pop("DPM_THREADS", None)

    # 675MHz 宏流程的默认频点与 setup uncertainty。只补未显式设置的值，
    # 用户 export 的环境变量仍然优先。
    if not _env_text("DPM_DSP_FREQ_MHZ", ""):
        os.environ["DPM_DSP_FREQ_MHZ"] = f"{DEFAULT_DSP_FREQ_MHZ:g}"
    if not _env_text("DPM_CLOCK_UNCERTAINTY", ""):
        os.environ["DPM_CLOCK_UNCERTAINTY"] = f"{DEFAULT_CLOCK_UNCERTAINTY_NS:g}"

    # dspClock 频率：环境变量是唯一来源；把规范化后的值写回环境，OpenROAD
    # （SDC 读同一个变量）和 Yosys 生成的 ABC 目标因此始终一致。
    dsp_freq_mhz = read_dsp_freq_mhz()
    os.environ["DPM_DSP_FREQ_MHZ"] = f"{dsp_freq_mhz:g}"

    # timing-driven repair 隐含 timing-driven place；virtual CTS 与布局迭代 resynth
    # 也只在 timing-driven 布局里生效。config.tcl 里有同样的隐含规则，这里同步一份，
    # 保证 CLI 导出的环境自洽。
    if args.timing_driven_repair or args.virtual_cts or args.place_resynth_iters > 0:
        os.environ["DPM_TIMING_DRIVEN_PLACE"] = "1"
    return pdk, dsp_freq_mhz


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    paths = RepoPaths(find_repo_root(args.repo_root))
    pdk, dsp_freq_mhz = apply_options(args, paths)

    for tool in ("yosys", "openroad", "python3"):
        need_tool(tool)

    paths.synth_dir.mkdir(parents=True, exist_ok=True)
    paths.openroad_dir.mkdir(parents=True, exist_ok=True)
    paths.macro_dir.mkdir(parents=True, exist_ok=True)
    if padframe_mode():
        prepare_padframe_io(pdk, paths.build_dir)

    if args.stage in ("all", "synth"):
        run_synth(paths, pdk, dsp_freq_mhz)
    if args.stage in ("all", "floorplan"):
        run_floorplan(paths, pdk)
    if args.stage in ("all", "place"):
        run_place(paths)
    if args.stage in ("all", "cts"):
        run_cts(paths)
    if args.stage in ("all", "route", "route-opt"):
        run_route_opt(paths)
    if args.stage in ("all", "route"):
        run_route(paths)
    if args.stage in ("all", "gds"):
        run_gds(paths, pdk)

    print(flush=True)
    print("完成。结果目录：", flush=True)
    print(f"  综合网表 : {paths.synth_dir / 'dpm_asic_synth.v'}", flush=True)
    print(f"  Yosys 日志: {paths.synth_dir / 'yosys.log'}", flush=True)
    print(f"  Floorplan : {paths.openroad_dir / '01_floorplan.def'}", flush=True)
    if padframe_mode():
        print(f"  Place DB  : {paths.openroad_dir / '02_place.odb'}", flush=True)
        print(f"  CTS DB    : {paths.openroad_dir / '03_cts.odb'}", flush=True)
        print(f"  GRT DB    : {paths.openroad_dir / '04_grt.odb'}", flush=True)
    print(f"  最终 DEF  : {paths.openroad_dir / 'final.def'}", flush=True)
    print(f"  最终 DB   : {paths.openroad_dir / 'final.odb'}", flush=True)
    print(f"  最终网表  : {paths.final_netlist}（门级，已去掉 filler/tapcell）", flush=True)
    print(f"  宏 LEF    : {paths.macro_dir / 'phase_meter_macro.lef'}", flush=True)
    print(f"  宏 ETM    : {paths.macro_dir / 'phase_meter_macro_ss.lib'} 等 ss/tt/ff 三份", flush=True)
    print(f"  宏 DEF    : {paths.macro_dir / 'phase_meter_macro.def'}", flush=True)
    print(f"  宏 GDS    : {paths.macro_dir / 'phase_meter_macro.gds'}（如果 KLayout 可用）", flush=True)
    print(f"  最终 GDS  : {paths.openroad_dir / 'dpm_asic.gds'}（如果 KLayout 可用）", flush=True)
    print(f"  图层配置  : {paths.openroad_dir / 'dpm_asic.lyp'}（与 GDS 同时生成）", flush=True)
    return 0
