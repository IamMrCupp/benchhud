"""What each browser-source page receives: plain JSON-ready dicts.

Built from the same objects the Qt surfaces draw from, so a page can't disagree
with the dock: the meter takes the dock's own formatted strings
(:class:`MeterReadout`), and the graph takes the on-stream graph's pure model
(:func:`build_graph_model`), so the per-series vertical ranges match too.

**The job card is a whitelist.** It names the fields that may go on air rather
than dropping the ones that mayn't, so a column added to :class:`Job` later
stays off stream until someone decides otherwise. ``customer`` never goes, per
the on-air rule (PII-out is the only composite exclusion); ``serial`` and
``symptoms`` stay off too, since a device serial identifies an owner and
symptoms are free text typed from a customer's description.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import asdict
from typing import Any

from benchhud.instruments.power_history import PowerSample
from benchhud.jobs.store import Job
from benchhud.overlay.graph import SERIES, build_graph_model
from benchhud.overlay.instrument_theme import (
    DEFAULT_LAYOUT,
    DEFAULT_THEME,
    MONO_LINE_STYLES,
    page_theme,
    resolve,
    theme,
)
from benchhud.overlay.telemetry import CELL_TINT, MeterReadout
from benchhud.palette import SeriesPalette, palette, shade, tint

#: The only job fields a browser source ever sees.
JOB_FIELDS = ("id", "device", "board_id", "status", "external_ref")


def _colours(colours: SeriesPalette) -> dict[str, dict[str, str]]:
    """Line, cell fill and cell border per quantity — the dock's exact mix."""
    return {
        name: {"line": c, "fill": tint(c, CELL_TINT), "border": shade(c, 0.15)}
        for name, c in (
            ("voltage", colours.voltage),
            ("current", colours.current),
            ("power", colours.power),
            ("max_current", colours.max_current),
        )
    }


def meter_payload(
    readout: MeterReadout,
    colours: SeriesPalette | None = None,
    *,
    look: str = DEFAULT_THEME,
    layout: str = DEFAULT_LAYOUT,
) -> dict[str, Any]:
    """The meter page: the dock's formatted strings, the quantity colours, the theme.

    ``look`` and ``layout`` are ``[telemetry_overlay] theme`` and ``layout``
    (#611): the page dresses itself from ``theme`` on every message, so a change
    in Preferences shows without reloading the source in OBS.
    """
    series = colours or palette()
    return {
        "readout": asdict(readout),
        "colours": _colours(series),
        "theme": page_theme(look, layout, series),
    }


def graph_payload(
    samples: Sequence[PowerSample],
    window_seconds: float,
    colours: SeriesPalette | None = None,
    reference: Sequence[tuple[float, float]] = (),
    *,
    look: str = DEFAULT_THEME,
    layout: str = DEFAULT_LAYOUT,
) -> dict[str, Any]:
    """The graph page: normalised polylines (x, y in 0..1), the live values, the theme.

    ``reference`` is the known-good power-on curve (#263), drawn dashed. In a
    one-colour theme every line is the same colour, so each also carries a
    ``style`` (width factor, dash, alpha) that tells it apart (#611).
    """
    model = build_graph_model(samples, window_seconds, reference)
    series = colours or palette()
    c = resolve(theme(look), series)
    mono = theme(look).mono
    styles = MONO_LINE_STYLES if mono else ((1.0, (), 1.0),) * len(SERIES)
    return {
        "window_seconds": model.window_seconds,
        "series": [
            {
                "label": label,
                "unit": unit,
                "colour": colour,
                "style": {"width": width, "dash": list(dash), "alpha": alpha},
                "points": [list(p) for p in line],
            }
            for (label, unit), colour, line, (width, dash, alpha) in zip(
                SERIES, (c.voltage, c.current, c.power), model.lines, styles, strict=True
            )
        ],
        "latest": list(model.latest) if model.latest is not None else None,
        "reference": [list(p) for p in model.reference],
        "theme": page_theme(look, layout, series),
    }


def instrument_payload(meter: dict[str, Any], graph: dict[str, Any]) -> dict[str, Any]:
    """The instrument page (#611): the meter and the graph in one message.

    One feed for the one source, rather than the page opening both: a browser
    allows six connections to one host, and every open feed holds one.
    """
    return {"meter": meter, "graph": graph, "theme": meter["theme"]}


def job_payload(job: Job | None) -> dict[str, Any]:
    """The job card: whitelisted fields only, or ``{"job": None}`` when none is selected."""
    if job is None:
        return {"job": None}
    return {"job": {name: getattr(job, name) for name in JOB_FIELDS}}


def jobs_payload(jobs: Iterable[Job], selected_id: int | None) -> dict[str, Any]:
    """The job list for ``benchhud job list`` (#433): the same whitelist, per job.

    A remote command's reply ends up in a terminal that may itself be on
    stream, so it gets the job card's fields and nothing more.
    """
    return {
        "jobs": [job_payload(job)["job"] for job in jobs],
        "selected": selected_id,
    }


def job_reply(job: Job, selected_id: int | None) -> dict[str, Any]:
    """One job after ``job new`` or ``job select``, and which job is selected now."""
    return {**job_payload(job), "selected": selected_id}
