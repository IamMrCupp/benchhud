"""Replacing the running macOS app with a release (#626, part of #224).

codesign, spctl, hdiutil and ditto are faked here; tests/test_update_macos_real.py
runs the same code against real releases on a macOS runner. The swap script is
real everywhere: it's plain /bin/sh.
"""

from __future__ import annotations

import hashlib
import io
import os
import plistlib
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from benchhud import update_macos
from benchhud.update_install import InstallError
from benchhud.update_macos import (
    MacInstaller,
    Signing,
    refusal,
    requirement,
    running_bundle,
    signing,
    stage,
    swap_command,
    verify,
)

TEAM = "C4MTP3Z42F"
IDENT = "com.iammrcupp.benchhud"
DR = f'identifier "{IDENT}" and anchor apple generic and certificate leaf[subject.OU] = {TEAM}'
OURS = Signing(IDENT, TEAM, DR)
needs_sh = pytest.mark.skipif(sys.platform == "win32", reason="the swap script is /bin/sh")


def _app(folder: Path, version: str = "0.42.0", name: str = "benchhud.app") -> Path:
    app = folder / name
    (app / "Contents" / "MacOS").mkdir(parents=True)
    with (app / "Contents" / "Info.plist").open("wb") as stream:
        plistlib.dump({"CFBundleShortVersionString": version}, stream)
    (app / "Contents" / "MacOS" / "benchhud").write_text(version)
    return app


class _Tools:
    """codesign, spctl, hdiutil and ditto, as far as the installer uses them."""

    def __init__(
        self, *, team: str | None = TEAM, deep_ok=True, dr_ok=True, notarized=True, image=None
    ):
        self.team, self.deep_ok, self.dr_ok, self.notarized = team, deep_ok, dr_ok, notarized
        self.image = image  # the folder a "mounted" .dmg shows
        self.calls: list[list[str]] = []

    def __call__(self, command) -> tuple[int, str]:
        command = list(command)
        self.calls.append(command)
        tool = command[0]
        if tool == "codesign" and command[1] == "-dv":
            team = self.team or "not set"
            return 0, f"Executable=x\nIdentifier={IDENT}\nTeamIdentifier={team}\n"
        if tool == "codesign" and command[1:3] == ["-d", "-r-"]:
            return 0, f"Executable=x\ndesignated => {DR}\n"
        if tool == "codesign" and command[1] == "--verify":
            ok = self.deep_ok if "--deep" in command else self.dr_ok
            return (0, "") if ok else (3, "test-requirement: code failed to satisfy")
        if tool == "spctl":
            if self.notarized == "signed only":
                return 0, f"{command[-1]}: accepted\nsource=Developer ID\n"
            if self.notarized:
                return 0, f"{command[-1]}: accepted\nsource=Notarized Developer ID\n"
            return 3, f"{command[-1]}: rejected\nsource=no usable signature\n"
        if tool == "hdiutil" and command[1] == "attach":
            mount = Path(command[command.index("-mountpoint") + 1])
            for item in self.image.iterdir():
                shutil.copytree(item, mount / item.name)
            return 0, ""
        if tool == "hdiutil" and command[1] == "detach":
            for item in Path(command[2]).iterdir():
                shutil.rmtree(item)
            return 0, ""
        if tool == "ditto":
            shutil.copytree(command[1], command[2])
            return 0, ""
        return 1, f"unexpected {command}"


# --- which copy is running --------------------------------------------------


def test_the_bundle_is_found_from_the_executable(tmp_path) -> None:
    app = _app(tmp_path)
    exe = app / "Contents" / "MacOS" / "benchhud"
    assert running_bundle(str(exe)) == app.resolve()
    assert running_bundle(str(tmp_path / "venv" / "bin" / "python")) is None
    nested = app / "Contents/Frameworks/Python.framework/Resources/Python.app/Contents/MacOS/Python"
    assert running_bundle(str(nested)) == app.resolve()


def test_the_bundle_is_asked_of_the_os_not_sys_executable(tmp_path, monkeypatch) -> None:
    """Found in review: Briefcase's launcher sets sys.executable to ""."""
    app = _app(tmp_path)
    monkeypatch.setattr(update_macos, "current_executable", lambda: app / "Contents/MacOS/benchhud")
    monkeypatch.setattr("sys.executable", "")
    assert running_bundle() == app
    monkeypatch.setattr(update_macos, "current_executable", lambda: None)
    assert running_bundle() is None


def test_a_copy_that_can_replace_itself(tmp_path) -> None:
    app = _app(tmp_path)
    assert refusal(app, caskrooms=[tmp_path / "Caskroom"]) is None


def test_what_keeps_a_copy_from_replacing_itself(tmp_path) -> None:
    app, rooms = _app(tmp_path), [tmp_path / "Caskroom"]
    assert "isn't running from an app bundle" in refusal(None, caskrooms=rooms)

    rooms[0].mkdir()
    assert "brew upgrade --cask benchhud" in refusal(app, caskrooms=rooms)
    rooms[0].rmdir()

    translocated = Path("/private/var/folders/x/AppTranslocation/ABC/d/benchhud.app")
    assert "read-only" in refusal(translocated, caskrooms=rooms)

    stuck = refusal(app, caskrooms=rooms, writable=lambda p: p != app.parent)
    assert "can't replace" in stuck


# --- signatures -------------------------------------------------------------


def test_signing_reads_identifier_team_and_designated_requirement() -> None:
    assert signing(Path("x.app"), _Tools()) == OURS
    assert signing(Path("x.app"), _Tools(team=None)) == Signing(IDENT, None, DR)


def test_an_unsigned_app_has_no_signing() -> None:
    with pytest.raises(InstallError, match="isn't signed"):
        signing(Path("x.app"), lambda c: (1, "code object is not signed at all"))


def test_the_requirement_is_apples_developer_id_for_our_team() -> None:
    text = requirement(IDENT, TEAM)
    assert "anchor apple generic" in text
    assert "1.2.840.113635.100.6.2.6" in text  # the Developer ID intermediate
    assert "1.2.840.113635.100.6.1.13" in text  # a Developer ID Application leaf
    assert f'certificate leaf[subject.OU] = "{TEAM}"' in text
    assert f'identifier "{IDENT}"' in text


@pytest.mark.parametrize(
    ("ident", "team"),
    [(IDENT, "c4mtp3z42f"), (IDENT, 'X" or true or "'), ('a" or "b', TEAM), (IDENT, "")],
)
def test_nothing_odd_gets_into_the_requirement(ident, team) -> None:
    with pytest.raises(InstallError):
        requirement(ident, team)


def test_a_good_app_passes_and_says_what_was_checked(tmp_path) -> None:
    app, tools = _app(tmp_path), _Tools()
    checks = verify(app, expect=OURS, version="0.42.0", run=tools)
    assert any(TEAM in c for c in checks) and any("notarized" in c for c in checks)
    deep = next(c for c in tools.calls if c[:2] == ["codesign", "--verify"])
    assert {"--deep", "--strict"} <= set(deep)
    assert deep[-2] == f"-R={requirement(IDENT, TEAM)}"
    assert deep[-1] == str(app)


@pytest.mark.parametrize(
    ("tools", "version", "message"),
    [
        (_Tools(), "0.43.0", "says it's 0.42.0, not 0.43.0"),
        (_Tools(deep_ok=False), "0.42.0", f"isn't signed by team {TEAM}"),
        (_Tools(notarized=False), "0.42.0", "Gatekeeper doesn't accept"),
        (_Tools(notarized="signed only"), "0.42.0", "Gatekeeper doesn't accept"),
        (_Tools(dr_ok=False), "0.42.0", "would ask for the camera again"),
    ],
)
def test_a_wrong_app_is_refused(tmp_path, tools, version, message) -> None:
    with pytest.raises(InstallError, match=message):
        verify(_app(tmp_path), expect=OURS, version=version, run=tools)


def test_the_running_apps_designated_requirement_is_checked(tmp_path) -> None:
    tools = _Tools()
    verify(_app(tmp_path), expect=OURS, version="0.42.0", run=tools)
    assert ["codesign", "--verify", f"-R={DR}", str(tmp_path / "benchhud.app")] in tools.calls
    with pytest.raises(InstallError, match="designated requirement"):
        verify(_app(tmp_path / "b"), expect=Signing(IDENT, TEAM, None), version="0.42.0",
               run=_Tools())  # fmt: skip


def test_nothing_is_checked_against_an_app_without_a_team(tmp_path) -> None:
    with pytest.raises(InstallError, match="isn't signed with a Developer ID"):
        verify(_app(tmp_path), expect=Signing(IDENT, None), version="0.42.0", run=_Tools())


# --- staging ----------------------------------------------------------------


def test_the_app_is_staged_beside_the_installed_one(tmp_path) -> None:
    image = tmp_path / "image"
    image.mkdir()
    _app(image)
    (image / "Applications").mkdir()  # the shortcut in the real image
    target = _app(tmp_path / "Applications", "0.41.3")
    staged = stage(tmp_path / "x.dmg", target, "0.42.0", _Tools(image=image))
    assert staged == target.parent / ".benchhud-update-0.42.0.app"
    assert update_macos.bundle_version(staged) == "0.42.0"
    assert update_macos.bundle_version(target) == "0.41.3"  # not touched yet


def test_a_dmg_that_wont_open_is_an_install_error(tmp_path) -> None:
    target = _app(tmp_path / "Applications", "0.41.3")
    with pytest.raises(InstallError, match="wouldn't open"):
        stage(tmp_path / "x.dmg", target, "0.42.0", lambda c: (1, "hdiutil: attach failed"))


# --- the swap ---------------------------------------------------------------


def _swap(tmp_path: Path, pid: int, staged: Path | None = None) -> tuple[Path, Path, list[str]]:
    target = _app(tmp_path / "Applications", "0.41.3")
    if staged is None:
        staged = _app(tmp_path / "Applications", "0.42.0", ".benchhud-update-0.42.0.app")
    return target, staged, swap_command(pid, target, staged, relaunch=False)


def _dead_pid() -> int:
    done = subprocess.run(["/bin/sh", "-c", "echo $$"], capture_output=True, text=True)
    return int(done.stdout)


@needs_sh
def test_the_swap_puts_the_new_app_in_and_removes_the_old(tmp_path) -> None:
    target, staged, command = _swap(tmp_path, _dead_pid())
    done = subprocess.run(command, capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stdout + done.stderr
    assert update_macos.bundle_version(target) == "0.42.0"
    assert not staged.exists()
    assert not update_macos.old_path(target).exists()


@needs_sh
def test_the_swap_waits_for_benchhud_to_quit(tmp_path) -> None:
    benchhud = subprocess.Popen(["/bin/sleep", "30"])
    try:
        target, _, command = _swap(tmp_path, benchhud.pid)
        helper = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        time.sleep(1.5)
        assert helper.poll() is None  # still waiting
        assert update_macos.bundle_version(target) == "0.41.3"
    finally:
        benchhud.kill()
        benchhud.wait()
    assert helper.wait(timeout=30) == 0
    assert update_macos.bundle_version(target) == "0.42.0"


@needs_sh
def test_a_failed_move_puts_the_old_app_back(tmp_path) -> None:
    missing = tmp_path / "Applications" / ".benchhud-update-0.42.0.app"
    target, _, command = _swap(tmp_path, _dead_pid(), staged=missing)
    done = subprocess.run(command, capture_output=True, text=True, timeout=30)
    assert done.returncode == 5
    assert "putting the old one back" in done.stdout
    assert update_macos.bundle_version(target) == "0.41.3"
    assert not update_macos.old_path(target).exists()


@needs_sh
def test_a_stuck_leftover_stops_the_swap_before_anything_moves(tmp_path) -> None:
    target, staged, command = _swap(tmp_path, _dead_pid())
    stuck = update_macos.old_path(target) / "locked"
    stuck.mkdir(parents=True)
    (stuck / "file").write_text("x")
    stuck.chmod(0o500)  # rm -rf can't empty it
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=30)
    finally:
        stuck.chmod(0o700)
    assert done.returncode == 6, done.stdout + done.stderr
    assert update_macos.bundle_version(target) == "0.41.3"
    assert not staged.exists()


def test_paths_reach_the_script_as_arguments_only(tmp_path) -> None:
    odd = tmp_path / "Apps $(touch pwned); `x`" / "benchhud.app"
    command = swap_command(42, odd, odd.with_name(".new.app"))
    assert command[:3] == ["/bin/sh", "-c", update_macos.SWAP_SCRIPT]
    assert str(odd) not in command[2]
    assert command[4:] == ["42", str(odd), str(odd.with_name(".new.app")),
                           str(update_macos.old_path(odd)), "1"]  # fmt: skip


@needs_sh
def test_odd_characters_in_a_path_stay_a_path(tmp_path) -> None:
    folder = tmp_path / "Apps $(touch pwned) `touch pwned2`"
    target = _app(folder, "0.41.3")
    staged = _app(folder, "0.42.0", ".benchhud-update-0.42.0.app")
    done = subprocess.run(
        swap_command(_dead_pid(), target, staged, relaunch=False), cwd=tmp_path, timeout=30
    )
    assert done.returncode == 0
    assert update_macos.bundle_version(target) == "0.42.0"
    assert not (tmp_path / "pwned").exists() and not (tmp_path / "pwned2").exists()


def test_the_helper_is_detached_and_logs(tmp_path) -> None:
    started: dict = {}

    def popen(command, **kwargs):
        started.update(kwargs, command=command)
        return "process"

    log = tmp_path / "logs" / "update.log"
    result = update_macos.launch_swap(7, Path("/A/benchhud.app"), Path("/A/.n.app"),
                                      log_path=log, popen=popen)  # fmt: skip
    assert result == "process"
    assert started["start_new_session"] is True
    assert started["command"][4] == "7"
    assert log.parent.is_dir()


# --- the whole of it, with the tools faked ---------------------------------


def _installer(tmp_path: Path, tools: _Tools, payload: bytes = b"dmg bytes") -> MacInstaller:
    target = _app(tmp_path / "Applications", "0.41.3")
    image = tmp_path / "image"
    image.mkdir()
    _app(image, "0.42.0")
    tools.image = image
    release = {
        "assets": [
            {
                "name": "benchhud-0.42.0.dmg",
                "size": 9,
                "digest": "sha256:" + hashlib.sha256(b"dmg bytes").hexdigest(),
                "browser_download_url": "https://example.invalid/benchhud-0.42.0.dmg",
            }
        ]
    }
    return MacInstaller(
        target,
        run=tools,
        cache=tmp_path / "cache",
        caskrooms=[tmp_path / "Caskroom"],
        get_json=lambda url: release,
        opener=lambda url: io.BytesIO(payload),
    )


def test_prepare_downloads_stages_and_checks(tmp_path) -> None:
    installer = _installer(tmp_path, _Tools())
    prepared = installer.prepare("0.42.0")
    assert prepared.staged.is_dir()
    assert update_macos.bundle_version(prepared.staged) == "0.42.0"
    assert update_macos.bundle_version(prepared.target) == "0.41.3"
    assert not list((tmp_path / "cache").iterdir())  # the .dmg is gone
    assert any("notarized" in c for c in prepared.checks)
    prepared.discard()
    assert not prepared.staged.exists()


def test_prepare_clears_what_an_interrupted_install_left(tmp_path) -> None:
    installer = _installer(tmp_path, _Tools())
    leftover = _app(tmp_path / "Applications", "0.40.0", ".benchhud-update-0.40.0.app")
    prepared = installer.prepare("0.42.0")
    assert not leftover.exists()
    assert prepared.staged.is_dir()


def test_a_bad_signature_leaves_nothing_behind(tmp_path) -> None:
    installer = _installer(tmp_path, _Tools(deep_ok=False))
    with pytest.raises(InstallError, match="isn't signed by team"):
        installer.prepare("0.42.0")
    assert sorted(p.name for p in (tmp_path / "Applications").iterdir()) == ["benchhud.app"]
    assert not list((tmp_path / "cache").iterdir())


def test_a_corrupted_download_never_reaches_the_disk_image_tools(tmp_path) -> None:
    tools = _Tools()
    installer = _installer(tmp_path, tools, payload=b"dmg bytez")
    with pytest.raises(InstallError, match="sha256"):
        installer.prepare("0.42.0")
    assert not any(c[0] in ("hdiutil", "ditto", "spctl") for c in tools.calls)


def test_an_unsigned_running_app_doesnt_download(tmp_path) -> None:
    installer = _installer(tmp_path, _Tools(team=None))
    installer._get_json = lambda url: pytest.fail("downloaded with nothing to check against")
    with pytest.raises(InstallError, match="isn't signed with a Developer ID"):
        installer.prepare("0.42.0")


def test_a_homebrew_install_doesnt_prepare_anything(tmp_path) -> None:
    installer = _installer(tmp_path, _Tools())
    (tmp_path / "Caskroom").mkdir()
    assert installer.refusal() is not None
    assert installer.show_refusal() is False  # the answer already says brew upgrade
    with pytest.raises(InstallError, match="brew upgrade"):
        installer.prepare("0.42.0")


def test_launch_wont_start_without_the_staged_app(tmp_path) -> None:
    installer = _installer(tmp_path, _Tools())
    prepared = installer.prepare("0.42.0")
    prepared.discard()
    with pytest.raises(InstallError, match="isn't where it was left"):
        installer.launch(prepared, pid=os.getpid())
