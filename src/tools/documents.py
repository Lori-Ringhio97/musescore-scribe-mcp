"""Canonical score, live-sync, export, and instrument-replacement tools."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any, Literal

from ..client import MuseScoreClient
from ..config import Settings
from ..errors import (
    MuseScoreBridgeError,
    MuseScoreExecutableNotFound,
    MuseScoreExportError,
    MuseScoreMCPError,
    PostconditionError,
    RevisionConflictError,
)
from ..instruments import PartTemplate, get_instrument_profile
from ..models import (
    PartGroupSpec,
    ScorePatch,
    ScoreSpec,
)
from ..models.patch import STRUCTURAL_OPERATIONS
from ..score.desks import report as desk_report
from ..score.entry import EntryError, notation_patch
from ..score.figures import report as figure_report
from ..score.formats import output_format_for_path
from ..score.harmony import report as harmony_report
from ..score.initializer import build_initialized_score
from ..score.live import (
    capability_report,
    iter_live_chunks,
    live_scaffold,
    score_structure_payload,
)
from ..score.musicxml import score_to_musicxml, subset_score, write_musicxml
from ..score.musicxml_import import (
    fingerprint_differences,
    load_musicxml,
    score_from_musicxml,
    structural_fingerprint,
    write_mxl,
)
from ..score.notation import score_notation
from ..score.renderer import MuseScoreRenderer
from ..score.reprises import report as reprise_report
from ..score.transposition import (
    evaluate_part_ranges,
    replace_part_instrument,
    suggest_octave_passages,
)
from ..score.validator import validate_score
from ..score.workspace import ScoreWorkspace
from .common import DESTRUCTIVE, READ_ONLY, WRITE, WRITE_EXTERNAL, WRITE_IDEMPOTENT
from .lifecycle import await_opened_score, close_current_and_wait

_output_format = output_format_for_path

#: Said when MuseScore keeps a score open that the bridge asked it to close.
_STILL_OPEN = (
    "MuseScore kept the score that is open, so another one cannot be opened: "
    "MuseScore does not let its plugin close every score. Close it in MuseScore "
    "(File > Close), or restart MuseScore and run the plugin again, then retry."
)


async def _close_for_replacement(client: MuseScoreClient) -> None:
    """Close the open score for a caller who set ``replace_current``, and wait.

    The caller has allowed its unsaved changes to be lost, so the bridge is told
    so: without it, a MuseScore that cannot report the modified flag refuses
    every close. MuseScore closes on its own event loop, so the close is
    confirmed by polling, and a score that stays open is refused with
    ``SCORE_ALREADY_OPEN`` rather than opened over.
    """
    try:
        closed, result, status = await close_current_and_wait(
            client, discard_unsaved_changes=True
        )
    except MuseScoreBridgeError as error:
        raise MuseScoreBridgeError(
            _STILL_OPEN, bridge_code="SCORE_ALREADY_OPEN",
            details={"close_refused": error.as_dict()},
        ) from error
    if not closed:
        raise MuseScoreBridgeError(
            _STILL_OPEN, bridge_code="SCORE_ALREADY_OPEN",
            details={"bridge": result, "status": status},
        )


async def _close_bridge_file(client: MuseScoreClient) -> dict[str, Any]:
    """Close a file the bridge opened for itself, and say whether it went.

    Never raises: it runs after the work it cleans up after, and a close that
    fails must not turn that work's result into an error.
    """
    try:
        closed, _result, _status = await close_current_and_wait(
            client, discard_unsaved_changes=True
        )
    except MuseScoreMCPError as error:
        return {"closed": False, "close_error": error.as_dict(),
                "note": "The rendered file is still open in MuseScore: close it there "
                        "(File > Close)."}
    if not closed:
        return {"closed": False,
                "note": "The rendered file is still open in MuseScore: close it there "
                        "(File > Close)."}
    return {"closed": True}


def _measure_bounds(score: ScoreSpec) -> tuple[int, int]:
    if not score.parts or not score.parts[0].measures:
        raise ValueError("The score contains no measures")
    measures = score.parts[0].measures
    return measures[0].number, measures[-1].number


def _atomic_text_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        temporary.write_text(content, encoding="utf-8")
        temporary.replace(path)
    finally:
        if temporary.exists():
            temporary.unlink()



def _prune_bridge_temp_files(workspace: ScoreWorkspace, *, keep: Path | None = None) -> list[str]:
    """Remove bridge-owned intermediate files, keeping the one in use.

    Only files matching the bridge's own naming patterns are considered, so a
    user's own MusicXML in the generated directory is never touched.
    """
    removed: list[str] = []
    patterns = ("*.live-scaffold.musicxml", "*.fidelity.musicxml", "*.tmp")
    for pattern in patterns:
        for path in workspace.generated_dir.glob(pattern):
            if keep is not None and path == keep:
                continue
            try:
                path.unlink()
                removed.append(str(path))
            except OSError:
                continue
    return removed


def _patch_measure_range(patch: ScorePatch, score: ScoreSpec) -> tuple[int, int] | None:
    """Bounding measure-number range a patch touches, or None if unbounded.

    A structural operation changes the measure grid itself, so no bounded live
    refresh is valid and the caller is told a full resync is required.
    """
    numbers: list[int] = []
    grid = score.measure_grid()
    for operation in patch.operations:
        if operation.op in STRUCTURAL_OPERATIONS:
            return None
        resolver = getattr(operation, "resolve_index", None)
        if callable(resolver):
            try:
                index = resolver(score)
            except (KeyError, ValueError):
                return None
            if 1 <= index <= len(grid):
                numbers.append(grid[index - 1].number)
        measures_by_part = getattr(operation, "measures_by_part", None)
        if measures_by_part:
            numbers.extend(
                measure.number
                for part_measures in measures_by_part.values()
                for measure in part_measures
            )
    if not numbers:
        return None
    return min(numbers), max(numbers)


async def _get_live_session(client: MuseScoreClient) -> dict[str, Any] | None:
    try:
        result = await client.send_command("getLiveSession", read_only=True)
    except MuseScoreMCPError:
        return None
    return result if isinstance(result, dict) else None


async def _refresh_live_range(
    client: MuseScoreClient,
    settings: Settings,
    score: ScoreSpec,
    *,
    start_measure: int,
    end_measure: int,
    part_ids: list[str] | None = None,
    ownership: Literal["managed", "range"] = "managed",
    replace_range: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    session = await _get_live_session(client)
    if not session or session.get("documentId") != score.document_id:
        return {
            "updated": False,
            "reason": "No live MuseScore session is bound to this canonical document.",
        }

    await client.send_command(
        "beginLiveSession",
        {**score_structure_payload(score), "allowRevisionUpdate": True},
        read_only=False,
    )
    responses: list[dict[str, Any]] = []
    unsupported: list[dict[str, Any]] = []
    preserved: list[dict[str, Any]] = []
    event_count = 0
    for chunk in iter_live_chunks(
        score,
        start_measure=start_measure,
        end_measure=end_measure,
        chunk_measures=settings.live_chunk_measures,
        part_ids=part_ids,
        ownership=ownership,
        replace_range=replace_range,
        dry_run=dry_run,
    ):
        event_count += len(chunk["events"])
        if len(chunk["events"]) > settings.live_max_events_per_chunk:
            raise ValueError(
                "A live-sync chunk exceeds MUSESCORE_MCP_LIVE_MAX_EVENTS; reduce "
                "MUSESCORE_MCP_LIVE_CHUNK_MEASURES."
            )
        unsupported.extend(chunk.pop("unsupported"))
        result = await client.send_command("applyLiveChunk", chunk, read_only=False)
        payload = result if isinstance(result, dict) else {"result": result}
        responses.append(payload)
        cleared = payload.get("cleared") if isinstance(payload, dict) else None
        if isinstance(cleared, dict):
            foreign = cleared.get("preservedForeignElements")
            if isinstance(foreign, dict) and (foreign.get("chords") or foreign.get("annotations")):
                preserved.append({"chunk": payload.get("chunkId"), **foreign})
    return {
        "updated": not dry_run,
        "dry_run": dry_run,
        "ownership": ownership,
        "replace_range": replace_range,
        "document_id": score.document_id,
        "revision": score.revision,
        "range": {"start_measure": start_measure, "end_measure": end_measure},
        "chunks": len(responses),
        "events": event_count,
        "unsupported": unsupported,
        "preserved_foreign_elements": preserved,
        "bridge_results": responses,
    }


async def _start_live_session(
    client: MuseScoreClient,
    workspace: ScoreWorkspace,
    settings: Settings,
    score: ScoreSpec,
    *,
    replace_current: bool,
    start_measure: int | None,
    end_measure: int | None,
    part_ids: list[str] | None,
    ownership: Literal["managed", "range"] = "managed",
    replace_range: bool = False,
) -> dict[str, Any]:
    minimum, maximum = _measure_bounds(score)
    start = start_measure if start_measure is not None else minimum
    end = end_measure if end_measure is not None else maximum

    session = await _get_live_session(client)
    if session and session.get("documentId") == score.document_id:
        return await _refresh_live_range(
            client,
            settings,
            score,
            start_measure=start,
            end_measure=end,
            part_ids=part_ids,
            ownership=ownership,
            replace_range=replace_range,
        )

    status = await client.send_command("getStatus", read_only=True)
    if isinstance(status, dict) and status.get("hasCurrentScore"):
        if not replace_current:
            raise MuseScoreBridgeError(
                "MuseScore already has a score open. Set replace_current=true only after saving it.",
                bridge_code="SCORE_ALREADY_OPEN",
            )
        await _close_for_replacement(client)

    # The scaffold is a bridge-owned intermediate file with a deterministic
    # name. MuseScore keeps it open, so it is not deleted here; stale scaffolds
    # from earlier runs are removed instead, which keeps ownership unambiguous
    # and leaves nothing behind after a restart.
    scaffold_path = workspace.generated_dir / f"{score.document_id}.live-scaffold.musicxml"
    _prune_bridge_temp_files(workspace, keep=scaffold_path)
    write_musicxml(live_scaffold(score), scaffold_path)
    opened = await client.send_command(
        "openScore",
        {"path": str(scaffold_path)},
        read_only=False,
    )
    await await_opened_score(client, scaffold_path, opened)
    bound = await client.send_command(
        "beginLiveSession",
        score_structure_payload(score),
        read_only=False,
    )
    if isinstance(bound, dict) and not bound.get("bound"):
        raise PostconditionError(
            "MuseScore opened the scaffold but the live session could not be bound.",
            details={"bridge": bound},
        )
    refreshed = await _refresh_live_range(
        client,
        settings,
        score,
        start_measure=start,
        end_measure=end,
        part_ids=part_ids,
        ownership=ownership,
        replace_range=replace_range,
    )
    return {
        "mode": "direct",
        "scaffold_path": str(scaffold_path),
        "opened": opened,
        "session": bound,
        "sync": refreshed,
    }


def _live_support_report(
    score: ScoreSpec,
    settings: Settings,
    *,
    start_measure: int | None = None,
    end_measure: int | None = None,
    part_ids: list[str] | None = None,
) -> dict[str, Any]:
    minimum, maximum = _measure_bounds(score)
    start = start_measure if start_measure is not None else minimum
    end = end_measure if end_measure is not None else maximum
    unsupported: list[dict[str, Any]] = []
    events = 0
    chunks = 0
    for chunk in iter_live_chunks(
        score,
        start_measure=start,
        end_measure=end,
        chunk_measures=settings.live_chunk_measures,
        part_ids=part_ids,
    ):
        chunks += 1
        events += len(chunk.get("events", []))
        unsupported.extend(chunk.get("unsupported", []))
    features = sorted(
        {
            str(item.get("feature") or item.get("type"))
            for item in unsupported
            if item.get("feature") or item.get("type")
        }
    )
    return {
        "direct_safe": not unsupported,
        "range": {"start_measure": start, "end_measure": end},
        "chunks": chunks,
        "events": events,
        "deferred_features": features,
        "unsupported": unsupported,
    }


def setup_document_tools(
    mcp: Any,
    workspace: ScoreWorkspace,
    renderer: MuseScoreRenderer,
    client: MuseScoreClient,
    settings: Settings,
) -> None:
    @mcp.tool(title="Create a complete canonical score", annotations=WRITE)
    def create_score(score: ScoreSpec, strict_rhythm: bool = False) -> dict[str, Any]:
        """Create a part, chamber score, band score, or full score from a ScoreSpec.

        Use this when an instrument is outside the built-in catalog, a custom
        staff layout is needed, or the source uses an unusual transposition.
        """
        created = workspace.create_from_spec(score, strict_rhythm=strict_rhythm)
        return {
            "score": created.summary(),
            "json_path": str(workspace.json_path(created.document_id)),
            "musicxml_path": str(workspace.musicxml_path(created.document_id)),
        }

    @mcp.tool(title="Initialize a generic score from instrument profiles", annotations=WRITE)
    def initialize_score(
        title: str,
        measures: int,
        parts: list[PartTemplate],
        first_measure_number: int = 1,
        time_signature: str = "4/4",
        key_fifths: int = 0,
        key_mode: str = "major",
        composer: str | None = None,
        document_id: str | None = None,
        divisions: int = 480,
        concert_pitch: bool = False,
        part_groups: list[PartGroupSpec] | None = None,
        pickup: str | None = None,
        key_is_written: bool = False,
    ) -> dict[str, Any]:
        """Create an empty multi-part score using the built-in instrument catalog.

        Repeat an instrument profile to create numbered duplicate parts. This is
        suitable for orchestral PDFs containing many transposing and non-
        transposing instruments. Use create_score for custom instruments or more
        detailed initial metadata.

        ``key_fifths`` is the key the music sounds in; each transposing part is
        given the key it prints (``written_key`` in the reply), unless
        ``key_is_written``. ``pickup`` makes the first bar an upbeat of that
        length, numbered 0 with ``first_measure_number=0``.
        """
        score = build_initialized_score(
            title=title,
            measures=measures,
            parts=parts,
            first_measure_number=first_measure_number,
            time_signature=time_signature,
            key_fifths=key_fifths,
            key_mode=key_mode,
            composer=composer,
            document_id=document_id,
            divisions=divisions,
            concert_pitch=concert_pitch,
            part_groups=part_groups,
            pickup=pickup,
            key_is_written=key_is_written,
        )
        created = workspace.create_from_spec(score)
        return {
            "score": created.summary(),
            "parts": [
                {
                    "id": part.id,
                    "name": part.name,
                    "instrument": part.musescore_instrument_id,
                    "musicxml_instrument": part.musicxml_instrument_id,
                    "staves": part.staves,
                    "written_key": part.default_key.fifths if part.default_key else None,
                }
                for part in created.parts
            ],
            "json_path": str(workspace.json_path(created.document_id)),
            "musicxml_path": str(workspace.musicxml_path(created.document_id)),
        }

    @mcp.tool(title="List canonical score documents", annotations=READ_ONLY)
    def list_score_documents() -> dict[str, Any]:
        """List canonical score documents with their revision and validity."""
        documents = workspace.list_documents()
        return {"documents": documents, "count": len(documents)}

    @mcp.tool(title="Read measures back as compact notation", annotations=READ_ONLY)
    def get_score_notation(document_id: str | None = None,
                           start_measure: int | None = None,
                           end_measure: int | None = None,
                           part_ids: list[str] | None = None,
                           include_stems: bool = False,
                           include_marks: bool = True) -> dict[str, Any]:
        """A score's measures in the notation ``parse_measure_notation`` reads.

        One line per voice per measure - ``d5:3/8 e5:1/8 {3:2 f5:1/8 g5:1/8
        a5:1/8}`` - written with the part's key, so each line parses back to the
        same events. Far smaller than the JSON, and the way to correct a bar:
        read the line, change it, parse it and patch it. ``omitted`` names what
        a line cannot say (lyrics, a glissando, an unusual ornament). Each
        measure also lists its ``marks``: dynamics, words, hairpins, tempo and
        rehearsal marks with their place in the bar, and its repeats, endings
        and special bar lines.
        """
        score = workspace.load(document_id)
        return {"document_id": score.document_id, "revision": score.revision,
                "parts": score_notation(score, start=start_measure, end=end_measure,
                                        part_ids=part_ids, stems=include_stems,
                                        marks=include_marks)}

    @mcp.tool(title="Set the active canonical score", annotations=WRITE_IDEMPOTENT)
    def set_active_score(document_id: str) -> dict[str, Any]:
        """Make one canonical document the default for tools that omit document_id."""
        score = workspace.load(document_id)
        workspace.set_active(score.document_id)
        return {"active_document_id": score.document_id, "revision": score.revision}

    @mcp.tool(title="Read a canonical score", annotations=READ_ONLY)
    def get_score(
        document_id: str | None = None,
        start_measure: int | None = None,
        end_measure: int | None = None,
        include_content: bool = True,
    ) -> dict[str, Any]:
        """Read a canonical score, optionally narrowed to a measure range.

        Set ``include_content=false`` for a compact summary instead of the full
        document.
        """
        score = workspace.load(document_id)
        if start_measure is not None or end_measure is not None:
            minimum, maximum = _measure_bounds(score)
            score = subset_score(
                score,
                start_measure if start_measure is not None else minimum,
                end_measure if end_measure is not None else maximum,
            )
        return score.model_dump(mode="json") if include_content else score.summary()

    @mcp.tool(title="Get score and patch JSON schemas", annotations=READ_ONLY)
    def get_score_schema() -> dict[str, Any]:
        """Return the canonical score, patch, and part-template JSON Schemas."""
        return {
            "score_schema": ScoreSpec.model_json_schema(),
            "patch_schema": ScorePatch.model_json_schema(),
            "part_template_schema": PartTemplate.model_json_schema(),
            "conventions": {
                "duration_unit": "rational fraction of a whole note",
                "measure_number": "one-based canonical/printed number",
                "staff": "one-based within a canonical part",
                "voice": "one-based, 1 through 4",
                "recommended_batch": "replace_measure operations for 2-8 full-score measures or 4-16 single-part measures",
            },
        }

    @mcp.tool(title="Replace a complete canonical score", annotations=WRITE_EXTERNAL)
    async def replace_score(
        score: ScoreSpec,
        expected_revision: int | None = None,
        strict_rhythm: bool = False,
        dry_run: bool = False,
        live_update: bool = True,
        force: bool = False,
    ) -> dict[str, Any]:
        """Replace a whole canonical score.

        ``expected_revision`` is required for an existing document unless
        ``force=true``, so a concurrent writer is never overwritten silently.
        """
        updated, report = workspace.replace(
            score,
            expected_revision=expected_revision,
            strict_rhythm=strict_rhythm,
            dry_run=dry_run,
            force=force,
        )
        live: dict[str, Any] | None = None
        if live_update and not dry_run:
            try:
                minimum, maximum = _measure_bounds(updated)
                live = await _refresh_live_range(
                    client,
                    settings,
                    updated,
                    start_measure=minimum,
                    end_measure=maximum,
                )
            except MuseScoreMCPError as exc:
                live = {"updated": False, "error": exc.as_dict()}
        return {
            "committed": not dry_run,
            "score": updated.summary(),
            "validation": report.as_dict(),
            "musicxml_path": str(workspace.musicxml_path(updated.document_id)),
            "live_update": live,
        }

    @mcp.tool(title="Apply an atomic score patch", annotations=WRITE_EXTERNAL)
    async def apply_score_patch(
        patch: ScorePatch,
        document_id: str | None = None,
        live_update: bool = True,
        ownership: Literal["managed", "range"] = "managed",
        replace_range: bool = False,
        force: bool = False,
    ) -> dict[str, Any]:
        """Apply a revision-checked all-or-nothing patch and optionally update MuseScore live.

        ``patch.expected_revision`` is required for a committing patch unless
        ``force=true``. Measures may be addressed by ``measure_number``,
        ``measure_display_number``, ``measure_stable_id``, or ``measure_index``;
        an ambiguous numeric number is rejected rather than guessed.
        """
        return await _commit_patch(patch, document_id, live_update=live_update,
                                   ownership=ownership, replace_range=replace_range,
                                   force=force)

    @mcp.tool(title="Enter measures as compact notation", annotations=WRITE_EXTERNAL)
    async def enter_score_measures(
        part_id: str,
        measures: dict[str, str | dict[str, str]],
        expected_revision: int | None = None,
        document_id: str | None = None,
        dry_run: bool = False,
        live_update: bool = True,
        force: bool = False,
    ) -> dict[str, Any]:
        """Enter whole measures of one part, written in the compact measure notation.

        ``measures`` maps a measure number - or a range, ``"17-20"``, for a run
        of identical bars such as a rest - to the bar's notation: a string for
        a part with one voice, or the voices keyed as ``get_score_notation``
        writes them, ``{"1": ..., "2": ...}``, and ``{"1.1": ..., "2.1": ...}``
        for a part on two staves. Each bar is read with the key the part prints
        at that bar, so an unmarked F in a two-sharp part is F sharp, and it
        replaces the notes of the staves it names; the bar's dynamics, words,
        bar lines, key and time are kept.

        Nothing is written unless every voice of every bar fills its measure.
        Otherwise ``problems`` lists each bar that does not, by how much, and
        each one that cannot be read - every slip in the call at once, which is
        the check a page of transcription needs first. ``expected_revision`` is
        required unless ``force=true``, as for ``apply_score_patch``.
        """
        score = workspace.load(document_id)
        try:
            patch = notation_patch(
                score, part_id, measures,
                expected_revision=(expected_revision if expected_revision is not None
                                   or not force else score.revision),
                dry_run=dry_run)
        except EntryError as exc:
            return {"committed": False, "error": str(exc), "problems": exc.problems}
        result = await _commit_patch(patch, score.document_id, live_update=live_update,
                                     force=force)
        return {**result, "measures_entered": len(patch.operations)}

    async def _commit_patch(patch: ScorePatch, document_id: str | None, *, live_update: bool,
                            ownership: Literal["managed", "range"] = "managed",
                            replace_range: bool = False, force: bool) -> dict[str, Any]:
        score, report, committed = workspace.apply_patch(document_id, patch, force=force)
        live: dict[str, Any] | None = None
        if live_update and committed:
            affected = _patch_measure_range(patch, score)
            if affected is None:
                live = {
                    "updated": False,
                    "requires_full_resync": True,
                    "reason": "The patch changes score structure or metadata outside a bounded measure range.",
                }
            else:
                try:
                    live = await _refresh_live_range(
                        client,
                        settings,
                        score,
                        start_measure=affected[0],
                        end_measure=affected[1],
                        ownership=ownership,
                        replace_range=replace_range,
                    )
                except MuseScoreMCPError as exc:
                    live = {"updated": False, "error": exc.as_dict()}
        return {
            "committed": committed,
            "score": score.summary(),
            "validation": report.as_dict(),
            "musicxml_path": str(workspace.musicxml_path(score.document_id)),
            "live_update": live,
        }

    @mcp.tool(title="Validate a canonical score", annotations=READ_ONLY)
    def validate_score_document(
        document_id: str | None = None,
        strict_rhythm: bool = True,
    ) -> dict[str, Any]:
        """Validate structure, measure alignment, voices, and rhythm completeness.

        ``strict_rhythm=true`` additionally requires every active voice to fill
        its measure with explicit notes and rests.
        """
        return workspace.validate(document_id, strict_rhythm=strict_rhythm).as_dict()

    @mcp.tool(title="Compare parts that play the same figure", annotations=READ_ONLY)
    def check_score_desks(
        document_id: str | None = None,
        least_agreeing: int = 3,
    ) -> dict[str, Any]:
        """Find bars where one part lacks a mark the parts doubling it carry.

        An orchestral page doubles its music, and where several staves share a
        bar's rhythm the engraver marks them alike. So a bar in which five
        staves are slurred and the sixth is not is worth looking at - it is what
        a reader who missed one slur produces. Advisory in both directions:
        parts do legitimately differ, and a mark the whole desk is missing is
        invisible to this check.
        """
        return desk_report(workspace.load(document_id),
                           least_agreeing=least_agreeing)

    @mcp.tool(title="Compare a figure with its other printings", annotations=READ_ONLY)
    def check_score_figures(
        document_id: str | None = None,
        least_instances: int = 6,
        first_measure: int | None = None,
        last_measure: int | None = None,
    ) -> dict[str, Any]:
        """Find bars marked unlike the other bars that share their rhythm.

        A piece states its figures over and over and an engraver marks a figure
        the same way each time, so a bar can be checked against every other bar
        in the score that has its rhythm. This sees what comparing the staves of
        one bar cannot: a mark the whole desk is missing, which is what a reader
        who misread a figure once and copied it across the page produces.

        The whole score supplies the evidence; ``first_measure`` and
        ``last_measure`` only narrow the answer. Advisory, and one direction
        only - a mark this bar alone carries is not reported.
        """
        return figure_report(workspace.load(document_id),
                             least_instances=least_instances,
                             first_measure=first_measure,
                             last_measure=last_measure)

    @mcp.tool(title="Compare a note with the chord sounding around it",
              annotations=READ_ONLY)
    def check_score_chords(
        document_id: str | None = None,
        least_overlap: str = "1/8",
        first_measure: int | None = None,
        last_measure: int | None = None,
    ) -> dict[str, Any]:
        """Find notes that contradict the chord the other parts are sounding.

        A chord spells each letter once, so a C natural and a C sharp sounding
        at the same instant in different staves cannot both be right. That is
        the one comparison of pitch that holds across an orchestral page, and
        it is the only check here that can see an error a whole desk shares -
        the missed accidental, the transposing part read a step out, the
        seventh copied from the bar before.

        Everything is compared in concert pitch. ``least_overlap`` is how long
        a disagreement has to last to be reported, as a fraction of a whole
        note: below it, a clash is a passing note crossing a held chord.
        Advisory, and it names both sides - which spelling is wrong is a
        question about the page.
        """
        return harmony_report(workspace.load(document_id),
                              least_overlap=least_overlap,
                              first_measure=first_measure,
                              last_measure=last_measure)

    @mcp.tool(title="Compare a passage with its restatement", annotations=READ_ONLY)
    def check_score_reprises(
        document_id: str | None = None,
        least_run: int = 4,
        least_agreement: float = 0.6,
        least_pitch_agreement: float = 0.8,
    ) -> dict[str, Any]:
        """Find notes where a passage and its reprise disagree.

        A piece states its music more than once, and the two statements are the
        same notes: a reprise is re-scored but the tune is the tune. So a bar
        and its restatement are two readings of one thing, and where they
        disagree one of them is a misreading. This is the check that sees a
        plain wrong note - one that spells a letter nobody else is playing, so
        no chord clash reveals it, on a figure nothing else in the score
        repeats.

        The passage is found by rhythm: bars pair up when ``least_agreement`` of
        the orchestra plays the same rhythm in both, and pitch is compared only
        in the parts that actually match. ``least_pitch_agreement`` is what
        separates a restatement from a sequence, and a passage is never
        compared with a shifted copy of itself. Advisory, and it names both
        bars - which one is wrong is a question about the page. Where the notes
        agree, their marks are compared too: ``mark_differences`` lists each note
        whose accents, staccatos, ornaments or fermata differ between the two
        statements - more often a mark missed in one reading than one the
        copyist changed.

        A restatement moved bodily by one interval - a last chorus a semitone
        lower - is compared under that interval: the passage says
        ``transposed`` ("a minor second down"), and each disagreement gives the
        ``expected_pitches`` the first statement moved by it.
        """
        return reprise_report(workspace.load(document_id),
                              least_run=least_run,
                              least_agreement=least_agreement,
                              least_pitch_agreement=least_pitch_agreement)

    @mcp.tool(title="Generate MusicXML from a canonical score", annotations=WRITE_IDEMPOTENT)
    def generate_musicxml(
        document_id: str | None = None,
        output_path: str | None = None,
        start_measure: int | None = None,
        end_measure: int | None = None,
    ) -> dict[str, Any]:
        """Write MusicXML 4.0 for a document or one of its measure ranges."""
        source_score = workspace.load(document_id)
        score = source_score
        range_suffix = ""
        selected_range: dict[str, int] | None = None
        if start_measure is not None or end_measure is not None:
            minimum, maximum = _measure_bounds(source_score)
            start = start_measure if start_measure is not None else minimum
            end = end_measure if end_measure is not None else maximum
            score = subset_score(source_score, start, end)
            range_suffix = f"-m{start}-{end}"
            selected_range = {"start_measure": start, "end_measure": end}
        target = (
            settings.resolve_allowed_path(output_path, create_parent=True)
            if output_path
            else workspace.generated_dir / f"{source_score.document_id}{range_suffix}.musicxml"
        )
        write_musicxml(score, target)
        return {
            "document_id": source_score.document_id,
            "revision": source_score.revision,
            "range": selected_range,
            "path": str(target),
            "bytes": target.stat().st_size,
        }

    @mcp.tool(title="Import MusicXML or MXL into the canonical workspace", annotations=WRITE)
    def import_musicxml(
        input_path: str,
        document_id: str | None = None,
        strict_rhythm: bool = False,
        replace_existing: bool = False,
    ) -> dict[str, Any]:
        """Import score-partwise MusicXML or compressed MXL as a canonical document."""
        source = settings.resolve_allowed_path(input_path, must_exist=True)
        score = load_musicxml(source, document_id=document_id)
        if replace_existing and workspace.json_path(score.document_id).exists():
            current = workspace.load(score.document_id)
            imported, report = workspace.replace(
                score,
                expected_revision=current.revision,
                strict_rhythm=strict_rhythm,
            )
        else:
            imported = workspace.create_from_spec(score, strict_rhythm=strict_rhythm)
            report = validate_score(imported, strict_rhythm=strict_rhythm)
        return {
            "score": imported.summary(),
            "source_path": str(source),
            "json_path": str(workspace.json_path(imported.document_id)),
            "musicxml_path": str(workspace.musicxml_path(imported.document_id)),
            "validation": report.as_dict(),
        }

    @mcp.tool(title="Generate compressed MusicXML (MXL)", annotations=WRITE_IDEMPOTENT)
    def generate_mxl(
        document_id: str | None = None,
        output_path: str | None = None,
    ) -> dict[str, Any]:
        """Write a compressed MusicXML (.mxl) deliverable for a document."""
        score = workspace.load(document_id)
        target = (
            settings.resolve_allowed_path(output_path, create_parent=True)
            if output_path
            else workspace.generated_dir / f"{score.document_id}.mxl"
        )
        write_mxl(score_to_musicxml(score), target)
        return {
            "document_id": score.document_id,
            "revision": score.revision,
            "path": str(target),
            "bytes": target.stat().st_size,
        }

    @mcp.tool(title="Check canonical MusicXML round-trip", annotations=READ_ONLY)
    def roundtrip_musicxml(
        document_id: str | None = None,
        include_fingerprints: bool = False,
        difference_limit: int = 100,
    ) -> dict[str, Any]:
        """Serialize and parse the score, then compare deep structural fingerprints.

        The comparison covers instrument identity and transposition, written
        pitch and spelling, durations, voices, staves, tuplets, grace notes,
        ties, slurs, articulations, ornaments, tremolos, dynamics, text, lyrics,
        harmonies, figured bass, instrument changes, key/time/clef changes,
        repeats, endings, navigation marks, spanners, percussion metadata,
        layout directives, and multi-measure rests. Differences are reported as
        explicit paths rather than as two large blobs.
        """
        score = workspace.load(document_id)
        xml = score_to_musicxml(score)
        imported = score_from_musicxml(xml, document_id=f"{score.document_id}-roundtrip")
        before = structural_fingerprint(score)
        after = structural_fingerprint(imported)
        differences = fingerprint_differences(before, after, limit=max(1, difference_limit))
        payload: dict[str, Any] = {
            "document_id": score.document_id,
            "revision": score.revision,
            "equivalent": not differences,
            "difference_count": len(differences),
            "differences": differences,
            "musicxml_bytes": len(xml.encode("utf-8")),
        }
        if include_fingerprints:
            payload["source_fingerprint"] = before
            payload["roundtrip_fingerprint"] = after
        return payload

    @mcp.tool(title="Create a recovery checkpoint", annotations=WRITE_IDEMPOTENT)
    def create_score_checkpoint(
        document_id: str | None = None,
        label: str | None = None,
    ) -> dict[str, Any]:
        """Write an immutable recovery snapshot of the current revision.

        Checkpoint names carry a collision-resistant identifier, so repeating a
        label at the same revision never overwrites an earlier snapshot.
        """
        return workspace.create_checkpoint(document_id, label=label)

    @mcp.tool(title="List recovery checkpoints", annotations=READ_ONLY)
    def list_score_checkpoints(document_id: str | None = None) -> dict[str, Any]:
        """List recovery checkpoints with their revision, size, and checksum."""
        return {"checkpoints": workspace.list_checkpoints(document_id)}

    @mcp.tool(title="Restore a recovery checkpoint", annotations=WRITE_EXTERNAL)
    def restore_score_checkpoint(
        checkpoint_name: str,
        document_id: str | None = None,
        expected_revision: int | None = None,
        strict_rhythm: bool = False,
    ) -> dict[str, Any]:
        """Restore a recovery checkpoint as a new revision of the document."""
        restored, report = workspace.restore_checkpoint(
            checkpoint_name,
            document_id,
            expected_revision=expected_revision,
            strict_rhythm=strict_rhythm,
        )
        return {"score": restored.summary(), "validation": report.as_dict()}

    @mcp.tool(title="Read canonical document history", annotations=READ_ONLY)
    def get_score_history(
        document_id: str | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        """Read the append-only revision journal for a document."""
        return {"history": workspace.history(document_id, limit=limit)}

    @mcp.tool(title="Start or refresh live transcription in MuseScore", annotations=WRITE_EXTERNAL)
    async def sync_score_to_musescore(
        document_id: str | None = None,
        mode: Literal["live", "direct", "adaptive", "fidelity"] = "adaptive",
        start_measure: int | None = None,
        end_measure: int | None = None,
        part_ids: list[str] | None = None,
        replace_current: bool = False,
        ownership: Literal["managed", "range"] = "managed",
        replace_range: bool = False,
    ) -> dict[str, Any]:
        """Synchronize the canonical score to the visible MuseScore window.

        ``direct`` (and the legacy alias ``live``) opens a notation-empty
        scaffold and writes the directly supported event subset. ``adaptive``
        preflights the requested range and chooses direct mode only when no
        unsupported notation is present; otherwise it uses fidelity mode.
        ``fidelity`` opens the complete MusicXML representation.

        ``ownership="managed"`` is the safe default: direct mode replaces only
        material the bridge wrote in the current session and preserves unrelated
        notes and annotations. ``ownership="range"`` deletes the whole measure
        range on the affected staves and additionally requires
        ``replace_range=true``. Call ``preview_live_replacement`` first to see
        what a destructive replacement would remove.
        """
        score = workspace.load(document_id)
        support = _live_support_report(
            score, settings, start_measure=start_measure, end_measure=end_measure, part_ids=part_ids
        )
        requested_mode = mode
        if mode == "adaptive":
            mode = "direct" if support["direct_safe"] else "fidelity"
        if mode in {"live", "direct"}:
            result = await _start_live_session(
                client,
                workspace,
                settings,
                score,
                replace_current=replace_current,
                start_measure=start_measure,
                end_measure=end_measure,
                part_ids=part_ids,
                ownership=ownership,
                replace_range=replace_range,
            )
            return {
                "requested_mode": requested_mode,
                "selected_mode": "direct",
                "support": support,
                "document": score.summary(),
                **result,
            }

        # Fidelity mode opens a bridge-owned file rather than the canonical
        # export, so MuseScore never holds the canonical artifact open and the
        # temporary file has a deterministic owner and name.
        xml_path = workspace.generated_dir / f"{score.document_id}.fidelity.musicxml"
        _prune_bridge_temp_files(workspace, keep=xml_path)
        write_musicxml(score, xml_path)
        status = await client.send_command("getStatus", read_only=True)
        if isinstance(status, dict) and status.get("hasCurrentScore"):
            if not replace_current:
                raise MuseScoreBridgeError(
                    "MuseScore already has a score open. Set replace_current=true only after saving it.",
                    bridge_code="SCORE_ALREADY_OPEN",
                )
            await _close_for_replacement(client)
        opened = await client.send_command(
            "openScore",
            {"path": str(xml_path)},
            read_only=False,
        )
        opened_score = opened.get("score") if isinstance(opened, dict) else None
        if not isinstance(opened_score, dict) or not opened_score.get("measures"):
            raise PostconditionError(
                "MuseScore did not open the generated fidelity document.",
                details={"path": str(xml_path), "bridge": opened},
            )
        expected_staves = sum(part.staves for part in score.parts)
        if opened_score.get("staves") not in (None, expected_staves):
            raise PostconditionError(
                "The score MuseScore opened does not match the canonical "
                "document's staff count; a different score may be open.",
                details={
                    "expected_staves": expected_staves,
                    "actual_staves": opened_score.get("staves"),
                    "path": str(xml_path),
                },
            )
        await await_opened_score(client, xml_path, opened)
        # Fidelity import must not lose the document identity or title.
        await client.send_command(
            "setScoreMetadata",
            {
                "tags": {
                    "workTitle": score.title,
                    "mcpDocumentId": score.document_id,
                    "mcpRevision": str(score.revision),
                    **({"composer": score.composer} if score.composer else {}),
                }
            },
            read_only=False,
        )
        return {
            "mode": "fidelity",
            "requested_mode": requested_mode,
            "selected_mode": "fidelity",
            "support": support,
            "document": score.summary(),
            "musicxml_path": str(xml_path),
            "musescore": opened,
        }

    @mcp.tool(title="Refresh a live MuseScore range", annotations=WRITE_EXTERNAL)
    async def refresh_live_score(
        document_id: str | None = None,
        start_measure: int | None = None,
        end_measure: int | None = None,
        part_ids: list[str] | None = None,
        ownership: Literal["managed", "range"] = "managed",
        replace_range: bool = False,
    ) -> dict[str, Any]:
        """Rewrite a measure range of the bound live score from the canonical model."""
        score = workspace.load(document_id)
        minimum, maximum = _measure_bounds(score)
        return await _refresh_live_range(
            client,
            settings,
            score,
            start_measure=start_measure if start_measure is not None else minimum,
            end_measure=end_measure if end_measure is not None else maximum,
            part_ids=part_ids,
            ownership=ownership,
            replace_range=replace_range,
        )

    @mcp.tool(title="Preview a destructive live replacement", annotations=READ_ONLY)
    async def preview_live_replacement(
        document_id: str | None = None,
        start_measure: int | None = None,
        end_measure: int | None = None,
        part_ids: list[str] | None = None,
        ownership: Literal["managed", "range"] = "range",
    ) -> dict[str, Any]:
        """Report what a live replacement would delete, without changing anything.

        Use this before ``ownership="range"``, which deletes every element in the
        requested measure range on the affected staves.
        """
        score = workspace.load(document_id)
        minimum, maximum = _measure_bounds(score)
        return await _refresh_live_range(
            client,
            settings,
            score,
            start_measure=start_measure if start_measure is not None else minimum,
            end_measure=end_measure if end_measure is not None else maximum,
            part_ids=part_ids,
            ownership=ownership,
            replace_range=ownership == "range",
            dry_run=True,
        )

    @mcp.tool(title="Get synchronization capabilities", annotations=READ_ONLY)
    def get_synchronization_capabilities() -> dict[str, Any]:
        """Report which notation constructs direct mode writes natively.

        Anything listed under ``fidelity_constructs`` is reported as deferred
        rather than dropped when it appears in a direct-mode range, and
        ``adaptive`` selects fidelity mode automatically for it.
        """
        return capability_report()

    @mcp.tool(title="Get live MuseScore session status", annotations=READ_ONLY)
    async def get_live_score_status() -> dict[str, Any]:
        """Report which canonical document the open MuseScore score is bound to."""
        result = await client.send_command("getLiveSession", read_only=True)
        return result if isinstance(result, dict) else {"result": result}

    @mcp.tool(title="Replace and transpose a canonical score part", annotations=WRITE_EXTERNAL)
    async def replace_score_instrument(
        part_id: str,
        target_instrument: str,
        document_id: str | None = None,
        preserve: Literal["sounding_pitch", "written_pitch"] = "sounding_pitch",
        expected_revision: int | None = None,
        update_key_signatures: bool = True,
        update_clefs: bool = True,
        update_staves: bool = True,
        transpose_harmonies: bool = True,
        instrument_changes_policy: Literal["preserve", "replace_all"] = "preserve",
        range_policy: Literal["report", "fail", "suggest_octaves", "auto_octave"] = "report",
        range_tier: Literal["absolute", "standard", "comfortable"] = "standard",
        sync_live: bool = True,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Replace an instrument from a prompt and transpose notation as requested.

        With ``preserve="sounding_pitch"``, written notes and key signatures are
        transposed so playback pitch remains unchanged. If the canonical score
        is currently bound to a live MuseScore session, MuseScore's native
        replaceInstrument API is invoked as well.

        ``update_clefs=false`` preserves the existing clef configuration exactly,
        which matters for a part deliberately notated in a non-default clef.
        ``update_staves=false`` keeps the current staff count. ``range_policy``
        defaults to ``report``; ``auto_octave`` is never selected implicitly
        because it changes sounding register and therefore the orchestration.
        """
        current = workspace.load(document_id)
        if expected_revision is not None and current.revision != expected_revision:
            raise RevisionConflictError(
                f"Expected revision {expected_revision}, found {current.revision}."
            )
        target = get_instrument_profile(target_instrument)
        candidate, replacement_report = replace_part_instrument(
            current,
            part_id=part_id,
            target=target,
            preserve=preserve,
            update_key_signatures=update_key_signatures,
            update_clefs=update_clefs,
            update_staves=update_staves,
            transpose_harmonies=transpose_harmonies,
            instrument_changes_policy=instrument_changes_policy,
            range_policy=range_policy,
            range_tier=range_tier,
        )
        validation = validate_score(candidate, strict_rhythm=False)
        if validation.errors:
            raise ValueError("Instrument replacement produced an invalid score")
        updated, committed_report = workspace.replace(
            candidate,
            expected_revision=current.revision,
            strict_rhythm=False,
            dry_run=dry_run,
        )
        # An instrument change invalidates the previous range verdict, so the
        # replacement report always carries a fresh validation of the new part.

        live_result: dict[str, Any] | None = None
        if sync_live and not dry_run:
            session = await _get_live_session(client)
            if session and session.get("documentId") == updated.document_id:
                if preserve != "sounding_pitch":
                    live_result = {
                        "updated": False,
                        "reason": "Native live instrument replacement is only used for preserve='sounding_pitch'; run a full live or fidelity resync.",
                    }
                else:
                    part_index = next(
                        index for index, part in enumerate(current.parts) if part.id == part_id
                    )
                    try:
                        native = await client.send_command(
                            "replaceInstrument",
                            {
                                "documentId": updated.document_id,
                                "revision": updated.revision,
                                "partIndex": part_index,
                                "targetInstrumentId": target.musescore_instrument_id,
                                "fallbackInstrumentId": target.musicxml_instrument_id,
                            },
                            read_only=False,
                        )
                        await client.send_command(
                            "beginLiveSession",
                            {**score_structure_payload(updated), "allowRevisionUpdate": True},
                            read_only=False,
                        )
                        minimum, maximum = _measure_bounds(updated)
                        refreshed = await _refresh_live_range(
                            client,
                            settings,
                            updated,
                            start_measure=minimum,
                            end_measure=maximum,
                            part_ids=[part_id],
                        )
                        live_result = {"updated": True, "native": native, "refresh": refreshed}
                    except MuseScoreMCPError as exc:
                        live_result = {"updated": False, "error": exc.as_dict()}
            else:
                live_result = {
                    "updated": False,
                    "reason": "No live session is bound to this document; the next sync will use the replacement.",
                }
        return {
            "committed": not dry_run,
            "score": updated.summary(),
            "replacement": replacement_report,
            "validation": committed_report.as_dict(),
            "live_update": live_result,
        }

    @mcp.tool(title="Check a part's playable range", annotations=READ_ONLY)
    def check_score_part_range(
        part_id: str,
        document_id: str | None = None,
        range_tier: Literal["absolute", "standard", "comfortable"] = "standard",
        include_suggestions: bool = True,
    ) -> dict[str, Any]:
        """Report every notated pitch that leaves a configured range.

        All three tiers are evaluated for both written and sounding pitch. Each
        violation names the part, staff, voice, measure number and printed
        label, offset, written and sounding pitch, the range it violates, the
        direction and distance, and a severity: outside ``absolute`` is an
        error, outside ``standard`` a warning, outside ``comfortable``
        informational. A mid-score instrument change re-validates from that
        point on with the new instrument's ranges.
        """
        return evaluate_part_ranges(
            workspace.load(document_id),
            part_id,
            range_tier=range_tier,
            include_suggestions=include_suggestions,
        )

    @mcp.tool(title="Suggest octave moves for a part", annotations=READ_ONLY)
    def suggest_score_part_octaves(
        part_id: str,
        document_id: str | None = None,
        range_tier: Literal["absolute", "standard", "comfortable"] = "standard",
    ) -> dict[str, Any]:
        """Propose octave moves for contiguous passages, never for single notes.

        Shifting individual notes destroys melodic contour, so consecutive
        events in one staff and voice that need the same octave move are
        proposed as one passage. ``resolves`` is false when no single octave
        move fixes every note in the passage.
        """
        score = workspace.load(document_id)
        proposals = suggest_octave_passages(score, part_id, range_tier=range_tier)
        return {
            "part_id": part_id,
            "range_tier": range_tier,
            "passages": [item.as_dict() for item in proposals],
            "count": len(proposals),
            "all_resolvable": all(item.resolves for item in proposals),
        }

    @mcp.tool(title="Report canonical workspace integrity", annotations=READ_ONLY)
    def get_workspace_integrity() -> dict[str, Any]:
        """Report checksum agreement, recovery actions, and quota for the workspace."""
        return workspace.integrity_report()

    @mcp.tool(title="Replace an instrument in the current MuseScore score", annotations=WRITE_EXTERNAL)
    async def replace_current_musescore_instrument(
        part_index: int,
        target_instrument: str,
    ) -> dict[str, Any]:
        """Use MuseScore's native part replacement without a canonical document."""
        if part_index < 0:
            raise ValueError("part_index must be zero-based and non-negative")
        target = get_instrument_profile(target_instrument)
        result = await client.send_command(
            "replaceInstrument",
            {
                "partIndex": part_index,
                "targetInstrumentId": target.musescore_instrument_id,
                "fallbackInstrumentId": target.musicxml_instrument_id,
            },
            read_only=False,
        )
        return {
            "target": target.as_dict(),
            "musescore": result,
        }

    @mcp.tool(title="Export or render a canonical score", annotations=WRITE_EXTERNAL)
    async def render_score_document(
        document_id: str | None = None,
        output_path: str | None = None,
        format: str = "pdf",
        start_measure: int | None = None,
        end_measure: int | None = None,
        method: Literal["auto", "cli", "bridge"] = "auto",
    ) -> dict[str, Any]:
        """Render or export a canonical score with the MuseScore command line.

        ``method="auto"`` uses the command line when a MuseScore binary is
        available and falls back to the bridge. Image formats produce one file
        per page, and every produced file is reported.
        """
        source_score = workspace.load(document_id)
        score = source_score
        range_suffix = ""
        if start_measure is not None or end_measure is not None:
            minimum, maximum = _measure_bounds(source_score)
            start = start_measure if start_measure is not None else minimum
            end = end_measure if end_measure is not None else maximum
            score = subset_score(source_score, start, end)
            range_suffix = f"-m{start}-{end}"
        source_path = workspace.generated_dir / f"{source_score.document_id}{range_suffix}.musicxml"
        write_musicxml(score, source_path)

        normalized_format = format.lower().lstrip(".")
        if output_path:
            target = settings.resolve_allowed_path(output_path, create_parent=True)
            if not target.suffix:
                target = target.with_suffix(f".{normalized_format}")
        else:
            target = workspace.renders_dir / f"{source_score.document_id}{range_suffix}.{normalized_format}"

        cli_error: dict[str, Any] | None = None
        if method in {"auto", "cli"}:
            try:
                result = await renderer.export(source_path, target)
                return {"method": "cli", "document": source_score.summary(), **result}
            except (MuseScoreExecutableNotFound, MuseScoreExportError) as exc:
                if method == "cli":
                    raise
                cli_error = exc.as_dict()

        status = await client.send_command("getStatus", read_only=True)
        if isinstance(status, dict) and status.get("hasCurrentScore"):
            raise MuseScoreBridgeError(
                "Bridge rendering requires no score to be open. Use method='cli' or export_current_score for the visible score.",
                bridge_code="SCORE_ALREADY_OPEN",
                details={"cli_error": cli_error},
            )
        opened = await client.send_command(
            "openScore", {"path": str(source_path)}, read_only=False
        )
        closing: dict[str, Any] = {}
        try:
            await await_opened_score(client, source_path, opened)
            exported = await client.send_command(
                "exportScore",
                {"path": str(target), "format": _output_format(target, normalized_format)},
                read_only=False,
            )
        finally:
            # The bridge opened this file itself, so nothing of the person's
            # is discarded by closing it.
            closing = await _close_bridge_file(client)
        return {
            "method": "bridge",
            "document": source_score.summary(),
            "opened": opened,
            "export": exported,
            "bridge_file": closing,
            "output_path": str(target),
            "exists": target.exists(),
            "bytes": target.stat().st_size if target.exists() else None,
            "cli_error": cli_error,
        }

    @mcp.tool(title="Copy a canonical score file", annotations=WRITE_IDEMPOTENT)
    def save_score_document_file(
        path: str,
        document_id: str | None = None,
        format: Literal["json", "musicxml"] = "musicxml",
    ) -> dict[str, Any]:
        """Copy a canonical document to a path as JSON or MusicXML."""
        score = workspace.load(document_id)
        target = settings.resolve_allowed_path(path, create_parent=True)
        if format == "json":
            _atomic_text_write(
                target,
                json.dumps(score.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n",
            )
        else:
            write_musicxml(score, target)
        return {
            "document_id": score.document_id,
            "revision": score.revision,
            "format": format,
            "path": str(target),
            "bytes": target.stat().st_size,
        }

    @mcp.tool(title="Delete a canonical score", annotations=DESTRUCTIVE)
    def delete_score_document(document_id: str) -> dict[str, Any]:
        """Delete a canonical document, its exports, journal, and checkpoints."""
        return workspace.delete(document_id)
