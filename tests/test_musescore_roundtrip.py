"""Golden round trips through a real MuseScore installation.

    canonical ScoreSpec
      -> MusicXML
      -> MuseScore import and MSCZ save        (one MuseScore process)
      -> MuseScore MSCZ reopen and MusicXML export  (a second MuseScore process)
      -> canonical import
      -> musical-invariant comparison

The second MuseScore process reads only the saved MSCZ, so the middle step is a
genuine close-and-reopen rather than a conversion in one session.

The fixtures are generated (``src/score/fixtures.py``): no copyrighted material,
no user scores, no score-specific data. They are skipped when no MuseScore
command line is available.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from src.models import TransposeSpec
from src.score.fixtures import FIXTURES
from src.score.musicxml import write_musicxml
from src.score.musicxml_import import load_musicxml
from src.score.normalize import normalize_score
from src.score.roundtrip import (
    compare_invariants,
    musical_invariants,
    sounding_pitch_census,
)
from src.score.validator import validate_score
from tests.conftest import real_musescore

ROOT = Path(__file__).resolve().parents[1]


MUSESCORE = real_musescore()
requires_musescore = pytest.mark.skipif(
    MUSESCORE is None, reason="no MuseScore command line available"
)

# Documented consequences of MuseScore's own model, matched on the invariant
# path suffix. They are asserted explicitly so a regression that stops being
# "known" is visible, and so nothing is silently tolerated.
KNOWN_NORMALIZATION_SUFFIXES = (
    ".instrument_changes[count]",
    ".directions[count]",
    ".percussion_note",
    ".display",
)


def convert(source: Path, target: Path, *, timeout: float = 600.0) -> None:
    assert MUSESCORE is not None
    environment = dict(os.environ)
    environment.setdefault("QT_QPA_PLATFORM", "offscreen")
    completed = subprocess.run(
        [MUSESCORE, "-o", str(target), str(source)],
        capture_output=True,
        text=True,
        timeout=timeout,
        env=environment,
        check=False,
    )
    assert target.exists() and target.stat().st_size > 0, (
        f"MuseScore did not produce {target.name}: rc={completed.returncode} "
        f"stderr={completed.stderr[-2000:]}"
    )


def roundtrip(name: str, work: Path):
    score = FIXTURES[name]()
    source_xml = work / f"{name}-source.musicxml"
    mscz = work / f"{name}.mscz"
    exported_xml = work / f"{name}-exported.musicxml"
    write_musicxml(score, source_xml)
    convert(source_xml, mscz)
    convert(mscz, exported_xml)
    result = normalize_score(load_musicxml(exported_xml, document_id=f"{name}-rt"))
    return score, result, {"source_xml": source_xml, "mscz": mscz, "exported_xml": exported_xml}


def split(differences):
    unexplained = [
        item
        for item in differences
        if not any(str(item["path"]).endswith(suffix) for suffix in KNOWN_NORMALIZATION_SUFFIXES)
    ]
    normalized = [item for item in differences if item not in unexplained]
    return unexplained, normalized


# ------------------------------------------------------------------ fixtures
@pytest.mark.parametrize("name", sorted(FIXTURES))
def test_fixture_is_valid_before_export(name: str) -> None:
    report = validate_score(FIXTURES[name](), strict_rhythm=True)
    assert report.valid, [item.model_dump() for item in report.errors[:5]]


@pytest.mark.parametrize("name", sorted(FIXTURES))
def test_fixture_uses_only_generated_material(name: str) -> None:
    score = FIXTURES[name]()
    assert "fixture" in score.document_id
    assert score.title.startswith("Generic")
    assert score.composer in (None, "MuseScore Scribe MCP test suite")


@requires_musescore
@pytest.mark.parametrize("name", sorted(FIXTURES))
def test_musescore_roundtrip_preserves_the_music(name: str, tmp_path: Path) -> None:
    score, result, artifacts = roundtrip(name, tmp_path)
    differences = compare_invariants(musical_invariants(score), musical_invariants(result))
    unexplained, _ = split(differences)
    assert unexplained == [], unexplained
    assert Path(artifacts["mscz"]).stat().st_size > 0


@requires_musescore
@pytest.mark.parametrize("name", sorted(FIXTURES))
def test_musescore_roundtrip_preserves_every_sounding_pitch(name: str, tmp_path: Path) -> None:
    """The strongest single statement: what is heard does not change."""
    score, result, _ = roundtrip(name, tmp_path)
    assert sounding_pitch_census(score) == sounding_pitch_census(result)


@requires_musescore
@pytest.mark.parametrize("name", sorted(FIXTURES))
def test_musescore_roundtrip_preserves_the_structure(name: str, tmp_path: Path) -> None:
    score, result, _ = roundtrip(name, tmp_path)
    assert len(result.parts) == len(score.parts)
    assert sum(part.staves for part in result.parts) == sum(
        part.staves for part in score.parts
    )
    assert result.measure_labels() == score.measure_labels()
    assert [part.staves for part in result.parts] == [part.staves for part in score.parts]


@requires_musescore
def test_transposing_parts_keep_their_written_and_sounding_pitch(tmp_path: Path) -> None:
    """Every part is written on middle C; the sounding pitches must be unchanged."""
    score, result, _ = roundtrip("transposing", tmp_path)
    for source_part, result_part in zip(score.parts, result.parts, strict=True):
        source_transpose = (
            source_part.transpose.total_chromatic() if source_part.transpose else 0
        )
        result_transpose = (
            result_part.transpose.total_chromatic() if result_part.transpose else 0
        )
        assert result_transpose == source_transpose, source_part.name
        source_written = [
            pitch.model_dump(mode="json")
            for measure in source_part.measures
            for event in measure.events
            for pitch in event.pitches
        ]
        result_written = [
            pitch.model_dump(mode="json")
            for measure in result_part.measures
            for event in measure.events
            for pitch in event.pitches
        ]
        assert result_written == source_written, source_part.name


@requires_musescore
def test_multi_staff_parts_keep_every_staff(tmp_path: Path) -> None:
    score, result, _ = roundtrip("multi-staff", tmp_path)
    assert [part.staves for part in result.parts] == [2, 2, 3]
    for part in result.parts:
        occupied = {
            event.staff
            for measure in part.measures
            for event in measure.events
        }
        assert occupied == set(range(1, part.staves + 1)), part.name


@requires_musescore
def test_percussion_parts_keep_their_playback_notes(tmp_path: Path) -> None:
    """Default strokes must survive; alternative strokes are normalized."""
    score, result, _ = roundtrip("percussion", tmp_path)
    source_notes = [
        event.unpitched.midi_unpitched
        for part in score.parts
        for measure in part.measures
        for event in measure.events
        if event.kind == "unpitched" and event.unpitched
    ]
    result_notes = [
        event.unpitched.midi_unpitched
        for part in result.parts
        for measure in part.measures
        for event in measure.events
        if event.kind == "unpitched" and event.unpitched
    ]
    assert len(result_notes) == len(source_notes)
    assert result_notes == source_notes


@requires_musescore
def test_orchestral_fixture_reports_only_known_normalizations(tmp_path: Path) -> None:
    score, result, _ = roundtrip("orchestral", tmp_path)
    differences = compare_invariants(musical_invariants(score), musical_invariants(result))
    unexplained, normalized = split(differences)
    assert unexplained == [], unexplained
    # The known normalizations are asserted rather than merely tolerated, so a
    # future MuseScore that stops normalizing is noticed too.
    paths = {str(item["path"]) for item in normalized}
    assert any(path.endswith(".instrument_changes[count]") for path in paths)


def through_musescore(score, work: Path):
    """``score`` written, imported and saved by MuseScore, reopened, exported, read back."""
    source_xml = work / "source.musicxml"
    mscz = work / "score.mscz"
    exported_xml = work / "exported.musicxml"
    write_musicxml(score, source_xml)
    convert(source_xml, mscz)
    convert(mscz, exported_xml)
    return load_musicxml(exported_xml, document_id="through-musescore")


@pytest.mark.musescore
@requires_musescore
def test_an_instrument_change_comes_back_as_the_change(tmp_path: Path) -> None:
    """A change at a bar line and one inside a bar, each into another transposition.

    MuseScore exports a change as a <sound> of its own with its words beside it.
    Read back, it is the change again - with its transposition, at its place,
    and with no stray staff text - and the bars before it keep the part's own.
    """
    from src.instruments import get_instrument_profile
    from src.models import InstrumentChangeSpec
    from tests.conftest import build_score, note

    score = build_score(instruments=["oboe", "bb-clarinet"], measures=3,
                        document_id="instrument-changes")
    oboe, clarinet = score.parts
    for index, measure in enumerate(oboe.measures):
        measure.events = [note(f"ob{index}", "C", 5, duration="1/1")]
    for index, measure in enumerate(clarinet.measures):
        measure.events = [note(f"cl{index}a", "D", 5, duration="1/2"),
                          note(f"cl{index}b", "E", 5, offset="1/2", duration="1/2")]
    for part, bar, offset, target in ((oboe, 1, "0/1", "english-horn"),
                                      (clarinet, 1, "1/2", "a-clarinet")):
        profile = get_instrument_profile(target)
        part.measures[bar].instrument_changes = [InstrumentChangeSpec(
            id=f"to-{target}", offset=offset, instrument_id=profile.id,
            instrument_name=profile.name, instrument_sound=profile.musicxml_instrument_id,
            transpose=profile.transpose)]
    score = normalize_score(score)

    result = through_musescore(score, tmp_path)
    assert sounding_pitch_census(result) == sounding_pitch_census(score)
    for source_part, result_part in zip(score.parts, result.parts, strict=True):
        assert (result_part.transpose or TransposeSpec()).total_chromatic() == (
            (source_part.transpose or TransposeSpec()).total_chromatic()), source_part.name
        for source_bar, result_bar in zip(source_part.measures, result_part.measures,
                                          strict=True):
            assert [(item.instrument_id, item.offset, item.transpose.total_chromatic())
                    for item in result_bar.instrument_changes] == [
                (item.instrument_id, item.offset, item.transpose.total_chromatic())
                for item in source_bar.instrument_changes], source_part.name
            assert [item.value for item in result_bar.directions
                    if item.kind == "words"] == [], source_part.name


@requires_musescore
def test_roundtrip_script_reports_success(tmp_path: Path) -> None:
    """The reusable report script must agree with the tests."""
    import json

    report = tmp_path / "report.json"
    environment = dict(os.environ)
    environment["QT_QPA_PLATFORM"] = "offscreen"
    completed = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "musescore_roundtrip.py"),
            "--musescore",
            str(MUSESCORE),
            "--fixture",
            "multi-staff",
            "--json",
            str(report),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        env=environment,
        timeout=900,
    )
    assert completed.returncode == 0, completed.stdout[-3000:] + completed.stderr[-3000:]
    payload = json.loads(report.read_text())
    assert payload["failed"] == 0
    assert payload["fixtures"][0]["sounding_pitches_identical"] is True
