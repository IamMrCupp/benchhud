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

import contextlib
import hashlib
import logging
import os
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from benchhud.update_install import InstallError, current_executable, download, release_asset

log = logging.getLogger(__name__)


def _local_app_data() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")


#: Where downloads wait, and where the helper script and its log live.
CACHE = _local_app_data() / "benchhud" / "updates"

#: Runs after benchhud has quit. Everything it needs comes in as parameters,
#: never pasted into the script. Exit codes: 0 done, 3 benchhud didn't quit,
#: 4 something else still runs from the install, otherwise msiexec's own.
#: ``-Interactive 0`` (CI) runs msiexec with no UI, never relaunches and never
#: shows a message box, so nothing can sit waiting for a click.
HELPER_PS1 = r"""
param(
    [Parameter(Mandatory)][int]$BenchhudPid,
    [Parameter(Mandatory)][string]$Msi,
    [Parameter(Mandatory)][string]$Exe,
    [Parameter(Mandatory)][string]$MsiLog,
    [int]$Interactive = 1
)
$ErrorActionPreference = 'Stop'
$code = 1
$relaunch = $Interactive -eq 1
$message = $null

function Tell([string]$text) {
    Write-Output $text
    if ($Interactive -ne 1) { return }
    try {
        # On top of the desktop: benchhud has gone, so nothing else owns the box.
        Add-Type -AssemblyName PresentationFramework
        [void][System.Windows.MessageBox]::Show($text, 'benchhud update', 'OK', 'Information',
            'OK', 'DefaultDesktopOnly')
    } catch {
        Write-Output "couldn't show that: $($_.Exception.Message)"
    }
}

function Install {
    $ui = if ($Interactive -eq 1) { '/qb!' } else { '/qn' }
    $arguments = @('/i', "`"$Msi`"", $ui, 'ALLUSERS=2', 'MSIINSTALLPERUSER=1',
                   '/norestart', '/l*v', "`"$MsiLog`"")
    $run = Start-Process -FilePath "$env:SystemRoot\System32\msiexec.exe" `
        -ArgumentList $arguments -Wait -PassThru
    return $run.ExitCode
}

try {
    Write-Output "update helper: waiting for benchhud ($BenchhudPid) to quit"
    # One handle, taken now: a reused process id can't fool WaitForExit.
    $p = Get-Process -Id $BenchhudPid -ErrorAction SilentlyContinue
    if ($p) {
        # Already gone and the id handed to something else: don't wait on that.
        $path = $null
        try { $path = $p.Path } catch { }
        if (-not $path -or -not [string]::Equals($path, $Exe, 'OrdinalIgnoreCase')) { $p = $null }
    }
    $quit = (-not $p) -or $p.WaitForExit(600000)
    # Anything else still running from the install would leave files in use.
    $folder = (Split-Path -Parent $Exe) + '\'
    $deadline = (Get-Date).AddMinutes(2)
    $busy = $quit
    while ($busy) {
        $running = @(Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath -and
            $_.ExecutablePath.StartsWith($folder, [StringComparison]::OrdinalIgnoreCase) })
        $busy = $running.Count -gt 0
        if ($busy -and (Get-Date) -gt $deadline) { break }
        if ($busy) { Start-Sleep -Milliseconds 500 }
    }
    if (-not $quit) {
        $code = 3
        $relaunch = $false  # it's still running
        Write-Output "benchhud ($BenchhudPid) didn't quit within 10 minutes; nothing installed"
    } elseif ($busy) {
        $code = 4
        $message = "benchhud wasn't updated: something is still running from $folder"
    } else {
        $code = Install
        if ($code -eq 0) {
            Write-Output "installed (msiexec 0)"
        } elseif ($code -eq 3010) {
            # Some files only change at the next restart: don't start a mix of old and new.
            $relaunch = $false
            $message = ("benchhud is updated, but Windows needs a restart to finish. " +
                        "Restart, then open benchhud.")
        } else {
            $message = ("benchhud wasn't updated (the installer stopped with $code). " +
                        "The old version is still installed. Details: $MsiLog")
        }
    }
} catch {
    $message = "benchhud wasn't updated: $($_.Exception.Message)"
} finally {
    Remove-Item -LiteralPath $Msi -Force -ErrorAction SilentlyContinue
    # benchhud first, then the message: a message that can't be shown mustn't
    # leave nobody running.
    if ($relaunch -and (Test-Path -LiteralPath $Exe)) { Start-Process -FilePath $Exe }
    if ($message) { Tell $message }
}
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
    path = Path(executable) if executable else current_executable()
    if path is None:
        return None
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
            "This benchhud isn't a per-user install from the .msi (it may be installed for "
            "all users, which needs an administrator). Run the .msi from the release page."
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
        with contextlib.suppress(OSError):  # antivirus may still hold it
            self.msi.unlink(missing_ok=True)


def helper_command(
    script: Path, pid: int, msi: Path, exe: Path, msi_log: Path, *, interactive: bool = True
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
        "-Interactive",
        "1" if interactive else "0",
    ]


def launch_helper(
    prepared: PreparedMsi,
    pid: int,
    *,
    cache: Path = CACHE,
    interactive: bool = True,
    popen: Callable[..., object] = subprocess.Popen,
) -> object:
    """Write the helper script and start it detached, so it outlives benchhud."""
    cache.mkdir(parents=True, exist_ok=True)
    script = cache / "install-update.ps1"
    script.write_text(HELPER_PS1, encoding="utf-8")
    command = helper_command(
        script, pid, prepared.msi, prepared.exe, cache / "msiexec.log", interactive=interactive
    )
    with (cache / "update.log").open("w") as out:
        options = {
            "stdin": subprocess.DEVNULL,
            "stdout": out,
            "stderr": subprocess.STDOUT,
            "cwd": str(cache),  # not the install folder it's about to replace
            "close_fds": True,
        }
        if sys.platform != "win32":
            return popen(command, **options)
        # A hidden console of its own, not DETACHED_PROCESS: powershell.exe with
        # no console at all exits 0 without running the script (seen in CI).
        flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
        try:
            # Out of benchhud's job object, if a launcher put it in one that's
            # killed when benchhud exits.
            return popen(command, creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB,
                         **options)  # fmt: skip
        except OSError:
            return popen(command, creationflags=flags, **options)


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
            f"the .msi from the {version} release, matching GitHub's sha256",
            "installs for this user only",
        ]
        log.info("update %s downloaded to %s", version, msi)
        return PreparedMsi(version, msi, self.exe, asset.sha256, checks)

    def launch(
        self, prepared: PreparedMsi, pid: int | None = None, *, interactive: bool = True
    ) -> object:
        """Start the helper; the install runs once this process has exited."""
        if not prepared.msi.is_file():
            raise InstallError("the checked installer isn't where it was left; nothing installed")
        # It waited in a folder this user can write to: hash it again just before.
        if _sha256(prepared.msi) != prepared.sha256:
            prepared.discard()
            raise InstallError("the installer changed since it was checked; nothing installed")
        return launch_helper(
            prepared, pid or os.getpid(), cache=self._cache, interactive=interactive,
            popen=self._popen,
        )  # fmt: skip
