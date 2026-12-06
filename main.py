"""DualAudio entry point.

Usage:
    DualAudio.exe                 start the GUI
    DualAudio.exe --selftest OUT  (build check) import everything, list devices,
                                  open/close the GUI, write a report to OUT, exit
"""

from __future__ import annotations

import logging
import logging.handlers
import sys
import traceback


def _setup_logging() -> None:
    from settings import app_dir
    handler = logging.handlers.RotatingFileHandler(
        app_dir() / "dualaudio.log", maxBytes=512_000, backupCount=1, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(handler)


def _import_soundcard():
    """Import soundcard *before* tkinter so COM is initialised as MTA on the
    main thread, then silence its harmless discontinuity warnings."""
    import soundcard  # noqa: F401
    from audio_engine import suppress_soundcard_warnings
    suppress_soundcard_warnings()
    return soundcard


def _dpi_aware() -> None:
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass


def _single_instance() -> object | None:
    """Return a mutex handle, or None if another DualAudio is already running."""
    try:
        import ctypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.restype = ctypes.c_void_p
        handle = kernel32.CreateMutexW(None, False, "DualAudioSingleInstance")
        if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
            return None
        return handle
    except Exception:
        return True  # not on Windows: no check


def selftest(out_path: str) -> int:
    lines = []
    ok = True
    try:
        sc = _import_soundcard()
        import numpy
        lines.append(f"python {sys.version.split()[0]}  numpy {numpy.__version__}  "
                     f"soundcard {getattr(sc, '__version__', '?')}")
        from audio_engine import AudioEngine
        engine = AudioEngine(sc)
        try:
            devs = engine.list_speakers()
            lines.append(f"speakers: {len(devs)}")
            for d in devs:
                lines.append(f"  - {d.name}{' [default]' if d.is_default else ''}")
        except Exception as exc:  # CI machines may have no audio devices
            lines.append(f"listing speakers failed (ok on headless CI): {exc!r}")
        import tkinter as tk
        import settings as settings_mod
        from gui import App
        root = tk.Tk()
        App(root, engine, settings_mod.Settings())
        root.update()
        root.after(300, root.destroy)
        root.mainloop()
        lines.append("gui: ok")
    except Exception:
        ok = False
        lines.append(traceback.format_exc())
    lines.append("SELFTEST OK" if ok else "SELFTEST FAILED")
    with open(out_path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    return 0 if ok else 1


def main() -> int:
    if len(sys.argv) >= 3 and sys.argv[1] == "--selftest":
        return selftest(sys.argv[2])

    try:
        _setup_logging()
    except Exception:
        pass
    log = logging.getLogger("dualaudio")

    try:
        sc = _import_soundcard()
    except Exception as exc:
        log.exception("soundcard import failed")
        import tkinter as tk
        from tkinter import messagebox
        tk.Tk().withdraw()
        messagebox.showerror("DualAudio", f"Could not initialise Windows audio (WASAPI):\n\n{exc}")
        return 1

    _dpi_aware()
    import tkinter as tk
    from tkinter import messagebox

    mutex = _single_instance()
    if mutex is None:
        tk.Tk().withdraw()
        messagebox.showinfo("DualAudio", "DualAudio is already running.")
        return 0

    from audio_engine import AudioEngine
    from gui import App

    root = tk.Tk()
    try:
        App(root, AudioEngine(sc))
    except Exception as exc:
        log.exception("startup failed")
        messagebox.showerror("DualAudio", f"Startup failed:\n\n{exc}")
        return 1
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
