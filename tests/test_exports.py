"""Exporting a score, and exporting the part each player reads from."""

from __future__ import annotations

import asyncio
import base64
import json
import os
from pathlib import Path

import pytest

from src.errors import MuseScoreExportError
from src.score.exports import (
    ScorePart,
    extract_parts,
    file_name_for,
    is_audio,
    select,
    write_parts,
)
from src.score.renderer import MuseScoreRenderer
from tests.conftest import posix_only


def _fake_executable(tmp_path: Path, body: str) -> Path:
    script = tmp_path / ("mscore.bat" if os.name == "nt" else "mscore")
    if os.name == "nt":  # pragma: no cover - platform specific
        script.write_text(body)
    else:
        script.write_text("#!/bin/sh\n" + body)
        script.chmod(0o755)
    return script


def part(index: int, name: str) -> ScorePart:
    return ScorePart(index=index, name=name, path=Path(f"/tmp/{index}.mscz"))


PARTS = [part(1, "Flauto Piccolo / Flauto Grande"),
         part(6, "Clarinetto 1 (B♭)"),
         part(15, "Trombone 3 / Tuba"),
         part(19, "Violino 1"),
         part(20, "Violino 2")]


# ----------------------------------------------------------------- file naming
def test_a_part_file_is_named_after_its_instrument() -> None:
    assert file_name_for("Violino 1", index=19) == "19-Violino_1"


def test_a_flat_sign_survives_as_a_letter() -> None:
    """"Clarinetto 1 (B♭)" has to become a file name without losing the B flat."""
    assert file_name_for("Clarinetto 1 (B♭)", index=6) == "06-Clarinetto_1_Bb"


def test_a_slash_in_an_instrument_name_does_not_become_a_directory() -> None:
    assert "/" not in file_name_for("Trombone 3 / Tuba", index=15)
    assert file_name_for("Trombone 3 / Tuba", index=15) == "15-Trombone_3_Tuba"


def test_the_index_keeps_two_parts_of_one_name_apart() -> None:
    """Two players can share a printed name; the position in the score cannot."""
    assert file_name_for("Violino 1", index=19) != file_name_for("Violino 1", index=20)


def test_the_index_sorts_the_files_in_score_order() -> None:
    names = [file_name_for(item.name, index=item.index) for item in PARTS]
    assert names == sorted(names)


def test_a_name_with_nothing_usable_in_it_still_gets_a_file_name() -> None:
    assert file_name_for("♭♯", index=3).startswith("03-")


# ------------------------------------------------------------------- selecting
def test_no_selection_means_every_part() -> None:
    assert select(PARTS, None) == PARTS
    assert select(PARTS, []) == PARTS


def test_a_part_is_found_by_name() -> None:
    assert [item.name for item in select(PARTS, ["Violino 1"])] == ["Violino 1"]


def test_matching_ignores_case_and_the_decorations() -> None:
    """"clarinetto 1" has to find "Clarinetto 1 (B♭)" - nobody types the flat."""
    assert [item.index for item in select(PARTS, ["clarinetto 1"])] == [6]


def test_a_part_is_found_by_its_position_in_the_score() -> None:
    assert [item.name for item in select(PARTS, ["19"])] == ["Violino 1"]


def test_the_selection_comes_back_in_score_order() -> None:
    chosen = select(PARTS, ["Violino 2", "clarinetto 1"])
    assert [item.index for item in chosen] == [6, 20]


def test_a_part_asked_for_twice_is_exported_once() -> None:
    assert len(select(PARTS, ["Violino 1", "19"])) == 1


def test_a_name_that_matches_nothing_says_what_is_available() -> None:
    with pytest.raises(MuseScoreExportError) as excinfo:
        select(PARTS, ["Oboe 1"])
    assert excinfo.value.details["not_found"] == ["Oboe 1"]
    assert "Violino 1" in excinfo.value.details["available"]


def test_a_prefix_shorter_than_three_letters_is_not_a_match() -> None:
    """Otherwise "V" would select every string part in the score."""
    with pytest.raises(MuseScoreExportError):
        select(PARTS, ["V"])


# ------------------------------------------------------------- writing to disk
def _payload(*names: str) -> dict:
    return {"parts": list(names),
            "partsBin": [base64.b64encode(f"file for {name}".encode()).decode()
                         for name in names]}


def test_each_part_is_written_as_its_own_musescore_file(tmp_path: Path) -> None:
    written = write_parts(_payload("Flauto 1", "Violino 1"),
                          tmp_path / "score.mscz", tmp_path / "parts")
    assert [item.name for item in written] == ["Flauto 1", "Violino 1"]
    assert written[0].path.read_bytes() == b"file for Flauto 1"
    assert written[1].path.name == "02-Violino_1.mscz"


def test_a_payload_with_no_parts_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(MuseScoreExportError):
        write_parts({"parts": [], "partsBin": []}, tmp_path / "s.mscz", tmp_path / "p")


def test_a_payload_that_does_not_line_up_is_an_error(tmp_path: Path) -> None:
    payload = _payload("Flauto 1", "Violino 1")
    payload["partsBin"] = payload["partsBin"][:1]
    with pytest.raises(MuseScoreExportError):
        write_parts(payload, tmp_path / "s.mscz", tmp_path / "p")


# ------------------------------------------------------------------- the CLI
@posix_only
def test_the_parts_json_is_found_past_the_startup_banner(tmp_path: Path,
                                                         make_settings) -> None:
    """MuseScore prints its library paths before the JSON it was asked for."""
    payload = json.dumps(_payload("Flauto 1"))
    script = _fake_executable(tmp_path, f"echo /lib/libjack.so.0\ncat <<'EOF'\n{payload}\nEOF\n")
    renderer = MuseScoreRenderer(make_settings(musescore_executable=str(script)))
    parts = asyncio.run(extract_parts(renderer, tmp_path / "score.mscz",
                                      tmp_path / "parts"))
    assert [item.name for item in parts] == ["Flauto 1"]
    assert parts[0].path.read_bytes() == b"file for Flauto 1"


def test_a_cli_that_returns_no_json_is_reported(tmp_path: Path, make_settings) -> None:
    script = _fake_executable(tmp_path, "echo nothing useful\n")
    renderer = MuseScoreRenderer(make_settings(musescore_executable=str(script)))
    with pytest.raises(MuseScoreExportError):
        asyncio.run(renderer.score_parts(tmp_path / "score.mscz"))


@posix_only
def test_a_bitrate_reaches_the_command_line(tmp_path: Path, make_settings) -> None:
    script = _fake_executable(
        tmp_path, 'echo "$@" > "$(dirname "$0")/argv.txt"\nprintf x > "$2"\n')
    renderer = MuseScoreRenderer(make_settings(musescore_executable=str(script)))
    asyncio.run(renderer.export(tmp_path / "in.mscz", tmp_path / "out.mp3",
                                bitrate=192))
    assert "-b 192" in (tmp_path / "argv.txt").read_text()


@posix_only
def test_no_bitrate_leaves_the_command_line_alone(tmp_path: Path,
                                                  make_settings) -> None:
    script = _fake_executable(
        tmp_path, 'echo "$@" > "$(dirname "$0")/argv.txt"\nprintf x > "$2"\n')
    renderer = MuseScoreRenderer(make_settings(musescore_executable=str(script)))
    asyncio.run(renderer.export(tmp_path / "in.mscz", tmp_path / "out.pdf"))
    assert "-b" not in (tmp_path / "argv.txt").read_text()


def test_the_audio_formats_are_the_ones_that_take_a_bitrate() -> None:
    assert is_audio("mp3") and is_audio(".MP3") and is_audio("wav")
    assert not is_audio("pdf") and not is_audio("musicxml")
