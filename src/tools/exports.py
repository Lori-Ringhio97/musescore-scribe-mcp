"""Tools for producing the files people actually use: the score, and the parts."""

from __future__ import annotations

import asyncio
import os
import tempfile
from collections.abc import Callable
from fractions import Fraction
from pathlib import Path
from typing import Any, Literal, TypeVar, cast

from mcp.server.mcpserver import Context

from ..config import Settings
from ..errors import MuseScoreExportError
from ..score import file_tools
from ..score.divide import Desk, DivideError, Player, Side, divide_desk
from ..score.doubling import Doubling, DoublingError, Source, add_doubling_file
from ..score.exports import extract_parts, is_audio, select
from ..score.formats import output_format_for_path
from ..score.musicxml import write_musicxml
from ..score.renderer import MuseScoreRenderer
from ..score.workspace import ScoreWorkspace
from .common import READ_ONLY, WRITE_EXTERNAL, keep_alive, report

#: A bitrate outside this range is a typo, not a request.
MIN_BITRATE = 32
MAX_BITRATE = 320


#: How far a practice track may be slowed down or sped up.
MIN_TEMPO_FACTOR, MAX_TEMPO_FACTOR = 0.25, 2.0

#: ``export_score``'s format when none is named.
DEFAULT_FORMAT = "pdf"

Written = TypeVar("Written")


def export_format(target: Path, requested: str) -> str:
    """The format MuseScore will write ``target`` in: its extension's.

    MuseScore's command line picks the format from the output file's
    extension, so the extension is the truth and the checks have to follow it.
    A format other than the default that disagrees with the extension is a
    mistake and is refused; ``mid`` and ``midi`` are one format.
    """
    suffix = target.suffix.lower().lstrip(".")
    if requested == DEFAULT_FORMAT or {requested, suffix} <= {"mid", "midi"}:
        return output_format_for_path(target)
    return output_format_for_path(target, requested)


def separate_output(source: Path, target: Path) -> None:
    """Refuse to write a new score over the one it is made from."""
    if target.resolve() == source.resolve():
        raise ValueError(
            f"output_path is the source score {source}: this tool writes a new "
            "file and leaves the source as it is. Name another output_path, or "
            "leave it out for one in the workspace.")


def _write_beside(target: Path, write: Callable[[Path], Written]) -> Written:
    target.parent.mkdir(parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(prefix=f".{target.stem}.", suffix=target.suffix,
                                    dir=target.parent)
    os.close(handle)
    staging = Path(name)
    try:
        result = write(staging)
        os.replace(staging, target)
        return result
    finally:
        staging.unlink(missing_ok=True)


async def write_beside(target: Path, write: Callable[[Path], Written]) -> Written:
    """Have ``write`` fill a temporary file beside ``target``, then move it there.

    The move replaces ``target`` in one step, so a write that fails part-way
    leaves the file that was there before rather than half a score.
    """
    return await asyncio.to_thread(_write_beside, target, write)


def setup_export_tools(
    mcp: Any,
    workspace: ScoreWorkspace,
    renderer: MuseScoreRenderer,
    settings: Settings,
) -> None:
    def _source(source_path: str | None, document_id: str | None) -> tuple[Path, str]:
        """The file to export from, and a stem to name outputs after.

        A path is used as it stands - a ``.mscz`` keeps its style sheet and its
        page layout, which a round trip through MusicXML would lose. Without
        one, the canonical document is written out and that is exported.
        """
        if source_path:
            resolved = settings.resolve_allowed_path(source_path, must_exist=True)
            if not resolved.is_file():
                raise MuseScoreExportError(
                    "The source path is not a file.",
                    details={"source_path": str(resolved)},
                )
            return resolved, resolved.stem
        score = workspace.load(document_id)
        written = workspace.generated_dir / f"{score.document_id}.musicxml"
        write_musicxml(score, written)
        return written, score.document_id

    def _checked_tempo(factor: float, export_format: str) -> float:
        if factor == 1:
            return factor
        if not (is_audio(export_format) or export_format in ("mid", "midi")):
            raise ValueError("tempo_factor changes playback, so it applies to audio and "
                             "MIDI exports only")
        if not MIN_TEMPO_FACTOR <= factor <= MAX_TEMPO_FACTOR:
            raise ValueError(f"tempo_factor must be between {MIN_TEMPO_FACTOR} and "
                             f"{MAX_TEMPO_FACTOR}")
        return factor

    async def _at_tempo(source: Path, factor: float, scratch: Path) -> Path:
        """``source``, or a copy of it playing ``factor`` times as fast."""
        if factor == 1:
            return source
        score = source
        if source.suffix.lower() != ".mscz":
            score = scratch / "converted.mscz"
            await asyncio.to_thread(renderer._export_sync, source, score)
        practice = scratch / source.with_suffix(".mscz").name
        await asyncio.to_thread(file_tools.scale_tempo, score, practice, factor)
        return practice

    def _checked_bitrate(bitrate: int | None, export_format: str) -> int | None:
        if bitrate is None:
            return None
        if not is_audio(export_format):
            raise ValueError(f"bitrate applies to audio formats, not {export_format}")
        if not MIN_BITRATE <= bitrate <= MAX_BITRATE:
            raise ValueError(
                f"bitrate must be between {MIN_BITRATE} and {MAX_BITRATE} kbps")
        return bitrate

    @mcp.tool(title="Export a score to PDF, audio, or another format",
              annotations=WRITE_EXTERNAL)
    async def export_score(
        source_path: str | None = None,
        document_id: str | None = None,
        output_path: str | None = None,
        format: str = "pdf",
        bitrate: int | None = None,
        tempo_factor: float = 1.0,
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        """Export a whole score - the conductor's score, not a part.

        ``source_path`` exports a MuseScore or MusicXML file as it stands, which
        is what preserves a ``.mscz``'s style sheet and page layout; without one
        the canonical document is exported instead. The format is the
        extension of ``output_path`` when it has one, otherwise ``format``: ``pdf``,
        ``png``, ``svg``, ``musicxml``, ``mxl``, ``midi``, ``mscz``, and the
        audio formats ``mp3``, ``wav``, ``ogg``, ``flac``. ``bitrate`` is in
        kbps and applies to audio only.

        Image formats produce one file per page and every file is reported.
        ``tempo_factor`` plays an audio or MIDI export slower or faster -
        ``0.75`` for a practice track at three quarters of the speed - with
        every tempo change kept in proportion; the score itself is not changed.
        """
        source, stem = _source(source_path, document_id)
        normalized = (format or DEFAULT_FORMAT).lower().lstrip(".")
        if output_path:
            target = settings.resolve_allowed_path(output_path, create_parent=True)
            if not target.suffix:
                target = target.with_suffix(f".{normalized}")
        else:
            target = workspace.renders_dir / f"{stem}.{normalized}"
        normalized = export_format(target, normalized)
        factor = _checked_tempo(tempo_factor, normalized)
        with tempfile.TemporaryDirectory() as scratch:
            played = await _at_tempo(source, factor, Path(scratch))
            result = await keep_alive(ctx, renderer.export(
                played, target, bitrate=_checked_bitrate(bitrate, normalized)),
                f"MuseScore is writing the {normalized}")
        return {"source_path": str(source), "format": normalized,
                **({"tempo_factor": factor} if factor != 1 else {}), **result}

    @mcp.tool(title="Export one file per instrument", annotations=WRITE_EXTERNAL)
    async def export_score_parts(
        source_path: str | None = None,
        document_id: str | None = None,
        output_dir: str | None = None,
        format: str = "pdf",
        parts: list[str] | None = None,
        bitrate: int | None = None,
        tempo_factor: float = 1.0,
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        """Export the part each player reads from, one file per instrument.

        MuseScore builds the parts itself from the score's instruments, so each
        one carries the score's style sheet, its multi-bar rests and its own
        page turns - a part, not a one-staff score. The same call produces the
        practice track: ``format="mp3"`` gives one audio file per instrument,
        that player's line alone.

        ``parts`` narrows the export, by name or by position in the score:
        ``["Violino 1", "clarinetto 1"]`` or ``["19"]``. Matching ignores case
        and punctuation, so ``clarinetto 1`` finds ``Clarinetto 1 (B♭)``.
        Omit it for every instrument. Files are named ``NN-Instrument.ext``
        so they sort in score order. ``tempo_factor`` makes the practice tracks
        slower or faster, as for ``export_score``.
        """
        source, stem = _source(source_path, document_id)
        normalized = (format or "pdf").lower().lstrip(".")
        checked = _checked_bitrate(bitrate, normalized)
        if output_dir:
            folder = settings.resolve_allowed_path(output_dir, create_parent=True)
        else:
            folder = workspace.renders_dir / f"{stem}-parts"
        factor = _checked_tempo(tempo_factor, normalized)
        with tempfile.TemporaryDirectory() as scratch:
            played = await _at_tempo(source, factor, Path(scratch))
            every = await keep_alive(ctx, extract_parts(renderer, played, folder),
                                     "MuseScore is building the parts")
        wanted = select(every, parts)
        exported: list[dict[str, Any]] = []
        for index, part in enumerate(wanted):
            await report(ctx, index, len(wanted), f"exporting {part.name}")
            target = part.path.with_suffix(f".{normalized}")
            result = await keep_alive(ctx, renderer.export(part.path, target, bitrate=checked),
                                      f"exporting {part.name}")
            exported.append({**part.as_dict(), "output": result})
        await report(ctx, len(wanted), len(wanted), "all parts exported")
        return {
            "source_path": str(source),
            "output_dir": str(folder),
            "format": normalized,
            "instruments": [part.name for part in every],
            "exported": len(exported),
            **({"tempo_factor": factor} if factor != 1 else {}),
            "parts": exported,
        }

    @mcp.tool(title="Which MuseScore the plugin uses", annotations=READ_ONLY)
    async def get_musescore_installation() -> dict[str, Any]:
        """Report the MuseScore command line the exports run, and what is known of it.

        The plugin does not use one fixed name: it lists every MuseScore 4 on
        this machine, asks each its version, and uses the newest one the bridge
        supports - so installing an update is enough for the exports to follow
        it. ``MUSESCORE_EXECUTABLE`` overrides the choice.

        ``status`` says whether that version has passed the plugin's test suite:
        ``verified`` by the project, ``verified_here`` on this machine,
        ``untested`` (the message names the command that tests it), or
        ``too_old``. Versions are read once and cached until the program file
        changes.
        """
        versions = renderer.versions()
        explicit = settings.musescore_executable
        report = await asyncio.to_thread(versions.report, explicit)
        report["discovery_enabled"] = settings.discover_musescore
        return report

    @mcp.tool(title="List the instrument parts of a score", annotations=READ_ONLY)
    async def list_score_parts(
        source_path: str | None = None,
        document_id: str | None = None,
    ) -> dict[str, Any]:
        """Name the parts a score would be split into, without exporting them.

        Useful before ``export_score_parts``: it gives the names and positions
        that the ``parts`` argument matches against.
        """
        source, _ = _source(source_path, document_id)
        data = await renderer.score_parts(source)
        names = data.get("parts") or []
        return {
            "source_path": str(source),
            "count": len(names),
            "parts": [{"index": index, "name": name}
                      for index, name in enumerate(names, start=1)],
        }

    @mcp.tool(title="Give each player of a shared desk their own staff",
              annotations=WRITE_EXTERNAL)
    async def divide_score_desk(
        source_path: str,
        staff: int,
        upper_name: str,
        upper_abbreviation: str,
        lower_name: str,
        lower_abbreviation: str,
        output_path: str | None = None,
        upper_words: list[str] | None = None,
        lower_words: list[str] | None = None,
        upper_instrument: str | None = None,
        lower_instrument: str | None = None,
        together_words: list[str] | None = None,
        alone: list[str] | None = None,
        middle_notes: Literal["upper", "lower"] = "upper",
    ) -> dict[str, Any]:
        """Split a staff that carries two players into one staff each.

        A full score writes two players on one staff - ``Corno 1.2``,
        ``Trombone 3 / Tuba`` - and says which of them plays with a chord of
        two notes, a second voice, a single note meaning both, or a word. This
        reads those conventions off the MuseScore file and writes a new one
        with two staves, keeping the style sheet, the page breaks, the slurs,
        the ties and the beams. Working on the ``.mscz`` is the point: a round
        trip through MusicXML would re-engrave the whole score.

        ``staff`` counts from 1 in score order. ``upper_words`` and
        ``lower_words`` are the printed words that hand the line to one player
        alone - ``["1."]`` for a first horn, ``["Tuba"]`` for the tuba of a
        trombone-and-tuba desk - and ``together_words`` puts both back
        (``a2`` by default). Name ``lower_instrument`` with a catalog id where
        the two players are different instruments, so the new part gets its own
        sound, clef and range.

        ``alone`` supplies a word the page prints and the file never recorded,
        as ``"BAR:POSITION:SIDE"``, for example ``"71:3/8:upper"``.

        Inside a two-voice bar, a stretch where the second voice has nothing
        written, not even a rest, is one line and is played by both; a rest
        written there keeps that player silent. A chord of three notes keeps
        all three: ``middle_notes`` says which new staff takes the ones between
        the top and the bottom, and ``bars_with_three_notes`` lists the bars.
        For a desk of three, divide once and then divide that staff again.

        A part already made from the
        divided staff is left out of the result, and every other part is kept.

        The bracket that spanned the desk is widened, the barline joins the new
        pair, the mixer keeps every instrument's sound, and the words
        themselves are dropped - ``1.`` above a staff of its own is wrong.
        """
        source = settings.resolve_allowed_path(source_path, must_exist=True)
        if output_path:
            target = settings.resolve_allowed_path(output_path, create_parent=True)
            if not target.suffix:
                target = target.with_suffix(".mscz")
        else:
            target = workspace.renders_dir / f"{source.stem}-divided.mscz"
        separate_output(source, target)
        unwritten: dict[int, tuple[Fraction, Side]] = {}
        for entry in alone or []:
            pieces = entry.split(":")
            if len(pieces) != 3 or pieces[2] not in ("upper", "lower", "both"):
                raise ValueError(
                    f"alone entries read BAR:POSITION:SIDE, with side upper, "
                    f"lower or both; got {entry!r}")
            unwritten[int(pieces[0])] = (Fraction(pieces[1]), cast(Side, pieces[2]))
        desk = Desk(
            upper=Player(upper_name, upper_abbreviation,
                         instrument=upper_instrument, words=tuple(upper_words or ())),
            lower=Player(lower_name, lower_abbreviation,
                         instrument=lower_instrument, words=tuple(lower_words or ())),
            **({"together": tuple(together_words)} if together_words else {}),
            unwritten=unwritten,
            middle=middle_notes,
        )
        try:
            report = await write_beside(target, lambda staging: divide_desk(
                source, staging, staff_id=str(staff), desk=desk))
        except DivideError as error:
            raise MuseScoreExportError(
                str(error), details={"source_path": str(source), "staff": staff}
            ) from error
        return {
            "source_path": str(source),
            "output_path": str(target),
            "staff": staff,
            "summary": report.summary(),
            "upper": {"name": upper_name, "alone_in_bars": report.upper_alone},
            "lower": {"name": lower_name, "alone_in_bars": report.lower_alone},
            "divided_bars": report.together,
            "silent_bars": report.silent,
            "bars_with_three_notes": report.thick,
            "notes": report.notes,
        }

    @mcp.tool(title="Give an existing line to another instrument",
              annotations=WRITE_EXTERNAL)
    async def add_score_doubling(
        source_path: str,
        name: str,
        abbreviation: str,
        instrument: str,
        sources: list[str],
        after: str,
        output_path: str | None = None,
    ) -> dict[str, Any]:
        """Add a staff that plays an existing line, written for a new instrument.

        This is how a saxophone section is added to a score that has none, or a
        cue staff, or a band's doubling of a string part. The music is copied
        from the staves named in ``sources``; the sounding pitch is kept, the
        written spelling and the key signature move by the new instrument's
        transposition, the clef becomes the one it reads, and the explicit
        accidentals are dropped so MuseScore prints what the new key requires.

        ``instrument`` is a catalog id (``alto-saxophone``, ``tuba``). ``after``
        says where the staff goes, as a staff number or a part name; the
        bracket that spanned that point is widened to include it.

        ``sources`` are staff numbers or part names, each optionally followed by
        ``:OCTAVES`` to move the line where the new instrument can reach it:
        ``["Fagotto 1:+1"]``. Name more than one and they are tried in order,
        the first that actually plays in a bar providing it - which is how a
        line written across a shared desk, trombone here and tuba where the
        trombone rests, comes back together on one staff:
        ``["Trombone 3", "Tuba:+1"]``.

        The report counts how many notes fall outside the new instrument's
        range, so the octave is chosen on a count rather than on a guess.
        """
        resolved = settings.resolve_allowed_path(source_path, must_exist=True)
        if output_path:
            target = settings.resolve_allowed_path(output_path, create_parent=True)
            if not target.suffix:
                target = target.with_suffix(".mscz")
        else:
            target = workspace.renders_dir / f"{resolved.stem}-doubled.mscz"
        separate_output(resolved, target)
        wanted: list[Source] = []
        for entry in sources:
            staff, _, octaves = entry.rpartition(":")
            if staff and octaves.lstrip("+-").isdigit():
                wanted.append(Source(staff.strip(), int(octaves)))
            else:
                wanted.append(Source(entry.strip()))
        if not wanted:
            raise ValueError("name at least one source staff")
        doubling = Doubling(name, abbreviation, instrument, tuple(wanted))
        try:
            reports = await write_beside(target, lambda staging: add_doubling_file(
                resolved, staging, doublings=[doubling], after=after))
        except DoublingError as error:
            raise MuseScoreExportError(
                str(error), details={"source_path": str(resolved), "after": after}
            ) from error
        report = reports[0]
        return {
            "source_path": str(resolved),
            "output_path": str(target),
            "name": report.name,
            "instrument": report.instrument,
            "staff": report.staff,
            "notes_written": report.notes_written,
            "sounds_from": report.lowest,
            "sounds_to": report.highest,
            "within_range": report.fits(),
            "below_range": report.below_range,
            "above_range": report.above_range,
            "outside_comfortable_range": report.outside_comfort,
            "bars_from": {staff: len(bars) for staff, bars in report.bars_from.items()},
            "notes": report.notes,
        }
