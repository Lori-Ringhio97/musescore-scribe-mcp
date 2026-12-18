"""A page MuseScore engraves from known notes, read back by the page reader.

Synthetic ground truth, as much of it as wanted: write a score, have MuseScore
print it, measure the print, compare. An engraved page is easier than a scan
or a photograph, so passing here proves the reader's arithmetic, not that it
copes with a real page - the tests on scanned pages stay. What it does give is
a benchmark that any change to ``src/omr`` can be run against.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from tests.conftest import real_musescore

np = pytest.importorskip("numpy")

from src.models import MeasureSpec, PartSpec, ScoreSpec  # noqa: E402
from src.omr.raster import available  # noqa: E402
from src.omr.reader import PageReader  # noqa: E402
from src.score.musicxml import score_to_musicxml  # noqa: E402
from src.score.notation import measure_events  # noqa: E402

MUSESCORE = real_musescore()
pytestmark = [
    pytest.mark.musescore,
    pytest.mark.skipif(MUSESCORE is None, reason="no MuseScore command line available"),
    pytest.mark.skipif(not available()["pdftoppm"], reason="pdftoppm is not installed"),
]

BARS = ["c5:1/4 d5:1/4 e5:1/4 f5:1/4", "g5:1/4 a5:1/4 b5:1/4 c6:1/4",
        "e4:1/4 f4:1/4 g4:1/4 a4:1/4", "d5:1/2 b4:1/2", "f5:1/4 e5:1/4 d5:1/4 c5:1/4",
        "a4:1/4 g4:1/4 f4:1/4 e4:1/4", "c5:1/1", "g4:1/1"] * 2


@pytest.fixture(scope="module")
def page(tmp_path_factory) -> PageReader:
    folder = tmp_path_factory.mktemp("roundtrip")
    score = ScoreSpec(document_id="rt", title="round trip", parts=[PartSpec(
        id="P1", name="Flute", measures=[
            MeasureSpec(number=n, events=measure_events(line, f"m{n}"))
            for n, line in enumerate(BARS, 1)])])
    source = folder / "rt.musicxml"
    source.write_text(score_to_musicxml(score), encoding="utf-8")
    environment = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    subprocess.run([MUSESCORE, "-o", str(folder / "rt.pdf"), str(source)],
                   env=environment, capture_output=True, timeout=300, check=False)
    assert (folder / "rt.pdf").exists(), "MuseScore did not print the score"
    return PageReader(folder / "rt.pdf", 1, cache_dir=folder / "cache")


def _expected(kind: str) -> list[str]:
    """The pitches written with a filled or a half-note head, in order."""
    out = []
    for line in BARS:
        for token in line.split():
            pitch, length = token.split(":")
            if (length == "1/1") == (kind == "whole"):
                out.append(pitch.upper())
    return out


def _in_order(wanted: list[str], read: list[str]) -> int:
    """How many of ``wanted`` appear in ``read`` in the same order."""
    found, at = 0, 0
    for pitch in wanted:
        try:
            at = read.index(pitch, at) + 1
            found += 1
        except ValueError:
            continue
    return found


def test_every_system_is_found(page: PageReader) -> None:
    assert len(page.describe()["staves"]) == 3


def test_quarter_and_half_notes_are_read_in_order(page: PageReader) -> None:
    read = [pitch for index in range(3)
            for onset in page.read(index, clef="treble")
            for pitch in onset.as_dict()["pitches"]]
    wanted = _expected("filled")
    assert _in_order(wanted, read) == len(wanted)


def test_every_bar_line_is_found_and_no_stem_is_taken_for_one(page: PageReader) -> None:
    """Sixteen bars on three systems: sixteen bar lines, each closing a bar."""
    accepted = [line for index in range(3) for line in page.bar_lines(index)
                if line["grade"] >= 0.5]
    assert len(accepted) == len(BARS)
    assert min(line["grade"] for line in accepted) > 0.8


# -- the same page, bent like a photograph ------------------------------------------------
def bend(pixels: np.ndarray, *, bow: float, tilt: float, shadow: float) -> np.ndarray:
    """The distortions of a phone photograph, after Dalitz et al. (2008).

    ``bow`` is a half sine across the page, as a share of its width; ``tilt``
    is rows of climb per column; ``shadow`` darkens the paper towards the
    right-hand edge by that share.
    """
    height, width = pixels.shape
    rows = np.arange(height, dtype=float)
    columns = np.arange(width)
    shift = bow * width * np.sin(np.pi * columns / width) + tilt * (columns - width / 2)
    out = np.empty((height, width))
    for column in columns:
        out[:, column] = np.interp(rows - shift[column], rows, pixels[:, column],
                                   left=255, right=255)
    out *= (1.0 - shadow * columns / width)[None, :]
    return np.clip(out, 0, 255).astype(np.uint8)


@pytest.fixture(scope="module")
def bent_page(page: PageReader, tmp_path_factory) -> PageReader:
    from src.omr.raster import PageSource

    folder = tmp_path_factory.mktemp("bent")
    pixels = bend(page.probe.pixels.astype(float), bow=0.02, tilt=0.01, shadow=0.4)
    path = folder / "bent.pgm"
    path.write_bytes(b"P5\n%d %d\n255\n" % (pixels.shape[1], pixels.shape[0])
                     + pixels.tobytes())
    return PageReader(PageSource(path, cache_dir=folder), 1, probe_dpi=300, read_dpi=300)


def test_a_bent_page_is_read_as_well_as_a_flat_one(bent_page: PageReader) -> None:
    assert len(bent_page.staves) == 3
    assert all(bent_page.bend(index) > 1.5 for index in range(3)), "the bend is reported"
    read = [pitch for index in range(3)
            for onset in bent_page.read(index, clef="treble")
            for pitch in onset.as_dict()["pitches"]]
    wanted = _expected("filled")
    assert _in_order(wanted, read) == len(wanted)
    accepted = [line for index in range(3) for line in bent_page.bar_lines(index)
                if line["grade"] >= 0.5]
    assert len(accepted) == len(BARS)


def test_without_straightening_the_bent_page_loses_its_notes(bent_page: PageReader) -> None:
    """Why the readers straighten: the same page read against one fitted line."""
    read = [pitch for index in range(3)
            for onset in bent_page.read(index, clef="treble", straight=False)
            for pitch in onset.as_dict()["pitches"]]
    assert _in_order(_expected("filled"), read) < 0.6 * len(_expected("filled"))


def test_the_reader_is_measured_against_the_score_it_read(page: PageReader, settings,
                                                         tmp_path_factory) -> None:
    """The page MuseScore printed, and the .mscz it printed it from, through the tool."""
    from src.tools.omr import setup_omr_tools

    folder = Path(page.source.path).parent
    pages = settings.workspace_dir / "pages"
    pages.mkdir(parents=True, exist_ok=True)
    (pages / "rt.pdf").write_bytes((folder / "rt.pdf").read_bytes())
    subprocess.run([MUSESCORE, "-o", str(pages / "rt.mscz"), str(folder / "rt.musicxml")],
                   env=dict(os.environ, QT_QPA_PLATFORM="offscreen"),
                   capture_output=True, timeout=300, check=False)
    assert (pages / "rt.mscz").exists()

    class Registry:
        def __init__(self) -> None:
            self.tools: dict = {}

        def tool(self, *args, **kwargs):
            def decorator(func):
                self.tools[func.__name__] = func
                return func
            return decorator

    registry = Registry()
    setup_omr_tools(registry, settings)
    result = registry.tools["evaluate_score_reading"](
        source=str(pages / "rt.pdf"), corrected_path=str(pages / "rt.mscz"), staff="1",
        read_dpi=300)
    total = result["total"]
    filled = len(_expected("filled"))
    assert total["notes"] == filled + len(_expected("whole"))
    # every stemmed note, at its step; the whole notes carry no stem
    assert total["found"] >= filled and total["precision"] > 0.95
