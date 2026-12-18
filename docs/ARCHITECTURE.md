# Architecture

## Components

MuseScore Scribe MCP is split into the layers below.

### MCP server

`server.py` creates an MCP Python SDK v2 `MCPServer`, registers tools, resources, and prompts, and runs over standard input/output. An MCP client is responsible for starting the process.

The server never writes protocol messages to standard error. Logging uses standard error so MCP framing on standard output remains intact.

Every tool is registered through `wrap_tool_registration` (`src/tools/common.py`),
which does two things the SDK leaves to the caller. It hands the server's own
errors - `MuseScoreMCPError`, invalid input, a missing file - to the client as
`ToolError`, the one kind SDK 2.3 passes on with its message; anything else is a
crash and stays on the server. And it publishes a description for every
parameter: the SDK builds the input schema from the signature and does not read
the docstring, so the descriptions are kept in one table
(`src/tools/parameters.py`, with per-tool overrides where a name means something
else) and attached as `Annotated[..., Field(description=...)]`.
`tests/test_server_registration.py` fails if a parameter has none.

`src/diagnostics.py` is the setup report behind `check_musescore_setup` and
`scripts/doctor.py`: each check says what it found and, when it fails, what to
do in words a musician can follow. Long MuseScore runs report progress
(`keep_alive` in `src/tools/common.py`) every few seconds when the client asks
for it, and the page tools are plain functions the SDK runs in worker threads,
so reading a page never stalls the server.

`src/score/compare.py` compares two versions of a score, both read through
MuseScore so its own rewriting is not a difference. Bars are aligned by
content before they are compared, notes are paired by where they start and
then by content, and each difference gets a kind; runs of one kind are
reported together. `file_tools.mark_notes` paints the differing notes in a
copy of the `.mscz`, and `file_tools.scale_tempo` makes the practice copy that
`tempo_factor` exports.

`docs/TOOLS.md` and the README's tool table are generated from the running
server by `scripts/generate_tool_reference.py`; `tests/test_tool_reference.py`
fails when either is out of date. `get_transcription_method`
(`src/tools/method.py`) serves `docs/TRANSCRIBING.md`, `OMR.md`, `NOTATION.md`
and the instrument workflows a section at a time, so a client that only reaches
the server over MCP still has the method.

### Canonical score workspace

`src/score/workspace.py` stores:

- one canonical JSON file per score;
- one generated MusicXML file per canonical revision;
- render intermediates and outputs;
- revision checkpoints;
- an append-only JSONL recovery/history journal;
- an active-document marker.

A `ScoreSpec` is independent of MuseScore cursor state. Every event is addressed by part ID, printed measure number, local staff, voice, and rational offset.

`ScorePatch` operations are applied to a deep copy, validated, serialized to both JSON and MusicXML staging files, and then committed with replacement writes. A revision mismatch rejects the patch before mutation.

### MusicXML interchange and fidelity path

`src/score/musicxml.py` converts the canonical model to MusicXML 4.0. `src/score/musicxml_import.py` imports score-partwise MusicXML and guarded MXL archives into canonical state. MXL import enforces archive path and uncompressed-size limits, and XML entity declarations are rejected. `roundtrip_musicxml` provides event-structure diagnostics after serialization and parsing.

The renderer can call a local MuseScore executable for headless export. The QML bridge can also open and export the generated MusicXML in the GUI process.

Several things about the way MuseScore reads MusicXML are not in the
specification and are worth knowing before writing any of them. Two of them are
about MusicXML itself rather than MuseScore, and neither shows in the file
itself: they show only when what MuseScore draws is compared with what the file
says.

**Beams are all or nothing.** A file with any `<beam>` in it is taken as fully
beamed: MuseScore stops grouping the notes itself and draws every note without
a beam with a flag - in every part, not only the one the beams were written in.
Writing beams for a handful of notes therefore un-beams the whole score, which
also makes bars wider and can push a system onto another page. Either write
beams for every beamable note or write none and let MuseScore group them.
`src/score/beams.py` writes them all: quavers group by the half measure,
shorter notes by the crotchet, a beam runs over a rest shorter than a quaver
and stops at a longer one, and a tuplet or a run of grace notes is a group of
its own. The validator reports a mixture as `PARTIAL_BEAMS`, counting only
notes that share a group with a neighbour - a note alone in its group is drawn
with a flag, which is correct, and a check that could not tell the two apart
would fire on every score.

**Four checks compare a bar with something outside itself.** Everything the
validator does is internal - a bar that does not add up, a tie with one end, a
voice with a gap - and a transcription's real mistakes pass all of it: a bar
that is wrong but consistent adds up, validates and renders. The two modules
that see past that both work by comparison, along axes that cover each other's
blind spots. `src/score/desks.py` compares the staves of one bar with each
other, because an orchestral page marks its doubling staves alike; it cannot see
a mark the whole desk is missing, which is what a reader who misread a figure
once and copied it across the page produces. `src/score/figures.py` compares a
bar with every other bar in the score that shares its rhythm, because an
engraver marks a figure the same way each time it is printed; that is the axis
on which the whole-desk case is visible, and the bars a reader has already
corrected become evidence about the bars nobody has read. Both are advisory and
both report only absences - the direction a missed mark takes - and both compare
shape rather than pitch, because parts double at the octave and transposed and a
figure returns transposed and re-harmonised.

Both of those measure the score against *itself*, which leaves one case neither
can reach: a convention applied wrongly everywhere it applies. The majority then
agrees with itself and nothing is reported, however many bars are wrong.
`src/score/harmony.py` is the check that does not depend on the score's habits.
It works on the one fact about pitch that holds across an orchestral page -
a chord spells each letter once - so two spellings of one letter sounding at the
same instant are a contradiction whatever the rest of the file does. It is also
the only check that sees through a transposition, because it compares in concert
pitch: a horn line read a step out is a plausible line in a plausible key until
it is put beside the parts playing with it. Its limit is the mirror of the
others': it knows nothing about which chord is being played, so a wrong note
that spells a letter nobody else is sounding is invisible to it.

That last gap is what `src/score/reprises.py` closes. A piece states its music
more than once, and the two statements are the same notes; so a bar and its
restatement are two independent readings of one thing, and a disagreement means
one of them was read wrong. It is the only check of the four that can see a
note which is internally consistent, in tune with the chord around it, marked
like its neighbours, and simply not what the page says. Finding the restatement
is the whole difficulty, and rhythm finds it: bars pair when most of the
orchestra plays the same rhythm in both. Two filters keep a sequence and an
ostinato out - a restatement must already mostly agree, and it must not overlap
the music it repeats. Only the parts that actually play are counted towards that
agreement: most of an orchestra rests through most passages, and silence
matching silence would let any two bars whose accompaniment shares a rhythm pass
for a restatement.

**A shared desk is divided on the file, not on the model.** `src/score/divide.py`
takes a staff carrying two players - `Corno 1.2`, `Trombone 3 / Tuba` - and
writes the two staves that replace it. It reads the engraver's own vocabulary:
a chord of two notes is the pair divided, two voices are the pair divided, a
single note is a unison, a word hands the line to one of them until a chord or
an `a2` takes it back, and a voice of nothing but rests is that player tacet
whatever the words claim. Which player a word means is not in the file and is
given by the caller, since `1.` on two horns and `Tuba` on a mixed desk say the
same thing in different words.

Two marks on the page are read the same way. A bar printing one dynamic above
the staff and one below has written one for each player, and the file keeps that
side in `<direction>` - claimed only where both sides are used at two different
moments, since a desk's single dynamic goes wherever it fits. And a spanner is
kept only where both of its ends are: a slur or a hairpin running from a
two-voice bar into a chord bar is handed out by two rules at once and otherwise
leaves one player holding half of it.

It edits the MuseScore file directly, for the reason `scripts/splice_measures.py`
gives: a MusicXML round trip re-engraves the score. Three things in the file
follow from adding a staff and are wrong if left alone - a bracket is counted in
staves and silently shortens, `audiosettings.json` binds mixer tracks by part id
so renumbering parts swaps the instruments' sounds, and a copied part arrives
holding its original's MIDI channel and its element ids.

**A doubling keeps the sounding pitch and rewrites the spelling.**
`src/score/doubling.py` puts an existing line on a new staff for another
instrument. A MuseScore note carries its sounding pitch, its concert spelling in
`tpc` and its written spelling in `tpc2`, so a doubling leaves the first two
alone and shifts the third by the fifths in the new transposition; the key
signature moves with it, the clef becomes the new instrument's, and the explicit
accidentals are dropped because MuseScore recomputes them from the spelling and
the key. The invariant that has to hold on every note is that `pitch` minus the
chromatic transposition and the pitch class of `tpc2` describe the same note -
break it and MuseScore draws something rather than failing.

**A part is built by MuseScore, not assembled from the model.** A player's part
is not a one-staff score: the other staves become multi-bar rests, the
page turns move, the cues appear, and the whole thing carries the score's style
sheet. All of that lives in MuseScore's engraving, not in the canonical model, so
`src/score/exports.py` asks MuseScore for its own excerpts (`--score-parts`,
which returns one complete MuseScore file per instrument) instead of subsetting a
`ScoreSpec` and writing MusicXML. It is the same rule that governs
`scripts/splice_measures.py`: anything a reader will hold has to come out of the
file that was engraved, because a round trip loses the engraving.

**A word belongs to a part unless the file says it belongs to the system.**
A score prints a tempo or a character heading once, above the top staff, and
every player still needs it. MuseScore decides which of the two a `<direction>`
is from the file: `system="only-top"` becomes a system element and is copied
into every part it extracts, a plain `<words>` stays staff text in its own part.
`system="also-top"` - the value MusicXML provides for a word printed at the top
*and* over a lower staff, which is how a tall score prints a tempo twice - is
not implemented by MuseScore 4 and is read as plain staff text.
`scripts/verify_musescore_parts.py` checks a score against this: it has
MuseScore generate the parts, reads their text, and reports any word missing
from a part or leaked into another.

**A credit is placed by coordinate, so the coordinate must be the page's.** A
reader classifies a credit as the title by how near the top of the page it sits.
Coordinates measured on a default A4 page therefore lose the title of a score
that states a page of its own - and the parts inherit whatever it became. The
writer computes them from `score.layout`.

**A one-line percussion staff has one position.** The percussion catalog gives
each sound a MuseScore drumset line describing a five-line drum staff, and
MuseScore re-bases an imported drum line by how many lines the staff has, so
the display position that lands on the top line of five lands well above a
single line. The writer puts every sound of a one-line staff on the line, at
the position MuseScore reads as drum line 0 — which is E4, measured from the
drum line MuseScore stores and confirmed by where the ink lands. A round trip
does not settle it: a note written at some position comes back at that
position, which proves only that the file says what it was given.

**A chord's marks belong to the chord, not to each of its notes.** MusicXML
writes a chord as one `<note>` followed by its other notes carrying `<chord/>`,
and the marks split in two. A `<tied>` and an `<arpeggiate>` belong to each note
and go on all of them. Everything else - a slur, an articulation, an ornament, a
tuplet bracket, a fermata, a beam - belongs to the event. Written again on every
note of the chord it does not print twice: it creates that many spanners. A slur
on a three-note chord opens three slurs numbered 1 and closes three, the pairing
is by number, and the extra opens stay open for the rest of the part - after
which a reader that tracks slurs by number drops every later slur that reuses
it. Slurs written correctly then never reach the `.mscz`, and neither the file,
the validator nor a MusicXML-level comparison shows it: only counting `<slur>`
elements before and after a round trip through MuseScore does.

**Where a `<barline>` sits inside the measure decides what it is.** A barline
written after the notes is the measure's right barline whatever its `location`
attribute says, so a `location="left"` barline appended at the end is dropped.
The writer emits left barlines as the measure's first child and every other one
last.

**A last bar without a `<barline>` ends the score on a plain one.** MusicXML
takes a missing bar line for a regular one, and MuseScore writes it into the
`.mscz` as a plain `BarLine` that replaces the final bar line it would draw on
its own. `musicxml._closing_barlines` therefore gives each part's last measure a
`light-heavy` right barline, turning a regular or double one into it and leaving
an end repeat alone; `musicxml_import._without_closing_bar_line` drops that bar
line again on reading, so the model never stores it and a bar appended later
does not leave it stranded in the middle of the piece.

**A tempo mark beside its rehearsal box.** MuseScore prints a rehearsal mark
and a tempo mark on one beat one over the other. The writer moves a tempo mark
(or tempo words) that shares its beat with a rehearsal mark `BESIDE_THE_BOX`,
an eighth, later, and the importer moves it back, the same arrangement as the
final bar line: printed for the player, not kept in the model.

**A score of one part is named beside every system.** MuseScore's MusicXML
import writes `hideInstrumentNameIfOneInstrument` off, so a player's part comes
out with its instrument's long name before the first system and the short one
before the others. `renderer._export_sync` therefore passes a MusicXML of one
part (`credits.is_one_part_musicxml`) through a `.mscz` of its own and
`credits.name_the_part_at_the_top`: the names beside the systems are hidden and
the part's name goes at the top left of the title frame, as MuseScore heads an
extracted part. The same step turns multi-bar rests on (`createMultiMeasureRests`),
which the import leaves off, so a long rest prints as one bar with its count.
A MusicXML written back out is left alone, being for reading.

**A clef change is an `<attributes>` element wherever it happens.** `ClefSpec`
carries an `offset`, and a clef with one is written between the notes rather
than at the head of the measure. This matters because a part that climbs out of
its clef changes where the music leaves, which is usually mid-bar, and a clef
moved to the bar line prints the run that follows it a sixth out of place.

**A MuseScore MusicXML export is lossy in both directions.** It drops a left
barline at a measure start and some dynamics, and it renames a dashed line to a
bracket - so a comparison between a generated file and a MuseScore file must put
both through the same conversion (`compare_scores` does),
and anything that looks missing should be checked against the `.mscx` inside the
`.mscz` before it is believed. It also cannot hold a run of grace notes that
follows only a rest: MuseScore attaches such a run to a note, and one with no
note before it in the bar is dropped on import.

**MuseScore's import drops how a tuplet is printed.** `placement`, `bracket` and
`show-number` on `<tuplet type="start">` are written by MuseScore's own export
and read by nothing in its import (4.7.7): every tuplet arrives with its number
on the beam side and its bracket left to the engraver. The renderer therefore
converts a MusicXML file that states any of them to a `.mscz` first, writes
them into its `<Tuplet>` elements as `direction`, `bracketType` and
`numberType` (`src/score/tuplets.py`, a tuplet found by part, staff, bar and the
moment it starts), and exports what was asked for from that file - one more
MuseScore run, and only for a file that needs it. The frame round a word or a
rehearsal letter (`enclosure`) is dropped the same way and put back the same
way, as `frameType` (`src/score/frames.py`, a text found by its words and where
it stands).

**A file from an old MuseScore is opened anyway.** MuseScore 4 asks before
opening a file written by MuseScore 1 or 2, and on the command line it refuses
with exit code 40 unless `-f` is given. The renderer tries once without it and,
when a MuseScore file produced nothing, once more with it, and says so in the
reply (`forced`). Measured with MuseScore 4.7.7 on a file written by MuseScore
1.3; while the MuseScore window was open on the same machine, the forced run
was refused as well.

### Reading a printed page

Two packages serve a client that is transcribing from a PDF, and both stop short
of deciding what the notation is.

`src/omr` measures the page: staff geometry, each staff's drift across it,
printed bar-line spans, and the diatonic steps a notehead covers at each onset,
with the ink that says so. It rasterizes through poppler's `pdftoppm` and needs
`numpy`; where either is missing the tools that expose it are not registered
and the rest of the server is unaffected. `docs/OMR.md` explains what
each number means and why measuring is separated from recognizing.

`src/omr/printed.py` is the second reader, for a page that was photographed
rather than scanned. It rules a notehead by the five lines printed in the crop's
own margins instead of by the fitted staff, because the fit is one curve through
a whole system and is out by up to two diatonic steps at its ends. Where those
margins yield no staff it falls back on the fit, and every `Reading` says which
of the two ruled it: a page-ruled reading is `doubtful` however clean its
numbers, since its offset and its ledger count were both ruled by the same bad
line and agree with each other while being a third out.

Underneath both, the modules run in the order a page is read.
`binarize.py` decides ink locally (Sauvola's threshold, on integral images)
and measures the page's scale from its runs - line thickness, spacing, beam.
`staves.py` finds the staves on a profile levelled over a range of slopes.
`printed.follow_lines` follows each staff column by column and
`printed.straighten` resamples it so its lines run level; the readers
(`PageReader.read`, `small_heads`, `bar_lines`) all work on that straightened
crop, and `PageReader.bend` reports how far it had to straighten.
`barlines.py` finds the bar lines of one staff and grades each on named tests
(its *impacts*), so a doubtful line says why. `handwriting.py` lists candidate
heads on a handwritten part: ink thicker than the pen, with the stem that
leaves it. `recognizers.py` finds and runs two full recognisers, each as a
separate program and never imported: Audiveris (AGPL), and copisteria
(Apache-2.0, but it needs torch), which is run by its own Python through
`copista_runner.py` - a file that imports nothing from the server. It renders a
PDF's pages with poppler, joins copisteria's pages into one score, and compares
the bars of a draft with the bar lines on the page. `hannoree.py` does the same
for HanNoReE (CC BY-NC-SA 4.0), which reads one staff at a time: the page
reader cuts out each staff, and `hannoree_runner.py`, run by HanNoReE's own
Python, reads them. `vote.py` compares two drafts of the same pages bar by bar
for the second opinion. The tool around them is `src/tools/recognize.py`.

`src/score/notation.py` goes the other way: it parses a measure written as one
line of text into canonical `EventSpec` objects, so a client can write
`{3:2 e6:1/8 d6:1/8 e6:1/8} d6:1/8( c#6:1/8)` instead of nested event objects.
Every token carries its own duration as a fraction of a whole note, and the
part's written key is applied as the text is read. It is a notation for
*entering* a measure - nothing is stored in it, and `parse_measure_notation`
returns events that go through the same validation as any patch.
`docs/NOTATION.md` is the grammar. The notation also goes the other way:
`format_voice` writes events back as a line that parses to the same events, and
`score_notation` does it for a whole score, which is what `get_score_notation`
and `read_score_file_notation` return. Chord symbols are tokens in the same
line (`[Cm7]`), returned as `HarmonySpec`s beside the events.

### A score that already exists

The canonical document is where a score is *made*. Once a musician has opened
the result in MuseScore and corrected it, their `.mscz` is the score, and going
back through MusicXML would lose the corrections, the style sheet and the
extracted parts. `src/score/mscore_file.py` therefore reads and edits the
`.mscz` itself: it unpacks the score and every part, names staves by number or
part, counts **real** bars (the collapsed multi-bar-rest measures MuseScore
writes as a display cache are skipped, and dropped before an edit, with the
bar lines and other originals stored only in them moved to the bars they
belong to), and gives each note its sounding name (`pitch`, `tpc`) and its
written name (`tpc2`). `src/score/file_tools.py` holds the checks - one part in
several transpositions, accidentals cancelled across a bar line with nothing
printed - and the edits: courtesy accidentals in the score and its part,
rehearsal letters linked into parts that lack them, a key signature taken off a
staff, and new staves spliced into the score with its title, letters, voltas
and repeats kept on its first staff. `src/tools/score_files.py` exposes them.
Each edit is staged, opened with MuseScore before it is reported, and refuses
to overwrite a source that was saved again while the edit ran.

### Which MuseScore

`src/musescore_versions.py` finds every MuseScore installed - names on the
`PATH`, every MuseScore-looking program in each `PATH` folder, the platform's
install locations - asks each for its version (cached by size and modification
time), and chooses the newest MuseScore 4 at or above the bridge's minimum.
`MuseScoreRenderer.find_executable` uses that choice unless
`MUSESCORE_EXECUTABLE` names one or `MUSESCORE_MCP_DISCOVER` is off. Versions
are `verified` (measured for the release), `verified_here` (passed
`scripts/check_musescore_update.py` on this machine), `untested`, or `too_old`.

### MuseScore QML bridge

`musescore-mcp-websocket.qml` runs inside MuseScore Studio and exposes a localhost WebSocket request/response protocol.

The bridge provides:

- status and capability discovery;
- open/save/export/close operations;
- structured inspection of an open score;
- live core-notation editing;
- native instrument replacement;
- low-level absolute note/rest insertion.

Every write requires an idempotency key and is wrapped in a MuseScore undo command. The bridge caches recent write responses so reconnecting after a lost reply does not repeat the mutation.

## Live and adaptive synchronization

`adaptive` performs a canonical preflight. It selects direct synchronization only when the requested range contains no deferred notation; otherwise it selects fidelity before opening the session. The legacy `live` mode is an alias for `direct`.


The initial live sync generates a structural MusicXML scaffold containing the requested parts, staves, transpositions, measures, and empty rests. The plugin opens that scaffold once and binds the visible score to a canonical document ID and revision.

The server then sends idempotent chunks for short measure ranges. The QML bridge clears the selected range for the selected global staves and inserts the core event subset at absolute physical measure and rational offset addresses.

After a canonical patch, the server computes its affected measure range. When a live session for the same document exists, only that range is refreshed.

## Fidelity synchronization

Fidelity sync writes the complete current MusicXML and asks the bridge to open it. This is a document replacement operation, not an incremental advanced-notation patch. It should be used after validation or at review milestones.

## Instrument replacement

Canonical replacement is implemented in `src/score/transposition.py`. It computes a written interval from the old and new written-to-sounding transpositions and applies that interval to pitches, written key signatures, and optionally harmony symbols when sounding pitch must be preserved. Existing mid-score instrument changes can be preserved or intentionally replaced. Range validation can target absolute, standard, or comfortable tiers and supports report/fail/suggest/explicit-auto-octave policies.

If a matching live session is bound, the server also calls the QML bridge's native `replaceInstrument` action using the target MuseScore instrument ID. The canonical representation remains authoritative and reports range issues and sounding-pitch mismatches.

## Trust boundaries

- MCP client to Python server: local stdio.
- Python server to QML plugin: localhost WebSocket.
- Python server to filesystem: allow-listed roots only.
- Python server to MuseScore executable: optional local subprocess for export.

No network service, account token, cloud storage, or remote telemetry is required by this repository.
