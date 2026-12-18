"""Tools that check and correct a MuseScore file that already exists.

The score a musician has corrected by hand is the authority, and these work on
it directly - never through MusicXML, which would lose the corrections, the
layout and the parts. Every edit writes a new file unless ``output_path`` names
the source itself; in that case the source is first confirmed unchanged since it
was read (a save made in MuseScore meanwhile is not overwritten) and a copy is
kept in the workspace. Where a MuseScore command line is available, every file
written is opened with it before the tool reports success.
"""

from __future__ import annotations

import asyncio
import shutil
import tempfile
import time
from fractions import Fraction
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import Context

from ..config import Settings
from ..errors import MuseScoreExecutableNotFound, MuseScoreExportError
from ..models import ScoreSpec
from ..score import drumkit, file_tools, jumps, pages
from ..score.compare import compare
from ..score.mscore_file import (
    ScoreFile,
    ScoreFileError,
    checksum,
    in_current_format,
    name_of,
)
from ..score.musicxml import score_to_musicxml
from ..score.musicxml_import import load_musicxml
from ..score.notation import score_notation
from ..score.renderer import MuseScoreRenderer
from ..score.swings import add_to_notation, file_swings
from ..score.workspace import ScoreWorkspace
from .common import READ_ONLY, WRITE, WRITE_EXTERNAL, keep_alive


def setup_score_file_tools(mcp: Any, workspace: ScoreWorkspace,
                           renderer: MuseScoreRenderer, settings: Settings) -> None:

    def _source(path: str) -> Path:
        resolved = settings.resolve_allowed_path(path, must_exist=True)
        if resolved.suffix.lower() != ".mscz":
            raise ValueError("these tools work on a MuseScore .mscz file")
        return resolved

    def _target(source: Path, output_path: str | None, suffix: str) -> Path:
        if output_path:
            target = settings.resolve_allowed_path(output_path, create_parent=True)
            return target if target.suffix else target.with_suffix(".mscz")
        return workspace.renders_dir / f"{source.stem}-{suffix}.mscz"

    def _opens(path: Path) -> dict[str, Any]:
        """Open the written file with MuseScore, where there is one to open it."""
        try:
            renderer.find_executable()
        except MuseScoreExecutableNotFound:
            return {"opens_in_musescore": None, "why": "no MuseScore command line found"}
        with tempfile.TemporaryDirectory() as scratch:
            try:
                renderer._export_sync(path, Path(scratch) / "check.mscx")
            except MuseScoreExportError as error:
                return {"opens_in_musescore": False, "why": str(error)}
        return {"opens_in_musescore": True}

    def _edit(source: Path, target: Path, run) -> dict[str, Any]:
        """Run an edit into a scratch file, then put it where it was asked for."""
        before = checksum(source)
        with tempfile.TemporaryDirectory() as scratch:
            staged = Path(scratch) / target.name
            report = run(staged)
            check = _opens(staged)
            if check["opens_in_musescore"] is False:
                raise MuseScoreExportError(
                    "MuseScore could not open the edited file; nothing was written.",
                    details={"why": check["why"], "source_path": str(source)})
            kept = None
            if target.resolve() == source.resolve():
                if checksum(source) != before:
                    raise MuseScoreExportError(
                        "The score was saved again while it was being edited; nothing "
                        "was written. Run the tool again on the new version.",
                        details={"source_path": str(source)})
                backups = workspace.root / "backups"
                backups.mkdir(parents=True, exist_ok=True)
                kept = backups / f"{source.stem}-{time.strftime('%Y%m%d-%H%M%S')}.mscz"
                shutil.copy2(source, kept)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(staged, target)
        return {"source_path": str(source), "output_path": str(target),
                "previous_version_kept_at": str(kept) if kept else None,
                **check, "changes": report.changes, "notes": report.notes}

    SCORE_SUFFIXES = (".mscz", ".mscx", ".musicxml", ".xml", ".mxl")

    def _as_score(spec: str, scratch: Path, name: str) -> tuple[ScoreSpec, str, Path | None]:
        """A file or a canonical document, read the way MuseScore reads it.

        Both sides of a comparison go through MuseScore where there is one, so
        what MuseScore rewrites on its own - rests merged, voices renumbered -
        is the same on both sides and is not reported as a difference.
        """
        text = spec.strip()
        path: Path | None = None
        if Path(text).suffix.lower() in SCORE_SUFFIXES:
            path = settings.resolve_allowed_path(text, must_exist=True)
            source, label = path, str(path)
        else:
            document = workspace.load(text)
            source = scratch / f"{name}-document.musicxml"
            source.write_text(score_to_musicxml(document), encoding="utf-8")
            label = f"document {document.document_id}"
        try:
            renderer.find_executable()
            through = True
        except MuseScoreExecutableNotFound:
            through = False
        if through:
            converted = scratch / f"{name}.musicxml"
            renderer._export_sync(source, converted)
            return load_musicxml(converted), label, path
        if source.suffix.lower() in (".mscz", ".mscx"):
            raise ValueError("comparing a MuseScore file needs a MuseScore command line; "
                             "see check_musescore_setup")
        return load_musicxml(source), label, path

    @mcp.tool(title="Compare two versions of a score", annotations=READ_ONLY)
    async def compare_scores(first: str, second: str, parts: list[str] | None = None,
                             start_measure: int | None = None,
                             end_measure: int | None = None,
                             include_marks: bool = True, limit: int = 200,
                             ctx: Context | None = None) -> dict[str, Any]:
        """Every difference between two versions of a score, note by note, by kind.

        For reading back what a musician corrected: ``first`` is usually the
        transcription and ``second`` their corrected file. Each side is a
        ``.mscz``, a MusicXML file or a canonical document id. Bars are aligned
        before they are compared, so a missing bar is one difference rather
        than a shift of every bar after it, and notes are paired by where they
        start. Kinds: ``PITCH`` (with the interval in semitones), ``SPELLING``
        (same sound, other letter), ``DURATION``, ``SUBSTITUTION``,
        ``MISSING``/``EXTRA`` notes, ``BAR_MISSING``/``BAR_EXTRA``, ``KEY``,
        ``TIME``, ``TIE``, ``MARKS`` (on a note), ``DIRECTION`` (dynamics, words,
        hairpins) and ``BARLINE`` (repeats, endings, double bars); bars with the
        same rhythm and other notes are paired as the same bar corrected.
        ``runs`` gathers consecutive changes of one kind: a whole passage a
        fifth out is one wrong transposition, not many wrong notes.
        """
        def run() -> dict[str, Any]:
            with tempfile.TemporaryDirectory() as scratch:
                a, label_a, _ = _as_score(first, Path(scratch), "first")
                b, label_b, _ = _as_score(second, Path(scratch), "second")
            result = compare(a, b, parts=parts, start=start_measure, end=end_measure,
                             include_marks=include_marks, limit=max(1, limit))
            for change in result["changes"]:
                change.pop("second_midis", None)
            return {"first": label_a, "second": label_b, **result}

        return await keep_alive(ctx, asyncio.to_thread(run), "MuseScore is reading both scores")

    @mcp.tool(title="Colour the differences in a copy of a score",
              annotations=WRITE_EXTERNAL)
    async def mark_score_differences(first: str, second: str,
                                     output_path: str | None = None,
                                     parts: list[str] | None = None,
                                     include_marks: bool = True,
                                     ctx: Context | None = None) -> dict[str, Any]:
        """Write a copy of ``second`` with every note that differs from ``first`` coloured.

        ``second`` must be a ``.mscz``; ``first`` is any score
        ``compare_scores`` takes. Open the copy in MuseScore to see the
        differences where they are: red for a different note (pitch,
        spelling, substitution, a note the first has not), blue for a
        different length, orange for a tie or a mark. Notes the first has and
        the second lacks have nothing to colour and are counted instead. The
        source is never changed unless ``output_path`` names it.
        """
        source = _source(second)
        target = _target(source, output_path, "differences")

        def marks() -> tuple[list[dict], dict[str, Any]]:
            with tempfile.TemporaryDirectory() as scratch:
                a, _, _ = _as_score(first, Path(scratch), "first")
                b, _, _ = _as_score(second, Path(scratch), "second")
            result = compare(a, b, parts=parts, include_marks=include_marks,
                             limit=1_000_000)
            index = {part.name: number for number, part in enumerate(b.parts)}
            names = {pair["first"]: pair["second"] for pair in result["parts_compared"]}
            out = []
            for change in result["changes"]:
                colour = file_tools.DIFFERENCE_COLOURS.get(change["kind"])
                if colour is None or change.get("position_in_second") is None \
                        or "voice" not in change:
                    continue
                out.append({"part": index.get(names.get(change["part"], ""), 0),
                            "staff": int(change["voice"].split(".")[0]),
                            "bar": change["position_in_second"],
                            "offset": Fraction(change.get("offset_in_second",
                                                          change["offset"])),
                            "midis": set(change.get("second_midis") or []),
                            "colour": colour})
            summary = {key: result[key] for key in ("counts", "total_changes", "runs")}
            return out, summary

        async def work() -> dict[str, Any]:
            found, summary = await asyncio.to_thread(marks)
            edited = await asyncio.to_thread(
                _edit, source, target,
                lambda staged: file_tools.mark_notes(source, staged, found))
            return {**edited, **summary,
                    "legend": {"red": "different note", "blue": "different length",
                               "orange": "different tie or mark"}}

        return await keep_alive(ctx, work(), "comparing and colouring")

    @mcp.tool(title="Read one staff of a MuseScore file", annotations=READ_ONLY)
    async def read_score_file_staff(source_path: str, staff: str, start_bar: int = 1,
                                    end_bar: int | None = None) -> dict[str, Any]:
        """The notes of one staff of a ``.mscz``, bar by bar, written and sounding.

        Bars are the real bars - a multi-bar rest counts as the bars it stands
        for - so the numbers match the printed part. ``staff`` is a staff number
        from 1 or a part name. Useful for reading a companion part as the
        checkpoint for a transcription: its rehearsal letters fall on the same
        bars.
        """
        source = _source(source_path)

        def read() -> dict[str, Any]:
            with ScoreFile.open(source) as sf:
                info = sf.staff(staff)
                element = sf.staff_element(info.staff)
                last = len(sf.bars(element)) if end_bar is None else end_bar
                rows: dict[int, list[dict]] = {}
                for note in sf.notes(element):
                    if start_bar <= note.bar <= last:
                        rows.setdefault(note.bar, []).append({
                            "at": str(note.at), "voice": note.voice,
                            "written": note.written(info.chromatic),
                            "sounding": name_of(note.pitch, note.tpc),
                            "length": file_tools._length(note.chord),
                            "accidental": note.printed, "tie": note.tied_out,
                            "cue": note.small})
                letters: dict[int, str] = {}
                for number, measure in enumerate(sf.bars(sf.staff_element(1)), 1):
                    for mark in measure.iter("RehearsalMark"):
                        letters.setdefault(number, file_tools.text_of(mark))
                return {"staff": info.staff, "name": info.name,
                        "transposition_semitones": info.chromatic,
                        "bars": len(sf.bars(element)), "rehearsal_letters": letters,
                        "notes": {str(bar): rows[bar] for bar in sorted(rows)}}

        return await asyncio.to_thread(read)

    @mcp.tool(title="Read a MuseScore file as compact notation", annotations=READ_ONLY)
    async def read_score_file_notation(source_path: str, parts: list[str] | None = None,
                                       start_measure: int | None = None,
                                       end_measure: int | None = None,
                                       include_stems: bool = False,
                                       include_marks: bool = True,
                                   ctx: Context | None = None) -> dict[str, Any]:
        """A ``.mscz``'s measures in the notation ``parse_measure_notation`` reads.

        One line per voice per measure, with each part's written key, so a bar
        a musician corrected by hand can be read in a line, compared with the
        transcription, and entered back unchanged. ``parts`` are names or
        positions from 1; omitted, every part. MuseScore converts the file
        first, so this needs its command line; measure numbers are MuseScore's,
        counting every bar of a multi-bar rest. Each measure also lists its
        ``marks``: dynamics, words, hairpins, tempo and rehearsal marks with
        their place in the bar, and its repeats, endings and special bar lines;
        and the swing the file plays from that bar on (``"swing 67"``,
        ``"straight"``), printed or not.
        """
        source = _source(source_path)

        def read() -> dict[str, Any]:
            with tempfile.TemporaryDirectory() as scratch:
                converted = Path(scratch) / "score.musicxml"
                renderer._export_sync(source, converted)
                score = load_musicxml(converted)
            # MuseScore writes no swing to MusicXML: a MuseScore file's own is
            # read, and the words' is not taken for it
            own = source.suffix.lower() in (".mscz", ".mscx")
            played = file_swings(source) if include_marks and own else []
            wanted = None
            if parts:
                wanted = []
                for item in parts:
                    text = item.strip()
                    if text.isdigit() and 1 <= int(text) <= len(score.parts):
                        wanted.append(score.parts[int(text) - 1].id)
                        continue
                    match = [part.id for part in score.parts
                             if part.name.casefold() == text.casefold()]
                    if not match:
                        raise ValueError(f"no part {item!r}; the parts are "
                                         f"{[part.name for part in score.parts]}")
                    wanted += match
            rows = score_notation(score, start=start_measure, end=end_measure,
                                  part_ids=wanted, stems=include_stems,
                                  marks=include_marks, swing=not own)
            add_to_notation(rows, score, played)
            return {"source_path": str(source), "parts": rows}

        return await keep_alive(ctx, asyncio.to_thread(read), "MuseScore is converting the score")

    @mcp.tool(title="Correct bars of an existing score", annotations=WRITE_EXTERNAL)
    async def correct_score_file_measures(source_path: str, measures: dict[str, Any],
                                          staff: str = "1",
                                          output_path: str | None = None,
                                          ctx: Context | None = None) -> dict[str, Any]:
        """Replace bars of one part of a ``.mscz`` with bars written in measure notation.

        For correcting a finished score: a wrong note, a rhythm, a missing rest.
        Only the bars named change, and only on that part's staves. The
        file's layout, its style and every other bar stay exactly as they
        were. Each bar is written as in ``enter_score_measures``: one line per
        voice, read in the key the part prints at that bar. Nothing is written
        if any bar does not fill its measure. Read the bars first with
        ``read_score_file_notation`` and change only what is wrong. Marks
        inside a replaced bar are rebuilt with it, at their places in the bar.
        Writes a new file unless ``output_path`` is the source. Needs a
        MuseScore command line.
        """
        from ..score.correct import correct_measures
        from ..score.entry import EntryError

        source = _source(source_path)
        target = _target(source, output_path, "corrected")
        try:
            return await keep_alive(ctx, asyncio.to_thread(
                _edit, source, target,
                lambda staged: correct_measures(source, staged, staff, measures,
                                                renderer._export_sync)),
                "MuseScore is building the corrected bars")
        except EntryError as exc:
            return {"written": False, "error": str(exc), "problems": exc.problems}

    @mcp.tool(title="Take bars out of an existing score", annotations=WRITE_EXTERNAL)
    async def delete_score_file_bars(source_path: str, first_bar: int | None = None,
                                     last_bar: int | None = None,
                                     by_staff: dict[str, list[str]] | None = None,
                                     output_path: str | None = None,
                                     ctx: Context | None = None) -> dict[str, Any]:
        """Take bars out of a ``.mscz``: ``first_bar`` to ``last_bar`` on every staff,
        or each staff's own bars with ``by_staff``.

        For bars a score should not have: rests entered for a passage a part
        plays under a repeat, or a passage written out twice. The bars go from
        the score and from the parts extracted from it; the music after them
        moves up with its marks, and the layout and style stay. ``by_staff``
        is for a staff entered a few bars out against the others - one part
        writes a repeat out, another plays it - and names every staff's bars,
        as many for each (``{"1": ["275-306"], "2": ["276", "308-338"]}``).
        The marks the whole score shares live on the top staff and move with
        its bars. A tie, slur or hairpin crossing into the bars from outside is
        refused. A key, time signature, clef or repeat in the bars taken out
        goes with them, and the reply names it. Writes a new file unless
        ``output_path`` is the source.
        """
        source = _source(source_path)
        target = _target(source, output_path, "shortened")

        def span(text: str) -> tuple[int, int]:
            first, _, last = str(text).partition("-")
            return int(first), int(last or first)

        def run(staged: Path):
            if by_staff:
                cuts = {int(staff): [span(item) for item in items]
                        for staff, items in by_staff.items()}
                return file_tools.cut_bars(source, staged, cuts)
            if first_bar is None or last_bar is None:
                raise ScoreFileError("give first_bar and last_bar, or by_staff")
            return file_tools.delete_bars(source, staged, first_bar, last_bar)

        try:
            return await keep_alive(ctx, asyncio.to_thread(_edit, source, target, run),
                                    "Taking the bars out")
        except (ScoreFileError, ValueError) as error:
            return {"written": False, "error": str(error)}

    @mcp.tool(title="Add, move or remove marks in an existing score",
              annotations=WRITE_EXTERNAL)
    async def edit_score_file_marks(source_path: str, changes: list[dict[str, Any]],
                                    staff: str = "1", output_path: str | None = None,
                                    ctx: Context | None = None) -> dict[str, Any]:
        """Change the marks of a ``.mscz`` without touching its notes.

        Each change is one dict. ``bar`` is the number MuseScore shows; use
        ``position``, counting from 1, where numbering starts again. ``beat``
        is where in the bar, as a fraction of a whole note ("1/8"), and must
        be where a note or rest starts.

        - ``{"action": "add", "mark": "dynamic", "bar": 88, "beat": "1/8", "value": "ff"}``
        - ``{"action": "add", "mark": "text", "bar": 70, "text": "NO", "placement": "below"}``
        - ``{"action": "add", "mark": "rehearsal", "bar": 13, "text": "1", "frame": "square"}``
        - ``{"action": "add", "mark": "tempo", "bar": 1, "text": "Allegro"}``: the
          standard metronome mark is used when ``bpm`` is not given. "a tempo"
          and "Tempo I" return to the tempo before them or the first one.
        - ``{"action": "add", "mark": "tempo_change", "text": "rall.", "bar": 33,
          "beat": "1/4"}``: the line of MuseScore's Tempo palette (rit., rall.,
          accel., allarg., string., smorz., sost., calando, lentando, morendo,
          precipitando), which plays the change. It runs to ``to_bar``/``to_beat``,
          or else a bar, stopping sooner at the next tempo mark.
        - ``{"action": "add", "mark": "hairpin", "value": "crescendo", "bar": 88,
          "beat": "1/4", "to_bar": 89, "to_beat": "0"}``
        - ``{"action": "add", "mark": "ending", "text": "1.", "bar": 59, "to_bar": 60}``
        - ``{"action": "move", "mark": "dynamic", "bar": 87, "value": "ff",
          "to_bar": 88, "to_beat": "1/8"}``
        - ``{"action": "change", "mark": "text", "bar": 95, "text": "dolce",
          "new_text": "dolce espress."}``, and ``frame`` to box or unbox it
        - ``{"action": "remove", "mark": "hairpin", "bar": 88}``
        - ``{"action": "bar_line", "bar": 6, "style": "normal"}``: also ``double``,
          ``final`` or ``end_repeat``.
        - ``{"action": "start_repeat", "bar": 70}``, or ``"on": false`` to remove it.
        - ``{"action": "add", "mark": "swing", "bar": 15}``: the eighths swing from
          there on, and nothing is printed; with ``"text": "Swing feel"`` the words
          are printed. ``ratio`` is 67 (the triplet swing) unless given, from 50
          (straight) to 80, or "straight"; words such as "Straight 8ths" or
          "Latin" play straight. ``unit`` is ``16th`` to swing sixteenths. A
          change gives a new ``ratio``.

        ``text`` or ``value`` (and ``beat``) say which mark of the bar a move,
        change or remove means; a "pizz." or "arco" is found as a ``text``
        too. Where bar numbers repeat, ``to_position`` names the end bar by
        its position, as ``position`` does the start. ``staff`` is the part a dynamic, word or
        hairpin belongs to; a change that names its own ``"staff"`` goes there
        instead, so one call can mark several parts. A hairpin's ``value`` is
        ``crescendo`` or ``diminuendo`` (``cresc.``, ``decrescendo`` and
        ``dim.`` are read as these). A key a change does not take is a problem,
        not ignored. Tempo words are MuseScore's own tempo marks, never staff
        text: a ``text`` that names a tempo ("Andante", "a tempo") is added as a
        tempo mark, and one that names a tempo change ("poco rit.") as its line;
        the result's ``note`` says so. Rehearsal and tempo marks, tempo changes,
        swing, endings, repeats and bar lines are the whole score's. Every extracted part follows. Either
        all the changes are made or none, and every problem is listed. Writes
        a new file unless ``output_path`` is the source. Needs a MuseScore
        command line.
        """
        from ..score.marks import MarksError, edit_score_marks

        source = _source(source_path)
        target = _target(source, output_path, "marks")
        try:
            return await keep_alive(ctx, asyncio.to_thread(
                _edit, source, target,
                lambda staged: edit_score_marks(source, staged, staff, changes,
                                                renderer._export_sync)),
                "MuseScore is reading the bar numbers")
        except MarksError as exc:
            return {"written": False, "error": str(exc), "problems": exc.problems}

    def _against_page(source: str, score_path: str, pages: list[int] | None,
                      first_staff: int, systems: list[str] | None,
                      handwritten: bool) -> tuple[Path, Path, dict[str, Any]]:
        """The page's systems, the transcription's bars, and how they line up."""
        from ..omr.reader import PageReader
        from ..score import proof

        page_file = settings.resolve_allowed_path(source, must_exist=True)
        score = _source(score_path)
        if pages is None:
            pages = list(range(1, PageReader(page_file, 1).source.page_count() + 1))
        if not pages:
            raise ValueError("pages is empty")
        with tempfile.TemporaryDirectory() as scratch:
            read = Path(scratch) / "score.musicxml"
            renderer._export_sync(score, read)
            units = proof.units_of(load_musicxml(read))
        found = proof.page_systems(page_file, pages, handwritten=handwritten,
                                   first_staff=first_staff)
        return page_file, score, proof.check_bars(units, found, systems)

    @mcp.tool(title="Count a transcription's bars against its page", annotations=READ_ONLY)
    async def check_score_bars_against_page(source: str, score_path: str,
                                            pages: list[int] | None = None,
                                            first_staff: int = 0,
                                            systems: list[str] | None = None,
                                            handwritten: bool = False,
                                            ctx: Context | None = None) -> dict[str, Any]:
        """Line a transcription's bars up with the systems of the page it was read from.

        The one error a score cannot find in itself is a bar or a whole
        system that was never entered: what is there adds up, validates and
        plays. Only the page knows how many bars each system holds. Each
        system of ``pages`` with something written on it is counted, and a
        multi-bar rest counts as the one bar the page prints.

        ``systems`` gives the bars of each system as they were read,
        ``["92-100", "101-108", ...]``. The reply then says whether they cover
        the transcription with no bar left out or entered twice, and which
        systems the page counts differently. Without ``systems``, the page's
        own counts lay the bars out. A count on a handwritten page
        (``handwritten``) sets aside the long stems, the sharps drawn as two
        strokes and the empty paper after the last bar. It can still miss a
        faint bar line, so a disagreement is a place to look, with the lines
        found and set aside listed, and not proof of an error.
        ``first_staff`` skips the staves of the first page above where the
        transcription starts. Needs a MuseScore command line.
        """
        def work() -> dict[str, Any]:
            page_file, score, result = _against_page(source, score_path, pages,
                                                     first_staff, systems, handwritten)
            return {"source": str(page_file), "score_path": str(score), **result}

        return await keep_alive(ctx, asyncio.to_thread(work),
                                "Counting the bars of the page and the score")

    @mcp.tool(title="Proof a transcription against its page", annotations=WRITE)
    async def proof_score_against_page(source: str, score_path: str,
                                       pages: list[int] | None = None,
                                       first_staff: int = 0,
                                       systems: list[str] | None = None,
                                       handwritten: bool = False,
                                       output_dir: str | None = None,
                                       ctx: Context | None = None) -> dict[str, Any]:
        """Images of each page with the same bars of the transcription under every system.

        One PNG per page: each system of the page, cut to the width of its
        staff, and under it the bars the transcription has there, engraved
        by MuseScore on one line. Two lines that should be the same, one above
        the other, show a wrong note, a missing rest, a moved repeat or a
        skipped bar at a glance. Each pair is labelled with its bars, in
        orange where the page counts a different number. The bars of each
        system are laid out as :func:`check_score_bars_against_page` lays
        them, and given ``systems`` exactly as read. The reply is that
        check's, with the images. The transcription itself is not changed.
        Needs a MuseScore command line.
        """
        from ..score import proof
        from ..score.pages import lay_out_like_source

        def work() -> dict[str, Any]:
            page_file, score, result = _against_page(source, score_path, pages,
                                                     first_staff, systems, handwritten)
            target = (settings.resolve_allowed_path(output_dir, create_parent=True)
                      if output_dir else workspace.renders_dir / f"{score.stem}-proof")

            def lay_out(original: Path, staged: Path, bars: list[int]) -> object:
                return lay_out_like_source(original, staged, bars, renderer._export_sync)

            images = proof.proof_sheet(page_file, score, result["systems"], target,
                                       lay_out, renderer._export_sync)
            return {"source": str(page_file), "score_path": str(score),
                    "images": [str(image) for image in images], **result}

        return await keep_alive(ctx, asyncio.to_thread(work),
                                "MuseScore is engraving the bars of each system")

    @mcp.tool(title="Check that staves are one part in several transpositions",
              annotations=READ_ONLY)
    async def check_score_transpositions(source_path: str, staves: list[str]
                                         ) -> dict[str, Any]:
        """Compare staves that should hold the same part for different instruments.

        Each staff after the first is compared with the first: the same sounding
        notes, lengths and ties; every note spelled the way its own instrument
        writes it; the same dynamics, hairpins, fermatas, words and
        articulations. Rehearsal letters, voltas and repeats are the score's and
        are not compared.
        """
        source = _source(source_path)
        if len(staves) < 2:
            raise ValueError("name at least two staves")

        def check() -> dict[str, Any]:
            with ScoreFile.open(source) as sf:
                first = sf.staff(staves[0])
                out = []
                for other in staves[1:]:
                    info = sf.staff(other)
                    findings = file_tools.compare_transpositions(sf, first, info)
                    out.append({"compared": [first.name, info.name],
                                "same_part": not findings,
                                "differences": [f.as_dict() for f in findings]})
                return {"source_path": str(source), "comparisons": out}

        return await asyncio.to_thread(check)

    @mcp.tool(title="Find accidentals a part should print and does not",
              annotations=READ_ONLY)
    async def check_score_courtesy_accidentals(source_path: str,
                                               staves: list[str] | None = None
                                               ) -> dict[str, Any]:
        """Notes that undo the previous bar's accidental with no sign printed.

        By the rules the bar line cancels an accidental; an older engraver
        prints the cancelling sign anyway, and MuseScore does not. So each note
        listed either needs that courtesy sign, or - where the page shows none -
        is tied from the bar before. A transposed staff has places like this
        that its original did not, because a printed change to a flat or sharp
        can become a change back to a natural. Every staff is checked unless
        ``staves`` names some.
        """
        source = _source(source_path)

        def check() -> dict[str, Any]:
            with ScoreFile.open(source) as sf:
                chosen = [sf.staff(s) for s in staves] if staves else sf.staves()
                result = []
                for info in chosen:
                    found = file_tools.cancellations(sf, info)
                    result.append({"staff": info.staff, "name": info.name,
                                   "bars": [n.bar for n in found],
                                   "notes": [{"bar": n.bar,
                                              "written": n.written(info.chromatic)}
                                             for n in found]})
                return {"source_path": str(source), "staves": result}

        return await asyncio.to_thread(check)

    @mcp.tool(title="List the notes of a transcription likeliest to be misread",
              annotations=READ_ONLY)
    async def check_score_reading_risks(score_path: str, source: str | None = None,
                                        staves: list[str] | None = None,
                                        pages: list[int] | None = None,
                                        handwritten: bool = False,
                                        limit: int = 100,
                                        ctx: Context | None = None) -> dict[str, Any]:
        """The places in a finished transcription to read again on the page, likeliest first.

        Run it on a ``.mscz`` before handing it over. Each suspect gives its
        bar (counted from 1), beat (a fraction of a whole note from the
        bar's start), staff, voice, the note as written, its ``kind`` and
        ``why``, and ``basis``: ``page`` where the page was measured and
        disagrees, ``rule`` where the note only has the shape of a known
        mistake - a double bar the music runs through (a sharp right after a
        bar line, read as one), a sharp printed on a note that is already
        sharp, a note on ledger lines above the staff, a hollow head inside or
        above it, a change of metre or an unusual tuplet, a multi-bar rest,
        with ``handwritten`` a single bar of rest (a copyist's long rest is a
        number and a stroke, and an open 4 looks like an H) and a held note
        struck again after the bar line (a tie drawn short of it), and a score
        that does not end on a final bar line (the bar-line and rest kinds in
        a score of one staff only).
        ``kinds`` gives the order: how often each kind was a real error on
        transcriptions a musician corrected. Most suspects are right; the
        list is what to look at, not what to change.

        With ``source`` - the page the staff was read from - every staff of
        ``pages`` is read by the plugin's head reader (as candidates with
        ``handwritten``) and aligned with the notes, and a head one step from
        the file's note is a ``page_step`` suspect with what the page reads.
        The page's repeat signs are read too - a copyist's bar line whose ends
        bend away from the staff - placed at the file's bars and paired with
        its repeats: a sure sign the file lacks is a ``repeat_on_page``
        suspect, with where on the page the sign stands. The finder sees about
        half of a copyist's repeats, so look at the page as well.
        The page is read for one staff: name it in ``staves`` unless the
        score has one. ``handwritten`` also adds the signs a hand makes
        ambiguous. Every staff is checked unless ``staves`` names some.
        """
        from ..score import reading_risks

        score = _source(score_path)
        page_file = (settings.resolve_allowed_path(source, must_exist=True)
                     if source else None)

        def work() -> dict[str, Any]:
            with ScoreFile.open(score) as sf:
                chosen = [sf.staff(s) for s in staves] if staves else sf.staves()
                page: dict[int, list[dict[str, Any]]] | None = None
                repeats: dict[int, list[dict[str, Any]]] | None = None
                reading: dict[str, Any] | None = None
                if page_file is not None:
                    if len(chosen) != 1:
                        raise ValueError("a page is read against one staff: name it "
                                         "in staves")
                    reading, found, placed = _page_disagreements(
                        sf, chosen[0], page_file, pages, handwritten)
                    page = {chosen[0].staff: found}
                    repeats = {chosen[0].staff: placed}
                result = reading_risks.report(sf, chosen, handwritten=handwritten,
                                              page=page, repeats=repeats, limit=limit)
            return {"score_path": str(score),
                    **({"source": str(page_file), "page_reading": reading}
                       if page_file else {}),
                    "staves": [info.name for info in chosen], **result}

        return await keep_alive(ctx, asyncio.to_thread(work),
                                "Reading the page and checking the notes")

    def _page_disagreements(sf: ScoreFile, info: Any, page_file: Path,
                            pages: list[int] | None, handwritten: bool
                            ) -> tuple[dict[str, Any], list[dict[str, Any]],
                                       list[dict[str, Any]]]:
        """The page reader's heads aligned with one staff, and those on another step.

        Also the page's repeat signs placed at the staff's bars.
        """
        from .omr import omr_available

        ready, reason = omr_available()
        if not ready:
            raise ValueError(f"the page cannot be read here: {reason}")
        from ..omr.barlines import ACCEPT
        from ..omr.evaluate import (
            disagreements,
            evaluate,
            file_notes,
            read_page,
            repeat_places,
        )
        from ..omr.reader import PageReader
        from ..score.reading_risks import reader_clef

        clef = reader_clef(sf, info)
        if clef is None:
            raise ValueError(f"the page reader does not read {info.name}'s clef")
        truth, where = file_notes(sf, info)
        cache = settings.workspace_dir / "omr-cache"
        numbers = pages or list(range(
            1, PageReader(page_file, 1, cache_dir=cache).source.page_count() + 1))
        staves_read: list[list[str]] = []
        heads: list[list[dict[str, Any]]] = []
        places: list[tuple[int, int]] = []
        signs: dict[tuple[int, int], list[dict[str, Any]]] = {}
        lines: dict[tuple[int, int], list[float]] = {}
        open_ends: dict[tuple[int, int], bool] = {}
        for number in numbers:
            page_reader = PageReader(page_file, number, probe_dpi=300, read_dpi=600,
                                     cache_dir=cache)
            read = read_page(page_reader, number, clef=clef, handwritten=handwritten)
            staves_read += read.staves
            heads += read.heads
            for index in range(len(read.staves)):
                places.append((number, index))
                signs[(number, index)] = page_reader.repeat_signs(index)
                lines[(number, index)] = [
                    line["x"] for line in page_reader.bar_lines(index)
                    if line["grade"] >= ACCEPT and not line.get("opens")]
                open_ends[(number, index)] = bool(page_reader.last_bar_open(
                    index, lines=lines[(number, index)]))
        evaluation = evaluate(truth, staves_read)
        summary = {"clef": clef, "pages": numbers,
                   "notes_found": round(evaluation.recall, 3),
                   "staves_matched": evaluation.staves_matched,
                   "staves": evaluation.staves}
        placed = repeat_places(evaluation, where, heads, places, signs, lines, open_ends)
        return (summary, disagreements(evaluation, truth, where, staves_read, heads),
                placed)

    @mcp.tool(title="Print the courtesy accidentals a part is missing",
              annotations=WRITE_EXTERNAL)
    async def add_score_courtesy_accidentals(source_path: str,
                                             output_path: str | None = None,
                                             staves: list[str] | None = None,
                                   ctx: Context | None = None) -> dict[str, Any]:
        """Print the sign on every note ``check_score_courtesy_accidentals`` lists.

        The sign is written as placed by hand, in the score and in the part
        extracted from it, so MuseScore keeps it. Writes a new file unless
        ``output_path`` is the source.
        """
        source = _source(source_path)
        target = _target(source, output_path, "courtesy")
        return await keep_alive(ctx, asyncio.to_thread(
            _edit, source, target,
            lambda staged: file_tools.add_courtesy_accidentals(source, staged, staves)),
            "checking the edited score in MuseScore")

    @mcp.tool(title="Give every part the score's rehearsal letters",
              annotations=WRITE_EXTERNAL)
    async def add_score_rehearsal_marks_to_parts(source_path: str,
                                                 output_path: str | None = None,
                                   ctx: Context | None = None) -> dict[str, Any]:
        """Add to each extracted part the rehearsal letters it is missing.

        A part made before the letters existed - or before staves were added
        above it - never receives them, and a player reading it cannot find
        their place. The letters added are linked to the score's own, so a later
        change to a letter reaches every part.
        """
        source = _source(source_path)
        target = _target(source, output_path, "letters")
        return await keep_alive(ctx, asyncio.to_thread(
            _edit, source, target,
            lambda staged: file_tools.give_parts_rehearsal_marks(source, staged)),
            "checking the edited score in MuseScore")

    @mcp.tool(title="Rename a part", annotations=WRITE_EXTERNAL)
    async def rename_score_part(source_path: str, staff: str, name: str,
                                abbreviation: str | None = None,
                                output_path: str | None = None) -> dict[str, Any]:
        """Give a part of an existing ``.mscz`` a new name, as printed before its first
        system, and an abbreviation for the systems after.

        For a part named in another language than the score's, or by MuseScore's
        default ("Baritone Saxophone" where the band says "Sax baritono"). The
        instrument, its sound and its transposition do not change. ``staff`` is
        a staff number from 1 or the part's current name. The extracted part
        that holds this part alone takes the new name too, with the part name in
        its title frame. Writes a new file unless ``output_path`` is the source.
        """
        source = _source(source_path)
        target = _target(source, output_path, "renamed")
        try:
            return await asyncio.to_thread(
                _edit, source, target,
                lambda staged: file_tools.rename_part(source, staged, staff, name,
                                                      abbreviation))
        except ScoreFileError as error:
            raise MuseScoreExportError(str(error), details={"source_path": str(source)}) \
                from error

    @mcp.tool(title="Set the title, composer and other credits", annotations=WRITE_EXTERNAL)
    async def set_score_credits(source_path: str, title: str | None = None,
                                subtitle: str | None = None, composer: str | None = None,
                                lyricist: str | None = None, part_name: str | None = None,
                                arranger: str | None = None,
                                output_path: str | None = None) -> dict[str, Any]:
        """Write the texts at the top of an existing ``.mscz``'s first page.

        ``title``, ``subtitle``, ``composer`` and ``lyricist`` stand where MuseScore
        prints them; ``part_name`` at the top left, where a player's part names its
        instrument. A credit replaces the one the frame has, or is added; an empty
        string takes it away; one not given is left as it is. ``arranger`` is
        printed as a band's parts print it: on the right, under the composer and
        at its size, as "arr. M° Rossi" (the words are kept as given when they
        already begin with "arr."). The texts of every extracted part follow,
        linked to the score's, and the credits fill the score's properties (File
        > Project properties) too. The title frame is then fitted to its texts,
        so a text taken away leaves no gap. Writes a new file unless
        ``output_path`` is the source.
        """
        from ..score.credits import set_credits

        source = _source(source_path)
        target = _target(source, output_path, "credits")
        printed = {"title": title, "subtitle": subtitle, "composer": composer,
                   "lyricist": lyricist, "part_name": part_name}
        try:
            return await asyncio.to_thread(
                _edit, source, target,
                lambda staged: set_credits(source, staged, printed, arranger))
        except ScoreFileError as error:
            raise MuseScoreExportError(str(error), details={"source_path": str(source)}) \
                from error

    @mcp.tool(title="Set a score's fonts and bar numbers", annotations=WRITE_EXTERNAL)
    async def set_score_typography(source_path: str, text_font: str = "Edwin",
                                   music_font: str = "Leland",
                                   bar_numbers: str = "system", sizes: str = "musescore",
                                   instrument_names: str = "keep",
                                   overrides: dict[str, str] | None = None,
                                   output_path: str | None = None,
                                   ctx: Context | None = None) -> dict[str, Any]:
        """Print a score's texts in one text font, at MuseScore 4's sizes, and its bar
        numbers once per system.

        For a score whose titles, instrument names or bar numbers look wrong - a
        file from MuseScore 3 often comes out with them in the music font, at
        twelve points, on every staff - or to give several scores one look. The
        score's style sheet and every part's change; the music and the layout
        breaks do not. ``text_font`` is a text font (Edwin is MuseScore 4's; a
        music font such as Leland is refused), ``music_font`` the one that draws
        the notes (Leland, Bravura, Petaluma...). ``bar_numbers``: system,
        every-staff, none or keep. ``sizes``: musescore puts every text size and
        style back to those of a new MuseScore 4 score, keep leaves them.
        ``instrument_names``: none (a player's part, named only at the top left
        - see ``set_score_credits(part_name=...)``), first-system, every-system
        or keep. ``overrides`` sets any further style setting by its MuseScore name, as
        ``{"titleFontStyle": "1"}`` for a bold title. Needs a MuseScore command line.
        """
        from ..score.typography import set_typography

        source = _source(source_path)
        target = _target(source, output_path, "typography")
        return await keep_alive(ctx, asyncio.to_thread(
            _edit, source, target,
            lambda staged: set_typography(source, staged, text_font=text_font,
                                          music_font=music_font, bar_numbers=bar_numbers,
                                          sizes=sizes, overrides=overrides or {},
                                          convert=renderer._export_sync,
                                          instrument_names=instrument_names)),
            "MuseScore is giving the defaults")

    @mcp.tool(title="Remove a staff's key signature", annotations=WRITE_EXTERNAL)
    async def clear_score_key_signature(source_path: str, staff: str,
                                        output_path: str | None = None,
                                   ctx: Context | None = None) -> dict[str, Any]:
        """Take a staff's key signature away, in the score and its part.

        For an old part that writes every accidental out, whose transposed copy
        came back with a key signature. The flats and sharps the signature
        covered are printed and the naturals it needed go, in the part as well
        as the score; changes of accidental the removal leaves unsigned get a
        courtesy sign. Needs a MuseScore command line.
        """
        source = _source(source_path)
        target = _target(source, output_path, "no-key")

        def convert(staged: Path, laid_out: Path) -> None:
            renderer._export_sync(staged, laid_out)

        return await keep_alive(ctx, asyncio.to_thread(
            _edit, source, target,
            lambda staged: file_tools.clear_key_signature(source, staged, staff, convert)),
            "MuseScore is laying out the score")

    @mcp.tool(title="Add new instruments to an existing score",
              annotations=WRITE_EXTERNAL)
    async def add_score_parts_from_musicxml(source_path: str, musicxml_path: str,
                                            position: str = "first",
                                            output_path: str | None = None,
                                   ctx: Context | None = None) -> dict[str, Any]:
        """Put the parts of a MusicXML file into a score without rebuilding it.

        For a part transcribed on its own and wanted in a score a musician has
        already corrected and laid out. MuseScore converts the MusicXML; its
        staves are then put into the ``.mscz`` at ``position`` - ``first``,
        ``last``, ``before:NAME`` or ``after:NAME`` - and the rest of the score
        is left exactly as it was. The new staves must have as many bars as the
        score. The score keeps its own rehearsal letters, voltas, repeats and
        title - with ``first`` they move to the new top staff, tempo marks and
        rit./rall. lines with them; parts already extracted keep working (extract the new
        instruments' parts in MuseScore). The reply names each key change whose
        double bar line the style draws only where it opens a system: the new
        staves move the breaks, so write the double bar where the page prints
        one. Needs a MuseScore command line.
        """
        source = _source(source_path)
        incoming = settings.resolve_allowed_path(musicxml_path, must_exist=True)
        target = _target(source, output_path, "with-parts")

        def run(staged: Path):
            with tempfile.TemporaryDirectory() as scratch:
                converted = Path(scratch) / "new-parts.mscx"
                renderer._export_sync(incoming, converted)
                ready, renewed = in_current_format(source, Path(scratch),
                                                   renderer._export_sync)
                report = file_tools.add_parts(ready, converted, staged, position=position)
                if renewed:
                    report.notes.append(renewed)
                return report

        try:
            return await keep_alive(ctx, asyncio.to_thread(_edit, source, target, run),
                                    "MuseScore is converting the new parts")
        except ScoreFileError as error:
            raise MuseScoreExportError(str(error), details={"source_path": str(source)}) \
                from error

    @mcp.tool(title="Lay out a part's jumps: segno, Fine, To Coda, D.S. and Coda",
              annotations=WRITE_EXTERNAL)
    async def lay_out_score_jumps(source_path: str, segno_bar: int | None = None,
                                  fine_bar: int | None = None,
                                  to_coda_bar: int | None = None,
                                  jump_bar: int | None = None,
                                  jump_text: str | None = None,
                                  jump_to: str | None = None,
                                  play_until: str | None = None,
                                  coda_bar: int | None = None, staff: str = "1",
                                  output_path: str | None = None,
                                  ctx: Context | None = None) -> dict[str, Any]:
        """Write a score's jumps the way a player lays them out in a corrected part.

        The circled segno on the first note of ``segno_bar``; a boxed Fine on
        ``fine_bar``; To Coda in a rounded box over the last note of
        ``to_coda_bar``; and the jump itself - D.S. or D.C., al Coda or al
        Fine - as MuseScore's jump, so it plays as well as prints, standing to
        the right of ``jump_bar``'s double bar line in a 20-space frame that
        ends the system. A 10-space frame indents the next system, and the
        boxed Coda label on ``coda_bar`` stands in that indent. A courtesy key
        or time signature the next bar would draw before the words is kept but
        hidden. A jump from the last bar needs no frame: its words go under
        the final bar line. Bars are the real bars, a multi-bar rest counting
        as the bars it stands for, from 1; give only the signs the page has.
        The jump's words, target and end follow from the bars given and can
        be named. Every sign goes into the extracted parts too, linked to the
        score's. With a MuseScore command line the score and each part are
        laid out, and where the jump's frame went onto a line of its own the
        system is broken a few bars earlier. Writes a new file unless
        ``output_path`` is the source.
        """
        source = _source(source_path)
        target = _target(source, output_path, "jumps")
        plan = jumps.JumpPlan(segno=segno_bar, fine=fine_bar, to_coda=to_coda_bar,
                              jump=jump_bar, jump_text=jump_text, jump_to=jump_to,
                              play_until=play_until, coda=coda_bar, staff=staff)
        plan.resolved()       # a mistaken plan is refused before MuseScore is started
        try:
            renderer.find_executable()
            convert: jumps.Converter | None = renderer._export_sync
        except MuseScoreExecutableNotFound:
            convert = None
        return await keep_alive(ctx, asyncio.to_thread(
            _edit, source, target,
            lambda staged: jumps.lay_out_jumps(source, staged, plan, convert)),
            "MuseScore is laying out the score and its parts")

    @mcp.tool(title="Change how a drum kit writes its sounds", annotations=WRITE_EXTERNAL)
    async def set_score_drum_kit(source_path: str, staff: str,
                                 sounds: list[dict[str, Any]] | None = None,
                                 swaps: list[dict[str, Any]] | None = None,
                                 output_path: str | None = None) -> dict[str, Any]:
        """Change where a drum staff writes its sounds, their heads, or which sound
        a stroke is, in an existing ``.mscz``.

        A drum part's positions and noteheads belong to the kit, not to the
        notes: a bass drum a copyist writes under the staff, where MuseScore's
        kit puts it in the first space, is one setting. Each of ``sounds`` is
        ``{"sound": "Bass Drum" or 36, "line": 9, "head": "cross", "stem":
        "down", "name": ...}`` with only what changes; ``line`` counts steps
        down from the top line (0), so the bottom line is 8 and the space under
        the staff 9. A sound the kit lacks is added from its pitch number, a
        line and a name. A head is written on the notes of that sound too, and
        a stem on the chords of that sound alone. Each of ``swaps`` is
        ``{"from": "Snare", "to": "Snare Rim", "first_bar": 35, "last_bar":
        null}`` and writes the strokes of one sound as another over those bars,
        with the new sound's head - for a word such as *cerchio* that changes
        the sound and not the place. The score's kit and the extracted part's
        change alike. Writes a new file unless ``output_path`` is the source.
        """
        source = _source(source_path)
        target = _target(source, output_path, "drums")
        try:
            changes = [drumkit.KitSound(sound=str(item["sound"]), line=item.get("line"),
                                        head=item.get("head"), stem=item.get("stem"),
                                        name=item.get("name"))
                       for item in sounds or []]
            moves = [drumkit.SoundSwap(from_sound=str(item["from"]), to_sound=str(item["to"]),
                                       first_bar=int(item.get("first_bar") or 1),
                                       last_bar=item.get("last_bar"))
                     for item in swaps or []]
        except KeyError as error:
            raise ValueError(f"a sound needs 'sound', a swap 'from' and 'to': {error}") \
                from error
        try:
            return await asyncio.to_thread(
                _edit, source, target,
                lambda staged: drumkit.set_drum_kit(source, staged, staff, changes, moves))
        except ScoreFileError as error:
            raise MuseScoreExportError(str(error), details={"source_path": str(source)}) \
                from error

    @mcp.tool(title="Lay a score out page for page like its source",
              annotations=WRITE_EXTERNAL)
    async def lay_out_score_like_source(source_path: str, bars_per_page: list[int],
                                        output_path: str | None = None,
                                        ctx: Context | None = None) -> dict[str, Any]:
        """Give each page of the score the bars of one page of the source it was read from.

        For proof-reading a transcription beside its source: the bar being
        checked is on the same page in both, one system to a page as a
        handwritten full score has it. ``bars_per_page`` counts the bars on
        each page of the source, in order - ``[3, 4, 4, 5]`` for a first page
        of three bars and so on. A page break goes after the last bar of each
        page, on the score's first staff; line and page breaks already there
        are taken out, section breaks stay. With a MuseScore command line the
        score is laid out and measured: where a page's bars ran onto a second
        system they are narrowed, and once a page is at its narrowest the staff
        space of the whole score is made smaller, a step at a time, until every
        page holds one system. Only the score is changed; the extracted parts
        keep their own layout. Bars are the real bars, from 1, a multi-bar rest
        counting as the bars it stands for and a bar left out of the count
        counted; bars after the last page given are laid out by MuseScore, so a
        score whose last pages are still to come keeps its open end. Writes a
        new file unless ``output_path`` is the source.
        """
        source = _source(source_path)
        target = _target(source, output_path, "pages")
        try:
            renderer.find_executable()
            convert: pages.Converter | None = renderer._export_sync
        except MuseScoreExecutableNotFound:
            convert = None
        try:
            return await keep_alive(ctx, asyncio.to_thread(
                _edit, source, target,
                lambda staged: pages.lay_out_like_source(source, staged,
                                                         list(bars_per_page), convert)),
                "MuseScore is laying out the score page by page")
        except ScoreFileError as error:
            raise MuseScoreExportError(str(error), details={"source_path": str(source)}) \
                from error
