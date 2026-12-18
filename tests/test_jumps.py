"""Laying out a part's jumps in an existing .mscz, on generated files only."""

from __future__ import annotations

import os
import subprocess
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from src.score import jumps
from src.score.jumps import JumpPlan, lay_out_jumps
from src.score.mscore_file import ScoreFileError
from tests.conftest import real_musescore

PART = "Excerpts/0_Sax/0_Sax.mscx"
EID_DIGITS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"


def bar(*, head: str = "", measure: str = "", line: str = "") -> str:
    """A 2/4 bar of two crotchets, C and D, so its first and last notes differ."""
    notes = "".join(f"<Chord><durationType>quarter</durationType><Note><pitch>{p}</pitch>"
                    f"<tpc>{t}</tpc></Note></Chord>" for p, t in ((60, 14), (62, 16)))
    return f"<Measure>{measure}<voice>{head}{notes}{line}</voice></Measure>"


def collapsed(span: int) -> str:
    return (f'<Measure len="{span}/2"><multiMeasureRest>{span}</multiMeasureRest><voice>'
            "<Rest><durationType>measure</durationType></Rest></voice></Measure>")


def document(bars: list[str], *, part: bool = False) -> str:
    head = "<TimeSig><sigN>2</sigN><sigD>4</sigD></TimeSig>"
    first = bars[0].replace("<voice>", f"<voice>{head}", 1)
    initial = "<initialPartId>1</initialPartId>" if part else ""
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<museScore version="4.70"><Score>'
            f"{initial}<Division>480</Division>"
            '<Part id="1"><Staff><StaffType group="pitched"/></Staff>'
            "<Instrument><longName>Sax baritono</longName></Instrument></Part>"
            '<Staff id="1"><VBox><Text><style>title</style><text>Prova</text></Text></VBox>'
            + first + "".join(bars[1:]) + "</Staff></Score></museScore>")


def write_mscz(path: Path, bars: list[str], *, part_bars: list[str] | None = None) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("Prova.mscx", document(bars))
        if part_bars is not None:
            archive.writestr(PART, document(part_bars, part=True))
    return path


def read(path: Path, member: str = "Prova.mscx") -> ET.Element:
    with zipfile.ZipFile(path) as archive:
        return ET.fromstring(archive.read(member))


def staff(root: ET.Element) -> ET.Element:
    found = root.find("Score/Staff")
    assert found is not None
    return found


def real_bars(root: ET.Element) -> list[ET.Element]:
    return [m for m in staff(root).findall("Measure") if m.find("multiMeasureRest") is None]


def words(element: ET.Element) -> str:
    return "".join(element.find("text").itertext())  # type: ignore[union-attr]


def da_capo(tmp_path: Path, *, with_part: bool = True) -> Path:
    """Eight bars; the coda (bar 6) opens in a new key."""
    bars = [bar() for _ in range(8)]
    bars[5] = bar(head="<KeySig><concertKey>2</concertKey></KeySig>")
    return write_mscz(tmp_path / "s.mscz", bars, part_bars=list(bars) if with_part else None)


AL_CODA = JumpPlan(segno=2, to_coda=3, jump=5, coda=6)


# -- the plan -------------------------------------------------------------------------
def test_the_jumps_words_follow_from_the_bars_given() -> None:
    assert JumpPlan(segno=2, jump=5, coda=6).resolved().jump_text == "D.S. al Coda"
    fine = JumpPlan(fine=4, jump=8).resolved()
    assert (fine.jump_text, fine.jump_to, fine.play_until, fine.continue_at) == \
        ("D.C. al Fine", "start", "fine", "")
    coda = JumpPlan(segno=1, to_coda=3, jump=5, coda=6).resolved()
    assert (coda.jump_to, coda.play_until, coda.continue_at) == ("segno", "coda", "codab")
    assert JumpPlan(jump=5, jump_text="D.S. al Coda 2").resolved().jump_text == \
        "D.S. al Coda 2"


def test_a_plan_with_nothing_or_a_wrong_target_is_refused() -> None:
    with pytest.raises(ScoreFileError, match="at least one"):
        JumpPlan().resolved()
    with pytest.raises(ScoreFileError, match="jump_to"):
        JumpPlan(jump=3, jump_to="coda").resolved()
    with pytest.raises(ScoreFileError, match="play_until"):
        JumpPlan(jump=3, play_until="segno").resolved()


def test_a_bar_the_score_does_not_have_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ScoreFileError, match="bars 1 to 8"):
        lay_out_jumps(da_capo(tmp_path), tmp_path / "out.mscz", JumpPlan(jump=9))


def test_new_ids_are_written_as_musescore_writes_them() -> None:
    taken: set[str] = set()
    made = [jumps.new_eid(taken) for _ in range(200)]
    assert len(set(made)) == 200 and taken == set(made)
    for eid in made:
        for half in eid.split("_"):
            assert 1 <= len(half) <= 11 and set(half) <= set(EID_DIGITS)
            assert not half.endswith("A") or half == "A"
            if len(half) == 11:                  # 64 bits: the top digit holds four
                assert EID_DIGITS.index(half[-1]) < 16


# -- what is written ------------------------------------------------------------------
def test_a_ds_al_coda_is_laid_out_as_the_player_lays_it_out(tmp_path: Path) -> None:
    target = tmp_path / "out.mscz"
    report = lay_out_jumps(da_capo(tmp_path), target, AL_CODA)
    assert [c["mark"] for c in report.changes] == ["segno", "To Coda", "jump", "Coda"]
    root = read(target)
    bars = real_bars(root)

    segno = bars[1].find("voice/StaffText")
    assert segno is not None and segno.findtext("text/sym") == "segno"
    assert segno.findtext("frameType") == "2"                   # a circle
    assert list(bars[1].find("voice"))[0] is segno               # before the first note

    voice = bars[2].find("voice")
    to_coda = voice.find("StaffText")
    assert words(to_coda) == "To Coda" and to_coda.findtext("frameRound") == "1"
    assert [c.tag for c in voice] == ["Chord", "StaffText", "Chord"]   # over the last note

    jump = bars[4].find("Jump")
    assert jump is not None and words(jump) == "D.S. al Coda"
    assert (jump.findtext("jumpTo"), jump.findtext("playUntil"),
            jump.findtext("continueAt")) == ("segno", "coda", "codab")
    assert [c.tag for c in bars[4]].index("Jump") < [c.tag for c in bars[4]].index("voice")
    line = bars[4].find("voice")[-1]
    assert line.tag == "BarLine" and line.findtext("subtype") == "double"

    children = list(staff(root))
    after = children.index(bars[4]) + 1
    first_frame, second_frame = children[after], children[after + 1]
    assert (first_frame.tag, first_frame.findtext("width")) == ("HBox", "20")
    assert first_frame.findtext("LayoutBreak/subtype") == "line"
    assert (second_frame.tag, second_frame.findtext("width")) == ("HBox", "10")
    assert second_frame.find("LayoutBreak") is None

    coda = bars[5].find("voice/StaffText")
    assert words(coda) == "Coda" and coda.findtext("frameType") == "1"
    # clef, two sharps and the frame: the label stands in the indent before them
    assert float(coda.find("offset").get("x")) == jumps.coda_offset(2, False) == -17.5


def test_the_courtesy_key_before_the_jump_is_kept_and_hidden(tmp_path: Path) -> None:
    target = tmp_path / "out.mscz"
    report = lay_out_jumps(da_capo(tmp_path), target, AL_CODA)
    assert report.changes[2]["courtesy_hidden"] == ["key"]
    voice = real_bars(read(target))[4].find("voice")
    assert [c.tag for c in voice][-2:] == ["KeySig", "BarLine"]
    hidden = voice.find("KeySig")
    assert hidden.findtext("visible") == "0" and hidden.findtext("concertKey") == "2"


def test_a_change_of_metre_hides_its_courtesy_signature_too(tmp_path: Path) -> None:
    bars = [bar() for _ in range(4)]
    bars[3] = bar(head="<TimeSig><sigN>3</sigN><sigD>4</sigD></TimeSig>")
    target = tmp_path / "out.mscz"
    report = lay_out_jumps(write_mscz(tmp_path / "t.mscz", bars), target,
                           JumpPlan(jump=3, coda=4))
    assert report.changes[0]["courtesy_hidden"] == ["time"]
    bars_out = real_bars(read(target))
    hidden = bars_out[2].find("voice/TimeSig")
    assert hidden.findtext("visible") == "0" and hidden.findtext("sigN") == "3"
    # the time signature opens the Coda's system as well: the label goes further left
    offset = bars_out[3].find("voice/StaffText/offset")
    assert float(offset.get("x")) == jumps.coda_offset(0, True)


def test_no_change_after_the_jump_hides_nothing(tmp_path: Path) -> None:
    bars = [bar() for _ in range(4)]
    target = tmp_path / "out.mscz"
    report = lay_out_jumps(write_mscz(tmp_path / "n.mscz", bars), target,
                           JumpPlan(jump=3, coda=4))
    assert report.changes[0]["courtesy_hidden"] == []
    assert real_bars(read(target))[2].find("voice/KeySig") is None


def test_a_bar_line_already_set_is_kept(tmp_path: Path) -> None:
    bars = [bar() for _ in range(4)]
    bars[2] = bar(line="<BarLine><subtype>end</subtype></BarLine>")
    target = tmp_path / "out.mscz"
    report = lay_out_jumps(write_mscz(tmp_path / "e.mscz", bars), target, JumpPlan(jump=3))
    assert report.changes[0]["double_bar_line"] is False
    lines = real_bars(read(target))[2].findall("voice/BarLine")
    assert [b.findtext("subtype") for b in lines] == ["end"]


def test_a_jump_from_the_last_bar_stands_under_it_with_no_frame(tmp_path: Path) -> None:
    target = tmp_path / "out.mscz"
    report = lay_out_jumps(da_capo(tmp_path), target, JumpPlan(fine=3, jump=8))
    root = read(target)
    jump = real_bars(root)[7].find("Jump")
    assert words(jump) == "D.C. al Fine" and jump.findtext("placement") == "below"
    assert staff(root).find("HBox") is None
    assert "no frame" in report.changes[1]["placed"]
    fine = real_bars(root)[2].find("voice/StaffText")
    assert words(fine) == "Fine" and fine.findtext("frameType") == "1"


def test_the_frames_go_after_the_multi_bar_rest_shown_for_the_jump(tmp_path: Path) -> None:
    """MuseScore keeps a multi-bar rest right after its first bar: a frame put
    between the two would separate the rest from the bar it is shown for. And
    the courtesy signature MuseScore would draw is on the rest, which is what is
    shown, so it is hidden there as well."""
    bars = [bar() for _ in range(4)]
    bars[3] = bar(head="<KeySig><concertKey>-1</concertKey></KeySig>")
    bars.insert(3, collapsed(1))
    target = tmp_path / "out.mscz"
    lay_out_jumps(write_mscz(tmp_path / "m.mscz", bars), target, JumpPlan(jump=3, coda=4))
    children = list(staff(read(target)))
    tags = [c.tag if c.find("multiMeasureRest") is None else "Rest" for c in children]
    assert tags[3:7] == ["Measure", "Rest", "HBox", "HBox"]
    assert children[4].find("voice/KeySig/visible").text == "0"


def test_every_sign_reaches_the_part_linked_to_the_scores(tmp_path: Path) -> None:
    target = tmp_path / "out.mscz"
    report = lay_out_jumps(da_capo(tmp_path), target, AL_CODA)
    assert all(c["in_parts"] == ["0_Sax"] for c in report.changes if "mark" in c)
    score, part = read(target), read(target, PART)
    for tag in ("StaffText", "Jump", "HBox"):
        originals = [e.findtext("eid") for e in score.iter(tag)]
        copies = [e.findtext("linkedTo") for e in part.iter(tag)]
        assert originals and all(originals) and copies == originals, tag
    score_line = real_bars(score)[4].find("voice/BarLine")
    part_line = real_bars(part)[4].find("voice/BarLine")
    assert part_line.findtext("linkedTo") == score_line.findtext("eid")
    assert part_line.findtext("subtype") == "double"
    # the copy carries the properties itself: MuseScore reads them from the part
    segno = real_bars(part)[1].find("voice/StaffText")
    assert segno.findtext("frameType") == "2" and segno.find("eid") is None
    assert real_bars(part)[4].find("voice/KeySig/visible").text == "0"


def test_running_it_twice_adds_nothing(tmp_path: Path) -> None:
    once, twice = tmp_path / "once.mscz", tmp_path / "twice.mscz"
    lay_out_jumps(da_capo(tmp_path), once, AL_CODA)
    report = lay_out_jumps(once, twice, AL_CODA)
    assert report.changes == []
    assert len(report.notes) == 4
    assert ET.tostring(read(once)) == ET.tostring(read(twice))


# -- making room for the words ----------------------------------------------------------
def fake_musescore(log: list[Path]) -> jumps.Converter:
    """Lay the score out as MuseScore does when the jump's system is already full.

    Without a line break bars 1-5 fill the first system, so the jump's bar (5)
    ends at the margin and its frame has gone to a line of its own. With a break
    in the first bars, the jump's system starts later and has room for it.
    """
    def convert(source: Path, output: Path) -> None:
        log.append(source)
        with zipfile.ZipFile(source) as archive:
            main = next(n for n in archive.namelist()
                        if n.endswith(".mscx") and "/" not in n)
            data = archive.read(main)
        if output.suffix == ".mscx":
            output.write_bytes(data)
            return
        measures = real_bars(ET.fromstring(data))
        broken = any(m.find("LayoutBreak") is not None for m in measures[:4])
        rows = []                        # (right edge, system) of each bar
        for number in range(1, len(measures) + 1):
            if not broken:
                rows.append((number * 20_000.0, 0) if number <= 5
                            else ((number - 5) * 30_000.0, 1))
            elif number <= 2:
                rows.append((number * 50_000.0, 0))
            else:
                rows.append(((number - 2) * 25_000.0 + 5_000, 1) if number <= 5
                            else ((number - 5) * 30_000.0, 2))
        elements = "".join(
            f'<element id="{i}" x="{right - 5_000}" y="{system * 10_000}" sx="5000" '
            f'sy="4000" page="0"/>' for i, (right, system) in enumerate(rows))
        output.write_text(f"<score><elements>{elements}</elements></score>")
    return convert


def test_a_full_system_is_broken_before_the_jump(tmp_path: Path) -> None:
    log: list[Path] = []
    target = tmp_path / "out.mscz"
    report = lay_out_jumps(da_capo(tmp_path), target, AL_CODA, fake_musescore(log))
    layouts = [c for c in report.changes if "layout" in c]
    assert [c["layout"] for c in layouts] == ["score", "0_Sax"]
    assert all(c["jump_frame_fits"] for c in layouts)
    assert [c["line_breaks_added_after_bars"] for c in layouts] == [[2], [2]]
    for member in ("Prova.mscx", PART):
        breaks = [n for n, m in enumerate(real_bars(read(target, member)), 1)
                  if m.find("LayoutBreak") is not None]
        assert breaks == [2], member
    # the part is laid out on its own, as a score of its own
    assert any(path.name == "part.mscz" for path in log)


def test_a_system_that_never_makes_room_is_reported(tmp_path: Path) -> None:
    def never(source: Path, output: Path) -> None:
        fake_musescore([])(source, output)
        if output.suffix == ".mpos":     # the jump's bar always ends at the margin
            root = ET.parse(output).getroot()
            for element in root.iter("element"):
                element.set("y", "0")
            jump = root.find("elements")[4]
            jump.set("x", str(100_000 - 5_000))
            ET.ElementTree(root).write(output)

    target = tmp_path / "out.mscz"
    report = lay_out_jumps(da_capo(tmp_path, with_part=False), target,
                           JumpPlan(jump=5, coda=6), never)
    assert report.changes[-1]["jump_frame_fits"] is False
    assert "by hand" in report.notes[-1]
    assert len(report.changes[-1]["line_breaks_added_after_bars"]) <= jumps.MAX_BREAKS


MUSESCORE = real_musescore()


@pytest.mark.musescore
@pytest.mark.skipif(MUSESCORE is None, reason="no MuseScore command line available")
def test_musescore_opens_the_laid_out_score_and_keeps_the_jump(tmp_path: Path) -> None:
    assert MUSESCORE is not None

    def convert(source: Path, output: Path) -> None:
        environment = dict(os.environ)
        environment.setdefault("QT_QPA_PLATFORM", "offscreen")
        subprocess.run([MUSESCORE, "-o", str(output), str(source)], capture_output=True,
                       timeout=600, env=environment, check=False)
        assert output.exists()

    target = tmp_path / "out.mscz"
    report = lay_out_jumps(da_capo(tmp_path), target, AL_CODA, convert)
    assert [c["jump_frame_fits"] for c in report.changes if "layout" in c] == [True, True]
    resaved = tmp_path / "resaved.mscx"
    convert(target, resaved)
    root = ET.parse(resaved).getroot()
    jump = root.find(".//Jump")
    assert jump is not None and jump.findtext("jumpTo") == "segno"
    assert [h.findtext("width") for h in root.iter("HBox")] == ["20", "10"]


# -- the markers a jump plays by -------------------------------------------------------
def test_every_sign_carries_the_invisible_marker_the_jump_finds_it_by(tmp_path: Path) -> None:
    target = tmp_path / "out.mscz"
    report = lay_out_jumps(da_capo(tmp_path), target, AL_CODA)
    assert [c.get("marker") for c in report.changes] == ["segno", "coda", None, "codab"]
    score, part = read(target), read(target, PART)
    for bars, linked in ((real_bars(score), False), (real_bars(part), True)):
        found = {index + 1: [m.findtext("label") for m in measure.findall("Marker")]
                 for index, measure in enumerate(bars) if measure.find("Marker") is not None}
        assert found == {2: ["segno"], 3: ["coda"], 6: ["codab"]}
        for marker in (m for measure in bars for m in measure.findall("Marker")):
            assert marker.findtext("visible") == "0"
            assert (marker.find("linkedTo") is not None) == linked
    originals = [m.findtext("eid") for m in score.iter("Marker")]
    assert [m.findtext("linkedTo") for m in part.iter("Marker")] == originals


def test_a_fine_gets_its_marker_and_one_already_laid_out_gets_only_that(
        tmp_path: Path) -> None:
    once = tmp_path / "once.mscz"
    lay_out_jumps(da_capo(tmp_path), once, JumpPlan(fine=4, jump=8))
    bars = real_bars(read(once))
    assert [m.findtext("label") for m in bars[3].findall("Marker")] == ["fine"]
    # a file laid out before the markers: the text is kept, the marker added
    older = tmp_path / "older.mscz"
    with zipfile.ZipFile(once) as source, zipfile.ZipFile(older, "w") as out:
        for name in source.namelist():
            data = source.read(name)
            if name == "Prova.mscx":
                root = read(once)
                for measure in real_bars(root):
                    for marker in measure.findall("Marker"):
                        measure.remove(marker)
                data = ET.tostring(root)
            out.writestr(name, data)
    report = lay_out_jumps(older, tmp_path / "again.mscz", JumpPlan(fine=4))
    assert report.changes == [{"mark": "Fine", "bar": 4, "marker": "fine", "in_parts": ["0_Sax"]}]
    assert len(real_bars(read(tmp_path / "again.mscz"))[3].findall("voice/StaffText")) == 1


def test_a_repeat_ending_the_jump_bar_is_kept_on_every_staff(tmp_path: Path) -> None:
    """MuseScore keeps the repeat on the first staff's bar only: the staff below
    must not get a double bar line there either."""
    first = [bar() for _ in range(4)]
    first[2] = bar(measure="<endRepeat>2</endRepeat>")
    body = document(first).replace(
        '<Part id="1">', '<Part id="2"><Staff><StaffType group="pitched"/></Staff>'
        "<Instrument><longName>Tuba</longName></Instrument></Part><Part id=\"1\">", 1)
    second = '<Staff id="2">' + "".join(bar() for _ in range(4)) + "</Staff>"
    body = body.replace("</Staff></Score>", "</Staff>" + second + "</Score>")
    source = tmp_path / "two.mscz"
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr("Prova.mscx", body)
    target = tmp_path / "out.mscz"
    report = lay_out_jumps(source, target, JumpPlan(jump=3))
    assert report.changes[0]["double_bar_line"] is False
    assert read(target).find(".//BarLine") is None


def _midi_pitches(path: Path) -> list[int]:
    """The pitches a MIDI file starts, in the order they start."""
    data, pos, found = path.read_bytes(), 14, []
    while pos < len(data):
        kind, length = data[pos:pos + 4], int.from_bytes(data[pos + 4:pos + 8], "big")
        chunk, pos = data[pos + 8:pos + 8 + length], pos + 8 + length
        if kind != b"MTrk":
            continue
        i, status, events = 0, 0, []

        def number(at: int, chunk: bytes = chunk) -> tuple[int, int]:
            value = 0
            while True:
                value, at = (value << 7) | (chunk[at] & 0x7F), at + 1
                if not chunk[at - 1] & 0x80:
                    return value, at
        tick = 0
        while i < len(chunk):
            delta, i = number(i)
            tick += delta
            if chunk[i] == 0xFF:
                size, i = number(i + 2)
                i += size
                continue
            if chunk[i] in (0xF0, 0xF7):
                size, i = number(i + 1)
                i += size
                continue
            if chunk[i] & 0x80:
                status, i = chunk[i], i + 1
            if status & 0xF0 in (0xC0, 0xD0):
                i += 1
                continue
            if status & 0xF0 == 0x90 and chunk[i + 1]:
                events.append((tick, chunk[i]))
            i += 2
        found += events
    return [pitch for _tick, pitch in sorted(found)]


@pytest.mark.musescore
@pytest.mark.skipif(MUSESCORE is None, reason="no MuseScore command line available")
def test_musescore_plays_the_ds_al_coda_by_its_markers(tmp_path: Path) -> None:
    """One note a bar, a different one each bar: the D.S. goes back to the segno,
    leaves at To Coda and plays the Coda, as the player would."""
    assert MUSESCORE is not None
    scale = ((60, 14), (62, 16), (64, 18), (65, 13), (67, 15), (69, 17))   # C D E F G A
    bars = [f"<Measure><voice><Chord><durationType>half</durationType><Note>"
            f"<pitch>{pitch}</pitch><tpc>{tpc}</tpc></Note></Chord></voice></Measure>"
            for pitch, tpc in scale]
    source = write_mscz(tmp_path / "s.mscz", bars)
    target = tmp_path / "out.mscz"
    lay_out_jumps(source, target, AL_CODA)
    environment = dict(os.environ)
    environment.setdefault("QT_QPA_PLATFORM", "offscreen")
    for output in (tmp_path / "out.mscx", tmp_path / "out.mid"):
        subprocess.run([MUSESCORE, "-o", str(output), str(target)], capture_output=True,
                       timeout=600, env=environment, check=False)
        assert output.exists()
    assert len(ET.parse(tmp_path / "out.mscx").getroot().findall(".//Marker")) == 3
    assert _midi_pitches(tmp_path / "out.mid") == [60, 62, 64, 65, 67, 62, 64, 69]
