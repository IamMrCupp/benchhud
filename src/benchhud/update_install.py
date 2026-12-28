"""Download a release's installer and prove it's the one GitHub published (#224).

The platform steps (the macOS swap in :mod:`benchhud.update_macos`, the Windows
``.msi`` after it) share this part: find the release asset, download it, and
check its sha256 against the ``digest`` GitHub's REST API gives for that asset.
A file that doesn't match is deleted, never installed.

It also holds the rule from #224 that comes before any of that: benchhud only
replaces itself when it's safe to stop. Not while streaming or recording, and
not with the supply output on, because quitting drops the rail and that's a
powered board losing power mid-job. Whatever can't be confirmed counts as no.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import re
import sys
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from benchhud import __version__
from benchhud.updates import TIMEOUT_S, tls_context

REPO_API = "https://api.github.com/repos/IamMrCupp/benchhud"
#: How much is read between progress reports and cancel checks.
CHUNK = 1 << 20

_DIGEST = re.compile(r"^sha256:(?P<hex>[0-9a-f]{64})$")
_VERSION = re.compile(r"^[0-9]+(\.[0-9]+)*$")


class InstallError(Exception):
    """The update wasn't installed; the message says why, in a sentence."""


class InstallCancelled(InstallError):
    """The person cancelled it."""


class PreparedUpdate(Protocol):
    """A downloaded, checked installer, ready for :meth:`Installer.launch`."""

    version: str
    #: What was checked, one short line each, to show before the last yes.
    checks: list[str]

    def discard(self) -> None: ...


class Installer(Protocol):
    """One platform's way of replacing the running benchhud with a release."""

    #: The release asset's ending, e.g. ``.dmg``.
    suffix: str

    def refusal(self) -> str | None:
        """Why this copy can't replace itself, or None when it can."""

    def show_refusal(self) -> bool:
        """Whether :meth:`refusal` adds anything to the update answer's own advice."""

    def prepare(
        self,
        version: str,
        *,
        progress: Callable[[int, int], None] | None = None,
        cancelled: Callable[[], bool] | None = None,
    ) -> PreparedUpdate:
        """Download and check ``version``. Blocks; raises :class:`InstallError`."""

    def launch(self, prepared: PreparedUpdate) -> None:
        """Start the install; it finishes once this process has quit."""


def current_executable(platform: str | None = None) -> Path | None:
    """The file this process was started from, as the operating system knows it.

    Not ``sys.executable``: Briefcase's launchers set that to ``""``, or to a
    ``pythonw.exe`` beside the app, so it can't say which copy is running.
    Windows and macOS are asked directly; argv[0] is the fallback.
    """
    platform = platform or sys.platform
    found: str | None = None
    try:
        import ctypes

        if platform == "win32":
            buffer = ctypes.create_unicode_buffer(32768)
            if ctypes.windll.kernel32.GetModuleFileNameW(None, buffer, len(buffer)):
                found = buffer.value
        elif platform == "darwin":
            size = ctypes.c_uint32(4096)
            buffer = ctypes.create_string_buffer(size.value)
            libc = ctypes.CDLL(None)
            if libc._NSGetExecutablePath(buffer, ctypes.byref(size)) == 0:
                found = buffer.value.decode("utf-8", "surrogateescape")
    except (OSError, AttributeError, ValueError):
        found = None
    if not found:
        argv0 = (getattr(sys, "orig_argv", None) or sys.argv or [""])[0]
        found = argv0 or sys.executable or None
    if not found:
        return None
    try:
        return Path(found).resolve()
    except OSError:
        return Path(os.path.abspath(found))


def where_main(argv: list[str]) -> int:
    """``benchhud update where [--to FILE]``: which copy is running, and can it replace itself.

    JSON on stdout, or into FILE: the Windows app has no console to print to.
    CI runs it inside the packaged apps, where the answer can differ from a dev run.
    """
    installer = platform_installer()
    install = None
    if installer is not None:
        install = getattr(installer, "bundle", None) or getattr(installer, "exe", None)
    answer = {
        "executable": str(current_executable() or ""),
        "installer": type(installer).__name__ if installer is not None else None,
        "install": str(install) if install is not None else None,
        "refusal": installer.refusal() if installer is not None else "no installer here",
    }
    text = json.dumps(answer, indent=2)
    if len(argv) == 2 and argv[0] == "--to":
        Path(argv[1]).write_text(text + "\n", encoding="utf-8")
    elif argv:
        print("usage: benchhud update where [--to FILE]", file=sys.stderr)
        return 2
    else:
        print(text)
    return 0


def platform_installer(platform: str | None = None) -> Installer | None:
    """This platform's installer, or None where benchhud doesn't install itself.

    Linux stays on apt, which benchhud never runs (#224).
    """
    platform = platform or sys.platform
    if platform == "darwin":
        from benchhud.update_macos import MacInstaller

        return MacInstaller()
    if platform == "win32":
        from benchhud.update_windows import WindowsInstaller

        return WindowsInstaller()
    return None


@dataclass(frozen=True)
class ReleaseAsset:
    """One installer attached to a release, and what it should hash to."""

    name: str
    url: str
    size: int
    sha256: str


def asset_name(version: str, suffix: str) -> str:
    """``benchhud-0.41.3.dmg``: how release-assets names the macOS and Windows installers."""
    return f"benchhud-{version}{suffix}"


def _get_json(url: str, token: str | None = None) -> dict:
    """One REST API call. ``token`` only for CI, where runners share an address."""
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": f"benchhud/{__version__}",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=tls_context()))
    try:
        with opener.open(urllib.request.Request(url, headers=headers), timeout=TIMEOUT_S) as r:
            return json.load(r)
    except urllib.error.HTTPError as exc:
        if exc.code == 403 and exc.headers.get("x-ratelimit-remaining") == "0":
            raise InstallError(
                "GitHub's API limit for this address is used up for the hour; try again later"
            ) from exc
        raise InstallError(f"GitHub answered {exc.code} for the release") from exc
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise InstallError(f"couldn't read the release from GitHub ({exc})") from exc


def find_asset(release: dict, name: str) -> ReleaseAsset:
    """The asset called ``name`` in a release's JSON, with a usable sha256 digest."""
    for asset in release.get("assets") or []:
        if asset.get("name") != name:
            continue
        match = _DIGEST.match(str(asset.get("digest") or ""))
        if match is None:
            raise InstallError(f"GitHub gives no sha256 for {name}, so it can't be checked")
        url = str(asset.get("browser_download_url") or "")
        if not url.startswith("https://"):
            raise InstallError(f"{name} has no https download address")
        return ReleaseAsset(name, url, int(asset.get("size") or 0), match.group("hex"))
    raise InstallError(f"the release has no {name}")


def release_asset(
    version: str,
    suffix: str,
    *,
    get_json: Callable[[str], dict] | None = None,
) -> ReleaseAsset:
    """The installer for ``version`` (e.g. ``.dmg``), as GitHub lists it."""
    if not _VERSION.match(version):
        raise InstallError(f"{version!r} isn't a release version")
    release = (get_json or _get_json)(f"{REPO_API}/releases/tags/v{version}")
    return find_asset(release, asset_name(version, suffix))


def _open_download(url: str):
    opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=tls_context()))
    request = urllib.request.Request(url, headers={"User-Agent": f"benchhud/{__version__}"})
    return opener.open(request, timeout=60)


def download(
    asset: ReleaseAsset,
    folder: Path,
    *,
    progress: Callable[[int, int], None] | None = None,
    cancelled: Callable[[], bool] | None = None,
    opener: Callable[[str], object] | None = None,
) -> Path:
    """Download ``asset`` into ``folder`` and check it. Returns the checked file.

    The file is written under a ``.part`` name and only renamed once its size
    and sha256 match. Anything else, a cancel included, deletes it.
    """
    folder.mkdir(parents=True, exist_ok=True)
    final = folder / asset.name
    part = folder / f"{asset.name}.part"
    final.unlink(missing_ok=True)
    digest = hashlib.sha256()
    done = 0
    try:
        with (opener or _open_download)(asset.url) as response, part.open("wb") as out:
            while True:
                if cancelled is not None and cancelled():
                    raise InstallCancelled("cancelled")
                chunk = response.read(CHUNK)
                if not chunk:
                    break
                out.write(chunk)
                digest.update(chunk)
                done += len(chunk)
                if asset.size and done > asset.size:
                    raise InstallError(
                        f"{asset.name} is bigger than the {asset.size} bytes GitHub lists"
                    )
                if progress is not None:
                    progress(done, asset.size)
        if asset.size and done != asset.size:
            raise InstallError(f"{asset.name} came to {done} bytes, GitHub lists {asset.size}")
        if digest.hexdigest() != asset.sha256:
            raise InstallError(f"{asset.name} doesn't match GitHub's sha256; it was deleted")
        part.rename(final)
        return final
    except InstallError:
        part.unlink(missing_ok=True)
        raise
    except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
        part.unlink(missing_ok=True)
        raise InstallError(f"the download of {asset.name} failed ({exc!r})") from exc


# --- is it safe to stop the HUD? -------------------------------------------


@dataclass(frozen=True)
class SafetyState:
    """What benchhud could find out right before an update.

    Each is True, False, or None for "couldn't tell". ``on_air`` is None when
    OBS isn't connected at all, which :func:`blocking_reason` lets through with
    a warning (:func:`caution`): benchhud can't see a stream it isn't told
    about. ``supply_output`` is None when a connected supply didn't answer,
    and that blocks.
    """

    on_air: bool | None
    supply_output: bool | None
    obs_connected: bool = False


def blocking_reason(state: SafetyState) -> str | None:
    """Why the update can't go ahead now, or None when it may."""
    if state.on_air:
        return "OBS is streaming or recording. Update once it's stopped."
    if state.obs_connected and state.on_air is None:
        return "OBS didn't say whether it's streaming or recording, so benchhud won't stop now."
    if state.supply_output:
        return "The supply output is on. Turn it off before updating."
    if state.supply_output is None:
        return (
            "The supply didn't say whether its output is on, so benchhud won't stop now. "
            "Check the supply, or turn instrument telemetry off in Preferences."
        )
    return None


def caution(state: SafetyState) -> str | None:
    """What the person should check themselves before saying yes, if anything."""
    if not state.obs_connected:
        return (
            "benchhud isn't connected to OBS, so it can't see whether you're streaming. "
            "Make sure you aren't."
        )
    return None
