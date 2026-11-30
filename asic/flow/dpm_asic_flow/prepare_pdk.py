"""把 sky130 PDK 整理成 ASIC 流程直接可用的形式。

流程只从 ``DPM_PDK``（默认 ``~/skywater-pdk``）读取工艺文件，不在仓库里
保存 PDK 派生文件；脚本在 ``build/asic/`` 下生成：

* ``sky130_fd_sc_<lib>.tlef`` / ``sky130_fd_sc_<lib>__<corner>.lib``：指向 PDK 的
  符号链接（当前 ``lib`` 为 ``hd`` 与 ``hs``）。corner 由 ``--corner`` 以列表给出，
  默认准备 ss/tt/ff 三个（OpenROAD 的 MCMM 需要全部三个）；OpenROAD 按 LEF
  文件名区分 library，因此技术 LEF 与单元 LEF 必须不同名。
* ``sky130_fd_sc_<lib>__<corner>_synth.lib``：去掉 ``lpflow_*`` 单元的综合用 liberty
  （见 :func:`filter_synth_liberty`）。
* ``sky130_fd_sc_hd_cells.lef``：把 HD ``cells/*/*.lef`` 合并成一个 library。合并时
  去掉 LEF 5.6 起废弃的 ``SOURCE`` 语句，并给天线二极管补上 OpenROAD 天线修复
  需要的 ``CLASS CORE ANTENNACELL`` 与 ``ANTENNADIFFAREA`` —— sky130 的原始 PDK
  LEF 没有这两项，``repair_antennas`` 会直接报错。
* ``sky130_fd_sc_hs_cells.lef``：把 HS ``cells/*/*.lef`` 合并成一个 library，并在
  文件头写入从 HS 技术 LEF 摘出的 ``SITE unit`` / ``SITE unitdbl``。OpenROAD 只读
  HD 的技术 LEF（布线层与轨道以 HD 为准），HS 单元 LEF 需要的 site 定义因此单独
  带过来；两份技术 LEF 的层名相同，不需要也不能同时读入。

HS 单元的 site 是 ``unit``（0.48 x 3.33um），HD 是 ``unithd``（0.46 x 2.72um）；
两者的行高/行宽与金属轨道间距都不同，不能在同一套标准单元行网格里混排。流程把
PhaseMeter 单独做成 HS hard macro（``--phasedet-macro``），宏内部用自己的 unit
行/HS 轨道，顶层保持 HD，详见 ``asic/README.md``。
"""

from __future__ import annotations

import argparse
import os
import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from .paths import CORNERS, DEFAULT_PDK, RepoPaths, find_repo_root

# 流程里同时在用的两个 sky130 标准单元库：
#   hd - 除 PhaseMeter 以外的全部逻辑（低速域、AXI、控制、时钟缓冲）
#   hs - PhaseMeter 硬宏（dspClock 域的关键路径，独立 block）
HD = "hd"
HS = "hs"
LIBRARIES = (HD, HS)

# sky130 HD 里需要补天线属性的单元。
DIODE = "sky130_fd_sc_hd__diode_2"

# 已知版图缺陷、应在综合库里排除的 HD 单元：
# sky130_fd_sc_hd__a2111oi_0 的 PDK GDS 有 licon.8a（poly contact 覆盖不足），
# magic 会报、KLayout 不报；open_pdks 已修订该单元版图，但本仓库的 PDK 快照
# 仍是旧版。综合库里直接去掉，避免把已知缺陷带进设计。
KNOWN_BAD_HD_CELLS = ("sky130_fd_sc_hd__a2111oi_0",)


@dataclass(frozen=True)
class PreparedPdk:
    """一次 PDK 准备的输入/输出摘要，供调用方打印或测试断言。"""

    pdk: Path
    corner: str
    tech_lef: Path
    timing_lib: Path
    synth_lib: Path
    cells_lef: Path
    removed_cells: int
    merged_macros: int
    hs_tech_lef: Path
    hs_timing_lib: Path
    hs_synth_lib: Path
    hs_cells_lef: Path
    hs_removed_cells: int
    hs_merged_macros: int


def _link(src: Path, dst: Path) -> None:
    if dst.is_symlink() or dst.exists():
        dst.unlink()
    dst.symlink_to(src)


def macro_block(path: Path) -> tuple[str, str]:
    """读出一个单元 LEF 里的 MACRO ... END <name> 文本。"""
    lines = path.read_text(errors="replace").splitlines()
    started = False
    name = ""
    out: list[str] = []
    for line in lines:
        if not started:
            match = re.match(r"^MACRO\s+(\S+)", line)
            if match:
                started = True
                name = match.group(1)
                out.append(line)
            continue
        if re.match(r"^\s*SOURCE\b", line):
            # LEF 5.6 起 SOURCE 已废弃，OpenROAD 只会刷警告，直接丢掉
            continue
        out.append(line)
        if line.strip() == f"END {name}":
            return name, "\n".join(out) + "\n"
    assert False, f"{path} 里没有完整的 MACRO 块"


def site_blocks(path: Path) -> list[str]:
    """读出技术 LEF 里的全部 SITE ... END <name> 文本块。"""
    lines = path.read_text(errors="replace").splitlines()
    blocks: list[str] = []
    current: list[str] = []
    name = ""
    for line in lines:
        if not current:
            match = re.match(r"^SITE\s+(\S+)", line)
            if match:
                name = match.group(1)
                current = [line]
            continue
        current.append(line)
        if line.strip() == f"END {name}":
            blocks.append("\n".join(current) + "\n")
            current = []
    assert blocks, f"{path} 里没有 SITE 定义"
    return blocks


def filter_synth_liberty(src: Path, dst: Path, library: str = HD) -> int:
    """生成只给 Yosys 用的 liberty：去掉 lpflow_* 与已知缺陷单元。

    lpflow 系列是低功耗隔离/电平保持单元，ABC 会把它们当普通组合逻辑用，
    但它们的输出驱动和 SLEEP 控制引脚不适合普通信号路径，容易在布线后出现
    max transition/capacitance 残余违例。OpenROAD 仍然读完整 liberty，并用
    `set_dont_use` 排除 :data:`KNOWN_BAD_HD_CELLS` 里的单元。
    """
    names = [rf"sky130_fd_sc_{library}__lpflow_"]
    if library == HD:
        names.extend(f'{cell}"' for cell in KNOWN_BAD_HD_CELLS)
    prefix = r'^\s*cell\s*\(\s*"(' + "|".join(names) + ")"
    removed = 0
    skipping = False
    depth = 0
    out: list[str] = []
    for line in src.read_text(errors="replace").splitlines(keepends=True):
        if not skipping:
            if re.match(prefix, line):
                skipping = True
                depth = line.count("{") - line.count("}")
                removed += 1
                continue
            out.append(line)
        else:
            depth += line.count("{") - line.count("}")
            if depth <= 0:
                skipping = False
    dst.write_text("".join(out))
    return removed


def _library_files(pdk: Path, library: str, corner: str) -> tuple[Path, Path, Path]:
    """返回 (技术 LEF, 该 corner 的 timing liberty, 单元 LEF 目录)。"""
    lib_dir = pdk / "libraries" / f"sky130_fd_sc_{library}" / "latest"
    tech_lef = lib_dir / "tech" / f"sky130_fd_sc_{library}.tlef"
    timing_lib = lib_dir / "timing" / f"sky130_fd_sc_{library}__{corner}.lib"
    cell_dir = lib_dir / "cells"
    for path in (tech_lef, timing_lib, cell_dir):
        assert path.exists(), f"PDK 文件不存在：{path}（用 --pdk 或 DPM_PDK 指定 skywater-pdk 根目录）"
    return tech_lef, timing_lib, cell_dir


def _merge_cells_lef(cell_dir: Path, dst: Path, header: str = "") -> int:
    """把单元 LEF 合并成一个 library；返回 MACRO 数量。"""
    cell_lefs = sorted(path for path in cell_dir.glob("*/*.lef") if not path.name.endswith(".magic.lef"))
    assert cell_lefs, f"{cell_dir} 下没有单元 LEF"

    blocks: list[str] = []
    for path in cell_lefs:
        _, block = macro_block(path)
        blocks.append(block)

    with dst.open("w") as stream:
        stream.write('VERSION 5.7 ;\nBUSBITCHARS "[]" ;\nDIVIDERCHAR "/" ;\n\n')
        if header:
            stream.write(header)
            stream.write("\n")
        stream.write("\n".join(blocks))
        stream.write("\nEND LIBRARY\n")
    return len(blocks)


def _prepare_hd(
    pdk: Path,
    corner: str,
    build_dir: Path,
) -> tuple[Path, Path, Path, Path, int, int]:
    tech_lef, timing_lib, cell_dir = _library_files(pdk, HD, corner)
    _link(tech_lef, build_dir / "sky130_fd_sc_hd.tlef")
    _link(timing_lib, build_dir / f"sky130_fd_sc_hd__{corner}.lib")

    synth_lib = build_dir / f"sky130_fd_sc_hd__{corner}_synth.lib"
    removed = filter_synth_liberty(timing_lib, synth_lib, HD)

    merged = build_dir / "sky130_fd_sc_hd_cells.lef"
    # HD 的天线二极管补属性：repair_antennas 需要一个 CLASS CORE ANTENNACELL 的
    # 单元，并且要有 ANTENNADIFFAREA 才能算二极管面积。
    patched_blocks: list[str] = []
    patched_diode = False
    for path in sorted(p for p in cell_dir.glob("*/*.lef") if not p.name.endswith(".magic.lef")):
        name, block = macro_block(path)
        if name == DIODE:
            block = block.replace("  CLASS CORE ;", "  CLASS CORE ANTENNACELL ;", 1)
            block = block.replace(
                "  PIN DIODE\n    ANTENNAGATEAREA",
                "  PIN DIODE\n    ANTENNADIFFAREA  0.434700 ;\n    ANTENNAGATEAREA",
                1,
            )
            patched_diode = "ANTENNADIFFAREA" in block
        patched_blocks.append(block)
    assert patched_diode, f"合并后的 LEF 里没有找到天线单元 {DIODE}"

    with merged.open("w") as stream:
        stream.write('VERSION 5.7 ;\nBUSBITCHARS "[]" ;\nDIVIDERCHAR "/" ;\n\n')
        stream.write("\n".join(patched_blocks))
        stream.write("\nEND LIBRARY\n")

    return tech_lef, timing_lib, synth_lib, merged, removed, len(patched_blocks)


def _prepare_hs(
    pdk: Path,
    corner: str,
    build_dir: Path,
) -> tuple[Path, Path, Path, Path, int, int]:
    tech_lef, timing_lib, cell_dir = _library_files(pdk, HS, corner)
    _link(timing_lib, build_dir / f"sky130_fd_sc_hs__{corner}.lib")

    synth_lib = build_dir / f"sky130_fd_sc_hs__{corner}_synth.lib"
    removed = filter_synth_liberty(timing_lib, synth_lib, HS)

    # OpenROAD 只读 HD 的技术 LEF；HS 单元需要的 site 定义（unit / unitdbl）
    # 从 HS 技术 LEF 里摘出来放进合并后的 HS 单元 LEF。
    header = "\n".join(site_blocks(tech_lef))
    merged = build_dir / "sky130_fd_sc_hs_cells.lef"
    merged_macros = _merge_cells_lef(cell_dir, merged, header=header)
    return tech_lef, timing_lib, synth_lib, merged, removed, merged_macros


def prepare(
    corner: str,
    pdk: Path | None = None,
    build_dir: Path | None = None,
) -> PreparedPdk:
    """生成 ``build_dir`` 下的 HD/HS 技术文件、corner liberty 与合并单元 LEF。"""
    if pdk is None:
        pdk = Path(os.environ.get("DPM_PDK", DEFAULT_PDK))
    pdk = Path(pdk).expanduser().resolve()
    if build_dir is None:
        build_dir = RepoPaths(find_repo_root()).build_dir
    build_dir = Path(build_dir)
    build_dir.mkdir(parents=True, exist_ok=True)

    hd_tech, hd_timing, hd_synth, hd_cells, hd_removed, hd_macros = _prepare_hd(pdk, corner, build_dir)
    hs_tech, hs_timing, hs_synth, hs_cells, hs_removed, hs_macros = _prepare_hs(pdk, corner, build_dir)

    info = PreparedPdk(
        pdk=pdk,
        corner=corner,
        tech_lef=hd_tech,
        timing_lib=hd_timing,
        synth_lib=hd_synth,
        cells_lef=hd_cells,
        removed_cells=hd_removed,
        merged_macros=hd_macros,
        hs_tech_lef=hs_tech,
        hs_timing_lib=hs_timing,
        hs_synth_lib=hs_synth,
        hs_cells_lef=hs_cells,
        hs_removed_cells=hs_removed,
        hs_merged_macros=hs_macros,
    )
    print(f"[prepare_pdk] PDK       : {info.pdk}", flush=True)
    print(f"[prepare_pdk] corner    : {info.corner}", flush=True)
    print(f"[prepare_pdk] HD 技术 LEF: {info.tech_lef}", flush=True)
    print(f"[prepare_pdk] HD 时序库  : {info.timing_lib}", flush=True)
    print(
        f"[prepare_pdk] HD 综合库  : 去掉 {info.removed_cells} 个 lpflow_* 单元 -> {info.synth_lib}",
        flush=True,
    )
    print(f"[prepare_pdk] HD 单元 LEF: {info.merged_macros} 个 MACRO -> {info.cells_lef}", flush=True)
    print(f"[prepare_pdk] HS 技术 LEF: {info.hs_tech_lef}（只用其中的 SITE 定义）", flush=True)
    print(f"[prepare_pdk] HS 时序库  : {info.hs_timing_lib}", flush=True)
    print(
        f"[prepare_pdk] HS 综合库  : 去掉 {info.hs_removed_cells} 个 lpflow_* 单元 -> {info.hs_synth_lib}",
        flush=True,
    )
    print(f"[prepare_pdk] HS 单元 LEF: {info.hs_merged_macros} 个 MACRO -> {info.hs_cells_lef}", flush=True)
    return info


def prepare_many(
    corners: Iterable[str],
    pdk: Path | None = None,
    build_dir: Path | None = None,
) -> list[PreparedPdk]:
    """按给定顺序准备多个 corner；重复项只准备一次。"""
    return [prepare(corner=corner, pdk=pdk, build_dir=build_dir) for corner in dict.fromkeys(corners)]


def default_corners() -> list[str]:
    """默认要准备的 corner 列表：``DPM_CORNER``（空格或逗号分隔）或全部 :data:`CORNERS`。"""
    raw = os.environ.get("DPM_CORNER", "").strip()
    if raw:
        return [item for item in raw.replace(",", " ").split() if item]
    return list(CORNERS)


def build_parser() -> argparse.ArgumentParser:
    corners = default_corners()
    pdk = Path(os.environ.get("DPM_PDK", "").strip() or DEFAULT_PDK).expanduser()
    parser = argparse.ArgumentParser(
        prog="dpm-prepare-pdk",
        description="准备 sky130 HD/HS ASIC 流程使用的 PDK 派生文件",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument(
        "--corner",
        dest="corners",
        nargs="+",
        metavar="CORNER",
        default=corners,
        help="要准备的 timing liberty corner，可给多个（DPM_CORNER 可覆盖，空格或逗号分隔）",
    )
    parser.add_argument("--pdk", type=Path, default=pdk, help="skywater-pdk 根目录")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    prepare_many(args.corners, pdk=args.pdk)
    return 0
