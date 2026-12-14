"""`dpm-asic-flow` / `dpm-prepare-pdk` 的纯 Python 单元测试（不启动 Yosys/OpenROAD）。"""

from __future__ import annotations

import argparse
import importlib.util
import os
from pathlib import Path

import pytest
from dpm_asic_flow import prepare_pdk
from dpm_asic_flow.cli import (
    apply_options,
    build_parser,
    main,
    read_dsp_freq_mhz,
    rewrite_macro_instance,
    run_gds,
    write_macro_filelist,
    write_synth_filelist,
)
from dpm_asic_flow.paths import CORNERS, RepoPaths, find_repo_root

CORNER = "tt_025C_1v80"

# 所有会改变默认值的环境变量；解析器默认值会读取它们，因此断言默认值前先清空。
FLOW_ENV_KEYS = (
    "DPM_PDK",
    "DPM_UTILIZATION",
    "DPM_MACRO_TOP_UTILIZATION",
    "DPM_MACRO_UTILIZATION",
    "DPM_MACRO_DENSITY",
    "DPM_MACRO_ABC_TARGET_SCALE",
    "DPM_ABC_PASS",
    "DPM_ABC_SCRIPT",
    "DPM_ABC_SEARCH",
    "DPM_FORCE_ABC_SEARCH",
    "DPM_ABC_AUTO_SEARCH",
    "DPM_ABC_SEARCH_DIR",
    "DPM_ABC_SEARCH_METRIC",
    "DPM_ABC_SEARCH_ITERS",
    "DPM_ABC_SEARCH_SEED",
    "DPM_ABC_SEARCH_INITIAL_OPS",
    "DPM_ABC_SEARCH_TEMPERATURE",
    "DPM_ABC_SEARCH_REVERT_AFTER",
    "DPM_ABC_SEARCH_MAX_BODY",
    "DPM_ABC_SEARCH_AREA_WEIGHT",
    "DPM_ABC_SEARCH_TARGET_WNS",
    "DPM_ABC_SEARCH_TARGET_PENALTY",
    "DPM_ABC_SEARCH_TIMEOUT",
    "DPM_ABC_SEARCH_CANDIDATE_SCRIPTS",
    "DPM_ABC_SEARCH_NO_BASELINE",
    "DPM_TOP_ABC_PASS",
    "DPM_TOP_ABC_SCRIPT",
    "DPM_TOP_ABC_SEARCH",
    "DPM_FORCE_TOP_ABC_SEARCH",
    "DPM_TOP_ABC_AUTO_SEARCH",
    "DPM_TOP_ABC_SEARCH_DIR",
    "DPM_TOP_ABC_SEARCH_METRIC",
    "DPM_TOP_ABC_SEARCH_ITERS",
    "DPM_TOP_ABC_SEARCH_SEED",
    "DPM_TOP_ABC_SEARCH_INITIAL_OPS",
    "DPM_TOP_ABC_SEARCH_TEMPERATURE",
    "DPM_TOP_ABC_SEARCH_REVERT_AFTER",
    "DPM_TOP_ABC_SEARCH_MAX_BODY",
    "DPM_TOP_ABC_SEARCH_AREA_WEIGHT",
    "DPM_TOP_ABC_SEARCH_TARGET_WNS",
    "DPM_TOP_ABC_SEARCH_TARGET_PENALTY",
    "DPM_TOP_ABC_SEARCH_TIMEOUT",
    "DPM_TOP_ABC_SEARCH_CANDIDATE_SCRIPTS",
    "DPM_TOP_ABC_SEARCH_NO_BASELINE",
    "DPM_PLACE_DENSITY",
    "DPM_SDC",
    "DPM_GRT_ADJUSTMENT",
    "DPM_TIMING_DRIVEN_PLACE",
    "DPM_TIMING_DRIVEN_REPAIR",
    "DPM_VIRTUAL_CTS",
    "DPM_VIRTUAL_CTS_MAX_SKEW",
    "DPM_GRT_CRITICAL_NETS",
    "DPM_USEFUL_SKEW",
    "DPM_REPAIR_SETUP_MARGIN",
    "DPM_REPAIR_HOLD_MARGIN",
    "DPM_GATE_CLONING",
    "DPM_PLACE_RESYNTH_ITERS",
    "DPM_PLACE_RESYNTH_MODE",
    "DPM_RESYNTH_ITERS",
    "DPM_RESYNTH_INITIAL_OPS",
    "DPM_RESYNTH_REVERT_AFTER",
    "DPM_RESYNTH_SEED",
    "DPM_RESYNTH_TEMP",
    "DPM_RESYNTH_POPULATION_SIZE",
    "DPM_THREADS",
    "DPM_DSP_FREQ_MHZ",
    "DPM_CLOCK_UNCERTAINTY",
    "DPM_CORNER",
    "DPM_PADFRAME",
    "DPM_GRT_CONGESTION_ITERS",
)


def clear_flow_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in FLOW_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


def make_repo(tmp_path: Path) -> Path:
    """造一个带仓库标记的最小目录树。"""
    root = tmp_path / "repo"
    (root / "asic" / "synth").mkdir(parents=True)
    (root / "xmake.lua").write_text("", encoding="utf-8")
    (root / "asic" / "synth" / "synth.ys").write_text("", encoding="utf-8")
    return root


def make_pdk(tmp_path: Path) -> Path:
    """造一个够 prepare() 用的最小 sky130 HD + HS 目录树。"""
    pdk = tmp_path / "skywater-pdk"
    lib = pdk / "libraries" / "sky130_fd_sc_hd" / "latest"
    (lib / "tech").mkdir(parents=True)
    (lib / "timing").mkdir()
    cells = lib / "cells"
    cells.mkdir()
    (lib / "tech" / "sky130_fd_sc_hd.tlef").write_text("VERSION 5.7 ;\nEND LIBRARY\n", encoding="utf-8")
    for corner in CORNERS:
        (lib / "timing" / f"sky130_fd_sc_hd__{corner}.lib").write_text(
            "library (sky130_fd_sc_hd) {\n"
            '  cell ("sky130_fd_sc_hd__inv_1") {\n'
            "    pin (A) { }\n"
            "  }\n"
            '  cell ("sky130_fd_sc_hd__lpflow_isobufsrc1_1") {\n'
            "    pin (A) { }\n"
            "  }\n"
            "}\n",
            encoding="utf-8",
        )
    (cells / "inv_1").mkdir()
    (cells / "inv_1" / "inv_1.lef").write_text(
        "MACRO sky130_fd_sc_hd__inv_1\n"
        "  CLASS CORE ;\n"
        "  SOURCE USER ;\n"
        "  PIN A\n"
        "    DIRECTION INPUT ;\n"
        "  END A\n"
        "END sky130_fd_sc_hd__inv_1\n",
        encoding="utf-8",
    )
    (cells / "diode").mkdir()
    (cells / "diode" / "diode.lef").write_text(
        f"MACRO {prepare_pdk.DIODE}\n"
        "  CLASS CORE ;\n"
        "  SOURCE USER ;\n"
        "  PIN DIODE\n"
        "    ANTENNAGATEAREA  0.4347 ;\n"
        "    DIRECTION INOUT ;\n"
        "  END DIODE\n"
        f"END {prepare_pdk.DIODE}\n",
        encoding="utf-8",
    )

    # HS 库：技术 LEF 只提供 SITE 定义，单元 LEF 用 unit site
    hs = pdk / "libraries" / "sky130_fd_sc_hs" / "latest"
    (hs / "tech").mkdir(parents=True)
    (hs / "timing").mkdir()
    hs_cells = hs / "cells"
    hs_cells.mkdir()
    (hs / "tech" / "sky130_fd_sc_hs.tlef").write_text(
        "VERSION 5.7 ;\n" "SITE unit\n" "  SYMMETRY Y ;\n" "  CLASS CORE ;\n" "  SIZE 0.48 BY 3.33 ;\n" "END unit\n" "END LIBRARY\n",
        encoding="utf-8",
    )
    for corner in CORNERS:
        (hs / "timing" / f"sky130_fd_sc_hs__{corner}.lib").write_text(
            "library (sky130_fd_sc_hs) {\n" '  cell ("sky130_fd_sc_hs__inv_1") {\n' "    pin (A) { }\n" "  }\n" "}\n",
            encoding="utf-8",
        )
    (hs_cells / "inv_1").mkdir()
    (hs_cells / "inv_1" / "inv_1.lef").write_text(
        "MACRO sky130_fd_sc_hs__inv_1\n"
        "  CLASS CORE ;\n"
        "  SOURCE USER ;\n"
        "  SITE unit ;\n"
        "  SIZE 1.44 BY 3.33 ;\n"
        "END sky130_fd_sc_hs__inv_1\n",
        encoding="utf-8",
    )
    return pdk


def test_find_repo_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = make_repo(tmp_path)
    assert find_repo_root(root) == root.resolve()

    nested = root / "asic" / "synth"
    monkeypatch.chdir(nested)
    assert find_repo_root() == root.resolve()

    not_repo = tmp_path / "empty"
    not_repo.mkdir()
    with pytest.raises(AssertionError, match="不像本仓库"):
        find_repo_root(not_repo)


def test_repo_paths_layout(tmp_path: Path) -> None:
    paths = RepoPaths(tmp_path)
    assert paths.build_dir == tmp_path / "build" / "asic"
    assert paths.synth_dir == paths.build_dir / "synth"
    assert paths.openroad_dir == paths.build_dir / "openroad"
    assert paths.final_netlist == paths.openroad_dir / "final.v"
    assert paths.rtl_dir == tmp_path / "build" / "chisel" / "DigitalPhaseMeterTopA"


def test_macro_block_drops_source_and_rejects_truncated(tmp_path: Path) -> None:
    lef = tmp_path / "a.lef"
    lef.write_text(
        "VERSION 5.7 ;\n" "MACRO sky130_fd_sc_hd__inv_1\n" "  CLASS CORE ;\n" "  SOURCE USER ;\n" "END sky130_fd_sc_hd__inv_1\n",
        encoding="utf-8",
    )
    name, block = prepare_pdk.macro_block(lef)
    assert name == "sky130_fd_sc_hd__inv_1"
    assert "SOURCE" not in block
    assert "CLASS CORE ;" in block

    lef.write_text("MACRO broken\n  CLASS CORE ;\n", encoding="utf-8")
    with pytest.raises(AssertionError, match="MACRO 块"):
        prepare_pdk.macro_block(lef)


def test_prepare_builds_derived_files(tmp_path: Path) -> None:
    pdk = make_pdk(tmp_path)
    build = tmp_path / "build" / "asic"

    info = prepare_pdk.prepare(corner=CORNER, pdk=pdk, build_dir=build)

    assert info.pdk == pdk.resolve()
    assert info.corner == CORNER
    assert info.removed_cells == 1
    assert info.merged_macros == 2
    assert info.synth_lib.is_file()
    assert "lpflow_" not in info.synth_lib.read_text(encoding="utf-8")
    assert "sky130_fd_sc_hd__inv_1" in info.synth_lib.read_text(encoding="utf-8")

    tech_link = build / "sky130_fd_sc_hd.tlef"
    corner_link = build / f"sky130_fd_sc_hd__{CORNER}.lib"
    assert tech_link.is_symlink() and tech_link.resolve() == info.tech_lef
    assert corner_link.is_symlink() and corner_link.resolve() == info.timing_lib

    merged = info.cells_lef.read_text(encoding="utf-8")
    assert merged.startswith("VERSION 5.7 ;")
    assert "SOURCE" not in merged
    assert "CLASS CORE ANTENNACELL ;" in merged
    assert "ANTENNADIFFAREA  0.434700 ;" in merged
    assert merged.endswith("END LIBRARY\n")

    # HS：单元 LEF + 从技术 LEF 摘出的 SITE 定义，单独一份 synth liberty
    assert info.hs_removed_cells == 0
    assert info.hs_merged_macros == 1
    hs_merged = info.hs_cells_lef.read_text(encoding="utf-8")
    assert "SITE unit" in hs_merged and "SIZE 0.48 BY 3.33 ;" in hs_merged
    assert "sky130_fd_sc_hs__inv_1" in hs_merged
    assert hs_merged.endswith("END LIBRARY\n")
    assert info.hs_synth_lib.is_file()
    assert "sky130_fd_sc_hs__inv_1" in info.hs_synth_lib.read_text(encoding="utf-8")
    assert (build / f"sky130_fd_sc_hs__{CORNER}.lib").is_symlink()


def test_prepare_padframe_io_derives_hvc_and_ovtv2_lefs(tmp_path: Path) -> None:
    cells = tmp_path / "skywater-pdk/libraries/sky130_fd_io/latest/cells"
    src = cells / "top_power_hvc_wpadv2"
    src.mkdir(parents=True)
    (src / "sky130_fd_io__top_power_hvc_wpadv2.magic.lef").write_text(
        "MACRO sky130_fd_io__top_power_hvc_wpadv2\n  CLASS BLOCK ;\nEND sky130_fd_io__top_power_hvc_wpadv2\n",
        encoding="utf-8",
    )
    gpio = cells / "top_gpio_ovtv2"
    gpio.mkdir(parents=True)
    (gpio / "sky130_fd_io__top_gpio_ovtv2.lef").write_text(
        """MACRO sky130_fd_io__top_gpio_ovtv2
  SIZE 140 BY 200 ;
  PIN ENABLE_H
    DIRECTION INPUT ;
    PORT
      LAYER met3 ;
        RECT 22.135000 0.000000 22.465000 31.675000 ;
    END
  END ENABLE_H
  PIN TIE_HI_ESD
    DIRECTION OUTPUT ;
    PORT
      LAYER met3 ;
        RECT 129.975000 0.000000 130.305000 61.465000 ;
    END
  END TIE_HI_ESD
  PIN PAD
    DIRECTION INOUT ;
    PORT
      LAYER met5 ;
        RECT 40.095000 132.705000 63.135000 147.730000 ;
    END
  END PAD
  PIN IN
    DIRECTION OUTPUT ;
  END IN
  PIN OUT
    DIRECTION INPUT ;
  END OUT
  PIN DM[2]
    DIRECTION INPUT ;
  END DM[2]
  PIN DM[1]
    DIRECTION INPUT ;
  END DM[1]
  PIN DM[0]
    DIRECTION INPUT ;
  END DM[0]
END sky130_fd_io__top_gpio_ovtv2
""",
        encoding="utf-8",
    )
    gpiov2 = cells / "top_gpiov2"
    gpiov2.mkdir(parents=True)
    (gpiov2 / "sky130_fd_io__top_gpiov2.lef").write_text(
        """MACRO sky130_fd_io__top_gpiov2
  SIZE 80 BY 200 ;
  PIN IB_MODE_SEL
    DIRECTION INPUT ;
  END IB_MODE_SEL
END sky130_fd_io__top_gpiov2
""",
        encoding="utf-8",
    )
    build = tmp_path / "build/asic"
    lef = prepare_pdk.prepare_padframe_io(tmp_path / "skywater-pdk", build)
    assert lef == build / "sky130_fd_io__top_power_hvc_wpadv2.lef"
    text = lef.read_text(encoding="utf-8")
    assert "CLASS PAD ;" in text
    assert "CLASS BLOCK" not in text

    gpio_lef = build / "sky130_fd_io__top_gpio_ovtv2.lef"
    gpio_text = gpio_lef.read_text(encoding="utf-8")
    assert "RECT 22.135000 0.000000 22.465000 1.000000 ;" in gpio_text
    assert "RECT 129.975000 0.000000 130.305000 1.000000 ;" in gpio_text
    assert "RECT 40.095000 132.705000 63.135000 147.730000 ;" in gpio_text
    assert "31.675000" not in gpio_text
    assert "61.465000" not in gpio_text

    # IO Liberty 从同一个 LEF 派生：面积、引脚方向、总线与两条组合弧
    io_lib = (build / "sky130_fd_io_pads.lib").read_text(encoding="utf-8")
    assert 'cell ("sky130_fd_io__top_gpio_ovtv2")' in io_lib
    assert 'cell ("sky130_fd_io__top_gpiov2")' in io_lib
    assert "area : 28000.00;" in io_lib and "area : 16000.00;" in io_lib
    assert "pin (ENABLE_H) {\n      direction : input;" in io_lib
    assert 'pin (IN) {\n      direction : output;\n      function : "PAD";' in io_lib
    assert 'related_pin : "PAD";' in io_lib and 'related_pin : "OUT";' in io_lib
    assert "bus (DM) {" in io_lib and "bus_type : dpm_bus3;" in io_lib
    assert "pin (IB_MODE_SEL) {" in io_lib

    blackboxes = build / "padframe_power_blackboxes.v"
    blackbox_text = blackboxes.read_text(encoding="utf-8")
    for cell in ("top_power_hvc_wpadv2", "top_power_lvc_wpad", "top_ground_hvc_wpad"):
        assert f"module sky130_fd_io__{cell} ();" in blackbox_text
    assert blackbox_text.count("(* blackbox *)") == 3


def test_prepare_many_prepares_each_corner_once(tmp_path: Path) -> None:
    pdk = make_pdk(tmp_path)
    build = tmp_path / "build" / "asic"

    infos = prepare_pdk.prepare_many([CORNERS[2], CORNERS[0], CORNERS[2]], pdk=pdk, build_dir=build)

    assert [info.corner for info in infos] == [CORNERS[2], CORNERS[0]]
    for corner in (CORNERS[0], CORNERS[2]):
        assert (build / f"sky130_fd_sc_hd__{corner}.lib").is_symlink()
        assert (build / f"sky130_fd_sc_hs__{corner}.lib").is_symlink()


def test_prepare_reports_missing_pdk(tmp_path: Path) -> None:
    with pytest.raises(AssertionError, match="PDK 文件不存在"):
        prepare_pdk.prepare(corner=CORNER, pdk=tmp_path / "missing", build_dir=tmp_path / "build")


def test_patch_hs_dfrtp_clk_pin_lef_matches_gds() -> None:
    block = """MACRO sky130_fd_sc_hs__dfrtp_1
  PIN CLK
    PORT
      LAYER li1 ;
        RECT 1.795000 1.310000 2.275000 1.775000 ;
        RECT 2.045000 1.775000 2.275000 1.780000 ;
    END
  END CLK
END sky130_fd_sc_hs__dfrtp_1
"""
    patched = prepare_pdk._patch_cell_lef("sky130_fd_sc_hs__dfrtp_1", block)
    assert "RECT 1.795000 1.310000 2.275000 1.640000 ;" in patched
    assert "RECT 2.045000 1.640000 2.275000 1.780000 ;" in patched
    assert "RECT 1.795000 1.310000 2.275000 1.775000 ;" not in patched
    assert prepare_pdk._patch_cell_lef("sky130_fd_sc_hs__inv_1", block) == block


def test_parser_defaults_and_stage_choices(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    clear_flow_env(monkeypatch)
    parser = build_parser()
    assert parser.formatter_class is argparse.ArgumentDefaultsHelpFormatter

    args = parser.parse_args([])
    assert args.stage == "all"
    assert args.repo_root is None
    assert args.pdk == Path.home() / "skywater-pdk"
    assert args.utilization == 60
    assert args.macro_core_utilization == 76
    assert args.macro_utilization == 60
    assert args.macro_density == 0.58
    assert args.macro_abc_target_scale == 1.7
    assert args.abc_pass is None
    assert args.abc_script is None
    assert args.abc_search is True
    assert args.force_abc_search is False
    assert args.abc_search_dir is None
    assert args.abc_search_metric == "place"
    assert args.abc_search_iters == 40
    assert args.abc_search_seed == 1
    assert args.abc_search_initial_ops == 3
    assert args.abc_search_temperature == 0.03
    assert args.abc_search_revert_after == 15
    assert args.abc_search_max_body == 30
    assert args.abc_search_area_weight == 1e-4
    assert args.abc_search_target_wns == 0.1
    assert args.abc_search_target_penalty == 2.0
    assert args.abc_search_timeout == 180.0
    assert args.abc_search_candidate_script is None
    assert args.top_abc_pass is None
    assert args.top_abc_script is None
    assert args.top_abc_search is True
    assert args.force_top_abc_search is False
    assert args.top_abc_search_dir is None
    assert args.place_density == 0.60
    assert args.sdc is None
    assert args.padframe is False
    assert args.timing_driven_place is False
    assert args.timing_driven_repair is False
    assert args.virtual_cts is True
    assert args.virtual_cts_max_skew_fraction == 0.05
    assert args.grt_critical_nets == 20
    assert args.useful_skew is False
    assert args.repair_setup_margin == 1.0
    assert args.repair_hold_margin == 0.05
    assert args.gate_cloning is True
    assert args.place_resynth_iters == 2
    assert args.place_resynth_mode == "anneal"
    assert args.resynth_iters == 200
    assert args.resynth_initial_ops == 3
    assert args.resynth_revert_after == 50
    assert args.resynth_seed == 1
    assert args.resynth_temp is None
    assert args.resynth_population_size == 8
    assert args.threads == 0

    args = parser.parse_args(["route-opt", "--pdk", str(tmp_path), "--utilization", "55"])
    assert args.stage == "route-opt"
    assert args.pdk == tmp_path
    assert args.utilization == 55

    args = parser.parse_args(
        [
            "--timing-driven-place",
            "--timing-driven-repair",
            "--virtual-cts",
            "--virtual-cts-max-skew-fraction",
            "0.1",
            "--grt-critical-nets",
            "5",
            "--useful-skew",
            "--repair-setup-margin",
            "0.1",
            "--repair-hold-margin",
            "0.02",
            "--gate-cloning",
            "--place-resynth-iters",
            "3",
            "--place-resynth-mode",
            "genetic",
            "--resynth-iters",
            "30",
            "--resynth-initial-ops",
            "5",
            "--resynth-revert-after",
            "10",
            "--resynth-seed",
            "3",
            "--resynth-temp",
            "1.5",
            "--resynth-population-size",
            "12",
            "--threads",
            "4",
        ]
    )
    assert args.timing_driven_place is True
    assert args.timing_driven_repair is True
    assert args.virtual_cts is True
    assert args.virtual_cts_max_skew_fraction == 0.1
    assert args.grt_critical_nets == 5
    assert args.useful_skew is True
    assert args.repair_setup_margin == 0.1
    assert args.repair_hold_margin == 0.02
    assert args.gate_cloning is True
    assert args.place_resynth_iters == 3
    assert args.place_resynth_mode == "genetic"
    assert args.resynth_iters == 30
    assert args.resynth_initial_ops == 5
    assert args.resynth_revert_after == 10
    assert args.resynth_seed == 3
    assert args.resynth_temp == 1.5
    assert args.resynth_population_size == 12
    assert args.threads == 4

    # BooleanOptionalAction 的 --no-* 形式
    args = parser.parse_args(
        [
            "--no-timing-driven-place",
            "--no-timing-driven-repair",
            "--no-virtual-cts",
            "--no-useful-skew",
            "--no-gate-cloning",
        ]
    )
    assert args.timing_driven_place is False
    assert args.timing_driven_repair is False
    assert args.virtual_cts is False
    assert args.useful_skew is False
    assert args.gate_cloning is False

    with pytest.raises(SystemExit):
        parser.parse_args(["--allow-gate-cloning"])
    with pytest.raises(SystemExit):
        parser.parse_args(["unknown-stage"])
    with pytest.raises(SystemExit):
        parser.parse_args(["--place-resynth-mode", "unknown"])
    assert CORNERS == ("ss_100C_1v60", "tt_025C_1v80", "ff_100C_1v95")


def test_help_uses_argument_defaults_formatter(monkeypatch: pytest.MonkeyPatch) -> None:
    clear_flow_env(monkeypatch)
    monkeypatch.setenv("COLUMNS", "200")
    text = build_parser().format_help()

    assert "(default: 0.05)" in text
    assert "(default: 2)" in text
    assert "(default: True)" in text
    assert "--gate-cloning" in text
    assert "--no-gate-cloning" in text
    assert "--allow-gate-cloning" not in text
    assert "默认开启" not in text
    assert "默认关闭" not in text


def test_dsp_freq_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DPM_DSP_FREQ_MHZ", raising=False)
    assert read_dsp_freq_mhz() == 675.0

    monkeypatch.setenv("DPM_DSP_FREQ_MHZ", " 450 ")
    assert read_dsp_freq_mhz() == 450.0

    for bad in ("0", "-1", "abc", "nan", "inf"):
        monkeypatch.setenv("DPM_DSP_FREQ_MHZ", bad)
        with pytest.raises(AssertionError):
            read_dsp_freq_mhz()


def test_apply_abc_pass_and_script(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    clear_flow_env(monkeypatch)
    script = tmp_path / "macro.abc"
    script.write_text("&st\n", encoding="utf-8")
    top_script = tmp_path / "top.abc"
    top_script.write_text("strash\n", encoding="utf-8")
    paths = RepoPaths(tmp_path)

    args = build_parser().parse_args(
        ["--abc-pass", "abc_new", "--abc-script", str(script), "--top-abc-pass", "abc_new", "--top-abc-script", str(top_script)]
    )
    apply_options(args, paths)
    assert os.environ["DPM_ABC_PASS"] == "abc_new"
    assert os.environ["DPM_ABC_SCRIPT"] == str(script.resolve())
    assert os.environ["DPM_ABC_AUTO_SEARCH"] == "0"
    assert os.environ["DPM_ABC_SEARCH"] == "1"
    assert os.environ["DPM_TOP_ABC_PASS"] == "abc_new"
    assert os.environ["DPM_TOP_ABC_SCRIPT"] == str(top_script.resolve())
    assert os.environ["DPM_TOP_ABC_AUTO_SEARCH"] == "0"


def test_apply_abc_script_missing_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    clear_flow_env(monkeypatch)
    args = build_parser().parse_args(["--abc-script", str(tmp_path / "missing.abc")])
    with pytest.raises(AssertionError, match="不存在"):
        apply_options(args, RepoPaths(tmp_path))


def test_apply_abc_search_options(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    clear_flow_env(monkeypatch)
    seed = tmp_path / "seed.abc"
    seed.write_text("&st\n", encoding="utf-8")
    paths = RepoPaths(tmp_path)
    args = build_parser().parse_args(
        [
            "--abc-search-iters",
            "5",
            "--abc-search-seed",
            "7",
            "--force-abc-search",
            "--abc-search-metric",
            "synth",
            "--abc-search-dir",
            "cache_dir",
            "--abc-search-candidate-script",
            str(seed),
        ]
    )
    apply_options(args, paths)
    assert os.environ["DPM_ABC_SEARCH"] == "1"
    assert os.environ["DPM_ABC_AUTO_SEARCH"] == "1"
    assert os.environ["DPM_FORCE_ABC_SEARCH"] == "1"
    assert os.environ["DPM_ABC_SEARCH_ITERS"] == "5"
    assert os.environ["DPM_ABC_SEARCH_SEED"] == "7"
    assert os.environ["DPM_ABC_SEARCH_METRIC"] == "synth"
    assert os.environ["DPM_ABC_SEARCH_DIR"] == str((tmp_path / "cache_dir").resolve())
    assert os.environ["DPM_ABC_SEARCH_CANDIDATE_SCRIPTS"] == str(seed.resolve())
    assert os.environ["DPM_TOP_ABC_SEARCH"] == "1"
    assert os.environ["DPM_TOP_ABC_AUTO_SEARCH"] == "1"
    assert os.environ["DPM_TOP_ABC_SEARCH_METRIC"] == "synth"
    assert os.environ["DPM_TOP_ABC_SEARCH_ITERS"] == "5"
    assert os.environ["DPM_TOP_ABC_SEARCH_SEED"] == "7"
    assert os.environ["DPM_TOP_ABC_SEARCH_CANDIDATE_SCRIPTS"] == str(seed.resolve())
    assert "DPM_ABC_PASS" not in os.environ
    assert "DPM_ABC_SCRIPT" not in os.environ


def test_apply_abc_search_disabled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    clear_flow_env(monkeypatch)
    apply_options(build_parser().parse_args(["--no-abc-search"]), RepoPaths(tmp_path))
    assert os.environ["DPM_ABC_SEARCH"] == "0"
    assert os.environ["DPM_ABC_AUTO_SEARCH"] == "0"
    assert os.environ["DPM_ABC_PASS"] == "abc"
    assert "DPM_ABC_SCRIPT" not in os.environ
    assert os.environ["DPM_TOP_ABC_SEARCH"] == "1"
    assert os.environ["DPM_TOP_ABC_AUTO_SEARCH"] == "1"


def test_apply_top_abc_search_disabled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    clear_flow_env(monkeypatch)
    apply_options(build_parser().parse_args(["--no-top-abc-search"]), RepoPaths(tmp_path))
    assert os.environ["DPM_TOP_ABC_SEARCH"] == "0"
    assert os.environ["DPM_TOP_ABC_AUTO_SEARCH"] == "0"
    assert os.environ["DPM_TOP_ABC_PASS"] == "abc"
    assert "DPM_TOP_ABC_SCRIPT" not in os.environ


def test_apply_force_top_search_rejects_explicit_abc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    clear_flow_env(monkeypatch)
    script = tmp_path / "top.abc"
    script.write_text("&st\n", encoding="utf-8")
    args = build_parser().parse_args(["--force-top-abc-search", "--top-abc-script", str(script)])
    with pytest.raises(AssertionError, match="不能与显式"):
        apply_options(args, RepoPaths(tmp_path))


def test_apply_top_abc_search_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    clear_flow_env(monkeypatch)
    apply_options(build_parser().parse_args(["--top-abc-search-dir", "top_cache"]), RepoPaths(tmp_path))
    assert os.environ["DPM_TOP_ABC_SEARCH_DIR"] == str((tmp_path / "top_cache").resolve())


def test_apply_force_search_rejects_explicit_abc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    clear_flow_env(monkeypatch)
    script = tmp_path / "macro.abc"
    script.write_text("&st\n", encoding="utf-8")
    args = build_parser().parse_args(["--force-abc-search", "--abc-script", str(script)])
    with pytest.raises(AssertionError, match="不能与显式"):
        apply_options(args, RepoPaths(tmp_path))


def test_apply_options_exports_defaults(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    clear_flow_env(monkeypatch)
    pdk, freq = apply_options(build_parser().parse_args([]), RepoPaths(tmp_path))

    assert freq == 675.0
    assert pdk == (Path.home() / "skywater-pdk").resolve()
    assert os.environ["DPM_PDK"] == str(pdk)
    assert os.environ["DPM_DSP_FREQ_MHZ"] == "675"
    assert os.environ["DPM_CLOCK_UNCERTAINTY"] == "0.25"
    assert os.environ["DPM_UTILIZATION"] == "60"
    assert os.environ["DPM_MACRO_TOP_UTILIZATION"] == "76"
    assert os.environ["DPM_MACRO_UTILIZATION"] == "60"
    assert os.environ["DPM_MACRO_DENSITY"] == "0.58"
    assert os.environ["DPM_MACRO_ABC_TARGET_SCALE"] == "1.7"
    assert os.environ["DPM_ABC_SEARCH"] == "1"
    assert os.environ["DPM_ABC_AUTO_SEARCH"] == "1"
    assert os.environ["DPM_FORCE_ABC_SEARCH"] == "0"
    assert os.environ["DPM_ABC_SEARCH_METRIC"] == "place"
    assert os.environ["DPM_ABC_SEARCH_ITERS"] == "40"
    assert os.environ["DPM_ABC_SEARCH_SEED"] == "1"
    assert os.environ["DPM_ABC_SEARCH_INITIAL_OPS"] == "3"
    assert os.environ["DPM_ABC_SEARCH_TEMPERATURE"] == "0.03"
    assert os.environ["DPM_ABC_SEARCH_REVERT_AFTER"] == "15"
    assert os.environ["DPM_ABC_SEARCH_MAX_BODY"] == "30"
    assert os.environ["DPM_ABC_SEARCH_AREA_WEIGHT"] == "0.0001"
    assert os.environ["DPM_ABC_SEARCH_TARGET_WNS"] == "0.1"
    assert os.environ["DPM_ABC_SEARCH_TARGET_PENALTY"] == "2.0"
    assert os.environ["DPM_ABC_SEARCH_TIMEOUT"] == "180.0"
    assert os.environ["DPM_TOP_ABC_SEARCH"] == "1"
    assert os.environ["DPM_TOP_ABC_AUTO_SEARCH"] == "1"
    assert os.environ["DPM_FORCE_TOP_ABC_SEARCH"] == "0"
    assert os.environ["DPM_TOP_ABC_SEARCH_METRIC"] == "synth"
    assert os.environ["DPM_TOP_ABC_SEARCH_ITERS"] == "40"
    assert os.environ["DPM_TOP_ABC_SEARCH_SEED"] == "1"
    assert os.environ["DPM_TOP_ABC_SEARCH_AREA_WEIGHT"] == "0.0001"
    assert os.environ["DPM_TOP_ABC_SEARCH_TIMEOUT"] == "180.0"
    assert "DPM_TOP_ABC_PASS" not in os.environ
    assert "DPM_TOP_ABC_SCRIPT" not in os.environ
    assert "DPM_TOP_ABC_SEARCH_CANDIDATE_SCRIPTS" not in os.environ
    assert "DPM_ABC_PASS" not in os.environ
    assert "DPM_ABC_SCRIPT" not in os.environ
    assert "DPM_ABC_SEARCH_CANDIDATE_SCRIPTS" not in os.environ
    assert os.environ["DPM_PLACE_DENSITY"] == "0.6"
    assert os.environ["DPM_SDC"] == str((tmp_path / "asic/openroad/dpm_asic.sdc").resolve())
    assert os.environ["DPM_PLACE_RESYNTH_ITERS"] == "2"
    assert os.environ["DPM_VIRTUAL_CTS"] == "1"
    assert os.environ["DPM_VIRTUAL_CTS_MAX_SKEW"] == "0.05"
    assert os.environ["DPM_GRT_CRITICAL_NETS"] == "20"
    assert os.environ["DPM_REPAIR_SETUP_MARGIN"] == "1.0"
    assert os.environ["DPM_REPAIR_HOLD_MARGIN"] == "0.05"
    assert os.environ["DPM_GATE_CLONING"] == "1"
    assert os.environ["DPM_RESYNTH_ITERS"] == "200"
    assert os.environ["DPM_RESYNTH_REVERT_AFTER"] == "50"
    # virtual CTS / 迭代 resynth 隐含 timing-driven 布局
    assert os.environ["DPM_TIMING_DRIVEN_PLACE"] == "1"
    assert "DPM_THREADS" not in os.environ
    assert "DPM_RESYNTH_TEMP" not in os.environ


def test_apply_options_padframe_sdc(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    clear_flow_env(monkeypatch)
    apply_options(build_parser().parse_args(["--padframe"]), RepoPaths(tmp_path))
    assert os.environ["DPM_PADFRAME"] == "1"
    assert os.environ["DPM_SDC"] == str((tmp_path / "asic/openroad/dpm_asic_padframe.sdc").resolve())

    # 显式 --sdc 优先于 padframe 的默认 SDC
    apply_options(
        build_parser().parse_args(["--padframe", "--sdc", str(tmp_path / "custom.sdc")]),
        RepoPaths(tmp_path),
    )
    assert os.environ["DPM_SDC"] == str((tmp_path / "custom.sdc").resolve())


def test_run_gds_padframe_uses_ovtv2_and_io_cells_root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from dpm_asic_flow import cli

    paths = RepoPaths(tmp_path)
    paths.openroad_dir.mkdir(parents=True, exist_ok=True)
    (paths.openroad_dir / "final.def").write_text("", encoding="utf-8")

    # 只验证命令拼装，不启动 KLayout；把 stream/模式判断替换成记录器。
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: object())
    monkeypatch.setattr(cli, "padframe_mode", lambda: True)
    captured: list[list[str]] = []

    def fake_stream(command: list[str], cwd: Path) -> None:
        captured.append(command)

    monkeypatch.setattr(cli, "stream", fake_stream)
    run_gds(paths, tmp_path / "skywater-pdk")

    assert len(captured) == 1
    command = captured[0]
    assert "--io-lef" in command
    assert any("top_gpio_ovtv2" in item for item in command)
    assert any("top_power_hvc_wpadv2" in item for item in command)
    io_root = tmp_path / "skywater-pdk/libraries/sky130_fd_io/latest/cells"
    assert str(io_root) in command
    assert command.count("--cells-dir") == 2
    # 宏是固定存在的：顶层 GDS 必须同时带上宏 LEF/GDS。
    assert "--macro-lef" in command
    assert "--macro-gds" in command
    # PDK 的 OVTV2 pad 子单元自带 m1.3ab，padframe 的 GDS 合并需要启用修正。
    assert "--fix-pad-m1-spacing" in command


def test_apply_options_macro_defaults(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    clear_flow_env(monkeypatch)
    pdk, freq = apply_options(build_parser().parse_args([]), RepoPaths(tmp_path))

    assert pdk == (Path.home() / "skywater-pdk").resolve()
    assert freq == 675.0
    assert os.environ["DPM_DSP_FREQ_MHZ"] == "675"
    assert os.environ["DPM_CLOCK_UNCERTAINTY"] == "0.25"

    monkeypatch.setenv("DPM_DSP_FREQ_MHZ", "600")
    monkeypatch.setenv("DPM_CLOCK_UNCERTAINTY", "0.4")
    _, freq = apply_options(build_parser().parse_args([]), RepoPaths(tmp_path))
    assert freq == 600.0
    assert os.environ["DPM_CLOCK_UNCERTAINTY"] == "0.4"


def test_apply_options_precedence(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # 显式 flag > 环境变量 > 内置默认值
    clear_flow_env(monkeypatch)
    paths = RepoPaths(tmp_path)
    monkeypatch.setenv("DPM_VIRTUAL_CTS", "0")
    apply_options(build_parser().parse_args([]), paths)
    assert os.environ["DPM_VIRTUAL_CTS"] == "0"
    apply_options(build_parser().parse_args(["--virtual-cts"]), paths)
    assert os.environ["DPM_VIRTUAL_CTS"] == "1"
    apply_options(build_parser().parse_args(["--no-virtual-cts"]), paths)
    assert os.environ["DPM_VIRTUAL_CTS"] == "0"

    monkeypatch.setenv("DPM_GATE_CLONING", "0")
    apply_options(build_parser().parse_args([]), paths)
    assert os.environ["DPM_GATE_CLONING"] == "0"
    apply_options(build_parser().parse_args(["--gate-cloning"]), paths)
    assert os.environ["DPM_GATE_CLONING"] == "1"
    apply_options(build_parser().parse_args(["--no-gate-cloning"]), paths)
    assert os.environ["DPM_GATE_CLONING"] == "0"

    monkeypatch.setenv("DPM_REPAIR_SETUP_MARGIN", "0.5")
    apply_options(build_parser().parse_args(["--repair-setup-margin", "0.2"]), paths)
    assert os.environ["DPM_REPAIR_SETUP_MARGIN"] == "0.2"

    monkeypatch.setenv("DPM_REPAIR_HOLD_MARGIN", "0.2")
    apply_options(build_parser().parse_args(["--repair-hold-margin", "0.03"]), paths)
    assert os.environ["DPM_REPAIR_HOLD_MARGIN"] == "0.03"

    # padframe 仍叠加同一个 675MHz 宏流程，675MHz 默认频点/uncertainty 不变；
    # SDC 选 padframe 版本（顶层端口是 p_*）。
    monkeypatch.delenv("DPM_DSP_FREQ_MHZ", raising=False)
    monkeypatch.delenv("DPM_CLOCK_UNCERTAINTY", raising=False)
    monkeypatch.delenv("DPM_SDC", raising=False)
    _, freq = apply_options(build_parser().parse_args(["--padframe"]), paths)
    assert freq == 675.0
    assert os.environ["DPM_PADFRAME"] == "1"
    assert os.environ["DPM_CLOCK_UNCERTAINTY"] == "0.25"
    assert os.environ["DPM_SDC"] == str((tmp_path / "asic/openroad/dpm_asic_padframe.sdc").resolve())


def test_apply_options_asserts_invalid_values(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    clear_flow_env(monkeypatch)
    paths = RepoPaths(tmp_path)
    for argv in (
        ["--virtual-cts-max-skew-fraction", "2"],
        ["--grt-critical-nets", "101"],
        ["--repair-setup-margin", "-1"],
        ["--repair-hold-margin", "-1"],
        ["--place-resynth-iters", "-1"],
        ["--resynth-iters", "0"],
        ["--resynth-initial-ops", "0"],
        ["--resynth-revert-after", "-1"],
        ["--resynth-population-size", "0"],
        ["--resynth-temp", "0"],
        ["--threads", "-1"],
        ["--macro-core-utilization", "0"],
        ["--macro-core-utilization", "100"],
    ):
        with pytest.raises(AssertionError):
            apply_options(build_parser().parse_args(argv), paths)


def test_repo_paths_macro_layout(tmp_path: Path) -> None:
    paths = RepoPaths(tmp_path)
    assert paths.macro_dir == tmp_path / "build" / "asic" / "macro"
    assert paths.pad_frame_rtl_dir == tmp_path / "build" / "chisel" / "DigitalPhaseMeterPadFrame"
    assert paths.phase_meter_rtl_dir == tmp_path / "build" / "chisel" / "PhaseMeterA"


def test_write_macro_filelist_filters_verification(tmp_path: Path) -> None:
    root = make_repo(tmp_path)
    paths = RepoPaths(root)
    rtl = paths.phase_meter_rtl_dir
    rtl.mkdir(parents=True)
    (rtl / "filelist.f").write_text(
        "PhaseMeter.sv\nverification/assert/PhaseMeter_Verification_Assert.sv\nsub/DspCounter.sv\n",
        encoding="utf-8",
    )
    paths.synth_dir.mkdir(parents=True)

    text = write_macro_filelist(paths).read_text(encoding="utf-8")

    assert text.splitlines() == [
        "../../chisel/PhaseMeterA/PhaseMeter.sv",
        "../../chisel/PhaseMeterA/sub/DspCounter.sv",
    ]


def test_rewrite_macro_instance_renames_kept_hierarchy_type(tmp_path: Path) -> None:
    netlist = tmp_path / "top.v"
    netlist.write_text(
        "module DigitalPhaseMeterTop(clock);\n"
        "  \\PhaseMeter$DigitalPhaseMeterTop.controller.phaseMeter  controller_phaseMeter (\n"
        "    .clock(clock)\n"
        "  );\n"
        "endmodule\n",
        encoding="utf-8",
    )
    rewrite_macro_instance(netlist)
    text = netlist.read_text(encoding="utf-8")
    assert "PhaseMeter  controller_phaseMeter (" in text
    assert "DigitalPhaseMeterTop.controller.phaseMeter" not in text.split("controller_phaseMeter")[0]

    with pytest.raises(AssertionError, match="blackbox 实例"):
        rewrite_macro_instance(netlist)
    netlist.write_text("module DigitalPhaseMeterTop();\nendmodule\n", encoding="utf-8")
    with pytest.raises(AssertionError, match="blackbox 实例"):
        rewrite_macro_instance(netlist)


def test_write_synth_filelist_uses_paths_relative_to_the_filelist(tmp_path: Path) -> None:
    root = make_repo(tmp_path)
    paths = RepoPaths(root)
    rtl = paths.rtl_dir
    rtl.mkdir(parents=True)
    (rtl / "filelist.f").write_text("A.sv\nverification/assert/B.sv\nsub/C.sv\n", encoding="utf-8")
    paths.synth_dir.mkdir(parents=True)

    text = write_synth_filelist(paths).read_text(encoding="utf-8")

    assert text.splitlines() == [
        "../../chisel/DigitalPhaseMeterTopA/A.sv",
        "../../chisel/DigitalPhaseMeterTopA/sub/C.sv",
    ]


def test_write_synth_filelist_padframe_uses_padframe_rtl(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    root = make_repo(tmp_path)
    paths = RepoPaths(root)
    monkeypatch.setenv("DPM_PADFRAME", "1")
    rtl = paths.pad_frame_rtl_dir
    rtl.mkdir(parents=True)
    (rtl / "filelist.f").write_text("DigitalPhaseMeterPadFrame.sv\nverification/assert/B.sv\nDigitalPhaseMeterTop.sv\n", encoding="utf-8")
    paths.synth_dir.mkdir(parents=True)

    text = write_synth_filelist(paths).read_text(encoding="utf-8")

    assert text.splitlines() == [
        "../../chisel/DigitalPhaseMeterPadFrame/DigitalPhaseMeterPadFrame.sv",
        "../../chisel/DigitalPhaseMeterPadFrame/DigitalPhaseMeterTop.sv",
    ]


def test_prepare_pdk_parser_accepts_corner_list(monkeypatch: pytest.MonkeyPatch) -> None:
    clear_flow_env(monkeypatch)
    parser = prepare_pdk.build_parser()
    assert parser.formatter_class is argparse.ArgumentDefaultsHelpFormatter
    assert parser.parse_args([]).corners == list(CORNERS)
    assert parser.parse_args([]).pdk == Path.home() / "skywater-pdk"
    args = parser.parse_args(["--corner", CORNERS[0], CORNERS[2]])
    assert args.corners == [CORNERS[0], CORNERS[2]]


def test_default_corners_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DPM_CORNER", "ff_100C_1v95, ss_100C_1v60")
    assert prepare_pdk.default_corners() == ["ff_100C_1v95", "ss_100C_1v60"]
    assert prepare_pdk.build_parser().parse_args([]).corners == ["ff_100C_1v95", "ss_100C_1v60"]

    monkeypatch.delenv("DPM_CORNER")
    assert prepare_pdk.default_corners() == list(CORNERS)


def test_main_rejects_bad_repo_root(tmp_path: Path) -> None:
    with pytest.raises(AssertionError, match="不像本仓库"):
        main(["--repo-root", str(tmp_path)])
