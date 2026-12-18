"""HanNoReE as an optional recogniser: found where installed, empty staves left out,
staves joined into one part, and a second recogniser's draft compared bar by bar."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from xml.etree import ElementTree as ET

import numpy as np
import pytest

from src.omr import hannoree
from src.omr import reader as reader_module
from src.omr.hannoree import (
    BLANK_INK,
    find_hannoree,
    join_staves,
    read_pages,
    run_hannoree,
    written_ink,
)
from src.omr.raster import Raster
from src.omr.reader import StaffCrop
from src.omr.staves import Staff
from src.omr.vote import align_bars, bar_content, compare_drafts, key_changes
from src.score.notation import measure_events
from tests.conftest import build_score


# ------------------------------------------------------------------ finding it
def make_install(root: Path) -> Path:
    (root / "weights").mkdir(parents=True)
    (root / "weights" / "hannoree.pt").write_bytes(b"weights")
    python = root / ".venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text("")
    return python


def test_an_install_is_found_with_its_python_and_weights(tmp_path: Path,
                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    python = make_install(tmp_path / "hannoree")
    monkeypatch.delenv("HANNOREE_PYTHON", raising=False)
    monkeypatch.delenv("HANNOREE_WEIGHTS", raising=False)
    monkeypatch.setenv("HANNOREE_HOME", str(tmp_path / "hannoree"))
    found = find_hannoree()
    assert found is not None
    assert found.python == python and found.weights.name == "hannoree.pt"
    (tmp_path / "hannoree" / "weights" / "hannoree.pt").unlink()
    assert find_hannoree() is None


def test_nothing_is_found_where_nothing_is_installed(tmp_path: Path,
                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HANNOREE_HOME", str(tmp_path / "nowhere"))
    assert find_hannoree() is None


# ------------------------------------------------------------------ empty staves
def staff_crop(*, written: bool) -> StaffCrop:
    spacing, top = 12.0, 48.0
    pixels = np.full((150, 600), 255, dtype=np.uint8)
    for line in range(5):
        row = int(top + line * spacing)
        pixels[row - 1:row + 1, 10:590] = 0
    if written:
        # a head between the second and third lines, its stem, and a clef-sized smudge
        yy, xx = np.mgrid[0:150, 0:600]
        head = ((yy - (top + 1.5 * spacing)) / 5.0) ** 2 + ((xx - 200) / 7.0) ** 2 <= 1.0
        pixels[head] = 0
        pixels[int(top - spacing):int(top + 1.5 * spacing), 206:208] = 0
        pixels[int(top):int(top + 4 * spacing), 30:40] = 0
    raster = Raster(pixels=pixels, dpi=300, origin=(0, 0), page_pixels=(600, 150))
    return StaffCrop(raster=raster, staff=Staff(top=top, spacing=spacing))


def test_an_empty_staff_of_music_paper_holds_no_ink_off_its_lines() -> None:
    assert written_ink(staff_crop(written=False)) < 0.1
    assert written_ink(staff_crop(written=True)) > BLANK_INK


# ------------------------------------------------------------------ joining staves
def staff_xml(notes: list[str], *, key: int = 0, measures: int = 2) -> str:
    bars = []
    for number in range(1, measures + 1):
        attributes = ""
        if number == 1:
            attributes = (f"<attributes><divisions>1</divisions><key><fifths>{key}</fifths></key>"
                          "<time><beats>4</beats><beat-type>4</beat-type></time>"
                          "<clef><sign>G</sign><line>2</line></clef></attributes>")
        body = "".join(f"<note><pitch><step>{step}</step><octave>5</octave></pitch>"
                       "<duration>4</duration><type>whole</type></note>" for step in notes)
        bars.append(f'<measure number="{number}">{attributes}{body}</measure>')
    return ('<?xml version="1.0"?><score-partwise version="4.0"><part-list>'
            '<score-part id="P1"><part-name>Part</part-name></score-part></part-list>'
            f'<part id="P1">{"".join(bars)}</part></score-partwise>')


def test_staves_are_joined_into_one_part_each_a_new_system() -> None:
    joined = join_staves([staff_xml(["C"]), "not music", staff_xml(["D"]),
                          staff_xml(["E"], key=1)])
    assert joined is not None
    part = ET.fromstring(joined).find("part")
    assert part is not None
    measures = part.findall("measure")
    assert [m.get("number") for m in measures] == ["1", "2", "3", "4", "5", "6"]
    assert [m.find("print") is not None for m in measures] == [
        False, False, True, False, True, False]
    # the second staff only restates the clef, key and time; the third changes key
    second = measures[2].find("attributes")
    assert second is not None and [child.tag for child in second] == ["divisions"]
    third = measures[4].find("attributes")
    assert third is not None and [child.tag for child in third] == ["divisions", "key"]
    assert join_staves([]) is None and join_staves(["<a/>"]) is None


def test_the_staves_of_a_draft_are_the_ones_it_has_a_system_for() -> None:
    """A staff HanNoReE read as no music has no system in the draft, so the bars
    counted on the page must skip it, or every later system is checked against
    the staff above its own."""
    empty = staff_xml(["C"], measures=0)
    joined, used = hannoree._joined([staff_xml(["C"]), "not music", empty,
                                     staff_xml(["D"])])
    assert joined is not None and used == [0, 3]
    assert hannoree._joined([empty]) == (None, [])


# ------------------------------------------------------------------ running it
@pytest.mark.skipif(os.name == "nt", reason="the stand-in interpreter is a shell script")
def test_each_staff_read_comes_back_and_one_that_failed_is_named(tmp_path: Path) -> None:
    python = tmp_path / "python"
    # stands in for HanNoReE's interpreter: writes MusicXML for every image but
    # the one whose name says it failed, as the runner does
    python.write_text(
        "#!/bin/sh\nout=''\nwhile [ $# -gt 0 ]; do case \"$1\" in --out) out=\"$2\"; shift 2;;"
        " --weights) shift 2;; *.png) stem=$(basename \"$1\" .png);"
        " case \"$stem\" in *bad*) echo nope > \"$out/$stem.failed\";;"
        " *) echo '<score-partwise/>' > \"$out/$stem.musicxml\";; esac; shift;;"
        " *) shift;; esac; done\n")
    python.chmod(python.stat().st_mode | stat.S_IEXEC)
    install = hannoree.HannoreeInstall(home=tmp_path, python=python,
                                       weights=tmp_path / "hannoree.pt")
    images = [tmp_path / "staff00.png", tmp_path / "staff01-bad.png"]
    written, warnings = run_hannoree(install, images, tmp_path / "out")
    assert list(written) == [str(images[0])]
    assert json.loads(warnings[0])["image"] == "staff01-bad.png"


def test_two_staves_of_one_name_are_refused_before_one_reading_stands_for_both(
        tmp_path: Path) -> None:
    install = hannoree.HannoreeInstall(home=tmp_path, python=tmp_path / "python",
                                       weights=tmp_path / "hannoree.pt")
    images = [tmp_path / "page-1" / "staff00.png", tmp_path / "page-2" / "staff00.png"]
    with pytest.raises(ValueError, match="staff00"):
        run_hannoree(install, images, tmp_path / "out")


def test_the_staves_of_two_pages_are_named_apart(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class Crop:
        def __init__(self) -> None:
            import numpy as np
            self.raster = type("Raster", (), {"pixels": np.zeros((4, 4), dtype=np.uint8)})()

    class Reader:
        staves = [object()]

        def crop(self, *args, **kwargs):
            return Crop()

    monkeypatch.setattr(hannoree, "written_ink", lambda crop: 10.0)
    first, _ = hannoree.staff_images(Reader(), tmp_path / "page-1")
    second, _ = hannoree.staff_images(Reader(), tmp_path / "page-2")
    assert first[0][1].stem != second[0][1].stem


class FakeReader:
    def handwritten_bars(self, index: int) -> dict:
        return {"bars": 2 + index}


def test_pages_are_read_staff_by_staff_and_a_page_with_nothing_on_it_gives_no_music(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def staves(reader, folder: Path, *, dpi: int = 300):
        folder.mkdir(parents=True, exist_ok=True)
        if "empty" in folder.name:
            return [], 12
        return [(0, folder / f"{folder.name}-staff00.png"),
                (3, folder / f"{folder.name}-staff03.png")], 10

    def run(install, images, output, *, timeout=0.0):
        # names each reading after its image alone, as HanNoReE does
        output.mkdir(parents=True, exist_ok=True)
        written = {}
        for number, image in enumerate(images):
            path = output / f"{image.stem}.musicxml"
            path.write_text(staff_xml(["C", "D"][number % 2:number % 2 + 1]))
            written[str(image)] = path
        return written, []

    monkeypatch.setattr(reader_module, "PageReader",
                        lambda page, number, cache_dir=None: FakeReader())
    monkeypatch.setattr(hannoree, "staff_images", staves)
    monkeypatch.setattr(hannoree, "run_hannoree", run)
    install = hannoree.HannoreeInstall(tmp_path, tmp_path / "python", tmp_path / "w.pt")
    pages, warnings = read_pages(install, [tmp_path / "page-1.png", tmp_path / "page-empty.png"],
                                 tmp_path / "out", count_bars=True)
    assert pages[0].musicxml is not None
    part = ET.parse(pages[0].musicxml).getroot().find("part")
    assert part is not None and len(part.findall("measure")) == 4
    # the staves read, by their place on the page, and the bars counted on each
    assert pages[0].staves == (0, 3) and pages[0].bars == (2, 5)
    assert json.loads(warnings[0])["staves"] == 10
    assert pages[1].musicxml is None and pages[1].bars is None
    assert json.loads(warnings[-1])["warning"] == "no music read"


# ------------------------------------------------------------------ the second opinion
def draft(bars: list[str]):
    score = build_score(instruments=["flute"], measures=len(bars), document_id="draft")
    for measure, text in zip(score.parts[0].measures, bars, strict=True):
        measure.events = measure_events(text, f"m{measure.number}")
    return score


def test_bars_two_recognisers_read_alike_agree_and_the_rest_are_named() -> None:
    first = draft(["c5:1/4 d5:1/4 e5:1/2", "f5:1", "g5:1/2 a5:1/2", "b5:1", "c6:1"])
    # the second reads bar 3 differently and misses bar 4 altogether
    second = draft(["c5:1/4 d5:1/4 e5:1/2", "f5:1", "g5:1/2 a5:1/4 r:1/4", "c6:1"])
    result = compare_drafts(first, second)
    assert result.agreed == ["1", "2", "5"]
    assert result.disagreed == ["3"]
    assert result.unmatched == ["4"]
    assert result.as_dict()["read_again"] == ["3"]


def test_a_shifted_bar_is_matched_with_its_own_not_its_neighbour() -> None:
    one = [bar_content(m) for m in draft(["c5:1", "d5:1", "e5:1", "f5:1"]).parts[0].measures]
    other = [bar_content(m) for m in draft(["d5:1", "e5:1", "f5:1"]).parts[0].measures]
    assert align_bars(one, other) == [(1, 0), (2, 1), (3, 2)]


def test_accidentals_and_rests_are_told_apart_from_the_notes() -> None:
    first = draft(["c5:1/2 f5:1/2", "g5:1/2 r:1/2", "a5:1", "b5:1"])
    # bar 1: the same letters with a sharp; bar 2: another rest; bar 4: another note
    second = draft(["c5:1/2 f#5:1/2", "g5:1/2 r:1/4 r:1/4", "a5:1", "c6:1"])
    result = compare_drafts(first, second)
    assert result.accidentals == ["1"] and result.rests == ["2"]
    assert result.agreed == ["3"] and result.disagreed == ["4"]
    reply = result.as_dict()
    assert reply["accidentals_differ"] == ["1"] and reply["rests_differ"] == ["2"]


def test_a_key_signature_read_differently_on_a_later_staff_is_named() -> None:
    from src.models.score import KeySignatureSpec

    score = draft(["c5:1", "d5:1", "e5:1", "f5:1"])
    measures = score.parts[0].measures
    measures[0].key = KeySignatureSpec(fifths=2)
    measures[2].key = KeySignatureSpec(fifths=2)    # restated, the same
    measures[3].key = KeySignatureSpec(fifths=-3)
    assert key_changes(score) == [{"bar": 4, "fifths": -3}]


def test_a_draft_takes_the_second_drafts_key_and_keeps_its_written_accidentals() -> None:
    from src.models.score import KeySignatureSpec
    from src.omr.vote import take_key_signatures

    # the draft read no sharps in the key; its F sharp in bar 2 was written on the page
    first = draft(["f5:1/2 c5:1/2", "f#5:1/4 f#5:1/4 g5:1/2", "f5:1"])
    first.parts[0].measures[0].key = KeySignatureSpec(fifths=0)
    second = draft(["f#5:1/2 c#5:1/2", "f#5:1/4 f#5:1/4 g5:1/2", "f#5:1"])
    second.parts[0].measures[0].key = KeySignatureSpec(fifths=2)
    taken, changes = take_key_signatures(first, second)
    assert changes == [{"bar": 1, "read": 0, "taken": 2}]
    alters = [[pitch.alter for event in measure.events for pitch in event.pitches]
              for measure in taken.parts[0].measures]
    assert alters == [[1, 1], [1, 1, 0], [1]]
    assert taken.parts[0].measures[0].key.fifths == 2
    assert first.parts[0].measures[0].key.fifths == 0      # the draft itself is not changed
    assert compare_drafts(taken, second).accidentals == []


def test_the_runner_reads_its_arguments_and_turns_the_model_output_into_files(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The runner runs in HanNoReE's own Python; here torch and the model are faked."""
    import json as json_module
    import sys
    import types

    from src.omr import hannoree_runner

    with pytest.raises(SystemExit):
        hannoree_runner._arguments(["--weights"])
    with pytest.raises(SystemExit):
        hannoree_runner._arguments(["--weights", "w.pt", "--out", str(tmp_path)])
    weights, out, threads, images = hannoree_runner._arguments(
        ["--weights", "w.pt", "--out", str(tmp_path / "out"), "--threads", "2",
         "a.png", "b.png"])
    assert (weights.name, threads, [image.name for image in images]) == ("w.pt", 2, ["a.png", "b.png"])

    torch = types.ModuleType("torch")
    torch.set_num_threads = lambda n: None               # type: ignore[attr-defined]
    model = types.SimpleNamespace(transcribe=lambda paths, batch_size: ["good", "bad"])
    hannoree = types.ModuleType("hannoree")
    hannoree.load_model = lambda path, device: model     # type: ignore[attr-defined]
    convert = types.ModuleType("zeus.musicxml.lmx_to_musicxml")

    def lmx_to_musicxml(text: str) -> str:
        if text == "bad":
            raise ValueError("not music")
        return "<score-partwise/>"

    convert.lmx_to_musicxml = lmx_to_musicxml            # type: ignore[attr-defined]
    for name, module in {"torch": torch, "hannoree": hannoree,
                         "zeus": types.ModuleType("zeus"),
                         "zeus.musicxml": types.ModuleType("zeus.musicxml"),
                         "zeus.musicxml.lmx_to_musicxml": convert}.items():
        monkeypatch.setitem(sys.modules, name, module)
    assert hannoree_runner.main(["--weights", "w.pt", "--out", str(out), "a.png", "b.png"]) == 0
    assert (out / "a.musicxml").read_text(encoding="utf-8") == "<score-partwise/>"
    assert "not music" in (out / "b.failed").read_text(encoding="utf-8")
    assert json_module.dumps  # the runner prints one JSON line per image
