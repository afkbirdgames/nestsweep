"""Entry point: Nestsweep.exe, or `python -m nestsweep` from source."""
import os
import sys

RESET = "PYINSTALLER_RESET_ENVIRONMENT"
REEXEC_MARK = "NESTSWEEP_FRESH_START"


def bundle_mismatch(meipass, version: str) -> bool:
    """True when this exe's code is running on top of another build's extracted files.

    PyInstaller (6.10+) treats a process started from the same exe path with an inherited
    environment as a worker of the running app and reuses *its* extraction folder. Nestsweep's
    updater replaces the exe in place, so a copy launched by an older version (1.0.2-1.0.4 don't
    reset the environment) would run this version's code with the old version's UI, rules and
    DLLs, which then disappear when the old process exits. Each build ships BUILD_VERSION so the
    mismatch can be seen."""
    if not meipass:
        return False
    try:
        with open(os.path.join(meipass, "nestsweep", "BUILD_VERSION"), encoding="utf-8") as f:
            return f.read().strip() != version
    except OSError:
        return True


def fresh_env(base=None) -> dict:
    """Environment for starting a new, independent Nestsweep process."""
    env = dict(os.environ if base is None else base)
    env[RESET] = "1"
    return env


def _fatal(text: str) -> None:
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, "Nestsweep", 0x10)
    except Exception:
        print(text, file=sys.stderr)


def main() -> None:
    from . import __version__
    meipass = getattr(sys, "_MEIPASS", None) if getattr(sys, "frozen", False) else None
    if bundle_mismatch(meipass, __version__):
        if os.environ.get(REEXEC_MARK):
            # Even a fresh start didn't get this build's own files: stop rather than run mixed code.
            _fatal("Nestsweep couldn't start cleanly. Close every Nestsweep window, then start it again. "
                   "If this keeps happening, download Nestsweep again from its GitHub page.")
            sys.exit(1)
        import subprocess
        env = fresh_env()
        env[REEXEC_MARK] = "1"                  # never loop
        subprocess.Popen([sys.executable, *sys.argv[1:]], env=env, close_fds=True,
                         creationflags=0x00000008 | 0x00000200)   # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
        sys.exit(0)
    os.environ.pop(REEXEC_MARK, None)
    from .app import main as app_main
    app_main()


if __name__ == "__main__":
    main()
