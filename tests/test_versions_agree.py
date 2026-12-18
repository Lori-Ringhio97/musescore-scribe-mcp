"""One release, one version number, wherever it is written."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _project() -> str:
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    return re.search(r'^version\s*=\s*"([^"]+)"', text, re.M).group(1)


def test_the_server_bridge_and_package_agree() -> None:
    server = re.search(r'^SERVER_VERSION = "([^"]+)"',
                       (ROOT / "server.py").read_text(encoding="utf-8"), re.M).group(1)
    bridge = re.search(r'^\s*version:\s*"([^"]+)"',
                       (ROOT / "musescore-mcp-websocket.qml").read_text(encoding="utf-8"),
                       re.M).group(1)
    package = re.search(r'^__version__ = "([^"]+)"',
                        (ROOT / "src" / "__init__.py").read_text(encoding="utf-8"),
                        re.M).group(1)
    assert server == bridge == package == _project()


def test_the_changelog_describes_this_version() -> None:
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    first = re.search(r"^## (\S+)", changelog, re.M).group(1)
    assert first == _project()
