"""The auto range's percentile is numpy's, bit for bit, without np.percentile (#636)."""

from __future__ import annotations

import numpy as np
import pytest

from benchhud.overlay import composite
from benchhud.overlay.composite import RangeTracker, auto_range, percentile


def _cases():
    rng = np.random.default_rng(636)
    yield "bench frame", np.rint((24 + rng.normal(0, 0.3, (192, 256)) + 273.15) * 64) / 64 - 273.15
    board = (24 + rng.normal(0, 0.3, (256, 192))).astype(np.float32)
    board[100:140, 80:120] += 50  # a hot part
    yield "hot spot", board
    yield "portrait view", board.T  # not contiguous
    yield "float64", rng.normal(30, 5, (64, 48))
    yield "raw Y16", rng.integers(17000, 26000, (192, 256), dtype=np.uint16)
    yield "few levels", rng.integers(0, 4, (50,)).astype(np.float32)
    yield "two values", np.array([1.0, 2.0], dtype=np.float32)
    yield "one value", np.array([7.5], dtype=np.float32)
    yield "all equal", np.full((8, 8), 21.25, dtype=np.float32)


_QS = (0.0, 1.0, 12.5, 37.89, 49.999, 50.0, 50.001, 72.75, 99.9, 100.0)


@pytest.mark.parametrize("name,values", list(_cases()), ids=[n for n, _ in _cases()])
def test_it_is_numpys_percentile_to_the_bit(name, values) -> None:
    rng = np.random.default_rng(len(name))
    for q in (*_QS, *rng.uniform(0, 100, 40)):
        want = float(np.percentile(values, q))
        assert percentile(values, q) == want, (name, q)


def test_a_random_spread_of_sizes_and_types_matches_too() -> None:
    # The interpolation happens in the array's own type: float32 here rounds
    # differently from float64, and integers interpolate in float64.
    rng = np.random.default_rng(351)
    for trial in range(600):
        size = int(rng.integers(1, 40))
        dtype = (np.float32, np.float64, np.uint16, np.int64)[trial % 4]
        values = (rng.integers(0, 6, size) + rng.random(size) * (trial % 2)).astype(dtype)
        q = float(rng.uniform(0, 100))
        assert percentile(values, q) == float(np.percentile(values, q)), (values, q)


def test_exactly_halfway_counts_back_from_the_upper_value() -> None:
    # q = 25 of three values lands at index 0.5. numpy takes upper - step / 2
    # there, which rounds differently from lower + step / 2 for these two.
    values = np.array([-138.12798, 82.17701, 82.17701], dtype=np.float32)
    low, high = values[0], values[1]
    assert low + (high - low) * 0.5 != high - (high - low) * 0.5
    assert percentile(values, 25.0) == float(np.percentile(values, 25.0))


def test_what_the_hud_never_passes_still_matches_numpy() -> None:
    values = np.linspace(20.0, 40.0, 101, dtype=np.float32)
    # numpy computes the index in q's own type for a numpy-typed q.
    for q in (np.float32(37.3), np.float16(12.5), np.float64(72.75), np.int64(50), True):
        assert percentile(values, q) == float(np.percentile(values, q)), q
    # bool q: numpy interpolates in float64, so a float32 frame rounds apart.
    board = (24 + np.random.default_rng(0).normal(0, 0.3, 50)).astype(np.float32)
    assert percentile(board, True) == float(np.percentile(board, True))
    # float16 q on more values than float16 can count: numpy's index overflows
    # to nan, and so does the answer.
    many = np.linspace(0.0, 1.0, 70000, dtype=np.float32)
    with np.errstate(over="ignore", invalid="ignore"):
        assert np.isnan(np.percentile(many, np.float16(50)))
        assert np.isnan(percentile(many, np.float16(50)))
    # A lone -0.0 comes back as -0.0, to the bit.
    assert np.signbit(percentile(np.array([-0.0], dtype=np.float32), 50.0))
    for q in (-1.0, 100.5):
        with pytest.raises(ValueError):
            np.percentile(values, q)
        with pytest.raises(ValueError):
            percentile(values, q)
    with_inf = values.copy()
    with_inf[-1] = np.inf
    with np.errstate(invalid="ignore"):  # numpy's own inf - inf
        for q in (50.0, 99.5, 100.0):
            want, got = float(np.percentile(with_inf, q)), percentile(with_inf, q)
            assert got == want or (np.isnan(got) and np.isnan(want)), q


def test_it_never_writes_to_the_frame_it_is_given() -> None:
    rng = np.random.default_rng(7)
    frame = (24 + rng.normal(0, 0.3, (192, 256))).astype(np.float32)
    for values in (frame, frame.T, frame[::2, ::3]):  # contiguous, transposed, strided
        before = values.copy()
        for q in (1.0, 50.0, 100.0):
            percentile(values, q)
        assert np.array_equal(values, before)


def test_nan_and_empty_get_numpys_own_answer() -> None:
    with_nan = np.array([1.0, 2.0, np.nan, 3.0, 4.0], dtype=np.float32)
    for q in (0.0, 10.0, 50.0, 87.5, 100.0):
        assert np.isnan(np.percentile(with_nan, q)) and np.isnan(percentile(with_nan, q))
    with pytest.raises((IndexError, ValueError)):
        np.percentile(np.array([]), 50)
    with pytest.raises((IndexError, ValueError)):
        percentile(np.array([]), 50)


def test_the_auto_range_no_longer_calls_np_percentile(monkeypatch) -> None:
    # What #636 took out of every frame: np.percentile sorts on four indices,
    # which numpy's SIMD select can't take. Going back to it would still give
    # the same numbers, so only this notices.
    temps = np.full((192, 256), 22.0, dtype=np.float32)
    temps[60:80, 120:150] = 41.0
    expected = auto_range(temps)

    def refuse(*_args, **_kwargs):
        raise AssertionError("np.percentile on the frame path")

    monkeypatch.setattr(composite.np, "percentile", refuse)
    assert auto_range(temps) == expected
    tracker = RangeTracker(low_percentile=1.0)
    assert tracker.update(temps) == auto_range(temps, 1.0)
