"""The thermal colouring works in its own buffers, with the same pixels (#625).

``colorize`` and ``heat_blend`` used to build each step as a new full-frame
float array: eight of them per composite frame. They now reuse one. These pin
the pixels to the expression form they replaced, and check that nothing a
caller passed in is written to. What a frame allocates is measured by
``scripts/bench_hud.py --memray``, not here: the peak is the same either way,
because the old form freed each step as it went.
"""

from __future__ import annotations

import cv2
import numpy as np
import pytest

from benchhud.output.feeds import thermal_frame
from benchhud.overlay.composite import (
    OverlayMode,
    OverlaySettings,
    colorize,
    compose,
    draw_scale_bar,
    heat_blend,
)
from benchhud.overlay.transform import RegistrationTransform


def _old_colorize(temps, tmin, tmax, colormap):
    norm = np.clip((temps - tmin) / (tmax - tmin), 0.0, 1.0)
    return cv2.applyColorMap((norm * 255).astype(np.uint8), colormap)


def _old_heat_blend(scope, temps, tmin, tmax, colormap, alpha):
    weight = np.clip((temps - tmin) * (alpha / (tmax - tmin)), 0.0, alpha)
    weight = weight.astype(np.float32, copy=False)
    heat = _old_colorize(temps, tmin, tmax, colormap)
    return cv2.blendLinear(np.ascontiguousarray(scope), heat, 1.0 - weight, weight)


def _temps(dtype, shape=(54, 96), seed=625) -> np.ndarray:
    # Below, inside and above the range, so the clip does something both ways.
    return np.random.default_rng(seed).uniform(0.0, 140.0, shape).astype(dtype)


@pytest.mark.parametrize("dtype", [np.float32, np.float64, np.uint16])
@pytest.mark.parametrize(("tmin", "tmax"), [(20.0, 100.0), (31.7, 41.7), (-5.0, 260.0)])
def test_colorize_matches_the_expression_form(dtype, tmin, tmax) -> None:
    temps = _temps(dtype)
    before = temps.copy()
    for colormap in (cv2.COLORMAP_INFERNO, cv2.COLORMAP_JET):
        assert np.array_equal(
            colorize(temps, tmin, tmax, colormap), _old_colorize(temps, tmin, tmax, colormap)
        )
    assert np.array_equal(temps, before)  # the caller's array is left alone


@pytest.mark.parametrize("dtype", [np.float32, np.float64])
@pytest.mark.parametrize(("tmin", "tmax", "alpha"), [(20.0, 100.0, 0.5), (31.7, 41.7, 0.85)])
def test_heat_blend_matches_the_expression_form(dtype, tmin, tmax, alpha) -> None:
    temps = _temps(dtype)
    scope = np.random.default_rng(1).integers(0, 256, (*temps.shape, 3), dtype=np.uint8)
    temps_before, scope_before = temps.copy(), scope.copy()
    out = heat_blend(scope, temps, tmin, tmax, cv2.COLORMAP_INFERNO, alpha)
    assert np.array_equal(
        out, _old_heat_blend(scope, temps, tmin, tmax, cv2.COLORMAP_INFERNO, alpha)
    )
    assert np.array_equal(temps, temps_before) and np.array_equal(scope, scope_before)


def test_the_scale_bar_copies_unless_told_not_to() -> None:
    frame = np.zeros((360, 640, 3), dtype=np.uint8)
    drawn = draw_scale_bar(frame, 20.0, 80.0, cv2.COLORMAP_INFERNO)
    assert drawn is not frame and not frame.any()
    in_place = draw_scale_bar(frame, 20.0, 80.0, cv2.COLORMAP_INFERNO, copy=False)
    assert in_place is frame
    assert np.array_equal(frame, drawn)


@pytest.mark.parametrize("mode", [OverlayMode.BLEND, OverlayMode.OUTLINE])
def test_compose_draws_the_same_bar_without_the_copy(mode) -> None:
    scope = np.random.default_rng(2).integers(0, 256, (360, 640, 3), dtype=np.uint8)
    temps = _temps(np.float32, (192, 256))
    scope_before, temps_before = scope.copy(), temps.copy()
    settings = OverlaySettings(mode=mode, tmin=25.0, tmax=90.0)
    with_bar = compose(scope, temps, RegistrationTransform(), settings)
    plain = compose(
        scope,
        temps,
        RegistrationTransform(),
        OverlaySettings(mode=mode, tmin=25.0, tmax=90.0, scale_bar=False),
    )
    assert np.array_equal(with_bar, draw_scale_bar(plain, 25.0, 90.0, settings.colormap))
    assert np.array_equal(scope, scope_before) and np.array_equal(temps, temps_before)


@pytest.mark.parametrize("size", [(144, 192), (192, 256)])  # scaled, and the camera's own size
def test_the_thermal_feed_draws_the_same_bar_without_the_copy(size) -> None:
    temps = _temps(np.float32, (192, 256))
    before = temps.copy()
    out = thermal_frame(temps, 25.0, 90.0, cv2.COLORMAP_INFERNO, size[::-1], scale_bar=True)
    plain = thermal_frame(temps, 25.0, 90.0, cv2.COLORMAP_INFERNO, size[::-1], scale_bar=False)
    assert np.array_equal(temps, before)
    assert out.shape[:2] == size
    assert np.array_equal(out, draw_scale_bar(plain, 25.0, 90.0, cv2.COLORMAP_INFERNO))


@pytest.mark.parametrize("mode", [OverlayMode.BLEND, OverlayMode.OUTLINE])
def test_an_empty_range_still_leaves_the_scope_alone(mode) -> None:
    # tmax <= tmin: the modes hand back the scope unchanged, which must be a
    # copy, or the bar compose draws in place lands on the caller's frame.
    scope = np.random.default_rng(3).integers(0, 256, (360, 640, 3), dtype=np.uint8)
    before = scope.copy()
    temps = _temps(np.float32, (192, 256))
    out = compose(
        scope, temps, RegistrationTransform(), OverlaySettings(mode=mode, tmin=50.0, tmax=50.0)
    )
    assert np.array_equal(scope, before)
    assert out is not scope and not np.array_equal(out, scope)  # the bar is on the copy
