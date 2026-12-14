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
* padframe 模式下另生成 ``sky130_fd_io_pads.lib``（IO 最小 Liberty：从
  ``sky130_fd_io`` 的单元 LEF 读引脚名/方向/面积，组合弧是固定占位值，
  PAD->IN/IN_H、OUT->PAD，只让顶层 ``p_*`` 端口上的时钟与 IO delay 能穿过 pad，
  不是时序签核模型）、OpenROAD 专用的 OVTV2/HVC 派生 LEF 与电源 pad 的 Yosys
  blackbox。

HS 单元的 site 是 ``unit``（0.48 x 3.33um），HD 是 ``unithd``（0.46 x 2.72um）；
两者的行高/行宽与金属轨道间距都不同，不能在同一套标准单元行网格里混排。流程把
PhaseMeter 单独做成 HS hard macro，宏内部用自己的 unit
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

# Padframe 的 3.3V 电源 pad 用 top_power_hvc_wpadv2：vendor PDK 只提供
# GDS 与 magic LEF，没有普通 LEF。magic LEF 的几何与 GDS 一致（v1 LEF 的
# P_CORE 形状不同，不能直接改名复用），这里把它改成 CLASS PAD 后给
# OpenROAD 摆放与 KLayout 合 GDS。
HVC_PAD_CELL = "sky130_fd_io__top_power_hvc_wpadv2"
HVC_PAD_DIR = "top_power_hvc_wpadv2"
HVC_PAD_LEF = f"{HVC_PAD_CELL}.lef"
LVC_PAD_CELL = "sky130_fd_io__top_power_lvc_wpad"
GND_PAD_CELL = "sky130_fd_io__top_ground_hvc_wpad"
POWER_PAD_CELLS = (HVC_PAD_CELL, LVC_PAD_CELL, GND_PAD_CELL)
# Yosys 侧只需要模块名的空壳（电源 pad 没有逻辑端口）；和派生 LEF 一起写到
# build/asic，仓库里不再保留手写的 padframe Verilog。
POWER_BLACKBOXES = "padframe_power_blackboxes.v"

# Padframe 的信号 pad 用 top_gpio_ovtv2。OpenROAD 26Q4 的 FlexPA 在
# 同一条 pad 行上同时访问多个 OVTV2 控制/OUT 引脚时，会在
# checkMetalSpacing 的 boost 几何 overlay 里触发 libc++ 排序断言；这些引脚
# 的原生 LEF 是贯穿 pad 的 0.3um 宽长条，控制脚全部变成信号后访问点过多。
# 这里生成一份只用于 OpenROAD 的派生 LEF：把信号脚收窄到 pad 朝向 core 的
# 边界处 1um 高的小 patch。patch 完全落在真实 GDS 金属内，布线仍接到真实
# pad 金属；GDS/DRC/LVS 继续用 PDK 原始 LEF/GDS，不受影响。
GPIO_PAD_CELL = "sky130_fd_io__top_gpio_ovtv2"
GPIO_PAD_DIR = "top_gpio_ovtv2"
GPIO_PAD_LEF = f"{GPIO_PAD_CELL}.lef"

# Padframe 的 STA Liberty。sky130_fd_io 没有时序模型，这里从单元 LEF 生成一份
# 最小 Liberty：引脚名/方向/面积取自 LEF，组合弧与电容是固定的占位值，只让
# 顶层 p_* 端口上的 create_clock / set_input_delay / set_output_delay 能穿过
# pad；版图、DRC、LVS 仍以 PDK 的 LEF/GDS 为准。padframe 只用 OVTV2，GPV2 一起
# 生成以便换 pad 类型时不用再改流程。
IO_PAD_LIB = "sky130_fd_io_pads.lib"
IO_PAD_CELLS = (GPIO_PAD_CELL, "sky130_fd_io__top_gpiov2")
# 建模的组合弧：本单元的输出脚 -> 关心的输入脚。PAD 是 inout，由 OUT 驱动。
# 值仅为占位（无真实时序数据），用于让 IO delay 约束能穿过 pad。
_IO_TIMING_ARCS = {
    "IN": ("PAD", "0.2, 0.3, 0.6"),
    "IN_H": ("PAD", "0.2, 0.3, 0.6"),
    "PAD": ("OUT", "0.4, 0.6, 1.0"),
}
_IO_PAD_TEMPLATE = "dpm_pad_template"

# 这些引脚不参与 pin-access 简化：键合焊盘、ESD/AMUX 无源脚与电源/地。
# TIE_HI_ESD/TIE_LO_ESD 不在这里：padframe 用它们给 VDDIO 域的控制脚提供
# 高/低电平，必须和普通信号脚一样收成 core 侧 patch；保留原生长条会把这两个
# 局部 net 引到 pad 边缘的 GRT keepout 里，导致全局布线拥塞（GRT-0116）。
_GPIO_PAD_KEEP_PINS = {
    "PAD",
    "PAD_A_ESD_0_H",
    "PAD_A_ESD_1_H",
    "PAD_A_NOESD_H",
    "AMUXBUS_A",
    "AMUXBUS_B",
    "VCCD",
    "VCCHIB",
    "VDDA",
    "VDDIO",
    "VDDIO_Q",
    "VSSA",
    "VSSD",
    "VSSIO",
    "VSSIO_Q",
    "VSWITCH",
}


def _collapse_gpio_pin_ports(text: str) -> str:
    """把 OVTV2 信号引脚的 met3 PORT 收成靠 core 侧的一小块 patch。"""
    lines = text.splitlines()
    out: list[str] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        match = re.match(r"^  PIN\s+(\S+)\s*$", line)
        if not match:
            out.append(line)
            index += 1
            continue

        name = match.group(1)
        block: list[str] = [line]
        index += 1
        while index < len(lines):
            block.append(lines[index])
            if lines[index].strip() == f"END {name}":
                index += 1
                break
            index += 1
        else:
            raise AssertionError(f"LEF 里 PIN {name} 没有闭合")

        if name in _GPIO_PAD_KEEP_PINS:
            out.extend(block)
            continue

        layer = ""
        rects: list[tuple[float, float, float, float]] = []
        for entry in block:
            layer_match = re.match(r"^\s*LAYER\s+(\S+)\s*;", entry)
            if layer_match:
                layer = layer_match.group(1)
                continue
            rect_match = re.match(r"^\s*RECT\s+([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)\s*;", entry)
            if rect_match and layer == "met3":
                x1, y1, x2, y2 = rect_match.groups()
                rects.append((float(x1), float(y1), float(x2), float(y2)))
        if not rects:
            out.extend(block)
            continue

        # 取最低的一条 met3 矩形；原生 OVTV2 的控制脚都从 pad 边界 y=0 起，
        # 旋转 R180 后正好贴着 core 一侧。patch 高度最多 1um。
        x1, y1, x2, y2 = min(rects, key=lambda rect: (rect[1], -(rect[3] - rect[1])))
        patch_y1 = y1
        patch_y2 = min(y1 + 1.0, y2)
        if patch_y2 - patch_y1 < 0.2:
            patch_y2 = y2

        # 去掉原 PORT 块，在 END <pin> 前插入单个 patch。
        new_block: list[str] = []
        cursor = 0
        while cursor < len(block):
            entry = block[cursor]
            if re.match(r"^\s*PORT\s*$", entry):
                cursor += 1
                while cursor < len(block) and not re.match(r"^\s*END\s*$", block[cursor]):
                    cursor += 1
                cursor += 1
                continue
            if entry.strip() == f"END {name}":
                new_block.extend(
                    [
                        "    PORT",
                        "      LAYER met3 ;",
                        f"        RECT {x1:.6f} {patch_y1:.6f} {x2:.6f} {patch_y2:.6f} ;",
                        "    END",
                    ]
                )
            new_block.append(entry)
            cursor += 1
        out.extend(new_block)

    return "\n".join(out) + "\n"


def lef_macro_pins(path: Path) -> tuple[float, list[tuple[str, str]]]:
    """读出 LEF MACRO 的面积与 ``(引脚名, 方向)`` 列表，方向取自 ``DIRECTION``。

    只解析 IO pad 需要的两项：``SIZE`` 与每个 ``PIN`` 块里的 ``DIRECTION``；
    ``PORT`` 几何不读，版图仍用 PDK 原始 LEF。
    """
    area = 0.0
    pins: list[tuple[str, str]] = []
    current: str | None = None
    for line in path.read_text(errors="replace").splitlines():
        stripped = line.strip()
        size = re.match(r"^SIZE\s+([\d.]+)\s+BY\s+([\d.]+)", stripped)
        if size:
            area = float(size.group(1)) * float(size.group(2))
            continue
        pin = re.match(r"^PIN\s+(\S+)$", stripped)
        if pin:
            current = pin.group(1)
            continue
        if current is None:
            continue
        direction = re.match(r"^DIRECTION\s+(INPUT|OUTPUT|INOUT)\s*;", stripped)
        if direction:
            pins.append((current, direction.group(1).lower()))
        elif stripped == f"END {current}":
            current = None
    assert pins and area > 0.0, f"{path} 里没有可用的 MACRO SIZE/PIN DIRECTION"
    return area, pins


def _group_bus_pins(
    pins: Iterable[tuple[str, str]],
) -> tuple[list[tuple[str, str]], list[tuple[str, str, list[tuple[int, str]]]]]:
    """把 ``NAME[i]`` 形式的 LEF 引脚整理成 Liberty ``bus``。

    只有位号从 0 连续、方向一致的分组才作为 bus 输出；否则退回单 bit 引脚，
    避免总线语义和 LEF 对不上。返回 ``(标量引脚, 总线列表)``。
    """
    scalars: list[tuple[str, str]] = []
    buses: dict[str, list[tuple[int, str]]] = {}
    for name, direction in pins:
        match = re.match(r"^([A-Za-z_]\w*)\[(\d+)\]$", name)
        if match:
            buses.setdefault(match.group(1), []).append((int(match.group(2)), direction))
        else:
            scalars.append((name, direction))

    groups: list[tuple[str, str, list[tuple[int, str]]]] = []
    for bus_name, members in buses.items():
        members.sort(key=lambda item: item[0], reverse=True)
        directions = {direction for _, direction in members}
        if len(directions) == 1 and len(members) == members[0][0] + 1:
            groups.append((bus_name, directions.pop(), members))
        else:
            scalars.extend((f"{bus_name}[{bit}]", direction) for bit, direction in members)
    return scalars, groups


def _liberty_pin(name: str, direction: str) -> list[str]:
    """生成单个标量引脚的 Liberty 块；PAD 带 0.5pF 负载，输入脚带 0.01pF 电容。"""
    lines = [f"    pin ({name}) {{", f"      direction : {direction};"]
    if direction == "input":
        lines.append("      capacitance : 0.01;")
    elif name == "PAD":
        lines.append("      capacitance : 0.50;")

    arc = _IO_TIMING_ARCS.get(name)
    if arc:
        related_pin, transition = arc
        if direction == "output":
            lines.append('      function : "PAD";')
        lines += [
            "      timing () {",
            f'        related_pin : "{related_pin}";',
            "        timing_sense : positive_unate;",
            "        timing_type : combinational;",
            f'        cell_rise ({_IO_PAD_TEMPLATE}) {{ values ("1.0, 1.1, 1.4"); }}',
            f'        cell_fall ({_IO_PAD_TEMPLATE}) {{ values ("1.0, 1.1, 1.4"); }}',
            f'        rise_transition ({_IO_PAD_TEMPLATE}) {{ values ("{transition}"); }}',
            f'        fall_transition ({_IO_PAD_TEMPLATE}) {{ values ("{transition}"); }}',
            "      }",
        ]
    lines.append("    }")
    return lines


def padframe_io_liberty(pdk: Path) -> str:
    """从 PDK 的 sky130_fd_io LEF 生成 padframe 的 STA Liberty 文本。"""
    cells_root = Path(pdk) / "libraries" / "sky130_fd_io" / "latest" / "cells"
    parsed: list[tuple[str, float, list[tuple[str, str]]]] = []
    for cell in IO_PAD_CELLS:
        # sky130_fd_io__top_gpio_ovtv2 -> cells/top_gpio_ovtv2/<cell>.lef
        directory = cell.split("__", 1)[-1]
        src = cells_root / directory / f"{cell}.lef"
        assert src.is_file(), f"PDK 文件不存在：{src}（用 --pdk 或 DPM_PDK 指定 skywater-pdk 根目录）"
        area, pins = lef_macro_pins(src)
        parsed.append((cell, area, pins))

    widths = sorted(
        {len(members) for _, _, pins in parsed for _, _, members in _group_bus_pins(pins)[1]},
        reverse=True,
    )

    lines = [
        "/* 由 dpm-prepare-pdk 从 PDK sky130_fd_io 的 LEF 生成，勿手工修改。",
        " * 只模型 PAD->IN / PAD->IN_H 与 OUT->PAD 两条组合弧；引脚方向与面积取自",
        " * LEF，弧值仅为占位。版图、DRC、LVS 仍以 PDK 的 LEF/GDS 为准。 */",
        "library (dpm_io_pads) {",
        "  delay_model : table_lookup;",
        '  time_unit : "1ns";',
        '  voltage_unit : "1V";',
        '  current_unit : "1mA";',
        "  capacitive_load_unit (1, pf);",
        "  nominal_voltage : 1.8;",
        f"  lu_table_template ({_IO_PAD_TEMPLATE}) {{",
        "    variable_1 : total_output_net_capacitance;",
        '    index_1 ("0.01, 0.05, 0.20");',
        "  }",
    ]
    for width in widths:
        bit_high = width - 1
        lines += [
            f"  type (dpm_bus{width}) {{",
            "    base_type : array;",
            "    data_type : bit;",
            f"    bit_width : {width};",
            f"    bit_from : {bit_high};",
            "    bit_to : 0;",
            "    downto : true;",
            "  }",
        ]

    for cell, area, pins in parsed:
        scalars, buses = _group_bus_pins(pins)
        lines += [f'  cell ("{cell}") {{', f"    area : {area:.2f};"]
        for name, direction in scalars:
            lines += _liberty_pin(name, direction)
        for bus_name, direction, members in buses:
            lines += [
                f"    bus ({bus_name}) {{",
                f"      bus_type : dpm_bus{len(members)};",
                f"      direction : {direction};",
            ]
            for bit, _ in members:
                if direction == "input":
                    lines.append(f"      pin ({bus_name}[{bit}]) {{ capacitance : 0.01; }}")
                else:
                    lines.append(f"      pin ({bus_name}[{bit}]) {{ }}")
            lines.append("    }")
        lines.append("  }")

    lines += ["}", ""]
    return "\n".join(lines)


def prepare_padframe_io(pdk: Path, build_dir: Path) -> Path:
    """生成 padframe 需要的 IO 派生 LEF 与 STA Liberty，返回 HVC 3.3V 电源 pad 的 LEF。"""
    pdk = Path(pdk).expanduser().resolve()
    build_dir = Path(build_dir)
    build_dir.mkdir(parents=True, exist_ok=True)
    cells = pdk / "libraries" / "sky130_fd_io" / "latest" / "cells"
    src = cells / HVC_PAD_DIR / f"{HVC_PAD_CELL}.magic.lef"
    assert src.is_file(), f"PDK 文件不存在：{src}（用 --pdk 或 DPM_PDK 指定 skywater-pdk 根目录）"
    text = src.read_text(errors="replace")
    text = text.replace("  CLASS BLOCK ;", "  CLASS PAD ;", 1)
    dst = build_dir / HVC_PAD_LEF
    dst.write_text(text)

    gpio_src = cells / GPIO_PAD_DIR / f"{GPIO_PAD_CELL}.lef"
    assert gpio_src.is_file(), f"PDK 文件不存在：{gpio_src}（用 --pdk 或 DPM_PDK 指定 skywater-pdk 根目录）"
    (build_dir / GPIO_PAD_LEF).write_text(_collapse_gpio_pin_ports(gpio_src.read_text(errors="replace")), encoding="utf-8")

    # STA 用的 IO Liberty：sky130_fd_io 只有 LEF/GDS，没有时序模型，这里从 LEF
    # 生成一份最小模型，供 padframe 顶层的时钟/IO delay 约束穿过 pad。
    (build_dir / IO_PAD_LIB).write_text(padframe_io_liberty(pdk), encoding="utf-8")

    # 电源/地 pad 在 Chisel 里没有逻辑端口，Yosys 只需要知道模块名；真实引脚由
    # OpenROAD 从 LEF 链接。空壳是构建产物，随派生 LEF 一起生成，仓库里不再有
    # 手写的 padframe Verilog。
    blackboxes = [
        "// 由 dpm-prepare-pdk 生成：padframe 电源/地 pad 的 Yosys blackbox 声明。",
        "// 这三个单元没有逻辑端口，只有版图上的电源/地引脚；OpenROAD 从 LEF 链接。",
        "",
    ]
    for cell in POWER_PAD_CELLS:
        blackboxes += [f"(* blackbox *)", f"module {cell} ();", "endmodule", ""]
    (build_dir / POWER_BLACKBOXES).write_text("\n".join(blackboxes), encoding="utf-8")
    return dst


def _link(src: Path, dst: Path) -> None:
    if dst.is_symlink() or dst.exists():
        dst.unlink()
    dst.symlink_to(src)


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
        name, block = macro_block(path)
        block = _patch_cell_lef(name, block)
        blocks.append(block)

    with dst.open("w") as stream:
        stream.write('VERSION 5.7 ;\nBUSBITCHARS "[]" ;\nDIVIDERCHAR "/" ;\n\n')
        if header:
            stream.write(header)
            stream.write("\n")
        stream.write("\n".join(blocks))
        stream.write("\nEND LIBRARY\n")
    return len(blocks)


def _patch_cell_lef(name: str, block: str) -> str:
    """修正已知的 PDK 单元 LEF/GDS 不一致。

    sky130_fd_sc_hs__dfrtp_1 的 CLK 引脚在 LEF 里是完整矩形
    (1.795..2.275, 1.310..1.775)，但 GDS 实际是 L 形：左上角
    (1.795..2.045, 1.640..1.780) 没有 li1（给内部 li1 留间距）。如果
    OpenROAD 按完整矩形在缺口处放 L1M1 via，via 的 li1 焊盘会伸进缺口，
    与单元内部 li1 产生 li.3。这里把 LEF 的 CLK 引脚改成与 GDS 一致的
    两块矩形，pin access 就会落在真实引脚金属内。
    """

    if name != "sky130_fd_sc_hs__dfrtp_1":
        return block
    old = """      LAYER li1 ;
        RECT 1.795000 1.310000 2.275000 1.775000 ;
        RECT 2.045000 1.775000 2.275000 1.780000 ;"""
    new = """      LAYER li1 ;
        RECT 1.795000 1.310000 2.275000 1.640000 ;
        RECT 2.045000 1.640000 2.275000 1.780000 ;"""
    return block.replace(old, new, 1)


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
