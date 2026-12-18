#!/usr/bin/env python3
"""MuseScore Scribe MCP server entry point."""

from __future__ import annotations

import json
import logging
import sys

from mcp.server import MCPServer

from src.client import MuseScoreClient
from src.config import Settings
from src.instruments import PartTemplate, search_instrument_profiles
from src.models import ScorePatch, ScoreSpec
from src.score.renderer import MuseScoreRenderer
from src.score.workspace import ScoreWorkspace
from src.tools import (
    setup_connection_tools,
    setup_document_tools,
    setup_engraved_tools,
    setup_export_tools,
    setup_inspection_tools,
    setup_instrument_tools,
    setup_legacy_tools,
    setup_lifecycle_tools,
    setup_method_tools,
    setup_notation_tools,
    setup_omr_tools,
    setup_recognition_tools,
    setup_score_file_tools,
)
from src.tools.common import wrap_tool_registration

SERVER_VERSION = "1.0.0"

settings = Settings.from_env()
logging.basicConfig(
    level=getattr(logging, settings.log_level, logging.INFO),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    handlers=[logging.StreamHandler(sys.stderr)],
)
logger = logging.getLogger("MuseScoreMCP")

mcp = MCPServer(
    "MuseScore Scribe MCP",
    version=SERVER_VERSION,
    instructions=(
        "This server writes, reads, checks and exports music notation with "
        "MuseScore Studio. Read get_transcription_method before transcribing. "
        "A new score: initialize_score with every part and the key the music "
        "sounds in (pickup= for an upbeat), then enter_score_measures with one "
        "line of measure notation per bar, for example "
        "'{3:2 e6:1/8 d6:1/8 e6:1/8} d6:1/8( c#6:1/8)'. Durations are fractions "
        "of a whole note, and a bar that does not fill its measure is refused; "
        "the grammar is the musescore://notation/grammar resource. To show the "
        "work in an open MuseScore, call sync_score_to_musescore(mode='adaptive') "
        "while the plugin runs; mode='fidelity' imports the finished score with "
        "all its notation. An existing .mscz is read, compared and changed with "
        "the score-file tools, which keep its layout. replace_score_instrument "
        "moves a part to another instrument and transposes it. "
        "Reading a page: you read the music yourself, by looking at the page. "
        "measure_score_page, render_score_staff and read_score_staff help you "
        "check it: they find the staves and bar lines, count the bars, label "
        "every line and space with its note name and suggest where the "
        "noteheads are. They do not decide what a note is. recognize_score_pages "
        "makes a first draft with Audiveris (print) or copisteria (handwriting) "
        "when one is installed; check a draft like any transcription. Never "
        "invent what the page does not show: report it as a doubt."
    ),
)

wrap_tool_registration(mcp)

client = MuseScoreClient(settings)
workspace = ScoreWorkspace(settings)
renderer = MuseScoreRenderer(settings)

setup_connection_tools(mcp, client, settings)
setup_lifecycle_tools(mcp, client, settings)
setup_inspection_tools(mcp, client)
setup_instrument_tools(mcp)
setup_document_tools(mcp, workspace, renderer, client, settings)
setup_export_tools(mcp, workspace, renderer, settings)
setup_score_file_tools(mcp, workspace, renderer, settings)
setup_legacy_tools(mcp, client)
setup_notation_tools(mcp)
setup_method_tools(mcp)
setup_engraved_tools(mcp, workspace, settings)
setup_omr_tools(mcp, settings)
setup_recognition_tools(mcp, workspace, settings)


@mcp.resource("musescore://score/schema")
def score_schema_resource() -> str:
    """Canonical score, patch, and initializer JSON Schemas."""
    return json.dumps(
        {
            "score": ScoreSpec.model_json_schema(),
            "patch": ScorePatch.model_json_schema(),
            "part_template": PartTemplate.model_json_schema(),
        },
        ensure_ascii=False,
        indent=2,
    )


@mcp.resource("musescore://workflow/pdf-transcription")
def pdf_transcription_workflow() -> str:
    """Recommended workflow for a scanned part, chamber score, or full score."""
    return """# PDF-to-MuseScore workflow

## Measure the page before reading it

0. Call measure_score_page for each page. It reports the staves, the bar lines,
   and each staff's `drift_steps` - how far the printed staff runs from a
   straight ruler. Two numbers there decide how much care the page needs:
   * a drift beyond about half a step means notes near that margin will be read
     as their neighbours unless every reading goes through read_score_staff,
     which applies the drift;
   * `bars` coming back empty means no ink threshold gave one bar line per bar
     boundary, so this page's bars cannot be placed - look at it before
     transcribing anything from it.
   Compare `staves` with the number the page prints. A short count is not
   harmless: the layout works by counting staves, so one missing staff places
   every instrument below it one staff high, which reads as music and is wrong.
   `gaps` are the bands between the staves - a one-line percussion staff, which
   the staff finder never returns, and every dynamic, hairpin and word live in
   one of them. render_score_band and measure_score_hairpin take a band, which
   is the only way any of that gets read.
1. Inspect every supplied PDF page. Record score order, instrument labels,
   transpositions, clefs, key signatures, meters, pickup measures, printed
   measure numbers, and system/page breaks. Do not infer obscured notation.
   render_score_staff writes a ruled crop with the pitch of every step named at
   the left edge; read rhythm, articulation and ornaments off that picture, one
   desk and a third of a page at a time.

## Read pitches against the measurement, not by eye

2. Call read_score_staff for the span you are about to enter. It returns one
   entry per onset with the diatonic steps its heads occupy and how full the
   notehead-sized box was at each - treat a fill below about 0.8 as a reading to
   check rather than to trust. Heads struck together arrive in one entry: that
   is the point, because two heads a third apart are one blob of ink and their
   midpoint is a note nobody plays.
3. The measurement reports positions. Apply the part's written key signature
   yourself, read printed accidentals off the picture, and remember that a
   pitch a semitone from where the harmony wants it is usually an accidental
   you have not read rather than a wrong position.
4. Check a doubtful reading against something independent before entering it:
   the same passage where the piece repeats it, the part that doubles it an
   octave away, or the chord the other staves spell at that beat. A reading
   that survives two of those is safe; one that survives none is a guess.

## Enter it

5. Search the instrument catalog and call initialize_score for common
   instruments, or create_score with an explicit ScoreSpec for custom setups.
6. Call get_score_schema once. Use rational whole-note offsets and durations.
7. Start sync_score_to_musescore(mode="adaptive") when the user wants visible
   live progress. MuseScore must be open and the QML bridge must be running.
8. Transcribe in small measure batches. For full scores, patch all parts for the
   same short measure range before advancing. Use expected_revision on every
   patch and keep explicit rests in active voices. Writing each bar as one line
   of measure notation and entering a page of them with enter_score_measures is
   quicker than building event objects and refuses a bar that does not add up
   before anything is written; musescore://notation/grammar is the grammar.
9. Enter the marks after the notes, and the spanners after the marks. Patching
   a measure's notes replaces its events, so a slur attached first is destroyed
   by the note pass that follows. Keep dynamics, hairpins and words in tables
   keyed by bar and part: a mark one bar out is one number to change, and a
   table can be reviewed against the page in a way scattered calls cannot.
   A dynamic printed between two staves belongs to the staff *above* it, and a
   hairpin's direction is a measurement - measure_score_hairpin reads it off the
   ink's spread, because at this size the eye can read a diminuendo as a
   crescendo and nothing downstream will ever complain.
10. Leave ornaments and ties to a second pass over music that is already right:
   a grace note is printed at two thirds size and read_score_staff reports those
   separately, and a tie can only be told from a slur by the pitches at either
   end of it being the same note. Count the beams on a grace note rather than
   assuming: two of them is a semiquaver, and a reader draws as many as the
   value says.
11. Validate drafts with strict_rhythm=false. Compare difficult passages by
    rendering short ranges. Finish with strict_rhythm=true, and read the
    warnings: PARTIAL_BEAMS and OPEN_TIE_DRAFT are warnings because the file is
    valid MusicXML and will still be drawn wrong.
12. **Render your own page and look at it.** Export a PDF, rasterise it and crop
    the staves that changed against the same bars of the print. A file can be
    right against the model, pass strict validation and round-trip cleanly, and
    still be drawn wrong - MuseScore's reading of MusicXML has behaviour the
    specification does not state, and nothing that inspects the file can see it.
    A part can sit several ledger lines off its own staff until somebody looks
    at a rendering of it.
13. For a score players will read from, run
    scripts/verify_musescore_parts.py: it has MuseScore extract the parts and
    reports any word missing from one or leaked in from another. A tempo
    heading is printed once in a score and belongs to every player, so it needs
    DirectionSpec.system="only-top" or it reaches one part and no other.
14. Use sync_score_to_musescore(mode="fidelity") after restarting the bridge if
    necessary. This final MusicXML path carries tuplets, grace notes, spanners,
    harmonies, text, layout, and other advanced notation.
15. Use replace_score_instrument(..., preserve="sounding_pitch") to replace and
    transpose a part. Review the returned playability report, then save/export.

docs/TRANSCRIBING.md is the long form of all of this, with the errors that do
not announce themselves; the MusicXML section of docs/ARCHITECTURE.md is what
MuseScore does that the specification does not say.
"""


@mcp.resource("musescore://notation/grammar")
def measure_notation_grammar() -> str:
    """The compact measure notation read by parse_measure_notation."""
    return """# Writing a measure as one line

    PITCHES:DURATION[FLAGS]   tokens separated by spaces

    {3:2 e6:1/8 d6:1/8 e6:1/8} d6:1/8( c#6:1/8)

Call parse_measure_notation(notation, key_fifths=..., staff=..., voice=...,
expected_duration=...) and patch the events it returns.

## PITCHES

    r               a rest
    d5              D in octave 5 (4 is the octave of middle C)
    d#5  e_5        sharp, flat
    d##5 e__5       double sharp, double flat
    fn4             natural, forced against the key
    c4,e4,g4        a chord: one event, several pitches
    c4,e4~          a chord that ties only its E, and moves the C
    c4+,e4          the arrival of such a tie
    x               an unpitched percussion note (the part's default sound)
    x@tambourine.hit  the same, naming a sound from the percussion catalog

## DURATION

A fraction of a whole note: 1/1, 1/2, 3/8, 1/4, 1/8, 3/16, 1/16, 1/32, 1/64.
Dots are written into the fraction, so the arithmetic is visible and a bar that
does not add up can be seen in the line. Inside a tuplet the fraction is the
written value and the sounding value is scaled for you.

## FLAGS (any number, any order, straight after the duration)

    >  accent          ^  marcato         !  staccato      _  tenuto
    ~  tie starts      +  tie ends        (  slur starts   )  slur ends
    F  fermata         T  trill           P  tremolo (3 strokes)
    H  natural harmonic                  v  up-bow          b  down-bow
    G  grace, slashed (acciaccatura)      g  grace, unslashed (appoggiatura)
    u  stem up         d  stem down       %  print the accidental anyway

An unknown flag is an error, not a shrug: a dropped flag is a mark that was on
the page and is not in the score.

## NOTEHEAD (optional, after the flags)

    e5:1/32H=open-diamond        a harmonic: circle above, hollow diamond head
    x@snare-drum.rim:1/8=circle-x

    PITCHES:DURATION[FLAGS][=HEAD]

The head is named in full - there are twenty of them in MusicXML and a flag
letter each would be unreadable: normal, x, circle-x, diamond, triangle,
inverted triangle, slash, slashed, back slashed, cross, square, circled, do,
re, mi, fa, so, la, ti, none. Write "open-" or "filled-" in front of any of
them to say whether it is filled in; unsaid leaves it to the reader, which
fills a head by duration - so a diamond on a demisemiquaver comes out solid
where an engraved harmonic is hollow.

## A tie on one note of a chord

    e4,c5~:3/8   f4,c5+:1/8

A tie written as a flag belongs to the whole event, which ties every note of a
chord. Written after a pitch it belongs to that pitch, which is how a chord
that holds one note and moves the others is notated. A tie that starts and
never arrives is an error in strict validation, not a curve drawn to nowhere.

## Tuplets and grace notes

    {3:2 d5:1/8 e5:1/8 f5:1/8}     three in the time of two
    {3:2u x:1/16 x:1/16 x:1/16}    the 3 printed above the notes ({3:2d ...} below):
                                   copy the side the page prints it on
    c#5:1/16G d5:1/4               the grace takes no time from the bar
    a4:1/64g( b4:1/64g d5:1/4)     a run slurred onto the note it leans on

## key_fifths is the part's written key, and it is not optional

MusicXML pitch is absolute: F with no alter is F natural however many sharps the
key has. Pass the number of sharps (positive) or flats (negative) the part
prints, or every unmarked F in a two-sharp part comes out a semitone flat - a
note that looks right on the page and is wrong in the playback. Transposing
instruments have their own key.

## Two voices on one staff

Call once per voice with voice=1, voice=2 and concatenate the event lists; each
voice starts its own clock at the beginning of the measure. Voices are 1-4.
"""


@mcp.resource("musescore://instruments/catalog")
def instrument_catalog_resource() -> str:
    """Compact built-in instrument catalog used by high-level tools."""
    return json.dumps(
        [item.as_dict() for item in search_instrument_profiles("", limit=100)],
        ensure_ascii=False,
        indent=2,
    )


@mcp.prompt(title="Transcribe a PDF score into MuseScore")
def transcribe_pdf_score(
    document_id: str = "",
    live: bool = True,
    full_score: bool = False,
) -> str:
    """Generate a disciplined transcription prompt for Codex or Claude."""
    scope = "full score" if full_score else "score or instrumental part"
    state = (
        f"Continue canonical document {document_id}."
        if document_id
        else "Create a new canonical score document."
    )
    live_clause = (
        "Start or reuse adaptive synchronization so each committed batch appears in MuseScore when direct-safe, with fidelity selected for advanced notation."
        if live
        else "Keep MuseScore synchronization disabled until validation is complete."
    )
    return f"""{state}
Transcribe the supplied PDF {scope} visually and reproduce only notation that is
supported by the pages. First inventory every part, transposition, clef, meter,
key, pickup, and printed measure range. For a full score, create every part in
score order and work on a short common measure range across all systems before
advancing. {live_clause}

Use get_score_schema, then apply atomic replace_measure patches with the latest
expected_revision. Preserve written pitch spelling and include explicit rests,
voices, chords, tuplets, grace notes, ties, slurs, articulations, ornaments,
dynamics, hairpins, text, rehearsal marks, tempo changes, octave lines,
harmonies, instrument changes, repeats, barlines, and layout breaks visible in
the source. Mark uncertain readings in canonical metadata rather than inventing
notes. Validate after every batch; finish with strict rhythm validation and a
fidelity synchronization. Use replace_score_instrument only when the requested
instrument change is explicit, normally preserving sounding pitch.
"""


@mcp.prompt(title="Replace and transpose a score instrument")
def replace_instrument_prompt(
    document_id: str,
    part_id: str,
    target_instrument: str,
) -> str:
    """Generate a prompt for safe instrument replacement and range review."""
    return f"""In canonical document {document_id}, replace part {part_id} with
{target_instrument}. Resolve the target through the instrument catalog. Preserve
sounding pitch, update written pitches, key signatures, clefs, playback metadata,
and the live MuseScore part when a matching live session exists. Report the written transposition interval, any sounding-pitch mismatches, and every note outside the target instrument's selected written or sounding range tier. Use range_policy="report" unless the user explicitly requests another policy; never select auto_octave implicitly.
"""


def main() -> None:
    logger.info("Starting MuseScore Scribe MCP %s", SERVER_VERSION)
    logger.info("Workspace: %s", settings.workspace_dir)
    mcp.run()


if __name__ == "__main__":
    main()
