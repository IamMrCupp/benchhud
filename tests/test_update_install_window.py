"""Installing an update from the window (#626): the button, both yeses, the refusals."""

from __future__ import annotations

import threading
from concurrent.futures import Future

import pytest
from PySide6.QtWidgets import QMessageBox, QPushButton

from benchhud import __version__
from benchhud.config import Config
from benchhud.shell.main_window import MainWindow
from benchhud.update_install import InstallCancelled, InstallError
from benchhud.updates import UpdateResult

NEWER = UpdateResult(__version__, "999.0.0", "github")


class _Prepared:
    def __init__(self, version: str = "999.0.0") -> None:
        self.version = version
        self.checks = ["matches GitHub's sha256", "notarized by Apple"]
        self.discarded = False

    def discard(self) -> None:
        self.discarded = True


class _Installer:
    suffix = ".dmg"

    def __init__(
        self, *, refuse: str | None = None, outcome=None, show: bool = True, heeds_cancel=True
    ) -> None:
        self.refuse, self.show, self.heeds_cancel = refuse, show, heeds_cancel
        self.outcome = outcome if outcome is not None else _Prepared()
        self.prepared_with: list[str] = []
        self.launched: list = []
        self.release = threading.Event()
        self.release.set()

    def refusal(self) -> str | None:
        return self.refuse

    def show_refusal(self) -> bool:
        return self.show

    def prepare(self, version, *, progress=None, cancelled=None):
        self.prepared_with.append(version)
        if progress is not None:
            progress(50, 100)
        self.release.wait(5)
        if self.heeds_cancel and cancelled is not None and cancelled():
            raise InstallCancelled("cancelled")
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return self.outcome

    def launch(self, prepared) -> None:
        self.launched.append(prepared)


class _Obs:
    def __init__(self, on_air: bool | None) -> None:
        self.connected = True
        self.on_air = on_air

    def query_on_air(self, answer) -> None:
        answer(self.on_air)

    def stop(self) -> None: ...

    def deleteLater(self) -> None: ...


class _Session:
    """The instrument session, as far as the safety check asks it."""

    is_running = True
    failed_polls = 0

    def __init__(self, output: bool | Exception) -> None:
        self.output = output

    def stop(self) -> None:
        self.is_running = False

    def wait_finished(self, timeout: float) -> bool:
        return True

    def submit(self, action, **kwargs) -> Future:
        future: Future = Future()
        if isinstance(self.output, Exception):
            future.set_exception(self.output)
        else:
            future.set_result(self.output)
        return future


def _window(qtbot, installer: _Installer | None = None) -> MainWindow:
    window = MainWindow(Config())
    qtbot.addWidget(window)
    window.update_installer = installer
    window.quits = []
    window.quit_for_update = lambda: window.quits.append(1)
    return window


def _answer(window: MainWindow, result: UpdateResult = NEWER) -> QMessageBox:
    window.update_box = window._show_update_answer(result)
    return window.update_box


def _click(box: QMessageBox, text: str) -> None:
    button = next(b for b in box.buttons() if b.text().replace("&", "") == text)
    button.click()


def _wait_box(qtbot, window: MainWindow, title_text: str) -> QMessageBox:
    qtbot.waitUntil(
        lambda: window.install_box is not None and title_text in window.install_box.text(),
        timeout=5000,
    )
    return window.install_box


# --- the button ---------------------------------------------------------------


def test_the_answer_offers_to_install_a_newer_release(qtbot) -> None:
    window = _window(qtbot, _Installer())
    box = _answer(window)
    assert window.update_install_button is not None
    assert window.update_install_button in box.buttons()
    assert "Install and relaunch" in box.text()
    assert "doesn't install anything" not in box.text()


@pytest.mark.parametrize(
    "result",
    [
        UpdateResult(__version__, __version__, "github"),  # up to date
        UpdateResult(__version__, "999.0.0", "apt"),  # apt's job
        UpdateResult(__version__, None, "github", "offline"),
    ],
)
def test_no_button_when_there_is_nothing_to_install_here(qtbot, result) -> None:
    window = _window(qtbot, _Installer())
    _answer(window, result)
    assert window.update_install_button is None


def test_no_button_on_a_platform_without_an_installer(qtbot) -> None:
    window = _window(qtbot, None)
    box = _answer(window)
    assert window.update_install_button is None
    assert "doesn't install anything" in box.text()


def test_a_copy_that_cant_replace_itself_says_why(qtbot) -> None:
    window = _window(qtbot, _Installer(refuse="This user can't replace it."))
    box = _answer(window)
    assert window.update_install_button is None
    assert "This user can't replace it." in box.text()

    quiet = _window(qtbot, _Installer(refuse="Homebrew installed this.", show=False))
    assert "Homebrew installed this." not in _answer(quiet).text()


def test_the_notice_tooltip_points_at_the_install(qtbot) -> None:
    window = _window(qtbot, _Installer())
    window._show_update_notice(NEWER)
    assert "can install it" in window.update_label.toolTip()

    window.update_installer = _Installer(refuse="no")
    window._show_update_notice(NEWER)
    assert "doesn't install anything itself" in window.update_label.toolTip()


# --- the whole way through ---------------------------------------------------


def test_two_yeses_then_it_launches_the_swap_and_quits(qtbot) -> None:
    installer = _Installer()
    window = _window(qtbot, installer)
    window._obs = _Obs(on_air=False)
    window._instrument_session = _Session(output=False)
    _click(_answer(window), "Install and relaunch…")

    first = _wait_box(qtbot, window, "Install benchhud 999.0.0?")
    assert installer.prepared_with == []  # nothing downloaded before the first yes
    _click(first, "Download and check")

    second = _wait_box(qtbot, window, "downloaded and checked")
    assert "notarized by Apple" in second.text()
    assert installer.launched == [] and window.quits == []  # nothing replaced yet
    _click(second, "Quit and install")

    assert installer.launched == [installer.outcome]
    assert window.quits == [1]


def test_no_at_the_first_question_downloads_nothing(qtbot) -> None:
    installer = _Installer()
    window = _window(qtbot, installer)
    window.start_update_install("999.0.0")
    _click(_wait_box(qtbot, window, "Install benchhud"), "Cancel")
    assert installer.prepared_with == []
    assert not window._installing


def test_no_at_the_second_question_throws_the_download_away(qtbot) -> None:
    installer = _Installer()
    window = _window(qtbot, installer)
    window.start_update_install("999.0.0")
    _click(_wait_box(qtbot, window, "Install benchhud"), "Download and check")
    _click(_wait_box(qtbot, window, "downloaded and checked"), "Cancel")
    assert installer.outcome.discarded
    assert installer.launched == [] and window.quits == []
    assert not window._installing


def test_without_obs_the_question_says_to_check_yourself(qtbot) -> None:
    window = _window(qtbot, _Installer())
    window.start_update_install("999.0.0")
    box = _wait_box(qtbot, window, "Install benchhud")
    assert "can't see whether you're streaming" in box.text()


# --- the refusals ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("obs", "supply", "message"),
    [
        (_Obs(on_air=True), False, "streaming or recording"),
        (_Obs(on_air=None), False, "didn't say whether it's streaming"),
        (None, True, "supply output is on"),
        (None, OSError("no answer"), "supply didn't say"),
    ],
)
def test_it_wont_start_when_stopping_isnt_safe(qtbot, obs, supply, message) -> None:
    installer = _Installer()
    window = _window(qtbot, installer)
    window._obs = obs
    window._instrument_session = _Session(supply)
    window.start_update_install("999.0.0")
    box = _wait_box(qtbot, window, message)
    assert "Nothing was replaced" in box.text()  # (macOS drops message box titles)
    assert installer.prepared_with == []
    assert not window._installing


def test_going_on_air_during_the_download_stops_it_before_the_swap(qtbot) -> None:
    installer = _Installer()
    window = _window(qtbot, installer)
    obs = _Obs(on_air=False)
    window._obs = obs
    installer.release.clear()
    window.start_update_install("999.0.0")
    _click(_wait_box(qtbot, window, "Install benchhud"), "Download and check")
    obs.on_air = True  # the stream started while it downloaded
    installer.release.set()
    _wait_box(qtbot, window, "streaming or recording")
    assert installer.outcome.discarded
    assert installer.launched == [] and window.quits == []


def test_a_supply_that_never_answers_counts_as_no(qtbot, monkeypatch) -> None:
    from benchhud.shell import main_window as module

    monkeypatch.setattr(module, "INSTALL_SAFETY_TIMEOUT_MS", 50)

    class _Silent(_Session):
        def submit(self, action, **kwargs) -> Future:
            return Future()  # never finishes

    window = _window(qtbot, _Installer())
    window._instrument_session = _Silent(False)
    window.start_update_install("999.0.0")
    _wait_box(qtbot, window, "supply didn't say")


@pytest.mark.parametrize(
    ("outcome", "message"),
    [
        (InstallError("the downloaded app isn't signed by team X"), "isn't signed by team X"),
        (RuntimeError("boom"), "boom"),
    ],
)
def test_a_failed_download_or_check_says_why(qtbot, outcome, message) -> None:
    installer = _Installer(outcome=outcome)
    window = _window(qtbot, installer)
    window.start_update_install("999.0.0")
    _click(_wait_box(qtbot, window, "Install benchhud"), "Download and check")
    box = _wait_box(qtbot, window, message)
    assert "Nothing was replaced" in box.text()
    assert installer.launched == [] and window.quits == []
    assert not window._installing


def test_cancelling_the_download_is_quiet(qtbot) -> None:
    installer = _Installer()
    installer.release.clear()
    window = _window(qtbot, installer)
    window.start_update_install("999.0.0")
    _click(_wait_box(qtbot, window, "Install benchhud"), "Download and check")
    qtbot.waitUntil(lambda: window.install_progress is not None, timeout=5000)
    window.install_progress.findChild(QPushButton).click()  # its Cancel button
    installer.release.set()
    qtbot.waitUntil(lambda: not window._installing, timeout=5000)
    assert window.install_progress is None
    assert "downloaded and checked" not in window.install_box.text()
    assert installer.launched == []


def test_a_failed_launch_keeps_benchhud_running(qtbot) -> None:
    installer = _Installer()

    def refuse(prepared) -> None:
        raise InstallError("the checked app isn't where it was left")

    installer.launch = refuse
    window = _window(qtbot, installer)
    window.start_update_install("999.0.0")
    _click(_wait_box(qtbot, window, "Install benchhud"), "Download and check")
    _click(_wait_box(qtbot, window, "downloaded and checked"), "Quit and install")
    _wait_box(qtbot, window, "isn't where it was left")
    assert window.quits == []
    assert installer.outcome.discarded


def test_one_install_at_a_time(qtbot) -> None:
    installer = _Installer()
    window = _window(qtbot, installer)
    window.start_update_install("999.0.0")
    first = _wait_box(qtbot, window, "Install benchhud")
    window.start_update_install("999.0.0")
    assert window.install_box is first
    assert _answer(window) and window.update_install_button is None


def test_going_on_air_with_the_last_question_open_stops_it(qtbot) -> None:
    """Found in review: the box doesn't block the HUD, so ask again at the click."""
    installer = _Installer()
    window = _window(qtbot, installer)
    obs = _Obs(on_air=False)
    window._obs = obs
    session = _Session(output=False)
    window._instrument_session = session
    window.start_update_install("999.0.0")
    _click(_wait_box(qtbot, window, "Install benchhud"), "Download and check")
    box = _wait_box(qtbot, window, "downloaded and checked")
    session.output = True  # Output ON pressed while the box was open
    _click(box, "Quit and install")
    _wait_box(qtbot, window, "supply output is on")
    assert installer.launched == [] and window.quits == []
    assert installer.outcome.discarded
    assert not window._installing


def test_a_cancel_while_it_checks_the_app_is_heeded(qtbot) -> None:
    """Found in review: cancel after the download loop used to be ignored."""
    installer = _Installer(heeds_cancel=False)  # cancelled after the download, mid-check
    installer.release.clear()
    window = _window(qtbot, installer)
    window.start_update_install("999.0.0")
    _click(_wait_box(qtbot, window, "Install benchhud"), "Download and check")
    qtbot.waitUntil(lambda: window.install_progress is not None, timeout=5000)
    window.install_progress.findChild(QPushButton).click()
    installer.release.set()
    qtbot.waitUntil(lambda: not window._installing, timeout=5000)
    assert installer.outcome.discarded
    assert "downloaded and checked" not in window.install_box.text()


def test_quitting_with_a_checked_download_waiting_throws_it_away(qtbot) -> None:
    installer = _Installer()
    window = _window(qtbot, installer)
    window.start_update_install("999.0.0")
    _click(_wait_box(qtbot, window, "Install benchhud"), "Download and check")
    _wait_box(qtbot, window, "downloaded and checked")
    window.close()
    assert installer.outcome.discarded
    assert installer.launched == []
