"""Tests for the known-tools catalog and detection (no real filesystem lookups).

Every platform-specific lookup is injected, so the macOS and Windows paths are
exercised here on whatever OS CI happens to run.
"""

from __future__ import annotations

import shlex

from benchhud.launcher.catalog import (
    KNOWN_TOOLS,
    LINUX,
    MACOS,
    WINDOWS,
    KnownTool,
    _find_windows_install,
    _windows_program_files_roots,
    categories,
    detect_tool,
    detect_tools,
)

_OBV = KnownTool(
    "OpenBoardView",
    "Boardview",
    "…",
    ("openboardview",),
    macos_app="OpenBoardView",
    windows_install=("OpenBoardView", "OpenBoardView.exe"),
)
_NONE = KnownTool("Nothing", "Misc", "…", ("definitely-not-installed",))


def _which(found: dict[str, str]):
    return lambda cmd: found.get(cmd)


def test_catalog_entries_are_sane() -> None:
    assert len(KNOWN_TOOLS) > 5
    for tool in KNOWN_TOOLS:
        assert tool.name and tool.category and tool.description
        assert tool.platforms  # applies somewhere
        # There's a way to look for it on every platform it claims.
        assert tool.commands or tool.macos_app or tool.windows_install


def test_every_platform_has_at_least_one_tool() -> None:
    """No platform should open the picker to an empty list."""
    for platform in (LINUX, MACOS, WINDOWS):
        assert any(platform in t.platforms for t in KNOWN_TOOLS)


# --- PATH detection ---------------------------------------------------------


def test_detect_finds_command_on_path() -> None:
    result = detect_tool(_OBV, which=_which({"openboardview": "/usr/bin/openboardview"}))
    assert result.found
    assert result.command == "openboardview"  # portable command, not the raw path
    assert result.path == "/usr/bin/openboardview"


def test_detect_prefers_first_candidate() -> None:
    tool = KnownTool("DSView", "Logic analyzer", "…", ("DSView", "dsview"))
    result = detect_tool(tool, which=_which({"DSView": "/a/DSView", "dsview": "/b/dsview"}))
    assert result.command == "DSView"


def test_detect_falls_back_to_second_candidate() -> None:
    tool = KnownTool("DSView", "Logic analyzer", "…", ("DSView", "dsview"))
    result = detect_tool(tool, which=_which({"dsview": "/b/dsview"}))
    assert result.command == "dsview"


def test_detect_missing_tool() -> None:
    result = detect_tool(_NONE, which=_which({}), platform=LINUX)
    assert not result.found
    assert result.command is None


# --- macOS app bundles ------------------------------------------------------


def test_detect_macos_app_bundle() -> None:
    result = detect_tool(
        _OBV,
        which=_which({}),
        macos_app_finder=lambda app: f"/Applications/{app}.app" if app == "OpenBoardView" else None,
        platform=MACOS,
    )
    assert result.found
    assert result.command == 'open -a "OpenBoardView"'
    assert result.path == "/Applications/OpenBoardView.app"


def test_macos_bundle_ignored_on_linux() -> None:
    result = detect_tool(
        _OBV,
        which=_which({}),
        macos_app_finder=lambda app: "/Applications/x.app",
        platform=LINUX,
    )
    assert not result.found


# --- Windows installs -------------------------------------------------------


def test_detect_windows_install() -> None:
    result = detect_tool(
        _OBV,
        which=_which({}),
        windows_finder=lambda install: r"C:\Program Files\OpenBoardView\OpenBoardView.exe",
        platform=WINDOWS,
    )
    assert result.found
    # Quoted because Program Files has a space.
    assert result.command == r'"C:\Program Files\OpenBoardView\OpenBoardView.exe"'
    assert result.path == r"C:\Program Files\OpenBoardView\OpenBoardView.exe"


def test_windows_install_ignored_on_macos() -> None:
    result = detect_tool(
        _OBV,
        which=_which({}),
        windows_finder=lambda install: r"C:\whatever.exe",
        macos_app_finder=lambda app: None,
        platform=MACOS,
    )
    assert not result.found


def test_windows_finder_scans_program_files(tmp_path, monkeypatch) -> None:
    """The real finder: exe under a Program Files root, incl. a glob subpath."""
    pf = tmp_path / "Program Files"
    (pf / "KiCad" / "8.0" / "bin").mkdir(parents=True)
    exe = pf / "KiCad" / "8.0" / "bin" / "kicad.exe"
    exe.write_text("")
    monkeypatch.setenv("ProgramFiles", str(pf))
    monkeypatch.delenv("ProgramW6432", raising=False)
    monkeypatch.delenv("ProgramFiles(x86)", raising=False)

    assert _find_windows_install(("KiCad/*/bin", "kicad.exe")) == str(exe)
    assert _find_windows_install(("KiCad/*/bin", "nope.exe")) is None


# --- platform filtering -----------------------------------------------------


def test_platform_specific_tool_skipped_off_platform() -> None:
    """A Windows-only tool isn't probed (or found) on Linux."""
    xgpro = KnownTool(
        "Xgpro", "Programmer", "…", (), windows_install=("Xgpro", "Xgpro.exe"), platforms=(WINDOWS,)
    )
    probed: list[tuple[str, str]] = []
    result = detect_tool(
        xgpro,
        which=_which({}),
        windows_finder=lambda install: probed.append(install) or r"C:\Xgpro.exe",
        platform=LINUX,
    )
    assert not result.found
    assert probed == []  # not even looked for


def test_detect_tools_omits_inapplicable_platforms() -> None:
    linux_only = KnownTool("L", "Cat", "…", ("l",), platforms=(LINUX,))
    win_only = KnownTool("W", "Cat", "…", (), windows_install=("W", "w.exe"), platforms=(WINDOWS,))
    results = detect_tools((linux_only, win_only), which=_which({}), platform=LINUX)
    assert [d.tool.name for d in results] == ["L"]


def test_real_catalog_has_no_windows_only_tools_on_macos() -> None:
    names = {d.tool.name for d in detect_tools(KNOWN_TOOLS, which=_which({}), platform=MACOS)}
    assert "Xgpro" not in names  # Windows-only
    assert "GtkTerm" not in names  # Linux-only
    assert "OpenBoardView" in names  # cross-platform


# --- ordering + grouping ----------------------------------------------------


def test_detect_tools_puts_found_first() -> None:
    tools = (_NONE, _OBV)
    results = detect_tools(
        tools, which=_which({"openboardview": "/usr/bin/openboardview"}), platform=LINUX
    )
    assert results[0].tool.name == "OpenBoardView"
    assert results[0].found
    assert not results[1].found


def test_detect_tools_reports_every_applicable_entry() -> None:
    applicable = [t for t in KNOWN_TOOLS if LINUX in t.platforms]
    results = detect_tools(KNOWN_TOOLS, which=_which({}), platform=LINUX)
    assert len(results) == len(applicable)


def test_categories_are_deduped_in_order() -> None:
    result = categories(KNOWN_TOOLS)
    assert "Boardview" in result
    assert len(result) == len(set(result))


# --- burnwright (#572) ------------------------------------------------------


def _burnwright() -> KnownTool:
    return next(t for t in KNOWN_TOOLS if t.name == "burnwright")


def test_burnwright_is_a_programmer_on_every_platform() -> None:
    tool = _burnwright()
    assert tool.category == "Programmer"
    assert set(tool.platforms) == {LINUX, MACOS, WINDOWS}
    assert not tool.terminal  # a window of its own, not a terminal tool


def test_burnwright_found_on_path_on_linux() -> None:
    """The .deb puts ``burnwright`` on PATH. (An AppImage is found only if renamed onto PATH.)"""
    result = detect_tool(
        _burnwright(), which=_which({"burnwright": "/usr/bin/burnwright"}), platform=LINUX
    )
    assert result.command == "burnwright"
    assert result.path == "/usr/bin/burnwright"


def test_burnwright_found_as_an_app_on_macos() -> None:
    asked: list[str] = []
    result = detect_tool(
        _burnwright(),
        which=_which({}),
        macos_app_finder=lambda app: asked.append(app) or f"/Applications/{app}.app",
        platform=MACOS,
    )
    assert asked == ["burnwright"]
    assert result.command == 'open -a "burnwright"'
    assert result.path == "/Applications/burnwright.app"


def test_burnwright_found_in_its_per_user_install_on_windows(tmp_path, monkeypatch) -> None:
    """Tauri's NSIS installer defaults to %LOCALAPPDATA%\\burnwright, not Program Files."""
    pf = tmp_path / "Program Files"
    pf.mkdir()
    local = tmp_path / "AppData" / "Local"
    (local / "burnwright").mkdir(parents=True)
    exe = local / "burnwright" / "burnwright.exe"
    exe.write_text("")
    monkeypatch.setenv("ProgramFiles", str(pf))
    monkeypatch.delenv("ProgramW6432", raising=False)
    monkeypatch.delenv("ProgramFiles(x86)", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(local))

    result = detect_tool(_burnwright(), which=_which({}), platform=WINDOWS)
    assert result.found
    assert result.path == str(exe)
    assert result.command == f'"{exe}"'


def test_windows_finder_prefers_program_files_to_local_app_data(tmp_path, monkeypatch) -> None:
    """A machine-wide install wins over a per-user one of the same tool."""
    pf = tmp_path / "Program Files"
    local = tmp_path / "Local"
    for root in (pf, local):
        (root / "burnwright").mkdir(parents=True)
        (root / "burnwright" / "burnwright.exe").write_text("")
    monkeypatch.setenv("ProgramFiles", str(pf))
    monkeypatch.delenv("ProgramW6432", raising=False)
    monkeypatch.delenv("ProgramFiles(x86)", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(local))

    found = _find_windows_install(("burnwright", "burnwright.exe"))
    assert found == str(pf / "burnwright" / "burnwright.exe")


def test_windows_roots_without_local_app_data(tmp_path, monkeypatch) -> None:
    """No LOCALAPPDATA set: only Program Files is searched."""
    pf = tmp_path / "Program Files"
    monkeypatch.setenv("ProgramFiles", str(pf))
    monkeypatch.delenv("ProgramW6432", raising=False)
    monkeypatch.delenv("ProgramFiles(x86)", raising=False)
    monkeypatch.delenv("LOCALAPPDATA", raising=False)

    assert _windows_program_files_roots() == [str(pf)]


def test_windows_roots_keep_program_files_defaults_beside_local_app_data(monkeypatch) -> None:
    """LOCALAPPDATA set but no Program Files variables: the defaults still come first."""
    for env in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)"):
        monkeypatch.delenv(env, raising=False)
    monkeypatch.setenv("LOCALAPPDATA", r"C:\Users\bench\AppData\Local")

    assert _windows_program_files_roots() == [
        r"C:\Program Files",
        r"C:\Program Files (x86)",
        r"C:\Users\bench\AppData\Local",
    ]


def test_minipro_offers_burnwright_as_a_gui() -> None:
    minipro = next(t for t in KNOWN_TOOLS if t.name == "minipro")
    assert "burnwright" in minipro.gui


def test_every_gui_alternative_is_in_the_catalog() -> None:
    names = {t.name for t in KNOWN_TOOLS}
    for tool in KNOWN_TOOLS:
        for gui in tool.gui:
            assert gui in names, f"{tool.name} offers {gui!r}, which the catalog doesn't know"


# --- Castwright Booth (#574) ------------------------------------------------


def _castwright() -> KnownTool:
    return next(t for t in KNOWN_TOOLS if t.name == "Castwright Booth")


def test_castwright_is_a_streaming_app_on_linux_and_macos_only() -> None:
    tool = _castwright()
    assert tool.category == "Streaming"
    assert "Streaming" in categories(KNOWN_TOOLS)
    assert set(tool.platforms) == {LINUX, MACOS}
    assert tool.windows_install is None
    assert not tool.terminal  # a window of its own, not a terminal tool


def test_castwright_found_on_path_on_linux() -> None:
    """The booth .deb installs /usr/bin/castwright-booth."""
    result = detect_tool(
        _castwright(),
        which=_which({"castwright-booth": "/usr/bin/castwright-booth"}),
        platform=LINUX,
    )
    assert result.command == "castwright-booth"
    assert result.path == "/usr/bin/castwright-booth"


def test_castwright_prefers_the_booth_command_to_the_old_desk_link() -> None:
    """The .deb keeps /usr/bin/castwright-desk as a link; run the real name."""
    result = detect_tool(
        _castwright(),
        which=_which(
            {
                "castwright-desk": "/usr/bin/castwright-desk",
                "castwright-booth": "/usr/bin/castwright-booth",
            }
        ),
        platform=LINUX,
    )
    assert result.command == "castwright-booth"


def test_castwright_found_by_the_old_desk_command() -> None:
    """The 0.1.0 .deb, and older builds from source, have only castwright-desk."""
    result = detect_tool(
        _castwright(),
        which=_which({"castwright-desk": "/usr/bin/castwright-desk"}),
        platform=LINUX,
    )
    assert result.command == "castwright-desk"
    assert result.path == "/usr/bin/castwright-desk"


def test_castwright_found_as_an_app_on_macos() -> None:
    asked: list[str] = []
    result = detect_tool(
        _castwright(),
        which=_which({}),
        macos_app_finder=lambda app: asked.append(app) or f"/Applications/{app}.app",
        platform=MACOS,
    )
    assert asked == ["Castwright Booth"]
    assert result.command == 'open -a "Castwright Booth"'
    # The launcher splits the command with shlex; the space must stay in one argument.
    assert shlex.split(result.command) == ["open", "-a", "Castwright Booth"]
    assert result.path == "/Applications/Castwright Booth.app"


def test_castwright_not_offered_on_windows() -> None:
    results = detect_tools(KNOWN_TOOLS, which=_which({}), platform=WINDOWS)
    assert "Castwright Booth" not in {d.tool.name for d in results}
    assert not detect_tool(
        _castwright(),
        which=_which({"castwright-booth": r"C:\bin\castwright-booth.exe"}),
        platform=WINDOWS,
    ).found
