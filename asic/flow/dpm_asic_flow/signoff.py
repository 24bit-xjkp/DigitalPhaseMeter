"""`dpm-asic-signoff`：对 ASIC 流程产物做 DRC / LVS / IR / EM 分析。

本模块把三套签核工具串起来，全部输入都来自 `dpm-asic-flow` 的产物：

* **layout DRC**：magic（sky130A tech，CIF 风格规则）与 KLayout 的 sky130
  官方 DRC runset（`sky130A_mr.drc`，FEOL/BEOL/offgrid 全开）；
* **LVS**：magic 从 DEF + LEF 提取顶层连线（标准单元作为 blackbox），
  netgen 与 OpenROAD 写出的门级网表比对；
* **IR / EM**：OpenROAD psm 在 final DB 的 PDN 上求节点电压与分段电流。

两种交付形态对应 `--design`：

* `hd450`：整片 sky130 HD，dspClock 450MHz（默认流程）；
* `macro675`：675MHz 混合流程——顶层 HD + PhaseMeter HS 硬宏。该选项会同时
  分析顶层和宏 block（宏 block 的 DRC/LVS/IR/EM 用 HS 库与宏自己的 DB）。

设计数据默认取最近一次 `dpm-asic-flow` 的 `build/asic/openroad` 与
`build/asic/macro`，也可以用 `--run-dir` 指向保存下来的快照（本仓库的分析
快照在 `build/asic/signoff/<design>/`）。

用法::

    uv run dpm-asic-signoff --design hd450
    uv run dpm-asic-signoff --design macro675 --run-dir build/asic/signoff/macro675

工具默认在 PATH 中找，找不到时回退到 `~/Toolchains/<tool>/bin`；PDK 的
magic/netgen/KLayout 派生文件从 `--pdk-root`（默认 `~/open-pdks/sources`）读取，
HD/HS 的 LEF、liberty 与单元 GDS 从 `--pdk`（默认 `~/skywater-pdk`）读取。

注意（结论口径）：

* DRC 在 `dpm-asic-flow` 合并出的 GDS 上做。该 GDS 是版图视图：不写 DEF
  pin/label，因此宏的 met3 pin 只剩走线残端，KLayout/magic 会报 met3 最小面积
  一类的“版图不完整”错误；这些在真实 mask（含 pin 金属）下不一定存在。
* LVS 是**顶层连线**签核：标准单元/宏按 LEF 黑盒处理，不做单元内部
  （晶体管级）比对；VNB/VPB 等 well pin 在两侧都丢弃。
* IR/EM 用 `-source_type FULL`（所有 met5 节点视为理想电源），没有 pad/bump
  模型，属于乐观口径；sky130 的 PDK 规则文件不提供 EM 电流密度限制，psm 只
  输出分段电流，不做 limit 判据。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

from .paths import CORNERS, RepoPaths, find_repo_root

# 顶层 LVS 时两侧都丢弃的 well pin（sky130 的 well/substrate 不是顶层连线的一部分）
WELL_PINS = {"VNB", "VPB"}

# 电源网络名（psm 与门级网表的对应关系）
POWER_HIGH = {"VPWR", "VDD", "VDDPE", "VDDCE", "VPB"}
POWER_LOW = {"VGND", "VSS", "VSSE", "VNB"}

DEFAULT_PDK = Path.home() / "skywater-pdk"
DEFAULT_PDK_ROOT = Path.home() / "open-pdks" / "sources"

VDD_NOMINAL = 1.8


# ---------------------------------------------------------------------------
# 工具定位与执行
# ---------------------------------------------------------------------------


def find_tool(name: str, env_var: str, fallbacks: list[Path]) -> Path | None:
    """按环境变量、PATH、候选路径的顺序定位一个可执行文件。"""

    value = os.environ.get(env_var)
    if value:
        path = Path(value).expanduser()
        if path.is_file():
            return path
        candidate = path / "bin" / name
        if candidate.is_file():
            return candidate
    found = shutil.which(name)
    if found:
        return Path(found)
    for candidate in fallbacks:
        if candidate.is_file():
            return candidate
    return None


def run(command: list[str], log_path: Path, cwd: Path, env: dict[str, str] | None = None) -> int:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    merged = dict(os.environ)
    if env:
        merged.update(env)
    with log_path.open("w") as log:
        data = subprocess.run(command, cwd=cwd, env=merged, stdout=log, stderr=subprocess.STDOUT, text=True)
    return data.returncode


def need(path: Path, what: str) -> Path:
    if not path.exists():
        raise SystemExit(f"缺少{what}：{path}")
    return path


# ---------------------------------------------------------------------------
# DRC
# ---------------------------------------------------------------------------

MAGIC_DRC_TCL = r"""
gds read $::env(DPM_GDS)
load $::env(DPM_TOP) -d
select top cell
drc euclidean on
drc check
drc catchup
puts "DPM_COUNTS=[drc listall count]"
set n 0
foreach entry [drc listall count] {
    if {[lindex $entry 0] eq $::env(DPM_TOP)} { set n [lindex $entry 1] }
}
for {set i 1} {$i <= $n} {incr i} { drc find $i }
puts "DPM_DRC_DONE"
quit -noprompt
"""


def parse_magic_drc(log: Path, top: str) -> dict:
    text = log.read_text(errors="replace")
    counts: dict[str, int] = {}
    match = re.search(r"DPM_COUNTS=(.*)", text)
    if match:
        for cell, number in re.findall(r"\{([^{}]+?)\s+(\d+)\}", match.group(1)):
            counts[cell.strip()] = int(number)
    rules: dict[str, int] = {}
    current = None
    for line in text.splitlines():
        if line.startswith("Error area #"):
            current = "unknown"
            continue
        if current is not None:
            stripped = line.strip()
            if not stripped or stripped.startswith("There aren't"):
                current = None
                continue
            rule = re.search(r"\(([a-zA-Z0-9_.]+)\)\s*$", stripped)
            name = rule.group(1) if rule else stripped
            rules[name] = rules.get(name, 0) + 1
            current = None
    return {"cell_errors": counts, "top": top, "top_errors": counts.get(top, 0), "top_rules": rules}


def run_magic_drc(work: Path, gds: Path, top: str, magic: Path, magicrc: Path, env: dict[str, str]) -> dict:
    tcl = work / "magic_drc.tcl"
    tcl.write_text(MAGIC_DRC_TCL)
    log = work / "magic_drc.log"
    code = run(
        [str(magic), "-dnull", "-noconsole", "-rcfile", str(magicrc), str(tcl)], log, work, {**env, "DPM_GDS": str(gds), "DPM_TOP": top}
    )
    result = parse_magic_drc(log, top)
    result["exit_code"] = code
    result["log"] = str(log)
    return result


def run_klayout_drc(work: Path, gds: Path, deck: Path, klayout: Path, threads: int = 16) -> dict:
    report = work / "klayout_drc.xml"
    command = [
        str(klayout),
        "-b",
        "-r",
        str(deck),
        "-rd",
        f"input={gds}",
        "-rd",
        f"report={report}",
        "-rd",
        "feol=true",
        "-rd",
        "beol=true",
        "-rd",
        "offgrid=true",
        "-rd",
        f"thr={threads}",
    ]
    log = work / "klayout_drc.log"
    code = run(command, log, work)
    by_rule: dict[str, int] = {}
    by_cell: dict[str, int] = {}
    items: list[dict] = []
    if report.exists():
        root = ET.parse(report).getroot()
        items_node = root.find("items")
        for item in (items_node.findall("item") if items_node is not None else []):
            category = (item.findtext("category") or "").strip("'")
            cell = item.findtext("cell") or ""
            value_node = item.find("values/value")
            value = value_node.text if value_node is not None else ""
            by_rule[category] = by_rule.get(category, 0) + 1
            by_cell[cell] = by_cell.get(cell, 0) + 1
            items.append({"cell": cell, "rule": category, "geometry": value})
    return {
        "exit_code": code,
        "report": str(report),
        "log": str(log),
        "total": len(items),
        "by_rule": by_rule,
        "by_cell": by_cell,
        "items": items[:200],
    }


# ---------------------------------------------------------------------------
# LVS
# ---------------------------------------------------------------------------

MAGIC_EXTRACT_TCL = r"""
lef read $::env(DPM_TECH_LEF)
foreach lef $::env(DPM_CELL_LEFS) { lef read $lef }
def read $::env(DPM_DEF)
load $::env(DPM_TOP) -d
select top cell
extract do local
extract all
ext2spice lvs
ext2spice -o $::env(DPM_SPICE)
puts "DPM_EXTRACT_DONE"
quit -noprompt
"""


def strip_def_blockages(src: Path, dst: Path) -> Path:
    """magic 的 DEF 读取器不接受 placement blockage，LVS 前先删掉 BLOCKAGES 段。"""

    lines = src.read_text(errors="replace").splitlines()
    kept: list[str] = []
    skip = False
    for line in lines:
        if line.startswith("BLOCKAGES"):
            skip = True
            continue
        if skip:
            if line.startswith("END BLOCKAGES"):
                skip = False
            continue
        kept.append(line)
    dst.write_text("\n".join(kept) + "\n")
    return dst


def extract_layout(
    work: Path, magic: Path, magicrc: Path, tech_lef: Path, cell_lefs: list[Path], def_file: Path, top: str, env: dict[str, str]
) -> Path:
    clean_def = strip_def_blockages(def_file, work / f"{top}_noblk.def")
    spice = work / "layout.spice"
    tcl = work / "extract.tcl"
    tcl.write_text(MAGIC_EXTRACT_TCL)
    command = [str(magic), "-dnull", "-noconsole", "-rcfile", str(magicrc), str(tcl)]
    code = run(
        command,
        work / "extract.log",
        work,
        {
            **env,
            "DPM_TECH_LEF": str(tech_lef),
            "DPM_CELL_LEFS": " ".join(str(p) for p in cell_lefs),
            "DPM_DEF": str(clean_def),
            "DPM_TOP": top,
            "DPM_SPICE": str(spice),
        },
    )
    if code != 0 or not spice.exists():
        raise SystemExit(f"magic 提取失败（exit {code}），见 {work / 'extract.log'}")
    return spice


def parse_layout_spice(path: Path) -> tuple[dict[str, list[str]], str, list[str]]:
    """解析 magic 写出的层次 SPICE：返回 (单元→pin 顺序, 顶层单元名, 顶层 pin 顺序)。"""

    cells: dict[str, list[str]] = {}
    current: str | None = None
    header = False
    for line in path.read_text(errors="replace").splitlines():
        match = re.match(r"^\.subckt\s+(\S+)\s*(.*)$", line)
        if match:
            current = match.group(1)
            cells[current] = match.group(2).split()
            header = True
            continue
        if line.startswith("+") and header and current:
            cells[current].extend(line[1:].split())
            continue
        if line.strip():
            header = False
        if line.startswith(".ends"):
            current = None
            header = False
    first = path.read_text(errors="replace").splitlines()[0] if path.exists() else ""
    match = re.search(r"created from (\S+)\.ext", first)
    top = match.group(1) if match and match.group(1) in cells else next(reversed(cells))
    return cells, top, cells[top]


def filter_layout_spice(src: Path, dst: Path, drop_pins: set[str] = WELL_PINS) -> None:
    logical: list[str] = []
    for raw in src.read_text(errors="replace").splitlines():
        line = raw.rstrip("\n")
        if line.startswith("+") and logical:
            logical[-1] += " " + line[1:].strip()
        else:
            logical.append(line)
    cells: dict[str, list[str]] = {}
    for line in logical:
        match = re.match(r"^\.subckt\s+(\S+)\s*(.*)$", line)
        if match:
            cells[match.group(1)] = match.group(2).split()
    keep = {cell: [pin for pin in pins if pin not in drop_pins] for cell, pins in cells.items()}
    out: list[str] = []
    for line in logical:
        match = re.match(r"^\.subckt\s+(\S+)\s*(.*)$", line)
        if match:
            out.append(f".subckt {match.group(1)} " + " ".join(keep[match.group(1)]))
            continue
        if line.startswith("X"):
            tokens = line.split()
            cell = tokens[-1]
            if cell in cells:
                old_pins = cells[cell]
                nets = tokens[1:-1]
                if len(nets) == len(old_pins):
                    nets = [n for n, p in zip(nets, old_pins) if p not in drop_pins]
                    out.append(" ".join(tokens[:1] + nets + [cell]))
                    continue
        out.append(line)
    dst.write_text("\n".join(out) + "\n")


def parse_verilog(path: Path) -> tuple[str, list[str], list[tuple[str, str]], list[tuple[str, str, dict[str, str]]]]:
    text = path.read_text(errors="replace")
    match = re.search(r"module\s+(\S+)\s*\((.*?)\)\s*;", text, re.S)
    if not match:
        raise SystemExit(f"在 {path} 里找不到 module 头")
    top = match.group(1)
    ports = [p.strip() for p in match.group(2).replace("\n", " ").split(",") if p.strip()]
    body = text[match.end() :]
    bits: dict[str, list[str]] = {}
    for decl in re.finditer(r"(?m)^\s*(?:input|output|inout)\s*\[\s*(\d+)\s*:\s*(\d+)\s*\]\s*(\w+)\s*;", body):
        hi, lo, name = int(decl.group(1)), int(decl.group(2)), decl.group(3)
        bits[name] = [f"{name}[{i}]" for i in range(min(hi, lo), max(hi, lo) + 1)]
    ports = [bit for port in ports for bit in bits.get(port, [port])]
    aliases = [(a.group(1), a.group(2)) for a in re.finditer(r"assign\s+([^\s=]+)\s*=\s*([^\s;]+)\s*;", body)]
    instances: list[tuple[str, str, dict[str, str]]] = []
    pattern = re.compile(r"^[ \t]*([A-Za-z_][\w$]*)[ \t]+(\S+)[ \t]*\((.*?)\)[ \t]*;", re.M | re.S)
    for inst in pattern.finditer(body):
        cell, name, conns = inst.group(1), inst.group(2), inst.group(3)
        pmap: dict[str, str] = {}
        for conn in re.finditer(r"\.([A-Za-z0-9_\[\]]+)\s*\(([^()]*)\)", conns):
            pin, value = conn.group(1), conn.group(2).strip()
            if value.startswith("{") and value.endswith("}"):
                items = [v.strip() for v in value[1:-1].split(",") if v.strip()]
                if len(items) > 1:
                    # 端口是 {msb, ..., lsb} 拼接：展开成 busname[i]
                    for index, net in enumerate(items):
                        pmap[f"{pin}[{len(items) - 1 - index}]"] = net
                    continue
            if value:
                pmap[pin] = value
        instances.append((cell, name, pmap))
    return top, ports, aliases, instances


def parse_def_components(path: Path) -> list[tuple[str, str]]:
    comps: list[tuple[str, str]] = []
    active = False
    for line in path.read_text(errors="replace").splitlines():
        if line.startswith("COMPONENTS"):
            active = True
            continue
        if active:
            if line.startswith("END COMPONENTS"):
                break
            match = re.match(r"^\s*-\s+(\S+)\s+(\S+)\s", line)
            if match:
                comps.append((match.group(1), match.group(2)))
    return comps


class _UnionFind:
    def __init__(self) -> None:
        self.parent: dict[str, str] = {}

    def find(self, name: str) -> str:
        self.parent.setdefault(name, name)
        while self.parent[name] != name:
            self.parent[name] = self.parent[self.parent[name]]
            name = self.parent[name]
        return name

    def union(self, left: str, right: str) -> None:
        a, b = self.find(left), self.find(right)
        if a != b:
            self.parent[a] = b


def build_schematic(layout_spice: Path, netlist: Path, def_file: Path, top: str, out: Path) -> dict:
    """用门级网表 + DEF 的物理单元生成与版图同构的 blackbox 级 SPICE。

    两侧的单元子电路都是空定义（blackbox），因此 netgen 只比对顶层连线；DEF 里
    只出现在物理单元（filler/tap/decap）从 DEF COMPONENTS 补齐，并只接电源。
    """

    cells, layout_top, layout_pins = parse_layout_spice(layout_spice)
    if layout_top != top:
        raise SystemExit(f"版图顶层是 {layout_top}，不是期望的 {top}")
    vtop, ports, aliases, instances = parse_verilog(netlist)
    if vtop != top:
        raise SystemExit(f"网表顶层是 {vtop}，不是期望的 {top}")

    uf = _UnionFind()
    for left, right in aliases:
        uf.union(left, right)
    # 顶层端口名优先作为别名组的规范名（SPICE 里端口就是同名内部网）
    preferred: dict[str, str] = {}
    for port in ports:
        preferred[uf.find(port)] = port

    def canonical(net: str) -> str:
        return preferred.get(uf.find(net), uf.find(net))

    inst_names = {name for _, name, _ in instances}
    physical = [(name, cell) for name, cell in parse_def_components(def_file) if name not in inst_names]
    for name, cell in physical:
        if cell not in cells:
            print(f"[lvs] 警告：物理单元 {cell}（{name}）不在版图 SPICE 里", file=sys.stderr)

    lines: list[str] = []
    for cell, pins in cells.items():
        if cell == top:
            continue
        lines.append(f".subckt {cell} " + " ".join(pins))
        lines.append(".ends")
    lines.append("")
    missing: dict[str, int] = {}
    lines.append(f".subckt {top} " + " ".join(layout_pins))

    def emit(name: str, cell: str, pmap: dict[str, str]) -> None:
        pins = [p for p in cells.get(cell, []) if p not in WELL_PINS]
        if not pins:
            missing[cell] = missing.get(cell, 0) + 1
            return
        nets = []
        for pin in pins:
            value = pmap.get(pin)
            if value:
                nets.append(canonical(value))
            elif pin.upper() in POWER_HIGH:
                nets.append("VDD")
            elif pin.upper() in POWER_LOW:
                nets.append("VSS")
            else:
                nets.append(f"{name}_{pin}")
        lines.append(f"X{name} " + " ".join(nets) + f" {cell}")

    for cell, name, pmap in instances:
        emit(name, cell, pmap)
    for name, cell in physical:
        emit(name, cell, {})
    lines.append(".ends")
    out.write_text("\n".join(lines) + "\n")
    return {
        "top": top,
        "instances": len(instances),
        "physical_cells": len(physical),
        "unknown_cells": missing,
        "pins": len(layout_pins),
    }


def run_netgen(netgen: Path, setup: Path, layout: Path, schematic: Path, top: str, work: Path) -> dict:
    log = work / "netgen.log"
    report = work / "netgen.out"
    command = [str(netgen), "-batch", "lvs", f"{layout} {top}", f"{schematic} {top}", str(setup), str(report)]
    code = run(command, log, work)
    text = log.read_text(errors="replace")
    devices = [tuple(map(int, m)) for m in re.findall(r"Circuit 1 contains (\d+) devices, Circuit 2 contains (\d+) devices", text)]
    nets = [tuple(map(int, m)) for m in re.findall(r"Circuit 1 contains (\d+) nets,\s+Circuit 2 contains (\d+) nets", text)]
    if "Circuits match uniquely." in text:
        verdict = "match"
    elif "Netlists do not match." in text:
        verdict = "mismatch"
    elif "Top level cell failed pin matching." in text:
        verdict = "pin-mismatch"
    else:
        verdict = "unknown"
    mismatches: list[str] = []
    if report.exists():
        content = report.read_text(errors="replace")
        if "NET mismatches" in content:
            mismatches = [line.strip() for line in content.splitlines() if line.startswith("Net: ")][:20]
    return {
        "exit_code": code,
        "verdict": verdict,
        "devices": devices,
        "nets": nets,
        "mismatch_nets": mismatches,
        "log": str(log),
        "report": str(report),
    }


# ---------------------------------------------------------------------------
# IR / EM（OpenROAD psm）
# ---------------------------------------------------------------------------

POWER_TCL = r"""
read_lef $::env(DPM_TECH_LEF)
foreach lef $::env(DPM_CELL_LEFS) { read_lef $lef }
foreach lib $::env(DPM_ALL_LIBS) { read_liberty $lib }
read_db $::env(DPM_ODB)
read_sdc -mode dpm $::env(DPM_SDC)
define_scene $::env(DPM_CORNER) -liberty $::env(DPM_CORNER_LIBS) -mode dpm
set_scene $::env(DPM_CORNER)
set_propagated_clock [all_clocks]
estimate_parasitics -global_routing
report_power -scene $::env(DPM_CORNER)
set_pdnsim_net_voltage -net VDD -voltage $::env(DPM_VDD)
set_pdnsim_net_voltage -net VSS -voltage 0.0
analyze_power_grid -net VDD -source_type FULL -voltage_file $::env(DPM_IR_OUT)/vdd_voltage.csv \
    -error_file $::env(DPM_IR_OUT)/vdd_error.txt -enable_em -em_outfile $::env(DPM_IR_OUT)/vdd_em.csv
analyze_power_grid -net VSS -source_type FULL -voltage_file $::env(DPM_IR_OUT)/vss_voltage.csv \
    -error_file $::env(DPM_IR_OUT)/vss_error.txt -enable_em -em_outfile $::env(DPM_IR_OUT)/vss_em.csv
puts "DPM_POWER_DONE"
"""


def parse_ir_report(log: Path) -> dict:
    """解析 psm 的 IR/EM 文本报告（每个 `IR report` 段落一组）。"""

    text = log.read_text(errors="replace")
    blocks = re.split(r"#{6,} IR report #{6,}", text)
    results: dict[str, dict] = {}
    for block in blocks[1:]:
        net = re.search(r"Net\s+:\s*(\S+)", block)
        if not net:
            continue
        name = net.group(1)

        def number(pattern: str) -> float | None:
            match = re.search(pattern, block)
            return float(match.group(1)) if match else None

        results[name] = {
            "total_power_w": number(r"Total power\s+:\s*([\d.eE+-]+)"),
            "worst_ir_v": number(r"Worstcase IR drop:\s*([\d.eE+-]+)"),
            "average_ir_v": number(r"Average IR drop\s+:\s*([\d.eE+-]+)"),
            "worst_voltage_v": number(r"Worstcase voltage:\s*([\d.eE+-]+)"),
            "percent_drop": number(r"Percentage drop\s+:\s*([\d.eE+-]+)"),
        }
        em = re.search(r"#{6,} EM analysis #{6,}(.*?)(?:#{6,}|$)", block, re.S)
        if em:
            segment = em.group(1)
            results[name].update(
                {
                    "em_max_current_a": float(re.search(r"Maximum current\s+:\s*([\d.eE+-]+)", segment).group(1)),
                    "em_average_current_a": float(re.search(r"Average current\s+:\s*([\d.eE+-]+)", segment).group(1)),
                    "em_resistors": int(re.search(r"Number of resistors:\s*(\d+)", segment).group(1)),
                }
            )
    return results


def summarize_voltage_csv(path: Path) -> dict:
    if not path.exists():
        return {}
    rows = path.read_text(errors="replace").splitlines()
    if len(rows) < 2:
        return {}
    header = rows[0].split(",")
    values: list[tuple[float, list[str]]] = []
    for row in rows[1:]:
        cells = row.split(",")
        if len(cells) < len(header):
            continue
        try:
            values.append((float(cells[-1]), cells))
        except ValueError:
            continue
    if not values:
        return {}
    worst = min(values) if path.name.lower().startswith("vdd") else max(values)
    return {
        "rows": len(values),
        "worst_voltage_v": worst[0],
        "worst_instance": worst[1][0],
        "worst_terminal": worst[1][1],
        "worst_location_um": [float(worst[1][3]), float(worst[1][4])] if len(worst[1]) > 5 else None,
    }


def summarize_em_csv(path: Path) -> dict:
    if not path.exists():
        return {}
    rows = path.read_text(errors="replace").splitlines()
    if len(rows) < 2:
        return {}
    best: tuple[float, list[str]] | None = None
    per_layer: dict[str, float] = {}
    for row in rows[1:]:
        cells = row.split(",")
        if len(cells) < 7:
            continue
        try:
            current = float(cells[6])
        except ValueError:
            continue
        layer = cells[0]
        per_layer[layer] = max(per_layer.get(layer, 0.0), current)
        if best is None or current > best[0]:
            best = (current, cells)
    return {
        "max_segment_current_a": best[0] if best else 0.0,
        "max_segment": (
            {
                "layer": best[1][0],
                "from_um": [float(best[1][1]), float(best[1][2])],
                "to_layer": best[1][3],
                "to_um": [float(best[1][4]), float(best[1][5])],
            }
            if best
            else None
        ),
        "per_layer_max_a": per_layer,
    }


def run_power(
    work: Path,
    openroad: Path,
    tech_lef: Path,
    cell_lefs: list[Path],
    odb: Path,
    all_libs: list[Path],
    corner_libs: list[Path],
    sdc: Path,
    corner: str,
    vdd: float,
    env: dict[str, str],
) -> dict:
    work.mkdir(parents=True, exist_ok=True)
    tcl = work / "power.tcl"
    tcl.write_text(POWER_TCL)
    log = work / "power.log"
    code = run(
        [str(openroad), "-no_init", "-exit", str(tcl)],
        log,
        work,
        {
            **env,
            "DPM_TECH_LEF": str(tech_lef),
            "DPM_CELL_LEFS": " ".join(str(p) for p in cell_lefs),
            "DPM_ALL_LIBS": " ".join(str(p) for p in all_libs),
            "DPM_CORNER": corner,
            "DPM_CORNER_LIBS": " ".join(str(p) for p in corner_libs),
            "DPM_ODB": str(odb),
            "DPM_SDC": str(sdc),
            "DPM_VDD": str(vdd),
            "DPM_IR_OUT": str(work),
        },
    )
    report = parse_ir_report(log)
    text = log.read_text(errors="replace")
    total = None
    for line in text.splitlines():
        match = re.match(r"^Total\s+[\d.eE+-]+\s+[\d.eE+-]+\s+[\d.eE+-]+\s+([\d.eE+-]+)", line)
        if match:
            total = float(match.group(1))
    result: dict = {"exit_code": code, "log": str(log), "nets": report, "report_power_total_w": total, "corner": corner}
    for net in ("VDD", "VSS"):
        suffix = net.lower()
        result[net] = {
            **report.get(net, {}),
            "instance_voltage": summarize_voltage_csv(work / f"{suffix}_voltage.csv"),
            "em_segments": summarize_em_csv(work / f"{suffix}_em.csv"),
            "errors": str(work / f"{suffix}_error.txt"),
        }
    return result


# ---------------------------------------------------------------------------
# 设计快照与主流程
# ---------------------------------------------------------------------------


def resolve_run_files(run_dir: Path, macro_dir: Path, design: str) -> dict:
    files = {
        "def": need(run_dir / "final.def", "顶层 DEF"),
        "netlist": need(run_dir / "final.v", "顶层门级网表"),
        "odb": need(run_dir / "final.odb", "顶层 ODB"),
        "gds": need(run_dir / "dpm_asic.gds", "顶层 GDS"),
    }
    if design == "macro675":
        for name, fallback in (
            ("macro_def", run_dir / "phase_meter_macro.def"),
            ("macro_netlist", run_dir / "phase_meter_macro.v"),
            ("macro_odb", run_dir / "phase_meter_macro.odb"),
            ("macro_gds", run_dir / "phase_meter_macro.gds"),
            ("macro_lef", run_dir / "phase_meter_macro.lef"),
            ("macro_lib", run_dir / "phase_meter_macro.lib"),
        ):
            path = fallback if fallback.exists() else macro_dir / fallback.name
            files[name] = need(path, fallback.name)
    return files


def run_drc(
    args,
    paths: RepoPaths,
    pdk: Path,
    pdk_root: Path,
    work: Path,
    tag: str,
    gds: Path,
    top: str,
    magic: Path | None,
    netgen: Path | None,
    klayout: Path | None,
) -> dict:
    out = work / tag
    out.mkdir(parents=True, exist_ok=True)
    result: dict = {"gds": str(gds), "top": top}
    if magic is not None:
        magicrc = pdk_root / "sky130A" / "libs.tech" / "magic" / "sky130A.magicrc"
        if magicrc.exists():
            print(f"[drc:{tag}] magic DRC（{top}）")
            result["magic"] = run_magic_drc(out, gds, top, magic, magicrc, {"PDK_ROOT": str(pdk_root)})
        else:
            result["magic"] = {"skipped": f"缺少 {magicrc}"}
    else:
        result["magic"] = {"skipped": "找不到 magic"}
    deck = pdk_root / "sky130A" / "libs.tech" / "klayout" / "drc" / "sky130A_mr.drc"
    if klayout is not None and deck.exists():
        print(f"[drc:{tag}] KLayout DRC（{top}，FEOL/BEOL/offgrid）")
        result["klayout"] = run_klayout_drc(out, gds, deck, klayout)
    else:
        result["klayout"] = {"skipped": "找不到 klayout 或 sky130A_mr.drc"}
    return result


def run_lvs(
    args,
    paths: RepoPaths,
    pdk: Path,
    work: Path,
    tag: str,
    tech_lef: Path,
    cell_lefs: list[Path],
    def_file: Path,
    netlist: Path,
    top: str,
    magic: Path | None,
    netgen: Path | None,
    pdk_root: Path,
) -> dict:
    out = work / tag
    out.mkdir(parents=True, exist_ok=True)
    result: dict = {"def": str(def_file), "netlist": str(netlist), "top": top}
    if magic is None or netgen is None:
        result["skipped"] = "找不到 magic 或 netgen"
        return result
    magicrc = pdk_root / "sky130A" / "libs.tech" / "magic" / "sky130A.magicrc"
    setup = pdk_root / "sky130A" / "libs.tech" / "netgen" / "sky130A_setup.tcl"
    if not magicrc.exists() or not setup.exists():
        result["skipped"] = f"缺少 {magicrc} 或 {setup}"
        return result
    print(f"[lvs:{tag}] magic 提取 + netgen 比对（{top}）")
    spice = extract_layout(out, magic, magicrc, tech_lef, cell_lefs, def_file, top, {"PDK_ROOT": str(pdk_root)})
    filtered = out / "layout_blackbox.spice"
    filter_layout_spice(spice, filtered)
    schematic = out / "schematic.spice"
    result["build"] = build_schematic(filtered, netlist, def_file, top, schematic)
    result["netgen"] = run_netgen(netgen, setup, filtered, schematic, top, out)
    return result


def run_power_analysis(
    args,
    paths: RepoPaths,
    work: Path,
    tag: str,
    tech_lef: Path,
    cell_lefs: list[Path],
    odb: Path,
    all_libs: list[Path],
    corner_libs: list[Path],
    sdc: Path,
    openroad: Path | None,
    env: dict[str, str],
) -> dict:
    out = work / tag
    out.mkdir(parents=True, exist_ok=True)
    if openroad is None:
        return {"skipped": "找不到 openroad"}
    for lib in all_libs:
        if not lib.exists():
            return {"skipped": f"缺少 liberty {lib}"}
    print(f"[power:{tag}] OpenROAD psm IR/EM（{args.corner}）")
    return run_power(out, openroad, tech_lef, cell_lefs, odb, all_libs, corner_libs, sdc, args.corner, args.voltage, env)


def summarize(design: str, result: dict) -> str:
    lines = [f"# ASIC signoff：{design}", ""]
    for tag, data in result.items():
        if not isinstance(data, dict):
            continue
        lines.append(f"## {tag}")
        lines.append("")
        if "drc" in data:
            drc = data["drc"]
            magic = drc.get("magic", {})
            if magic.get("top_errors") is not None:
                rules = ", ".join(f"{k}×{v}" for k, v in sorted(magic.get("top_rules", {}).items()))
                lines.append(f"- magic DRC：顶层 {magic['top']} {magic['top_errors']} 条" + (f"（{rules}）" if rules else ""))
            klayout = drc.get("klayout", {})
            if "total" in klayout:
                rules = ", ".join(f"{k}×{v}" for k, v in sorted(klayout.get("by_rule", {}).items()))
                lines.append(f"- KLayout DRC：{klayout['total']} 条" + (f"（{rules}）" if rules else ""))
        if "lvs" in data:
            lvs = data["lvs"]
            netgen = lvs.get("netgen", {})
            if netgen.get("verdict"):
                devices = netgen.get("devices") or [(0, 0)]
                nets = netgen.get("nets") or [(0, 0)]
                lines.append(f"- LVS：{netgen['verdict']}，devices {devices[-1][0]}/{devices[-1][1]}，" f"nets {nets[-1][0]}/{nets[-1][1]}")
        if "power" in data:
            power = data["power"]
            for net in ("VDD", "VSS"):
                info = power.get(net)
                if not info:
                    continue
                drop = info.get("worst_ir_v")
                pct = info.get("percent_drop")
                current = info.get("em_segments", {}).get("max_segment_current_a")
                if drop is None:
                    continue
                lines.append(
                    f"- IR（{net}）：worst {drop:.3g} V（{pct if pct is not None else float('nan'):.3g}%），"
                    f"total power {info.get('total_power_w') or 0:.3g} W" + (f"，EM max segment {current:.3g} A" if current else "")
                )
        lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="dpm-asic-signoff",
        description="对 DigitalPhaseMeter 的 ASIC 产物做 DRC / LVS / IR / EM 分析",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--design", choices=("hd450", "macro675"), default="hd450", help="要分析的设计")
    parser.add_argument("--run-dir", type=Path, help="流程产物目录（final.def/final.v/final.odb/dpm_asic.gds）")
    parser.add_argument("--macro-dir", type=Path, help="硬宏产物目录（默认 build/asic/macro）")
    parser.add_argument("--out", type=Path, help="分析报告目录（默认 build/asic/signoff/<design>）")
    parser.add_argument("--pdk", type=Path, default=DEFAULT_PDK, help="skywater-pdk 根目录（LEF/liberty/单元 GDS）")
    parser.add_argument("--pdk-root", type=Path, default=DEFAULT_PDK_ROOT, help="open_pdks sources 根目录（magic/netgen/KLayout 规则文件）")
    parser.add_argument("--steps", default="drc,lvs,power", help="要执行的步骤，逗号分隔（drc,lvs,power）")
    parser.add_argument("--corner", default="ff_100C_1v95", help="IR/EM 用的 liberty corner 后缀")
    parser.add_argument("--voltage", type=float, default=VDD_NOMINAL, help="VDD 标称电压（V）")
    parser.add_argument("--magic", type=Path, help="magic 可执行文件")
    parser.add_argument("--netgen", type=Path, help="netgen 可执行文件")
    parser.add_argument("--klayout", type=Path, help="klayout 可执行文件")
    parser.add_argument("--openroad", type=Path, help="openroad 可执行文件")
    parser.add_argument("--repo-root", type=Path, help="仓库根目录（默认自动查找）")
    args = parser.parse_args(argv)

    paths = RepoPaths(find_repo_root(args.repo_root))
    pdk = args.pdk.expanduser().resolve()
    pdk_root = args.pdk_root.expanduser().resolve()
    steps = {step.strip() for step in args.steps.split(",") if step.strip()}
    run_dir = (args.run_dir or (paths.build_dir / "openroad")).expanduser().resolve()
    macro_dir = (args.macro_dir or (paths.build_dir / "macro")).expanduser().resolve()
    out = (args.out or (paths.build_dir / "signoff" / args.design)).expanduser().resolve()
    out.mkdir(parents=True, exist_ok=True)

    magic = args.magic or find_tool("magic", "DPM_MAGIC", [Path.home() / "Toolchains/magic/bin/magic"])
    netgen = args.netgen or find_tool("netgen", "DPM_NETGEN", [Path.home() / "Toolchains/netgen/bin/netgen"])
    klayout = args.klayout or find_tool("klayout", "DPM_KLAYOUT", [Path("/usr/bin/klayout")])
    openroad = args.openroad or find_tool("openroad", "DPM_OPENROAD", [Path.home() / "Toolchains/OpenROAD/bin/openroad"])

    files = resolve_run_files(run_dir, macro_dir, args.design)
    hd = pdk / "libraries" / "sky130_fd_sc_hd" / "latest"
    hd_tech_lef = need(hd / "tech" / "sky130_fd_sc_hd.tlef", "HD 技术 LEF")
    hd_cells_lef = need(paths.build_dir / "sky130_fd_sc_hd_cells.lef", "合并后的 HD 单元 LEF")

    dsp_freq = "450" if args.design == "hd450" else "675"
    env = {"DPM_DSP_FREQ_MHZ": dsp_freq, "DPM_PDK": str(pdk)}
    results: dict = {}

    top_tag = "top"
    top_result: dict = {}
    if "drc" in steps:
        top_result["drc"] = run_drc(args, paths, pdk, pdk_root, out, top_tag, files["gds"], "DigitalPhaseMeterTop", magic, netgen, klayout)
    if "lvs" in steps:
        top_cell_lefs = [hd_cells_lef]
        if args.design == "macro675":
            top_cell_lefs.append(files["macro_lef"])
        top_result["lvs"] = run_lvs(
            args,
            paths,
            pdk,
            out,
            top_tag,
            hd_tech_lef,
            top_cell_lefs,
            files["def"],
            files["netlist"],
            "DigitalPhaseMeterTop",
            magic,
            netgen,
            pdk_root,
        )
    if "power" in steps:
        cell_lefs = [hd_cells_lef]
        hd_lib = need(paths.build_dir / f"sky130_fd_sc_hd__{args.corner}.lib", "HD liberty")
        all_libs = [paths.build_dir / f"sky130_fd_sc_hd__{corner}.lib" for corner in CORNERS]
        corner_libs = [hd_lib]
        if args.design == "macro675":
            cell_lefs.append(files["macro_lef"])
            all_libs.append(files["macro_lib"])
            corner_libs.append(files["macro_lib"])
        top_result["power"] = run_power_analysis(
            args,
            paths,
            out,
            top_tag,
            hd_tech_lef,
            cell_lefs,
            files["odb"],
            all_libs,
            corner_libs,
            paths.asic_dir / "synth" / "dpm_asic.sdc",
            openroad,
            env,
        )
    results[top_tag] = top_result

    if args.design == "macro675":
        hs = pdk / "libraries" / "sky130_fd_sc_hs" / "latest"
        hs_tech_lef = need(hs / "tech" / "sky130_fd_sc_hs.tlef", "HS 技术 LEF")
        hs_cells_lef = need(paths.build_dir / "sky130_fd_sc_hs_cells.lef", "合并后的 HS 单元 LEF")
        block: dict = {}
        if "drc" in steps:
            block["drc"] = run_drc(args, paths, pdk, pdk_root, out, "macro", files["macro_gds"], "PhaseMeter", magic, netgen, klayout)
        if "lvs" in steps:
            block["lvs"] = run_lvs(
                args,
                paths,
                pdk,
                out,
                "macro",
                hs_tech_lef,
                [hs_cells_lef],
                files["macro_def"],
                files["macro_netlist"],
                "PhaseMeter",
                magic,
                netgen,
                pdk_root,
            )
        if "power" in steps:
            hs_lib = need(paths.build_dir / f"sky130_fd_sc_hs__{args.corner}.lib", "HS liberty")
            all_libs = [need(paths.build_dir / f"sky130_fd_sc_hs__{corner}.lib", "HS liberty") for corner in CORNERS]
            block["power"] = run_power_analysis(
                args,
                paths,
                out,
                "macro",
                hs_tech_lef,
                [hs_cells_lef],
                files["macro_odb"],
                all_libs,
                [hs_lib],
                paths.asic_dir / "synth" / "phase_meter_macro.sdc",
                openroad,
                env,
            )
        results["macro"] = block

    summary = summarize(args.design, results)
    (out / "summary.md").write_text(summary + "\n")
    (out / "summary.json").write_text(json.dumps(results, indent=2, ensure_ascii=False) + "\n")
    print(summary)
    print(f"报告目录：{out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
