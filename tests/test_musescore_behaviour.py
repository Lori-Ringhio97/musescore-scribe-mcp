"""What the plugin relies on MuseScore's MusicXML import to do.

The round trips in ``test_musescore_roundtrip.py`` check that the music comes
back. These check narrower things the writer was shaped around - behaviours of
one MuseScore version that the next one could change. Each test names the
behaviour and what in the plugin depends on it, so that a failure after a
MuseScore update says what to look at.

All material is generated. The tests are skipped when no MuseScore command line
is available.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from src.models import MeasureSpec, PartSpec, ScoreSpec
from src.score.musicxml import write_musicxml
from src.score.notation import measure_events
from tests.conftest import real_musescore

MUSESCORE = real_musescore()
requires_musescore = pytest.mark.skipif(
    MUSESCORE is None, reason="no MuseScore command line available"
)


def _import(score: ScoreSpec, tmp_path: Path) -> ET.Element:
    """Write ``score`` as MusicXML, let MuseScore import it, return its .mscx."""
    assert MUSESCORE is not None
    source = tmp_path / "probe.musicxml"
    target = tmp_path / "probe.mscx"
    write_musicxml(score, source)
    environment = dict(os.environ)
    environment.setdefault("QT_QPA_PLATFORM", "offscreen")
    completed = subprocess.run([MUSESCORE, "-o", str(target), str(source)],
                               capture_output=True, text=True, timeout=600,
                               env=environment, check=False)
    assert target.exists(), completed.stdout + completed.stderr
    return ET.parse(target).getroot()


def _one_bar(source: str) -> ScoreSpec:
    return ScoreSpec(document_id="probe", title="probe", parts=[
        PartSpec(id="P1", name="Tromba",
                 measures=[MeasureSpec(number=1, events=measure_events(source, "m1"))])])


def _accidentals(root: ET.Element) -> list[ET.Element | None]:
    notes = root.find(".//Score/Staff").iter("Note")
    return [note.find("Accidental") for note in notes]


@pytest.mark.musescore
@requires_musescore
def test_a_courtesy_accidental_is_kept_and_drawn_plain(tmp_path: Path) -> None:
    """``%`` in the measure notation depends on this.

    A flat repeated later in the same bar is one MuseScore's own rules do not
    print. Written plain, its importer dropped it (4.7.4). Written cautionary
    with ``parentheses="no"``, it is kept as a user accidental without brackets.
    If this fails, the courtesy signs an older part prints are being lost or
    bracketed again: see ``src/score/notation.py`` and ``_add_single_note`` in
    ``src/score/musicxml.py``.
    """
    root = _import(_one_bar("e_4:1/4 f4:1/4 e_4:1/4% r:1/4"), tmp_path)
    first, _, repeated = _accidentals(root)
    assert first is not None and first.findtext("subtype") == "accidentalFlat"
    assert repeated is not None, "the courtesy flat was dropped"
    assert repeated.findtext("subtype") == "accidentalFlat"
    assert repeated.findtext("bracket") in (None, "0"), "the courtesy flat is bracketed"


@pytest.mark.musescore
@requires_musescore
def test_a_courtesy_natural_after_the_bar_line_is_kept(tmp_path: Path) -> None:
    """The other half of the same habit: the sign that cancels last bar's flat.

    MuseScore prints nothing on a natural the bar line has already cancelled;
    the engraver of an older part prints it every time, and the validator's
    ``ACCIDENTAL_CANCELLED_WITHOUT_A_SIGN`` asks for it to be entered.
    """
    score = ScoreSpec(document_id="probe", title="probe", parts=[
        PartSpec(id="P1", name="Tromba", measures=[
            MeasureSpec(number=1, events=measure_events("f4:1/2 e_4:1/2", "m1")),
            MeasureSpec(number=2, events=measure_events("e4:1/2% f4:1/2", "m2"))])])
    root = _import(score, tmp_path)
    signs = [a.findtext("subtype") if a is not None else None for a in _accidentals(root)]
    assert signs[2] == "accidentalNatural", signs


@pytest.mark.musescore
@requires_musescore
def test_a_concert_pitch_score_sounds_in_its_key_and_prints_each_part_in_its_own(
        tmp_path: Path) -> None:
    """A B-flat clarinet and an F horn in a concert-pitch score in F major.

    Each part keeps its written notes and its written key, and the writer gives
    MuseScore the transposition: every staff sounds F and B flat, every key is F
    major at concert pitch, and the clarinet's part prints G major. Given the
    concert key instead (as the initializer once did), MuseScore read F major as
    the clarinet's written key - E-flat major at concert pitch - and every note
    entered against it sounded in E flat.
    """
    from src.instruments import PartTemplate
    from src.score.initializer import build_initialized_score

    score = build_initialized_score(
        title="Concert", measures=1, key_fifths=-1, concert_pitch=True,
        document_id="concert",
        parts=[PartTemplate(instrument="bb-clarinet"), PartTemplate(instrument="horn"),
               PartTemplate(instrument="flute")])
    written = {"bb-clarinet": "g4:1/2 c5:1/2", "horn": "c5:1/2 f5:1/2",
               "flute": "f4:1/2 b_4:1/2"}
    for part in score.parts:
        part.measures[0].events = measure_events(written[part.musescore_instrument_id or ""],
                                                 part.id)
    root = _import(score, tmp_path)
    clarinet, horn, flute = root.findall(".//Score/Staff")
    for staff in (clarinet, horn, flute):
        assert [int(item.text or 0) for item in staff.iter("pitch")] == [65, 70]
    assert clarinet.findtext(".//KeySig/concertKey") == "-1"
    assert clarinet.findtext(".//KeySig/actualKey") == "1"
    assert flute.findtext(".//KeySig/concertKey") == "-1"
    # the horn prints C and F; MuseScore 4.7.8 keeps no key signature for a
    # transposing part written in C, its own exports included
    assert [int(item.text or 0) for item in horn.iter("tpc2")] == [14, 13]


@pytest.mark.musescore
@requires_musescore
def test_a_score_saved_at_concert_pitch_is_read_at_written_pitch(tmp_path: Path) -> None:
    """MuseScore exports a concert-pitch file's notes as sounding pitches.

    With Concert Pitch on, a B-flat clarinet's written D5 comes out of the
    MusicXML export as C5 under the written key, and every reader here would
    take that C5 for the written note. ``renderer._export_sync`` exports such a
    file from a copy with the display off. If this fails, every file tool reads
    a concert-pitch score a tone off: see ``typography.written_pitch_copy``.
    """
    from src.config import Settings
    from src.instruments import get_instrument_profile
    from src.score.musicxml_import import load_musicxml
    from src.score.renderer import MuseScoreRenderer
    from src.score.typography import set_typography

    clarinet = get_instrument_profile("bb-clarinet")
    score = ScoreSpec(document_id="probe", title="probe", parts=[
        PartSpec(id="P1", name="Clarinet",
                 musicxml_instrument_id=clarinet.musicxml_instrument_id,
                 instrument_sound=clarinet.instrument_sound,
                 transpose=clarinet.transpose.model_dump(), measures=[
                     MeasureSpec(number=1, events=measure_events("d5:1/1", "m1"))])])
    source = tmp_path / "probe.musicxml"
    write_musicxml(score, source)
    environment = dict(os.environ)
    environment.setdefault("QT_QPA_PLATFORM", "offscreen")
    plain = tmp_path / "plain.mscz"
    subprocess.run([MUSESCORE, "-o", str(plain), str(source)], capture_output=True,
                   timeout=600, env=environment, check=False)
    renderer = MuseScoreRenderer(Settings.from_env())
    concert = tmp_path / "concert.mscz"
    set_typography(plain, concert, text_font="Edwin", music_font="Leland",
                   bar_numbers="keep", sizes="keep",
                   overrides={"concertPitch": "1"}, convert=renderer._export_sync)
    read = tmp_path / "read.musicxml"
    result = renderer._export_sync(concert, read)
    note = load_musicxml(read).parts[0].measures[0].events[0].pitches[0]
    assert (note.step, note.octave) == ("D", 5), "a concert-pitch file read a tone off"
    assert result.get("concert_pitch_display")
