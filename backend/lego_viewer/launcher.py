from __future__ import annotations

import ctypes
import logging
import socket
import sys
import threading
import time
import urllib.request
import winreg
from collections.abc import Callable
from ctypes import wintypes

import uvicorn
import webview

from .app import create_app
from .logging_config import configure_logging
from .paths import AppPaths


LOGGER = logging.getLogger("lego_viewer.launcher")
WEBVIEW2_CLIENT_ID = "{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
WEBVIEW2_INSTALL_URL = (
    "https://developer.microsoft.com/microsoft-edge/webview2/"
)
WINDOW_TITLE = "LEGO Instruction Viewer"


class AlreadyRunningError(RuntimeError):
    pass


class SingleInstance:
    def __init__(self, name: str) -> None:
        self.handle = None
        self.kernel32 = None
        if sys.platform == "win32":
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CreateMutexW.argtypes = [
                wintypes.LPVOID,
                wintypes.BOOL,
                wintypes.LPCWSTR,
            ]
            kernel32.CreateMutexW.restype = wintypes.HANDLE
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.restype = wintypes.BOOL
            ctypes.set_last_error(0)
            self.handle = kernel32.CreateMutexW(None, False, name)
            error = ctypes.get_last_error()
            if not self.handle:
                raise ctypes.WinError(error)
            self.kernel32 = kernel32
            if error == 183:
                kernel32.CloseHandle(self.handle)
                self.handle = None
                raise AlreadyRunningError(
                    "LEGO Instruction Viewer is already running."
                )

    def close(self) -> None:
        if self.handle and self.kernel32:
            self.kernel32.CloseHandle(self.handle)
            self.handle = None


def webview2_runtime_version() -> str | None:
    if sys.platform != "win32":
        return None
    locations = (
        (
            winreg.HKEY_LOCAL_MACHINE,
            rf"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients"
            rf"\{WEBVIEW2_CLIENT_ID}",
        ),
        (
            winreg.HKEY_LOCAL_MACHINE,
            rf"SOFTWARE\Microsoft\EdgeUpdate\Clients"
            rf"\{WEBVIEW2_CLIENT_ID}",
        ),
        (
            winreg.HKEY_CURRENT_USER,
            rf"Software\Microsoft\EdgeUpdate\Clients"
            rf"\{WEBVIEW2_CLIENT_ID}",
        ),
    )
    for root, path in locations:
        try:
            with winreg.OpenKey(root, path) as key:
                version = str(winreg.QueryValueEx(key, "pv")[0]).strip()
        except OSError:
            continue
        if version and version != "0.0.0.0":
            return version
    return None


def require_webview2_runtime(version: str | None) -> str:
    if version:
        return version
    raise RuntimeError(
        "Microsoft Edge WebView2 Runtime is required to run "
        "LEGO Instruction Viewer.\n\n"
        f"Install the Evergreen Runtime from:\n{WEBVIEW2_INSTALL_URL}"
    )


def show_native_message(message: str, icon: int) -> None:
    if sys.platform == "win32":
        ctypes.windll.user32.MessageBoxW(
            None,
            message,
            WINDOW_TITLE,
            icon,
        )


def show_native_error(message: str) -> None:
    show_native_message(message, 0x10)


def focus_existing_window(timeout_seconds: float = 2.0) -> bool:
    if sys.platform != "win32":
        return False
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.FindWindowW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
    ]
    user32.FindWindowW.restype = wintypes.HWND
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    user32.FlashWindow.argtypes = [wintypes.HWND, wintypes.BOOL]
    user32.FlashWindow.restype = wintypes.BOOL
    deadline = time.monotonic() + timeout_seconds
    while True:
        window = user32.FindWindowW(None, WINDOW_TITLE)
        if window:
            user32.ShowWindow(window, 9)
            focused = bool(user32.SetForegroundWindow(window))
            if not focused:
                user32.FlashWindow(window, True)
            return focused
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.1)


def wait_for_health(url: str) -> None:
    for _ in range(100):
        try:
            with urllib.request.urlopen(
                f"{url}/api/health",
                timeout=0.25,
            ):
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("Viewer service did not become ready.")


def monitor_server(
    server_thread: threading.Thread,
    window: webview.Window,
    stopping: threading.Event,
) -> None:
    server_thread.join()
    if not stopping.is_set():
        LOGGER.warning("viewer service exited while window was open")
        window.destroy()


def main() -> int:
    try:
        instance = SingleInstance("Local\\LegoInstructionsViewer")
    except AlreadyRunningError:
        focus_existing_window()
        return 0
    socket_handle = None
    server = None
    thread = None
    stopping = threading.Event()
    try:
        paths = AppPaths.discover()
        configure_logging(paths.data_dir / "logs")
        LOGGER.info("launcher starting")
        socket_handle = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        socket_handle.setsockopt(
            socket.SOL_SOCKET,
            socket.SO_REUSEADDR,
            1,
        )
        socket_handle.bind(("127.0.0.1", 0))
        socket_handle.listen(2048)
        port = socket_handle.getsockname()[1]
        LOGGER.info("localhost socket bound port=%d", port)

        app = create_app(paths)
        config = uvicorn.Config(
            app,
            host="127.0.0.1",
            port=port,
            log_level="info",
            log_config=None,
            access_log=False,
        )
        server = uvicorn.Server(config)
        server.install_signal_handlers = lambda: None
        window_holder: dict[str, webview.Window] = {}

        def request_shutdown() -> None:
            if stopping.is_set():
                return
            stopping.set()
            server.should_exit = True
            window = window_holder.get("window")
            if window:
                window.destroy()

        app.state.shutdown_callback = lambda: threading.Timer(
            0.25,
            request_shutdown,
        ).start()

        thread = threading.Thread(
            target=server.run,
            kwargs={"sockets": [socket_handle]},
            name="viewer-server",
        )
        thread.start()
        url = f"http://127.0.0.1:{port}"
        wait_for_health(url)
        runtime_version = require_webview2_runtime(
            webview2_runtime_version()
        )
        LOGGER.info(
            "WebView2 runtime detected version=%s",
            runtime_version,
        )
        window = webview.create_window(
            WINDOW_TITLE,
            url,
            width=1440,
            height=900,
            min_size=(1050, 700),
            confirm_close=False,
        )
        window_holder["window"] = window
        LOGGER.info("desktop window opening port=%d", port)
        webview.start(
            monitor_server,
            args=(thread, window, stopping),
            gui="edgechromium",
            debug=False,
            private_mode=False,
        )
        LOGGER.info("desktop window closed")
        return 0
    except Exception as error:
        LOGGER.exception("launcher failed")
        show_native_error(str(error))
        return 1
    finally:
        stopping.set()
        if server is not None:
            server.should_exit = True
        if thread is not None:
            thread.join(timeout=5)
        if socket_handle is not None:
            socket_handle.close()
        instance.close()
        LOGGER.info("launcher stopped")


if __name__ == "__main__":
    raise SystemExit(main())
