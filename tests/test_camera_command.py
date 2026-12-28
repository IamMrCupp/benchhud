"""``benchhud camera``: saved shots from a command, a hotkey or a Stream Deck (#330).

Three layers, each with fakes: the panel's ``apply_shot`` against fake camera
ioctls, the loopback server's ``/control/cameras`` routes against fake hooks,
and the CLI end to end through a real window whose panel drives a fake camera.
"""

from __future__ import annotations

import errno
import json
import subprocess
import sys
import threading

import pytest

from benchhud import app, cli_camera
from benchhud.browser_sources import BrowserSourceServer, TopicHub
from benchhud.browser_sources.control import (
    CommandFailed,
    JobControl,
    write_control_file,
)
from benchhud.browser_sources.server import MAX_NAME_CHARS
from benchhud.config import CameraConfig, Config
from benchhud.devices.camera_controls import (
    PAN_ABSOLUTE,
    TILT_ABSOLUTE,
    ZOOM_ABSOLUTE,
)
from benchhud.shell.main_window import MainWindow
from benchhud.shell.panels.cameras import ShotFailed, ShotNotFound
from conftest import SUBPROCESS_TIMEOUT_S, subprocess_env
from test_camera_controls import PIXY, FakeCamera
from test_cameras_panel import _panel
from test_job_control import _request

#: The OBSBOT Tiny 2's ranges, as the bench reported them on 2026-12-28.
TINY2 = {
    PAN_ABSOLUTE: (-468000, 468000, 3600, 0, 0),
    TILT_ABSOLUTE: (-324000, 324000, 3600, 0, 0),
    ZOOM_ABSOLUTE: (0, 100, 1, 0, 0),
}


class GoneCamera(FakeCamera):
    """A camera that has dropped off USB: opening its node fails."""

    def open(self, path: str, flags: int) -> int:
        raise OSError(errno.ENODEV, "No such device")


def _bench(qtbot, *, platform="linux"):
    """Two cameras, the panel showing the overhead one."""
    pixy, tiny = FakeCamera(PIXY), FakeCamera(TINY2)
    cameras = [
        CameraConfig(
            "Overhead",
            "/dev/tiny",
            shots={"Desk": {"zoom": 0}, "Board": {"zoom": 40, "pan": 0, "tilt": 0}},
        ),
        CameraConfig(
            "PIXY",
            "/dev/pixy",
            shots={
                "Face": {"pan": 0, "tilt": 0, "zoom": 100},
                "Reflow": {"pan": 72000, "tilt": -36000, "zoom": 140},
            },
        ),
    ]
    panel = _panel(qtbot, cameras, {"/dev/pixy": pixy, "/dev/tiny": tiny}, platform=platform)
    return panel, cameras, pixy, tiny


# --- the panel ---------------------------------------------------------------


def test_a_shot_by_name_moves_its_camera_and_the_panel_follows(qtbot) -> None:
    panel, _cameras, pixy, tiny = _bench(qtbot)
    assert panel.camera().name == "Overhead"

    reply = panel.apply_shot("Reflow")

    assert pixy.values == {PAN_ABSOLUTE: 72000, TILT_ABSOLUTE: -36000, ZOOM_ABSOLUTE: 140}
    # zoom first, so the pan lands on the framing it was saved with
    assert [cid for cid, _v in pixy.writes] == [ZOOM_ABSOLUTE, PAN_ABSOLUTE, TILT_ABSOLUTE]
    assert tiny.writes == []
    assert panel.camera().name == "PIXY"
    assert panel.shot_combo.currentText() == "Reflow"
    assert panel.sliders["pan"].value() == 72000
    assert reply == {
        "camera": "PIXY",
        "shot": "Reflow",
        "moved": {"zoom": 140, "pan": 72000, "tilt": -36000},
        "summary": "zoom 1.40x, pan +20.0°, tilt -10.0°",
        "missing": [],
    }


def test_names_match_in_any_case_but_the_exact_one_wins(qtbot) -> None:
    panel, cameras, pixy, _tiny = _bench(qtbot)

    assert panel.apply_shot("reflow", camera="pixy")["shot"] == "Reflow"
    assert pixy.values[PAN_ABSOLUTE] == 72000

    cameras[1].shots["reflow"] = {"pan": 3600}
    assert panel.apply_shot("reflow")["shot"] == "reflow"
    assert pixy.values[PAN_ABSOLUTE] == 3600


def test_the_shot_on_the_camera_already_shown_reads_it_fresh(qtbot) -> None:
    """It may have dropped off USB since the panel last looked."""
    panel, _cameras, _pixy, _tiny = _bench(qtbot)
    panel._factory = lambda device: GoneCamera(TINY2).controls_for(device)

    with pytest.raises(ShotFailed, match="Can't reach Overhead"):
        panel.apply_shot("Desk")


def test_an_unknown_camera_names_the_cameras(qtbot) -> None:
    panel, *_ = _bench(qtbot)
    with pytest.raises(ShotNotFound, match=r"no camera named 'Mevo' \(cameras: Overhead, PIXY\)"):
        panel.apply_shot("Face", camera="Mevo")


def test_a_shot_the_named_camera_lacks_names_its_shots(qtbot) -> None:
    panel, *_ = _bench(qtbot)
    with pytest.raises(
        ShotNotFound, match=r"Overhead has no shot named 'Face' \(shots: Desk, Board\)"
    ):
        panel.apply_shot("Face", camera="Overhead")


def test_a_shot_no_camera_has_is_not_found(qtbot) -> None:
    panel, _cameras, pixy, tiny = _bench(qtbot)
    with pytest.raises(ShotNotFound, match="no camera has a shot named 'Printer'"):
        panel.apply_shot("Printer")
    assert pixy.writes == tiny.writes == []


def test_a_shot_two_cameras_have_needs_the_camera_named(qtbot) -> None:
    panel, cameras, pixy, tiny = _bench(qtbot)
    cameras[0].shots["Face"] = {"zoom": 10}

    with pytest.raises(ShotFailed, match=r"\(Overhead, PIXY\); name the camera with --camera"):
        panel.apply_shot("Face")
    assert pixy.writes == tiny.writes == []

    panel.apply_shot("Face", camera="Overhead")
    assert tiny.values[ZOOM_ABSOLUTE] == 10


def test_two_spellings_on_one_camera_ask_for_the_exact_name(qtbot) -> None:
    panel, cameras, pixy, _tiny = _bench(qtbot)
    cameras[1].shots["FACE"] = {"pan": 3600}

    with pytest.raises(ShotFailed, match=r"PIXY has more than one shot .* give the name exactly"):
        panel.apply_shot("face")
    assert pixy.writes == []


def test_a_camera_that_is_gone_fails_and_says_why(qtbot) -> None:
    panel, *_ = _bench(qtbot)
    panel._factory = lambda device: GoneCamera(PIXY).controls_for(device)

    with pytest.raises(ShotFailed, match="Can't reach PIXY: No such device"):
        panel.apply_shot("Face")


def test_a_camera_with_nothing_to_set_fails(qtbot) -> None:
    cams = [CameraConfig("Scope", "/dev/scope", shots={"Close": {"zoom": 200}})]
    panel = _panel(qtbot, cams, {"/dev/scope": FakeCamera({})})

    with pytest.raises(ShotFailed, match="Scope has no pan, tilt or zoom"):
        panel.apply_shot("Close")


def test_off_linux_nothing_is_opened(qtbot) -> None:
    panel, _cameras, pixy, tiny = _bench(qtbot, platform="darwin")

    with pytest.raises(ShotFailed, match="needs Linux"):
        panel.apply_shot("Reflow")
    assert pixy.opened == tiny.opened == []
    assert panel.camera().name == "Overhead"  # refused before it looked for the shot


def test_axes_the_camera_lacks_are_reported(qtbot) -> None:
    zoom_only = {ZOOM_ABSOLUTE: (0, 100, 1, 0, 0)}
    cams = [CameraConfig("Mevo-ish", "/dev/m", shots={"Wide": {"zoom": 5, "pan": 36000}})]
    cam = FakeCamera(zoom_only)
    panel = _panel(qtbot, cams, {"/dev/m": cam})

    reply = panel.apply_shot("Wide")

    assert cam.values == {ZOOM_ABSOLUTE: 5}
    assert reply["moved"] == {"zoom": 5}
    assert reply["missing"] == ["pan"]


def test_the_list_carries_cameras_shots_and_the_one_shown(qtbot) -> None:
    panel, *_ = _bench(qtbot)
    assert panel.cameras_payload() == {
        "cameras": [
            {"name": "Overhead", "device": "/dev/tiny", "shots": ["Desk", "Board"]},
            {"name": "PIXY", "device": "/dev/pixy", "shots": ["Face", "Reflow"]},
        ],
        "selected": "Overhead",
    }


# --- the server ----------------------------------------------------------------


class FakeCameras:
    """The camera hooks, recording what the server passed on."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str | None]] = []
        self.fail: Exception | None = None

    def list_cameras(self) -> dict:
        return {
            "cameras": [{"name": "PIXY", "device": "/dev/p", "shots": ["Face"]}],
            "selected": "PIXY",
        }

    def go_to_shot(self, shot: str, camera: str | None) -> dict:
        self.calls.append((shot, camera))
        if self.fail is not None:
            raise self.fail
        return {"camera": camera or "PIXY", "shot": shot, "moved": {}, "summary": "", "missing": []}


def _no_jobs():
    return JobControl(dict, dict, lambda job_id: None, lambda job_id, fields: None)


@pytest.fixture
def served(tmp_path):
    cams = FakeCameras()
    control = JobControl(
        dict,
        dict,
        lambda job_id: None,
        lambda job_id, fields: None,
        list_cameras=cams.list_cameras,
        go_to_shot=cams.go_to_shot,
    )
    server = BrowserSourceServer(TopicHub(), 0, jobs=control)
    server.start()
    control_file = tmp_path / "control.json"
    write_control_file(control_file, server.port, control.token)
    yield cams, server, control, control_file
    server.stop()


def test_list_answers_with_the_token(served) -> None:
    cams, server, control, _ = served
    status, data = _request(server, "GET", "/control/cameras", token=control.token)
    assert status == 200
    assert json.loads(data) == cams.list_cameras()


@pytest.mark.parametrize(
    ("method", "path"), [("GET", "/control/cameras"), ("POST", "/control/cameras/shot")]
)
def test_the_camera_paths_need_the_token(served, method, path) -> None:
    cams, server, _control, _ = served
    body = {"shot": "Face"} if method == "POST" else None
    assert _request(server, method, path, token="nope", body=body)[0] == 403
    assert _request(server, method, path, body=body)[0] == 403
    assert cams.calls == []


def test_shot_passes_the_names_on_stripped(served) -> None:
    cams, server, control, _ = served
    body = {"shot": "  Reflow ", "camera": " PIXY "}
    status, _data = _request(
        server, "POST", "/control/cameras/shot", token=control.token, body=body
    )
    assert status == 200
    assert cams.calls == [("Reflow", "PIXY")]


def test_shot_without_a_camera_passes_none(served) -> None:
    cams, server, control, _ = served
    body = {"shot": "Face", "camera": None}
    assert (
        _request(server, "POST", "/control/cameras/shot", token=control.token, body=body)[0] == 200
    )
    assert cams.calls == [("Face", None)]


@pytest.mark.parametrize(
    ("body", "said"),
    [
        ({}, "shot must be a name"),
        ({"shot": "   "}, "shot must be a name"),
        ({"shot": 3}, "shot must be a name"),
        ({"shot": "Face", "camera": ""}, "camera must be a name"),
        ({"shot": "Face", "camera": ["PIXY"]}, "camera must be a name"),
        ({"shot": "x" * (MAX_NAME_CHARS + 1)}, f"shot is over {MAX_NAME_CHARS} characters"),
        ({"shot": "Face", "zoom": 140}, "can't take zoom"),
    ],
)
def test_a_bad_shot_request_is_400_and_moves_nothing(served, body, said) -> None:
    cams, server, control, _ = served
    status, data = _request(server, "POST", "/control/cameras/shot", token=control.token, body=body)
    assert status == 400
    assert said in json.loads(data)["error"]
    assert cams.calls == []


@pytest.mark.parametrize("status", [404, 409])
def test_a_shot_that_fails_answers_with_its_status_and_reason(served, status) -> None:
    cams, server, control, _ = served
    cams.fail = CommandFailed("no camera has a shot named 'Printer'", status=status)
    got, data = _request(
        server, "POST", "/control/cameras/shot", token=control.token, body={"shot": "Printer"}
    )
    assert got == status
    assert json.loads(data) == {"error": "no camera has a shot named 'Printer'"}


def test_without_the_camera_hooks_the_paths_are_404() -> None:
    control = _no_jobs()
    server = BrowserSourceServer(TopicHub(), 0, jobs=control)
    server.start()
    try:
        assert _request(server, "GET", "/control/cameras", token=control.token)[0] == 404
        body = {"shot": "Face"}
        assert (
            _request(server, "POST", "/control/cameras/shot", token=control.token, body=body)[0]
            == 404
        )
    finally:
        server.stop()


def test_only_the_two_camera_commands_exist(served) -> None:
    _, server, control, _ = served
    assert _request(server, "POST", "/control/cameras", token=control.token, body={})[0] == 404
    assert _request(server, "GET", "/control/cameras/shot", token=control.token)[0] == 404
    assert _request(server, "POST", "/control/cameras/move", token=control.token, body={})[0] == 404


# --- the CLI -------------------------------------------------------------------


def test_cli_list_prints_cameras_and_shots(served, capsys) -> None:
    *_, control_file = served
    assert cli_camera.main(["list"], control_file) == 0
    assert capsys.readouterr().out == "* PIXY: Face\n"


def test_cli_shot_joins_the_words_and_passes_the_camera(served, capsys) -> None:
    cams, *_, control_file = served
    assert cli_camera.main(["shot", "Wide", "desk", "--camera", "Overhead"], control_file) == 0
    assert cams.calls == [("Wide desk", "Overhead")]
    assert capsys.readouterr().out == "Overhead → Wide desk\n"


def test_cli_shot_failure_says_why_and_exits_1(served, capsys) -> None:
    cams, *_, control_file = served
    cams.fail = CommandFailed("no camera has a shot named 'Printer'", status=404)
    assert cli_camera.main(["shot", "Printer"], control_file) == 1
    assert capsys.readouterr().err == "benchhud camera: no camera has a shot named 'Printer'\n"


def test_cli_json_prints_the_reply(served, capsys) -> None:
    cams, *_, control_file = served
    assert cli_camera.main(["list", "--json"], control_file) == 0
    assert json.loads(capsys.readouterr().out) == cams.list_cameras()


def test_cli_list_lines() -> None:
    reply = {
        "cameras": [
            {"name": "Overhead", "shots": ["Desk"]},
            {"name": "PIXY", "shots": []},
        ],
        "selected": "PIXY",
    }
    assert cli_camera._list_lines(reply) == ["  Overhead: Desk", "* PIXY: no shots saved"]
    assert cli_camera._list_lines({"cameras": []}) == [
        "no cameras yet: add one in the Cameras panel"
    ]


def test_cli_shot_line_names_what_moved_and_what_is_missing() -> None:
    reply = {
        "camera": "Mevo",
        "shot": "Wide",
        "summary": "zoom 5",
        "missing": ["pan", "tilt"],
    }
    assert cli_camera._shot_line(reply) == "Mevo → Wide (zoom 5); this camera has no pan, tilt"


def test_cli_says_when_the_app_is_not_running(tmp_path, capsys) -> None:
    assert cli_camera.main(["shot", "Face"], tmp_path / "control.json") == 1
    assert "benchhud isn't running" in capsys.readouterr().err


def test_camera_is_a_terminal_command() -> None:
    assert "camera" in app.COMMANDS


def test_the_command_runs_without_qt_and_without_the_app(tmp_path) -> None:
    code = (
        "import sys, runpy\n"
        "sys.argv = ['benchhud', 'camera', 'shot', 'Face']\n"
        "try:\n    runpy.run_module('benchhud', run_name='__main__')\n"
        "except SystemExit as e:\n    code = e.code\n"
        "assert not any(m.startswith('PySide6') for m in sys.modules), 'Qt was imported'\n"
        "sys.exit(code)\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
        env=subprocess_env(BENCHHUD_CONFIG=str(tmp_path / "config.toml")),
        timeout=SUBPROCESS_TIMEOUT_S,
    )
    assert done.returncode == 1, done.stderr
    assert "benchhud isn't running" in done.stderr


# --- the window ----------------------------------------------------------------


@pytest.fixture
def window(qtbot, tmp_path):
    config = Config()
    config.browser_sources.enabled = True
    config.browser_sources.port = 0
    config.cameras = [
        CameraConfig("PIXY", "/dev/pixy", shots={"Reflow": {"pan": 72000, "zoom": 140}})
    ]
    w = MainWindow(config, control_file=tmp_path / "control.json")
    qtbot.addWidget(w)
    pixy = FakeCamera(PIXY)
    panel = w.cameras_panel
    panel._factory = lambda device: pixy.controls_for(device)
    panel._supported = True
    w.start_browser_sources()
    yield w, pixy
    w.stop_browser_sources()


def _from_another_thread(qtbot, call):
    """Run ``call`` off the GUI thread, as the CLI's request arrives, and pump Qt meanwhile."""
    result: list = []
    thread = threading.Thread(target=lambda: result.append(call()), daemon=True)
    thread.start()
    qtbot.waitUntil(lambda: bool(result), timeout=10_000)
    return result[0]


def test_cli_shot_moves_the_camera_through_the_window(qtbot, window, tmp_path, capsys) -> None:
    w, pixy = window
    code = _from_another_thread(
        qtbot, lambda: cli_camera.main(["shot", "reflow"], tmp_path / "control.json")
    )
    assert code == 0
    assert pixy.values[PAN_ABSOLUTE] == 72000
    assert pixy.values[ZOOM_ABSOLUTE] == 140
    assert w.cameras_panel.shot_combo.currentText() == "Reflow"
    assert capsys.readouterr().out == "PIXY → Reflow (zoom 1.40x, pan +20.0°)\n"


def test_cli_unknown_shot_through_the_window_is_a_clear_failure(
    qtbot, window, tmp_path, capsys
) -> None:
    _w, pixy = window
    code = _from_another_thread(
        qtbot, lambda: cli_camera.main(["shot", "Printer"], tmp_path / "control.json")
    )
    assert code == 1
    assert pixy.writes == []
    assert capsys.readouterr().err == "benchhud camera: no camera has a shot named 'Printer'\n"


def test_cli_list_through_the_window(qtbot, window, tmp_path, capsys) -> None:
    code = _from_another_thread(qtbot, lambda: cli_camera.main(["list"], tmp_path / "control.json"))
    assert code == 0
    assert capsys.readouterr().out == "* PIXY: Reflow\n"


def test_the_window_hands_the_camera_hooks_to_the_server(window) -> None:
    w, _pixy = window
    control = w.browser_sources.jobs
    assert control.list_cameras is not None
    assert control.go_to_shot is not None


def test_the_window_turns_a_missing_shot_into_a_404(window) -> None:
    w, _pixy = window
    with pytest.raises(CommandFailed) as caught:
        w._control_go_to_shot("Printer", None)
    assert caught.value.status == 404
    with pytest.raises(CommandFailed) as caught:
        w._control_go_to_shot("Reflow", "Mevo")
    assert caught.value.status == 404


def test_the_window_turns_a_camera_that_will_not_move_into_a_409(window) -> None:
    w, _pixy = window
    w.cameras_panel._factory = lambda device: GoneCamera(PIXY).controls_for(device)
    with pytest.raises(CommandFailed) as caught:
        w._control_go_to_shot("Reflow", None)
    assert caught.value.status == 409
    assert "Can't reach PIXY" in str(caught.value)


# --- review follow-ups ---------------------------------------------------------


def _panel_asking(qtbot, cameras, fakes, ask_text):
    from benchhud.shell.panels.cameras import CamerasPanel

    panel = CamerasPanel(
        cameras,
        controls_factory=lambda device: fakes[device].controls_for(device),
        ask_text=ask_text,
        confirm=lambda *_: True,
        platform="linux",
    )
    qtbot.addWidget(panel)
    return panel


def test_a_shot_command_during_the_save_dialog_saves_nothing_wrong(qtbot) -> None:
    """The dialog runs the event loop: a command can switch cameras under it."""
    pixy, tiny = FakeCamera(PIXY), FakeCamera(TINY2)
    cams = [
        CameraConfig("PIXY", "/dev/pixy"),
        CameraConfig("Overhead", "/dev/tiny", shots={"Wide": {"zoom": 30, "pan": 36000}}),
    ]
    fakes = {"/dev/pixy": pixy, "/dev/tiny": tiny}

    def ask(*_args):
        panel.apply_shot("Wide")  # a Stream Deck key, mid-dialog
        return "Desk"

    panel = _panel_asking(qtbot, cams, fakes, ask)
    panel.save_shot()

    assert cams[0].shots == {}
    assert "Didn't save “Desk”" in panel.status.text()


def test_a_shot_command_on_the_same_camera_saves_what_was_there_before(qtbot) -> None:
    pixy = FakeCamera(PIXY)
    pixy.values[PAN_ABSOLUTE] = 7200
    cams = [CameraConfig("PIXY", "/dev/pixy", shots={"Reflow": {"pan": 72000}})]

    def ask(*_args):
        panel.apply_shot("Reflow")
        return "Face"

    panel = _panel_asking(qtbot, cams, {"/dev/pixy": pixy}, ask)
    panel.save_shot()

    assert cams[0].shots["Face"]["pan"] == 7200


def test_a_held_slider_refuses_the_shot(qtbot) -> None:
    panel, _cameras, pixy, tiny = _bench(qtbot)
    panel.sliders["zoom"].setSliderDown(True)

    with pytest.raises(ShotFailed, match="a slider is held"):
        panel.apply_shot("Reflow")
    assert pixy.writes == tiny.writes == []


def test_the_exact_spelling_wins_across_cameras(qtbot) -> None:
    panel, cameras, _pixy, tiny = _bench(qtbot)
    cameras[0].shots["face"] = {"zoom": 10}

    assert panel.apply_shot("Face")["camera"] == "PIXY"
    assert tiny.writes == []
    assert panel.apply_shot("face")["camera"] == "Overhead"
    with pytest.raises(ShotFailed, match="more than one camera"):
        panel.apply_shot("FACE")


def test_two_cameras_with_one_name_are_told_apart_by_device(qtbot) -> None:
    left, right = FakeCamera(PIXY), FakeCamera(PIXY)
    cams = [
        CameraConfig("EMEET PIXY", "/dev/left", shots={"Face": {"pan": 3600}}),
        CameraConfig("EMEET PIXY", "/dev/right", shots={"Face": {"pan": 7200}}),
    ]
    panel = _panel(qtbot, cams, {"/dev/left": left, "/dev/right": right})

    with pytest.raises(ShotFailed, match="its device from `list --json`"):
        panel.apply_shot("Face", camera="EMEET PIXY")
    panel.apply_shot("Face", camera="/dev/right")
    assert right.values[PAN_ABSOLUTE] == 7200
    assert left.writes == []
    assert panel.camera() is cams[1]


def test_an_unexpected_error_is_a_500_not_a_dropped_connection(served, caplog) -> None:
    cams, server, control, _ = served
    cams.fail = RuntimeError("Internal C++ object already deleted")
    with caplog.at_level("ERROR"):
        status, data = _request(
            server, "POST", "/control/cameras/shot", token=control.token, body={"shot": "Face"}
        )
    assert status == 500
    assert json.loads(data) == {"error": "benchhud hit an error; see its log"}
    assert "control command POST /control/cameras/shot failed" in caplog.text
    assert control.token not in caplog.text


def test_cli_against_an_app_without_the_command_says_restart_it(tmp_path, capsys) -> None:
    control = _no_jobs()
    server = BrowserSourceServer(TopicHub(), 0, jobs=control)
    server.start()
    try:
        control_file = tmp_path / "control.json"
        write_control_file(control_file, server.port, control.token)
        assert cli_camera.main(["shot", "Face"], control_file) == 1
    finally:
        server.stop()
    err = capsys.readouterr().err
    assert "started before an upgrade, so restart it" in err
