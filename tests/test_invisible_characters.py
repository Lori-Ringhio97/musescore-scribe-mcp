"""No invisible characters in what reaches the model.

The method documents are served verbatim by ``get_transcription_method``, the
tool descriptions and parameter descriptions go into every client's context,
and the README is what a person copies commands from. A zero-width or
direction-changing character hidden in any of them can make text read
differently to a model than to the person reviewing it. Visible music symbols
(the flat, the sharp, the natural, the fermata) are fine.
"""

from __future__ import annotations

import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCANNED = ("README.md", "CHANGELOG.md", "COMPATIBILITY.md", "GUI_TEST_RESULTS.md",
           "musescore-mcp-websocket.qml", "server.py")


def _suspicious(char: str) -> bool:
    code = ord(char)
    if char in "\t\n\r":
        return False
    return (unicodedata.category(char) in ("Cf", "Co", "Cs")   # format, private, surrogate
            or 0xFE00 <= code <= 0xFE0F                          # variation selectors
            or 0xE0000 <= code <= 0xE01EF                        # tags and selectors
            or (unicodedata.category(char) == "Cc"))


def _files() -> list[Path]:
    return ([ROOT / name for name in SCANNED]
            + sorted((ROOT / "docs").glob("*.md"))
            + sorted((ROOT / "src").rglob("*.py"))
            + sorted((ROOT / "scripts").rglob("*.py"))
            + sorted((ROOT / "examples").rglob("*.md")))


def test_no_hidden_characters_in_documents_or_code() -> None:
    found = []
    for path in _files():
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            for char in line:
                if _suspicious(char):
                    found.append(f"{path.relative_to(ROOT)}:{number}: U+{ord(char):04X} "
                                 f"{unicodedata.name(char, 'unnamed')}")
    assert found == []


def test_the_check_would_catch_one() -> None:
    assert _suspicious("​") and _suspicious("‮") and _suspicious("\U000e0041")
    assert not any(_suspicious(char) for char in "♭♯♮𝄐 è ü — ·")
