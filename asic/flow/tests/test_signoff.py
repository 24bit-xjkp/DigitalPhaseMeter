"""`dpm-asic-signoff` 里不依赖 magic/netgen 的纯 Python 解析/生成逻辑测试。"""

from __future__ import annotations

from pathlib import Path

from dpm_asic_flow.prepare_pdk import filter_synth_liberty
from dpm_asic_flow.signoff import (
    build_schematic,
    filter_layout_spice,
    parse_layout_spice,
    parse_verilog,
    summarize_em_csv,
    summarize_voltage_csv,
)

LAYOUT = """* NGSPICE file created from top.ext - technology: sky130A

.subckt sky130_fd_sc_hd__inv_1 A Y VGND VNB VPWR
.ends

.subckt sky130_fd_sc_hd__fill_1 VGND VNB VPWR
.ends

.subckt top a y VDD VSS
Xi0 a n1 VSS VSS VDD sky130_fd_sc_hd__inv_1
XFILLER_0 VSS VSS VDD sky130_fd_sc_hd__fill_1
.ends
"""

VERILOG = """module top (a,
    y);
 input a;
 output y;
 assign y = n1;
 sky130_fd_sc_hd__inv_1 i0 (.A(a),
    .Y(n1));
endmodule
"""

DEF = """COMPONENTS 2 ;
    - i0 sky130_fd_sc_hd__inv_1 + PLACED ( 0 0 ) N ;
    - FILLER_0 sky130_fd_sc_hd__fill_1 + PLACED ( 1000 0 ) N ;
END COMPONENTS
"""


def test_parse_layout_spice_reads_continuations_and_top(tmp_path: Path) -> None:
    path = tmp_path / "layout.spice"
    path.write_text(LAYOUT.replace("top a y VDD VSS", "top a y\n+ VDD VSS"))
    cells, top, top_pins = parse_layout_spice(path)
    assert top == "top"
    assert top_pins == ["a", "y", "VDD", "VSS"]
    assert cells["sky130_fd_sc_hd__inv_1"] == ["A", "Y", "VGND", "VNB", "VPWR"]


def test_filter_layout_spice_drops_well_pins(tmp_path: Path) -> None:
    src = tmp_path / "layout.spice"
    src.write_text(LAYOUT)
    dst = tmp_path / "layout_bb.spice"
    filter_layout_spice(src, dst)
    text = dst.read_text()
    assert ".subckt sky130_fd_sc_hd__inv_1 A Y VGND VPWR" in text
    assert "Xi0 a n1 VSS VDD sky130_fd_sc_hd__inv_1" in text
    assert "VNB" not in text


def test_build_schematic_emits_power_and_alias(tmp_path: Path) -> None:
    layout = tmp_path / "layout_bb.spice"
    layout.write_text(LAYOUT)
    filtered = tmp_path / "layout_filtered.spice"
    filter_layout_spice(layout, filtered)
    netlist = tmp_path / "final.v"
    netlist.write_text(VERILOG)
    def_file = tmp_path / "final.def"
    def_file.write_text(DEF)
    out = tmp_path / "schematic.spice"
    info = build_schematic(filtered, netlist, def_file, "top", out)
    text = out.read_text()
    # assign y = n1：端口名优先，实例的 Y 应直接接到 y
    assert "Xi0 a y VSS VDD sky130_fd_sc_hd__inv_1" in text
    # 物理单元（filler）只在 DEF 里出现，按电源单独接
    assert "XFILLER_0 VSS VDD sky130_fd_sc_hd__fill_1" in text
    assert info["instances"] == 1
    assert info["physical_cells"] == 1


def test_parse_verilog_expands_bus_concatenation(tmp_path: Path) -> None:
    path = tmp_path / "concat.v"
    path.write_text("""module top (a);
 output [1:0] a;
 bus u0 (.bus({n1, n0}));
endmodule
""")
    _, _, _, instances = parse_verilog(path)
    cell, name, pmap = instances[0]
    assert (cell, name) == ("bus", "u0")
    assert pmap["bus[1]"] == "n1"
    assert pmap["bus[0]"] == "n0"


def test_power_summaries_pick_worst_points(tmp_path: Path) -> None:
    vdd = tmp_path / "vdd_voltage.csv"
    vdd.write_text("Instance,Terminal,Layer,X location,Y location,Voltage\n" "u0,VPWR,li1,1.0,2.0,1.7999\n" "u1,VPWR,li1,3.0,4.0,1.7995\n")
    assert summarize_voltage_csv(vdd)["worst_voltage_v"] == 1.7995
    em = tmp_path / "vdd_em.csv"
    em.write_text("Layer0,X0,Y0,Layer1,X1,Y1,Current\n" "met4,1,2,met5,1,3,0.0001\n" "met4,5,6,met5,5,7,0.0003\n")
    summary = summarize_em_csv(em)
    assert summary["max_segment_current_a"] == 0.0003
    assert summary["max_segment"]["layer"] == "met4"


def test_filter_synth_liberty_excludes_known_bad_hd_cell(tmp_path: Path) -> None:
    src = tmp_path / "in.lib"
    src.write_text(
        '  cell ("sky130_fd_sc_hd__lpflow_isobufsrc1_1") {\n  }\n'
        '  cell ("sky130_fd_sc_hd__a2111oi_0") {\n  }\n'
        '  cell ("sky130_fd_sc_hd__inv_1") {\n  }\n'
    )
    dst = tmp_path / "out.lib"
    assert filter_synth_liberty(src, dst, "hd") == 2
    text = dst.read_text()
    assert "a2111oi_0" not in text and "lpflow_" not in text
    assert "sky130_fd_sc_hd__inv_1" in text

    hs_dst = tmp_path / "hs.lib"
    # HS 库只是把同一个假文件当输入：HD 的已知缺陷单元不应被 HS 规则匹配
    assert filter_synth_liberty(src, hs_dst, "hs") == 0
