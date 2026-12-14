"""PhaseMeter 硬宏与顶层 HD 模块的 ABC 脚本搜索（类似 OpenROAD resynth 的 Python 实现）。

流程：
  1. 用 Yosys 的 ``abc_new``（GIA/ABC9 前端）运行候选 GIA 脚本，脚本末尾固定
     追加一次标准单元映射（``&if -g -K 6; &synch2 -r; &nf``）；
  2. 解析综合网表的标准单元面积：硬宏用 HS 库，顶层用 HD 库；
  3. 硬宏可选 ``asic/synth/abc_eval_macro.tcl`` 做一次快速 floorplan + 全局
     布局 + repair_design + 详细布局，得到 placement 后的 ss setup WNS；顶层
     固定按综合面积评估（50MHz 时序余量很大，面积是主要目标）；
  4. 以 ``wns - area_weight * area`` 为目标（顶层只有面积项），用模拟退火
     搜索操作序列；
  5. 把每个候选的脚本、网表、日志与指标写到目标对应的缓存目录。

用法::

    uv run dpm-asic-abc-search --iters 60
    uv run dpm-asic-abc-search --metric synth --iters 120
    uv run dpm-asic-abc-search --target top --iters 60
    uv run dpm-asic-abc-search --candidate-script path/to/seed.abc --iters 20

搜索结果与搜索超参数缓存到 ``build/asic/abc_search/``（硬宏）或
``build/asic/abc_search_top/``（顶层）的 ``best.abc`` / ``cache.json``；
``dpm-asic-flow`` 的默认 ``synth``/``all`` 会先调用本模块，命中缓存时跳过
搜索并报告，超参数/评估上下文变化时自动重搜。直接运行
``dpm-asic-abc-search`` 时也可以复用同一缓存，``--force`` 强制重搜。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import random
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from .paths import RepoPaths, find_repo_root

# 搜索缓存格式/算法版本。修改搜索操作集、评估方式或缓存结构时递增
# SEARCH_ALGORITHM_VERSION，让旧缓存自动失效。
SEARCH_CACHE_VERSION = 1
SEARCH_ALGORITHM_VERSION = 1
CACHE_FILENAME = "cache.json"
SCRIPT_FILENAME = "best.abc"
SEARCH_TARGETS = ("macro", "top")
TOP_SEARCH_DIRNAME = "abc_search_top"


@dataclass(frozen=True)
class SearchConfig:
    """一次脚本搜索的全部超参数（也是缓存比较的输入）。"""

    target: str = "macro"
    metric: str = "place"
    iters: int = 40
    seed: int = 1
    initial_ops: int = 3
    temperature: float = 0.03
    revert_after: int = 15
    max_body: int = 30
    area_weight: float = 1e-4
    target_wns: float = 0.1
    target_penalty: float = 2.0
    timeout: float = 180.0
    candidate_scripts: tuple[str, ...] = ()
    no_baseline: bool = False

    def validate(self) -> None:
        assert self.target in SEARCH_TARGETS, f"搜索 target 必须是 {'/'.join(SEARCH_TARGETS)}，收到 {self.target!r}"
        assert self.metric in ("place", "synth"), f"搜索 metric 必须是 place/synth，收到 {self.metric!r}"
        if self.target == "top":
            assert self.metric == "synth", "顶层目标的 ABC 搜索固定按综合面积评估（metric=synth）"
        assert self.iters >= 0, f"搜索 iters 必须 >= 0，收到 {self.iters}"
        assert self.initial_ops >= 1, f"搜索 initial_ops 必须 >= 1，收到 {self.initial_ops}"
        assert self.temperature > 0.0, f"搜索 temperature 必须 > 0，收到 {self.temperature}"
        assert self.revert_after >= 0, f"搜索 revert_after 必须 >= 0，收到 {self.revert_after}"
        assert self.max_body >= 1, f"搜索 max_body 必须 >= 1，收到 {self.max_body}"
        assert self.area_weight >= 0.0, f"搜索 area_weight 必须 >= 0，收到 {self.area_weight}"
        assert self.target_penalty >= 0.0, f"搜索 target_penalty 必须 >= 0，收到 {self.target_penalty}"
        assert self.timeout > 0.0, f"搜索 timeout 必须 > 0，收到 {self.timeout}"
        for script in self.candidate_scripts:
            path = Path(script)
            assert path.is_file(), f"搜索种子脚本不存在：{path}"

    @classmethod
    def from_env(cls, target: str = "macro") -> "SearchConfig":
        """从目标对应的环境变量构造配置，供 dpm-asic-flow 使用。

        硬宏读取 ``DPM_ABC_SEARCH_*``，顶层读取 ``DPM_TOP_ABC_SEARCH_*``。
        顶层默认用 ``metric=synth``（只看综合面积），硬宏默认 ``metric=place``。
        """

        prefix = "DPM_ABC_SEARCH_" if target == "macro" else "DPM_TOP_ABC_SEARCH_"
        default_metric = "place" if target == "macro" else "synth"
        candidate_text = os.environ.get(f"{prefix}CANDIDATE_SCRIPTS", "").strip()
        candidate_scripts = tuple(part for part in candidate_text.split(os.pathsep) if part) if candidate_text else ()
        metric = os.environ.get(f"{prefix}METRIC", default_metric).strip() or default_metric
        config = cls(
            target=target,
            metric=metric,
            iters=int(os.environ.get(f"{prefix}ITERS", "40")),
            seed=int(os.environ.get(f"{prefix}SEED", "1")),
            initial_ops=int(os.environ.get(f"{prefix}INITIAL_OPS", "3")),
            temperature=float(os.environ.get(f"{prefix}TEMPERATURE", "0.03")),
            revert_after=int(os.environ.get(f"{prefix}REVERT_AFTER", "15")),
            max_body=int(os.environ.get(f"{prefix}MAX_BODY", "30")),
            area_weight=float(os.environ.get(f"{prefix}AREA_WEIGHT", "1e-4")),
            target_wns=float(os.environ.get(f"{prefix}TARGET_WNS", "0.1")),
            target_penalty=float(os.environ.get(f"{prefix}TARGET_PENALTY", "2.0")),
            timeout=float(os.environ.get(f"{prefix}TIMEOUT", "180.0")),
            candidate_scripts=candidate_scripts,
            no_baseline=os.environ.get(f"{prefix}NO_BASELINE", "0") == "1",
        )
        config.validate()
        return config


# 固定的映射收尾：GIA 优化结束后必须做一次标准单元映射，否则 abc_new 会报
# “ABC returned unmapped node”。`&nf` 收掉多余节点，同时保留映射结果。
MAP_TAIL: tuple[str, ...] = ("&if -g -K 6", "&synch2 -r", "&nf")

# OpenROAD rmp/src/gia.cpp 的 12 个 GIA 操作，另加 Yosys/ABC 常用等价变换。
# 这些命令都作用在 GIA 上，可以任意拼接；末尾的映射尾由 MAP_TAIL 负责。
MUTATION_OPS: tuple[str, ...] = (
    "&st",
    "&dch -r",
    "&dch -f -r",
    "&syn2",
    "&syn2 -m -R 10",
    "&syn3",
    "&syn4",
    "&dc2",
    "&b",
    "&b -d",
    "&reduce",
    "&retime",
    "&nf",
    "&scorr",
    "&sweep",
    "&sopb -R 10 -C 4",
    "&blut -a -K 6",
    "&if -g -K 6",
    "&synch2 -r",
    "&mfs",
)

# Yosys abc_new 默认 "speed" 脚本的等价种子：4 个完整轮次，加上 MAP_TAIL
# 构成 5 轮。搜索从它出发，再做加/删/交换。
ABC_SPEED_BODY: tuple[str, ...] = (
    "&st",
    "&dch -r",
    "&nf",
    *(("&st", "&syn2", "&if -g -K 6", "&synch2 -r", "&nf") * 4),
)

# 轻量种子：不做完整多轮，让退火可以走向更短/更长脚本。
SIMPLE_SEED_BODIES: tuple[tuple[str, ...], ...] = (
    ("&st", "&dch -r", "&nf"),
    ("&scorr", "&sweep", "&dc2", "&dch -f -r"),
    ("&st", "&dc2", "&dch -r", "&nf"),
    ("&st", "&syn2", "&dch -r", "&nf"),
    *(ABC_SPEED_BODY[0 : 3 + 5 * cycles] for cycles in (1, 2, 3)),
)

_LIBERTY_CELL_RE = re.compile(r"\bcell\s*\(\s*\"?([A-Za-z0-9_]+)\"?\s*\)\s*\{")
_LIBERTY_AREA_RE = re.compile(r"\barea\s*:\s*([0-9.eE+-]+)\s*;")
_OPENROAD_AREA_RE = re.compile(r"^EVAL_AREA\s+([0-9.eE+-]+)\s*$", re.MULTILINE)
_OPENROAD_WNS_RE = re.compile(r"^EVAL_WNS\s+([0-9.eE+-]+)\s*$", re.MULTILINE)


@dataclass(frozen=True)
class Candidate:
    """一组 GIA 操作（不含固定映射尾）。"""

    body: tuple[str, ...]

    def script_text(self) -> str:
        return "\n".join((*self.body, *MAP_TAIL)) + "\n"

    def key(self) -> str:
        digest = hashlib.sha1(self.script_text().encode("utf-8")).hexdigest()
        return digest[:16]

    def display(self) -> str:
        return "[" + ", ".join(self.body) + "]"


@dataclass
class EvalResult:
    label: str
    ok: bool
    candidate: Candidate | None = None
    area_um2: float | None = None
    wns_ns: float | None = None
    score: float | None = None
    error: str = ""
    netlist: Path | None = None
    yosys_log: Path | None = None
    openroad_log: Path | None = None
    elapsed_s: float = 0.0


class LibertyAreas:
    """从 Liberty 里读单元面积；只读取所需库，避免每次评估重新解析。"""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._areas = parse_liberty_areas(path.read_text(encoding="utf-8", errors="replace"))

    def area(self, cell: str) -> float:
        return self._areas.get(cell, 0.0)


def parse_liberty_areas(text: str) -> dict[str, float]:
    """解析 Liberty 里所有 ``cell (...) { area : ... }`` 的面积。"""
    areas: dict[str, float] = {}
    for match in _LIBERTY_CELL_RE.finditer(text):
        name = match.group(1)
        start = match.end() - 1
        depth = 0
        end = start
        for end in range(start, len(text)):
            char = text[end]
            if char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    break
        body = text[start:end]
        area_match = _LIBERTY_AREA_RE.search(body)
        if area_match is not None:
            areas[name] = float(area_match.group(1))
    return areas


def netlist_area(
    netlist: Path,
    areas: LibertyAreas,
    cell_prefix: str = "sky130_fd_sc_hs__",
) -> tuple[float, int]:
    """统计网表里指定库前缀标准单元的总面积与单元数。"""
    text = netlist.read_text(encoding="utf-8", errors="replace")
    cells = re.findall(r"^\s*(" + re.escape(cell_prefix) + r"\w+)\s+", text, re.MULTILINE)
    total = sum(areas.area(cell) for cell in cells)
    return total, len(cells)


def parse_openroad_metrics(text: str) -> tuple[float, float]:
    """从快速评估 Tcl 的输出中读取 EVAL_AREA / EVAL_WNS。"""
    area_match = _OPENROAD_AREA_RE.search(text)
    wns_match = _OPENROAD_WNS_RE.search(text)
    if area_match is None or wns_match is None:
        raise ValueError("OpenROAD 评估输出里缺少 EVAL_AREA / EVAL_WNS")
    return float(area_match.group(1)), float(wns_match.group(1))


def candidate_score(
    area_um2: float,
    wns_ns: float | None,
    *,
    area_weight: float = 1e-4,
    target_wns_ns: float = 0.1,
    target_penalty: float = 2.0,
) -> float:
    """把面积与时序折成一个可比较的分数；越大越好。

    ``area_weight`` 表示每 um² 面积折算成多少 ns 的时序价值：默认 1e-4，
    即 100um² 换 10ps。``target_wns_ns`` 以下按 ``target_penalty`` 额外扣分，
    避免搜索为了面积牺牲签核余量。
    """
    if not math.isfinite(area_um2) or area_um2 <= 0.0:
        raise ValueError(f"面积必须是正数，收到 {area_um2}")
    if wns_ns is None:
        return -area_weight * area_um2
    score = wns_ns - area_weight * area_um2
    if target_wns_ns > 0.0 and wns_ns < target_wns_ns:
        score -= target_penalty * (target_wns_ns - wns_ns)
    return score


def random_neighbor(candidate: Candidate, rng: random.Random, max_body: int = 30) -> Candidate:
    """随机加、删、交换一个操作；与 OpenROAD resynth 的邻域一致。"""
    body = list(candidate.body)
    moves = ["add"]
    if len(body) > 1:
        moves += ["remove", "swap"]
    move = rng.choice(moves)
    if move == "add" and len(body) < max_body:
        position = rng.randrange(len(body) + 1)
        body.insert(position, rng.choice(MUTATION_OPS))
    elif move == "remove" and len(body) > 1:
        body.pop(rng.randrange(len(body)))
    elif move == "swap" and len(body) > 1:
        index = rng.randrange(len(body) - 1)
        body[index], body[index + 1] = body[index + 1], body[index]
    return Candidate(tuple(body))


class AbcSearch:
    """在仓库内运行候选脚本、收集指标并执行模拟退火。"""

    def __init__(
        self,
        paths: RepoPaths,
        run_dir: Path,
        *,
        target: str = "macro",
        metric: str = "place",
        area_weight: float = 1e-4,
        target_wns_ns: float = 0.1,
        target_penalty: float = 2.0,
        timeout_s: float = 180.0,
        verbose: bool = True,
    ) -> None:
        if target not in SEARCH_TARGETS:
            raise SystemExit(f"搜索 target 必须是 {'/'.join(SEARCH_TARGETS)}，收到 {target!r}")
        if target == "top" and metric != "synth":
            raise SystemExit("顶层目标的 ABC 搜索固定按综合面积评估（metric=synth）")
        self.paths = paths
        self.run_dir = run_dir
        self.target = target
        self.metric = metric
        self.area_weight = area_weight
        self.target_wns_ns = target_wns_ns
        self.target_penalty = target_penalty
        self.timeout_s = timeout_s
        self.verbose = verbose

        self.scripts_dir = run_dir / "scripts"
        self.netlists_dir = run_dir / "netlists"
        self.logs_dir = run_dir / "logs"
        for directory in (self.scripts_dir, self.netlists_dir, self.logs_dir):
            directory.mkdir(parents=True, exist_ok=True)
        self.results_path = run_dir / "results.jsonl"
        self.results_path.write_text("", encoding="utf-8")

        if target == "macro":
            self.padframe = False
            self.cell_prefix = "sky130_fd_sc_hs__"
            library = paths.build_dir / "sky130_fd_sc_hs__ss_100C_1v60_synth.lib"
            self.synth_script = paths.synth_script_dir / "synth_macro.ys"
            self.netlist_marker = "build/asic/macro/phase_meter_synth.v"
            eval_tcl: Path | None = paths.synth_script_dir / "abc_eval_macro.tcl"
            setup_hint = "`uv run dpm-asic-flow synth`"
        else:
            self.padframe = os.environ.get("DPM_PADFRAME", "").strip() == "1"
            self.cell_prefix = "sky130_fd_sc_hd__"
            library = paths.build_dir / "sky130_fd_sc_hd__ss_100C_1v60_synth.lib"
            self.synth_script = paths.synth_script_dir / ("synth_padframe.ys" if self.padframe else "synth.ys")
            self.netlist_marker = "build/asic/synth/dpm_asic_synth.v"
            eval_tcl = None
            setup_hint = "`uv run dpm-asic-flow synth --padframe`" if self.padframe else "`uv run dpm-asic-flow synth`"
            if self.padframe:
                for required in (
                    paths.build_dir / "sky130_fd_io_pads.lib",
                    paths.build_dir / "padframe_power_blackboxes.v",
                ):
                    if not required.is_file():
                        raise SystemExit(f"缺少 {required}，请先运行 {setup_hint} 准备 padframe 派生文件。")

        if not library.is_file():
            raise SystemExit(f"缺少 {library}，请先运行 {setup_hint} 准备 PDK 派生文件。")
        self.areas = LibertyAreas(library)
        if not self.synth_script.is_file():
            raise SystemExit(f"缺少 {self.synth_script}")
        if eval_tcl is not None and not eval_tcl.is_file():
            raise SystemExit(f"缺少 {eval_tcl}")
        self.eval_tcl = eval_tcl

        self.cache: dict[str, EvalResult] = {}
        self.evaluated = 0
        self.started = time.monotonic()

    # ------------------------------------------------------------------
    # 单个候选的 Yosys / OpenROAD 评估
    # ------------------------------------------------------------------
    def _run(self, command: Sequence[str], *, cwd: Path, env: dict[str, str], log_path: Path, timeout_s: float) -> int:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("w", encoding="utf-8") as stream:
            stream.write("+ " + " ".join(str(part) for part in command) + "\n")
            stream.flush()
            try:
                completed = subprocess.run(
                    command,
                    cwd=cwd,
                    env=env,
                    stdout=stream,
                    stderr=subprocess.STDOUT,
                    timeout=timeout_s,
                    check=False,
                )
            except subprocess.TimeoutExpired:
                stream.write(f"\n[timeout after {timeout_s:g}s]\n")
                return 124
        return completed.returncode

    def _candidate_synth_script(self, name: str, netlist: Path) -> Path:
        text = self.synth_script.read_text(encoding="utf-8")
        old = self.netlist_marker
        count = text.count(old)
        if count != 1:
            raise SystemExit(f"{self.synth_script} 里应当恰有一处 {old}，实际 {count} 处")
        path = self.logs_dir / f"{name}.ys"
        path.write_text(text.replace(old, netlist.as_posix()), encoding="utf-8")
        return path

    def _synth_env(self) -> dict[str, str]:
        env = dict(os.environ)
        if self.target == "macro":
            env.setdefault("DPM_DSP_FREQ_MHZ", "675")
        else:
            env["DPM_PADFRAME"] = "1" if self.padframe else "0"
        return env

    def _run_yosys(self, candidate: Candidate, script_path: Path, netlist: Path, log_path: Path) -> int:
        yosys_script = self._candidate_synth_script(candidate.key(), netlist)
        env = self._synth_env()
        if self.target == "macro":
            env["DPM_ABC_PASS"] = "abc_new"
            env["DPM_ABC_SCRIPT"] = str(script_path.resolve())
        else:
            env["DPM_TOP_ABC_PASS"] = "abc_new"
            env["DPM_TOP_ABC_SCRIPT"] = str(script_path.resolve())
        return self._run(
            ["yosys", "-s", str(yosys_script)],
            cwd=self.paths.root,
            env=env,
            log_path=log_path,
            timeout_s=self.timeout_s,
        )

    def _run_openroad(self, netlist: Path, log_path: Path) -> tuple[float, float]:
        if self.eval_tcl is None:
            raise SystemExit("当前搜索目标没有配置 OpenROAD 快速评估脚本")
        env = dict(os.environ)
        env["EVAL_NETLIST"] = str(netlist.resolve())
        env.setdefault("DPM_DSP_FREQ_MHZ", "675")
        returncode = self._run(
            ["openroad", "-no_init", "-exit", str(self.eval_tcl.resolve())],
            cwd=self.paths.root,
            env=env,
            log_path=log_path,
            timeout_s=self.timeout_s,
        )
        text = log_path.read_text(encoding="utf-8", errors="replace")
        if returncode != 0:
            tail = "\n".join(text.splitlines()[-15:])
            raise RuntimeError(f"openroad 评估失败（退出码 {returncode}）：\n{tail}")
        return parse_openroad_metrics(text)

    def evaluate(self, candidate: Candidate, label: str = "") -> EvalResult:
        key = candidate.key()
        if key in self.cache:
            return self.cache[key]

        started = time.monotonic()
        label = label or key
        script_path = self.scripts_dir / f"{key}.abc"
        script_path.write_text(candidate.script_text(), encoding="utf-8")
        netlist = self.netlists_dir / f"{key}.v"
        yosys_log = self.logs_dir / f"{key}.yosys.log"
        openroad_log = self.logs_dir / f"{key}.openroad.log"

        result = EvalResult(label=label, ok=False, candidate=candidate, netlist=netlist, yosys_log=yosys_log)
        try:
            returncode = self._run_yosys(candidate, script_path, netlist, yosys_log)
            if returncode != 0 or not netlist.is_file():
                text = yosys_log.read_text(encoding="utf-8", errors="replace")
                tail = "\n".join(text.splitlines()[-12:])
                raise RuntimeError(f"yosys 综合失败（退出码 {returncode}）：\n{tail}")
            area_um2, cell_count = netlist_area(netlist, self.areas, self.cell_prefix)
            if cell_count == 0:
                raise RuntimeError(f"综合网表里没有 {self.cell_prefix} 标准单元")
            wns_ns = None
            if self.metric == "place":
                openroad_log.parent.mkdir(parents=True, exist_ok=True)
                area_um2, wns_ns = self._run_openroad(netlist, openroad_log)
            result.ok = True
            result.area_um2 = area_um2
            result.wns_ns = wns_ns
            result.score = candidate_score(
                area_um2,
                wns_ns,
                area_weight=self.area_weight,
                target_wns_ns=self.target_wns_ns,
                target_penalty=self.target_penalty,
            )
            result.openroad_log = openroad_log if self.metric == "place" else None
        except Exception as error:  # noqa: BLE001 - 搜索过程需要保留失败候选
            result.ok = False
            result.error = str(error)
        result.elapsed_s = time.monotonic() - started
        self.cache[key] = result
        self.evaluated += 1
        self._append_result(result, candidate)
        self._report_progress(result)
        return result

    def evaluate_baseline(self) -> EvalResult:
        """用当前默认的 ``abc`` 脚本评估一次基线（不写仓库的正式网表）。"""
        started = time.monotonic()
        netlist = self.netlists_dir / "baseline.v"
        yosys_log = self.logs_dir / "baseline.yosys.log"
        openroad_log = self.logs_dir / "baseline.openroad.log"
        yosys_script = self._candidate_synth_script("baseline", netlist)

        env = self._synth_env()
        if self.target == "macro":
            env.pop("DPM_ABC_SCRIPT", None)
            env["DPM_ABC_PASS"] = "abc"
        else:
            env.pop("DPM_TOP_ABC_SCRIPT", None)
            env["DPM_TOP_ABC_PASS"] = "abc"
        result = EvalResult(label="baseline", ok=False, netlist=netlist, yosys_log=yosys_log)
        try:
            returncode = self._run(
                ["yosys", "-s", str(yosys_script)],
                cwd=self.paths.root,
                env=env,
                log_path=yosys_log,
                timeout_s=self.timeout_s,
            )
            if returncode != 0 or not netlist.is_file():
                raise RuntimeError(f"基线 yosys 综合失败（退出码 {returncode}）")
            area_um2, cell_count = netlist_area(netlist, self.areas, self.cell_prefix)
            if cell_count == 0:
                raise RuntimeError(f"基线网表里没有 {self.cell_prefix} 标准单元")
            wns_ns = None
            if self.metric == "place":
                area_um2, wns_ns = self._run_openroad(netlist, openroad_log)
            result.ok = True
            result.area_um2 = area_um2
            result.wns_ns = wns_ns
            result.score = candidate_score(
                area_um2,
                wns_ns,
                area_weight=self.area_weight,
                target_wns_ns=self.target_wns_ns,
                target_penalty=self.target_penalty,
            )
            result.openroad_log = openroad_log if self.metric == "place" else None
        except Exception as error:  # noqa: BLE001
            result.ok = False
            result.error = str(error)
        result.elapsed_s = time.monotonic() - started
        self._append_result(result, None)
        self._report_progress(result)
        return result

    def _append_result(self, result: EvalResult, candidate: Candidate | None) -> None:
        record = {
            "label": result.label,
            "ok": result.ok,
            "area_um2": result.area_um2,
            "wns_ns": result.wns_ns,
            "score": result.score,
            "error": result.error,
            "elapsed_s": round(result.elapsed_s, 3),
            "script": candidate.script_text() if candidate is not None else "<baseline abc>",
        }
        with self.results_path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(record, ensure_ascii=False) + "\n")

    def _report_progress(self, result: EvalResult) -> None:
        if not self.verbose:
            return
        if result.ok:
            wns = "n/a" if result.wns_ns is None else f"{result.wns_ns:+.4f}ns"
            print(
                f"==> [{self.evaluated:3d}] {result.label:>12} 面积 {result.area_um2:8.1f}um²  "
                f"WNS {wns:>10}  score {result.score:+.5f}  {result.elapsed_s:5.2f}s",
                flush=True,
            )
        else:
            first = result.error.splitlines()[0] if result.error else "未知错误"
            print(f"==> [{self.evaluated:3d}] {result.label:>12} 失败：{first}", flush=True)


def _seed_candidates(rng: random.Random, initial_ops: int) -> list[Candidate]:
    seeds = [Candidate(ABC_SPEED_BODY)]
    for body in SIMPLE_SEED_BODIES:
        seeds.append(Candidate(body))
    for _ in range(3):
        body = tuple(rng.choice(MUTATION_OPS) for _ in range(initial_ops))
        seeds.append(Candidate(body))
    # 去重但保留顺序
    seen: set[str] = set()
    unique: list[Candidate] = []
    for candidate in seeds:
        key = candidate.key()
        if key not in seen:
            seen.add(key)
            unique.append(candidate)
    return unique


def run_annealing(
    search: AbcSearch,
    *,
    seeds: Sequence[Candidate],
    iterations: int,
    rng: random.Random,
    temperature: float = 0.03,
    revert_after: int = 15,
    max_body: int = 30,
) -> EvalResult:
    """模拟退火：邻域为加/删/交换操作，目标为 ``candidate_score``。"""
    if iterations < 0:
        raise ValueError("iterations 必须 >= 0")
    if temperature <= 0.0:
        raise ValueError("temperature 必须 > 0")

    evaluated: list[EvalResult] = []
    for seed in seeds:
        result = search.evaluate(seed, label="seed")
        if result.ok:
            evaluated.append(result)
    if not evaluated:
        raise SystemExit("所有种子脚本都失败了，检查 ABC 脚本/环境。")

    def score_of(result: EvalResult) -> float:
        score = result.score
        if score is None:
            raise SystemExit(f"内部错误：评估结果（{result.label}）缺少 score")
        return score

    current = max(evaluated, key=lambda item: item.score if item.score is not None else -math.inf)
    best = current
    current_candidate = current.candidate
    if current_candidate is None:
        raise SystemExit("内部错误：候选评估结果里缺少脚本")
    print(
        f"==> 起始最优：面积 {best.area_um2:.1f}um²，WNS "
        f"{'n/a' if best.wns_ns is None else f'{best.wns_ns:+.4f}ns'}，score {best.score:+.5f}",
        flush=True,
    )

    best_candidate = current_candidate
    worse_count = 0
    for iteration in range(1, iterations + 1):
        decay = (iterations - iteration + 1) / iterations
        current_temp = temperature * decay
        if revert_after > 0 and worse_count >= revert_after:
            current = best
            current_candidate = best_candidate
            worse_count = 0
            print("==> 连续变差达到上限，回退到当前最优", flush=True)

        neighbor = random_neighbor(current_candidate, rng, max_body=max_body)
        result = search.evaluate(neighbor, label=f"it{iteration}")
        if not result.ok:
            continue

        result_score = score_of(result)
        best_score = score_of(best)
        current_score = score_of(current)

        if result_score < best_score:
            worse_count += 1
        else:
            worse_count = 0

        delta = result_score - current_score
        accept = delta >= 0.0
        if not accept and current_temp > 0.0:
            accept = rng.random() < math.exp(delta / current_temp)
        if accept:
            current = result
            current_candidate = neighbor

        if result_score > best_score:
            best = result
            best_candidate = neighbor
            print(
                f"==> 新最优（迭代 {iteration}）：面积 {best.area_um2:.1f}um²，"
                f"WNS {'n/a' if best.wns_ns is None else f'{best.wns_ns:+.4f}ns'}，"
                f"score {best.score:+.5f}",
                flush=True,
            )

    script_path = search.run_dir / "best.abc"
    script_path.write_text(best_candidate.script_text(), encoding="utf-8")
    return best


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def design_fingerprint(paths: RepoPaths, target: str = "macro") -> str:
    """搜索输入（RTL + 综合/评估脚本）的指纹。

    搜索超参数相同但 RTL、映射脚本或评估脚本改变时，旧缓存可能已经不代表
    当前设计；把这些内容纳入缓存键，避免静默复用过期脚本。
    """

    if target == "macro":
        files: list[Path] = [
            Path(__file__).resolve(),
            paths.synth_script_dir / "synth_macro.ys",
            paths.synth_script_dir / "macro_map.tcl",
            paths.synth_script_dir / "abc_eval_macro.tcl",
            paths.openroad_script_dir / "macro" / "config.tcl",
            paths.synth_dir / "filelist_macro.f",
        ]
        filelist = paths.synth_dir / "filelist_macro.f"
    else:
        files = [
            Path(__file__).resolve(),
            paths.synth_script_dir / "synth.ys",
            paths.synth_script_dir / "synth_padframe.ys",
            paths.synth_script_dir / "map.tcl",
            paths.synth_script_dir / "check_libs.tcl",
            paths.synth_script_dir / "abc.constr",
            paths.synth_dir / "filelist.f",
        ]
        filelist = paths.synth_dir / "filelist.f"
    if filelist.is_file():
        for line in filelist.read_text(encoding="utf-8", errors="replace").splitlines():
            name = line.strip()
            if not name:
                continue
            candidate = (filelist.parent / name).resolve()
            if candidate.is_file():
                files.append(candidate)
    digest = hashlib.sha256()
    for path in sorted({path.resolve() for path in files}):
        digest.update(str(path).encode("utf-8"))
        digest.update(b"\0")
        if path.is_file():
            digest.update(path.read_bytes())
        else:
            digest.update(b"<missing>")
        digest.update(b"\0")
    return digest.hexdigest()


def search_hyperparameters(config: SearchConfig) -> dict[str, object]:
    """返回写入缓存、并用于判断是否需要重搜的超参数快照。"""

    candidate_scripts = []
    for text in config.candidate_scripts:
        path = Path(text).resolve()
        candidate_scripts.append({"path": str(path), "sha256": _sha256_file(path)})
    return {
        "search_version": SEARCH_ALGORITHM_VERSION,
        "target": config.target,
        "metric": config.metric,
        "iters": config.iters,
        "seed": config.seed,
        "initial_ops": config.initial_ops,
        "temperature": config.temperature,
        "revert_after": config.revert_after,
        "max_body": config.max_body,
        "area_weight": config.area_weight,
        "target_wns": config.target_wns,
        "target_penalty": config.target_penalty,
        "timeout": config.timeout,
        "no_baseline": config.no_baseline,
        "candidate_scripts": candidate_scripts,
    }


def _env_float(name: str, default: float) -> float:
    text = os.environ.get(name, "").strip()
    return float(text) if text else default


def search_context(paths: RepoPaths, config: SearchConfig) -> dict[str, object]:
    """影响候选评估、但不属于搜索算法本身的上下文。"""

    if config.target == "top":
        return {
            "padframe": os.environ.get("DPM_PADFRAME", "").strip() == "1",
            "design_fingerprint": design_fingerprint(paths, "top"),
        }
    return {
        "dsp_freq_mhz": _env_float("DPM_DSP_FREQ_MHZ", 675.0),
        "clock_uncertainty_ns": _env_float("DPM_CLOCK_UNCERTAINTY", 0.25),
        "macro_utilization": _env_float("DPM_MACRO_UTILIZATION", 60.0),
        "macro_density": _env_float("DPM_MACRO_DENSITY", 0.58),
        "macro_abc_target_scale": _env_float("DPM_MACRO_ABC_TARGET_SCALE", 1.7),
        "design_fingerprint": design_fingerprint(paths, "macro"),
    }


@dataclass
class CacheCheck:
    hit: bool
    reason: str
    metadata: dict[str, Any] | None = None
    changed: list[str] | None = None


def _cache_identity(paths: RepoPaths, config: SearchConfig) -> tuple[dict[str, object], dict[str, object]]:
    return search_hyperparameters(config), search_context(paths, config)


def check_search_cache(paths: RepoPaths, run_dir: Path, config: SearchConfig) -> CacheCheck:
    """判定缓存是否可直接使用，并给出未命中的具体原因。"""

    run_dir = run_dir.expanduser().resolve()
    script_path = run_dir / SCRIPT_FILENAME
    cache_path = run_dir / CACHE_FILENAME
    if not script_path.is_file():
        return CacheCheck(False, f"缺少缓存脚本 {script_path}")
    if not cache_path.is_file():
        return CacheCheck(False, f"缺少缓存元数据 {cache_path}")
    try:
        metadata = json.loads(cache_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        return CacheCheck(False, f"缓存元数据无法读取：{cache_path}（{error}）")
    if metadata.get("cache_version") != SEARCH_CACHE_VERSION:
        return CacheCheck(False, "缓存格式版本变化")
    expected_hyperparameters, expected_context = _cache_identity(paths, config)
    changed: list[str] = []
    if metadata.get("hyperparameters") != expected_hyperparameters:
        cached = metadata.get("hyperparameters") or {}
        keys = sorted(set(cached) | set(expected_hyperparameters))
        changed.extend(f"hyperparameters.{key}" for key in keys if cached.get(key) != expected_hyperparameters.get(key))
    if metadata.get("context") != expected_context:
        cached = metadata.get("context") or {}
        keys = sorted(set(cached) | set(expected_context))
        changed.extend(f"context.{key}" for key in keys if cached.get(key) != expected_context.get(key))
    if changed:
        return CacheCheck(False, "搜索超参数或评估上下文变化：" + ", ".join(changed), changed=changed)
    if metadata.get("script_sha256") != _sha256_file(script_path):
        return CacheCheck(False, "缓存脚本内容与元数据不一致")
    if not (metadata.get("best") or {}).get("ok", False):
        return CacheCheck(False, "缓存中的搜索未成功")
    return CacheCheck(True, "超参数与评估上下文一致", metadata=metadata)


def format_search_hyperparameters(metadata: dict[str, Any]) -> str:
    hp = metadata.get("hyperparameters") or {}
    keys = (
        "target",
        "metric",
        "iters",
        "seed",
        "initial_ops",
        "temperature",
        "revert_after",
        "max_body",
        "area_weight",
        "target_wns",
        "target_penalty",
        "timeout",
        "no_baseline",
    )
    parts = [f"{key}={hp.get(key)}" for key in keys if key in hp]
    scripts = hp.get("candidate_scripts") or []
    if scripts:
        parts.append("candidate_scripts=" + ",".join(item.get("path", "?") for item in scripts))
    return ", ".join(parts)


def report_search_cache_hit(run_dir: Path, metadata: dict[str, Any], *, force_hint: str = "--force-abc-search") -> None:
    best = metadata.get("best") or {}
    baseline = metadata.get("baseline") or {}

    def format_wns(value: Any) -> str:
        return "n/a" if value is None else f"{value}ns"

    print("==> ABC 脚本搜索：命中缓存，跳过搜索", flush=True)
    print(f"    脚本    ：{run_dir / SCRIPT_FILENAME}", flush=True)
    print(f"    超参数  ：{format_search_hyperparameters(metadata)}", flush=True)
    print(
        f"    结果    ：面积 {best.get('area_um2')}um²，WNS {format_wns(best.get('wns_ns'))}，score {best.get('score')}",
        flush=True,
    )
    if baseline and baseline.get("ok") and baseline.get("area_um2") is not None:
        print(
            f"    基线    ：面积 {baseline.get('area_um2')}um²，WNS {format_wns(baseline.get('wns_ns'))}，score {baseline.get('score')}",
            flush=True,
        )
    print(f"    生成时间：{metadata.get('created_at', '未知')}", flush=True)
    print(f"    缓存    ：{metadata.get('reason', '超参数与评估上下文一致')}；强制重搜请加 {force_hint}", flush=True)


def run_search(paths: RepoPaths, run_dir: Path, config: SearchConfig, *, verbose: bool = True) -> dict[str, Any]:
    """执行一次真实搜索，写出 best.abc / cache.json / summary.json。"""

    config.validate()
    run_dir = run_dir.expanduser().resolve()
    run_dir.mkdir(parents=True, exist_ok=True)
    if shutil.which("yosys") is None:
        raise SystemExit("缺少工具：yosys")
    if config.metric == "place" and shutil.which("openroad") is None:
        raise SystemExit("缺少工具：openroad")

    search = AbcSearch(
        paths,
        run_dir,
        target=config.target,
        metric=config.metric,
        area_weight=config.area_weight,
        target_wns_ns=config.target_wns,
        target_penalty=config.target_penalty,
        timeout_s=config.timeout,
        verbose=verbose,
    )
    print(
        f"==> ABC 脚本搜索：target={config.target}，metric={config.metric}，" f"iters={config.iters}，seed={config.seed}，输出 {run_dir}",
        flush=True,
    )

    baseline: EvalResult | None = None
    if not config.no_baseline:
        baseline = search.evaluate_baseline()
        if baseline.ok:
            print(
                f"==> 基线：面积 {baseline.area_um2:.1f}um²，WNS " f"{'n/a' if baseline.wns_ns is None else f'{baseline.wns_ns:+.4f}ns'}",
                flush=True,
            )

    rng = random.Random(config.seed)
    seeds = _seed_candidates(rng, config.initial_ops)
    for text in config.candidate_scripts:
        seeds.insert(0, _load_candidate_script(Path(text)))
    best = run_annealing(
        search,
        seeds=seeds,
        iterations=config.iters,
        rng=rng,
        temperature=config.temperature,
        revert_after=config.revert_after,
        max_body=config.max_body,
    )
    if not best.ok:
        raise SystemExit("ABC 脚本搜索没有得到可用结果")

    hyperparameters = search_hyperparameters(config)
    context = search_context(paths, config)
    created_at = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
    script_path = run_dir / SCRIPT_FILENAME
    summary = {
        "cache_version": SEARCH_CACHE_VERSION,
        "hyperparameters": hyperparameters,
        "context": context,
        "metric": config.metric,
        "iters": config.iters,
        "seed": config.seed,
        "evaluated": search.evaluated,
        "elapsed_s": round(time.monotonic() - search.started, 2),
        "baseline": {
            "ok": baseline.ok if baseline else False,
            "area_um2": baseline.area_um2 if baseline else None,
            "wns_ns": baseline.wns_ns if baseline else None,
            "score": baseline.score if baseline else None,
        },
        "best": {
            "ok": best.ok,
            "area_um2": best.area_um2,
            "wns_ns": best.wns_ns,
            "score": best.score,
            "script": script_path.read_text(encoding="utf-8"),
        },
    }
    (run_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    cache_metadata = {
        "cache_version": SEARCH_CACHE_VERSION,
        **summary,
        "created_at": created_at,
        "script": SCRIPT_FILENAME,
        "script_sha256": _sha256_file(script_path),
    }
    (run_dir / CACHE_FILENAME).write_text(json.dumps(cache_metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print("\n==> 搜索完成", flush=True)
    if baseline is not None and baseline.ok and best.area_um2 and baseline.area_um2:
        area_delta = 100.0 * (best.area_um2 - baseline.area_um2) / baseline.area_um2
        print(f"    面积：{baseline.area_um2:.1f} -> {best.area_um2:.1f}um²（{area_delta:+.2f}%）")
        if baseline.wns_ns is not None and best.wns_ns is not None:
            print(f"    WNS ：{baseline.wns_ns:+.4f} -> {best.wns_ns:+.4f}ns（{1000*(best.wns_ns-baseline.wns_ns):+.1f}ps）")
    print(f"    最优脚本：{script_path}")
    print(f"    结果明细：{run_dir / 'results.jsonl'}")
    print(f"    缓存元数据：{run_dir / CACHE_FILENAME}")
    return cache_metadata


def ensure_search_result(
    paths: RepoPaths,
    run_dir: Path,
    config: SearchConfig,
    *,
    force: bool = False,
    verbose: bool = True,
    force_hint: str = "--force-abc-search",
) -> dict[str, Any]:
    """缓存命中则跳过并报告；否则（或强制时）重新搜索并写缓存。"""

    run_dir = run_dir.expanduser().resolve()
    if force:
        reason = "强制重新搜索"
    else:
        check = check_search_cache(paths, run_dir, config)
        if check.hit and check.metadata is not None:
            report_search_cache_hit(run_dir, check.metadata, force_hint=force_hint)
            return check.metadata
        reason = check.reason
    print(f"==> ABC 脚本搜索：{reason}，开始搜索", flush=True)
    return run_search(paths, run_dir, config, verbose=verbose)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dpm-asic-abc-search",
        description="搜索 PhaseMeter 硬宏或顶层 HD 模块的 ABC（GIA）脚本",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--repo-root", type=Path, help="仓库根目录；省略时自动查找")
    parser.add_argument(
        "--target",
        choices=SEARCH_TARGETS,
        default="macro",
        help="搜索目标：macro（HS 硬宏，默认 build/asic/abc_search）或 top（HD 顶层，默认 build/asic/abc_search_top）",
    )
    parser.add_argument("--run-dir", type=Path, help="搜索产物目录；省略时按 target 选择默认缓存目录")
    parser.add_argument("--force", action="store_true", help="忽略缓存元数据，强制重新搜索")
    parser.add_argument(
        "--metric",
        choices=("place", "synth"),
        default=None,
        help="候选评估指标：布局后 WNS+面积，或只综合面积（macro 默认 place，top 固定 synth）",
    )
    parser.add_argument("--iters", type=int, default=40, help="退火迭代次数（0 表示只评估种子）")
    parser.add_argument("--seed", type=int, default=1, help="随机种子")
    parser.add_argument("--initial-ops", type=int, default=3, help="随机种子的操作数")
    parser.add_argument("--temperature", type=float, default=0.03, help="退火初始温度（score 单位，约等于 ns）")
    parser.add_argument("--revert-after", type=int, default=15, help="连续变差多少次后回退到当前最优（0 关闭）")
    parser.add_argument("--max-body", type=int, default=30, help="候选脚本的最大操作数")
    parser.add_argument("--area-weight", type=float, default=1e-4, help="每 um² 折算的时序价值（ns）")
    parser.add_argument("--target-wns", type=float, default=0.1, help="目标 ss setup WNS（ns）；低于它额外扣分")
    parser.add_argument("--target-penalty", type=float, default=2.0, help="低于目标 WNS 时每秒扣多少分")
    parser.add_argument("--timeout", type=float, default=180.0, help="单个 Yosys/OpenROAD 评估的超时秒数")
    parser.add_argument("--candidate-script", type=Path, action="append", default=[], help="额外的种子脚本（可重复）")
    parser.add_argument("--no-baseline", action="store_true", help="不评估当前默认 abc 基线")
    parser.add_argument("--verbose", action=argparse.BooleanOptionalAction, default=True, help="打印每个候选的指标")
    return parser


def _load_candidate_script(path: Path) -> Candidate:
    """加载一个完整 ABC 脚本，并剥掉末尾固定的 MAP_TAIL。"""
    lines = [line.strip() for line in path.read_text(encoding="utf-8").splitlines()]
    commands = [line for line in lines if line and not line.startswith("#")]
    if tuple(commands[-len(MAP_TAIL) :]) == MAP_TAIL:
        commands = commands[: -len(MAP_TAIL)]
    return Candidate(tuple(commands))


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    paths = RepoPaths(find_repo_root(args.repo_root))
    if args.run_dir is None:
        run_dir = paths.build_dir / ("abc_search" if args.target == "macro" else TOP_SEARCH_DIRNAME)
    else:
        run_dir = args.run_dir
    run_dir = run_dir.expanduser().resolve()
    metric = args.metric or ("place" if args.target == "macro" else "synth")
    config = SearchConfig(
        target=args.target,
        metric=metric,
        iters=args.iters,
        seed=args.seed,
        initial_ops=args.initial_ops,
        temperature=args.temperature,
        revert_after=args.revert_after,
        max_body=args.max_body,
        area_weight=args.area_weight,
        target_wns=args.target_wns,
        target_penalty=args.target_penalty,
        timeout=args.timeout,
        candidate_scripts=tuple(str(path.expanduser().resolve()) for path in args.candidate_script),
        no_baseline=args.no_baseline,
    )
    config.validate()
    metadata = ensure_search_result(paths, run_dir, config, force=args.force, verbose=args.verbose, force_hint="--force")
    return 0 if (metadata.get("best") or {}).get("ok", False) else 1


if __name__ == "__main__":
    sys.exit(main())
