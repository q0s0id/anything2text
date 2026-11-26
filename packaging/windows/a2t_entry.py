"""PyInstaller entry point for the Windows a2t.exe (same CLI as `python -m a2t`)."""
import multiprocessing
import sys

if __name__ == "__main__":
    multiprocessing.freeze_support()
    for _s in (sys.stdout, sys.stderr):  # Windows consoles default to a legacy code page; always emit UTF-8
        try:
            _s.reconfigure(encoding="utf-8", errors="replace", newline="\n")
        except Exception:
            pass
    from a2t.cli import main
    sys.exit(main())
