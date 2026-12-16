"""Tests for the standalone executable launcher (`docpipe.launcher`) and `--version` flag."""
import sys
from pathlib import Path

import pytest

from docpipe import __version__
from docpipe.cli import main as cli_main
from docpipe.launcher import app_dir, build_argv, run


def test_cli_version_flag(capsys):
    with pytest.raises(SystemExit) as exc_info:
        cli_main(["--version"])
    # Our sandbox shim or real pytest: check printed version
    out = capsys.readouterr().out
    assert __version__ in out


def test_build_argv_defaults_to_serve_next_to_exe(monkeypatch, tmp_path):
    fake_exe = tmp_path / "RechnungsCheck.exe"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(fake_exe))
    assert app_dir() == tmp_path.resolve()
    argv = build_argv([])
    assert argv == ["serve", "--inbox", str(tmp_path.resolve() / "inbox"), "--out", str(tmp_path.resolve() / "output")]


def test_build_argv_passes_through_explicit_cli_args():
    assert build_argv(["demo"]) == ["demo"]
    assert build_argv(["run", "--no-delivery-note-required"]) == ["run", "--no-delivery-note-required"]


def test_launcher_run_forwards_demo_cleanly(tmp_path):
    inbox = tmp_path / "in"
    out = tmp_path / "out"
    inbox.mkdir()
    assert run(["run", "--inbox", str(inbox), "--out", str(out)]) == 0
