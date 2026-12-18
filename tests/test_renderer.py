"""MuseScore command-line rendering and export."""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from src.errors import MuseScoreExecutableNotFound, MuseScoreExportError
from src.score.musicxml import write_musicxml
from src.score.renderer import MuseScoreRenderer
from tests.conftest import build_score, note, posix_only, real_musescore

ROOT = Path(__file__).resolve().parents[1]


def _fake_executable(tmp_path: Path, body: str) -> Path:
    """Create a stand-in MuseScore CLI so failure paths can be exercised."""
    script = tmp_path / ("mscore.bat" if os.name == "nt" else "mscore")
    if os.name == "nt":  # pragma: no cover - platform specific
        script.write_text(body)
    else:
        script.write_text("#!/bin/sh\n" + body)
        script.chmod(0o755)
    return script


# ------------------------------------------------------------ executable lookup
def test_missing_executable_is_reported_with_the_candidates(make_settings) -> None:
    renderer = MuseScoreRenderer(make_settings(musescore_candidates=("definitely-not-here",)))
    with pytest.raises(MuseScoreExecutableNotFound) as excinfo:
        renderer.find_executable()
    assert "MUSESCORE_EXECUTABLE" in str(excinfo.value)
    assert excinfo.value.details["checked"] == ["definitely-not-here"]


def test_explicit_executable_wins(tmp_path: Path, make_settings) -> None:
    script = _fake_executable(tmp_path, 'exit 0\n')
    renderer = MuseScoreRenderer(make_settings(musescore_executable=str(script)))
    assert renderer.find_executable() == str(script.resolve())


def test_candidate_on_path_is_found(tmp_path: Path, make_settings, monkeypatch) -> None:
    script = _fake_executable(tmp_path, 'exit 0\n')
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ.get("PATH", ""))
    renderer = MuseScoreRenderer(make_settings(musescore_candidates=(script.name,)))
    assert Path(renderer.find_executable()).name == script.name


# ------------------------------------------------------------------- exporting
@posix_only
def test_export_reports_the_written_file(tmp_path: Path, make_settings) -> None:
    script = _fake_executable(
        tmp_path,
        'while [ $# -gt 0 ]; do if [ "$1" = "-o" ]; then shift; out="$1"; fi; shift; done\n'
        'printf "PDFDATA" > "$out"\nexit 0\n',
    )
    renderer = MuseScoreRenderer(make_settings(musescore_executable=str(script)))
    source = tmp_path / "in.musicxml"
    source.write_text("<score-partwise/>")
    target = tmp_path / "renders" / "out.pdf"
    result = asyncio.run(renderer.export(source, target))
    assert result["success"] is True
    assert result["format"] == "pdf"
    assert result["bytes"] == len("PDFDATA")
    assert result["output_path"] == str(target)
    assert target.exists()


@posix_only
def test_export_creates_the_output_directory(tmp_path: Path, make_settings) -> None:
    script = _fake_executable(
        tmp_path,
        'while [ $# -gt 0 ]; do if [ "$1" = "-o" ]; then shift; out="$1"; fi; shift; done\n'
        'printf "X" > "$out"\nexit 0\n',
    )
    renderer = MuseScoreRenderer(make_settings(musescore_executable=str(script)))
    source = tmp_path / "in.musicxml"
    source.write_text("<score-partwise/>")
    target = tmp_path / "a" / "b" / "c" / "out.png"
    asyncio.run(renderer.export(source, target))
    assert target.exists()


def test_export_failure_includes_the_diagnostics(tmp_path: Path, make_settings) -> None:
    script = _fake_executable(tmp_path, 'echo "boom" >&2\nexit 3\n')
    renderer = MuseScoreRenderer(make_settings(musescore_executable=str(script)))
    source = tmp_path / "in.musicxml"
    source.write_text("<score-partwise/>")
    with pytest.raises(MuseScoreExportError) as excinfo:
        asyncio.run(renderer.export(source, tmp_path / "out.pdf"))
    details = excinfo.value.details
    assert details["returncode"] == 3
    assert "boom" in details["stderr"]
    assert details["command"][0] == str(script.resolve())


@posix_only
def test_export_failure_with_output_that_is_not_utf8_is_still_reported(
        tmp_path: Path, make_settings) -> None:
    """A byte MuseScore's log cannot decode is replaced, not raised."""
    script = _fake_executable(tmp_path, "printf 'bad \\377\\376 byte' >&2\nexit 3\n")
    renderer = MuseScoreRenderer(make_settings(musescore_executable=str(script)))
    source = tmp_path / "in.musicxml"
    source.write_text("<score-partwise/>")
    with pytest.raises(MuseScoreExportError) as excinfo:
        asyncio.run(renderer.export(source, tmp_path / "out.pdf"))
    assert "bad" in excinfo.value.details["stderr"]
    assert "\ufffd" in excinfo.value.details["stderr"]


def test_export_reports_a_missing_output_even_on_success(tmp_path: Path, make_settings) -> None:
    """A zero exit code is not evidence that a file was produced."""
    script = _fake_executable(tmp_path, "exit 0\n")
    renderer = MuseScoreRenderer(make_settings(musescore_executable=str(script)))
    source = tmp_path / "in.musicxml"
    source.write_text("<score-partwise/>")
    with pytest.raises(MuseScoreExportError, match="did not produce"):
        asyncio.run(renderer.export(source, tmp_path / "missing.pdf"))


PAGES = (
    'while [ $# -gt 0 ]; do if [ "$1" = "-o" ]; then shift; out="$1"; fi; shift; done\n'
    'stem="${out%.*}"; ext="${out##*.}"\n'
    'i=1; while [ $i -le @PAGES@ ]; do printf "page$i-new" > "$stem-$i.$ext"; i=$((i+1)); done\n'
    'exit @CODE@\n'
)


def _pages(pages: int, code: int) -> str:
    """A stand-in MuseScore that writes ``pages`` numbered pages, then exits."""
    return PAGES.replace("@PAGES@", str(pages)).replace("@CODE@", str(code))


@posix_only
def test_pages_left_by_a_longer_earlier_render_are_not_reported(
        tmp_path: Path, make_settings) -> None:
    """Five pages before, three now: pages 4 and 5 are not this render's."""
    script = _fake_executable(tmp_path, _pages(3, 0))
    renderer = MuseScoreRenderer(make_settings(musescore_executable=str(script)))
    source = tmp_path / "in.mscz"
    source.write_text("x")
    target = tmp_path / "out" / "score.png"
    target.parent.mkdir()
    for page in range(1, 6):
        (target.parent / f"score-{page}.png").write_text(f"page{page}-old")
    result = asyncio.run(renderer.export(source, target))
    assert [Path(p).name for p in result["output_paths"]] == \
        ["score-1.png", "score-2.png", "score-3.png"]
    assert result["pages"] == 3
    assert [Path(p).name for p in result["stale_paths"]] == ["score-4.png", "score-5.png"]
    assert (target.parent / "score-5.png").exists(), "an earlier file is never deleted"


@posix_only
def test_a_single_file_left_from_before_does_not_hide_the_pages(
        tmp_path: Path, make_settings) -> None:
    """``score.png`` from an older export must not stand in for this one's pages."""
    script = _fake_executable(tmp_path, _pages(2, 0))
    renderer = MuseScoreRenderer(make_settings(musescore_executable=str(script)))
    source = tmp_path / "in.mscz"
    source.write_text("x")
    target = tmp_path / "score.png"
    target.write_text("an old single image")
    result = asyncio.run(renderer.export(source, target))
    assert [Path(p).name for p in result["output_paths"]] == ["score-1.png", "score-2.png"]
    assert result["paginated"] is True
    assert result["stale_paths"] == [str(target)]


def test_nothing_new_written_is_a_failure_even_with_old_files_there(
        tmp_path: Path, make_settings) -> None:
    script = _fake_executable(tmp_path, "exit 0\n")
    renderer = MuseScoreRenderer(make_settings(musescore_executable=str(script)))
    source = tmp_path / "in.mscz"
    source.write_text("x")
    target = tmp_path / "score.pdf"
    target.write_text("an older export")
    with pytest.raises(MuseScoreExportError, match="did not produce"):
        asyncio.run(renderer.export(source, target))


@posix_only
def test_an_export_written_before_a_crash_on_exit_succeeds_with_a_warning(
        tmp_path: Path, make_settings) -> None:
    """MuseScore 4.7 can write the file and then abort while shutting down."""
    script = _fake_executable(tmp_path, _pages(1, 134))
    renderer = MuseScoreRenderer(make_settings(musescore_executable=str(script)))
    source = tmp_path / "in.mscz"
    source.write_text("x")
    result = asyncio.run(renderer.export(source, tmp_path / "score.png"))
    assert result["success"] is True
    assert "134" in result["warning"]


def test_export_timeout_is_reported(tmp_path: Path, make_settings) -> None:
    script = _fake_executable(tmp_path, "sleep 5\n")
    renderer = MuseScoreRenderer(
        make_settings(musescore_executable=str(script), export_timeout_seconds=0.5)
    )
    source = tmp_path / "in.musicxml"
    source.write_text("<score-partwise/>")
    with pytest.raises(MuseScoreExportError, match="timed out"):
        asyncio.run(renderer.export(source, tmp_path / "out.pdf"))


@posix_only
def test_non_executable_candidate_is_not_treated_as_the_binary(
    tmp_path: Path, make_settings
) -> None:
    broken = tmp_path / "not-executable"
    broken.write_text("not a program")
    if os.name != "nt":
        broken.chmod(0o644)
    renderer = MuseScoreRenderer(
        make_settings(musescore_executable=str(broken), musescore_candidates=())
    )
    with pytest.raises(MuseScoreExecutableNotFound):
        renderer.find_executable()


@pytest.mark.skipif(os.name == "nt", reason="POSIX exec semantics")
def test_export_launch_failure_is_reported(tmp_path: Path, make_settings) -> None:
    # An executable file that is not a valid program makes exec fail, which must
    # surface as an export error rather than as a crash.
    broken = tmp_path / "garbage"
    broken.write_bytes(b"\x00\x01\x02not a program")
    broken.chmod(0o755)
    renderer = MuseScoreRenderer(make_settings(musescore_executable=str(broken)))
    source = tmp_path / "in.musicxml"
    source.write_text("<score-partwise/>")
    with pytest.raises(MuseScoreExportError, match="launch MuseScore"):
        asyncio.run(renderer.export(source, tmp_path / "out.pdf"))


# ------------------------------------------------- real MuseScore, when present
REAL_MUSESCORE = real_musescore()
requires_musescore = pytest.mark.skipif(
    REAL_MUSESCORE is None, reason="no MuseScore command-line binary available"
)


@requires_musescore
@pytest.mark.parametrize("suffix", [".pdf", ".png", ".musicxml", ".mid"])
def test_real_musescore_renders_a_generated_score(
    tmp_path: Path, make_settings, suffix: str
) -> None:
    settings = make_settings(
        musescore_executable=REAL_MUSESCORE, export_timeout_seconds=300
    )
    score = build_score(instruments=["flute", "piano"], measures=4, document_id="render")
    score.parts[0].measures[0].events = [note("n1", "G", 5, duration="1/1")]
    source = tmp_path / "render.musicxml"
    write_musicxml(score, source)
    target = tmp_path / f"render{suffix}"
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    result = asyncio.run(MuseScoreRenderer(settings).export(source, target))
    assert result["success"] is True
    assert result["pages"] >= 1
    produced = [Path(item) for item in result["output_paths"]]
    assert produced and all(item.exists() and item.stat().st_size for item in produced)
    first = produced[0].read_bytes()
    # Structural sanity checks on the container, not image recognition.
    if suffix == ".pdf":
        assert first.startswith(b"%PDF")
        assert result["paginated"] is False
    if suffix == ".png":
        assert first.startswith(b"\x89PNG")
        # MuseScore writes one PNG per page as "<stem>-<n>.png".
        assert result["paginated"] is True
        assert produced[0].name.endswith("-1.png")
    if suffix == ".mid":
        assert first.startswith(b"MThd")
    if suffix == ".musicxml":
        assert b"score-partwise" in first


@requires_musescore
def test_real_musescore_renders_a_measure_range(tmp_path: Path, make_settings) -> None:
    from src.score.musicxml import subset_score

    settings = make_settings(
        musescore_executable=REAL_MUSESCORE, export_timeout_seconds=300
    )
    score = build_score(instruments=["violin"], measures=8, document_id="range")
    subset = subset_score(score, 3, 5)
    source = tmp_path / "range.musicxml"
    write_musicxml(subset, source)
    full_source = tmp_path / "full.musicxml"
    write_musicxml(score, full_source)
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    renderer = MuseScoreRenderer(settings)
    ranged = asyncio.run(renderer.export(source, tmp_path / "range.pdf"))
    full = asyncio.run(renderer.export(full_source, tmp_path / "full.pdf"))
    for result in (ranged, full):
        assert result["bytes"] > 0
        assert Path(result["output_path"]).read_bytes().startswith(b"%PDF")
    # The excerpt really is a three-measure score, and its own MusicXML says so.
    assert len(subset.parts[0].measures) == 3
    assert [m.number for m in subset.parts[0].measures] == [3, 4, 5]


@requires_musescore
def test_real_musescore_reports_page_files_for_svg(tmp_path: Path, make_settings) -> None:
    settings = make_settings(
        musescore_executable=REAL_MUSESCORE, export_timeout_seconds=300
    )
    score = build_score(instruments=["flute"], measures=2, document_id="svg")
    source = tmp_path / "svg.musicxml"
    write_musicxml(score, source)
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    result = asyncio.run(MuseScoreRenderer(settings).export(source, tmp_path / "out.svg"))
    assert result["pages"] >= 1
    assert all(Path(item).exists() for item in result["output_paths"])
    assert b"<svg" in Path(result["output_path"]).read_bytes()


@requires_musescore
def test_real_musescore_rejects_an_unwritable_target(tmp_path: Path, make_settings) -> None:
    settings = make_settings(
        musescore_executable=REAL_MUSESCORE, export_timeout_seconds=120
    )
    score = build_score(instruments=["flute"], measures=1, document_id="bad")
    source = tmp_path / "bad.musicxml"
    write_musicxml(score, source)
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    with pytest.raises(MuseScoreExportError):
        asyncio.run(
            MuseScoreRenderer(settings).export(source, tmp_path / "out.unsupportedformat")
        )
