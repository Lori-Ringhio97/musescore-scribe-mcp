"""A first draft of a score from a recogniser, checked against the page.

The page tools measure and the client reads; for many pages, a recogniser that
reads the notes itself saves most of the typing. Its draft is imported as a
canonical document like any MusicXML, and then counted against the page: the
bar lines on every staff, measured here, against the bars the draft has. A
draft that disagrees is still a draft - the disagreement says where to look
first.

Three recognisers are known, each run as a separate program and only if the
user has installed it: Audiveris, for clean printed scores; copisteria, which
reads handwritten parts as well (see :mod:`src.omr.recognizers`); and HanNoReE,
which reads a handwritten part staff by staff (see :mod:`src.omr.hannoree`).
Two of them can read the same pages, and the drafts are compared bar by bar
(:mod:`src.omr.vote`): bars both read alike are very likely right, and the rest
are where to look first.

A recogniser misreads rhythm far more often than pitch, and a bar that does not
add up keeps a draft from becoming a document. Before the draft is imported,
the bars that do not add up are repaired where one reading fits, and a draft
whose bar count disagrees with the page is divided again by the page's bar
lines (see :mod:`src.omr.draft_bars`); every change is reported as a doubt.
"""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import Context

from ..config import Settings
from ..errors import ScoreValidationError
from ..omr.draft_bars import DraftRepairs, repair_draft, stretches_by_break, writable
from ..omr.hannoree import HannoreeInstall, find_hannoree
from ..omr.hannoree import read_pages as read_with_hannoree_pages
from ..omr.recognizers import (
    CopistaInstall,
    RecognizerError,
    compare_bar_counts,
    compare_page_bars,
    find_audiveris,
    find_copista,
    join_pages,
    page_images,
    printed_bars,
    run_audiveris,
    run_copista,
)
from ..omr.vote import compare_drafts, key_changes, take_key_signatures
from ..score.musicxml import score_to_musicxml
from ..score.musicxml_import import load_musicxml
from ..score.validator import validate_score
from ..score.workspace import ScoreWorkspace
from .common import WRITE, keep_alive

INSTALL_HINT = ("Audiveris is not installed. Install it from "
                "https://github.com/Audiveris/audiveris/releases, or set "
                "AUDIVERIS_EXECUTABLE to the program.")
COPISTA_HINT = ("copisteria is not installed. Clone "
                "https://github.com/kobimusic/copisteria, install it in a virtual "
                "environment inside it (pip install -e .), download its weights into its "
                "models/ folder (docs/OMR.md says how), and put it in the data folder's "
                "copisteria, or set COPISTERIA_HOME (and COPISTERIA_PYTHON).")
HANNOREE_HINT = ("HanNoReE is not installed. Install it in a virtual environment with "
                 "its weights in the data folder's hannoree (docs/GUIDE.md says how), or "
                 "set HANNOREE_HOME (and HANNOREE_PYTHON, HANNOREE_WEIGHTS). Its model is "
                 "for non-commercial use only.")
RECOGNIZERS = ("auto", "audiveris", "copista", "hannoree")
#: The recognisers that can give a second opinion on a draft of the same pages.
SECOND_OPINIONS = ("copista", "hannoree")
#: How many doubts and still-wrong bars the result lists; the rest are in the report file.
LISTED = 60
#: Seconds poppler may take to say how many pages a PDF holds.
PAGE_COUNT_TIMEOUT = 60


def _document_id(source: Path) -> str:
    stem = re.sub(r"[^A-Za-z0-9_.-]+", "-", source.stem).strip("-.") or "recognized"
    return stem[:100]


def _page_count(source: Path) -> int:
    """How many pages a PDF holds (an image is one), by asking poppler."""
    if source.suffix.lower() != ".pdf":
        return 1
    pdfinfo = shutil.which("pdfinfo")
    if pdfinfo:
        try:
            listed = subprocess.run([pdfinfo, str(source)], capture_output=True, text=True, encoding="utf-8", errors="replace",
                                    check=False, timeout=PAGE_COUNT_TIMEOUT)
        except subprocess.TimeoutExpired as error:
            raise RecognizerError(f"pdfinfo did not count {source.name}'s pages within "
                                  f"{PAGE_COUNT_TIMEOUT} seconds; name the pages to "
                                  "read") from error
        found = re.search(r"^Pages:\s+(\d+)", listed.stdout, re.MULTILINE)
        if found:
            return int(found.group(1))
    return 1


def setup_recognition_tools(mcp: Any, workspace: ScoreWorkspace, settings: Settings) -> None:

    def measured_bar_lines(source: Path, page: int) -> list[int]:
        from ..omr.reader import PageReader

        reader = PageReader(source, page, cache_dir=settings.workspace_dir / "omr-cache")
        return [len(reader.staff_barlines(index)) for index in range(len(reader.staves))]

    def pages_with_staves(source: Path, pages: list[int] | None) -> list[int]:
        """The source's pages a recogniser keeps: Audiveris drops pages with no staff."""
        from ..omr.reader import PageReader

        numbers = pages or list(range(1, _page_count(source) + 1))
        kept = []
        for number in numbers:
            try:
                reader = PageReader(source, number,
                                    cache_dir=settings.workspace_dir / "omr-cache")
                if reader.staves:
                    kept.append(number)
            except Exception:   # a page that will not render has no staves either
                continue
        return kept

    def check_against_page(score, source: Path, numbers: list[int]) -> dict[str, Any]:
        """One movement's draft against the source pages it was read from."""
        drafted = printed_bars(score)
        staves = sum(part.staves for part in score.parts) or 1
        report = []
        for number, systems in zip(numbers, drafted, strict=False):
            try:
                measured = measured_bar_lines(source, number)
            except Exception as error:   # a page the reader cannot open is reported
                report.append({"page": number, "agrees": False, "reason": str(error)})
                continue
            report.append({"page": number, **compare_bar_counts(
                systems, measured, staves_per_system=staves)})
        if len(drafted) != len(numbers):
            report.append({"agrees": False,
                           "note": f"the draft has {len(drafted)} pages; "
                                   f"{len(numbers)} page(s) of the source hold staves "
                                   "for it"})
        return {"checked": True, "agrees": all(page["agrees"] for page in report),
                "pages": report}

    def measured_bars(source: Path, page: int) -> list[int]:
        from ..omr.reader import PageReader

        reader = PageReader(source, page, cache_dir=settings.workspace_dir / "omr-cache")
        return reader.systems()

    def key_doubts(score) -> dict[str, Any] | None:
        """The key changes a handwritten draft makes, which are more often misread than real."""
        changes = key_changes(score)
        if not changes:
            return None
        return {"bars": changes[:LISTED],
                "note": "the recogniser read a different key signature on these staves; on "
                        "a handwritten part that is more often a misread signature than a "
                        "change of key, and every sharp and flat of the draft follows the "
                        "signature it read - check the key and the accidentals"}

    def import_draft(identifier: str, score) -> dict[str, Any]:
        """The draft as a canonical document, or, if its bars do not add up, why not.

        A recogniser misreads rhythms, and a bar that holds more than it should
        is refused as a document. That draft is still the draft: it is kept as
        MusicXML and the bars to correct are reported.
        """
        try:
            if workspace.json_path(identifier).exists():
                current = workspace.load(identifier)
                imported, report = workspace.replace(score,
                                                     expected_revision=current.revision)
            else:
                imported = workspace.create_from_spec(score)
                report = validate_score(imported)
        except ScoreValidationError as error:
            details = error.details if isinstance(error.details, dict) else {}
            bars = sorted({issue.get("measure_number") for issue in details.get("errors", [])
                           if issue.get("measure_number") is not None})
            return {"created": False, "validation": details,
                    "bars_to_correct": bars,
                    "note": "the draft was not made a document because these bars do "
                            "not add up; correct them in the draft MusicXML (or read the "
                            "page again) and import it with import_musicxml"}
        return {"created": True, "score": imported.summary(),
                "json_path": str(workspace.json_path(identifier)),
                "validation": report.as_dict()}

    def page_counts(source: Path, numbers: list[int]
                    ) -> tuple[list[list[int]], dict[int, str]]:
        """The bars on every staff of each page, and the pages the reader could not open."""
        counts: list[list[int]] = []
        failures: dict[int, str] = {}
        for number in numbers:
            try:
                counts.append(measured_bars(source, number))
            except Exception as error:   # a page the reader cannot open is reported
                counts.append([])
                failures[number] = str(error)
        return counts, failures

    def write_draft(score, target: Path) -> str | None:
        """Write a draft as MusicXML; why it could not be written, if it could not."""
        try:
            target.write_text(score_to_musicxml(score), encoding="utf-8")
        except ValueError as error:
            return str(error)
        return None

    def repaired(identifier: str, score, counts: list[list[int]] | None, *, systems: bool,
                 repair_bars: bool, suffix: str) -> tuple[Any, dict[str, Any]]:
        """The draft to import, and what was done to it.

        Without ``repair_bars`` only what MusicXML cannot hold is changed: a
        recogniser's invisible filler rests are left out, and the divisions
        made enough for every value. With it, the draft is divided again by
        the page's bars where its count disagrees, and the bars that do not
        add up are repaired where one reading fits. The full list of changes
        goes to a report file; the result lists the first ones.
        """
        if not repair_bars:
            return writable(score), {}
        stretches = stretches_by_break(score, counts, systems=systems) if counts else []
        fixed, report = repair_draft(score, stretches)
        return fixed, summarise(identifier, report, fixed, suffix)

    def summarise(identifier: str, report: DraftRepairs, score,
                  suffix: str) -> dict[str, Any]:
        full = report.as_dict()
        stem = workspace.generated_dir / f"{identifier}.{suffix}"
        path = stem.with_name(stem.name + ".repairs.json")
        path.write_text(json.dumps(full, indent=1), encoding="utf-8")
        summary: dict[str, Any] = {
            key: full[key] for key in ("repaired", "rebarred", "still_wrong")}
        summary.update(doubts=full["doubts"][:LISTED],
                       bars_still_wrong=full["bars_still_wrong"][:LISTED],
                       report_path=str(path))
        if max(len(full["doubts"]), len(full["bars_still_wrong"])) > LISTED:
            summary["note"] = (f"the first {LISTED} doubts and bars still wrong are listed; "
                               "the report file has them all")
        if full["doubts"]:
            target = stem.with_name(stem.name + ".repaired.musicxml")
            problem = write_draft(score, target)
            if problem is None:
                summary["repaired_draft_path"] = str(target)
            else:
                summary["repaired_draft_problem"] = problem
        return summary

    def scratch_folder(prefix: str):
        # in the workspace, where a sandboxed recogniser can be granted it
        scratch_root = settings.workspace_dir / "recognition"
        scratch_root.mkdir(parents=True, exist_ok=True)
        return tempfile.TemporaryDirectory(prefix=prefix, dir=scratch_root)

    def copista_counts(path: Path, numbers: list[int], part: bool, check_bars: bool
                       ) -> tuple[list[list[int]] | None, dict[int, str],
                                  dict[str, Any] | None]:
        """The page's bars for a copisteria draft, the pages that failed, or why unchecked."""
        if not check_bars:
            return None, {}, None
        if not part:
            return None, {}, {"checked": False,
                              "reason": "copisteria does not mark where its systems break; "
                                        "the bars are checked page by page for a part "
                                        "(part=true)"}
        from .omr import omr_available

        ready, reason = omr_available()
        if not ready:
            return None, {}, {"checked": False, "reason": reason}
        counts, failures = page_counts(path, numbers)
        return counts, failures, None

    def need_page_reader() -> None:
        from .omr import omr_available

        ready, reason = omr_available()
        if not ready:
            raise RecognizerError("HanNoReE reads the staves the page reader cuts out, "
                                  f"which cannot run here: {reason}")

    def copista_draft(install: CopistaInstall, images: list[Path], folder: Path, name: str,
                      part: bool, timeout: float) -> tuple[Any, list[str]]:
        written, warnings = run_copista(install, images, folder, part=part, timeout=timeout)
        pages = [load_musicxml(page, document_id=name) for page in written]
        return join_pages(pages, document_id=name), warnings

    def hannoree_draft(install: HannoreeInstall, images: list[Path], folder: Path, name: str,
                       count_bars: bool, timeout: float) -> tuple[Any, list[str], list]:
        """The draft, the warnings, and the pages read (with their staves and bars)."""
        need_page_reader()
        read, warnings = read_with_hannoree_pages(install, images, folder, timeout=timeout,
                                                  count_bars=count_bars)
        kept = [page.musicxml for page in read if page.musicxml is not None]
        if not kept:
            raise RecognizerError("HanNoReE found nothing written on these pages")
        pages = [load_musicxml(page, document_id=name) for page in kept]
        return join_pages(pages, document_id=name), warnings, read

    def second_opinion_of(recognizer: str, install, images: list[Path], folder: Path,
                          name: str, score, repair_bars: bool,
                          timeout: float) -> tuple[Any, dict[str, Any]]:
        """The same pages read by a second recogniser, compared bar by bar with the draft.

        Returns the draft and the comparison. A HanNoReE draft compared with
        copisteria's takes copisteria's key signatures first, system by
        system, and is spelled again from them: on handwritten parts its own
        were seldom right.
        """
        if recognizer == "copista":
            # HanNoReE reads a part staff by staff; copisteria reads it best as a part too
            second, warnings = copista_draft(install, images, folder, f"{name}-second",
                                             True, timeout)
            label = "copisteria"
        else:
            second, warnings, _ = hannoree_draft(install, images, folder, f"{name}-second",
                                                 False, timeout)
            label = "HanNoReE"
        second = repair_draft(second, [])[0] if repair_bars else writable(second)
        keys: list[dict[str, int]] = []
        if recognizer == "copista":
            score, keys = take_key_signatures(score, second)
        kept = workspace.generated_dir / f"{name}.second-{recognizer}.musicxml"
        opinion: dict[str, Any] = {"recognizer": label,
                                   **compare_drafts(score, second).as_dict()}
        if keys:
            opinion["key_signatures_taken"] = {
                "systems": keys[:LISTED],
                "note": "these systems of the draft take copisteria's key signature, and "
                        "their notes are spelled from it; a sharp or flat written on the "
                        "page is kept. Check the key on the page."}
        problem = write_draft(second, kept)
        if problem is None:
            opinion["draft_path"] = str(kept)
        if warnings:
            opinion["warnings"] = warnings
        return score, opinion

    def second_install(recognizer: str | None, first: str):
        if recognizer is None:
            return None
        if recognizer not in SECOND_OPINIONS:
            raise ValueError(f"second_opinion is one of {', '.join(SECOND_OPINIONS)}")
        if recognizer == first:
            raise ValueError("a second opinion comes from the other recogniser, not "
                             f"{first} again")
        install = find_copista() if recognizer == "copista" else find_hannoree()
        if install is None:
            raise RecognizerError(COPISTA_HINT if recognizer == "copista" else HANNOREE_HINT)
        return install

    def read_with_hannoree(install: HannoreeInstall, path: Path, name: str,
                           wanted: list[int] | None, check_bars: bool, repair_bars: bool,
                           timeout: float, second: str | None) -> dict[str, Any]:
        need_page_reader()
        other = second_install(second, "hannoree")
        numbers = wanted or list(range(1, _page_count(path) + 1))
        opinion: dict[str, Any] | None = None
        with scratch_folder("hannoree-") as scratch:
            folder = Path(scratch)
            images = page_images(path, numbers, folder / "pages")
            score, warnings, read = hannoree_draft(install, images, folder / "out", name,
                                                   check_bars, timeout)
            kept = workspace.generated_dir / f"{name}.hannoree.musicxml"
            problem = write_draft(writable(score), kept)
            pages_read = [(number, page) for number, page in zip(numbers, read, strict=True)
                          if page.musicxml is not None]
            counts = ([list(page.bars or ()) for _, page in pages_read]
                      if check_bars else None)
            score, repairs = repaired(name, score, counts, systems=True,
                                      repair_bars=repair_bars, suffix="hannoree")
            if other is not None:
                score, opinion = second_opinion_of(second or "", other, images,
                                                   folder / "second", name, score,
                                                   repair_bars, timeout)
        entry = import_draft(name, score)
        if problem is None:
            entry["draft_path"] = str(kept)
        else:
            entry["draft_problem"] = problem
        if repairs:
            entry["bar_repair"] = repairs
        keys = key_doubts(score)
        if keys:
            entry["key_changes"] = keys
        if check_bars:
            drafted = printed_bars(score)
            report = []
            for index, (number, page) in enumerate(pages_read):
                systems = drafted[index] if index < len(drafted) else []
                report.append({"page": number,
                               **compare_bar_counts(systems, list(page.bars or ()))})
            entry["bar_check"] = {"checked": True,
                                  "agrees": all(page["agrees"] for page in report),
                                  "pages": report,
                                  "note": "a handwritten bar line is easily missed, so a "
                                          "page short of bars here is worth a look, not "
                                          "proof of a wrong draft"}
        result: dict[str, Any] = {"source_path": str(path), "recognizer": "HanNoReE",
                                  "hannoree": install.as_dict(), "documents": [entry],
                                  "licence": "HanNoReE's model is CC BY-NC-SA 4.0: "
                                             "non-commercial use only"}
        skipped = [number for number, page in zip(numbers, read, strict=True)
                   if page.musicxml is None]
        if skipped:
            result["pages_without_music"] = skipped
        if opinion is not None:
            result["second_opinion"] = opinion
        if warnings:
            result["warnings"] = warnings
        return result

    def read_with_copista(install: CopistaInstall, path: Path, name: str,
                          wanted: list[int] | None, part: bool, check_bars: bool,
                          repair_bars: bool, timeout: float,
                          second: str | None) -> dict[str, Any]:
        other = second_install(second, "copista")
        numbers = wanted or list(range(1, _page_count(path) + 1))
        opinion: dict[str, Any] | None = None
        with scratch_folder("copista-") as scratch:
            folder = Path(scratch)
            images = page_images(path, numbers, folder / "pages")
            score, warnings = copista_draft(install, images, folder / "out", name, part,
                                            timeout)
            counts, failures, unchecked = copista_counts(path, numbers, part, check_bars)
            kept = workspace.generated_dir / f"{name}.copista.musicxml"
            problem = write_draft(writable(score), kept)
            score, repairs = repaired(name, score, counts, systems=False,
                                      repair_bars=repair_bars, suffix="copista")
            if other is not None:
                score, opinion = second_opinion_of(second or "", other, images,
                                                   folder / "second", name, score,
                                                   repair_bars, timeout)
        entry = import_draft(name, score)
        if problem is None:
            entry["draft_path"] = str(kept)
        else:
            entry["draft_problem"] = problem
        if repairs:
            entry["bar_repair"] = repairs
        keys = key_doubts(score)
        if keys:
            entry["key_changes"] = keys
        if unchecked is not None:
            entry["bar_check"] = unchecked
        elif counts is not None:
            drafted = [sum(systems) for systems in printed_bars(score)]
            report = []
            for index, number in enumerate(numbers):
                if number in failures:
                    report.append({"page": number, "agrees": False,
                                   "reason": failures[number]})
                    continue
                bars = drafted[index] if index < len(drafted) else 0
                report.append({"page": number, **compare_page_bars(bars, counts[index])})
            entry["bar_check"] = {"checked": True,
                                  "agrees": all(page["agrees"] for page in report),
                                  "pages": report}
        result: dict[str, Any] = {"source_path": str(path), "recognizer": "copisteria",
                                  "copisteria": install.as_dict(), "part": part,
                                  "documents": [entry]}
        if opinion is not None:
            result["second_opinion"] = opinion
        if warnings:
            result["warnings"] = warnings
        return result

    @mcp.tool(title="Recognise a score's pages with Audiveris, copisteria or HanNoReE",
              annotations=WRITE)
    async def recognize_score_pages(
        source: str,
        document_id: str | None = None,
        pages: list[int] | None = None,
        recognizer: str = "auto",
        part: bool = False,
        check_bars: bool = True,
        repair_bars: bool = True,
        second_opinion: str | None = None,
        timeout_seconds: float = 900.0,
        replace_existing: bool = False,
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        """Draft a canonical document from a PDF or page images with a recogniser.

        ``recognizer`` is ``audiveris`` (clean **printed** scores only: it does
        not read handwriting or straighten a photograph), ``copista``
        (copisteria, which reads handwritten parts as well as print),
        ``hannoree`` (HanNoReE, the most accurate on a **handwritten part**;
        its model is for non-commercial use only), or ``auto``: copisteria
        when it is installed, else Audiveris. With ``part`` copisteria reads
        every staff as a system of its own, as in a part; without it a
        handwritten clef or slur between two staves can join them into one
        system. HanNoReE always reads a part, one staff at a time: the page
        reader finds and straightens every staff, and a staff of music paper
        with nothing written on it is left out rather than read as bars of
        rest.

        ``second_opinion`` (``copista`` or ``hannoree``, the one not drafting)
        reads the same pages with the other recogniser and compares the two
        drafts bar by bar, by their notes' letters, octaves and durations.
        ``second_opinion.read_again`` lists the bars the two read differently
        and ``only_in_this_draft`` the bars the second has nothing for: check
        those against the page first. Bars both read alike are very likely
        right, though not certain - two recognisers can share a misreading.
        ``accidentals_differ`` lists bars whose notes agree but whose sharps
        and flats do not, and ``rests_differ`` bars that differ only in rests.
        A HanNoReE draft with copisteria's second opinion takes copisteria's
        key signature system by system and is spelled again from it, keeping
        the accidentals written on the page (``key_signatures_taken``):
        measured on handwritten parts, HanNoReE's key signatures were seldom
        right and copisteria's mostly were.

        A handwritten draft's ``key_changes`` lists where the recogniser read
        a different key signature from one staff to the next. Both
        recognisers misread handwritten key signatures often, and every sharp
        and flat of a draft follows the signature it read, so check the key
        and the accidentals there.

        The draft is imported like any MusicXML and, with ``check_bars``, the
        page's bar lines are measured and compared with the draft: Audiveris's
        bars system by system, copisteria's (which does not mark its systems)
        page by page, for a part; HanNoReE's staff by staff. A missed or
        invented bar shows up before a note is checked. Treat the result as a draft and read it against the
        page with ``render_score_staff``, as a transcription made by hand.

        With ``repair_bars`` the draft is mended before it is imported, and only
        where one reading fits. A voice that holds more than its bar is tried
        with each single change a recogniser's usual misreadings suggest - an
        augmentation dot it invented, three notes that are a triplet, a rest
        too many, a note repeating its neighbour, a gap, a note one beam or
        flag short - and changed only if exactly one reading fills the bar; a
        reading that halves a note is listed with the bar, not made. A lone
        untyped or whole rest becomes the bar's rest. A bar that
        holds less is listed, not filled: it usually lacks a symbol the
        recogniser missed, and the rhythm cannot say where. Nor is a bar changed
        when two readings fit, or when most bars of its system hold one other
        length (then the time signature is in doubt, not the notes). With
        ``check_bars``, a stretch whose bar count disagrees with the page's bar
        lines (a system; a page of a part read by copisteria) is divided again
        where the cuts fall between notes and give exactly the page's bars of
        the time signature: a bar holding two is split, two short bars making
        one are joined. Every change is a doubt in ``bar_repair`` (bar, voice,
        what was assumed), with the counts repaired, re-barred and still wrong
        and the full list in ``report_path``; ``draft_path`` keeps the draft as
        read and ``repaired_draft_path`` the draft as mended. Invisible filler
        rests a recogniser writes are always left out: they hold no music.

        ``pages`` limits recognition to those pages (1-based). The recogniser
        must be installed: ``AUDIVERIS_EXECUTABLE`` names Audiveris,
        ``COPISTERIA_HOME`` and ``COPISTERIA_PYTHON`` copisteria,
        ``HANNOREE_HOME`` (``HANNOREE_PYTHON``, ``HANNOREE_WEIGHTS``) HanNoReE,
        when they are not in their usual places.
        """
        path = settings.resolve_allowed_path(source, must_exist=True)
        if pages and any(page < 1 for page in pages):
            raise ValueError("pages are numbered from 1")
        if not 10 <= timeout_seconds <= 7200:
            raise ValueError("timeout_seconds must be between 10 and 7200")
        if recognizer not in RECOGNIZERS:
            raise ValueError(f"recognizer is one of {', '.join(RECOGNIZERS)}")
        if second_opinion is not None and second_opinion not in SECOND_OPINIONS:
            raise ValueError(f"second_opinion is one of {', '.join(SECOND_OPINIONS)}")
        reader = find_hannoree() if recognizer == "hannoree" else None
        if recognizer == "hannoree" and reader is None:
            raise RecognizerError(HANNOREE_HINT)
        install = find_copista() if recognizer in ("auto", "copista") else None
        if recognizer == "copista" and install is None:
            raise RecognizerError(COPISTA_HINT)
        name = document_id or _document_id(path)
        if workspace.json_path(name).exists() and not replace_existing:
            raise ValueError(f"document {name!r} exists; pass replace_existing=true "
                             "or another document_id")
        wanted_pages = sorted(set(pages)) if pages else None
        if reader is not None:
            return await keep_alive(
                ctx, asyncio.to_thread(read_with_hannoree, reader, path, name, wanted_pages,
                                       check_bars, repair_bars, timeout_seconds,
                                       second_opinion),
                "HanNoReE is reading the pages")
        if install is not None:
            return await keep_alive(
                ctx, asyncio.to_thread(read_with_copista, install, path, name, wanted_pages,
                                       part, check_bars, repair_bars, timeout_seconds,
                                       second_opinion),
                "copisteria is reading the pages")
        if second_opinion is not None:
            raise ValueError("a second opinion compares copisteria and HanNoReE; Audiveris "
                             "drafts alone (pass recognizer=copista or hannoree)")
        command = find_audiveris()
        if command is None:
            raise RecognizerError(INSTALL_HINT if recognizer == "audiveris"
                                  else f"No recogniser is installed. {INSTALL_HINT} "
                                       f"{COPISTA_HINT}")

        def run() -> dict[str, Any]:
            wanted = sorted(set(pages)) if pages else None
            # the scratch folder is in the workspace, where a sandboxed
            # Audiveris can be granted it; the host's /tmp it never sees
            scratch_root = settings.workspace_dir / "recognition"
            scratch_root.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix="audiveris-", dir=scratch_root) as scratch:
                written = run_audiveris(command, path, Path(scratch), pages=wanted,
                                        timeout=timeout_seconds)
                identifiers = ([name] if len(written) == 1
                               else [f"{name}-{number}" for number in range(1, len(written) + 1)])
                taken = [identifier for identifier in identifiers
                         if workspace.json_path(identifier).exists()]
                if taken and not replace_existing:
                    raise ValueError(f"document(s) {', '.join(taken)} exist; pass "
                                     "replace_existing=true or another document_id")
                drafts = []
                for identifier, draft in zip(identifiers, written, strict=True):
                    kept = workspace.generated_dir / f"{identifier}.audiveris{draft.suffix}"
                    shutil.copyfile(draft, kept)
                    drafts.append(kept)
            measured_pages: list[int] | None = None
            reason = ""
            if check_bars:
                from .omr import omr_available

                ready, reason = omr_available()
                measured_pages = pages_with_staves(path, wanted) if ready else None
            counts: dict[int, list[int]] = {}
            if repair_bars and measured_pages:
                found, _ = page_counts(path, measured_pages)
                counts = dict(zip(measured_pages, found, strict=True))
            documents = []
            used = 0
            for identifier, kept in zip(identifiers, drafts, strict=True):
                score = load_musicxml(kept, document_id=identifier)
                # each movement continues on the pages after the last one's
                own = (measured_pages[used:used + len(printed_bars(score))]
                       if measured_pages is not None else [])
                used += len(own)
                score, repairs = repaired(
                    identifier, score, [counts[number] for number in own] if counts else None,
                    systems=True, repair_bars=repair_bars, suffix="audiveris")
                entry = import_draft(identifier, score)
                entry["draft_path"] = str(kept)
                if repairs:
                    entry["bar_repair"] = repairs
                if check_bars and measured_pages is None:
                    entry["bar_check"] = {"checked": False, "reason": reason}
                elif check_bars:
                    entry["bar_check"] = check_against_page(score, path, own)
                documents.append(entry)
            return {"source_path": str(path), "recognizer": "Audiveris",
                    "documents": documents}

        return await keep_alive(ctx, asyncio.to_thread(run), "Audiveris is reading the pages")
