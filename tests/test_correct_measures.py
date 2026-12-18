"""Correcting bars of an existing MuseScore file, the rest of it left as it was."""

from __future__ import annotations

import re
import zipfile
from pathlib import Path

import pytest

from src.score.correct import correct_measures
from src.score.entry import EntryError
from src.score.splice import SpliceError, ranges, splice
from tests.conftest import real_musescore


def score(*staves: tuple[str, ...]) -> str:
    """A minimal MuseScore file body: one staff per tuple of measures."""
    body = []
    for number, bars in enumerate(staves, start=1):
        body.append(f'\n  <Staff id="{number}">\n'
                    + "\n".join(f"    <Measure>{bar}</Measure>" for bar in bars))
    return "<Score>" + "".join(body) + "\n</Score>"


def test_bars_are_grouped_into_ranges() -> None:
    assert ranges({9, 3, 4, 5}) == [(3, 5), (9, 9)]


def test_only_the_named_staff_and_bars_change() -> None:
    old = score(("a1", "a2", "a3"), ("b1", "b2", "b3"))
    new = score(("x1", "x2", "x3"), ("y1", "y2", "y3"))
    out = splice(old, new, {2}, staves={2})
    assert re.findall(r"<Measure>(\w+)</Measure>", out) == ["a1", "a2", "a3",
                                                             "b1", "y2", "b3"]


def test_separate_bars_are_replaced_in_one_pass() -> None:
    old = score(("a1", "a2", "a3", "a4"),)
    new = score(("x1", "x2", "x3", "x4"),)
    out = splice(old, new, {1, 3, 4})
    assert re.findall(r"<Measure>(\w+)</Measure>", out) == ["x1", "a2", "x3", "x4"]


def test_a_slur_into_a_replaced_bar_that_the_new_bar_does_not_end_is_refused() -> None:
    slur_out = ('<Spanner type="Slur"><next><location><measures>1</measures>'
                '</location></next></Spanner>')
    slur_in = ('<Spanner type="Slur"><prev><location><measures>-1</measures>'
               '</location></prev></Spanner>')
    old = score((f"a1{slur_out}", f"a2{slur_in}"),)
    new = score((f"x1{slur_out}", "x2"),)
    with pytest.raises(SpliceError, match="Slur from bar 2 to bar 1"):
        splice(old, new, {2})


def test_a_slur_end_moved_to_another_beat_is_refused() -> None:
    """The start, in a bar that stays, still points at the beat the end was on."""
    def slur(which: str, measures: int, fractions: str) -> str:
        return (f'<Spanner type="Slur"><{which}><location><measures>{measures}</measures>'
                f"<fractions>{fractions}</fractions></location></{which}></Spanner>")
    old = score((f"a1{slur('next', 1, '1/4')}", f"a2{slur('prev', -1, '-1/4')}"),)
    same = score((f"x1{slur('next', 1, '1/4')}", f"x2{slur('prev', -1, '-1/4')}"),)
    moved = score((f"x1{slur('next', 1, '1/2')}", f"x2{slur('prev', -1, '-1/2')}"),)
    assert "x2" in splice(old, same, {2})
    with pytest.raises(SpliceError, match="Slur from bar 2 to bar 1"):
        splice(old, moved, {2})


def test_two_files_that_are_not_the_same_score_are_refused() -> None:
    with pytest.raises(SpliceError, match="not the same score"):
        splice(score(("a",)), score(("a",), ("b",)), {1})


# ------------------------------------------------------------------ in MuseScore
MUSESCORE = real_musescore()


def _main(bundle: zipfile.ZipFile) -> str:
    return next(n for n in bundle.namelist() if n.endswith(".mscx") and "/" not in n)


def _measures(path: Path) -> list[str]:
    with zipfile.ZipFile(path) as bundle:
        name = next(n for n in bundle.namelist() if n.endswith(".mscx") and "/" not in n)
        text = bundle.read(name).decode("utf-8")
    return re.findall(r"<Measure>.*?</Measure>", text, re.S)


@pytest.fixture
def made(tmp_path: Path) -> tuple[Path, object]:
    from src.models import ScoreSpec
    from src.score.musicxml import score_to_musicxml
    from src.score.notation import measure_events
    from src.score.renderer import MuseScoreRenderer
    from tests.conftest import build_score

    renderer = MuseScoreRenderer()
    built: ScoreSpec = build_score(instruments=["flute"], measures=3)
    for index, line in enumerate(("c5:1/4 d5:1/4 e5:1/4 f5:1/4",
                                  "g5:1/2 g5:1/2", "c5:1/1")):
        built.parts[0].measures[index].events = measure_events(line, f"m{index}-")
    source = tmp_path / "s.musicxml"
    source.write_text(score_to_musicxml(built), encoding="utf-8")
    mscz = tmp_path / "s.mscz"
    renderer._export_sync(source, mscz)
    return mscz, renderer._export_sync


@pytest.mark.musescore
@pytest.mark.skipif(MUSESCORE is None, reason="no MuseScore command line available")
def test_a_corrected_bar_is_the_only_one_that_changes(made, tmp_path: Path) -> None:
    from src.score.musicxml_import import load_musicxml
    from src.score.notation import score_notation

    source, convert = made
    out = tmp_path / "out.mscz"
    report = correct_measures(source, out, "1", {"2": "g5:1/4 a5:1/4 b5:1/2"}, convert)
    assert [change["bar"] for change in report.changes] == [2]
    before, after = _measures(source), _measures(out)
    assert before[0] == after[0] and before[2] == after[2]
    assert before[1] != after[1]
    convert(out, tmp_path / "out.musicxml")
    rows = score_notation(load_musicxml(tmp_path / "out.musicxml"))[0]["measures"]
    assert rows[1]["voices"]["1"] == "g5:1/4 a5:1/4 b5:1/2"


@pytest.mark.musescore
@pytest.mark.skipif(MUSESCORE is None, reason="no MuseScore command line available")
def test_a_bar_that_does_not_fill_its_measure_is_refused(made, tmp_path: Path) -> None:
    source, convert = made
    with pytest.raises(EntryError):
        correct_measures(source, tmp_path / "out.mscz", "1", {"2": "g5:1/4"}, convert)
    assert not (tmp_path / "out.mscz").exists()


def test_a_bar_s_marks_are_read_back_with_their_place() -> None:
    from src.models import BarlineSpec, DirectionSpec
    from src.models.score import EndingSpec, RepeatSpec
    from src.score.notation import score_notation
    from tests.conftest import build_score

    built = build_score(instruments=["flute"], measures=1)
    measure = built.parts[0].measures[0]
    measure.directions = [
        DirectionSpec(kind="dynamic", value="ff", offset="1/8"),
        DirectionSpec(kind="rehearsal", value="2", enclosure="square"),
        DirectionSpec(kind="words", value="rit.", offset="1/4")]
    measure.barlines = [BarlineSpec(location="right", style="light-heavy",
                                    repeat=RepeatSpec(direction="backward"),
                                    ending=EndingSpec(number="1", type="stop"))]
    row = score_notation(built, marks=True)[0]["measures"][0]
    assert row["marks"] == ["rehearsal 2 [square]", "dynamic ff @1/8", "words rit. @1/4",
                            "repeat backward", "ending 1 stop"]
    assert "marks" not in score_notation(built)[0]["measures"][0]


@pytest.mark.musescore
@pytest.mark.skipif(MUSESCORE is None, reason="no MuseScore command line available")
def test_the_short_notes_of_a_corrected_bar_are_beamed(made, tmp_path: Path) -> None:
    """MuseScore's own bars come with beams, and then a note without one gets a flag."""
    source, convert = made
    first = tmp_path / "first.mscz"
    eighths = "c5:1/8 d5:1/8 e5:1/8 f5:1/8 g5:1/2"
    correct_measures(source, first, "1", {"1": eighths}, convert)
    out = tmp_path / "out.mscz"
    correct_measures(first, out, "1", {"2": eighths}, convert)
    assert "<BeamMode>no</BeamMode>" not in "".join(_measures(out))


@pytest.mark.musescore
@pytest.mark.skipif(MUSESCORE is None, reason="no MuseScore command line available")
def test_a_slur_ending_where_the_next_begins_survives(made, tmp_path: Path) -> None:
    from src.score.musicxml_import import load_musicxml
    from src.score.notation import score_notation

    source, convert = made
    out = tmp_path / "out.mscz"
    correct_measures(source, out, "1", {"2": "g5:1/4( a5:1/4)( b5:1/4 c6:1/4)"}, convert)
    convert(out, tmp_path / "out.musicxml")
    row = score_notation(load_musicxml(tmp_path / "out.musicxml"))[0]["measures"][1]
    assert row["voices"]["1"].count("(") == 2 and row["voices"]["1"].count(")") == 2


@pytest.mark.musescore
@pytest.mark.skipif(MUSESCORE is None, reason="no MuseScore command line available")
def test_a_bar_after_a_multi_bar_rest_is_the_bar_corrected(tmp_path: Path) -> None:
    """A player's part shows its empty bars as one rest, which the file writes as a
    bar more: the bar corrected is still the one named."""
    from src.score.musicxml import score_to_musicxml
    from src.score.musicxml_import import load_musicxml
    from src.score.notation import measure_events, score_notation
    from src.score.renderer import MuseScoreRenderer
    from tests.conftest import build_score

    renderer = MuseScoreRenderer()
    built = build_score(instruments=["flute"], measures=6)
    for index, line in enumerate(("c5:1/1", "r:1/1", "r:1/1", "r:1/1", "d5:1/1", "e5:1/1")):
        built.parts[0].measures[index].events = measure_events(line, f"m{index}-")
    source = tmp_path / "s.musicxml"
    source.write_text(score_to_musicxml(built), encoding="utf-8")
    mscz = tmp_path / "s.mscz"
    renderer._export_sync(source, mscz)
    with zipfile.ZipFile(mscz) as bundle:                  # shown collapsed
        assert b"<multiMeasureRest>" in bundle.read(_main(bundle))
    out = tmp_path / "out.mscz"
    correct_measures(mscz, out, "1", {"5": "f5:1/1"}, renderer._export_sync)
    renderer._export_sync(out, tmp_path / "out.musicxml")
    rows = score_notation(load_musicxml(tmp_path / "out.musicxml"))[0]["measures"]
    assert [row["voices"]["1"] for row in rows][3:] == ["r:1/1", "f5:1/1", "e5:1/1"]
