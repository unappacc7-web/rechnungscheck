"""Build the standalone Windows executable dist/RechnungsCheck.exe with PyInstaller.

Usage (from repository root):
    python scripts/build_exe.py

Requires:
    pip install -e ".[build]"
"""
from __future__ import annotations

import hashlib
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENTRY = ROOT / "src" / "docpipe" / "launcher.py"
DIST_DIR = ROOT / "dist"
BUILD_DIR = ROOT / "build"
EXE_NAME = "RechnungsCheck"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onefile",
        "--console",
        "--name", EXE_NAME,
        "--paths", str(ROOT / "src"),
        # Runtime data & metadata needed by schwifty / pycountry
        "--collect-data", "schwifty",
        "--copy-metadata", "schwifty",
        "--collect-data", "pycountry",
        "--copy-metadata", "pycountry",
        # python-stdnum imports country VAT validators dynamically (e.g. stdnum.eu.vat -> stdnum.at.uid)
        "--collect-submodules", "stdnum",
        "--collect-data", "stdnum",
        # Pydantic v2 core & validators
        "--collect-submodules", "pydantic",
        "--hidden-import", "pydantic_core",
        str(ENTRY),
    ]
    print("Running:", " ".join(cmd))
    res = subprocess.run(cmd, cwd=ROOT)
    if res.returncode != 0:
        return res.returncode

    exe_path = DIST_DIR / (f"{EXE_NAME}.exe" if sys.platform == "win32" else EXE_NAME)
    if not exe_path.is_file():
        print(f"ERROR: Expected output binary not found at {exe_path}")
        return 1

    digest = sha256_file(exe_path)
    sha_path = DIST_DIR / f"{exe_path.name}.sha256"
    sha_path.write_text(f"{digest}  {exe_path.name}\n", encoding="utf-8")
    size_mb = exe_path.stat().st_size / (1024 * 1024)
    print(f"\nBuilt:   {exe_path} ({size_mb:.1f} MB)")
    print(f"SHA-256: {digest} (saved to {sha_path})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
