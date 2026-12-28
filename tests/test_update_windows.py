"""Installing a release over the running Windows app (#627, part of #224).

msiexec and PowerShell are faked here; tests/test_update_windows_real.py runs
the same code against real releases on a Windows runner.
"""

from __future__ import annotations

import hashlib
import io
from pathlib import Path

import pytest

from benchhud import update_windows
from benchhud.update_install import InstallError
from benchhud.update_windows import (
    HELPER_PS1,
    WindowsInstaller,
    helper_command,
    refusal,
    running_exe,
)

PAYLOAD = b"not really an msi " * 1000


def _install(root: Path) -> Path:
    """A per-user install the way Briefcase's MSI lays it out."""
    folder = root / "Programs" / "benchhud"
    (folder / "app" / "benchhud").mkdir(parents=True)
    exe = folder / "benchhud.exe"
    exe.write_bytes(b"MZ")
    return exe


def _installer(tmp_path: Path, payload: bytes = PAYLOAD, **kwargs) -> WindowsInstaller:
    exe = _install(tmp_path)
    release = {
        "assets": [
            {
                "name": "benchhud-0.42.0.msi",
                "size": len(PAYLOAD),
                "digest": "sha256:" + hashlib.sha256(PAYLOAD).hexdigest(),
                "browser_download_url": "https://example.invalid/benchhud-0.42.0.msi",
            }
        ]
    }
    return WindowsInstaller(
        exe,
        root=tmp_path / "Programs",
        cache=tmp_path / "cache",
        get_json=lambda url: release,
        opener=lambda url: io.BytesIO(payload),
        **kwargs,
    )


# --- which copy is running ---------------------------------------------------


def test_the_installed_exe_is_found(tmp_path) -> None:
    exe = _install(tmp_path)
    assert running_exe(str(exe)) == exe
    assert running_exe(str(exe.parent / "python313.dll")) == exe  # an interpreter beside it
    assert running_exe(str(tmp_path / "venv" / "Scripts" / "python.exe")) is None


def test_a_dev_venv_with_a_benchhud_script_isnt_an_install(tmp_path) -> None:
    scripts = tmp_path / "venv" / "Scripts"
    scripts.mkdir(parents=True)
    (scripts / "benchhud.exe").write_bytes(b"MZ")  # uv's entry point, no app\\benchhud
    assert running_exe(str(scripts / "python.exe")) is None


def test_only_a_per_user_install_replaces_itself(tmp_path) -> None:
    exe = _install(tmp_path)
    assert refusal(exe, root=tmp_path / "Programs") is None
    machine = tmp_path / "Program Files" / "benchhud" / "benchhud.exe"
    assert "installed for all users" in refusal(machine, root=tmp_path / "Programs")
    assert "isn't an installed copy" in refusal(None, root=tmp_path / "Programs")


# --- download and check ------------------------------------------------------


def test_prepare_downloads_and_checks(tmp_path) -> None:
    prepared = _installer(tmp_path).prepare("0.42.0")
    assert prepared.msi.read_bytes() == PAYLOAD
    assert prepared.version == "0.42.0"
    assert any("sha256" in c for c in prepared.checks)
    assert any("this user only" in c for c in prepared.checks)
    prepared.discard()
    assert not prepared.msi.exists()


def test_a_corrupted_download_is_refused(tmp_path) -> None:
    installer = _installer(tmp_path, payload=PAYLOAD[:-1] + b"X")
    with pytest.raises(InstallError, match="sha256"):
        installer.prepare("0.42.0")
    assert not list((tmp_path / "cache").iterdir())


def test_an_install_for_all_users_doesnt_download(tmp_path) -> None:
    installer = _installer(tmp_path)
    installer.exe = tmp_path / "Program Files" / "benchhud" / "benchhud.exe"
    installer._get_json = lambda url: pytest.fail("downloaded for an install it can't replace")
    with pytest.raises(InstallError, match="administrator"):
        installer.prepare("0.42.0")


# --- the helper --------------------------------------------------------------


def test_the_helper_gets_its_paths_as_parameters(tmp_path) -> None:
    odd = tmp_path / "it's $(here); `x`"
    command = helper_command(
        odd / "h.ps1", 42, odd / "b.msi", odd / "benchhud.exe", odd / "m.log", interactive=False
    )
    assert command[1:7] == ["-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                            "-File", str(odd / "h.ps1")]  # fmt: skip
    assert command[7:] == ["-BenchhudPid", "42", "-Msi", str(odd / "b.msi"),
                           "-Exe", str(odd / "benchhud.exe"), "-MsiLog", str(odd / "m.log"),
                           "-Interactive", "0"]  # fmt: skip


def test_the_helper_installs_for_this_user_and_waits_first() -> None:
    script = HELPER_PS1
    assert "ALLUSERS=2" in script and "MSIINSTALLPERUSER=1" in script
    assert script.index("WaitForExit(") < script.index("$code = Install")
    assert script.index("Win32_Process") < script.index("$code = Install")
    assert "/norestart" in script
    assert "'/qb!'" in script and "'/qn'" in script  # no UI to wait on when not interactive


def test_the_helper_always_cleans_up_and_brings_benchhud_back() -> None:
    script = HELPER_PS1
    body, cleanup = script.split("} finally {")
    assert "exit" not in body.split("try {", 1)[1]  # nothing skips the finally
    assert "Remove-Item -LiteralPath $Msi" in cleanup
    assert cleanup.index("Start-Process -FilePath $Exe") < cleanup.index("Tell $message")
    tell = script[script.index("function Tell") : script.index("function Install")]
    assert "try {" in tell and "catch" in tell  # a box that fails can't end the script


def test_the_helper_only_waits_on_benchhud_itself() -> None:
    script = HELPER_PS1
    wait = script[script.index("Get-Process -Id $BenchhudPid") : script.index("WaitForExit(")]
    assert "$p.Path" in wait and "$Exe" in wait and "$p = $null" in wait


def test_a_restart_pending_install_isnt_relaunched() -> None:
    script = HELPER_PS1
    pending = script[script.index("($code -eq 3010)") :]
    assert pending.index("$relaunch = $false") < pending.index("} else {")


def test_launch_writes_the_script_and_starts_it_detached(tmp_path) -> None:
    started: dict = {}

    def popen(command, **kwargs):
        started.update(kwargs, command=command)
        return "process"

    installer = _installer(tmp_path, popen=popen)
    prepared = installer.prepare("0.42.0")
    installer.launch(prepared, pid=1234)
    script = tmp_path / "cache" / "install-update.ps1"
    assert script.read_text(encoding="utf-8") == HELPER_PS1
    assert started["command"][6] == str(script)
    assert started["command"][8] == "1234"
    assert started["command"][10] == str(prepared.msi)
    assert started["command"][-2:] == ["-Interactive", "1"]
    assert started["cwd"] == str(tmp_path / "cache")  # not the folder being replaced
    assert (tmp_path / "cache" / "update.log").exists()


def test_a_discard_that_cant_delete_doesnt_raise(tmp_path, monkeypatch) -> None:
    prepared = _installer(tmp_path).prepare("0.42.0")

    def held(*args, **kwargs):
        raise PermissionError("in use")

    monkeypatch.setattr(Path, "unlink", held)
    prepared.discard()  # antivirus holding it mustn't take the quit down


def test_the_running_exe_is_asked_of_the_os_not_sys_executable(tmp_path, monkeypatch) -> None:
    exe = _install(tmp_path)
    monkeypatch.setattr(update_windows, "current_executable", lambda: exe)
    monkeypatch.setattr("sys.executable", "")  # what Briefcase's launcher leaves
    assert running_exe() == exe


def test_an_installer_changed_after_its_check_isnt_run(tmp_path) -> None:
    installer = _installer(tmp_path, popen=lambda *a, **k: pytest.fail("ran a changed .msi"))
    prepared = installer.prepare("0.42.0")
    prepared.msi.write_bytes(b"swapped while the dialog was open")
    with pytest.raises(InstallError, match="changed since it was checked"):
        installer.launch(prepared, pid=1)
    assert not prepared.msi.exists()


def test_launch_wont_start_without_the_installer(tmp_path) -> None:
    installer = _installer(tmp_path, popen=lambda *a, **k: pytest.fail("started"))
    prepared = installer.prepare("0.42.0")
    prepared.discard()
    with pytest.raises(InstallError, match="isn't where it was left"):
        installer.launch(prepared, pid=1)
