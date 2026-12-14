"""performance.opencv_threads reaches OpenCV (#415).

The count is checked through the call, not through ``cv2.getNumThreads()``:
OpenCV built on GCD (the macOS wheel) ignores the setting and always reports
one thread per core.
"""

from __future__ import annotations

import pytest

from benchhud import config as cfg
from benchhud import cvthreads


@pytest.fixture
def calls(monkeypatch) -> list[int]:
    seen: list[int] = []
    monkeypatch.setattr(cvthreads.cv2, "setNumThreads", seen.append)
    return seen


def test_a_count_is_passed_to_opencv(calls) -> None:
    in_force = cvthreads.apply(2)

    assert calls == [2]
    assert in_force == cvthreads.cv2.getNumThreads()


@pytest.mark.parametrize("count", [0, -1, True, "2", None])
def test_zero_or_junk_leaves_opencv_alone(calls, count) -> None:
    cvthreads.apply(count)

    assert calls == []


def test_the_default_is_two_and_the_file_overrides_it() -> None:
    assert cfg.Config().performance.opencv_threads == 2

    loaded = cfg.Config.from_dict({"performance": {"opencv_threads": 4, "bogus": 1}})

    assert loaded.performance.opencv_threads == 4


def _pool_env_after_import(env: dict[str, str]) -> dict[str, str]:
    """What the pool settings are once ``benchhud`` and then ``cv2`` are imported."""
    import json
    import os
    import subprocess
    import sys

    from benchhud import OPENCV_POOL_ENV

    clean = {k: v for k, v in os.environ.items() if k not in OPENCV_POOL_ENV}
    script = (
        "import json, os, benchhud, cv2; "
        f"print(json.dumps({{n: os.environ.get(n) for n in {list(OPENCV_POOL_ENV)!r}}}))"
    )
    out = subprocess.run(
        [sys.executable, "-c", script],
        env={**clean, **env},
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(out.stdout.strip().splitlines()[-1])


def test_opencv_waits_instead_of_spinning_between_jobs() -> None:
    """A spinning pool worker cost the bench a third of a core while idle (#558)."""
    assert set(_pool_env_after_import({}).values()) == {"0"}


def test_a_pool_setting_already_in_the_environment_wins() -> None:
    got = _pool_env_after_import({"OPENCV_THREAD_POOL_ACTIVE_WAIT_WORKER": "2000"})
    assert got["OPENCV_THREAD_POOL_ACTIVE_WAIT_WORKER"] == "2000"
    assert got["OPENCV_THREAD_POOL_ACTIVE_WAIT_MAIN"] == "0"
