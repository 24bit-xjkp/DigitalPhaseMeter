#!/usr/bin/env python3
"""用 KLayout 把 OpenROAD 的 routed DEF 与 sky130 单元 GDS 合并成最终版图。

OpenROAD 26Q4 的二进制不带 write_gds，因此最后一步用 KLayout 的 LEF/DEF 读取器：
DEF 里的标准单元实例从 PDK 的 ``cells/*/*.gds`` 取版图（顶层始终是 HD；硬宏模式
另给宏自己的 GDS），布线几何与 via 由 DEF/LEF 生成。DEF 的 LEF 层名会显式映射回
sky130 的 GDS 层号，避免走线落到 LEF 顺序的回退层。交付 GDS 默认写入 DEF 的
pin 金属（``--def-pins``）并用同层金属填掉 < 0.2um² 的 met3 小孔
（``--fill-met3-holes``）：pin 金属是真实版图的一部分，不写会让宏 pin 只剩走线
残端、DRC 报最小面积；小孔是 pin 与 pin-access 走线围出来的（sky130 m3.7）。
label、单元外框、obstruction/blockage 等辅助图层仍然不写。DRC/LVS 签核用
``uv run dpm-asic-signoff``（见 ``asic/README.md``）。

同时生成与 GDS 同名的 ``.lyp`` 图层配置文件，供 KLayout 查看时显示层名与可见性；
颜色不在文件里指定，由 KLayout 使用默认调色板分配。

用法示例：
    python3 asic/openroad/07_gds.py \
        --def build/asic/openroad/final.def \
        --output build/asic/openroad/dpm_asic.gds \
        --tech-lef build/asic/sky130_fd_sc_hd.tlef \
        --cells-lef build/asic/sky130_fd_sc_hd_cells.lef \
        --cells-dir /home/luo/skywater-pdk/.../sky130_fd_sc_hd/latest/cells
"""

from __future__ import annotations

import argparse
import glob
import os
import re
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

try:
    import klayout.db as kdb
except ImportError:  # pragma: no cover - 运行环境没有 KLayout Python 包时
    print(
        "[gds] 警告：没有找到 klayout Python 包（klayout.db），跳过 GDS 导出",
        file=sys.stderr,
    )
    raise SystemExit(2)

# LEF 层名 -> sky130 GDS 的 (layer, datatype)。
# KLayout 的 LEF/DEF 读取器在没有 layer map 时按 LEF 中的层顺序回退到 1/0、3/0、5/0 ...
# 生成 DEF 几何，和单元 GDS 里的 65/20、66/20、67/20、68/20 ... 完全分开，看起来就像
# “只有单元、没有连线”。这里显式映射布线层与 cut 层，保证 DEF 的走线/通过孔落回
# 工艺层。单元 GDS 自身的几何不受这张表影响。
SKY130_LEF_TO_GDS = {
    "li1": (67, 20),
    "mcon": (67, 44),
    "met1": (68, 20),
    "via": (68, 44),
    "met2": (69, 20),
    "via2": (69, 44),
    "met3": (70, 20),
    "via3": (70, 44),
    "met4": (71, 20),
    "via4": (71, 44),
    "met5": (72, 20),
}

# OVTV2 pad 内部的 predriver 子单元在 PDK GDS 自带一处 m1.3ab：
# 竖向窄条 m1 的右边缘 (34.005um) 与右侧宽 m1 的台阶边缘 (34.205um) 相隔
# 0.2um，小于 3um 宽金属边到普通金属边的 0.28um 间距要求；窄条上的 via 又
# 要求 0.085um 的 m1 包围，单纯收窄窄条会触发 via.4a/5a。这里把窄条整体
# 收窄 0.105um，并把宽 m1 的台阶顶点下移一小段（顶边 22.065 -> 22.025um），
# 在不改动连接关系与 via 包围的前提下满足 m1.3ab。四个旋转方向的 pad 共用
# 同一个子单元定义，改单元主版图即可同时覆盖。
PAD_PREDRIVER_CELL = "sky130_fd_io__gpio_ovtv2_pdpredrvr_strong_i2c_fix_leak_fix"

# 查看用的图层配置：(layer, datatype) -> (名称, 默认显示)。
# 层号/名称与 sky130 PDK 的 docs/rules/gds_layers.csv 对应。颜色不在 .lyp 里指定，
# 由 KLayout 按默认调色板自动分配；默认隐藏 implant、pin/label/short、areaid、
# 单元边界与放置阻挡，避免全芯片视图过密。
#
# 这里登记的是流程实际会合并的三类库的并集：sky130_fd_sc_hd（顶层逻辑）、
# sky130_fd_sc_hs（PhaseMeter 硬宏）与 sky130_fd_io（padframe 的 IO pad）。
# 同一个 GDS 层号在不同库里含义相同，表因此只按 (layer, datatype) 去重：
# HS 的 lvtn（低阈值注入）、IO 的 pad/padCenter/hvi/dnwell、pad 单元的
# resistor/gate/cut、met*.short/pin/label 与 areaid.* 都在下面登记。
DISPLAY_LAYERS = {
    # 阱与注入
    (64, 5): ("nwell.label", False),
    (64, 16): ("nwell.pin", False),
    (64, 18): ("dnwell", False),
    (64, 20): ("nwell", True),
    (64, 59): ("pwell.label", False),
    (75, 20): ("hvi", False),
    (78, 44): ("hvtp", False),
    (93, 44): ("nsdm", False),
    (94, 20): ("psdm", False),
    (125, 44): ("lvtn", False),
    # 有源区、多晶硅与接触孔
    (65, 13): ("diff.resistor", False),
    (65, 14): ("diff.cut", False),
    (65, 20): ("diff", True),
    (65, 44): ("tap", True),
    (66, 5): ("poly.label", False),
    (66, 9): ("poly.gate", False),
    (66, 13): ("poly.resistor", False),
    (66, 14): ("poly.cut", False),
    (66, 15): ("poly.short", False),
    (66, 16): ("poly.pin", False),
    (66, 20): ("poly", True),
    (66, 44): ("licon1", True),
    (67, 5): ("li1.label", False),
    (67, 15): ("li1.short", False),
    (67, 16): ("li1.pin", False),
    (67, 20): ("li1", True),
    (67, 44): ("mcon", True),
    # 金属与通孔（met*.label/pin/short/block 出现在 IO pad 单元里）
    (68, 5): ("met1.label", False),
    (68, 15): ("met1.short", False),
    (68, 16): ("met1.pin", False),
    (68, 20): ("met1", True),
    (68, 44): ("via", True),
    (69, 5): ("met2.label", False),
    (69, 15): ("met2.short", False),
    (69, 16): ("met2.pin", False),
    (69, 20): ("met2", True),
    (69, 44): ("via2", True),
    (70, 5): ("met3.label", False),
    (70, 15): ("met3.short", False),
    (70, 16): ("met3.pin", False),
    (70, 20): ("met3", True),
    (70, 44): ("via3", True),
    (71, 5): ("met4.label", False),
    (71, 15): ("met4.short", False),
    (71, 16): ("met4.pin", False),
    (71, 20): ("met4", True),
    (71, 44): ("via4", True),
    (72, 5): ("met5.label", False),
    (72, 10): ("met5.block", False),
    (72, 15): ("met5.short", False),
    (72, 16): ("met5.pin", False),
    (72, 20): ("met5", True),
    # 钝化与 pad 标识（IO 库）
    (76, 20): ("pad", True),
    (81, 20): ("padCenter", False),
    (81, 6): ("areaid.sf", False),
    (81, 8): ("areaid.sr", False),
    (81, 19): ("areaid.ed", False),
    (81, 63): ("areaid.hl", False),
    # 其他工艺/标识层
    (82, 64): ("capacitor", False),
    (83, 44): ("text", False),
    (95, 20): ("npc", False),
    (81, 4): ("areaid.sc", False),
    (81, 23): ("areaid.de", False),
    (122, 16): ("pwell.pin", False),
    (236, 0): ("cell.boundary", False),
    # KLayout 的 LEF/DEF 读取器把 DEF 的 placement blockage 写在 14/0；
    # 它不是工艺层，只在查看时用于定位宏的 keepout。
    (14, 0): ("placement.blockage", False),
}


def write_lyp(path: Path, present_layers: set[tuple[int, int]]) -> None:
    """生成 KLayout 图层配置文件；只写层名/可见性，颜色交给 KLayout 默认调色板。"""
    root = ET.Element("layer-properties")
    known: set[tuple[int, int]] = set()

    def add_entry(name: str, layer: int, datatype: int, visible: bool) -> None:
        properties = ET.SubElement(root, "properties")
        ET.SubElement(properties, "visible").text = "true" if visible else "false"
        ET.SubElement(properties, "name").text = name
        ET.SubElement(properties, "source").text = f"{layer}/{datatype}@1"

    for key in sorted(DISPLAY_LAYERS):
        if key not in present_layers:
            continue
        known.add(key)
        name, visible = DISPLAY_LAYERS[key]
        add_entry(name, key[0], key[1], visible)

    # 以后 PDK 若新增未登记的层，仍然给一个默认隐藏的条目，避免查看时出现无名层。
    for layer, datatype in sorted(present_layers - known):
        add_entry(f"{layer}/{datatype}", layer, datatype, False)

    path.parent.mkdir(parents=True, exist_ok=True)
    ET.indent(root, space=" ")
    ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)


def patch_lef_foreign_names(lef_files: list[str], cell_gds: list[str], workdir: str) -> tuple[list[str], list[tuple[str, str]]]:
    """把 LEF 里对不上单元 GDS 顶层名的 ``FOREIGN`` 改写成 MACRO 名。

    KLayout 的 DEF 读取器按 LEF 的 FOREIGN 名在 ``macro_layout_files`` 里找单元版图。
    sky130 HS 库里的 diode 与 fill_diode 在 open_pdks re-export 后，GDS 顶层名是
    ``sky130_fd_sc_hs__*``，但 LEF 的 FOREIGN 仍是 PDK 内部名 ``scs8hs_*``；KLayout
    找不到时就建一个空单元，这几个器件在合并出的 GDS 里**没有版图几何**（magic 读
    这样的 GDS 会因“用了未定义的单元”直接失败）。把 FOREIGN 改写成 MACRO 名后
    KLayout 就能取到真实版图。

    只在“FOREIGN 名没有对应单元 GDS”时改写，FOREIGN 与 GDS 名本来就一致的库不受
    影响。改写后的 LEF 副本写进 ``workdir``，返回副本路径列表与被改写的 (MACRO, 原名)。
    """

    layout_names = {os.path.splitext(os.path.basename(path))[0] for path in cell_gds}
    patched: list[str] = []
    changed: list[tuple[str, str]] = []
    for path in lef_files:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
        blocks = re.split(r"(?m)^(?=MACRO\s)", text)
        for index, block in enumerate(blocks):
            match = re.match(r"MACRO\s+(\S+)", block)
            if not match:
                continue
            macro = match.group(1)

            def repl(foreign_match: re.Match[str], macro: str = macro) -> str:
                foreign = foreign_match.group(2)
                if foreign != macro and foreign not in layout_names:
                    changed.append((macro, foreign))
                    return f"{foreign_match.group(1)}FOREIGN {macro} ;"
                return foreign_match.group(0)

            blocks[index] = re.sub(r"(?m)^(\s*)FOREIGN\s+(\S+)\s*;", repl, block)
        target = Path(workdir) / os.path.basename(path)
        target.write_text("".join(blocks), encoding="utf-8")
        patched.append(str(target))
    return patched, changed


def fill_met3_holes(layout: "kdb.Layout", cell: "kdb.Cell", met3_layer: int, max_area_um2: float = 0.2) -> int:
    """用 met3 金属填掉顶层单元（含子单元）里面积小于 ``max_area_um2`` 的孔。

    sky130 的 m3.7 要求金属孔面积 >= 0.2um²。宏 pin 与内部 pin-access 走线在
    右边缘会围出 ~0.18um² 的小孔：孔被同一块（同一网络的）金属完全包围，用
    同层金属填实既不改连接关系，也不会引入新的间距问题。只填顶层单元里的孔，
    子单元的孔由各自的 GDS 流程负责（宏单独出 GDS 时它就是顶层）。
    """

    region = kdb.Region(cell.begin_shapes_rec(met3_layer))
    region.merge()
    holes = region.holes()
    filled = 0
    for polygon in holes.each():
        if polygon.area() * layout.dbu * layout.dbu < max_area_um2:
            cell.shapes(met3_layer).insert(polygon)
            filled += 1
    return filled


def fix_pad_cell_m1_spacing(layout: "kdb.Layout") -> int:
    """修正 OVTV2 pad 内部 predriver 子单元的 m1.3ab（PDK 版图缺陷）。

    只改 ``PAD_PREDRIVER_CELL`` 里的三处 met1 几何，坐标基于本仓库 PDK 的
    OVTV2 GDS（1nm dbu）：

    * 竖向窄条 (33.340,17.165)-(34.005,22.495) 的右边缘收到 33.900um；
    * 宽金属的矩形 (34.205,21.425)-(37.680,22.065) 顶边降到 22.025um；
    * 宽金属多边形去掉 (34.205,22.065) 顶点，使斜边从 (34.205,22.025) 开始。

    这保持窄条与四个 via pad 的重叠（连接关系不变），并把窄条与宽金属的
    最小间距从 0.2um 提升到 0.305um；宽金属一侧的 via/mcon 包围也不受影响。
    返回修改的形状数；找不到目标单元或形状时返回 0。
    """

    if abs(layout.dbu - 0.001) > 1e-9:
        raise RuntimeError(f"fix_pad_cell_m1_spacing 需要 1nm dbu，当前 {layout.dbu}")
    cell = layout.cell(PAD_PREDRIVER_CELL)
    if cell is None:
        return 0
    met1 = layout.find_layer(68, 20)
    if met1 is None:
        return 0
    shapes = cell.shapes(met1)
    # 先收集待改形状（拷贝几何），再逐个重新遍历替换。KLayout 的 Shape 句柄
    # 在 erase/insert 后可能失效，不能在同一个迭代里连续修改多个形状。
    targets: list[tuple["kdb.Polygon", list["kdb.Polygon"]]] = []
    for shape in shapes.each():
        if not (shape.is_polygon() or shape.is_box()):
            continue
        polygon = shape.polygon
        box = polygon.bbox()
        replacement: list[kdb.Polygon] | None = None
        if box == kdb.Box(33340, 17165, 34005, 22495):
            region = kdb.Region(polygon) - kdb.Region(kdb.Box(33900, 17155, 34015, 22505))
            replacement = [kdb.Polygon(p) for p in region.merged().each()]
        elif box == kdb.Box(34205, 21425, 37680, 22065):
            region = kdb.Region(polygon) - kdb.Region(kdb.Box(34205, 22025, 37680, 22065))
            replacement = [kdb.Polygon(p) for p in region.merged().each()]
        elif box == kdb.Box(33460, 15665, 39555, 24855):
            points = [(point.x, point.y) for point in polygon.each_point_hull()]
            if (34205, 22065) not in points:
                continue
            replacement = [kdb.Polygon([kdb.Point(x, y) for x, y in points if (x, y) != (34205, 22065)])]
        if replacement is not None:
            targets.append((kdb.Polygon(polygon), replacement))
    changed = 0
    for original, replacement in targets:
        for shape in list(shapes.each()):
            if not (shape.is_polygon() or shape.is_box()) or shape.polygon != original:
                continue
            shapes.erase(shape)
            for piece in replacement:
                shapes.insert(piece)
            changed += 1
            break
    return changed


def main() -> int:
    parser = argparse.ArgumentParser(
        description="用 KLayout 把 DEF 与 sky130 单元 GDS 合并成最终版图",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--def", dest="def_file", required=True, help="OpenROAD 输出的 DEF")
    parser.add_argument("--output", required=True, help="输出的 GDS")
    parser.add_argument(
        "--lyp",
        default=argparse.SUPPRESS,
        help="输出的 KLayout 图层配置；省略时与 GDS 同名",
    )
    parser.add_argument("--tech-lef", required=True, help="PDK 技术 LEF")
    parser.add_argument("--cells-lef", required=True, help="合并后的单元 LEF")
    parser.add_argument(
        "--cells-dir",
        action="append",
        required=True,
        help="PDK 单元 GDS 目录（可重复；padframe 模式追加 IO pad 目录）",
    )
    parser.add_argument(
        "--io-lef",
        action="append",
        default=[],
        help="IO/pad 单元的 LEF（可重复；padframe 模式使用）",
    )
    parser.add_argument("--macro-lef", help="硬宏 block 的 LEF 抽象（硬宏流程需要）")
    parser.add_argument("--macro-gds", help="硬宏 block 单独合并出的 GDS（含与 LEF 同名的顶层单元）")
    parser.add_argument(
        "--def-pins",
        action="store_true",
        help="把 DEF 的 pin 金属按 drawing 层写进 GDS（默认不写；用于补全版图做 DRC 复核）",
    )
    parser.add_argument(
        "--fill-met3-holes",
        action="store_true",
        help="用 met3 填掉面积 < 0.2um² 的小孔（sky130 m3.7），默认不填",
    )
    parser.add_argument(
        "--fix-pad-m1-spacing",
        action="store_true",
        help="修正 PDK OVTV2 pad 内部 predriver 子单元的 m1.3ab（padframe 用）",
    )
    args = parser.parse_args()

    if not os.path.exists(args.def_file):
        print(f"[gds] 错误：{args.def_file} 不存在", file=sys.stderr)
        return 1

    lef_files = [args.tech_lef, args.cells_lef, *args.io_lef]
    cell_dirs = list(args.cells_dir)
    if args.macro_lef:
        lef_files.append(args.macro_lef)
    if args.macro_gds and not os.path.exists(args.macro_gds):
        print(f"[gds] 错误：{args.macro_gds} 不存在", file=sys.stderr)
        return 1
    for path in lef_files:
        if not os.path.exists(path):
            print(f"[gds] 错误：{path} 不存在", file=sys.stderr)
            return 1

    cell_gds = []
    if args.macro_gds:
        # 宏在 DEF 里是 CLASS BLOCK 的实例，KLayout 的 macro_resolution_mode=2
        # 按单元名从 macro_layout_files 里找它的真实版图。
        cell_gds.append(args.macro_gds)
    for cells_dir in cell_dirs:
        found = sorted(glob.glob(os.path.join(cells_dir, "*", "*.gds")))
        if not found:
            print(f"[gds] 错误：{cells_dir} 下没有单元 GDS", file=sys.stderr)
            return 1
        cell_gds.extend(found)
    if not cell_gds:
        print(f"[gds] 错误：{args.cells_dir} 下没有单元 GDS", file=sys.stderr)
        return 1

    # KLayout 按 FOREIGN 名找单元版图；把对不上 GDS 顶层名的 FOREIGN 改写成 MACRO 名
    # （见 patch_lef_foreign_names），否则 diode/fill_diode 会是空单元。
    lef_tempdir = tempfile.TemporaryDirectory(prefix="dpm_gds_lef_")
    lef_files, foreign_fixes = patch_lef_foreign_names(lef_files, cell_gds, lef_tempdir.name)
    for macro, foreign in foreign_fixes:
        print(f"[gds] LEF FOREIGN 名修正：{macro}（LEF 原为 {foreign}）")

    options = kdb.LoadLayoutOptions()
    # macro 几何来自 macro_layout_files，LEF 里找不到 MACRO 是预期情况，
    # 关掉 KLayout 的这类告警（真正影响几何的错误仍会以异常/空版图暴露）
    options.warn_level = 0
    config = options.lefdef_config
    config.lef_files = lef_files
    # 2 = 不用 LEF 几何生成宏，改用 macro_layout_files 里 GDS 的真实版图
    config.macro_resolution_mode = 2
    config.macro_layout_files = cell_gds
    config.dbu = 0.001
    config.read_lef_with_def = False

    # 把 DEF 的布线/cut 层映射到 sky130 的真实 GDS 层号（见文件头说明）
    config.layer_map.clear()
    for lef_name, (layer, datatype) in SKY130_LEF_TO_GDS.items():
        config.layer_map.map(f"{lef_name}: {layer}/{datatype}")

    # 交付版图只保留工艺几何：pin 由 --def-pins 显式写入（真实金属），
    # label、LEF obstruction/fill 与单元外框等辅助图层不写
    # （单元 GDS 里的 label 仍原样保留）。DEF 的 placement blockage 由读取器
    # 单独写在 14/0，不受 produce_blockages 控制；它不是工艺层，查看配置里
    # 以 placement.blockage 的名字隐藏显示。
    config.produce_cell_outlines = False
    config.produce_pins = args.def_pins
    config.produce_labels = False
    config.produce_lef_pins = False
    config.produce_lef_labels = False
    config.produce_obstructions = False
    config.produce_blockages = False
    config.produce_fills = False

    layout = kdb.Layout()
    layout.read(args.def_file, options)
    top = layout.top_cell()
    if top is None:
        print("[gds] 错误：读取 DEF 后没有顶层单元", file=sys.stderr)
        return 1
    if args.def_pins:
        # KLayout 把 DEF pin 形状写在 drawing datatype + 2（sky130 为 xx/22）上；
        # pin 金属是真实版图的一部分，需要落回 drawing 层（xx/20），否则 DRC
        # 看不到 pin 金属（宏 met3 pin 会报最小面积、顶层也连不上 pin）。
        moved = 0
        for layer in (67, 68, 69, 70, 71, 72):
            source = layout.find_layer(layer, 22)
            if source is None:
                continue
            target = layout.find_layer(layer, 20)
            if target is None:
                target = layout.layer(layer, 20)
            boxes = [shape for shape in top.shapes(source)]
            for shape in boxes:
                top.shapes(target).insert(shape)
                moved += 1
            top.shapes(source).clear()
        print(f"[gds] DEF pin 形状搬到 drawing 层：{moved} 个")
    if args.fill_met3_holes:
        met3 = layout.find_layer(70, 20)
        if met3 is None:
            met3 = layout.layer(70, 20)
        filled = fill_met3_holes(layout, top, met3)
        print(f"[gds] 填掉 met3 小孔：{filled} 个（< 0.2um²）")
    if args.fix_pad_m1_spacing:
        fixed = fix_pad_cell_m1_spacing(layout)
        print(f"[gds] 修复 OVTV2 pad 单元内部 m1 间距：{fixed} 个形状")
    layout.write(args.output)

    # 以写出的文件为准建立 .lyp：DEF 读取器可能在内存里留下空的 pin/label 层，
    # 这些层不会被写进 GDS，不该出现在查看配置里。
    written = kdb.Layout()
    written.read(args.output)
    present_layers = {(written.get_info(li).layer, written.get_info(li).datatype) for li in written.layer_indexes()}
    lyp = getattr(args, "lyp", None)
    lyp_path = Path(lyp) if lyp else Path(args.output).with_suffix(".lyp")
    write_lyp(lyp_path, present_layers)

    bbox = top.bbox()
    print(
        f"[gds] 顶层单元 {top.name}，bbox {bbox.width() * layout.dbu:.3f} x "
        f"{bbox.height() * layout.dbu:.3f} um，"
        f"{layout.cells()} 个单元，输出 {args.output} "
        f"({os.path.getsize(args.output) / 1e6:.1f} MB) 和 {lyp_path}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
