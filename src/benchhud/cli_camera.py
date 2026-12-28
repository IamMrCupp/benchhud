"""``benchhud camera``: go to a saved camera shot on the running app (#330).

The Cameras panel saves shots (Face, Desk, Reflow), but a click in a dock is no
help mid-solder. This puts them behind a command a hotkey, a Stream Deck key or
a script can run::

    benchhud camera list
    benchhud camera shot Reflow
    benchhud camera shot Face --camera PIXY

Names match exactly, or failing that in any case. With no ``--camera``, the
shot has to belong to one camera only. The panel follows: it selects the camera
and the shot, and its sliders show where the camera went.

This talks to the benchhud that's already running, the same way ``benchhud
job`` does (see :mod:`benchhud.cli_job`): the port and token come from
``control.json``, and when the app isn't running the command says so and exits
non-zero. Nothing here imports Qt or opens a camera.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from benchhud.browser_sources.control import default_control_path
from benchhud.cli_job import EXIT_FAILED, JobCommandError, call_app


def _list_lines(reply: dict[str, Any]) -> list[str]:
    """``* PIXY: Face, Desk, Reflow``; the star is the camera the panel shows."""
    cameras = reply.get("cameras") or []
    if not cameras:
        return ["no cameras yet: add one in the Cameras panel"]
    lines = []
    for cam in cameras:
        mark = "*" if cam.get("name") == reply.get("selected") else " "
        shots = ", ".join(cam.get("shots") or []) or "no shots saved"
        lines.append(f"{mark} {cam.get('name')}: {shots}")
    return lines


def _shot_line(reply: dict[str, Any]) -> str:
    """``PIXY → Reflow (pan +20.0°, tilt -10.0°, zoom 1.40x)``."""
    line = f"{reply.get('camera')} → {reply.get('shot')}"
    if reply.get("summary"):
        line += f" ({reply['summary']})"
    missing = reply.get("missing") or []
    if missing:
        line += f"; this camera has no {', '.join(missing)}"
    return line


def main(argv: Sequence[str], control_file: Path | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="benchhud camera",
        description="Go to a saved camera shot on the benchhud that's running.",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    as_json = argparse.ArgumentParser(add_help=False)
    as_json.add_argument("--json", action="store_true", help="print the reply as JSON")
    sub.add_parser(
        "list", parents=[as_json], help="the cameras and their shots; * is the one shown"
    )
    shot_p = sub.add_parser(
        "shot",
        parents=[as_json],
        help="move a camera to a saved shot",
        description="Move a camera to a shot saved in the Cameras panel, as its Go button does.",
    )
    shot_p.add_argument("shot", nargs="+", help="the shot's name; no quotes needed")
    shot_p.add_argument(
        "--camera",
        help="the camera's name or device path, when more than one has this shot",
    )

    args = parser.parse_args(list(argv))
    path = control_file or default_control_path()
    try:
        if args.command == "list":
            reply = call_app(path, "GET", "/control/cameras")
        else:
            body: dict[str, str] = {"shot": " ".join(args.shot)}
            if args.camera is not None:
                body["camera"] = args.camera
            reply = call_app(path, "POST", "/control/cameras/shot", body)
    except JobCommandError as exc:
        print(f"benchhud camera: {exc}", file=sys.stderr)
        return EXIT_FAILED

    if args.json:
        print(json.dumps(reply))
    elif args.command == "list":
        print("\n".join(_list_lines(reply)))
    else:
        print(_shot_line(reply))
    return 0
