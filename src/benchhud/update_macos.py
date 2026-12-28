"""Install a newer benchhud on macOS from its release ``.dmg`` (#626, part of #224).

The steps, each one able to stop the update:

1. Download the ``.dmg`` and check it against GitHub's sha256
   (:mod:`benchhud.update_install`).
2. Copy the app out of the image to a hidden name beside the installed one, on
   the same volume, so the swap is two renames.
3. Check that copy is ours: ``codesign --verify --deep --strict`` against a
   Developer ID requirement pinned to the *running* app's team, the same
   bundle identifier, the version it should be, and Gatekeeper calling it
   notarized. The camera grant is keyed to the identifier and the team, so
   matching both is also what keeps that grant.
4. Once the person says yes, a ``/bin/sh`` helper waits for benchhud to quit,
   moves the old app aside, moves the new one in (putting the old one back if
   that fails), opens it, and deletes the old one. The swap waits for the quit
   because the running HUD still loads code from its own bundle.

Homebrew installs keep ``brew upgrade --cask benchhud`` (decided on #224):
replacing the app under Homebrew leaves its records wrong.
"""

from __future__ import annotations

import contextlib
import logging
import os
import plistlib
import re
import shutil
import subprocess
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from benchhud.update_install import (
    InstallError,
    current_executable,
    download,
    release_asset,
)

log = logging.getLogger(__name__)

#: Where Homebrew keeps an installed cask's records, Apple silicon then Intel.
CASKROOMS = (Path("/opt/homebrew/Caskroom/benchhud"), Path("/usr/local/Caskroom/benchhud"))
#: Where downloads wait to be checked.
CACHE = Path.home() / "Library" / "Caches" / "benchhud" / "updates"
#: The helper's log, for when a swap goes wrong after benchhud has quit.
SWAP_LOG = Path.home() / "Library" / "Logs" / "benchhud" / "update.log"

_TEAM = re.compile(r"^[A-Z0-9]{10}$")
_IDENTIFIER = re.compile(r"^[A-Za-z0-9.-]+$")

#: Runs a command and returns (exit code, stdout + stderr). codesign and spctl
#: answer on stderr, so both are read together.
Runner = Callable[[Sequence[str]], tuple[int, str]]


def _run(command: Sequence[str]) -> tuple[int, str]:
    try:
        done = subprocess.run(
            list(command),
            capture_output=True,
            text=True,
            timeout=600,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return 127, str(exc)
    return done.returncode, (done.stdout or "") + (done.stderr or "")


# --- which copy is running, and may it replace itself? ----------------------


def running_bundle(executable: str | None = None) -> Path | None:
    """The ``.app`` this process runs from, or None outside one (a dev run).

    The outermost one: the bundled Python can sit in a ``Python.app`` of its
    own inside the framework, and that's not the app to replace.
    """
    found = Path(executable).resolve() if executable else current_executable()
    if found is None:
        return None
    apps = [parent for parent in found.parents if parent.suffix == ".app"]
    return apps[-1] if apps else None


def homebrew_installed(caskrooms: Sequence[Path] = CASKROOMS) -> bool:
    """True when Homebrew's cask records say it installed benchhud."""
    return any(room.is_dir() for room in caskrooms)


def _read_only(path: Path) -> bool:
    try:
        return bool(os.statvfs(path).f_flag & os.ST_RDONLY)
    except OSError:
        return True


def refusal(
    bundle: Path | None,
    *,
    caskrooms: Sequence[Path] = CASKROOMS,
    writable: Callable[[Path], bool] | None = None,
) -> str | None:
    """Why this copy can't replace itself, or None when it can.

    Every reason ends in what to do instead.
    """
    writable = writable or (lambda p: os.access(p, os.W_OK))
    if bundle is None:
        return "This benchhud isn't running from an app bundle. Use the .dmg from the release page."
    if homebrew_installed(caskrooms):
        return "Homebrew installed this benchhud. Update it with brew upgrade --cask benchhud."
    if "/AppTranslocation/" in str(bundle) or _read_only(bundle):
        return (
            "This benchhud is running from a read-only place (the disk image, or a quarantined "
            "copy). Drag it into Applications first."
        )
    if not (writable(bundle) and writable(bundle.parent)):
        return f"This user can't replace {bundle}. Use the .dmg from the release page."
    return None


# --- signatures -------------------------------------------------------------


@dataclass(frozen=True)
class Signing:
    """Who signed an app, as ``codesign -dv`` reports it.

    ``designated`` is the app's designated requirement, which is what macOS
    keys the camera grant to; None when it couldn't be read.
    """

    identifier: str
    team: str | None
    designated: str | None = None


def signing(app: Path, run: Runner = _run) -> Signing:
    """The bundle identifier and team ID of ``app``'s signature."""
    code, out = run(["codesign", "-dv", "--verbose=2", str(app)])
    if code != 0:
        raise InstallError(f"{app.name} isn't signed ({out.strip().splitlines()[-1:]})")
    fields = dict(
        line.split("=", 1) for line in out.splitlines() if "=" in line and not line.startswith(" ")
    )
    team = fields.get("TeamIdentifier", "").strip()
    code, out = run(["codesign", "-d", "-r-", str(app)])
    designated = next(
        (
            line.split("=>", 1)[1].strip()
            for line in out.splitlines()
            if code == 0 and line.startswith("designated =>")
        ),
        None,
    )
    return Signing(
        fields.get("Identifier", "").strip(), team if _TEAM.match(team) else None, designated
    )


def requirement(identifier: str, team: str) -> str:
    """A Developer ID Application signed by ``team``, for ``identifier``.

    ``anchor apple generic`` and the two certificate fields are Apple's own
    Developer ID requirement: a self-made certificate claiming our team ID in
    its subject doesn't pass.
    """
    if not _TEAM.match(team) or not _IDENTIFIER.match(identifier):
        raise InstallError("the running app's signature isn't a usable Developer ID")
    return (
        f'identifier "{identifier}" and anchor apple generic'
        " and certificate 1[field.1.2.840.113635.100.6.2.6] exists"
        " and certificate leaf[field.1.2.840.113635.100.6.1.13] exists"
        f' and certificate leaf[subject.OU] = "{team}"'
    )


def bundle_version(app: Path) -> str:
    try:
        with (app / "Contents" / "Info.plist").open("rb") as stream:
            return str(plistlib.load(stream)["CFBundleShortVersionString"])
    except (OSError, KeyError, ValueError, plistlib.InvalidFileException) as exc:
        raise InstallError(f"{app.name} has no readable version") from exc


def verify(app: Path, *, expect: Signing, version: str, run: Runner = _run) -> list[str]:
    """Check ``app`` is ours and the version it should be; returns what was checked."""
    if expect.team is None:
        raise InstallError(
            "The running benchhud isn't signed with a Developer ID, so there's nothing to "
            "check a download against. Use the .dmg from the release page."
        )
    found = bundle_version(app)
    if found != version:
        raise InstallError(f"the downloaded app says it's {found}, not {version}")
    code, out = run(
        [
            "codesign",
            "--verify",
            "--deep",
            "--strict",
            f"-R={requirement(expect.identifier, expect.team)}",
            str(app),
        ]
    )
    if code != 0:
        raise InstallError(
            f"the downloaded app isn't signed by team {expect.team} as "
            f"{expect.identifier} ({_last_line(out)})"
        )
    # And the running app's own designated requirement: the camera grant is
    # keyed to it, so an app that doesn't meet it would lose the grant.
    if not expect.designated:
        raise InstallError("couldn't read the running app's designated requirement")
    code, out = run(["codesign", "--verify", f"-R={expect.designated}", str(app)])
    if code != 0:
        raise InstallError(
            "the downloaded app doesn't meet the running app's designated requirement, "
            f"so macOS would ask for the camera again ({_last_line(out)})"
        )
    code, out = run(["spctl", "--assess", "--type", "execute", "-vv", str(app)])
    if code != 0 or "source=Notarized Developer ID" not in out:
        raise InstallError(f"Gatekeeper doesn't accept the downloaded app ({_last_line(out)})")
    return [
        "matches GitHub's sha256",
        f"signed with Developer ID team {expect.team} as {expect.identifier}",
        "meets the running app's designated requirement, so the camera grant carries over",
        "notarized by Apple",
        f"version {version}",
    ]


def _last_line(text: str) -> str:
    lines = [line for line in text.strip().splitlines() if line.strip()]
    return lines[-1] if lines else "no answer"


# --- staging ----------------------------------------------------------------


def sweep(target: Path) -> None:
    """Remove staged copies an earlier install left behind (benchhud quit mid-way)."""
    for leftover in target.parent.glob(f".{target.stem}-update-*.app"):
        shutil.rmtree(leftover, ignore_errors=True)


def staged_path(target: Path, version: str) -> Path:
    """Where the new app waits: hidden, beside the installed one, same volume."""
    return target.with_name(f".{target.stem}-update-{version}.app")


def old_path(target: Path) -> Path:
    return target.with_name(f".{target.stem}-replaced.app")


def stage(dmg: Path, target: Path, version: str, run: Runner = _run) -> Path:
    """Copy the app out of ``dmg`` to :func:`staged_path`. Returns that path."""
    staged = staged_path(target, version)
    shutil.rmtree(staged, ignore_errors=True)
    mount = Path(tempfile.mkdtemp(prefix="benchhud-update-"))
    attach = ["hdiutil", "attach", str(dmg), "-nobrowse", "-readonly", "-noautoopen"]
    code, out = run([*attach, "-mountpoint", str(mount)])
    if code != 0:
        mount.rmdir()
        raise InstallError(f"the .dmg wouldn't open ({_last_line(out)})")
    try:
        inside = mount / target.name
        if not inside.is_dir():
            apps = sorted(mount.glob("*.app"))
            if len(apps) != 1:
                raise InstallError("the .dmg doesn't hold exactly one app")
            inside = apps[0]
        code, out = run(["ditto", str(inside), str(staged)])
        if code != 0:
            shutil.rmtree(staged, ignore_errors=True)
            raise InstallError(f"couldn't copy the new app out ({_last_line(out)})")
    finally:
        run(["hdiutil", "detach", str(mount), "-force"])
        with contextlib.suppress(OSError):
            mount.rmdir()
    return staged


# --- the swap ---------------------------------------------------------------

#: Runs after benchhud has quit, from /bin/sh so nothing it needs lives inside
#: the bundle it replaces. Arguments: pid target staged old relaunch.
SWAP_SCRIPT = r"""
pid=$1 target=$2 staged=$3 old=$4 relaunch=$5
reopen() { [ "$relaunch" = 1 ] && /usr/bin/open "$target"; }
n=0
while /bin/kill -0 "$pid" 2>/dev/null; do
  n=$((n + 1))
  if [ "$n" -gt 1200 ]; then
    echo "benchhud ($pid) didn't quit within 10 minutes; nothing replaced"
    /bin/rm -rf "$staged"
    exit 3
  fi
  /bin/sleep 0.5
done
/bin/rm -rf "$old"
if [ -e "$old" ]; then
  echo "couldn't clear $old from an earlier update; nothing replaced"
  /bin/rm -rf "$staged"
  reopen
  exit 6
fi
if ! /bin/mv "$target" "$old"; then
  echo "couldn't move $target aside; nothing replaced"
  /bin/rm -rf "$staged"
  reopen
  exit 4
fi
if ! /bin/mv "$staged" "$target"; then
  echo "couldn't move the new app in; putting the old one back"
  if ! /bin/mv "$old" "$target"; then
    echo "couldn't put the old app back either; it's at $old"
    exit 7
  fi
  reopen
  exit 5
fi
echo "replaced $target"
reopen
/bin/rm -rf "$old"
exit 0
"""


def swap_command(pid: int, target: Path, staged: Path, *, relaunch: bool = True) -> list[str]:
    """The helper's command line. Paths go in as arguments, never into the script."""
    return [
        "/bin/sh",
        "-c",
        SWAP_SCRIPT,
        "benchhud-update",
        str(pid),
        str(target),
        str(staged),
        str(old_path(target)),
        "1" if relaunch else "0",
    ]


def launch_swap(
    pid: int,
    target: Path,
    staged: Path,
    *,
    relaunch: bool = True,
    log_path: Path = SWAP_LOG,
    popen: Callable[..., object] = subprocess.Popen,
) -> object:
    """Start the helper, detached, so it outlives benchhud. Returns the process."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a") as out:
        return popen(
            swap_command(pid, target, staged, relaunch=relaunch),
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            close_fds=True,
        )


# --- the whole thing, for the window ----------------------------------------


@dataclass
class Prepared:
    """A downloaded, checked app waiting beside the installed one."""

    version: str
    target: Path
    staged: Path
    checks: list[str]

    def discard(self) -> None:
        shutil.rmtree(self.staged, ignore_errors=True)


class MacInstaller:
    """Installs a release over the running app. Each step is injectable for tests."""

    suffix = ".dmg"

    def __init__(
        self,
        bundle: Path | None = None,
        *,
        run: Runner = _run,
        cache: Path = CACHE,
        caskrooms: Sequence[Path] = CASKROOMS,
        get_json: Callable[[str], dict] | None = None,
        opener: Callable[[str], object] | None = None,
    ) -> None:
        self.bundle = bundle if bundle is not None else running_bundle()
        self._run = run
        self._cache = cache
        self._caskrooms = caskrooms
        self._get_json = get_json
        self._opener = opener

    def refusal(self) -> str | None:
        return refusal(self.bundle, caskrooms=self._caskrooms)

    def show_refusal(self) -> bool:
        # The update answer already says brew upgrade; don't say it twice.
        return not homebrew_installed(self._caskrooms)

    def prepare(
        self,
        version: str,
        *,
        progress: Callable[[int, int], None] | None = None,
        cancelled: Callable[[], bool] | None = None,
    ) -> Prepared:
        """Download, stage and check ``version``. Blocks; run it off the GUI thread."""
        reason = self.refusal()
        if reason is not None:
            raise InstallError(reason)
        target = self.bundle
        assert target is not None  # refusal() said so
        expect = signing(target, self._run)
        if expect.team is None:
            raise InstallError(
                "The running benchhud isn't signed with a Developer ID, so there's nothing to "
                "check a download against. Use the .dmg from the release page."
            )
        sweep(target)
        asset = release_asset(version, self.suffix, get_json=self._get_json)
        dmg = download(
            asset, self._cache, progress=progress, cancelled=cancelled, opener=self._opener
        )
        try:
            staged = stage(dmg, target, version, self._run)
        finally:
            dmg.unlink(missing_ok=True)
        try:
            checks = verify(staged, expect=expect, version=version, run=self._run)
        except BaseException:
            shutil.rmtree(staged, ignore_errors=True)
            raise
        log.info("update %s staged at %s: %s", version, staged, "; ".join(checks))
        return Prepared(version, target, staged, checks)

    def launch(self, prepared: Prepared, pid: int | None = None) -> None:
        """Start the swap; it happens once this process has exited."""
        if not prepared.staged.is_dir():
            raise InstallError("the checked app isn't where it was left; nothing replaced")
        launch_swap(pid or os.getpid(), prepared.target, prepared.staged)
