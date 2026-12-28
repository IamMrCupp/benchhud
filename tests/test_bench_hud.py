"""The headless pipeline benchmark still runs and still reports what it says (#390).

``scripts/bench_hud.py`` wraps private pieces of the main window to time them.
This runs it for a second so a rename there fails here, not on the bench.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "bench_hud.py"


@pytest.fixture(scope="module")
def bench_hud():
    spec = importlib.util.spec_from_file_location("bench_hud", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules["bench_hud"] = module
    spec.loader.exec_module(module)
    yield module
    sys.modules.pop("bench_hud", None)


def test_threads_switch_sets_the_count_and_puts_it_back(bench_hud, qapp) -> None:
    import cv2

    # Through the calls: OpenCV on GCD (macOS) ignores the count.
    before = cv2.getNumThreads()
    calls: list[int] = []
    real = cv2.setNumThreads
    bench_hud.cv2.setNumThreads = lambda n: (calls.append(n), real(n))[1]
    try:
        result = _run(bench_hud, "--threads", "1", "--no-feeds", "--no-thermal")
    finally:
        bench_hud.cv2.setNumThreads = real

    assert calls == [1, before]
    assert result["config"]["opencv_threads"] == result["host"]["opencv_threads"]
    assert cv2.getNumThreads() == before


def _run(bench_hud, *extra: str) -> dict:
    # A small clip and output keep it quick; the code paths are the same.
    argv = ["--duration", "1.2", "--warmup", "0.6", "--scope-size", "1920x1080"]
    argv += ["--clip-frames", "3", "--size", "320x180", "--fps", "30", *extra]
    return bench_hud.run(bench_hud.build_parser().parse_args(argv))


def test_a_short_run_reports_every_field(bench_hud, qapp) -> None:
    # Every feed read, so every stage runs.
    result = _run(bench_hud, "--overlays", "--overlay-mode", "blend", "--unread")

    assert result["schema"] == bench_hud.SCHEMA
    assert result["config"]["reduced_live"] is True
    assert result["clip"]["size"] == [1920, 1080]
    fps = result["fps"]
    assert fps["composite"] > 2
    assert fps["scope_feed"] > 2 and fps["thermal_feed"] > 2
    assert fps["scope_decoded"] > 2 and fps["thermal_in"] > 2
    assert result["cpu"]["total_pct"] > 0
    assert result["memory"]["peak_rss_mb"] > 10

    stages = {row["name"]: row for row in result["stages"]}
    # Every row the table promises, so a stage that stops being timed is noticed.
    assert set(stages) == {name for name, _thread, _depth in bench_hud._STAGE_ROWS}
    assert all(row["calls"] > 0 and row["ms_per_call"] >= 0 for row in stages.values())
    assert stages["scope decode"]["thread"] == "scope reader"

    if result["cpu"]["per_thread_source"] != "none":
        threads = {row["name"] for row in result["cpu"]["threads"]}
        assert {"scope reader", "thermal reader"} <= threads
        assert any(name.startswith("main") for name in threads)

    json.dumps(result)  # the whole thing is plain JSON
    text = bench_hud.format_result(result)
    assert "composite out" in text and "scope decode" in text


def test_the_switches_reach_the_pipeline(bench_hud, qapp) -> None:
    result = _run(bench_hud, "--no-reduced-live", "--no-feeds", "--no-thermal")

    assert result["config"]["reduced_live"] is False
    assert result["fps"]["scope_feed"] is None and result["fps"]["thermal_feed"] is None
    assert result["fps"]["thermal_in"] is None
    names = {row["name"] for row in result["stages"]}
    assert "scope decode" in names and "output (fit + send)" in names
    assert not names & {"scope feed", "thermal feed", "compose (blend)", "thermal tick"}


def test_by_default_it_runs_like_the_bench(bench_hud, qapp, monkeypatch) -> None:
    # Side by side, the scope and thermal feeds unread (the HUD skips them,
    # #558), and every sink behind the app's own writer thread (#566).
    from benchhud.output import steady

    writers: list[str] = []
    held: set[str] = set()

    class Counted(steady.SteadySink):
        def __init__(self, sink, **kwargs) -> None:
            self.bench_name = kwargs.get("name", "")
            writers.append(self.bench_name)
            super().__init__(sink, **kwargs)

        def hold(self) -> None:  # told nobody reads it, so its quiet isn't a stall
            held.add(self.bench_name)
            super().hold()

    monkeypatch.setattr(steady, "SteadySink", Counted)
    result = _run(bench_hud)

    assert sorted(writers) == ["bench-composite", "bench-scope", "bench-thermal"]
    assert held == {"bench-scope", "bench-thermal"}

    assert result["config"]["overlay_mode"] == "side-by-side"
    assert result["config"]["unread"] == ["scope", "thermal"]
    fps = result["fps"]
    assert fps["composite"] > 2
    # Under 1, not 0: a sink counts as read until its first write, which on a
    # slow runner can land just inside the measured window.
    assert fps["scope_feed"] < 1 and fps["thermal_feed"] < 1
    stages = {row["name"] for row in result["stages"]}
    assert "thermal feed colourise" not in stages
    assert "compose (blend)" in stages


def test_an_unread_composite_isnt_sent(bench_hud, qapp) -> None:
    result = _run(bench_hud, "--unread", "composite")

    assert result["fps"]["composite"] < 1
    assert result["fps"]["scope_feed"] > 2 and result["fps"]["thermal_feed"] > 2


def test_opencv_loads_with_the_apps_pool_settings(tmp_path) -> None:
    # The app turns OpenCV's busy-waiting pool off before cv2 loads (#558).
    # The script imported cv2 first and measured a spinning worker the app
    # doesn't have (#636). A fresh process, so nothing has loaded cv2 yet.
    import os
    import subprocess

    probe = (
        "import importlib.abc, os, sys\n"
        "seen = {}\n"
        "class Watch(importlib.abc.MetaPathFinder):\n"
        "    def find_spec(self, name, path=None, target=None):\n"
        "        if name == 'cv2' and not seen:\n"
        "            seen.update({k: os.environ.get(k) for k in\n"
        "                ('OPENCV_THREAD_POOL_ACTIVE_WAIT_WORKER',\n"
        "                 'OPENCV_THREAD_POOL_ACTIVE_WAIT_MAIN')})\n"
        "        return None\n"
        "sys.meta_path.insert(0, Watch())\n"
        "import importlib.util\n"
        f"spec = importlib.util.spec_from_file_location('bench_hud', {str(_SCRIPT)!r})\n"
        "spec.loader.exec_module(importlib.util.module_from_spec(spec))\n"
        "print(sorted(seen.values()))\n"
    )
    env = {k: v for k, v in os.environ.items() if not k.startswith("OPENCV_THREAD_POOL")}
    out = subprocess.run(
        [sys.executable, "-c", probe], env=env, capture_output=True, text=True, check=True
    )
    assert out.stdout.strip().splitlines()[-1] == "['0', '0']"


def test_the_generated_clip_is_the_same_every_run(bench_hud) -> None:
    first = bench_hud.generate_clip(320, 180, 2)
    again = bench_hud.generate_clip(320, 180, 2)
    assert [f.tobytes() for f in first] == [f.tobytes() for f in again]
    assert first[0][:2].tobytes() == b"\xff\xd8"
    assert first[0].tobytes() != first[1].tobytes()  # it moves


def test_compare_lines_two_results_up(bench_hud, tmp_path, capsys) -> None:
    def result(fps: float, decode_ms: float) -> dict:
        return {
            "host": {},
            "clip": {},
            "config": {"reduced_live": decode_ms < 10, "duration_s": 20},
            "fps": {"composite": fps, "scope_feed": None, "thermal_feed": None},
            "cpu": {"total_pct": 40.0, "threads": [{"name": "scope reader", "cpu_pct": 12.0}]},
            "memory": {"peak_rss_mb": 300.0, "rss_mb": None},
            "stages": [{"name": "scope decode", "ms_per_call": decode_ms}],
        }

    before, after = tmp_path / "a.json", tmp_path / "b.json"
    before.write_text(json.dumps(result(15.0, 24.0)))
    after.write_text(json.dumps(result(15.5, 8.0)))
    assert bench_hud.main(["--compare", str(before), str(after)]) == 0
    out = capsys.readouterr().out
    assert "reduced_live False -> True" in out
    assert "-16.00 ms" in out and "+0.50 fps" in out


def test_compare_notes_a_setting_the_older_run_didnt_record(bench_hud, tmp_path, capsys) -> None:
    # A result from before --overlay-mode existed has no such key: that's a
    # difference, not a match (#636).
    def result(config: dict) -> dict:
        return {
            "host": {},
            "clip": {},
            "config": {"reduced_live": True, "duration_s": 20, **config},
            "fps": {"composite": 15.6, "scope_feed": None, "thermal_feed": None},
            "cpu": {"total_pct": 40.0, "threads": []},
            "memory": {"peak_rss_mb": 300.0, "rss_mb": None},
            "stages": [],
        }

    before, after = tmp_path / "a.json", tmp_path / "b.json"
    before.write_text(json.dumps(result({})))
    after.write_text(json.dumps(result({"overlay_mode": "side-by-side"})))
    assert bench_hud.main(["--compare", str(before), str(after)]) == 0
    assert "overlay_mode None -> side-by-side" in capsys.readouterr().out


# --- the memory pass (#625) ---------------------------------------------------


def test_tracemalloc_reports_sites_growth_and_ticks(bench_hud, qapp) -> None:
    import tracemalloc

    result = _run(bench_hud, "--tracemalloc", "--top", "5", "--no-feeds")

    traced = result["memory"]["tracemalloc"]
    assert result["memory"]["churn"] is None
    assert traced["traced_start_bytes"] > 0 and traced["traced_end_bytes"] > 0
    assert traced["traced_peak_bytes"] >= traced["traced_end_bytes"]
    for table, key in (("live_by_size", "bytes"), ("live_by_count", "count")):
        rows = traced[table]
        assert 0 < len(rows) <= 5
        assert [row[key] for row in rows] == sorted((row[key] for row in rows), reverse=True)
    sites = [row["site"] for row in traced["live_by_size"] + traced["live_by_count"]]
    assert any(site.startswith("benchhud/") for site in sites)  # charged to our code
    assert all(row["bytes"] > 0 for row in traced["grew"])
    assert set(traced["ticks"]) == {"scope tick", "thermal tick"}
    assert all(tick["calls"] > 0 and tick["max_bytes"] >= 0 for tick in traced["ticks"].values())
    assert not tracemalloc.is_tracing()  # switched off again for the rest of the process
    assert result["config"]["profiler"] == "tracemalloc"
    # The benchmark's own sites (the tick log grows every tick) aren't growth.
    assert traced["benchmark_end_bytes"] > 0

    json.dumps(result)
    text = bench_hud.format_result(result)
    assert "tracemalloc:" in text and "held at once during a scope tick" in text
    assert "live at the end, by size" in text


def test_memray_reports_what_a_frame_allocates(bench_hud, qapp, tmp_path) -> None:
    pytest.importorskip("memray")
    capture = tmp_path / "window.bin"
    capture.write_bytes(b"an old capture")  # written over, as --json is

    result = _run(bench_hud, "--memray", str(capture), "--top", "5", "--no-feeds")

    churn = result["memory"]["churn"]
    assert result["memory"]["tracemalloc"] is None
    assert capture.stat().st_size > 1000
    assert churn["frames"] > 0 and churn["allocations"] > churn["frames"]
    hud = churn["allocated_bytes"] - churn["benchmark_bytes"]
    assert 0 < churn["benchmark_bytes"] < churn["allocated_bytes"]  # the stand-ins allocate
    assert churn["per_frame_bytes"] == hud // churn["frames"]
    assert churn["per_second_bytes"] == pytest.approx(hud / churn["seconds"], rel=0.01)
    assert result["config"]["profiler"] == "memray"
    assert any(row["site"].startswith("benchhud/") for row in churn["by_size"])
    text = bench_hud.format_result(result)
    assert "per composite frame:" in text and "allocated over the window, by size" in text


def test_growth_leaves_the_benchmarks_own_sites_out(bench_hud) -> None:
    sites = {
        "benchhud/overlay/composite.py:63 colorize": [3000, 2],
        "bench_hud.py:492 wrapper (benchmark)": [900, 40],
        "(no Python frame: an OpenCV or Qt thread)": [100, 1],
    }
    assert bench_hud._hud_bytes(sites) == 3100


def test_tracing_already_on_is_left_on(bench_hud, qapp) -> None:
    import tracemalloc

    tracemalloc.start()
    try:
        result = _run(bench_hud, "--tracemalloc", "--no-feeds", "--no-thermal")
        assert tracemalloc.is_tracing()
    finally:
        tracemalloc.stop()
    assert result["memory"]["tracemalloc"]["traced_end_bytes"] > 0


def test_the_memory_modes_are_one_at_a_time(bench_hud) -> None:
    with pytest.raises(SystemExit):
        bench_hud.build_parser().parse_args(["--tracemalloc", "--memray", "x.bin"])


def test_an_allocation_is_charged_to_the_benchhud_line_that_asked(bench_hud, tmp_path) -> None:
    package, script = tmp_path / "src" / "benchhud", tmp_path / "scripts" / "bench_hud.py"
    namer = bench_hud.SiteNamer(package, script)
    numpy_frame = ("/venv/numpy/_core/_methods.py", 113, "_clip")
    ours = (str(package / "overlay" / "composite.py"), 63, "colorize")
    harness = (str(script), 195, "read")

    assert namer.name([numpy_frame, ours, harness]) == "benchhud/overlay/composite.py:63 colorize"
    assert namer.name([numpy_frame, harness, ours]) == "bench_hud.py:195 read (benchmark)"
    assert namer.name([numpy_frame]) == "_methods.py:113 _clip"
    assert namer.name([]).startswith("(no Python frame")


def test_compare_lines_up_the_memory_numbers(bench_hud, tmp_path, capsys) -> None:
    def result(per_frame_mib: float, grew_mib: float) -> dict:
        return {
            "host": {},
            "clip": {},
            "config": {"duration_s": 20, "profiler": "memray" if grew_mib > 0.75 else None},
            "fps": {"composite": 15.6, "scope_feed": None, "thermal_feed": None},
            "cpu": {"total_pct": 40.0, "threads": []},
            "memory": {
                "peak_rss_mb": 300.0,
                "rss_mb": None,
                "churn": {
                    "per_frame_bytes": per_frame_mib * 2**20,
                    "per_frame_allocations": 1800,
                    "per_second_bytes": per_frame_mib * 15.6 * 2**20,
                },
                "tracemalloc": {
                    "traced_start_bytes": 40 * 2**20,
                    "traced_end_bytes": (40 + grew_mib) * 2**20,
                    "ticks": {"scope tick": {"mean_bytes": 7.5 * 2**20}},
                },
            },
            "stages": [],
        }

    before, after = tmp_path / "a.json", tmp_path / "b.json"
    before.write_text(json.dumps(result(42.0, 1.0)))
    after.write_text(json.dumps(result(28.0, 0.5)))
    assert bench_hud.main(["--compare", str(before), str(after)]) == 0
    out = capsys.readouterr().out
    assert "allocated per frame" in out and "-14.00 MiB" in out
    assert "allocated per second" in out
    assert "profiler memray -> None" in out  # a profiled run against a plain one says so
    assert "traced growth over the window" in out and "-0.50 MiB" in out
    assert "held at once, scope tick" in out
