"""The instrument pages' drawing script, run for real in Node (#611).

``instrument.js`` dresses the meter, graph and instrument pages from the theme
benchhud sends and draws the trend. Run against small stand-ins for the DOM and
a canvas (``instrument_harness.js``), like ``panel.js`` in ``test_panel_js``.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from importlib.resources import files
from pathlib import Path

import pytest

from benchhud.browser_sources.payloads import graph_payload
from benchhud.instruments.power_history import PowerSample
from benchhud.overlay.instrument_theme import (
    COLOUR_LINE_STYLES,
    MONO_LINE_STYLES,
    THEMES,
    page_theme,
)

HARNESS = Path(__file__).with_name("instrument_harness.js")


@pytest.fixture(scope="module")
def node() -> str:
    found = shutil.which("node")
    if found is None:
        if os.environ.get("CI"):
            pytest.fail("node is missing: the pages' script can't be tested")
        pytest.skip("node is not installed")
    return found


@pytest.fixture
def run(node, tmp_path):
    script = files("benchhud.resources").joinpath("web", "instrument.js")

    def go(**scenario) -> dict:
        scenario_file = tmp_path / "scenario.json"
        scenario_file.write_text(json.dumps(scenario))
        done = subprocess.run(
            [node, str(HARNESS), str(script), str(scenario_file)],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        assert done.returncode == 0, done.stderr
        return json.loads(done.stdout)

    return go


def test_the_theme_sets_its_custom_properties_and_body_classes(run) -> None:
    theme = page_theme("amber-vfd", "compact")
    did = run(theme=theme)
    assert did["properties"] == theme["variables"]
    assert did["classes"] == ["layout-compact", "mono"]


def test_only_custom_properties_are_ever_set(run) -> None:
    theme = page_theme("graphite", "strip")
    theme["variables"]["color"] = "red"
    did = run(theme=theme)
    assert "color" not in did["properties"]
    assert did["classes"] == ["layout-strip"]


def test_the_unlit_segments_are_eights_under_every_digit(run) -> None:
    did = run(ghosts=["3.297", "-0.12", "OL.", "1"])
    assert did["ghosts"] == ["8.888", "88.88", "OL.", "8"]


def test_a_placeholder_shows_no_unlit_segments(run) -> None:
    assert run(digits="")["digits"] == {"lit": "—", "ghost": ""}
    assert run(digits="5.02")["digits"] == {"lit": "5.02", "ghost": "8.88"}


def _graph(look: str) -> dict:
    samples = [PowerSample(t=float(i), voltage=5.0, current=0.1 * (i % 3)) for i in range(6)]
    return graph_payload(samples, 60.0, look=look)


def test_the_legend_carries_values_or_only_names(run) -> None:
    data = _graph("graphite")
    with_values = run(legend={"data": data, "labelsOnly": False})["legend"]
    assert [entry["text"] for entry in with_values] == ["V 5.00 V", "A 0.200 A", "W 1.00 W"]
    names = run(legend={"data": data, "labelsOnly": True})["legend"]
    assert [entry["text"] for entry in names] == ["V", "A", "W"]


def test_a_one_colour_legend_shows_the_dashed_line(run) -> None:
    legend = run(legend={"data": _graph("phosphor"), "labelsOnly": True})["legend"]
    assert [entry["dashed"] for entry in legend] == [False, False, True]
    assert {entry["colour"] for entry in legend} == {THEMES["phosphor"].digits}


def test_one_colour_lines_are_drawn_in_their_own_styles(run) -> None:
    strokes = run(graph=_graph("teal-vfd"))["strokes"]
    lines = strokes[-3:]  # after the grid
    assert {line["stroke"] for line in lines} == {THEMES["teal-vfd"].digits}
    for line, (width, dash, alpha) in zip(lines, MONO_LINE_STYLES, strict=True):
        assert line["width"] == pytest.approx(1.8 * width)
        assert line["alpha"] == pytest.approx(alpha)
        assert line["dash"] == pytest.approx([d * 1.8 * width for d in dash])
        assert line["blur"] == pytest.approx(6 * THEMES["teal-vfd"].glow)


def test_series_coloured_lines_dash_only_power_and_glow_with_the_theme(run) -> None:
    data = _graph("graphite")
    lines = run(graph=data)["strokes"][-3:]
    assert [line["stroke"] for line in lines] == [s["colour"] for s in data["series"]]
    assert all(line["alpha"] == 1 for line in lines)
    assert lines[0]["dash"] == lines[1]["dash"] == []
    assert lines[2]["dash"] == pytest.approx([d * 1.8 for d in COLOUR_LINE_STYLES[2][1]])
    # flat ends on the dashed line, or round caps close its gaps (#612)
    assert [line["cap"] for line in lines] == ["round", "round", "butt"]
    assert all(line["blur"] == pytest.approx(6 * THEMES["graphite"].glow) for line in lines)


def test_a_colour_themes_legend_marks_only_power_as_dashed(run) -> None:
    legend = run(legend={"data": _graph("graphite"), "labelsOnly": False})["legend"]
    assert [entry["dashed"] for entry in legend] == [False, False, True]


def test_classic_draws_without_glow(run) -> None:
    lines = run(graph=_graph("classic"))["strokes"][-3:]
    assert all(line["blur"] == 0 for line in lines)


def test_a_case_wider_than_its_source_is_scaled_down_to_fit(run) -> None:
    """The old 400 x 200 meter source and the strip meter (510 wide), #611."""
    fit = run(fit={"source": [400, 200], "natural": [510, 127]})["fit"]
    assert fit["scale"] == pytest.approx((400 - 16) / 510)
    assert fit["transform"] == f"scale({(400 - 16) / 510:.3f})"


def test_a_smaller_case_is_scaled_up_to_fill_its_source(run) -> None:
    """#615: a 400-wide source beside a 384-wide card gets a 384-wide case."""
    fit = run(fit={"source": [400, 360], "natural": [352, 296]})["fit"]
    assert fit["scale"] == pytest.approx(384 / 352)
    assert fit["transform"] == f"scale({384 / 352:.3f})"


def test_a_case_that_already_fills_its_source_is_left_alone(run) -> None:
    """Measured unscaled each time, so an old scale never lingers."""
    fit = run(fit={"source": [526, 143], "natural": [510, 127]})["fit"]
    assert fit == {"scale": 1, "transform": ""}


def test_a_scale_within_a_thousandth_of_one_is_left_alone(run) -> None:
    fit = run(fit={"source": [526.3, 143.3], "natural": [510, 127]})["fit"]
    assert fit["transform"] == ""


def test_a_source_too_small_for_any_case_leaves_it_at_its_own_size(run) -> None:
    """16 px or less leaves no room inside the margin: no scale of 0 or below."""
    fit = run(fit={"source": [16, 16], "natural": [510, 127]})["fit"]
    assert fit["transform"] == ""


def test_the_height_limits_the_scale_too(run) -> None:
    fit = run(fit={"source": [600, 116], "natural": [300, 200]})["fit"]
    assert fit["scale"] == pytest.approx(0.5)


def test_the_dmm_label_drops_its_mode_when_there_is_none(run) -> None:
    """Same rule as dmm_label in the burnt-in overlay: never "DMM DMM"."""
    assert run(dmmLabels=["VOLT:DC", "DMM", ""])["dmmLabels"] == ["DMM VOLT:DC", "DMM", "DMM"]


def test_a_scaled_up_case_draws_its_graph_at_the_scaled_resolution(run) -> None:
    """Otherwise the case's scale would stretch a small bitmap and the lines blur."""
    up = run(
        fitThenGraph={"source": [736, 216], "natural": [360, 100], "graph": _graph("graphite")}
    )
    assert up["canvas"] == {"width": 600, "height": 200}  # 300 x 100 CSS px at 2x
    down = run(
        fitThenGraph={"source": [200, 100], "natural": [360, 100], "graph": _graph("graphite")}
    )
    assert down["canvas"] == {"width": 300, "height": 100}  # never below 1:1


def test_the_case_is_fitted_again_once_the_font_loads_and_on_resize(run) -> None:
    """#615: a fit before the 7-segment face is in measures the case too narrow;
    filled to the source it would overflow until the next message."""
    did = run(
        refit={
            "source": [400, 360],
            "before": [352, 296],
            "after": [383, 296],
            "resized": [800, 720],
        }
    )["refit"]
    assert "DSEG7" in did["asked"]
    assert did["first"] == f"scale({384 / 352:.3f})"
    assert did["afterFont"] == f"scale({384 / 383:.3f})"
    assert did["afterResize"] == f"scale({784 / 383:.3f})"


def test_the_graph_gives_up_height_so_the_case_fills_a_short_source(run) -> None:
    """#652: natural shape 384 x 294 with a 96 px graph, in three sources."""
    tall, short, tiny = run(
        fitWithPlot={
            "width": 384,
            "rest": 198,
            "plot": 96,
            "sources": [[400, 360], [443, 296], [443, 116]],
        }
    )["fitWithPlot"]
    assert tall == {"scale": 1, "plot": 96}  # room to spare: untouched
    assert short["scale"] == pytest.approx(427 / 384)  # the full width...
    assert (198 + short["plot"]) * short["scale"] == pytest.approx(280, abs=0.1)  # ...and height
    assert tiny["plot"] == 32  # squeezed no further, so the case scales down
    assert tiny["scale"] == pytest.approx(100 / (198 + 32))


def test_the_graph_gets_its_height_back_in_a_taller_source(run) -> None:
    did = run(
        fitWithPlot={
            "width": 384,
            "rest": 198,
            "plot": 96,
            "sources": [[443, 296], [400, 360]],
        }
    )["fitWithPlot"]
    assert did[0]["plot"] < 96
    assert did[1]["plot"] == 96


def test_a_reading_wider_than_its_room_is_drawn_smaller(run) -> None:
    """The case holds still (#652): the digits shrink, unlit segments with them."""
    did = run(readings={"room": 200, "widths": [250, 200, 60]})["readings"]
    assert did == [["scale(0.800)"] * 2, ["", ""], ["", ""]]


def test_no_glyph_or_reading_can_size_the_dmm_line() -> None:
    """The 7-segment face has no plus sign, and the fallback's line is taller (#652)."""
    css = files("benchhud.resources").joinpath("web", "panel.css").read_text("utf-8")
    assert "line-height: 1.1;" in css.split("\n.digits {", 1)[1].split("}", 1)[0]
    laid_over = css.split(".dmm .digits .ghost,\n.dmm .digits .lit {", 1)[1].split("}", 1)[0]
    assert "position: absolute;" in laid_over


def test_a_one_colour_theme_fills_the_same_source(run) -> None:
    """Its legend line takes 18 px more, and there's still graph enough to give up."""
    [did] = run(fitWithPlot={"width": 384, "rest": 216, "plot": 96, "sources": [[443, 296]]})[
        "fitWithPlot"
    ]
    assert did["scale"] == pytest.approx(427 / 384)


def test_a_resize_refits_the_graph_and_draws_it_again(run) -> None:
    """With no new message to redraw it, the old bitmap would be stretched."""
    fit = {"width": 384, "rest": 198, "plot": 96, "graph": _graph("graphite")}
    shorter = run(fitWithPlot={**fit, "sources": [[400, 360]], "resized": [443, 296]})["resized"]
    assert shorter["plot"] < 96
    assert shorter["bitmap"] == shorter["expected"]
    taller = run(fitWithPlot={**fit, "sources": [[443, 296]], "resized": [400, 360]})["resized"]
    assert taller["plot"] == taller["bitmap"] == 96


def test_the_meter_fits_its_reading_as_it_draws_it(run) -> None:
    readout = dict.fromkeys(("voltage", "current", "power", "max_current"), "0.00")
    readout |= {"dmm_mode": "VOLT:DC", "dmm_value": "-0.00123V", "dmm_unit": ""}
    did = run(meter={"room": 200, "lit": 250, "readout": readout})
    assert did["meter"] == "scale(0.800)"


def test_the_instrument_page_fits_its_graph_before_drawing_it() -> None:
    page = files("benchhud.resources").joinpath("web", "instrument.html").read_text("utf-8")
    assert 0 < page.index("fitToSource(CASE, canvas);") < page.index("drawGraph(canvas,")
