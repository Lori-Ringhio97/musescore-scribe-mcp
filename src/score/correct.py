"""Correct bars of an existing MuseScore file, written in measure notation.

A musician's ``.mscz`` is the master copy: its layout, its style and the marks
they placed by hand are in it. Correcting a few notes must not cost any of
that. So a correction is made in four steps:

1. MuseScore reads the file into the canonical model.
2. The bars are replaced there from their notation, with the same checks
   ``enter_score_measures`` makes: the key the part prints at that bar, and
   every voice filling it.
3. MuseScore builds a file from the model. This gives the new bars their
   beams, accidentals and spacing.
4. Only those bars of only that part's staves are put into the musician's file
   (:mod:`.splice`). Everything else stays as it was.

The marks inside a replaced bar (its dynamics, words and hairpins) come back
through the model with the bar. Their positions in the bar are kept, but a
nudge someone gave a text by hand inside that bar is not. Nothing outside the
bar changes.
"""

from __future__ import annotations

import math
import tempfile
import zipfile
from collections.abc import Callable, Mapping
from fractions import Fraction
from pathlib import Path

from ..models import ScoreSpec, TimeSignatureSpec
from ..models.patch import ReplaceMeasureOperation
from .beams import beam_measure
from .entry import notation_patch, written_keys
from .file_tools import EditReport
from .mscore_file import ScoreFile, ScoreFileError, in_current_format
from .musicxml import score_to_musicxml
from .musicxml_import import load_musicxml
from .normalize import resolve_percussion_events, resolve_tuplet_presentation
from .splice import splice

Convert = Callable[[Path, Path], object]


def _main_name(archive: Path) -> str:
    with zipfile.ZipFile(archive) as bundle:
        names = [name for name in bundle.namelist()
                 if name.endswith(".mscx") and "/" not in name]
    if len(names) != 1:
        raise ScoreFileError(f"{archive.name} holds {len(names)} scores; expected one")
    return names[0]


def correct_measures(source: Path, staged: Path, staff: str,
                     measures: Mapping[str, str | Mapping[str, str]],
                     convert: Convert) -> EditReport:
    """Write ``source`` to ``staged`` with ``measures`` of ``staff``'s part replaced.

    ``measures`` is keyed by bar number, as ``read_score_file_notation`` shows
    them, or by a range ("12-14"). Each value is one line of measure notation,
    or a mapping of voices ("1", "2", and "2.1" for the second staff of a
    two-staff part), exactly as ``enter_score_measures`` takes them.
    """
    with tempfile.TemporaryDirectory() as room:
        ready, renewed = in_current_format(source, Path(room), convert)
        report = _correct(ready, staged, staff, measures, convert)
    if renewed:
        report.notes.append(renewed)
    return report


def _correct(source: Path, staged: Path, staff: str,
             measures: Mapping[str, str | Mapping[str, str]], convert: Convert) -> EditReport:
    with ScoreFile.open(source) as sf:
        info = sf.staff(staff)
        linked = sf.part_of(info)
        if linked is not None:
            raise ScoreFileError(
                f"{info.name} also has an extracted part ({linked[0]}) in this file, and "
                "correcting the score alone would leave the part with the old notes. "
                "Correct the file without its parts, or ask MuseScore to make the part "
                "again after the correction.")
        everyone = sf.staves()
    part_ids = list(dict.fromkeys(item.part_id for item in everyone))
    part_index = part_ids.index(info.part_id)
    part_staves = [item.staff for item in everyone if item.part_id == info.part_id]

    with tempfile.TemporaryDirectory() as scratch:
        work = Path(scratch)
        read = work / "read.musicxml"
        convert(source, read)
        score = load_musicxml(read)
        if len(score.parts) != len(part_ids):
            raise ScoreFileError(f"MuseScore read {len(score.parts)} parts from a file "
                                 f"with {len(part_ids)}; the file cannot be corrected bar "
                                 "by bar")
        part = score.parts[part_index]
        patch = notation_patch(score, part.id, measures, expected_revision=None)
        bars: set[int] = set()
        staves: set[int] = set()
        changes = []
        for operation in patch.operations:
            assert isinstance(operation, ReplaceMeasureOperation)
            assert operation.measure_index is not None     # notation_patch always sets it
            index = operation.measure_index
            old = part.measures[index - 1]
            part.measures[index - 1] = operation.measure
            bars.add(index)
            touched = {event.staff for event in operation.measure.events}
            staves |= {part_staves[number - 1] for number in touched
                       if 1 <= number <= len(part_staves)}
            changes.append({"bar": old.number, "position": index, "part": info.name})
        # what a new bar's events need before they are written; the tempo words of
        # the rest of the score are left as they are
        lengths = written_keys(score, part.id)
        times = _times(score, part.id)
        for index in bars:
            # the rest of the file comes with its beams, and MuseScore draws a
            # flag on every note that has none in a file that has some
            beam_measure(part.measures[index - 1], lengths[index][1], times[index])
        resolve_percussion_events(score)
        resolve_tuplet_presentation(score)
        score.divisions = _divisions(score)
        written = work / "corrected.musicxml"
        written.write_text(score_to_musicxml(score), encoding="utf-8")
        built = work / "built.mscz"
        convert(written, built)

        name = _main_name(source)
        target_text = _read(source, name)
        new_text = splice(target_text, _read(built, _main_name(built)), bars, staves)
        with zipfile.ZipFile(source) as bundle, \
                zipfile.ZipFile(staged, "w", zipfile.ZIP_DEFLATED) as out:
            for item in bundle.infolist():
                data = (new_text.encode("utf-8") if item.filename == name
                        else bundle.read(item.filename))
                out.writestr(item, data)
    return EditReport(
        output_path=str(staged), changes=changes,
        notes=["Only the bars listed were replaced, and only on this part's staves; "
               "every other bar is unchanged. The marks inside a replaced bar were "
               "rebuilt with it, so a text moved by hand inside that bar is back in "
               "its default place."])


def _times(score: ScoreSpec, part_id: str) -> dict[int, TimeSignatureSpec]:
    """The time signature in force in each measure of a part, by position from 1."""
    part = next(item for item in score.parts if item.id == part_id)
    time = score.default_time
    found: dict[int, TimeSignatureSpec] = {}
    for index, measure in enumerate(part.measures, start=1):
        if measure.time is not None:
            time = measure.time
        found[index] = time
    return found


def _divisions(score: ScoreSpec) -> int:
    """Ticks per quarter note that every duration and offset of ``score`` fits.

    The model MuseScore's export reads in counts in the file's own divisions,
    which a new sixteenth or triplet may not fit.
    """
    needed = score.divisions
    for part in score.parts:
        for measure in part.measures:
            values = [measure.actual_duration] if measure.actual_duration else []
            for event in measure.events:
                values += [event.duration, event.offset]
            for direction in measure.directions or []:
                values.append(direction.offset)
            for harmony in measure.harmonies or []:
                values.append(harmony.offset)
            for value in values:
                if value is not None:
                    needed = math.lcm(needed, (Fraction(value) / Fraction(1, 4)).denominator)
    return needed


def _read(archive: Path, name: str) -> str:
    with zipfile.ZipFile(archive) as bundle:
        return bundle.read(name).decode("utf-8")
