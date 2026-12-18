"""The suspects a finished transcription is checked for, on generated scores only."""

from __future__ import annotations

import zipfile
from fractions import Fraction
from pathlib import Path

from src.score import reading_risks as rr
from src.score.mscore_file import ScoreFile

TPC = ["Fbb", "Cbb", "Gbb", "Dbb", "Abb", "Ebb", "Bbb", "Fb", "Cb", "Gb", "Db", "Ab", "Eb",
       "Bb", "F", "C", "G", "D", "A", "E", "B", "F#", "C#", "G#", "D#", "A#", "E#", "B#",
       "F##", "C##"]
SEMI = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
ALTER = {"bb": -2, "b": -1, "": 0, "#": 1, "##": 2}
SIGNS = {"#": "accidentalSharp", "n": "accidentalNatural", "b": "accidentalFlat",
         "##": "accidentalDoubleSharp"}


def note(written: str, value: str = "quarter", *, sign: str | None = None) -> str:
    """A chord of one note, ``written`` as ``F#5``; ``sign`` the accidental printed."""
    letter, rest = written[0], written[1:]
    acc = rest.rstrip("0123456789")
    octave = int(rest[len(acc):])
    midi = 12 * (octave + 1) + SEMI[letter] + ALTER[acc]
    tpc = TPC.index(letter + acc) - 1
    printed = (f"<Accidental><subtype>{SIGNS[sign]}</subtype></Accidental>"
               if sign else "")
    return (f"<Chord><durationType>{value}</durationType><Note>{printed}"
            f"<pitch>{midi}</pitch><tpc>{tpc}</tpc><tpc2>{tpc}</tpc2></Note></Chord>")


def rest(value: str = "measure") -> str:
    if value == "measure":
        return "<Rest><durationType>measure</durationType><duration>4/4</duration></Rest>"
    return f"<Rest><durationType>{value}</durationType></Rest>"


def bar(*items: str, head: str = "", end: str = "", measure: str = "") -> str:
    return f"<Measure>{measure}<voice>{head}{''.join(items)}{end}</voice></Measure>"


DOUBLE = "<BarLine><subtype>double</subtype></BarLine>"


def key(fifths: int) -> str:
    return f"<KeySig><concertKey>{fifths}</concertKey></KeySig>"


def time(n: int, d: int) -> str:
    return f"<TimeSig><sigN>{n}</sigN><sigD>{d}</sigD></TimeSig>"


def score(tmp_path: Path, bars: list[str], *, name: str = "Flute") -> Path:
    """A one-staff score in 4/4 holding ``bars``."""
    first = bars[0].replace("<voice>", f"<voice>{time(4, 4)}", 1)
    main = ('<?xml version="1.0" encoding="UTF-8"?>\n<museScore version="4.70"><Score>'
            f'<Division>480</Division><Part id="1"><Staff id="1"/>'
            f"<trackName>{name}</trackName><Instrument><longName>{name}</longName>"
            f"<shortName>Fl.</shortName></Instrument></Part>"
            f'<Staff id="1">{first}{"".join(bars[1:])}</Staff></Score></museScore>')
    path = tmp_path / "t.mscz"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("t.mscx", main)
    return path


def suspects(path: Path, *, handwritten: bool = True) -> list[rr.Suspect]:
    with ScoreFile.open(path) as sf:
        return rr.rule_suspects(sf, sf.staff("1"), handwritten=handwritten)


def kinds_at(found: list[rr.Suspect]) -> dict[tuple[int, Fraction], list[str]]:
    return {(s.bar, s.beat): s.kinds for s in found}


# -- heads ------------------------------------------------------------------------------
def test_hollow_heads_on_and_above_the_staff_are_suspects(tmp_path: Path) -> None:
    """A hollow head is the one read a step off; under the staff it is not."""
    path = score(tmp_path, [bar(note("A4", "half"), note("G5", "half")),
                            bar(note("C4", "half"), note("A4"), note("B4"))])
    found = kinds_at(suspects(path))
    assert found[(1, Fraction(0))] == ["hollow_head"]
    assert found[(1, Fraction(1, 2))] == ["hollow_head"]
    assert (2, Fraction(0)) not in found            # hollow, but under the staff
    assert (2, Fraction(1, 2)) not in found         # filled, inside the staff


def test_notes_on_ledger_lines_above_the_staff_are_suspects(tmp_path: Path) -> None:
    path = score(tmp_path, [bar(note("A5"), note("C6"), note("G5"), note("C4"))])
    found = kinds_at(suspects(path))
    assert found[(1, Fraction(0))] == ["ledger_note"]
    assert found[(1, Fraction(1, 4))] == ["ledger_note"]
    assert (1, Fraction(1, 2)) not in found         # the space above, no ledger line
    assert (1, Fraction(3, 4)) not in found         # below the staff


def test_the_clef_sets_where_the_staff_is(tmp_path: Path) -> None:
    """In the bass clef E4 is above the staff and A2 inside it."""
    clef = "<Clef><concertClefType>F</concertClefType></Clef>"
    path = score(tmp_path, [bar(note("E4"), note("A2", "half"), note("C2"), head=clef)])
    found = kinds_at(suspects(path))
    assert found[(1, Fraction(0))] == ["ledger_note"]
    assert found[(1, Fraction(1, 4))] == ["hollow_head"]
    assert (1, Fraction(3, 4)) not in found


# -- signs ------------------------------------------------------------------------------
def test_a_sharp_printed_on_a_note_the_key_already_sharpens(tmp_path: Path) -> None:
    """On a page written by hand that sign is usually a natural read as a sharp."""
    path = score(tmp_path, [bar(note("F#4", sign="#"), note("G4"), note("F#4"),
                                note("E4"), head=key(1))])
    found = kinds_at(suspects(path))
    assert found[(1, Fraction(0))] == ["sharp_on_a_sharp_note"]
    assert (1, Fraction(1, 2)) not in found
    assert kinds_at(suspects(path, handwritten=False)) == {}


def test_a_sharp_repeated_in_the_bar_and_a_double_sharp(tmp_path: Path) -> None:
    path = score(tmp_path, [bar(note("C#5", sign="#"), note("D5"), note("C#5", sign="#"),
                                note("F##4", sign="##"))])
    found = kinds_at(suspects(path))
    assert (1, Fraction(0)) not in found            # the first sign changes the note
    assert found[(1, Fraction(1, 2))] == ["sharp_on_a_sharp_note"]
    assert found[(1, Fraction(3, 4))] == ["sharp_on_a_sharp_note"]


def test_a_courtesy_sharp_after_last_bars_natural_is_not_a_suspect(tmp_path: Path) -> None:
    path = score(tmp_path, [bar(note("F4", sign="n"), note("G4"), note("A4"), note("B4"),
                                head=key(1)),
                            bar(note("F#4", sign="#"), note("G4"), note("A4"), note("B4"))])
    assert kinds_at(suspects(path)) == {}


def test_a_double_bar_the_music_runs_through(tmp_path: Path) -> None:
    """Two strokes before a note right after a bar line: a sharp read as a double bar."""
    path = score(tmp_path, [bar(note("D4"), note("E4"), rest("half"), end=DOUBLE),
                            bar(note("A4"), note("B4"), note("A4"), note("E4"))])
    found = suspects(path)
    assert [(s.bar, s.beat, s.written, s.kinds) for s in found] == [
        (2, Fraction(0), "A4", ["double_bar_in_a_phrase"])]


def test_a_double_bar_before_a_new_section_is_not(tmp_path: Path) -> None:
    mark = "<RehearsalMark><text>A</text></RehearsalMark>"
    path = score(tmp_path, [bar(note("D4"), note("E4"), rest("half"), end=DOUBLE),
                            bar(mark, note("A4"), note("B4"), note("A4"), note("E4")),
                            bar(note("D4"), note("E4"), rest("half"), end=DOUBLE),
                            bar(rest("half"), note("B4"), note("A4"))])
    assert suspects(path) == []


# -- metre and rests ---------------------------------------------------------------------
def test_a_change_of_metre_and_an_unusual_tuplet(tmp_path: Path) -> None:
    tuplet = ("<Tuplet><normalNotes>4</normalNotes><actualNotes>5</actualNotes></Tuplet>"
              + "".join(note("E4", "eighth") for _ in range(5)) + "<endTuplet/>")
    path = score(tmp_path, [
        bar(note("E4"), note("E4"), note("E4"), note("E4")),
        bar(note("E4"), note("E4"), note("E4"), head=time(3, 4)),
        bar(tuplet, rest("quarter"))])
    found = {(s.bar, tuple(s.kinds)): s.details for s in suspects(path)}
    assert found[(2, ("time_signature_change",))] == ["the metre changes from 4/4 to 3/4"]
    assert found[(3, ("time_signature_change",))] == ["a tuplet of 5 in the time of 4"]


def test_a_run_of_silent_bars_is_one_multi_bar_rest(tmp_path: Path) -> None:
    mark = "<RehearsalMark><text>B</text></RehearsalMark>"
    path = score(tmp_path, [bar(note("E4", "whole")), bar(rest()), bar(rest()), bar(rest()),
                            bar(mark, rest()), bar(rest()), bar(note("E4", "whole")),
                            bar(rest())])
    found = [s for s in suspects(path) if s.kinds == ["multi_bar_rest"]]
    assert [(s.bar, s.details) for s in found] == [
        (2, ["a rest of 3 bars (2-4)"]), (5, ["a rest of 2 bars (5-6)"])]


def test_a_lone_silent_bar_by_hand_may_be_a_long_rest_misread(tmp_path: Path) -> None:
    """A copyist's "4/" across one bar is four bars; an open-topped 4 looks like an H."""
    path = score(tmp_path, [bar(note("E4", "whole")), bar(rest()), bar(note("E4", "whole")),
                            bar(rest()), bar(rest()), bar(note("E4", "whole"))])
    lone = [s.bar for s in suspects(path) if "one_bar_rest" in s.kinds]
    assert lone == [2]
    assert not [s for s in suspects(path, handwritten=False) if "one_bar_rest" in s.kinds]


def test_a_long_note_struck_again_after_the_bar_line_may_be_a_missed_tie(
        tmp_path: Path) -> None:
    """A copyist's tie stops short of the bar line; read as ending there, it is lost."""
    path = score(tmp_path, [bar(note("D4", "whole")), bar(note("D4", "whole")),
                            bar(note("E4", "whole")), bar(note("E4", "quarter")),
                            bar(note("F4", "whole")), bar(note("G4", "whole"))])
    found = [(s.bar, s.written) for s in suspects(path)
             if "untied_over_the_bar_line" in s.kinds]
    # a long note ended by the same note shorter is a held note; a figure repeated
    # at its own length (D4 D4) and another note (F4 G4) are not
    assert found == [(4, "E4")]
    assert not [s for s in suspects(path, handwritten=False)
                if "untied_over_the_bar_line" in s.kinds]


def test_a_score_ending_on_a_plain_bar_line_is_a_suspect(tmp_path: Path) -> None:
    plain = "<BarLine/>"
    final = "<BarLine><subtype>end</subtype></BarLine>"
    ends = {}
    for name, last in (("plain", bar(note("E4", "whole"), end=plain)),
                       ("final", bar(note("E4", "whole"), end=final)),
                       ("none", bar(note("E4", "whole")))):
        folder = tmp_path / name
        folder.mkdir()
        path = score(folder, [bar(note("E4", "whole")), last])
        ends[name] = [s.bar for s in suspects(path) if "no_final_bar_line" in s.kinds]
    assert ends == {"plain": [2], "final": [], "none": []}


# -- the page, and the order -------------------------------------------------------------
def _info() -> rr.StaffInfo:
    return rr.StaffInfo(staff=1, part_id="1", name="Flute", abbreviation="Fl.",
                        chromatic=0, diatonic=0)


def test_a_head_the_page_reads_a_step_off_is_a_page_suspect() -> None:
    found = [{"bar": 3, "beat": "1/4", "voice": 1, "written": "A4", "value": "half",
              "read": "G4", "steps": -1, "page": 1, "staff_index": 2, "x": 0.4,
              "hollow": True},
             {"bar": 4, "beat": "0", "voice": 1, "written": "A4", "value": "quarter",
              "read": "D5", "steps": 3, "page": 1, "staff_index": 2, "x": 0.5}]
    suspects = rr.page_suspects(found, _info())
    assert len(suspects) == 1                       # three steps out is a misalignment
    reply = suspects[0].as_dict()
    assert reply["basis"] == "page" and reply["kind"] == "page_step"
    assert reply["page_reads"]["pitch"] == "G4" and reply["page_reads"]["hollow"] is True
    assert "a step lower, G4" in reply["why"]


def test_a_head_read_beside_a_new_key_signature_says_so(tmp_path: Path) -> None:
    """A copyist's sharps in a key signature read as heads, and the first note
    after a change of key is the one they are aligned to."""
    path = score(tmp_path, [bar(note("C5", "whole")),
                            bar(note("D5"), note("E5"), note("F5"), note("G5"), head=key(2))])
    with ScoreFile.open(path) as sf:
        keys = rr.key_changes(sf, sf.staff("1"))
    assert keys == {2}
    found = [{"bar": 2, "beat": beat, "voice": 1, "written": "D5", "read": "C5",
              "steps": -1, "page": 1, "staff_index": 0, "x": 0.4} for beat in ("0", "1/4")]
    first, later = (suspect.as_dict() for suspect in rr.page_suspects(found, _info(), keys))
    assert "key signature" in first["why"] and "key signature" not in later["why"]


def test_kinds_naming_one_note_are_merged_and_ranked() -> None:
    info = _info()
    hollow = rr.Suspect(bar=5, beat=Fraction(0), staff=1, staff_name="Flute",
                        kinds=["hollow_head"], voice=1, written="B4")
    page = rr.Suspect(bar=5, beat=Fraction(0), staff=1, staff_name="Flute",
                      kinds=["page_step"], voice=1, written="B4",
                      measured={"pitch": "A4", "steps": -1})
    rest_run = rr.Suspect(bar=1, beat=Fraction(0), staff=1, staff_name="Flute",
                          kinds=["multi_bar_rest"])
    merged = rr.merge([rest_run, hollow, page])
    assert len(merged) == 2
    order = list(rr.KINDS)
    first, second = merged
    assert sorted(first.kinds, key=order.index) == first.kinds
    assert set(first.kinds) == {"hollow_head", "page_step"}
    assert first.as_dict()["basis"] == "page"
    assert second.kinds == ["multi_bar_rest"]
    assert info.staff == first.staff


def test_the_report_counts_by_kind_in_rank_order(tmp_path: Path) -> None:
    path = score(tmp_path, [bar(note("A4", "half"), note("C6"), note("E4")),
                            bar(rest()), bar(rest())])
    with ScoreFile.open(path) as sf:
        reply = rr.report(sf, [sf.staff("1")], handwritten=False, limit=2)
    assert reply["suspects_found"] == 3 and len(reply["suspects"]) == 2
    assert reply["counts"] == {kind: 1 for kind in reply["counts"]}
    assert set(reply["counts"]) == {"hollow_head", "ledger_note", "multi_bar_rest"}
    ranks = [reply["kinds"][kind]["rank"] for kind in reply["counts"]]
    assert ranks == sorted(ranks)
    assert all(s["basis"] == "rule" for s in reply["suspects"])


def test_the_reader_clef_follows_the_staff(tmp_path: Path) -> None:
    clef = "<Clef><concertClefType>C3</concertClefType></Clef>"
    path = score(tmp_path, [bar(note("C4", "whole"), head=clef)])
    with ScoreFile.open(path) as sf:
        assert rr.reader_clef(sf, sf.staff("1")) == "alto"
    path = score(tmp_path, [bar(note("C4", "whole"))])
    with ScoreFile.open(path) as sf:
        assert rr.reader_clef(sf, sf.staff("1")) == "treble"


def test_layout_rules_wait_for_a_part(tmp_path: Path) -> None:
    """In a score of many staves the bar lines and rests are the score's."""
    one = bar(note("D4"), note("E4"), rest("half"), end=DOUBLE)
    two = bar(note("A4"), note("B4"), note("A4"), note("E4"))
    staff = f"{one}{bar(rest())}{bar(rest())}{two}"
    first = staff.replace("<voice>", f"<voice>{time(4, 4)}", 1)
    main = ('<?xml version="1.0" encoding="UTF-8"?>\n<museScore version="4.70"><Score>'
            '<Division>480</Division>'
            + "".join(f'<Part id="{n}"><Staff id="{n}"/><trackName>P{n}</trackName>'
                      f"<Instrument><longName>P{n}</longName></Instrument></Part>"
                      for n in (1, 2))
            + f'<Staff id="1">{first}</Staff><Staff id="2">{first}</Staff>'
            "</Score></museScore>")
    path = tmp_path / "two.mscz"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("two.mscx", main)
    with ScoreFile.open(path) as sf:
        found = rr.rule_suspects(sf, sf.staff("2"), handwritten=True)
    assert not {"double_bar_in_a_phrase", "multi_bar_rest"} & {
        kind for s in found for kind in s.kinds}


# -- the tool ---------------------------------------------------------------------------
class _Registry:
    def __init__(self) -> None:
        self.tools: dict = {}

    def tool(self, *args, **kwargs):
        def decorator(func):
            self.tools[func.__name__] = func
            return func
        return decorator


def _tool(settings, workspace):
    from src.score.renderer import MuseScoreRenderer
    from src.tools.score_files import setup_score_file_tools

    registry = _Registry()
    setup_score_file_tools(registry, workspace, MuseScoreRenderer(settings), settings)
    return registry.tools["check_score_reading_risks"]


def test_the_tool_lists_the_suspects_of_a_part(tmp_path: Path, settings, workspace) -> None:
    import asyncio

    path = score(tmp_path, [bar(note("A4", "half"), note("F#4", sign="#"), note("G4"),
                                head=key(1)),
                            bar(rest()), bar(rest())])
    check = _tool(settings, workspace)
    reply = asyncio.run(check(score_path=str(path), handwritten=True))
    assert reply["staves"] == ["Flute"] and "source" not in reply
    kinds = [s["kind"] for s in reply["suspects"]]
    assert kinds == ["sharp_on_a_sharp_note", "hollow_head", "multi_bar_rest"]
    assert reply["suspects"][0]["written"] == "F#4" and reply["suspects"][0]["bar"] == 1
    assert reply["suspects"][0]["beat"] == "1/2"


def test_the_tool_reads_the_page_for_one_staff(tmp_path: Path, settings, workspace,
                                                monkeypatch) -> None:
    """The page's heads are read, aligned and turned into page suspects."""
    import asyncio

    from src.omr import evaluate as evaluation
    from src.omr import reader as page_reader

    path = score(tmp_path, [bar(note("E4"), note("G4"), note("B4"), note("D5")),
                            bar(note("F5"), note("E5"), note("C5"), note("A4"))])
    page = tmp_path / "page.png"
    page.write_bytes(b"not read")

    class FakeSource:
        def page_count(self) -> int:
            return 1

    class FakeReader:
        def __init__(self, *args, **kwargs) -> None:
            self.source = FakeSource()

        def repeat_signs(self, index: int) -> list[dict]:
            # an opening repeat drawn at the line between the two bars
            return [{"x": 0.35, "side": "start", "confidence": 0.9,
                     "wings": ["top", "bottom"], "dots": 0}]

        def bar_lines(self, index: int) -> list[dict]:
            return [{"x": 0.35, "grade": 1.0}, {"x": 0.75, "grade": 1.0}]

        def last_bar_open(self, index: int, *, lines: list[float]) -> int:
            return 0

    read = ["E4", "G4", "B4", "D5", "F5", "E5", "D5", "A4"]       # C5 read a step high
    monkeypatch.setattr(page_reader, "PageReader", FakeReader)
    monkeypatch.setattr(evaluation, "read_page", lambda reader, number, **kw:
                        evaluation.PageReading(page=number, staves=[read], heads=[
                            [{"page": number, "staff_index": 0, "x": i / 10}
                             for i in range(len(read))]]))
    monkeypatch.setattr("src.tools.omr.omr_available", lambda: (True, ""))
    check = _tool(settings, workspace)
    reply = asyncio.run(check(score_path=str(path), source=str(page)))
    page_found = [s for s in reply["suspects"] if s["kind"] == "page_step"]
    assert [(s["bar"], s["beat"], s["written"], s["page_reads"]["pitch"])
            for s in page_found] == [(2, "1/2", "C5", "D5")]
    # the page opens a repeat at bar 2 that the file does not have
    [repeat] = [s for s in reply["suspects"] if s["kind"] == "repeat_on_page"]
    assert (repeat["bar"], repeat["basis"], repeat["page_reads"]["side"]) == (2, "page", "start")
    assert reply["page_reading"]["clef"] == "treble"
