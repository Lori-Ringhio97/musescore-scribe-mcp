"""docs/TOOLS.md and the README's tool table say what the server registers."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_the_tool_reference_is_current(tmp_path: Path) -> None:
    from src.tools import omr_available

    ready, reason = omr_available()
    if not ready:
        pytest.skip(f"the page tools are not registered here ({reason}), so the "
                    "reference would differ for a reason unrelated to the code")
    environment = dict(os.environ, PYTHONDONTWRITEBYTECODE="1",
                       MUSESCORE_MCP_WORKSPACE=str(tmp_path / "workspace"))
    result = subprocess.run([sys.executable, "scripts/generate_tool_reference.py",
                             "--check"], cwd=ROOT, env=environment,
                            capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
