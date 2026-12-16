"""Standalone executable entry point for RechnungsCheck (PyInstaller).

- Double-clicking RechnungsCheck.exe (no arguments) starts the local browser UI
  and stores inbox/ and output/ right next to the executable.
- Passing CLI arguments (e.g. `RechnungsCheck.exe demo` or `RechnungsCheck.exe run ...`)
  forwards directly to the standard CLI.
"""
from __future__ import annotations

import sys
import traceback
from pathlib import Path
from typing import Optional

from docpipe.cli import main as cli_main


def app_dir() -> Path:
    """Directory beside the frozen .exe when packaged, or the current working directory otherwise."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path.cwd()


def build_argv(raw_argv: Optional[list[str]] = None) -> list[str]:
    args = list(sys.argv[1:] if raw_argv is None else raw_argv)
    if args:
        return args
    base = app_dir()
    return ["serve", "--inbox", str(base / "inbox"), "--out", str(base / "output")]


def _pause_if_interactive() -> None:
    try:
        if getattr(sys, "frozen", False) and sys.stdin is not None and sys.stdin.isatty():
            input("\nPress Enter to close...")
    except Exception:
        pass


def run(raw_argv: Optional[list[str]] = None) -> int:
    argv = build_argv(raw_argv)
    try:
        rc = cli_main(argv)
    except SystemExit as exc:
        code = exc.code
        rc = code if isinstance(code, int) else (0 if code is None else 1)
    except Exception:
        traceback.print_exc()
        rc = 1
    if rc != 0 and not (sys.argv[1:] if raw_argv is None else raw_argv):
        _pause_if_interactive()
    return rc


if __name__ == "__main__":
    raise SystemExit(run())
