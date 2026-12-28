"""The Windows update against real releases, on a Windows runner (#627).

Skipped unless ``BENCHHUD_REQUIRE_WINDOWS_UPDATE=1`` (the ``windows-update``
CI job sets it). The previous release's ``.msi`` is installed for this user
only; then the latest release's ``.msi`` is downloaded, checked against
GitHub's sha256 and run by the real PowerShell helper, the way the app does it
after it quits. The installed copy has to come out as the latest version, still
a per-user install.

``GITHUB_TOKEN`` is used for the REST API calls when it's set: runners share
addresses, so the unauthenticated 60 an hour can be gone before this starts.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

from benchhud import update_install, update_windows
from benchhud.update_install import InstallError
from benchhud.update_windows import WindowsInstaller
from benchhud.updates import version_key

pytestmark = pytest.mark.skipif(
    os.environ.get("BENCHHUD_REQUIRE_WINDOWS_UPDATE") != "1" or sys.platform != "win32",
    reason="real releases on a Windows runner only (BENCHHUD_REQUIRE_WINDOWS_UPDATE=1)",
)

UNINSTALL = r"Software\Microsoft\Windows\CurrentVersion\Uninstall"


def _token() -> str | None:
    return os.environ.get("GITHUB_TOKEN") or None


def _get_json(url: str) -> dict:
    return update_install._get_json(url, token=_token())


def _releases() -> list[tuple[str, dict]]:
    """Published releases carrying a .msi, newest first."""
    listed = update_install._get_json(f"{update_install.REPO_API}/releases?per_page=20", _token())
    found = []
    for release in listed:
        version = str(release.get("tag_name", "")).removeprefix("v")
        msi = update_install.asset_name(version, ".msi")
        if release.get("draft") or release.get("prerelease"):
            continue
        if version_key(version) and any(a.get("name") == msi for a in release["assets"]):
            found.append((version, release))
    return sorted(found, key=lambda r: version_key(r[0]), reverse=True)


#: Windows Installer's install contexts (MSIINSTALLCONTEXT).
PER_USER, FOR_ALL_USERS = 2, 4

_PRODUCTS_PS1 = r"""
$installer = New-Object -ComObject WindowsInstaller.Installer
$products = $installer.GetType().InvokeMember(
    'ProductsEx', 'GetProperty', $null, $installer, @('', '', 7))
foreach ($p in $products) {
    $name = $p.GetType().InvokeMember('InstallProperty', 'GetProperty', $null, $p, @('ProductName'))
    if ($name -eq 'benchhud') {
        $ver = $p.GetType().InvokeMember(
            'InstallProperty', 'GetProperty', $null, $p, @('VersionString'))
        $ctx = $p.GetType().InvokeMember('Context', 'GetProperty', $null, $p, $null)
        Write-Output "$ctx $ver"
    }
}
"""


def _installed() -> list[tuple[int, str]]:
    """Every benchhud Windows Installer knows: (install context, version)."""
    done = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _PRODUCTS_PS1],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    found = []
    for line in done.stdout.split("\n"):
        if line.strip():
            context, version = line.split()
            found.append((int(context), version))
    print("Windows Installer lists:", found, "| uninstall keys:", _uninstall_entries())
    return sorted(found)


def _uninstall_entries() -> list[str]:
    """Add/Remove Programs entries naming benchhud, every hive and view (for the log)."""
    import winreg

    seen = []
    for hive, label in ((winreg.HKEY_CURRENT_USER, "HKCU"), (winreg.HKEY_LOCAL_MACHINE, "HKLM")):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                root = winreg.OpenKey(hive, UNINSTALL, 0, winreg.KEY_READ | view)
            except OSError:
                continue
            with root:
                for i in range(winreg.QueryInfoKey(root)[0]):
                    with winreg.OpenKey(root, winreg.EnumKey(root, i)) as key:
                        try:
                            name = str(winreg.QueryValueEx(key, "DisplayName")[0])
                        except OSError:
                            continue
                        if "benchhud" in name.lower():
                            seen.append(f"{label}:{name}")
    return seen


def _code_version(exe: Path) -> str:
    """The ``__version__`` the installed code carries."""
    text = (exe.parent / "app" / "benchhud" / "__init__.py").read_text(encoding="utf-8")
    return re.search(r'__version__\s*=\s*"([^"]+)"', text).group(1)


def _tail(path: Path, size: int = 4000) -> str:
    """The end of a log; msiexec writes UTF-16 or ANSI depending on how it's asked."""
    if not path.exists():
        return f"(no {path.name})"
    data = path.read_bytes()
    text = (
        data.decode("utf-16", "replace")
        if data[:2] == b"\xff\xfe"
        else data.decode("utf-8", "replace")
    )
    return text[-size:]


def _gone_pid() -> int:
    process = subprocess.Popen([sys.executable, "-c", "pass"])
    process.wait()
    return process.pid


@pytest.fixture(scope="module")
def installed(tmp_path_factory) -> tuple[Path, str, str]:
    """The previous release installed for this user: (benchhud.exe, its version, latest)."""
    releases = _releases()
    assert len(releases) >= 2, "need two releases with a .msi"
    (latest, _), (previous, release) = releases[0], releases[1]
    root = tmp_path_factory.mktemp("update")
    asset = update_install.find_asset(release, update_install.asset_name(previous, ".msi"))
    msi = update_install.download(asset, root / "download")
    log = root / "install-previous.log"
    done = subprocess.run(
        ["msiexec.exe", "/i", str(msi), "/qn", "ALLUSERS=2", "MSIINSTALLPERUSER=1",
         "/norestart", "/l*v", str(log)],
        timeout=900,
    )  # fmt: skip
    assert done.returncode in (0, 3010), _tail(log)

    # Briefcase may nest it under the author's name (use_full_install_path), so look
    # one and two folders down, where it puts it either way.
    def look(root: Path) -> list[Path]:
        return sorted([*root.glob("*/benchhud.exe"), *root.glob("*/*/benchhud.exe")])

    found = look(update_windows.per_user_root())
    machine = [p for key in ("PROGRAMFILES", "PROGRAMFILES(X86)") if os.environ.get(key)
               for p in look(Path(os.environ[key]))]  # fmt: skip
    print("per-user:", found, "for all users:", machine)
    assert len(found) == 1, f"no single per-user install under {update_windows.per_user_root()}"
    assert machine == [], "the previous release went in for all users"
    exe = found[0]
    assert update_windows.running_exe(str(exe)) == exe
    assert _code_version(exe) == previous
    assert _installed() == [(PER_USER, previous)]
    return exe, previous, latest


def test_a_per_user_install_can_replace_itself(installed) -> None:
    exe, _, _ = installed
    assert WindowsInstaller(exe).refusal() is None


def test_the_helper_waits_for_benchhud_to_quit(installed, tmp_path) -> None:
    exe, previous, _ = installed
    # The installed benchhud itself: the helper only waits on a process running $Exe.
    config = tmp_path / "benchhud.toml"
    config.write_text('[panels.scope]\nenabled = false\ndevice = ""\n')
    env = dict(os.environ, BENCHHUD_CONFIG=str(config), QT_QPA_PLATFORM="offscreen")
    benchhud = subprocess.Popen([str(exe)], env=env)
    time.sleep(10)
    assert benchhud.poll() is None, "the installed benchhud didn't stay up"
    prepared = update_windows.PreparedMsi(previous, tmp_path / "missing.msi", exe, "0" * 64)
    helper = update_windows.launch_helper(
        prepared, benchhud.pid, cache=tmp_path / "cache", interactive=False
    )
    try:
        time.sleep(4)
        assert helper.poll() is None, (tmp_path / "cache" / "update.log").read_text()
        assert _code_version(exe) == previous
    finally:
        # The whole tree, so nothing is left running from the install folder.
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(benchhud.pid)], check=False)
        benchhud.wait()
    code = helper.wait(timeout=300)
    assert code not in (0, 3010)  # msiexec had no .msi to run once it stopped waiting
    assert _code_version(exe) == previous
    log = (tmp_path / "cache" / "update.log").read_text()
    assert "waiting for benchhud" in log and "the installer stopped with" in log, log


def test_the_latest_release_replaces_the_previous_one(installed, tmp_path) -> None:
    exe, previous, latest = installed
    cache = tmp_path / "cache"
    installer = WindowsInstaller(exe, cache=cache, get_json=_get_json)
    prepared = installer.prepare(latest)
    print("checked:", "; ".join(prepared.checks))
    assert _code_version(exe) == previous  # nothing replaced yet

    # benchhud has already quit by the time the helper runs: give it a pid that's gone.
    # Through the installer, as the app does it, so the hash is checked again first.
    helper = installer.launch(prepared, _gone_pid(), interactive=False)
    code = helper.wait(timeout=900)
    log = (cache / "update.log").read_text()
    assert code in (0, 3010), log + _tail(cache / "msiexec.log")

    assert _code_version(exe) == latest
    assert _installed() == [(PER_USER, latest)]  # the old one went, and it's still per user
    assert not prepared.msi.exists()


def test_a_corrupted_download_is_refused(installed, tmp_path) -> None:
    _, _, latest = installed
    release = _get_json(f"{update_install.REPO_API}/releases/tags/v{latest}")
    asset = update_install.find_asset(release, update_install.asset_name(latest, ".msi"))
    wrong = asset.sha256[:-1] + ("0" if asset.sha256[-1] != "0" else "1")
    bad = update_install.ReleaseAsset(asset.name, asset.url, asset.size, wrong)
    with pytest.raises(InstallError, match="doesn't match GitHub's sha256"):
        update_install.download(bad, tmp_path)
    assert list(tmp_path.iterdir()) == []
