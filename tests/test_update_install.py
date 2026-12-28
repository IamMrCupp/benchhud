"""Downloading a release's installer and checking it (#626, part of #224)."""

from __future__ import annotations

import hashlib
import http.client
import io
import urllib.error

import pytest

from benchhud import update_install
from benchhud.update_install import (
    InstallCancelled,
    InstallError,
    ReleaseAsset,
    SafetyState,
    blocking_reason,
    caution,
    download,
    find_asset,
    release_asset,
)

PAYLOAD = b"not really a disk image " * 4096
SHA = hashlib.sha256(PAYLOAD).hexdigest()


def _release(**overrides) -> dict:
    asset = {
        "name": "benchhud-0.42.0.dmg",
        "size": len(PAYLOAD),
        "digest": f"sha256:{SHA}",
        "browser_download_url": "https://github.com/x/releases/download/v0.42.0/benchhud-0.42.0.dmg",
    }
    asset.update(overrides)
    other = {"name": "benchhud-0.42.0.msi", "digest": "sha256:" + "0" * 64}
    return {"assets": [other, asset]}


# --- the release asset -------------------------------------------------------


def test_the_asset_comes_with_its_sha256() -> None:
    asset = find_asset(_release(), "benchhud-0.42.0.dmg")
    assert asset.sha256 == SHA
    assert asset.size == len(PAYLOAD)
    assert asset.url.startswith("https://")


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"digest": None}, "no sha256"),
        ({"digest": "md5:abc"}, "no sha256"),
        ({"digest": f"sha256:{SHA[:-1]}"}, "no sha256"),
        ({"digest": f"sha256:{SHA.upper()}"}, "no sha256"),
        ({"browser_download_url": "http://example.com/x.dmg"}, "no https"),
        ({"name": "benchhud-0.41.0.dmg"}, "has no benchhud-0.42.0.dmg"),
    ],
)
def test_an_asset_that_cant_be_checked_is_refused(overrides, message) -> None:
    with pytest.raises(InstallError, match=message):
        find_asset(_release(**overrides), "benchhud-0.42.0.dmg")


def test_release_asset_asks_for_the_tag() -> None:
    asked: list[str] = []

    def get_json(url: str) -> dict:
        asked.append(url)
        return _release()

    asset = release_asset("0.42.0", ".dmg", get_json=get_json)
    assert asked == [f"{update_install.REPO_API}/releases/tags/v0.42.0"]
    assert asset.name == "benchhud-0.42.0.dmg"


@pytest.mark.parametrize("version", ["", "0.42.0/../../x", "v0.42.0", "0.42.0-rc1", "latest"])
def test_only_a_plain_version_goes_into_the_url(version) -> None:
    with pytest.raises(InstallError, match="isn't a release version"):
        release_asset(version, ".dmg", get_json=lambda url: pytest.fail(url))


# --- the download ------------------------------------------------------------


def _asset(**overrides) -> ReleaseAsset:
    values = {
        "name": "benchhud-0.42.0.dmg",
        "url": "https://example.invalid/x.dmg",
        "size": len(PAYLOAD),
        "sha256": SHA,
    }
    values.update(overrides)
    return ReleaseAsset(**values)


def _opener(payload: bytes = PAYLOAD):
    return lambda url: io.BytesIO(payload)


def test_a_matching_download_is_kept(tmp_path) -> None:
    seen: list[tuple[int, int]] = []
    path = download(_asset(), tmp_path, progress=lambda d, t: seen.append((d, t)), opener=_opener())
    assert path == tmp_path / "benchhud-0.42.0.dmg"
    assert path.read_bytes() == PAYLOAD
    assert seen[-1] == (len(PAYLOAD), len(PAYLOAD))
    assert not list(tmp_path.glob("*.part"))


def test_a_corrupted_download_is_deleted(tmp_path) -> None:
    bad = bytearray(PAYLOAD)
    bad[100] ^= 1
    with pytest.raises(InstallError, match="doesn't match GitHub's sha256"):
        download(_asset(), tmp_path, opener=_opener(bytes(bad)))
    assert list(tmp_path.iterdir()) == []


def test_a_short_download_is_deleted(tmp_path) -> None:
    with pytest.raises(InstallError, match="came to"):
        download(_asset(), tmp_path, opener=_opener(PAYLOAD[:-1]))
    assert list(tmp_path.iterdir()) == []


def test_an_old_file_of_the_same_name_isnt_trusted(tmp_path) -> None:
    (tmp_path / "benchhud-0.42.0.dmg").write_bytes(b"left from before")
    with pytest.raises(InstallError):
        download(_asset(), tmp_path, opener=_opener(b"wrong"))
    assert list(tmp_path.iterdir()) == []


def test_a_server_that_keeps_sending_is_cut_off(tmp_path) -> None:
    sent: list[int] = []

    class _Endless(io.BytesIO):
        def read(self, size=-1):
            sent.append(size)
            return b"x" * size

    with pytest.raises(InstallError, match="bigger than"):
        download(_asset(), tmp_path, opener=lambda url: _Endless())
    assert len(sent) <= len(PAYLOAD) // update_install.CHUNK + 2
    assert list(tmp_path.iterdir()) == []


def test_a_connection_cut_mid_body_is_an_install_error(tmp_path) -> None:
    class _Cut(io.BytesIO):
        def read(self, size=-1):
            raise http.client.IncompleteRead(b"partial", 100)

    with pytest.raises(InstallError, match="download of"):
        download(_asset(), tmp_path, opener=lambda url: _Cut())
    assert list(tmp_path.iterdir()) == []


def test_a_cancel_stops_and_deletes(tmp_path) -> None:
    with pytest.raises(InstallCancelled):
        download(_asset(), tmp_path, cancelled=lambda: True, opener=_opener())
    assert list(tmp_path.iterdir()) == []


def test_a_network_failure_is_an_install_error(tmp_path) -> None:
    def fail(url: str):
        raise urllib.error.URLError("no route")

    with pytest.raises(InstallError, match=r"download of benchhud-0\.42\.0\.dmg failed"):
        download(_asset(), tmp_path, opener=fail)
    assert list(tmp_path.iterdir()) == []


# --- is it safe to stop the HUD? ---------------------------------------------


@pytest.mark.parametrize(
    ("state", "blocked"),
    [
        (SafetyState(False, False, obs_connected=True), None),
        (SafetyState(None, False, obs_connected=False), None),
        (SafetyState(True, False, obs_connected=True), "streaming or recording"),
        (SafetyState(None, False, obs_connected=True), "didn't say whether it's streaming"),
        (SafetyState(False, True, obs_connected=True), "supply output is on"),
        (SafetyState(False, None, obs_connected=True), "supply didn't say"),
        (SafetyState(True, True, obs_connected=True), "streaming or recording"),
    ],
)
def test_it_only_goes_ahead_when_stopping_is_safe(state, blocked) -> None:
    reason = blocking_reason(state)
    if blocked is None:
        assert reason is None
    else:
        assert reason is not None and blocked in reason


def test_without_obs_the_person_is_asked_to_check() -> None:
    assert "can't see whether you're streaming" in caution(SafetyState(None, False))
    assert caution(SafetyState(False, False, obs_connected=True)) is None


def test_linux_stays_on_apt() -> None:
    assert update_install.platform_installer("linux") is None
    assert type(update_install.platform_installer("darwin")).__name__ == "MacInstaller"
    assert type(update_install.platform_installer("win32")).__name__ == "WindowsInstaller"


# --- which copy is this? -----------------------------------------------------


def test_the_executable_comes_from_the_os_not_sys_executable(monkeypatch) -> None:
    """Briefcase's launchers set sys.executable to "" (found in review)."""
    monkeypatch.setattr("sys.executable", "")
    found = update_install.current_executable()
    assert found is not None and found.is_absolute() and found.exists()


def test_argv0_is_the_fallback(monkeypatch, tmp_path) -> None:
    exe = tmp_path / "benchhud"
    exe.write_text("")
    monkeypatch.setattr("sys.executable", "")
    monkeypatch.setattr("sys.orig_argv", [str(exe)], raising=False)
    assert update_install.current_executable(platform="plan9") == exe.resolve()


def test_update_where_says_which_copy_and_why_not(capsys, tmp_path) -> None:
    import json

    assert update_install.where_main([]) == 0
    answer = json.loads(capsys.readouterr().out)
    assert set(answer) == {"executable", "installer", "install", "refusal"}
    assert answer["refusal"]  # a test run is never an install that can replace itself

    out = tmp_path / "where.json"
    assert update_install.where_main(["--to", str(out)]) == 0
    assert json.loads(out.read_text()) == answer
    assert update_install.where_main(["--bogus"]) == 2


def test_update_where_is_a_terminal_command() -> None:
    from benchhud import app

    assert "update" in app.COMMANDS
    assert app.main(["update", "nonsense"]) == 2
