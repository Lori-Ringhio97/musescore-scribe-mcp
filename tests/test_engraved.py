"""A PDF written by a notation program, read from its drawing.

``data/engraved_study.trace.gz`` is what ``mutool trace`` prints for a study of
eight bars made up for this test and exported by MuseScore: a flute, with two
fingers in its first bar, and one staff for two clarinets.
"""

from __future__ import annotations

import asyncio
import gzip
from fractions import Fraction
from pathlib import Path

import pytest

from src.errors import MuseScoreMCPError
from src.instruments import PartTemplate
from src.omr import engraved
from src.omr.engraved import Hairpin, Reading, notation
from src.omr.engraved_score import (
    StaffSource,
    bar_from_notation,
    build_score,
    differences,
    divided,
    without_opening,
)
from src.score.musicxml import score_to_musicxml
from src.score.musicxml_import import load_musicxml
from src.score.normalize import normalize_score
from src.score.validator import validate_score

F = Fraction
TRACE = Path(__file__).parent / "data" / "engraved_study.trace.gz"


def study() -> Reading:
    page = engraved.drawing_of(gzip.decompress(TRACE.read_bytes()).decode().split(
        "<document>", 1)[1].rsplit("</document>", 1)[0].strip(), 1)
    return engraved._Reader([page]).read()


@pytest.fixture(scope="module")
def reading() -> Reading:
    return study()


def test_the_notes_are_read_as_drawn(reading: Reading) -> None:
    assert reading.problems == []
    assert reading.counts["fingering"] == 2         # the tuplet's 3 is not a finger
    assert reading.names == ["Flute", "Clarinets 1-2"]
    flute, clarinets = reading.staves
    assert [notation(bar) for bar in flute] == [
        {1: "c5^1:1/8! d5:1/8! e5^3:1/8> f5:1/8"}, {1: "g5:1/4( a5:1/8 b5:1/8)"},
        {1: "{3:2 c6:1/8 b5:1/8 a5:1/8} g5:1/4~"}, {1: "g5:1/8+ f#5:1/16 g5:1/16 a5:1/4"},
        {1: "r:1/2"}, {1: "r:1/2"}, {1: "r:1/2"}, {1: "b5:1/8G( a5:3/8) r:1/8"}]
    assert [notation(bar) for bar in clarinets][:4] == [
        {1: "b4,d5:1/4 g4,b4:1/4"}, {1: "d5:1/4 c#5:1/4"},
        {1: "d5:1/2", 2: "g4:1/4 a4:1/4"}, {1: "b4:3/8 d5:1/8"}]
    assert flute[0].key == -1 and clarinets[0].key == 1
    assert clarinets[7].chords[0].fermata


def test_marks_and_lines_are_read_and_the_title_is_not_a_player_s_word(reading: Reading) -> None:
    flute = reading.staves[0]
    assert [(bar.number, word[1], word[2]) for bar in flute for word in bar.words] == [
        (1, "dynamic", "p"), (2, "words", "dolce"), (3, "dynamic", "f")]
    assert reading.hairpins[0] == [Hairpin("crescendo", (2, F(0)), (2, F(1, 2)))]
    line = flute[3].right
    assert line is not None and line.backward


def test_two_players_on_one_staff_get_a_staff_each(reading: Reading) -> None:
    first, second = divided(reading.staves[1])
    assert [notation(bar)[1] for bar in first[:4]] == [
        "d5:1/4 b4:1/4", "d5:1/4 c#5:1/4", "d5:1/2", "b4:3/8 d5:1/8"]
    assert [notation(bar)[1] for bar in second[:4]] == [
        "b4:1/4 g4:1/4", "d5:1/4 c#5:1/4", "g4:1/4 a4:1/4", "b4:3/8 d5:1/8"]


def test_a_bar_can_be_corrected_in_notation(reading: Reading) -> None:
    like = reading.staves[0][3]
    bar = bar_from_notation({1: "{3:2 g5^2:1/8( a5:1/8 b5:1/8)} f#5:1/4F"}, like)
    assert notation(bar) == {1: "{3:2 g5^2:1/8( a5:1/8 b5:1/8)} f#5:1/4F"}
    assert differences([like], [like]) == []
    assert differences([like], [bar])


def test_silent_opening_bars_can_be_left_out(reading: Reading) -> None:
    flute = StaffSource.of(reading, 0, PartTemplate(instrument="flute"))
    with pytest.raises(ValueError, match="not all rests"):
        without_opening(flute, 1)
    silent = StaffSource(flute.bars[4:], flute.template)
    for number, bar in enumerate(silent.bars, 1):
        bar.number = number
    kept = without_opening(silent, 3)
    assert kept.length == 1 and kept.bars[0].number == 1


def test_a_change_of_instrument_sounds(tmp_path: Path) -> None:
    """The notes after a change are the new instrument's, at its transposition."""
    read = study()
    source = StaffSource.of(read, 0, PartTemplate(instrument="flute"), {4: "bb-clarinet"})
    score = build_score([source], title="Study", document_id="study")
    normalize_score(score)
    assert validate_score(score).valid
    path = tmp_path / "study.musicxml"
    path.write_text(score_to_musicxml(score), encoding="utf-8")
    text = path.read_text(encoding="utf-8")
    bar = text.split('<measure number="4"')[1].split("</measure>")[0]
    assert "<transpose>" in bar and "<chromatic>-2</chromatic>" in bar
    assert "<instrument-sound>" in text
    notes = [piece for piece in bar.split("<note")[1:] if "<pitch>" in piece]
    assert notes and all("<instrument id=" in note for note in notes)
    assert load_musicxml(path).parts[0].measures[3].instrument_changes


class _Registry:
    def __init__(self) -> None:
        self.tools: dict = {}

    def tool(self, *args, **kwargs):
        def decorator(func):
            self.tools[func.__name__] = func
            return func
        return decorator


@pytest.fixture
def read_pdf(settings, workspace, monkeypatch):
    from src.tools import engraved as tool

    registry = _Registry()
    tool.setup_engraved_tools(registry, workspace, settings)
    monkeypatch.setattr(tool, "read_engraved", lambda path, pages: study())
    page = settings.workspace_dir / "pages" / "Study one.pdf"
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_bytes(b"%PDF-1.4\n")
    return lambda **kwargs: asyncio.run(
        registry.tools["read_engraved_pdf"](source=str(page), **kwargs))


def test_the_tool_lists_the_staves_first(read_pdf) -> None:
    result = read_pdf()
    assert result["created"] is False
    assert [(s["staff"], s["name"], s["bars"], s["clef"], s["key_fifths"])
            for s in result["staves"]] == [(1, "Flute", 8, "G2", -1),
                                           (2, "Clarinets 1-2", 8, "G2", 1)]


def test_the_tool_makes_the_document(read_pdf, workspace) -> None:
    from src.tools.engraved import EngravedPart

    parts = [EngravedPart(staff=1, instrument="flute"),
             EngravedPart(staff=2, instrument="bb-clarinet", name="Clarinet 1", player="upper"),
             EngravedPart(staff=2, instrument="bb-clarinet", name="Clarinet 2", player="lower")]
    result = read_pdf(parts=parts, title="Study")
    assert result["created"] and result["validation"]["valid"]
    score = workspace.load("Study-one")
    assert [part.name for part in score.parts] == ["Flute", "Clarinet 1", "Clarinet 2"]
    assert Path(result["musicxml_path"]).is_file()
    lower = score.parts[2].measures[0].events
    assert [event.pitches[0].step for event in lower] == ["B", "G"]
    with pytest.raises(ValueError, match="replace_existing"):
        read_pdf(parts=parts)
    with pytest.raises(ValueError, match="staff 3"):
        read_pdf(parts=[EngravedPart(staff=3, instrument="flute")], document_id="other")


def _page_of_glyphs(*characters: str) -> str:
    glyphs = "".join(f'<g unicode="{c}" glyph="{n}" x="{50 + 10 * n}" y="700" adv=".5"/>'
                     for n, c in enumerate(characters))
    return ('<page number="1" mediabox="0 0 595 842"><fill_text transform="1 0 0 -1 0 842">'
            f'<span font="Bravura" trm="20 0 0 20">{glyphs}</span></fill_text></page>')


def test_a_glyph_xml_cannot_hold_is_an_unknown_character() -> None:
    """mutool writes U+FFFE and U+FFFF raw, older versions a control character as
    ``&#x1;``: neither is XML, and the music glyph beside them is still read."""
    page = engraved.drawing_of(_page_of_glyphs("\ufffe", "&#x1;", "\uffff", "\ue0a4",
                                               "&#xe0a4;", "a"), 1)
    assert [glyph.code for glyph in page.glyphs] == [0xE0A4, 0xE0A4]
    assert page.texts[0].words == "\ufffd\ufffd\ufffda"


def test_a_listing_that_is_not_xml_is_a_deliberate_error() -> None:
    with pytest.raises(engraved.EngravedError, match="page 2"):
        engraved.drawing_of('<page number="2"><fill_text></page>', 2)


def test_a_scan_is_refused(monkeypatch, tmp_path: Path) -> None:
    empty = engraved.drawing_of('<page number="1" mediabox="0 0 595 842"></page>', 1)
    monkeypatch.setattr(engraved, "read_drawings", lambda path, pages=None: [empty])
    with pytest.raises(MuseScoreMCPError, match="read it as a picture"):
        engraved.read_engraved(tmp_path / "scan.pdf")
