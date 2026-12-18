"""Measurement of a printed page, for a client that can see it.

These tools do not recognize notation. They measure the page - where the staves
are, where they drift to, where the bar lines fall, and what pitch a notehead at
each position would be in a given clef - and hand the numbers back with the ink
coverage that produced them. Durations, accidentals, voices, beams and
articulation stay with the client, which can look at the page; the server's job
is to remove the one judgement a reader cannot make reliably by eye, which is
counting ledger lines a thousand times.

Two measurements here exist because their absence produces errors that are
invisible in the result:

* a staff is found on the whole page, never inside the crop being read;
* a staff's drift across the page is measured and applied, because a printed
  staff is not straight and a note near a margin otherwise reads as its
  neighbour.
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Any

from ..config import Settings
from .common import READ_ONLY, WRITE

logger = logging.getLogger("MuseScoreMCP.omr")

MAX_READERS = 8


def omr_available() -> tuple[bool, str]:
    """Whether the page-measuring tools can run here, and why not if they cannot."""
    try:
        import numpy  # noqa: F401
    except ImportError:
        return False, "numpy is not installed"
    from ..omr.raster import available

    tools = available()
    if not tools["pdftoppm"]:
        return False, "pdftoppm (poppler-utils) is not on the path"
    return True, ""


def setup_omr_tools(mcp: Any, settings: Settings) -> None:
    ready, reason = omr_available()
    if not ready:
        logger.info("page measurement tools not registered: %s", reason)
        return

    import numpy as np

    from ..omr.annotate import BAR_COLOUR, annotate, draw_text, write_png
    from ..omr.pitch import CLEF_TOP_LINE
    from ..omr.printed import follow_lines as follow_printed_lines
    from ..omr.reader import Onset, PageReader, enlarge, enlarged, enlargement
    from ..omr.repeats import REPORTED
    from ..omr.wedge import direction as wedge_direction

    readers: dict[tuple[str, int, int, int, int, int], PageReader] = {}
    # The tools are plain functions, which the SDK runs in worker threads so
    # that rendering a page does not stall the server; the cache is shared.
    readers_lock = threading.Lock()
    cache_dir = settings.workspace_dir / "omr-cache"

    def reader(source: str, page: int, probe_dpi: int, read_dpi: int) -> PageReader:
        path = settings.resolve_allowed_path(Path(source), must_exist=True)
        # the file's size and time are in the key: a page exported again over
        # the same name is a new page, not the one measured before
        stat = path.stat()
        key = (str(path), stat.st_mtime_ns, stat.st_size, int(page), int(probe_dpi),
               int(read_dpi))
        with readers_lock:
            return _cached(key, path, page, probe_dpi, read_dpi)

    def _cached(key, path, page, probe_dpi, read_dpi) -> PageReader:
        if key not in readers:
            if len(readers) >= MAX_READERS:
                readers.pop(next(iter(readers)))
            readers[key] = PageReader(path, page, probe_dpi=probe_dpi,
                                      read_dpi=read_dpi, cache_dir=cache_dir)
        return readers[key]

    def check_clef(clef: str) -> str:
        if clef not in CLEF_TOP_LINE:
            raise ValueError(
                f"unknown clef {clef!r}; try one of {sorted(CLEF_TOP_LINE)}"
            )
        return clef

    def check_span(from_x: float, to_x: float) -> tuple[float, float]:
        if not 0.0 <= from_x < to_x <= 1.0:
            raise ValueError("from_x and to_x are fractions of the page width, "
                             "with from_x < to_x")
        return from_x, to_x

    def check_band(top: float, bottom: float) -> tuple[float, float]:
        if not 0.0 <= top < bottom <= 1.0:
            raise ValueError("top and bottom are fractions of the page "
                             "height, with top < bottom")
        return top, bottom

    @mcp.tool(title="Measure a page of a printed score", annotations=READ_ONLY)
    def measure_score_page(
        source: str,
        page: int = 1,
        bars: int | None = None,
        probe_dpi: int = 300,
    ) -> dict[str, Any]:
        """Find the staves, their drift and the bar lines on one printed page.

        ``source`` is a PDF or a page image inside an allowed root. ``bars``, if
        given, is how many bars the page engraves: the bar lines are then only
        reported as spans when a threshold returns exactly that many lines, which
        is the guard against placing bars on a page whose lines cannot be
        counted. Positions come back as fractions of the page, so they hold at
        any resolution.

        ``drift_steps`` is ``[a, b]``: the staff sits ``a + b * x`` diatonic
        steps away from the straight ruler at fraction ``x`` across the page.
        A value beyond about half a step means notes read against the page
        geometry alone would be named as their neighbours.

        A bar line with a repeat sign at it says so under ``repeat``: the side
        that repeats (``start`` after the line, ``end`` before it) and how sure
        the reading is. A copyist's repeat may have no dots, only the line's
        ends bent away from the staff; such a line counts as a bar line. A line
        with only one end bent and no dots is listed under ``bent_end``, not as
        a repeat: that is most often the pen's tail or a stroke of an
        accidental beside the line, and seldom a repeat - look at the page
        there only if the music suggests one.
        """
        if probe_dpi < 150 or probe_dpi > 600:
            raise ValueError("probe_dpi must be between 150 and 600")
        return reader(source, page, probe_dpi, 900).describe(bars=bars)

    @mcp.tool(title="Read the noteheads of one staff", annotations=READ_ONLY)
    def read_score_staff(
        source: str,
        page: int,
        staff_index: int,
        clef: str,
        from_x: float = 0.06,
        to_x: float = 0.98,
        above: int = 12,
        below: int = 12,
        read_dpi: int = 900,
        compass_low: str | None = None,
        compass_high: str | None = None,
        include_grace: bool = True,
        handwritten: bool = False,
        single_line: bool = False,
    ) -> dict[str, Any]:
        """Every notehead on one staff over one span of the page.

        Returns one entry per onset: where it sits across the page, the diatonic
        steps its heads occupy, the pitch each of those would be in ``clef``,
        and how full the notehead-sized box was at each - the confidence. Heads
        struck together come back in one entry, which is the point: two heads a
        third apart are one blob of ink, and reporting their midpoint as a
        single note is the classic way to lose a double stop.

        Nothing here reads duration, accidentals or voices. A pitch is the
        *position*: what the key signature and the printed accidentals do to it
        is for the client to read off the page.

        ``above``/``below`` are in diatonic steps beyond the staff - room for
        ledger notes without pulling in the neighbouring staff. ``compass_low``
        and ``compass_high`` (as ``"g3"``, ``"e7"``) drop ink outside the part's
        written range, which is what a slice of the staff above looks like.

        ``handwritten`` adds ``handwritten_candidates``: on a part written by
        hand, where the engraved-head reader finds nothing, the places the ink
        is thicker than the pen, each with its pitch, whether it is hollow and
        which way a stem leaves it. These are candidates - flags, rests and the
        clef make some of them - for checking against ``render_score_staff``
        with ``follow_lines``. A candidate with a stem is the likeliest head.
        """
        check_clef(clef)
        left, right = check_span(from_x, to_x)
        if read_dpi < 300 or read_dpi > 1600:
            raise ValueError("read_dpi must be between 300 and 1600")
        if (compass_low is None) != (compass_high is None):
            raise ValueError("give both compass_low and compass_high, or neither")
        page_reader = reader(source, page, 300, read_dpi)
        compass = ((compass_low, compass_high)
                   if compass_low and compass_high else None)
        found = page_reader.read(staff_index, clef=clef, left=left, right=right,
                                 above=above, below=below, compass=compass,
                                 single_line=single_line)
        result: dict[str, Any] = {
            "source": str(page_reader.source.path),
            "page": page,
            "staff_index": staff_index,
            "clef": clef,
            "span": [left, right],
            "read_dpi": read_dpi,
            "drift_steps": [round(value, 3)
                            for value in page_reader.drift(staff_index)],
            "onsets": [onset.as_dict() for onset in found],
            "reads": (
                "positions and ink coverage only - duration, accidentals, "
                "voices and articulation are for the client to read"
            ),
        }
        if handwritten:
            result["handwritten_candidates"] = page_reader.handwritten(
                staff_index, clef=clef, left=left, right=right, above=above,
                below=below, compass=compass)
        if include_grace:
            small = page_reader.small_heads(staff_index, clef=clef, left=left,
                                            right=right, above=above, below=below)
            result["grace_onsets"] = [onset.as_dict() for onset in small]
        return result

    @mcp.tool(title="Render a ruled crop of one staff", annotations=WRITE)
    def render_score_staff(
        source: str,
        page: int,
        staff_index: int,
        clef: str,
        from_x: float = 0.06,
        to_x: float = 0.98,
        above: int = 12,
        below: int = 12,
        render_dpi: int = 600,
        label_heads: bool = True,
        output_path: str | None = None,
        follow_lines: bool = False,
        handwritten: bool = False,
    ) -> dict[str, Any]:
        """Write a PNG of one staff, ruled and named at every diatonic step.

        This is the artefact that makes a reading checkable by eye: a notehead
        matched to a labelled guide is a judgement that is hard to get wrong,
        where counting ledger lines is not. With ``label_heads`` the heads the
        measurement found are named where they sit, so the client can see at a
        glance which ones it agrees with.

        ``follow_lines`` draws each guide through the five lines printed in
        that column rather than straight across: for a handwritten part, or a
        page photographed with a curl, where the straight ruler is a step out
        at one end. The reply says how many columns were ruled that way.

        With ``handwritten`` the heads named are the candidates for a part
        written by hand (see ``read_score_staff``), not the engraved reader's.

        Bar lines are drawn where they were found on this staff, each marked
        with the number of the bar it begins, counting from the system's first
        bar as 1. ``repeat_signs`` lists the repeat signs seen at them in the
        span - dots, or a copyist's bar line whose ends bend away from the
        staff - with the side that repeats and how sure the reading is; a line
        with only one end bent is not listed.

        A crop about a third of a page wide at 600 dpi is the useful limit for
        one image; beyond that the labels crowd each other.
        """
        check_clef(clef)
        left, right = check_span(from_x, to_x)
        if render_dpi < 200 or render_dpi > 1600:
            raise ValueError("render_dpi must be between 200 and 1600")
        page_reader = reader(source, page, 300, 900)
        crop = page_reader.crop(staff_index, left, right, above=above,
                                below=below, dpi=render_dpi, straight=True)
        # a photograph keeps the camera's pixels whatever dpi is asked: its
        # crop is enlarged until a staff space measures what print would
        native = crop.staff.spacing
        crop = enlarged(crop, render_dpi)
        if not label_heads:
            found = []
        elif handwritten:
            found = [Onset(x=head["x"], steps=(head["step"],), pitches=(head["pitch"],),
                           fills=(head["solid"],))
                     for head in page_reader.handwritten(staff_index, clef=clef, left=left,
                                                         right=right, above=above,
                                                         below=below)]
        else:
            found = page_reader.read(staff_index, clef=clef, left=left, right=right,
                                     above=above, below=below, dpi=render_dpi)
        lines = page_reader.staff_barlines(staff_index)
        if lines and not page_reader.last_bar_open(staff_index):
            lines = lines[:-1]          # the line that ends the system begins no bar
        bars = {number: (x, x) for number, x in enumerate(lines, start=2)
                if left <= x <= right}
        followed = (follow_printed_lines(crop.raster.pixels, crop.staff)
                    if follow_lines else None)
        canvas = annotate(crop, clef, above=above, below=below,
                          onsets=found, bars=bars, follow=followed)
        if output_path:
            target = settings.resolve_allowed_path(Path(output_path),
                                                   create_parent=True)
        else:
            folder = settings.workspace_dir / "omr"
            folder.mkdir(parents=True, exist_ok=True)
            target = folder / (
                f"{Path(page_reader.source.path).stem}-p{page}"
                f"-s{staff_index}-{left:.3f}-{right:.3f}.png"
            )
        write_png(target, canvas)
        return {
            "path": str(target),
            "pixels": [int(canvas.shape[1]), int(canvas.shape[0])],
            "staff_index": staff_index,
            "clef": clef,
            "span": [left, right],
            "render_dpi": render_dpi,
            "labelled_onsets": len(found),
            "bar_marks": sorted(bars),
            "repeat_signs": [sign for sign in page_reader.repeat_signs(
                                 staff_index, least=REPORTED)
                             if left <= sign["x"] <= right],
            **({"enlarged": round(crop.staff.spacing / native, 2),
                "native_staff_space_pixels": round(native, 1)}
               if crop.staff.spacing > native * 1.01 else {}),
            **({"followed_columns": followed.columns if followed else 0,
                "ruled_by": "printed lines" if followed else "page fit "
                            "(no column showed five clean lines)"}
               if follow_lines else {}),
        }

    @mcp.tool(title="Measure the page reader against a corrected score",
              annotations=READ_ONLY)
    def evaluate_score_reading(
        source: str,
        corrected_path: str,
        staff: str = "1",
        clef: str = "treble",
        pages: list[int] | None = None,
        handwritten: bool = False,
        single_line: bool = True,
        stems_only: bool = True,
        read_dpi: int = 600,
        list_disagreements: bool = False,
    ) -> dict[str, Any]:
        """How many of the notes of a corrected part the page reader finds on its page.

        ``source`` is the page the part was read from; ``corrected_path`` the
        ``.mscz`` the musician corrected, and ``staff`` the staff in it (a
        number from 1 or a part name). Every staff of every page is read the
        way ``read_score_staff`` reads it - or, with ``handwritten``, as its
        candidate heads - and aligned on its own against the part's written
        notes, so it is found wherever it is in the file: a written-out
        repeat or a cut does not matter.

        Returns per page and in total: ``recall`` (the share of the part's
        notes some head named at the right step), ``precision`` (the share of
        the heads read that named a note), and ``step_out`` (heads aligned to a
        note and a step off it). This is the measure of the reader on this
        kind of page and this copyist's hand - and the number to watch when
        the reader changes.

        With ``list_disagreements`` the file need not be corrected yet: every
        head aligned to a note on another step is listed with the note's bar,
        beat and written pitch, the step the head names and where it is on the
        page. Proof-reading a transcription before handing it over, these are
        the notes to look at again - the reader is usually right about filled
        heads, and a transcriber's eye is likelier to be a step out on a
        hollow head or a note inside the staff.
        """
        from ..omr.evaluate import disagreements, evaluate, file_notes, read_page
        from ..score.mscore_file import ScoreFile

        check_clef(clef)
        if read_dpi < 300 or read_dpi > 1200:
            raise ValueError("read_dpi must be between 300 and 1200")
        corrected = settings.resolve_allowed_path(Path(corrected_path), must_exist=True)
        with ScoreFile.open(corrected) as score_file:
            info = score_file.staff(staff)
            truth, where = file_notes(score_file, info)
        first = reader(source, 1, 300, read_dpi)
        count = first.source.page_count()
        numbers = pages or list(range(1, count + 1))
        per_page = []
        all_staves: list[list[str]] = []
        heads_at: list[list[dict[str, Any]]] = []      # where each head read is
        for number in numbers:
            reading = read_page(reader(source, number, 300, read_dpi), number, clef=clef,
                                handwritten=handwritten, stems_only=stems_only,
                                single_line=single_line, read_dpi=read_dpi)
            per_page.append({"page": number, **evaluate(truth, reading.staves).as_dict()})
            all_staves += reading.staves
            heads_at += reading.heads
        evaluation = evaluate(truth, all_staves)
        reply: dict[str, Any] = {
            "source": str(first.source.path), "corrected": str(corrected),
            "staff": info.name, "mode": "handwritten" if handwritten else "printed",
            "total": evaluation.as_dict(), "pages": per_page}
        if list_disagreements:
            reply["disagreements"] = disagreements(evaluation, truth, where,
                                                   all_staves, heads_at)
        return reply

    @mcp.tool(title="Which way a hairpin opens", annotations=READ_ONLY)
    def measure_score_hairpin(
        source: str,
        page: int,
        top: float,
        bottom: float,
        from_x: float,
        to_x: float,
        read_dpi: int = 600,
        bands: int = 3,
    ) -> dict[str, Any]:
        """Whether the ink in one band of the page opens right, left or neither.

        A crescendo and a diminuendo are the same shape reversed, and at the
        size an orchestral score is printed the eye reads one for the other
        about as often as not. Unlike a wrong pitch or a wrong duration, a
        hairpin the wrong way round passes every check a score can make on
        itself, so nothing downstream will ever complain about it.

        What separates them is where the ink is *tall*: the two lines diverge
        towards the open end, so the vertical spread of the ink grows in that
        direction. The spreads come back with the answer, which is what makes
        it checkable rather than merely asserted.

        Hand it a band you already believe holds a hairpin - the gap below its
        own staff (``gaps`` from ``measure_score_page``), between two bar lines
        (``bars`` from the same call). A slur, a bracket or a piece of a beam
        measures the same way and will be reported as a direction too;
        ``"unclear"`` is what comes back when the two ends are alike, which is
        the honest answer for a band that holds neither.
        """
        first, last = check_band(top, bottom)
        left, right = check_span(from_x, to_x)
        if read_dpi < 150 or read_dpi > 1600:
            raise ValueError("read_dpi must be between 150 and 1600")
        page_reader = reader(source, page, 300, read_dpi)
        band = page_reader.band(first, last, left, right, dpi=read_dpi)
        result = wedge_direction(band.pixels, bands=bands).as_dict()
        result.update({
            "source": str(page_reader.source.path),
            "page": page,
            "band": [first, last],
            "span": [left, right],
            "read_dpi": read_dpi,
        })
        return result

    @mcp.tool(title="Render any band of a printed page", annotations=WRITE)
    def render_score_band(
        source: str,
        page: int,
        top: float,
        bottom: float,
        from_x: float = 0.0,
        to_x: float = 1.0,
        render_dpi: int = 600,
        bars: int | None = None,
        first_bar: int = 1,
        output_path: str | None = None,
    ) -> dict[str, Any]:
        """Write a PNG of one horizontal band of the page, ruled by bar.

        The counterpart to ``render_score_staff``, which can only be given a
        five-line staff. Everything else a page prints lives between the
        staves: a one-line percussion staff - which the staff finder never
        returns, so a percussion part read by staff index comes back empty
        rather than missing - the dynamics and hairpins under a staff, the
        words over the system.

        With ``bars`` given - how many bars the page engraves - each bar line
        is drawn into the crop and numbered from ``first_bar``, so reading
        which bar a mark belongs to is reading a number rather than counting
        lines and hoping. That is the mistake this exists to prevent: a mark
        placed one bar out is invisible in the file and wrong on the page.
        """
        first, last = check_band(top, bottom)
        left, right = check_span(from_x, to_x)
        if render_dpi < 150 or render_dpi > 1600:
            raise ValueError("render_dpi must be between 150 and 1600")
        page_reader = reader(source, page, 300, 900)
        band = page_reader.band(first, last, left, right, dpi=render_dpi)
        # the page's staff space in this band's pixels says whether it is a
        # photograph that needs enlarging, as in render_score_staff
        native = page_reader.staff_space(band)
        factor = enlargement(native, render_dpi)
        grey = enlarge(band.pixels, factor) if factor > 1.0 else band.pixels
        canvas = np.stack([grey, grey, grey], axis=-1)
        height, width = grey.shape
        spans = page_reader.bar_spans(count=bars)
        marks: dict[int, float] = {}
        for index, (start, _stop) in enumerate(spans):
            column = int((start - left) / (right - left) * width)
            if not 0 <= column < width:
                continue
            marks[first_bar + index] = round(start, 5)
            canvas[:, column : column + 2] = BAR_COLOUR
            label = str(first_bar + index)
            draw_text(canvas, label, min(column + 4, width - 40), 2,
                      BAR_COLOUR, scale=3)
            draw_text(canvas, label, min(column + 4, width - 40),
                      max(0, height - 24), BAR_COLOUR, scale=3)
        if output_path:
            target = settings.resolve_allowed_path(Path(output_path),
                                                   create_parent=True)
        else:
            folder = settings.workspace_dir / "omr"
            folder.mkdir(parents=True, exist_ok=True)
            target = folder / (
                f"{Path(page_reader.source.path).stem}-p{page}"
                f"-band-{first:.3f}-{last:.3f}.png"
            )
        write_png(target, canvas)
        return {
            "path": str(target),
            "pixels": [int(canvas.shape[1]), int(canvas.shape[0])],
            "page": page,
            "band": [first, last],
            "span": [left, right],
            "render_dpi": render_dpi,
            **({"enlarged": round(factor, 2),
                "native_staff_space_pixels": round(native, 1)} if factor > 1.0 else {}),
            "bar_marks": {str(number): start
                          for number, start in sorted(marks.items())},
        }
