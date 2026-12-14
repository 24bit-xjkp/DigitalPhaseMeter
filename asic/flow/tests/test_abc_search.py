"""`dpm-asic-abc-search` 的纯 Python 单元测试（不启动 Yosys/OpenROAD）。"""

from __future__ import annotations

import json
import random
from pathlib import Path

import pytest
from dpm_asic_flow.abc_search import (
    ABC_SPEED_BODY,
    CACHE_FILENAME,
    MAP_TAIL,
    SCRIPT_FILENAME,
    SEARCH_CACHE_VERSION,
    Candidate,
    LibertyAreas,
    SearchConfig,
    _load_candidate_script,
    _seed_candidates,
    _sha256_file,
    build_parser,
    candidate_score,
    check_search_cache,
    ensure_search_result,
    netlist_area,
    parse_liberty_areas,
    parse_openroad_metrics,
    random_neighbor,
    search_context,
    search_hyperparameters,
)
from dpm_asic_flow.paths import RepoPaths


def test_candidate_appends_mapping_tail() -> None:
    candidate = Candidate(("&st", "&dc2"))
    lines = candidate.script_text().splitlines()
    assert lines == ["&st", "&dc2", *MAP_TAIL]
    assert candidate.key() == Candidate(("&st", "&dc2")).key()
    assert candidate.key() != Candidate(("&st",)).key()


def test_parse_liberty_areas_and_netlist(tmp_path: Path) -> None:
    liberty = tmp_path / "lib.lib"
    liberty.write_text(
        "library (sky130_fd_sc_hs) {\n"
        '  cell ("sky130_fd_sc_hs__inv_1") {\n'
        "    area : 3.75 ;\n"
        "  }\n"
        '  cell ("sky130_fd_sc_hs__nand2_1") {\n'
        "    area : 5.0 ;\n"
        "  }\n"
        "}\n",
        encoding="utf-8",
    )
    areas = LibertyAreas(liberty)
    netlist = tmp_path / "netlist.v"
    netlist.write_text(
        "module top();\n"
        "  sky130_fd_sc_hs__inv_1 u0 (.A(a), .Y(b));\n"
        "  sky130_fd_sc_hs__nand2_1 u1 (.A(a), .B(b), .Y(c));\n"
        "  sky130_fd_sc_hs__inv_1 u2 (.A(c), .Y(d));\n"
        "endmodule\n",
        encoding="utf-8",
    )
    total, count = netlist_area(netlist, areas)
    assert count == 3
    assert total == pytest.approx(12.5)

    hd_netlist = tmp_path / "hd_netlist.v"
    hd_netlist.write_text(
        "module top();\n"
        "  sky130_fd_sc_hd__inv_1 u0 (.A(a), .Y(b));\n"
        "  sky130_fd_sc_hs__inv_1 u1 (.A(a), .Y(c));\n"
        "  PhaseMeter u2 ();\n"
        "endmodule\n",
        encoding="utf-8",
    )
    hd_areas = LibertyAreas(liberty)
    hd_areas._areas["sky130_fd_sc_hd__inv_1"] = 2.0
    hd_total, hd_count = netlist_area(hd_netlist, hd_areas, "sky130_fd_sc_hd__")
    assert hd_count == 1
    assert hd_total == pytest.approx(2.0)


def test_parse_liberty_areas_ignores_cells_without_area() -> None:
    areas = parse_liberty_areas('cell ("a") { pin (A) { } } cell ("b") { area : 2; }')
    assert areas == {"b": 2.0}


def test_parse_openroad_metrics() -> None:
    text = "...\nEVAL_AREA 6871.5216\nEVAL_WNS +0.1440\n..."
    assert parse_openroad_metrics(text) == pytest.approx((6871.5216, 0.1440))
    with pytest.raises(ValueError, match="EVAL_AREA"):
        parse_openroad_metrics("nothing")


def test_candidate_score_prefers_timing_and_penalizes_target() -> None:
    fast_area = 7000.0
    assert candidate_score(fast_area, 0.15) > candidate_score(fast_area, 0.05)
    assert candidate_score(6800.0, 0.15) > candidate_score(7000.0, 0.15)
    assert candidate_score(7000.0, 0.05, target_wns_ns=0.1) < candidate_score(7000.0, 0.05, target_wns_ns=0.0)
    assert candidate_score(7000.0, None) == pytest.approx(-0.7)
    with pytest.raises(ValueError, match="面积"):
        candidate_score(0.0, 0.1)


def test_random_neighbor_moves_are_valid() -> None:
    rng = random.Random(1)
    candidate = Candidate(("&st", "&dc2", "&nf"))
    for _ in range(50):
        neighbor = random_neighbor(candidate, rng, max_body=5)
        assert 1 <= len(neighbor.body) <= 5
        assert all(isinstance(op, str) and op for op in neighbor.body)


def test_seed_candidates_include_abc_speed_and_are_unique() -> None:
    seeds = _seed_candidates(random.Random(1), initial_ops=3)
    assert Candidate(ABC_SPEED_BODY) in seeds
    assert len({seed.key() for seed in seeds}) == len(seeds)


def test_load_candidate_script_strips_tail(tmp_path: Path) -> None:
    path = tmp_path / "candidate.abc"
    path.write_text("\n".join(["&st", "&dc2", *MAP_TAIL]) + "\n", encoding="utf-8")
    assert _load_candidate_script(path).body == ("&st", "&dc2")


def test_cli_parser_defaults() -> None:
    args = build_parser().parse_args([])
    assert args.target == "macro"
    assert args.metric is None
    assert args.iters == 40
    assert args.area_weight == pytest.approx(1e-4)
    assert args.target_wns == pytest.approx(0.1)
    assert args.no_baseline is False
    assert args.force is False

    top_args = build_parser().parse_args(["--target", "top"])
    assert top_args.target == "top"
    assert top_args.metric is None


def _write_fake_cache(run_dir: Path, paths: RepoPaths, config: SearchConfig) -> dict[str, object]:
    run_dir.mkdir(parents=True, exist_ok=True)
    script = run_dir / SCRIPT_FILENAME
    script.write_text("&st\n", encoding="utf-8")
    metadata = {
        "cache_version": SEARCH_CACHE_VERSION,
        "hyperparameters": search_hyperparameters(config),
        "context": search_context(paths, config),
        "script_sha256": _sha256_file(script),
        "created_at": "2026-01-01T00:00:00+00:00",
        "baseline": {"ok": True, "area_um2": 7000.0, "wns_ns": 0.02, "score": -0.68},
        "best": {"ok": True, "area_um2": 6800.0, "wns_ns": 0.15, "score": -0.53},
    }
    (run_dir / CACHE_FILENAME).write_text(json.dumps(metadata), encoding="utf-8")
    return metadata


def test_search_cache_hit_and_miss_reasons(tmp_path: Path) -> None:
    paths = RepoPaths(tmp_path / "repo")
    config = SearchConfig(iters=7, seed=3)
    run_dir = tmp_path / "cache"
    metadata = _write_fake_cache(run_dir, paths, config)

    assert search_hyperparameters(config)["iters"] == 7

    hit = check_search_cache(paths, run_dir, config)
    assert hit.hit and hit.metadata == metadata

    changed = check_search_cache(paths, run_dir, SearchConfig(iters=8, seed=3))
    assert not changed.hit
    assert "hyperparameters.iters" in changed.reason

    (run_dir / SCRIPT_FILENAME).write_text("&dc2\n", encoding="utf-8")
    modified = check_search_cache(paths, run_dir, config)
    assert not modified.hit
    assert "脚本内容" in modified.reason

    (run_dir / CACHE_FILENAME).unlink()
    missing_cache = check_search_cache(paths, run_dir, config)
    assert not missing_cache.hit
    assert "缺少缓存元数据" in missing_cache.reason

    (run_dir / SCRIPT_FILENAME).unlink()
    missing_script = check_search_cache(paths, run_dir, config)
    assert not missing_script.hit
    assert "缺少缓存脚本" in missing_script.reason


def test_ensure_search_result_skips_or_forces(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    paths = RepoPaths(tmp_path / "repo")
    config = SearchConfig(iters=2)
    run_dir = tmp_path / "cache"
    metadata = _write_fake_cache(run_dir, paths, config)
    from dpm_asic_flow import abc_search

    def fail_run_search(*args: object, **kwargs: object) -> None:
        raise AssertionError("缓存命中时不应该重新搜索")

    monkeypatch.setattr(abc_search, "run_search", fail_run_search)
    assert ensure_search_result(paths, run_dir, config) == metadata

    calls: list[tuple[RepoPaths, Path, SearchConfig, bool]] = []

    def fake_run_search(
        inner_paths: RepoPaths,
        inner_run_dir: Path,
        inner_config: SearchConfig,
        *,
        verbose: bool = True,
    ) -> dict[str, object]:
        calls.append((inner_paths, inner_run_dir, inner_config, verbose))
        return {"best": {"ok": True}}

    monkeypatch.setattr(abc_search, "run_search", fake_run_search)
    assert ensure_search_result(paths, run_dir, config, force=True) == {"best": {"ok": True}}
    assert calls and calls[0][2] == config


def test_search_config_from_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seed = tmp_path / "seed.abc"
    seed.write_text("&st\n", encoding="utf-8")
    monkeypatch.setenv("DPM_ABC_SEARCH_METRIC", "synth")
    monkeypatch.setenv("DPM_ABC_SEARCH_ITERS", "9")
    monkeypatch.setenv("DPM_ABC_SEARCH_SEED", "4")
    monkeypatch.setenv("DPM_ABC_SEARCH_CANDIDATE_SCRIPTS", str(seed))
    config = SearchConfig.from_env()
    assert config.metric == "synth"
    assert config.iters == 9
    assert config.seed == 4
    assert config.candidate_scripts == (str(seed),)
    assert config.target == "macro"


def test_search_config_from_env_top(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seed = tmp_path / "seed.abc"
    seed.write_text("&st\n", encoding="utf-8")
    for name in (
        "DPM_TOP_ABC_SEARCH_METRIC",
        "DPM_TOP_ABC_SEARCH_ITERS",
        "DPM_TOP_ABC_SEARCH_SEED",
        "DPM_TOP_ABC_SEARCH_CANDIDATE_SCRIPTS",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DPM_TOP_ABC_SEARCH_ITERS", "9")
    monkeypatch.setenv("DPM_TOP_ABC_SEARCH_SEED", "4")
    monkeypatch.setenv("DPM_TOP_ABC_SEARCH_CANDIDATE_SCRIPTS", str(seed))
    config = SearchConfig.from_env("top")
    assert config.target == "top"
    assert config.metric == "synth"
    assert config.iters == 9
    assert config.seed == 4
    assert config.candidate_scripts == (str(seed),)


def test_search_config_validation(tmp_path: Path) -> None:
    SearchConfig().validate()
    SearchConfig(target="top", metric="synth").validate()
    with pytest.raises(AssertionError, match="metric"):
        SearchConfig(metric="bad").validate()
    with pytest.raises(AssertionError, match="metric=synth"):
        SearchConfig(target="top", metric="place").validate()
    with pytest.raises(AssertionError, match="target"):
        SearchConfig(target="bad").validate()
    with pytest.raises(AssertionError, match="temperature"):
        SearchConfig(temperature=0.0).validate()
    with pytest.raises(AssertionError, match="种子脚本不存在"):
        SearchConfig(candidate_scripts=(str(tmp_path / "missing.abc"),)).validate()


def test_search_cache_separates_macro_and_top(tmp_path: Path) -> None:
    paths = RepoPaths(tmp_path / "repo")
    run_dir = tmp_path / "cache"
    macro_config = SearchConfig(iters=2)
    top_config = SearchConfig(target="top", metric="synth", iters=2)
    assert search_hyperparameters(macro_config)["target"] == "macro"
    assert search_hyperparameters(top_config)["target"] == "top"
    assert search_context(paths, top_config)["padframe"] is False

    metadata = _write_fake_cache(run_dir, paths, top_config)
    hit = check_search_cache(paths, run_dir, top_config)
    assert hit.hit and hit.metadata == metadata
    mismatch = check_search_cache(paths, run_dir, macro_config)
    assert not mismatch.hit
    assert "hyperparameters.target" in mismatch.reason
