"""Nestsweep desktop window: a WebView2 page (nestsweep/ui) driven by nestsweep.api."""
from __future__ import annotations

import ctypes
import sys
import threading
from pathlib import Path

import webview

from . import common, updater
from .api import Api

UI_DIR = Path(__file__).resolve().parent / "ui"

BG = (0x15, 0x17, 0x1C)        # --bg
TEXT = (0xEC, 0xEE, 0xF2)
READY_DEADLINE = 150      # seconds; shorter than the watcher's own wait (updater.HEALTH_TIMEOUT)


def _colorref(rgb) -> ctypes.c_int:
    r, g, b = rgb
    return ctypes.c_int(r | (g << 8) | (b << 16))


def _dark_title_bar(window) -> None:
    """Match the native title bar to the app (dark mode on Windows 10 20H1+, exact colour on Windows 11)."""
    try:
        hwnd = window.native.Handle.ToInt32()
        dwm = ctypes.windll.dwmapi
        on = ctypes.c_int(1)
        dwm.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(on), ctypes.sizeof(on))       # DWMWA_USE_IMMERSIVE_DARK_MODE
        for attr, rgb in ((35, BG), (34, BG), (36, TEXT)):                              # caption, border, text colour
            val = _colorref(rgb)
            dwm.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(val), ctypes.sizeof(val))
    except Exception:
        pass


def main() -> None:
    try:   # one icon in the taskbar, not grouped under python.exe when run from source
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Nestsweep.App")
    except Exception:
        pass
    if not common.acquire_instance_lock():
        try:
            ctypes.windll.user32.MessageBoxW(None, "Nestsweep is already open. Switch to its window to keep going.",
                                             "Nestsweep", 0x40)
        except Exception:
            pass
        return
    api = Api()           # the previous version's .old copy is removed once the UI has fully loaded (Api.app_ready)
    title = "Nestsweep" + (" (Administrator)" if common.is_admin() else "")
    window = webview.create_window(
        title, url=str(UI_DIR / "index.html"), js_api=api,
        width=1240, height=800, min_size=(1040, 680), background_color="#15171C", text_select=False)
    api._attach(window)
    window.events.shown += lambda: _dark_title_bar(window)

    def not_ready():
        # The new version of an unfinished update that never finished starting, with nobody left
        # to watch it: put the previous version back rather than run half-started.
        if not api._ready and updater.recover_unhealthy():
            window.destroy()
    deadline = threading.Timer(READY_DEADLINE, not_ready)
    deadline.daemon = True
    deadline.start()
    try:
        webview.start(gui="edgechromium", debug="--debug" in sys.argv, private_mode=False,
                      storage_path=str(common.APP_DIR / "webview"))
    except Exception:
        updater.recover_unhealthy()     # the window couldn't open at all
        raise
    finally:
        deadline.cancel()
    common.release_instance_lock()
    if api.after_close:   # after an update: wait for the new version to start, or put this one back
        api.after_close()


if __name__ == "__main__":
    main()
