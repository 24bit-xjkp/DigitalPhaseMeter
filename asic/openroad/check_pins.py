#!/usr/bin/env python3
"""检查 DEF 里的 IO pin / pad 是否落在预期的边上。

用法：
    python3 asic/openroad/check_pins.py build/asic/openroad/01_floorplan.def
    python3 asic/openroad/check_pins.py --padframe build/asic/openroad/final.def

普通模式（无 --padframe）：期望的边来自环境变量 DPM_IO_SIDES（与 OpenROAD 的
config.tcl 读同一个变量），默认 "left right"。检查项：每个配置的边都有 pin；
未配置的边上没有 pin；没有 pin 落在 die 内部；PINS 声明的数量与实际解析到的
一致。

padframe 模式：顶层端口是 pad 的 PAD 键合焊盘，物理位置在 pad 中心附近而不是
die 边界。检查项：所有 sky130_fd_io__* pad 实例都贴在 die 的某条边上
（--pad-side any，四边环），所有 PINS 都有固定位置且在 die 内，PINS 数量与
实际解析一致。
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from collections import Counter

PLACED = re.compile(r"\+?\s*PLACED\s+\(\s*(-?[0-9.]+)\s+(-?[0-9.]+)\s*\)")
ALL_SIDES = ("top", "right", "bottom", "left")


def configured_sides() -> list[str]:
    """返回 DPM_IO_SIDES 配置的边；未设置时默认左右两边。"""

    raw = os.environ.get("DPM_IO_SIDES", "left right")
    sides = [token for token in raw.replace(",", " ").split() if token]
    if not sides:
        print("[check_pins] 错误：DPM_IO_SIDES 为空", file=sys.stderr)
        raise SystemExit(2)
    invalid = [side for side in sides if side not in ALL_SIDES]
    if invalid:
        print(
            f"[check_pins] 错误：DPM_IO_SIDES 含非法边 {invalid}，" f"只接受 {'/'.join(ALL_SIDES)}",
            file=sys.stderr,
        )
        raise SystemExit(2)
    return sides


COMPONENT = re.compile(
    r"^\s*-\s+(\S+)\s+(\S+)\s+\+\s+(FIXED|PLACED|COVER)\s+" r"\(\s*(-?[0-9.]+)\s+(-?[0-9.]+)\s*\)\s*(\S+)?",
    re.M,
)
# padframe 用到的 pad 单元尺寸（um）；东/西两列旋转后宽高互换。
PAD_SIZES = {
    "sky130_fd_io__top_gpio_ovtv2": (140.0, 200.0),
    "sky130_fd_io__top_power_hvc_wpadv2": (75.0, 200.0),
    "sky130_fd_io__top_power_lvc_wpad": (75.0, 198.0),
    "sky130_fd_io__top_ground_hvc_wpad": (75.0, 200.0),
}
PAD_PLACED = re.compile(
    r"\+\s+(FIXED|PLACED|COVER)\s+\(\s*(-?[0-9.]+)\s+(-?[0-9.]+)\s*\)",
    re.S,
)


def check_padframe(
    def_file: str, scale: int, die: tuple[float, float, float, float], side: str, tolerance: float, expected_pads: int
) -> int:
    """padframe 模式检查：pad 都在 die 边界上（四边环时为 any），PINS 都有固定位置。"""

    text = open(def_file, encoding="utf-8", errors="replace").read()
    lx, ly, ux, uy = die
    components = re.search(r"^COMPONENTS\s+\d+\s*;(.*?)^END\s+COMPONENTS", text, re.S | re.M)
    if not components:
        print("[check_pins] 找不到 COMPONENTS 段", file=sys.stderr)
        return 1
    pads: list[tuple[str, str, float, float, str]] = []
    for match in COMPONENT.finditer(components.group(1)):
        name, master, status, x, y, orient = match.groups()
        if master.startswith("sky130_fd_io__"):
            pads.append((name, master, float(x) / scale, float(y) / scale, orient or "N"))
    if not pads:
        print("[check_pins] 失败：没有找到 sky130_fd_io__* pad 实例", file=sys.stderr)
        return 1

    failed = False
    for name, master, x, y, orient in pads:
        width, height = PAD_SIZES.get(master, (140.0, 200.0))
        # 东/西两列旋转 90 度后 bbox 宽高互换。
        if orient.startswith("E") or orient.startswith("W") or orient.startswith("FE") or orient.startswith("FW"):
            width, height = height, width
        sides = {
            "bottom": abs(y - ly) <= tolerance,
            "top": abs(y + height - uy) <= tolerance,
            "left": abs(x - lx) <= tolerance,
            "right": abs(x + width - ux) <= tolerance,
        }
        on_side = any(sides.values()) if side == "any" else sides[side]
        inside = lx - tolerance <= x <= ux + tolerance and ly - tolerance <= y <= uy + tolerance
        if not on_side or not inside:
            where = "四边" if side == "any" else f"{side} 边"
            print(f"[check_pins] 失败：pad {name}（{master}）在 ({x:.2f},{y:.2f})，不在 {where}", file=sys.stderr)
            failed = True
    if expected_pads and len(pads) != expected_pads:
        print(f"[check_pins] 失败：pad 数量 {len(pads)}，期望 {expected_pads}", file=sys.stderr)
        failed = True

    pins_block = re.search(r"^PINS\s+(\d+)\s*;(.*?)^END\s+PINS", text, re.S | re.M)
    if not pins_block:
        print(f"[check_pins] 找不到 PINS 段：{def_file}", file=sys.stderr)
        return 1
    declared = int(pins_block.group(1))
    placed = 0
    for block in re.finditer(r"^\s*-\s+(\S+)\s+\+\s+NET\s+\S+.*?;", pins_block.group(2), re.S | re.M):
        placement = PAD_PLACED.search(block.group(0))
        if placement:
            placed += 1
            x = float(placement.group(2)) / scale
            y = float(placement.group(3)) / scale
            if not (lx - tolerance <= x <= ux + tolerance and ly - tolerance <= y <= uy + tolerance):
                print(f"[check_pins] 失败：pin {block.group(1)} 落在 die 外 ({x:.2f},{y:.2f})", file=sys.stderr)
                failed = True
        else:
            print(f"[check_pins] 失败：pin {block.group(1)} 没有固定位置", file=sys.stderr)
            failed = True
    if declared != placed:
        print(f"[check_pins] 失败：PINS 声明 {declared} 个，解析到 {placed} 个固定位置", file=sys.stderr)
        failed = True
    where = "四边" if side == "any" else f"{side} 边"
    print(f"[check_pins] padframe：die {ux - lx:.1f} x {uy - ly:.1f} um，" f"pad {len(pads)} 个（{where}），顶层 pin {placed} 个")
    if failed:
        return 1
    print(f"[check_pins] 通过：所有 pad 都在 {where}，所有顶层 pin 都在 die 内")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="检查 DEF 里的 IO pin / pad 是否落在配置的边上",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("def_file", help="floorplan 生成的 DEF")
    parser.add_argument(
        "--tolerance",
        type=float,
        default=1.0,
        help="判定 pin 位于边界上的容差（微米）",
    )
    parser.add_argument("--padframe", action="store_true", help="按 padframe 模式检查四边 pad 环")
    parser.add_argument(
        "--pad-side",
        choices=(*ALL_SIDES, "any"),
        default="any",
        help="padframe 模式下 pad 应集中的边；四边 pad 环用 any",
    )
    parser.add_argument("--expected-pads", type=int, default=0, help="padframe 模式下期望的 pad 数量（0 不检查）")
    args = parser.parse_args()

    text = open(args.def_file, encoding="utf-8", errors="replace").read()

    units = re.search(r"UNITS\s+DISTANCE\s+MICRONS\s+(\d+)\s*;", text)
    scale = int(units.group(1)) if units else 1000

    die = re.search(
        r"DIEAREA\s+\(\s*(-?\d+)\s+(-?\d+)\s*\)\s*\(\s*(-?\d+)\s+(-?\d+)\s*\)",
        text,
    )
    if not die:
        print(f"[check_pins] 找不到 DIEAREA：{args.def_file}", file=sys.stderr)
        return 1
    lx, ly, ux, uy = (int(value) / scale for value in die.groups())
    if args.padframe:
        return check_padframe(args.def_file, scale, (lx, ly, ux, uy), args.pad_side, args.tolerance, args.expected_pads)
    sides = configured_sides()

    pins_block = re.search(r"^PINS\s+(\d+)\s*;(.*?)^END\s+PINS", text, re.S | re.M)
    if not pins_block:
        print(f"[check_pins] 找不到 PINS 段：{args.def_file}", file=sys.stderr)
        return 1
    declared = int(pins_block.group(1))

    coordinates = [(float(match.group(1)) / scale, float(match.group(2)) / scale) for match in PLACED.finditer(pins_block.group(2))]

    counts: Counter[str] = Counter()
    examples: dict[str, list[str]] = {"top": [], "right": [], "bottom": [], "left": []}
    for x, y in coordinates:
        if abs(x - lx) <= args.tolerance:
            side = "left"
        elif abs(x - ux) <= args.tolerance:
            side = "right"
        elif abs(y - ly) <= args.tolerance:
            side = "bottom"
        elif abs(y - uy) <= args.tolerance:
            side = "top"
        else:
            side = "interior"
        counts[side] += 1
        if side in examples:
            examples[side].append(f"({x:.2f},{y:.2f})")

    print(f"[check_pins] die {ux - lx:.3f} x {uy - ly:.3f} um，" f"声明的 pin 数 {declared}，实际找到 {len(coordinates)}")
    for side in (*ALL_SIDES, "interior"):
        if counts[side]:
            print(f"  {side:8s}: {counts[side]:3d} 个")

    failed = False
    for side in sides:
        if counts[side] == 0:
            print(f"[check_pins] 失败：{side} 边没有 pin（DPM_IO_SIDES 要求有）", file=sys.stderr)
            failed = True
    for side in ALL_SIDES:
        if side not in sides and counts[side]:
            print(
                f"[check_pins] 失败：{side} 边有 {counts[side]} 个 pin，" f"但 DPM_IO_SIDES 只配置了 {'/'.join(sides)}",
                file=sys.stderr,
            )
            failed = True
    if counts["interior"]:
        print(
            f"[check_pins] 失败：{counts['interior']} 个 pin 不在 die 边界上",
            file=sys.stderr,
        )
        failed = True
    if declared != len(coordinates):
        print(
            f"[check_pins] 失败：PINS 声明 {declared} 个，解析到 {len(coordinates)} 个",
            file=sys.stderr,
        )
        failed = True
    if failed:
        return 1
    print(f"[check_pins] 通过：IO 已分布在 {' / '.join(sides)} 边")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
