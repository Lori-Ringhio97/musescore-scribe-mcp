"""scripts/check_server_startup.py finds a console script that is not on PATH.

CI installs the package into a virtual environment and runs its interpreter by
path, without activating it, so the console script sits beside the interpreter
and nowhere on PATH.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "check_server_startup", ROOT / "scripts" / "check_server_startup.py")
assert _spec is not None and _spec.loader is not None
check_server_startup = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check_server_startup)


def test_the_script_beside_the_interpreter_is_found(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / "python").write_text("")
    script = tmp_path / "musescore-mcp"
    script.write_text("")
    monkeypatch.setattr(sys, "executable", str(tmp_path / "python"))
    monkeypatch.setenv("PATH", "")
    assert check_server_startup.console_script("musescore-mcp") == str(script)


def test_a_windows_script_beside_the_interpreter_is_found(tmp_path: Path,
                                                          monkeypatch) -> None:
    script = tmp_path / "musescore-mcp.exe"
    script.write_text("")
    monkeypatch.setattr(sys, "executable", str(tmp_path / "python.exe"))
    monkeypatch.setenv("PATH", "")
    assert check_server_startup.console_script("musescore-mcp") == str(script)


def test_a_missing_script_is_none(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(sys, "executable", str(tmp_path / "python"))
    monkeypatch.setenv("PATH", "")
    assert check_server_startup.console_script("musescore-mcp") is None
