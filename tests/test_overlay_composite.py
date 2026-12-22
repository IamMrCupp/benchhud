"""Tests for the compositor (hardware-free)."""

from __future__ import annotations

import numpy as np

from benchhud.overlay.composite import (
    OverlayMode,
    OverlaySettings,
    blend,
    colorize,
    compose,
    draw_marker,
    tint_above,
)
from benchhud.overlay.transform import RegistrationTransform


def _scope(width: int = 40, height: int = 30) -> np.ndarray:
    return np.full((height, width, 3), 50, dtype=np.uint8)


def test_colorize_shape_and_uniformity() -> None:
    temps = np.full((10, 12), 60.0, dtype=np.float32)  # constant -> uniform color
    heat = colorize(temps, 20.0, 100.0)
    assert heat.shape == (10, 12, 3)
    assert heat.dtype == np.uint8
    assert np.all(heat == heat[0, 0])


def test_colorize_degenerate_range() -> None:
    temps = np.full((4, 4), 30.0, dtype=np.float32)
    heat = colorize(temps, 50.0, 50.0)  # tmax <= tmin
    assert heat.shape == (4, 4, 3)
    assert np.all(heat == 0)


def test_blend_extremes() -> None:
    base = _scope()
    overlay = np.full_like(base, 200)
    assert np.allclose(blend(base, overlay, 0.0), base)
    assert np.allclose(blend(base, overlay, 1.0), overlay)


def test_tint_above_only_touches_hot_pixels() -> None:
    scope = _scope(4, 4)
    temps = np.zeros((4, 4), dtype=np.float32)
    temps[0, 0] = 80.0  # single hot pixel
    out = tint_above(scope, temps, threshold=60.0, color=(0, 0, 255), alpha=1.0)
    assert tuple(out[0, 0]) == (0, 0, 255)  # tinted to red
    assert tuple(out[3, 3]) == (50, 50, 50)  # untouched


def test_draw_marker_modifies_image() -> None:
    scope = _scope()
    out = draw_marker(scope, 20, 15, label="42.0C")
    assert out.shape == scope.shape
    assert not np.array_equal(out, scope)  # something was drawn


def test_compose_blend_alpha_zero_returns_scope() -> None:
    scope = _scope()
    temps = np.full((15, 20), 70.0, dtype=np.float32)
    settings = OverlaySettings(mode=OverlayMode.BLEND, alpha=0.0)
    out = compose(scope, temps, RegistrationTransform(), settings)
    assert np.allclose(out, scope)


def test_compose_each_overlay_mode_returns_scope_sized_bgr() -> None:
    scope = _scope(40, 30)
    temps = np.zeros((15, 20), dtype=np.float32)
    temps[5, 5] = 90.0
    transform = RegistrationTransform(scale=2.0)
    for mode in OverlayMode:
        if mode is OverlayMode.SIDE_BY_SIDE:
            continue  # next to the scope, not over it: wider by design (#602)
        out = compose(scope, temps, transform, OverlaySettings(mode=mode))
        assert out.shape == (30, 40, 3)
        assert out.dtype == np.uint8


# --- side by side (#602) ------------------------------------------------------------


def test_side_by_side_puts_the_thermal_right_of_the_scope_at_its_height() -> None:
    scope = _scope(80, 60)
    temps = np.full((48, 64), 60.0, dtype=np.float32)  # 4:3, the camera's own shape
    settings = OverlaySettings(mode=OverlayMode.SIDE_BY_SIDE, scale_bar=False)

    out = compose(scope, temps, RegistrationTransform(), settings)

    assert out.shape == (60, 80 + 80, 3)  # 64x48 at 60 high is 80 wide
    assert np.array_equal(out[:, :80], scope)  # the scope untouched, no overlay
    heat = colorize(temps, settings.tmin, settings.tmax, settings.colormap)
    assert np.all(out[:, 80:] == heat[0, 0])


def test_side_by_side_keeps_a_portrait_thermal_portrait() -> None:
    temps = np.full((256, 192), 30.0, dtype=np.float32)
    out = compose(
        _scope(160, 90),
        temps,
        RegistrationTransform(),
        OverlaySettings(mode=OverlayMode.SIDE_BY_SIDE, scale_bar=False),
    )
    assert out.shape == (90, 160 + 68, 3)  # 192/256 of 90 high, rounded


def test_side_by_side_draws_the_scale_bar_on_the_thermal_side() -> None:
    scope = _scope(640, 360)
    temps = np.full((192, 256), 25.0, dtype=np.float32)
    with_bar = compose(
        scope, temps, RegistrationTransform(), OverlaySettings(mode=OverlayMode.SIDE_BY_SIDE)
    )
    without = compose(
        scope,
        temps,
        RegistrationTransform(),
        OverlaySettings(mode=OverlayMode.SIDE_BY_SIDE, scale_bar=False),
    )
    assert np.array_equal(with_bar[:, :640], scope)
    assert not np.array_equal(with_bar[:, 640:], without[:, 640:])
