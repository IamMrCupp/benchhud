"""The macOS update against real releases, on a macOS runner (#626).

Skipped unless ``BENCHHUD_REQUIRE_MACOS_UPDATE=1`` (the ``macos-update`` CI
job sets it). The previous release's app, copied into a temp folder, stands in
for the installed benchhud; the latest release's ``.dmg`` is downloaded,
checked with the real codesign and spctl, swapped in, and asked its version.
Nothing outside the temp folder is touched.

``GITHUB_TOKEN`` is used for the REST API calls when it's set: runners share
addresses, so the unauthenticated 60 an hour can be gone before this starts.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from benchhud import update_install, update_macos
from benchhud.update_install import InstallError
from benchhud.update_macos import MacInstaller
from benchhud.updates import version_key

pytestmark = pytest.mark.skipif(
    os.environ.get("BENCHHUD_REQUIRE_MACOS_UPDATE") != "1" or sys.platform != "darwin",
    reason="real releases on a macOS runner only (BENCHHUD_REQUIRE_MACOS_UPDATE=1)",
)


def _get_json(url: str) -> dict:
    return update_install._get_json(url, token=os.environ.get("GITHUB_TOKEN") or None)


def _releases() -> list[tuple[str, dict]]:
    """Published releases carrying a .dmg, newest first."""
    listed = update_install._get_json(
        f"{update_install.REPO_API}/releases?per_page=20",
        token=os.environ.get("GITHUB_TOKEN") or None,
    )
    found = []
    for release in listed:
        version = str(release.get("tag_name", "")).removeprefix("v")
        dmg = update_install.asset_name(version, ".dmg")
        if release.get("draft") or release.get("prerelease"):
            continue
        if version_key(version) and any(a.get("name") == dmg for a in release["assets"]):
            found.append((version, release))
    return sorted(found, key=lambda r: version_key(r[0]), reverse=True)


def _run(*command: str) -> str:
    done = subprocess.run(command, capture_output=True, text=True, check=False)
    assert done.returncode == 0, f"{command}: {done.stdout}{done.stderr}"
    return done.stdout + done.stderr


def _designated_requirement(app: Path) -> str:
    """What macOS keys the camera grant to (TCC stores it as the app's csreq)."""
    out = _run("codesign", "-d", "-r-", str(app))
    return next(line for line in out.splitlines() if line.startswith("designated =>"))


@pytest.fixture(scope="module")
def installed(tmp_path_factory) -> tuple[Path, str, str]:
    """The previous release's app in a temp Applications folder: (app, its version, latest)."""
    releases = _releases()
    assert len(releases) >= 2, "need two releases with a .dmg"
    (latest, _), (previous, release) = releases[0], releases[1]
    root = tmp_path_factory.mktemp("update")
    apps = root / "Applications"
    apps.mkdir()
    asset = update_install.find_asset(release, update_install.asset_name(previous, ".dmg"))
    dmg = update_install.download(asset, root / "download")
    staged = update_macos.stage(dmg, apps / "benchhud.app", previous)
    dmg.unlink()
    app = staged.rename(apps / "benchhud.app")
    assert update_macos.bundle_version(app) == previous
    return app, previous, latest


def test_the_latest_release_replaces_the_previous_one(installed, tmp_path) -> None:
    app, previous, latest = installed
    before = _designated_requirement(app)
    installer = MacInstaller(
        app, cache=tmp_path / "cache", caskrooms=[tmp_path / "no-homebrew"], get_json=_get_json
    )
    assert installer.refusal() is None

    prepared = installer.prepare(latest)
    print("checked:", "; ".join(prepared.checks))
    assert update_macos.bundle_version(prepared.staged) == latest
    assert update_macos.bundle_version(app) == previous  # nothing replaced yet

    # benchhud has already quit by the time the helper runs: give it a pid that's gone.
    gone = int(_run("/bin/sh", "-c", "echo $$").strip())
    command = update_macos.swap_command(gone, app, prepared.staged, relaunch=False)
    done = subprocess.run(command, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stdout + done.stderr

    assert update_macos.bundle_version(app) == latest
    assert not prepared.staged.exists() and not update_macos.old_path(app).exists()
    _run("codesign", "--verify", "--deep", "--strict", str(app))
    assert "source=Notarized Developer ID" in _run(
        "spctl", "--assess", "--type", "execute", "-vv", str(app)
    )
    # Same designated requirement, so the camera grant still applies.
    assert _designated_requirement(app) == before
    version = _run(str(app / "Contents" / "MacOS" / "benchhud"), "--version").strip()
    assert version.splitlines()[-1] == f"benchhud {latest}"


def test_a_tampered_app_is_refused(installed, tmp_path) -> None:
    app, _, _ = installed
    copy = tmp_path / "benchhud.app"
    _run("ditto", str(app), str(copy))
    expect = update_macos.signing(copy)
    assert expect.team is not None
    update_macos.verify(copy, expect=expect, version=update_macos.bundle_version(copy))

    init = next((copy / "Contents" / "Resources" / "app").rglob("benchhud/__init__.py"))
    init.write_text(init.read_text() + "\n# not what was signed\n")
    with pytest.raises(InstallError, match="isn't signed by team"):
        update_macos.verify(copy, expect=expect, version=update_macos.bundle_version(copy))


def test_an_ad_hoc_signed_app_is_refused(installed, tmp_path) -> None:
    app, _, latest = installed
    expect = update_macos.signing(app)
    copy = tmp_path / "benchhud.app"
    _run("ditto", str(app), str(copy))
    _run("codesign", "--force", "--deep", "--sign", "-", str(copy))
    with pytest.raises(InstallError, match="isn't signed by team"):
        update_macos.verify(copy, expect=expect, version=update_macos.bundle_version(copy))

    # And an ad-hoc copy running as benchhud has nothing to check against.
    assert update_macos.signing(copy).team is None
    installer = MacInstaller(
        copy, cache=tmp_path / "cache", caskrooms=[tmp_path / "none"], get_json=_get_json
    )
    with pytest.raises(InstallError, match="isn't signed with a Developer ID"):
        installer.prepare(latest)
    assert not (tmp_path / "cache").exists()  # refused before downloading


def test_a_corrupted_download_is_refused(installed, tmp_path) -> None:
    """GitHub's digest is what's checked: one changed byte and nothing is installed."""
    _, _, latest = installed
    release = _get_json(f"{update_install.REPO_API}/releases/tags/v{latest}")
    asset = update_install.find_asset(release, update_install.asset_name(latest, ".dmg"))
    wrong = asset.sha256[:-1] + ("0" if asset.sha256[-1] != "0" else "1")
    bad = update_install.ReleaseAsset(asset.name, asset.url, asset.size, wrong)
    with pytest.raises(InstallError, match="doesn't match GitHub's sha256"):
        update_install.download(bad, tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_nothing_was_left_in_the_temp_applications_folder(installed) -> None:
    app, _, _ = installed
    assert sorted(p.name for p in app.parent.iterdir()) == ["benchhud.app"]
    shutil.rmtree(app.parent.parent / "download", ignore_errors=True)
