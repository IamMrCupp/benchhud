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


def _installed_versions(hive) -> list[str]:
    """DisplayVersion of every benchhud in a hive's Add/Remove Programs list."""
    import winreg

    versions = []
    try:
        root = winreg.OpenKey(hive, UNINSTALL)
    except OSError:
        return versions
    with root:
        for i in range(winreg.QueryInfoKey(root)[0]):
            with winreg.OpenKey(root, winreg.EnumKey(root, i)) as key:
                try:
                    name = winreg.QueryValueEx(key, "DisplayName")[0]
                except OSError:
                    continue
                if str(name).lower() == "benchhud":
                    versions.append(str(winreg.QueryValueEx(key, "DisplayVersion")[0]))
    return versions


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
    import winreg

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
    assert _installed_versions(winreg.HKEY_CURRENT_USER) == [previous]
    return exe, previous, latest


def test_a_per_user_install_can_replace_itself(installed) -> None:
    exe, _, _ = installed
    assert WindowsInstaller(exe).refusal() is None


def test_the_helper_waits_for_benchhud_to_quit(installed, tmp_path) -> None:
    exe, previous, _ = installed
    benchhud = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    prepared = update_windows.PreparedMsi(previous, tmp_path / "missing.msi", exe, "0" * 64)
    helper = update_windows.launch_helper(
        prepared, benchhud.pid, cache=tmp_path / "cache", relaunch=False
    )
    try:
        time.sleep(4)
        assert helper.poll() is None, (tmp_path / "cache" / "update.log").read_text()
        assert _code_version(exe) == previous
    finally:
        benchhud.kill()
        benchhud.wait()
    code = helper.wait(timeout=300)
    assert code not in (0, 3010)  # msiexec had no .msi to run once it stopped waiting
    assert _code_version(exe) == previous
    assert "msiexec exited with" in (tmp_path / "cache" / "update.log").read_text()


def test_the_latest_release_replaces_the_previous_one(installed, tmp_path) -> None:
    import winreg

    exe, previous, latest = installed
    machine_before = _installed_versions(winreg.HKEY_LOCAL_MACHINE)
    cache = tmp_path / "cache"
    installer = WindowsInstaller(exe, cache=cache, get_json=_get_json)
    prepared = installer.prepare(latest)
    print("checked:", "; ".join(prepared.checks))
    assert _code_version(exe) == previous  # nothing replaced yet

    # benchhud has already quit by the time the helper runs: give it a pid that's gone.
    helper = update_windows.launch_helper(prepared, _gone_pid(), cache=cache, relaunch=False)
    code = helper.wait(timeout=900)
    log = (cache / "update.log").read_text()
    assert code in (0, 3010), log + _tail(cache / "msiexec.log")

    assert _code_version(exe) == latest
    assert _installed_versions(winreg.HKEY_CURRENT_USER) == [latest]  # the old one went
    assert _installed_versions(winreg.HKEY_LOCAL_MACHINE) == machine_before  # still per-user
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
