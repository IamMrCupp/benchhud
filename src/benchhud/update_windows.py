"""Install a newer benchhud on Windows from its release ``.msi`` (#627, part of #224).

The steps, each one able to stop the update:

1. Download the ``.msi`` and check it against GitHub's sha256
   (:mod:`benchhud.update_install`). The ``.msi`` isn't Authenticode signed
   yet, so that digest is the whole check for now.
2. Once the person says yes, a PowerShell helper waits for benchhud to quit,
   runs the installer for this user only (``ALLUSERS=2 MSIINSTALLPERUSER=1``,
   no administrator prompt), and starts benchhud again. The installer's
   ``MajorUpgrade`` removes the old version in the same go. It has to wait for
   the quit: the installer replaces files the running HUD has open.

Only a per-user install replaces itself. Briefcase's per-user location is
``%LOCALAPPDATA%\\Programs``; an install for all users would get a second,
per-user copy beside it, so that one is pointed at the ``.msi`` instead.
"""

from __future__ import annotations

import hashlib
import logging
import os
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from benchhud.update_install import InstallError, download, release_asset

log = logging.getLogger(__name__)


def _local_app_data() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")


#: Where downloads wait, and where the helper script and its log live.
CACHE = _local_app_data() / "benchhud" / "updates"

#: Runs after benchhud has quit. Everything it needs comes in as parameters,
#: never pasted into the script. Exit codes: 0 done, 3 benchhud didn't quit,
#: otherwise msiexec's own (3010 = done, a reboot is wanted).
HELPER_PS1 = r"""
param(
    [Parameter(Mandatory)][int]$BenchhudPid,
    [Parameter(Mandatory)][string]$Msi,
    [Parameter(Mandatory)][string]$Exe,
    [Parameter(Mandatory)][string]$MsiLog,
    [int]$Relaunch = 1
)
$ErrorActionPreference = 'Stop'
Write-Output "update helper: waiting for benchhud ($BenchhudPid) to quit"
$deadline = (Get-Date).AddMinutes(10)
while (Get-Process -Id $BenchhudPid -ErrorAction SilentlyContinue) {
    if ((Get-Date) -gt $deadline) {
        Write-Output "benchhud ($BenchhudPid) didn't quit within 10 minutes; nothing installed"
        Remove-Item -LiteralPath $Msi -Force -ErrorAction SilentlyContinue
        exit 3
    }
    Start-Sleep -Milliseconds 500
}
$arguments = @('/i', "`"$Msi`"", '/qb!', 'ALLUSERS=2', 'MSIINSTALLPERUSER=1', '/norestart',
               '/l*v', "`"$MsiLog`"")
$p = Start-Process -FilePath "$env:SystemRoot\System32\msiexec.exe" -ArgumentList $arguments `
    -Wait -PassThru
$code = $p.ExitCode
Remove-Item -LiteralPath $Msi -Force -ErrorAction SilentlyContinue
if ($code -eq 0 -or $code -eq 3010) {
    Write-Output "installed (msiexec $code)"
} else {
    Write-Output "msiexec exited with $code; see $MsiLog"
}
if ($Relaunch -eq 1 -and (Test-Path -LiteralPath $Exe)) { Start-Process -FilePath $Exe }
exit $code
"""


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def running_exe(executable: str | None = None) -> Path | None:
    """The installed ``benchhud.exe`` this process runs from, or None (a dev run).

    Briefcase's install keeps ``benchhud.exe`` at the top with the code under
    ``app\\benchhud``; the interpreter may report itself as the exe or as a file
    beside it.
    """
    path = Path(executable or sys.executable)
    for folder in (path.parent, *list(path.parents)[1:3]):
        exe = folder / "benchhud.exe"
        if exe.is_file() and (folder / "app" / "benchhud").is_dir():
            return exe
    return None


def per_user_root() -> Path:
    """Where Briefcase's MSI puts a per-user install."""
    return _local_app_data() / "Programs"


def refusal(exe: Path | None, *, root: Path | None = None) -> str | None:
    """Why this copy can't replace itself, or None when it can."""
    if exe is None:
        return "This benchhud isn't an installed copy. Use the .msi from the release page."
    root = root or per_user_root()
    try:
        exe.resolve().relative_to(root.resolve())
    except ValueError:
        return (
            "This benchhud is installed for all users, and replacing it needs an "
            "administrator. Run the .msi from the release page."
        )
    return None


@dataclass
class PreparedMsi:
    """A downloaded, checked ``.msi`` waiting to be run."""

    version: str
    msi: Path
    exe: Path
    sha256: str
    checks: list[str] = field(default_factory=list)

    def discard(self) -> None:
        self.msi.unlink(missing_ok=True)


def helper_command(
    script: Path, pid: int, msi: Path, exe: Path, msi_log: Path, *, relaunch: bool = True
) -> list[str]:
    """The helper's command line: paths go in as named parameters."""
    powershell = Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / (
        r"System32\WindowsPowerShell\v1.0\powershell.exe"
    )
    return [
        str(powershell),
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(script),
        "-BenchhudPid",
        str(pid),
        "-Msi",
        str(msi),
        "-Exe",
        str(exe),
        "-MsiLog",
        str(msi_log),
        "-Relaunch",
        "1" if relaunch else "0",
    ]


def launch_helper(
    prepared: PreparedMsi,
    pid: int,
    *,
    cache: Path = CACHE,
    relaunch: bool = True,
    popen: Callable[..., object] = subprocess.Popen,
) -> object:
    """Write the helper script and start it detached, so it outlives benchhud."""
    cache.mkdir(parents=True, exist_ok=True)
    script = cache / "install-update.ps1"
    script.write_text(HELPER_PS1, encoding="utf-8")
    command = helper_command(
        script, pid, prepared.msi, prepared.exe, cache / "msiexec.log", relaunch=relaunch
    )
    flags = 0
    if sys.platform == "win32":
        # A hidden console of its own, not DETACHED_PROCESS: powershell.exe with
        # no console at all exits 0 without running the script (seen in CI).
        flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    with (cache / "update.log").open("a") as out:
        return popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=subprocess.STDOUT,
            creationflags=flags,
            close_fds=True,
        )


class WindowsInstaller:
    """Installs a release over the running per-user install. Steps injectable for tests."""

    suffix = ".msi"

    def __init__(
        self,
        exe: Path | None = None,
        *,
        root: Path | None = None,
        cache: Path = CACHE,
        get_json: Callable[[str], dict] | None = None,
        opener: Callable[[str], object] | None = None,
        popen: Callable[..., object] = subprocess.Popen,
    ) -> None:
        self.exe = exe if exe is not None else running_exe()
        self._root = root
        self._cache = cache
        self._get_json = get_json
        self._opener = opener
        self._popen = popen

    def refusal(self) -> str | None:
        return refusal(self.exe, root=self._root)

    def show_refusal(self) -> bool:
        return True

    def prepare(
        self,
        version: str,
        *,
        progress: Callable[[int, int], None] | None = None,
        cancelled: Callable[[], bool] | None = None,
    ) -> PreparedMsi:
        """Download and check ``version``'s ``.msi``. Blocks; run it off the GUI thread."""
        reason = self.refusal()
        if reason is not None:
            raise InstallError(reason)
        assert self.exe is not None  # refusal() said so
        asset = release_asset(version, self.suffix, get_json=self._get_json)
        msi = download(
            asset, self._cache, progress=progress, cancelled=cancelled, opener=self._opener
        )
        checks = [
            "matches GitHub's sha256",
            "installs for this user only, no administrator needed",
            f"version {version}",
        ]
        log.info("update %s downloaded to %s", version, msi)
        return PreparedMsi(version, msi, self.exe, asset.sha256, checks)

    def launch(self, prepared: PreparedMsi, pid: int | None = None) -> None:
        """Start the helper; the install runs once this process has exited."""
        if not prepared.msi.is_file():
            raise InstallError("the checked installer isn't where it was left; nothing installed")
        # It waited in a folder this user can write to: hash it again just before.
        if _sha256(prepared.msi) != prepared.sha256:
            prepared.discard()
            raise InstallError("the installer changed since it was checked; nothing installed")
        launch_helper(prepared, pid or os.getpid(), cache=self._cache, popen=self._popen)
