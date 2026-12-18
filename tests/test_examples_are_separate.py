"""The worked examples are a layer on top of the plugin, never part of it.

An ``examples/`` folder, where one is kept, holds worked transcriptions: their
bars, their tables, the throwaway tools built around one scan. The plugin must
not depend on any of it - not import it, not ship it - so that deleting the
folder changes nothing and nothing specific to one piece leaks into the code
that has to work for the next one.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
IMPORTS_AN_EXAMPLE = re.compile(r"^\s*(from|import)\s+(examples|transcribe)\b", re.M)


def _plugin_sources() -> list[Path]:
    return [ROOT / "server.py", *sorted((ROOT / "src").rglob("*.py")),
            *sorted((ROOT / "tests").rglob("*.py")),
            *sorted((ROOT / "scripts").rglob("*.py"))]


def test_no_plugin_module_imports_an_example() -> None:
    offenders = [str(path.relative_to(ROOT)) for path in _plugin_sources()
                 if IMPORTS_AN_EXAMPLE.search(path.read_text(encoding="utf-8"))]
    assert offenders == []


def test_the_package_does_not_ship_the_examples() -> None:
    # read with a pattern rather than tomllib, which Python 3.10 does not have
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    listed = re.search(r"^packages\s*=\s*\[([^\]]*)\]", text, re.M)
    modules = re.search(r"^py-modules\s*=\s*\[([^\]]*)\]", text, re.M)
    packages = re.findall(r'"([^"]+)"', listed.group(1)) if listed else []
    assert packages and all(name == "src" or name.startswith("src.") for name in packages)
    assert modules and re.findall(r'"([^"]+)"', modules.group(1)) == ["server"]


def test_every_example_is_documented() -> None:
    examples = ROOT / "examples"
    if not examples.is_dir():
        pytest.skip("a release archive ships without the examples")
    assert (examples / "README.md").is_file()
    index = (examples / "README.md").read_text(encoding="utf-8")
    for folder in sorted(p for p in examples.iterdir()
                         if p.is_dir() and not p.name.startswith(("_", "."))):
        assert (folder / "README.md").is_file(), f"{folder.name} has no README"
        assert f"{folder.name}/" in index, f"{folder.name} is missing from examples/README.md"


def test_no_score_or_scan_is_stored_with_the_examples() -> None:
    """The scans and the musicians' files belong to their owners."""
    stored = [str(p.relative_to(ROOT)) for p in (ROOT / "examples").rglob("*")
              if p.suffix.lower() in {".mscz", ".mscx", ".pdf", ".png", ".jpg", ".jpeg"}]
    assert stored == []
