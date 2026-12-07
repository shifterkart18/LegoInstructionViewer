from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest

import lego_viewer.launcher as launcher
from lego_viewer.launcher import (
    AlreadyRunningError,
    WEBVIEW2_INSTALL_URL,
    focus_existing_window,
    monitor_server,
    require_webview2_runtime,
)


def test_require_webview2_runtime_accepts_installed_version() -> None:
    assert require_webview2_runtime("140.0.3485.81") == "140.0.3485.81"


def test_require_webview2_runtime_explains_installation() -> None:
    with pytest.raises(RuntimeError) as error:
        require_webview2_runtime(None)
    assert WEBVIEW2_INSTALL_URL in str(error.value)


def test_monitor_closes_window_when_server_exits() -> None:
    class Window:
        destroyed = False

        def destroy(self) -> None:
            self.destroyed = True

    thread = threading.Thread(target=lambda: None)
    thread.start()
    window = Window()
    monitor_server(thread, window, threading.Event())
    assert window.destroyed is True


def test_monitor_leaves_window_during_requested_shutdown() -> None:
    class Window:
        destroyed = False

        def destroy(self) -> None:
            self.destroyed = True

    thread = threading.Thread(target=lambda: None)
    thread.start()
    window = Window()
    stopping = threading.Event()
    stopping.set()
    monitor_server(thread, window, stopping)
    assert window.destroyed is False


def test_focus_existing_window_is_unavailable_off_windows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(launcher.sys, "platform", "linux")
    assert focus_existing_window() is False


def test_second_launch_exits_successfully_without_starting_server(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        launcher.AppPaths,
        "discover",
        classmethod(
            lambda _cls: pytest.fail(
                "Duplicate launch attempted path discovery."
            )
        ),
    )

    def already_running(_name: str):
        raise AlreadyRunningError(
            "LEGO Instruction Viewer is already running."
        )

    monkeypatch.setattr(launcher, "SingleInstance", already_running)
    monkeypatch.setattr(
        launcher,
        "focus_existing_window",
        lambda: True,
    )
    monkeypatch.setattr(
        launcher.socket,
        "socket",
        lambda *_args, **_kwargs: pytest.fail(
            "Second launch attempted to start a server."
        ),
    )

    assert launcher.main() == 0


def test_owned_startup_failure_closes_instance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    instance = SimpleNamespace(closed=False)
    instance.close = lambda: setattr(instance, "closed", True)
    monkeypatch.setattr(
        launcher,
        "SingleInstance",
        lambda _name: instance,
    )
    monkeypatch.setattr(
        launcher.AppPaths,
        "discover",
        classmethod(
            lambda _cls: (_ for _ in ()).throw(
                OSError("path discovery failed")
            )
        ),
    )
    monkeypatch.setattr(
        launcher,
        "show_native_error",
        lambda _message: None,
    )

    assert launcher.main() == 1
    assert instance.closed is True
