"""scripts/splice_measures.py never writes over a score it is reading."""

from __future__ import annotations

import importlib.util
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "splice_measures_cli", ROOT / "scripts" / "splice_measures.py")
assert _spec is not None and _spec.loader is not None
splice_measures = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(splice_measures)


def archive(path: Path, body: str) -> bytes:
    with zipfile.ZipFile(path, "w") as bundle:
        bundle.writestr("score.mscx", body)
    return path.read_bytes()


@pytest.mark.parametrize("which", ["into", "source"])
def test_the_output_cannot_be_an_input(tmp_path: Path, monkeypatch, which) -> None:
    into, source = tmp_path / "corrected.mscz", tmp_path / "rebuilt.mscz"
    kept = archive(into, "<museScore/>")
    archive(source, "<museScore/>")
    out = into if which == "into" else source
    monkeypatch.setattr(sys, "argv", ["splice_measures.py", str(into), str(source),
                                      "1", "2", str(tmp_path / "." / out.name)])
    with pytest.raises(SystemExit, match="one of the scores being read"):
        splice_measures.main()
    assert into.read_bytes() == kept
