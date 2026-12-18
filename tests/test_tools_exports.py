"""The export tools: the format an export is checked as, and new files kept apart.

MuseScore's command line writes the format the output file's extension names,
so the checks that depend on the format - a bitrate, a tempo factor - follow
the extension too. The tools that write a new score from an existing one never
write over that one, and replace an earlier output in one step.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any

import pytest

from src.score.renderer import MuseScoreRenderer
from src.score.workspace import ScoreWorkspace
from src.tools.exports import (
    export_format,
    separate_output,
    setup_export_tools,
    write_beside,
)


class Registry:
    def __init__(self) -> None:
        self.tools: dict[str, Any] = {}

    def tool(self, *args, **kwargs):
        def decorator(func):
            self.tools[func.__name__] = func
            return func
        return decorator


def fake_musescore(folder: Path) -> Path:
    """A command line that records its arguments and writes its output file."""
    script = folder / ("mscore.bat" if os.name == "nt" else "mscore")
    script.write_text('#!/bin/sh\necho "$@" > "$(dirname "$0")/argv.txt"\nprintf x > "$2"\n')
    script.chmod(0o755)
    return script


def export_tools(settings, workspace: ScoreWorkspace) -> dict[str, Any]:
    registry = Registry()
    setup_export_tools(registry, workspace, MuseScoreRenderer(settings), settings)
    return registry.tools


# ------------------------------------------------------------ the format
@pytest.mark.parametrize(("name", "requested", "expected"), [
    ("take.mp3", "pdf", "mp3"),
    ("take.MP3", "pdf", "mp3"),
    ("take.mid", "midi", "mid"),
    ("take.midi", "mid", "midi"),
    ("take.xml", "musicxml", "xml"),
    ("take.png", "png", "png"),
])
def test_the_extension_is_the_format(name, requested, expected) -> None:
    assert export_format(Path(name), requested) == expected


def test_a_named_format_that_disagrees_with_the_extension_is_refused() -> None:
    with pytest.raises(ValueError, match="does not match"):
        export_format(Path("take.pdf"), "mp3")


@pytest.mark.skipif(os.name == "nt", reason="the fake command line is a shell script")
def test_an_mp3_output_path_takes_a_bitrate(tmp_path: Path, make_settings) -> None:
    settings = make_settings(musescore_executable=str(fake_musescore(tmp_path)))
    tools = export_tools(settings, ScoreWorkspace(settings))
    source = tmp_path / "score.mscz"
    source.write_bytes(b"score")
    result = asyncio.run(tools["export_score"](
        source_path=str(source), output_path=str(tmp_path / "take.mp3"), bitrate=192))
    assert result["format"] == "mp3"
    assert "-b 192" in (tmp_path / "argv.txt").read_text()


# --------------------------------------------------- a new file, kept apart
def test_the_source_is_not_an_output(tmp_path: Path) -> None:
    source = tmp_path / "score.mscz"
    source.write_bytes(b"score")
    with pytest.raises(ValueError, match="leaves the source as it is"):
        separate_output(source, tmp_path / "." / "score.mscz")
    separate_output(source, tmp_path / "score-divided.mscz")


@pytest.mark.parametrize("tool", ["divide_score_desk", "add_score_doubling"])
def test_a_desk_or_doubling_is_not_written_over_its_source(tool, tmp_path: Path, settings,
                                                          workspace) -> None:
    source = tmp_path / "score.mscz"
    source.write_bytes(b"the person's score")
    tools = export_tools(settings, workspace)
    arguments: dict[str, Any] = {"source_path": str(source), "output_path": str(source)}
    if tool == "divide_score_desk":
        arguments |= {"staff": 1, "upper_name": "Horn 1", "upper_abbreviation": "Hn. 1",
                      "lower_name": "Horn 2", "lower_abbreviation": "Hn. 2"}
    else:
        arguments |= {"name": "Alto Sax", "abbreviation": "A. Sx.",
                      "instrument": "alto-saxophone", "sources": ["1"], "after": "1"}
    with pytest.raises(ValueError, match="output_path is the source score"):
        asyncio.run(tools[tool](**arguments))
    assert source.read_bytes() == b"the person's score"


def test_a_failed_write_leaves_the_earlier_file(tmp_path: Path) -> None:
    target = tmp_path / "out.mscz"
    target.write_bytes(b"earlier")

    def broken(staging: Path) -> None:
        staging.write_bytes(b"half")
        raise RuntimeError("disk full")

    with pytest.raises(RuntimeError):
        asyncio.run(write_beside(target, broken))
    assert target.read_bytes() == b"earlier"
    assert sorted(item.name for item in tmp_path.iterdir()) == ["out.mscz"]


def test_a_finished_write_replaces_the_file(tmp_path: Path) -> None:
    target = tmp_path / "sub" / "out.mscz"

    def write(staging: Path) -> str:
        assert staging.parent == target.parent
        staging.write_bytes(b"new")
        return "report"

    assert asyncio.run(write_beside(target, write)) == "report"
    assert target.read_bytes() == b"new"
    assert [item.name for item in target.parent.iterdir()] == ["out.mscz"]
