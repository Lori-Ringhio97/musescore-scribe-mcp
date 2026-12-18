"""HanNoReE: a first draft of a handwritten part, read one staff at a time.

HanNoReE is OmniOMR's recogniser of handwritten notation. It reads the image of
one staff into music, and on handwritten parts it is the strongest of the
recognisers this plugin knows; on a clean printed page copisteria does better.
Its model is licensed CC BY-NC-SA 4.0, for non-commercial use, so it is never
bundled with or imported into this plugin: the user installs it, and it is run
as a separate program by its own Python, as copisteria and Audiveris are.

Because it reads a staff, not a page, the plugin's page reader does the rest:
it finds the staves, cuts each one out straightened, and leaves out a staff
with nothing written on it - music paper prints more staves than a part fills,
and a recogniser shown an empty staff reads bars of rest into it. The staves
read are joined into one part, each staff starting a new system, so the page's
systems are the draft's.
"""

from __future__ import annotations

import copy
import json
import os
import shutil
import subprocess
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING
from xml.etree import ElementTree as ET

from .recognizers import RecognizerError, _stop

if TYPE_CHECKING:   # the page reader needs numpy, which finding the install does not
    from .reader import PageReader, StaffCrop

#: The interpreters of a virtual environment inside the install, the usual places.
HANNOREE_PYTHONS = (".venv/bin/python", "venv/bin/python",
                    ".venv/Scripts/python.exe", "venv/Scripts/python.exe")
#: Where the model's weights are looked for inside the install.
HANNOREE_WEIGHTS = ("weights/hannoree.pt", "hannoree.pt")
#: A staff with less ink than this off its lines, in square staff spaces, holds
#: nothing written: a clef alone is several times more.
BLANK_INK = 2.0
#: Grey levels below this are ink when a staff is tested for being empty.
INK = 140


@dataclass(frozen=True)
class HannoreeInstall:
    """Where HanNoReE is: its folder, the Python it is installed in, and its weights."""

    home: Path
    python: Path
    weights: Path

    def as_dict(self) -> dict[str, str]:
        return {"home": str(self.home), "python": str(self.python),
                "weights": str(self.weights)}


def hannoree_locations() -> list[Path]:
    """Where an install is looked for when ``HANNOREE_HOME`` does not say."""
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return [base / "hannoree", Path.home() / "hannoree"]


def find_hannoree(home: str | None = None, python: str | None = None,
                  weights: str | None = None) -> HannoreeInstall | None:
    """HanNoReE's install here, or ``None``.

    ``HANNOREE_HOME`` names the folder that holds it, ``HANNOREE_PYTHON`` the
    interpreter it is installed in and ``HANNOREE_WEIGHTS`` the model file;
    without them the data folder's ``hannoree`` and ``~/hannoree`` are tried,
    with a ``.venv`` or ``venv`` and ``weights/hannoree.pt`` inside.
    """
    named = home or os.environ.get("HANNOREE_HOME")
    candidates = [Path(named).expanduser()] if named else hannoree_locations()
    interpreter = python or os.environ.get("HANNOREE_PYTHON")
    model = weights or os.environ.get("HANNOREE_WEIGHTS")
    for candidate in candidates:
        if not candidate.is_dir():
            continue
        found_weights = (Path(model).expanduser() if model else
                         next((candidate / name for name in HANNOREE_WEIGHTS
                               if (candidate / name).is_file()), None))
        if found_weights is None or not found_weights.is_file():
            continue
        if interpreter:
            chosen = Path(interpreter).expanduser()
            located = chosen if chosen.is_file() else shutil.which(interpreter)
            if located:
                return HannoreeInstall(candidate.resolve(), Path(located), found_weights)
            return None
        for relative in HANNOREE_PYTHONS:
            if (candidate / relative).is_file():
                return HannoreeInstall(candidate.resolve(), candidate / relative,
                                       found_weights)
    return None


# -- the staves of a page ---------------------------------------------------------------------
def written_ink(crop: StaffCrop, *, ink: int = INK) -> float:
    """How much is written on a staff: the ink off its five lines, in square staff spaces.

    Counted between a space above the top line and a space below the bottom one,
    leaving out a band around each line and the margins at either end, where a
    bracket or the paper's edge can be. An empty staff of music paper has almost
    none; a staff with anything on it - a clef, a rest - has several.
    """
    import numpy as np

    pixels = crop.raster.pixels
    staff = crop.staff
    spacing = staff.spacing
    if spacing <= 0:
        return 0.0
    height, width = pixels.shape
    top = int(max(0, staff.top - spacing))
    bottom = int(min(height, staff.top + 5 * spacing))
    if bottom <= top:
        return 0.0
    keep = np.ones(height, dtype=bool)
    half = max(1.5, 0.15 * spacing)
    for line in staff.lines:
        keep[int(max(0, line - half)):int(min(height, line + half + 1))] = False
    rows = np.arange(height)
    band = (rows >= top) & (rows < bottom) & keep
    left, right = int(0.03 * width), int(0.98 * width)
    dark = pixels[band, left:right] < ink
    return float(dark.sum()) / (spacing * spacing)


def staff_images(reader: PageReader, folder: Path, *, dpi: int = 300
                 ) -> tuple[list[tuple[int, Path]], int]:
    """Each staff of the page with something written on it, as an image; and how many were empty.

    A staff is cut straightened, with three staff spaces above and below it,
    which is the frame HanNoReE reads. Each image comes with the staff's
    index on the page. The file is named after ``folder`` as well as the
    staff, because HanNoReE names what it reads after the image alone: the
    first staff of every page would otherwise be one file.
    """
    import numpy as np

    from .annotate import write_png

    folder.mkdir(parents=True, exist_ok=True)
    images: list[tuple[int, Path]] = []
    empty = 0
    for index in range(len(reader.staves)):
        crop = reader.crop(index, 0.0, 1.0, above=6, below=6, dpi=dpi, straight=True)
        if written_ink(crop) < BLANK_INK:
            empty += 1
            continue
        pixels = np.asarray(crop.raster.pixels)
        if pixels.dtype != np.uint8:
            pixels = np.clip(pixels, 0, 255).astype(np.uint8)
        images.append((index, write_png(folder / f"{folder.name}-staff{index:02d}.png",
                                        np.stack([pixels] * 3, axis=-1))))
    return images, empty


# -- running it -------------------------------------------------------------------------------
def run_hannoree(install: HannoreeInstall, images: list[Path], output: Path, *,
                 timeout: float = 1800.0) -> tuple[dict[str, Path], list[str]]:
    """Read staff ``images`` with HanNoReE into ``output``.

    Returns the MusicXML written for each image, keyed by the image's path, and
    a warning for each image whose reading could not be made into MusicXML.
    The model is loaded once for all the images; overrunning ``timeout`` stops
    HanNoReE and all it started.
    """
    # HanNoReE writes each reading as <image name>.musicxml in one folder, so
    # two images of one name would leave one reading for both.
    stems = Counter(image.stem for image in images)
    shared = sorted(stem for stem, count in stems.items() if count > 1)
    if shared:
        raise ValueError(f"staff images must have different names: {', '.join(shared)}")
    output.mkdir(parents=True, exist_ok=True)
    if not images:
        return {}, []
    runner = Path(__file__).with_name("hannoree_runner.py")
    arguments = [str(install.python), "-I", "-B", str(runner), "--weights",
                 str(install.weights), "--out", str(output), *(str(image) for image in images)]
    try:
        process = subprocess.Popen(arguments, cwd=install.home, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
                                   start_new_session=os.name != "nt")
    except OSError as error:
        raise RecognizerError(f"HanNoReE could not be started: {error}") from error
    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired as error:
        _stop(process)
        raise RecognizerError(f"HanNoReE did not finish within {timeout:g} seconds") from error
    except BaseException:
        _stop(process)
        raise
    if process.returncode:
        tail = (stdout + stderr)[-1500:]
        raise RecognizerError(f"HanNoReE stopped with exit code {process.returncode}"
                              + (f": {tail}" if tail.strip() else ""))
    written: dict[str, Path] = {}
    warnings: list[str] = []
    for image in images:
        result = output / f"{image.stem}.musicxml"
        if result.is_file():
            written[str(image)] = result
        else:
            failed = output / f"{image.stem}.failed"
            reason = failed.read_text(encoding="utf-8") if failed.is_file() else "no output"
            warnings.append(json.dumps({"warning": "a staff could not be read",
                                        "image": image.name, "reason": reason}))
    return written, warnings


# -- one part from the staves ----------------------------------------------------------------
def join_staves(texts: list[str]) -> str | None:
    """One page's part from the MusicXML of its staves, read top to bottom.

    The first staff gives the score's frame; the bars of every later staff are
    appended to its part and numbered on, each staff starting a new system. A
    clef, key or time signature that only restates the one in force at the
    start of a staff is dropped (a part prints them on every line, but states
    them once); one that changes is kept. A staff that is not MusicXML, or
    holds no bar, is left out.
    """
    return _joined(texts)[0]


def _joined(texts: list[str]) -> tuple[str | None, list[int]]:
    """:func:`join_staves`, and the positions in ``texts`` of the staves it used."""
    used: list[int] = []
    frame: ET.Element | None = None
    part: ET.Element | None = None
    current: dict[str, bytes | None] = {"clef": None, "key": None, "time": None}
    number = 0
    for which, text in enumerate(texts):
        try:
            root = ET.fromstring(text.encode("utf-8"))
        except ET.ParseError:
            continue
        parts = root.findall("part")
        if root.tag != "score-partwise" or not parts:
            continue
        if frame is None:
            frame = copy.deepcopy(root)
            for extra in frame.findall("part")[1:]:
                frame.remove(extra)
            listing = frame.find("part-list")
            if listing is not None:
                for extra in listing.findall("score-part")[1:]:
                    listing.remove(extra)
            part = frame.find("part")
            assert part is not None
            for measure in list(part):
                part.remove(measure)
        assert part is not None
        bars = parts[0].findall("measure")
        if bars:
            used.append(which)
        for position, source in enumerate(bars):
            measure = copy.deepcopy(source)
            for attributes in measure.findall("attributes"):
                for tag in ("clef", "key", "time"):
                    for element in attributes.findall(tag):
                        signature = ET.tostring(element)
                        if position == 0 and current[tag] == signature:
                            attributes.remove(element)
                        else:
                            current[tag] = signature
                if not len(attributes):
                    measure.remove(attributes)
            if position == 0 and number > 0:
                for old in measure.findall("print"):
                    measure.remove(old)
                measure.insert(0, ET.Element("print", {"new-system": "yes"}))
            number += 1
            measure.set("number", str(number))
            measure.attrib.pop("implicit", None)
            part.append(measure)
    if frame is None or not number:
        return None, []
    return ET.tostring(frame, encoding="unicode", xml_declaration=True), used


@dataclass(frozen=True)
class HannoreePage:
    """One page as HanNoReE read it.

    ``musicxml`` is the page's part, one system per staff read, or ``None``
    when nothing on the page was written on or read. ``staves`` are the
    indices, on the page, of the staves in the draft, in order; ``bars``,
    when they were counted, the bars the page reader finds on each of them.
    """

    image: Path
    musicxml: Path | None
    staves: tuple[int, ...] = ()
    bars: tuple[int, ...] | None = None


def read_pages(install: HannoreeInstall, pages: list[Path], output: Path, *,
               timeout: float = 1800.0, count_bars: bool = False
               ) -> tuple[list[HannoreePage], list[str]]:
    """Read page images with HanNoReE: every page in order, and warnings.

    Every page's staves are found and cut by the page reader, all of them read
    in one run of the model, and joined page by page. A page with nothing
    written on it gives no music rather than bars of rest. With
    ``count_bars`` the bars of each staff read are also counted on the page,
    the way a handwritten part's bar lines are, to check the draft against.
    """
    from .reader import PageReader

    output.mkdir(parents=True, exist_ok=True)
    readers: list[PageReader] = []
    per_page: list[list[tuple[int, Path]]] = []
    warnings: list[str] = []
    for page in pages:
        reader = PageReader(page, 1, cache_dir=output / "cache")
        images, empty = staff_images(reader, output / page.stem)
        if empty:
            warnings.append(json.dumps({"warning": "empty staves left out", "page": page.name,
                                        "staves": empty}))
        readers.append(reader)
        per_page.append(images)
    every = [image for images in per_page for _, image in images]
    written, failures = run_hannoree(install, every, output / "staves", timeout=timeout)
    warnings += failures
    results: list[HannoreePage] = []
    for page, reader, images in zip(pages, readers, per_page, strict=True):
        read = [(index, written[str(image)]) for index, image in images
                if str(image) in written]
        joined, used = _joined([path.read_text(encoding="utf-8") for _, path in read])
        if joined is None:
            warnings.append(json.dumps({"warning": "no music read", "page": page.name}))
            results.append(HannoreePage(page, None))
            continue
        target = output / f"{page.stem}.musicxml"
        target.write_text(joined, encoding="utf-8")
        # the staves the draft has a system for: one HanNoReE read as no music
        # is not among them, or every later system is checked against the wrong staff
        staves = tuple(read[which][0] for which in used)
        bars = (tuple(int(reader.handwritten_bars(index)["bars"]) for index in staves)
                if count_bars else None)
        results.append(HannoreePage(page, target, staves, bars))
    return results, warnings


__all__ = ["BLANK_INK", "HannoreeInstall", "HannoreePage", "find_hannoree",
           "hannoree_locations", "join_staves", "read_pages", "run_hannoree",
           "staff_images", "written_ink"]
