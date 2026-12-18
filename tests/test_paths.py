from __future__ import annotations

import pytest

from src.config import Settings
from src.errors import PathNotAllowedError


def test_path_allowlist(tmp_path, monkeypatch) -> None:
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    monkeypatch.setenv("MUSESCORE_MCP_WORKSPACE", str(allowed / "workspace"))
    monkeypatch.setenv("MUSESCORE_MCP_ALLOWED_ROOTS", str(allowed))
    settings = Settings.from_env()
    assert settings.resolve_allowed_path(allowed / "out.pdf") == (allowed / "out.pdf").resolve()
    with pytest.raises(PathNotAllowedError):
        settings.resolve_allowed_path(tmp_path.parent / "outside.pdf")


def test_bridge_output_format_preserves_musicxml_suffixes(tmp_path) -> None:
    from src.score.formats import output_format_for_path

    assert output_format_for_path(tmp_path / "part.xml") == "xml"
    assert output_format_for_path(tmp_path / "part.musicxml") == "musicxml"
    assert output_format_for_path(tmp_path / "part.mxl") == "mxl"
    assert output_format_for_path(tmp_path / "part.xml", "musicxml") == "xml"
    with pytest.raises(ValueError):
        output_format_for_path(tmp_path / "part.pdf", "musicxml")


def test_a_missing_file_is_named_as_missing_with_the_folder_that_is_gone(
        tmp_path, monkeypatch) -> None:
    """A client shows only the error's text, so a bare path must not be all of it."""
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    monkeypatch.setenv("MUSESCORE_MCP_WORKSPACE", str(allowed / "workspace"))
    monkeypatch.setenv("MUSESCORE_MCP_ALLOWED_ROOTS", str(allowed))
    settings = Settings.from_env()
    with pytest.raises(FileNotFoundError, match=r"No such file or folder: .*score\.mscz$"):
        settings.resolve_allowed_path(allowed / "score.mscz", must_exist=True)
    with pytest.raises(FileNotFoundError, match=r"the folder .*moved is missing"):
        settings.resolve_allowed_path(allowed / "moved" / "score.mscz", must_exist=True)
