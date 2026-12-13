"""Tests for the tool launcher + launcher panel (hardware-free)."""

from __future__ import annotations

import pytest

from benchhud.config import Config, ToolConfig
from benchhud.launcher.tool_launcher import (
    ToolLauncher,
    in_own_scope,
    scope_unit_name,
    systemd_user_available,
)
from benchhud.shell.main_window import MainWindow
from benchhud.shell.panels.launcher import LauncherPanel


class _RecordingLauncher(ToolLauncher):
    def __init__(self) -> None:
        self.launched: list[ToolConfig] = []
        super().__init__(spawn=self._record)

    def _record(self, argv: list[str]):
        return argv

    def launch(self, tool: ToolConfig):
        self.launched.append(tool)
        return super().launch(tool)


def test_launcher_parses_command_and_spawns() -> None:
    spawned: list[list[str]] = []
    launcher = ToolLauncher(spawn=lambda argv: spawned.append(argv))
    launcher.launch(ToolConfig(name="minipro", command="minipro-gui --device foo"))
    assert spawned == [["minipro-gui", "--device", "foo"]]


def test_launcher_empty_command_raises() -> None:
    launcher = ToolLauncher(spawn=lambda argv: None)
    with pytest.raises(ValueError, match="empty command"):
        launcher.launch(ToolConfig(name="broken", command="   "))


def test_panel_renders_a_button_per_tool(qtbot) -> None:
    tools = [
        ToolConfig(name="OpenBoardView", command="openboardview"),
        ToolConfig(name="minipro-gui", command="minipro-gui"),
    ]
    panel = LauncherPanel(tools, launcher=_RecordingLauncher())
    qtbot.addWidget(panel)
    assert set(panel.buttons) == {"OpenBoardView", "minipro-gui"}


def test_clicking_button_launches_tool(qtbot) -> None:
    launcher = _RecordingLauncher()
    tools = [ToolConfig(name="OpenBoardView", command="openboardview")]
    panel = LauncherPanel(tools, launcher=launcher)
    qtbot.addWidget(panel)
    panel.buttons["OpenBoardView"].click()
    assert [t.name for t in launcher.launched] == ["OpenBoardView"]


def test_panel_handles_no_tools(qtbot) -> None:
    panel = LauncherPanel([], launcher=_RecordingLauncher())
    qtbot.addWidget(panel)
    assert panel.buttons == {}


def test_bad_command_does_not_raise_from_panel(qtbot) -> None:
    tools = [ToolConfig(name="broken", command="")]
    panel = LauncherPanel(tools, launcher=ToolLauncher(spawn=lambda argv: None))
    qtbot.addWidget(panel)
    panel.buttons["broken"].click()  # must not raise (error is logged)


def test_shell_hosts_launcher_panel(qtbot) -> None:
    config = Config()
    config.tools = [ToolConfig(name="OpenBoardView", command="openboardview")]
    window = MainWindow(config)
    qtbot.addWidget(window)
    assert "launcher" in window.panels.panel_ids()


def test_set_tools_rebuilds_the_buttons(qtbot) -> None:
    """#181: tools added in Preferences must appear without a relaunch."""
    panel = LauncherPanel([], launcher=_RecordingLauncher())
    qtbot.addWidget(panel)
    assert panel.buttons == {}
    panel.set_tools(
        [ToolConfig("OpenBoardView", "openboardview"), ToolConfig("picocom", "picocom")]
    )
    assert list(panel.buttons) == ["OpenBoardView", "picocom"]
    panel.set_tools([ToolConfig("minicom", "minicom")])
    assert list(panel.buttons) == ["minicom"]


def test_empty_hint_points_at_preferences_not_the_config_file(qtbot) -> None:
    from PySide6.QtWidgets import QLabel

    panel = LauncherPanel([], launcher=_RecordingLauncher())
    qtbot.addWidget(panel)
    texts = [label.text() for label in panel.findChildren(QLabel)]
    assert any("Preferences" in t for t in texts)
    assert not any("[[tools]]" in t for t in texts)


def test_preferences_accept_refreshes_the_tools_pane(qtbot) -> None:
    from benchhud.config import Config
    from benchhud.shell.main_window import MainWindow

    config = Config()
    window = MainWindow(config)
    qtbot.addWidget(window)
    assert window.launcher_panel.buttons == {}
    dialog = window.open_preferences()
    dialog._append_tool_row("picocom", "picocom")
    dialog.accept()
    assert list(window.launcher_panel.buttons) == ["picocom"]


# --- own systemd scope, so tools outlive a HUD restart (#565) ----------------


def _which_all(name: str) -> str:
    return f"/usr/bin/{name}"


def _which_none(name: str) -> None:
    return None


def test_scope_path_wraps_the_tool_in_systemd_run() -> None:
    spawned: list[list[str]] = []
    launcher = ToolLauncher(spawn=spawned.append, use_scope=True)
    launcher.launch(ToolConfig(name="PulseView", command="pulseview -D"), ["cap.sr"])
    (argv,) = spawned
    assert argv[:5] == ["systemd-run", "--user", "--scope", "--collect", "--quiet"]
    assert argv[argv.index("--") + 1 :] == ["pulseview", "-D", "cap.sr"]
    assert any(a.startswith("--unit=benchhud-tool-pulseview-") for a in argv)
    assert "--description=benchhud tool: PulseView" in argv


def test_scope_path_also_covers_the_system_terminal() -> None:
    spawned: list[list[str]] = []
    launcher = ToolLauncher(spawn=spawned.append, use_scope=True)
    launcher.launch_in_system_terminal(
        ToolConfig(name="flashrom", command="flashrom -p ch341a_spi"),
        platform="linux",
        which=lambda name: "/usr/bin/xterm" if name == "xterm" else None,
    )
    (argv,) = spawned
    assert argv[:3] == ["systemd-run", "--user", "--scope"]
    assert argv[argv.index("--") + 1 :][:2] == ["xterm", "-e"]


def test_fallback_path_spawns_the_bare_command() -> None:
    spawned: list[list[str]] = []
    launcher = ToolLauncher(spawn=spawned.append, use_scope=False)
    launcher.launch(ToolConfig(name="PulseView", command="pulseview"))
    assert spawned == [["pulseview"]]


def test_injected_spawn_defaults_to_no_scope() -> None:
    assert ToolLauncher(spawn=lambda argv: None).use_scope is False


def test_real_spawn_detects_the_scope(monkeypatch) -> None:
    import benchhud.launcher.tool_launcher as mod

    monkeypatch.setattr(mod, "systemd_user_available", lambda: True)
    assert ToolLauncher().use_scope is True
    monkeypatch.setattr(mod, "systemd_user_available", lambda: False)
    assert ToolLauncher().use_scope is False


def test_default_spawn_runs_the_scope_wrapper(monkeypatch) -> None:
    """The real spawn path hands the wrapped argv to Popen."""
    import benchhud.launcher.tool_launcher as mod

    popened: list[list[str]] = []
    monkeypatch.setattr(mod.subprocess, "Popen", lambda argv, **kw: popened.append(argv))
    monkeypatch.setattr(mod.sys, "platform", "linux")
    ToolLauncher(use_scope=True).launch(ToolConfig(name="PulseView", command="pulseview"))
    ToolLauncher(use_scope=False).launch(ToolConfig(name="PulseView", command="pulseview"))
    assert popened[0][0] == "systemd-run" and popened[0][-1] == "pulseview"
    assert popened[1] == ["pulseview"]


@pytest.mark.parametrize(
    ("platform", "which", "environ", "bus_exists", "expected"),
    [
        ("linux", _which_all, {"DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/bus"}, False, True),
        ("linux", _which_all, {"XDG_RUNTIME_DIR": "/run/user/1000"}, True, True),
        ("linux", _which_all, {"XDG_RUNTIME_DIR": "/run/user/1000"}, False, False),
        ("linux", _which_all, {}, True, False),
        ("linux", _which_none, {"DBUS_SESSION_BUS_ADDRESS": "x"}, True, False),
        ("darwin", _which_all, {"DBUS_SESSION_BUS_ADDRESS": "x"}, True, False),
        ("win32", _which_all, {"DBUS_SESSION_BUS_ADDRESS": "x"}, True, False),
    ],
)
def test_systemd_user_available(platform, which, environ, bus_exists, expected) -> None:
    assert systemd_user_available(platform, which, environ, lambda path: bus_exists) is expected


def test_scope_unit_name_is_a_valid_unique_unit_name() -> None:
    assert scope_unit_name("Open Board/View!", "abc123") == "benchhud-tool-open-board-view-abc123"
    assert scope_unit_name("???", "x") == "benchhud-tool-tool-x"
    assert scope_unit_name("PulseView") != scope_unit_name("PulseView")


def test_in_own_scope_keeps_argv_after_the_separator() -> None:
    argv = in_own_scope(["--weird", "arg"], "t", "s")
    assert argv[argv.index("--") + 1 :] == ["--weird", "arg"]
    assert "--unit=benchhud-tool-t-s" in argv
