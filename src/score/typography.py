"""The fonts and sizes a score's texts are printed in.

A score made in MuseScore 3 and opened in MuseScore 4 can come out with its
titles, instrument names and bar numbers in the music font - the one that draws
noteheads and clefs - at twelve points, the bar numbers over every staff. The
notes are right and the page looks wrong. This sets the text font, the music
font and the bar numbers of a ``.mscz`` again, in its style sheet and in every
part's, and can put the sizes back to the ones MuseScore 4 starts a score with.
Nothing else in the file changes.
"""

from __future__ import annotations

import re
import tempfile
from collections.abc import Callable, Mapping
from pathlib import Path
from xml.etree import ElementTree as ET

from .file_tools import EditReport
from .mscore_file import ScoreFile, ScoreFileError
from .xml_security import secure_fromstring

Convert = Callable[[Path, Path], object]

#: Fonts that draw music symbols: a text set in one of them is printed in glyphs.
MUSIC_FONTS = ("Leland", "Bravura", "Emmentaler", "Gonville", "MuseJazz", "Petaluma",
               "Finale Maestro", "Finale Broadway", "Finale Jazz", "Finale Ash",
               "Finale Engraver", "Finale Legacy")
#: The text font that goes with a music font, where it is not the music font's
#: name followed by " Text" (MuseScore's own pairs).
MUSIC_TEXT_FONTS = {"Emmentaler": "MScore Text", "Gonville": "Gootville Text"}
#: Where the bar numbers are printed, by the names MuseScore 4 writes.
BAR_NUMBERS = {"system": "above-system", "every-staff": "on-all-staves"}
#: Which systems print the instrument's name beside them. MuseScore writes 0 for
#: the long name, 1 for the short and 2 for none.
INSTRUMENT_NAMES = {
    "none": {"hideInstrumentNameIfOneInstrument": "1",
             "firstSystemInstNameVisibility": "2", "subsSystemInstNameVisibility": "2"},
    "first-system": {"hideInstrumentNameIfOneInstrument": "0",
                     "firstSystemInstNameVisibility": "0",
                     "subsSystemInstNameVisibility": "2"},
    "every-system": {"hideInstrumentNameIfOneInstrument": "0",
                     "firstSystemInstNameVisibility": "0",
                     "subsSystemInstNameVisibility": "1"},
}
#: The settings that say how big and in what style a text is printed.
_SIZES = re.compile(r"(FontSize|FontStyle|FontSpatiumDependent|MusicalSymbolSize)$")
_MINIMAL = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<score-partwise version="4.0"><part-list><score-part id="P1"><part-name>Flute'
    "</part-name></score-part></part-list><part id=\"P1\"><measure number=\"1\">"
    "<attributes><divisions>1</divisions><time><beats>4</beats><beat-type>4</beat-type>"
    "</time><clef><sign>G</sign><line>2</line></clef></attributes><note><pitch><step>C"
    "</step><octave>5</octave></pitch><duration>4</duration><type>whole</type></note>"
    "</measure></part></score-partwise>")


def is_music_font(name: str) -> bool:
    """Whether ``name`` draws music symbols rather than letters ("Leland Text" does not)."""
    plain = name.strip().casefold()
    return any(plain == font.casefold() for font in MUSIC_FONTS)


def musescore_style(convert: Convert) -> dict[str, str]:
    """The style MuseScore gives a score that sets none: its own defaults."""
    with tempfile.TemporaryDirectory() as scratch:
        source = Path(scratch) / "empty.musicxml"
        source.write_text(_MINIMAL, encoding="utf-8")
        built = Path(scratch) / "empty.mscz"
        convert(source, built)
        with ScoreFile.open(built) as sf:
            return _values(_sheets(sf)[0][1])


def _sheets(sf: ScoreFile) -> list[tuple[Path | None, ET.Element]]:
    """Every style of the file: the score's sheet, each part's, and any inline one."""
    found: list[tuple[Path | None, ET.Element]] = []
    for path in sorted(sf.room.rglob("*.mss")):
        root = secure_fromstring(path.read_bytes())
        style = root.find("Style")
        if style is not None:
            found.append((path, root))
    for document in [sf.main, *sf.parts.values()]:
        if document.score.find("Style") is not None:
            found.append((None, document.score))
    if not found:
        raise ScoreFileError("the file has no style sheet to change; open it in MuseScore "
                             "and save it once")
    return found


def _values(root: ET.Element) -> dict[str, str]:
    style = root.find("Style")
    return {child.tag: (child.text or "") for child in (style if style is not None else [])}


def set_typography(source: Path, target: Path, *, text_font: str, music_font: str,
                   bar_numbers: str, sizes: str, overrides: Mapping[str, str],
                   convert: Convert, instrument_names: str = "keep") -> EditReport:
    """Write ``source`` to ``target`` with its texts in ``text_font``.

    ``sizes`` is ``keep`` or ``musescore`` (the sizes and styles of a new
    MuseScore 4 score); ``bar_numbers`` is ``system``, ``every-staff``, ``none``
    or ``keep``; ``instrument_names`` is ``none``, ``first-system``,
    ``every-system`` or ``keep``; ``overrides`` sets any style setting by its
    MuseScore name.
    """
    if is_music_font(text_font):
        raise ScoreFileError(f"{text_font} draws music symbols, not letters: a text set in it "
                             "is unreadable. Name a text font such as Edwin, the one MuseScore "
                             "4 uses, or 'Leland Text'")
    if bar_numbers not in (*BAR_NUMBERS, "none", "keep"):
        raise ScoreFileError("bar_numbers is system, every-staff, none or keep")
    if instrument_names not in (*INSTRUMENT_NAMES, "keep"):
        raise ScoreFileError("instrument_names is none, first-system, every-system or keep")
    if sizes not in ("keep", "musescore"):
        raise ScoreFileError("sizes is keep or musescore")
    defaults = musescore_style(convert)
    text_default = defaults.get("titleFontFace", "Edwin")
    report = EditReport(str(target))
    with ScoreFile.open(source) as sf:
        sheets = _sheets(sf)
        for path, root in sheets:
            style = root.find("Style")
            assert style is not None
            current = _values(root)
            unknown = sorted(set(overrides) - set(current) - set(defaults))
            if unknown:
                raise ScoreFileError(f"no style setting called {', '.join(unknown)}")
            wanted: dict[str, str] = {}
            for name in set(current) | {k for k in defaults if k.endswith("FontFace")}:
                if name.endswith("FontFace"):
                    # a text the default prints in the text font follows it; the
                    # others (tablature digits, figured bass) keep their own
                    wanted[name] = (text_font if defaults.get(name, text_default) == text_default
                                    else defaults[name])
                elif sizes == "musescore" and _SIZES.search(name) and name in defaults:
                    wanted[name] = defaults[name]
            wanted["musicalSymbolFont"] = music_font
            wanted["musicalTextFont"] = (music_font if defaults.get("musicalTextFont")
                                         == defaults.get("musicalSymbolFont")
                                         else MUSIC_TEXT_FONTS.get(music_font.strip(),
                                                                   f"{music_font} Text"))
            if bar_numbers == "none":
                wanted["showMeasureNumber"] = "0"
            elif bar_numbers != "keep":
                wanted["showMeasureNumber"] = "1"
                wanted["measureNumberPlacementMode"] = BAR_NUMBERS[bar_numbers]
            if instrument_names != "keep":
                wanted.update(INSTRUMENT_NAMES[instrument_names])
            wanted.update(overrides)
            changed = 0
            for name, value in sorted(wanted.items()):
                element = style.find(name)
                if element is None:
                    element = ET.SubElement(style, name)
                if (element.text or "") != value:
                    element.text = value
                    changed += 1
            if path is not None:
                path.write_text('<?xml version="1.0" encoding="UTF-8"?>\n'
                                + ET.tostring(root, encoding="unicode"), encoding="utf-8")
            report.changes.append({"style": path.name if path else "inline",
                                   "settings_changed": changed})
        sf.save_as(target)
    report.notes.append(f"texts in {text_font}, music in {music_font}"
                        + ("; sizes as MuseScore 4 starts a score" if sizes == "musescore" else ""))
    return report


def written_pitch_copy(source: Path, target: Path) -> bool:
    """Copy a score shown at concert pitch, shown at written pitch instead.

    A MuseScore file saved with Concert Pitch on exports its MusicXML at
    sounding pitch, with each part's written key, and marks the parts with
    ``<for-part>``, which nothing that reads MusicXML here takes into account:
    a B-flat clarinet's written D comes back as a written C. Turning the
    display off in a copy gives the MusicXML every other file has - written
    notes and each part's transposition. Returns False, writing nothing, for a
    score that is not shown at concert pitch.
    """
    with ScoreFile.open(Path(source)) as sf:
        shown = False
        for sheet, root in _sheets(sf):
            style = root.find("Style")
            element = style.find("concertPitch") if style is not None else None
            if element is not None and (element.text or "").strip() == "1":
                element.text = "0"
                shown = True
                if sheet is not None:
                    sheet.write_text('<?xml version="1.0" encoding="UTF-8"?>\n'
                                     + ET.tostring(root, encoding="unicode"),
                                     encoding="utf-8")
        if shown:
            sf.save_as(Path(target))
        return shown

