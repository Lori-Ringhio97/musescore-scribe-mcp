# Measuring a printed page

This server does not recognize notation. It measures the page and hands the
numbers to a client that can see it, and the division between those two jobs is
deliberate:

* **Measured here.** Where the five staff lines are, how far each staff drifts
  across the page, where the bar lines fall, which diatonic steps carry a
  notehead at each onset, how much ink says so, and - separately - which of
  those heads are printed small.
* **Left to the client.** What a note *is*: its duration, its accidental, its
  voice, whether that curve is a tie or a slur, whether that group is a triplet.

Everything on the first list is arithmetic a reader cannot do reliably by eye at
a thousand notes a page. Everything on the second is a judgement a reader makes
better than a threshold. The tools are `measure_score_page`,
`read_score_staff`, `render_score_staff`, `render_score_band`,
`measure_score_hairpin` and `evaluate_score_reading`; the package behind them
is `src/omr`, and it works on its own if you would rather script it.

They need `numpy` and poppler's `pdftoppm`. Without either, the server starts
and registers everything else, and those six tools do not appear.

The one exception to "measured, not recognised" is optional:
`recognize_score_pages` runs a recogniser the user has installed - **Audiveris**
for a clean printed score, **copisteria** for a handwritten part as well,
**HanNoReE** for a handwritten part - for a first draft, and checks that draft against the page (see "A first draft from a
recogniser" below).

## Why the measurement exists

Each of the failures below is invisible in the result: the bar still adds up,
the note still sits on a step, and the reading is still wrong.

### The printed staff is not straight

Page geometry gives one row per staff line for the whole width of the page. A
printed staff does not hold to that. Even on a good scan of a well engraved
score, a staff's lines can drift by up to **two diatonic steps** between the left
margin and the right, and by different amounts for each staff on the page - a
staff can be a step and a half out at one margin and half a step out the other
way at the other.

More than a step of that and every note in that part of the page reads as its
neighbour. It is the quietest error in the whole job: a wrong duration will not
fill the bar and a wrong accidental will fight the harmony, but a note a step
out fills the bar, sits on a step, and is often still in the chord.

`measure_score_page` reports `drift_steps` as `[a, b]`, so the offset at
fraction `x` across the page is `a + b * x`. `read_score_staff` applies it. The
line is fitted over several windows across the page and only on whichever of
them agree, because a single window can be measured wrongly: under a bar thick
with beams the same five rows shifted by one line fit just as evenly as the
right ones, and choosing wrongly there moves the ruler a whole step - worse than
not correcting it at all.

### Two heads a third apart are one blob of ink

Growing a blob and taking its centre - the obvious way to find a notehead - is
wrong for chords. Two heads a third apart touch, so the blob is two spaces tall
and its centre is the pitch between them, a note nobody plays; and a blob any
taller than that gets discarded, so a chord of a fourth vanishes.

So the head is solved for instead of grown. A box the size of a notehead is slid
over the ink, which says how full the staff is at every step, and then the set of
steps that best explains that profile is searched for. The rule that makes the
answer unique is engraving practice: **heads struck together sit at least two
steps apart**, because an engraver prints a second side by side rather than
stacked. Without it a solid blob three steps tall has two readings - one head in
the middle, or two at the ends - and no profile can choose between them.

`read_score_staff` therefore returns one entry per onset, with every step that
entry covers. A two-pitch entry is a double stop, not two guesses.

### A minim is a ring

A half or whole note is drawn as a ring, so a box laid over its middle is half
empty and the head barely registers. Left unhandled, that excuses every
sustained note on the page from being read at all - which is most of the inner
parts of an orchestral score.

The white inside a head is a small pocket, short both across and down. The white
of a staff space is a space tall and the whole system wide, and the gap between
two beams is thin but runs the length of the beam. Filling only the pockets that
are short both ways closes heads and leaves the rest of the page alone.

### A handwritten staff is followed, not fitted

The fit above is one gentle curve per staff. A part written by hand on staff
paper and photographed with a phone bends more than that, and differently in
every system: the fitted ruler can be a whole step out at one end of a system
and right at the other. `render_score_staff(follow_lines=true)` rules the crop
by the staff's own lines instead: every slice three spacings wide finds its
five lines (`src/omr/printed.py`, `follow_lines`), slices where a stem or a
slur hides a line are skipped, and the columns between are interpolated, so
every guide runs through the printed lines beside the head it names. The ink
threshold is measured on the crop, because staff paper is printed grey and is
lighter still at one edge of a photograph. The reply says how many slices were
ruled.

The readers now do the same before they measure anything: every staff is
followed and **straightened** - each column resampled so its five lines run
level - and the heads and bar lines are read on the straightened crop. On a
page bent like a photograph (the benchmark below) this is the difference
between reading every note and reading under half of them; on a flat page it
changes nothing. `measure_score_page` reports each staff's `bend_steps`, how
far its lines stray from a straight line, so a page that needs looking at says
so.

A pen head is a slanted dab or a dot, not an engraved oval, and the engraved-
head reader finds none on a handwritten part. `read_score_staff(handwritten=
true)` looks instead for the one thing a pen head shares with a printed one:
**the ink is thicker than the pen**. Stems, flags, rests, slurs, numbers and
the clef are all strokes one pen-width across; a head is where the ink pools.
What comes back are *candidates*, each with whether it is hollow, which way a
stem leaves it, and whether a flag or a beam leaves the stem's free end. A
copyist's stem often stops short of its head and leans, so a stem is followed
along its lean and looked for ending near the head rather than running into
it; a stem is a pen stroke, thin along its length, where a pile of chord heads
is a head wide; and a stem carries its heads at one end, so the pool at its
other end - where a flag leaves it - is dropped, while two heads at the same
end are a chord and both stay. A copyist's hollow head is a loop that often
does not close, so its gap is closed before the pocket is filled. The square a
sharp's or a natural's strokes close is thicker than the pen as well, and
reads as a head; it is dropped by its uprights, which stand on both sides of
it and run on past it - a sharp's both ways, a natural's left one up and right
one down - where a head has one stem, on one side, running one way. A bar line
beside a head runs both ways too, but crosses the whole staff, and an
accidental's stroke is shorter. A key signature written in very
tall strokes, longer than the staff is high, is still read as heads; where a
page suspect falls on the first note after a change of key,
`check_score_reading_risks` says the head may be one of its signs.

How well the candidates do depends on the hand. In general they find most
filled heads and are least sure of hollow and slanted heads: a hollow head is
a loop that sits off its step, and a slanted dab can be measured a step out,
so read those by eye. A head's row is the median of the rows of its thick ink.
The mean was pulled towards the thickening where a slanted head meets its
stem; the median, measured against the mean, the midpoint of the head's
height and its widest row, reads the most heads at their step and the fewest
a step out. To see how the candidates fare on one copyist's hand,
correct a page or two of that part and run `evaluate_score_reading` with
`handwritten=true` on them (see "Measuring the reader" below).

A head's step can also be read again with the staff turned a little.
`PageReader.handwritten(vote=True)` reads each stretch of the staff unturned
and turned by ±0.3° and ±0.6°, keeps a head that most of the readings find,
takes the step most of them give, and marks it `doubtful` where they disagree.
On thirty public handwritten pages it found the same notes, read slightly
fewer false ones (precision 0.203 → 0.213), and the doubtful heads were wrong
27 times in 100 against 19 for the rest; it takes over twice as long, so it is
off by default. It does not change how hollow heads are read.

Bar lines on a handwritten staff are counted by
`PageReader.handwritten_bars`, which `check_score_bars_against_page` uses with
`handwritten=true`. A copyist's page offers three strokes that pass the
bar-line tests and are not bar lines:

* **a long stem**, which crosses the staff but stops short of an outer line
  beside a notehead. A candidate head with a stem stands within half its own
  width and half a space of the stroke. A copyist's bar line may stop short too,
  but nothing is written against it, so it is kept;
* **a sharp drawn as two upright strokes**, which the finder takes for a double
  bar. A double bar has only the staff lines between its strokes; a sharp has
  its crossbars there;
* **the end of the staff paper** after the copyist's last bar, ruled by the
  paper's own line with nothing written before it, or only a key or clef change
  standing just after a double bar.

These are set aside and listed with the reason. The count is right far more
often than a plain count of the lines, and no staff is counted worse. It still
misses a bar line too faint to find, so a system whose count disagrees with the
transcription is a place to look.

A whole note has no stem, and a candidate counts as a note only where a stem
leaves it: counting stemless candidates as well finds no more notes and
doubles the false ones, so it is not the default. A part that is mostly whole
and half notes under long rests is therefore the hardest to measure, and a
staff of three or four notes is too few for the alignment to tell a match
from chance.

A transcriber's eye tends to put a hollow head a step high (see
`docs/TRANSCRIBING.md`, "A part written by hand"). Lining the candidates up
with a finished transcription and listing where they differ by a step finds
few such errors, though, because the candidates are a step out on hollow heads
themselves about as often. Where the eye misread a filled head and a candidate
stands at the right pitch, the list does show it, among many more places to
look again - so it is a list to walk, not a correction. It cannot show a wrong
accidental, which a head's position does not carry.

Besides notes, the candidates hold flags, rests, accidentals and the clef, and
they miss a head the pen made too thin to hold the square. That is a list to
check, not a reading: read the notes by eye against
`render_score_staff(follow_lines=true, handwritten=true)`, which names every
candidate on the ruled crop and numbers the bars, and use the candidates to
catch the notes you passed over; see `docs/TRANSCRIBING.md`, "A part written
by hand".

### Pale staff paper

Staff paper is printed grey, and a photograph makes it lighter still at one
edge, so a single ink threshold keeps the pen and loses the lines. Before the
staves are looked for, the page is **levelled**: the paper's own brightness is
estimated block by block and every pixel divided by it, so ink is measured as
"darker than the paper here" rather than against one number for the whole page
(`flatten` and `faint_ink` in `src/omr/binarize.py`). Smoothing along the rows
first mends a line the scan broke into dots. A second mask keeps thin ridges,
ink darker than the paper just above and below it, which is what a staff line
is and a blot is not. The staves are searched in the ink mask and both of
these, and the findings are pooled. On thirty handwritten part pages from a
public dataset every annotated staff was found (before: 154 of 239), and no
page returned an implausible staff; on thirty printed pages every system was
found (before: 89 of 94, the misses short last systems), with the earlier
staves unchanged.

Following the lines falls back to the same levelled mask when fewer than half
of a staff's slices find five lines in the plain one, so a staff on pale paper
is straightened too.

## How the page is read

Each step below follows a method published by the open-source readers - the
Audiveris handbook, the descriptions of oemer, homr and MuseScore's own import
work, and the papers they cite - and was written here from the description,
not from their code.

1. **Ink is decided locally.** A photograph is darker at one edge than the
   other, and one threshold for the page either loses the pale edge or fills
   the dark one. Each pixel is compared with its neighbourhood (Sauvola's
   method, computed with integral images so it costs one pass), and kept only
   if it is also darker than the page's paper (`src/omr/binarize.py`).
2. **The page's scale comes from its runs.** The commonest black run down the
   page is the staff-line thickness; the commonest black-plus-white pair is the
   line spacing; a second peak in the black runs is a beam. Every size used
   afterwards - a head, a stem, a gap - is a multiple of these.
3. **Staves are found on a levelled profile, and checked strip by strip.**
   The page is cut into vertical strips, each strip's row profile is shifted
   for a range of slopes, and the slope whose summed profile is sharpest is
   kept, so a tilted page shows five clean peaks per staff instead of five
   smeared ones. That whole-page sum fails where the staff lines are pale,
   broken or bent, as on staff paper written by hand and photographed, so the
   staves are also looked for locally (`locate_staves` in
   `src/omr/staves.py`): line pixels are ink on a long horizontal run that is
   thin down the page; each strip four spaces wide gives its own line rows;
   five evenly spaced rows are a staff there; and staves are chained from strip
   to strip, so a bent staff is followed rather than fitted. A staff both
   methods agree on keeps the first method's geometry, so a printed page is
   measured as before; a staff only the strips see is added; and when the
   whole-page sum disagrees with the strips about the spacing, the strips are
   trusted. A staff must also be the page's size, between 0.7 and 1.4 of its
   spacing.
4. **Each staff is followed and straightened** (above), and its bend reported.
5. **Bar lines are graded, not thresholded.** On the straightened staff a
   column inked across at least three quarters of its height - counted along
   the stroke's own lean, since a pen line leans up to about eight degrees - is
   a candidate, and it is scored on what tells a bar line from a stem: it spans
   the staff, ending on the outer lines and not beyond; it is narrow, with
   paper on both sides once the staff lines are taken out; nothing rises from
   either end; and no head - the one mark thicker than the pen - sits against
   it. Each score is an *impact*; the grade is their geometric mean, cut down
   by any impact that failed outright, so a stem with its head beside it
   grades low even though it passes every other test. A line graded 0.5 or
   more is a bar line; one between 0.2 and 0.5 is reported for the client to
   look at. Two strokes closer than three quarters of a space are one double
   or heavy bar line, graded as one. A line that runs on to the next staff is
   `joined` - a score's bar lines cross the gap between the staves of a
   system; a stem does not. Strokes inside the system's header - the clef,
   key and time signature, found by the gap after them - are not candidates,
   and a repeat sign straight after the header `opens` the system and closes
   no bar. Where the staff runs on past its last line with music on it, that
   last bar is counted too: some editions close a system with the end of the
   staff.

   On clean print the count of each system is usually exact. On a
   handwritten part most bar lines are found, but a few strokes are taken for
   bar lines and a few bars are missed, so check the count against the page
   system by system.
6. **Repeat signs are looked for at every bar line** (`src/omr/repeats.py`).
   An engraver's repeat is two dots in the middle spaces, on the side that
   repeats. A copyist may draw it with no dots: the bar line is carried past
   the staff and both its ends bent away from it, like a `[` opening the
   passage and a `]` closing it. Those *wings* are found by casting straight
   rays from just past each end of the line, at 15 to 75 degrees from the
   upright to either side, and following them along the ink; a ray followed
   for a space or more, turned at least 20 degrees from the line's own lean,
   is a wing. A stem carried on past the staff stands upright and a beam lies
   flat, so neither is one. Dots are small filled marks within two spaces of
   the line, one above the middle line and one below. Only wings at both ends,
   bent to one side and each two spaces long or more, make a sure sign. The end
   of a slur, a pencil ring round a time signature or a hooked sign beside a
   bar line can follow a ray for a space or so, and a copyist's dots are too
   small to tell from a staccato, the end of a digit or what is left of a
   hollow head. Shorter wings, a wing and a dot, or the dots alone are reported
   as doubts. One wing alone is not reported as a repeat at all, only as a
   `bent_end` of the line: it is rarely a repeat, and far more often the tail
   of the pen bending as the line ends, a stroke of a sharp written just after
   the line, the first sharp of a key signature taken for a line, or the edge
   of the scanned paper. The wings rise beside the line's ends, where a stem has its
   head, so the bar-line grade takes a winged line for a stem; where a sure
   sign is found the line is graded again without that test, and counted.

   `check_score_reading_risks` holds the signs against the file. Each sign is
   placed at a bar by counting bar lines from the nearest notes aligned to the
   file, on its own staff or the next - an opening repeat often stands on a
   staff of long notes and rests that nothing was aligned on - and only notes
   that agree with each other about the bars between them vote, since a
   passage the music states twice aligns notes to the wrong statement. A
   copyist writes a run of silent bars as one bar holding a multi-bar rest, so
   a count that passes two or more bars of the file with no note in them may
   be several bars short: notes that reach the sign without passing such a run
   are asked first, and the others only when too few of those agree. Where
   none agree the sign is placed by counting every bar line from the start of
   the part and marked `rough`. The sure signs and the file's repeats are then
   paired in order, side by side, within two bars (six for a rough sign), and a
   sign left over is a repeat the transcription lacks. The finder sees about
   half of a copyist's repeats, so the other way round - a repeat of the file
   with no sign near it - is not reported: it is far more likely a repeat the
   finder missed than a repeat the transcription invented.

The tests include a **benchmark that bends the page**: MuseScore prints a score
of known notes, the print is bowed with a half sine across the page, tilted and
shaded towards one edge (the distortions of Dalitz et al., 2008), and the
readers must still find every staff, every note in order and every bar line
(`tests/test_omr_roundtrip.py`). Any change to `src/omr` is run against it.

## What the numbers mean

`read_score_staff` returns, per onset:

| field | meaning |
| --- | --- |
| `x` | where the onset sits across the page, as a fraction of its width |
| `steps` | the diatonic steps its heads occupy; 0 is the top line, positive downwards |
| `pitches` | what a head at each of those steps is in the clef you passed |
| `fills` | how full the notehead-sized box was at each step, 0 to 1 |
| `stem` | `up`, `down`, or `null` when no stem leaves the heads - a rest, an accidental, a dynamic, or a whole note |

On a part that plays one note at a time, pass `single_line=true`: ledger
lines, beams and stems beside a head make many of a single line's onsets
look like two-note chords, and keeping the fullest step of each is right.
With `single_line`, and keeping only the onsets with a `stem`, more of the
notes are found and far fewer of the onsets read are false. What is still read
and is not a note is mostly the ink of slurs, ties and text crossing the
staff; the onsets are a list to check, as on a handwritten part.

`fills` is the confidence. A solid head reads 0.9 to 1.0. A minim reads a little
lower because its ring is thin where the ellipse turns - about 0.8 after the
hole is closed. Below about 0.8, treat the reading as one to check rather than
one to trust: rests, dynamics, beams and the flag of a quaver all fill a
notehead-sized box somewhere.

A pitch is the **position**, not the sounding note. Apply the part's written key
signature yourself, and read printed accidentals off the picture: a reading a
semitone from where the harmony wants it is usually an accidental that has not
been read rather than a wrong position.

With `handwritten=true`, `handwritten_candidates` lists, per candidate:

| field | meaning |
| --- | --- |
| `x` | where the head sits across the page, as a fraction of its width |
| `pitch`, `step` | the step the head is read on, and that pitch in the clef you passed: off the staff the step its ledger strokes give, on it the step its centre falls on |
| `position` | where its centre falls, in steps before rounding; a value near .5 is between two |
| `ledgers`, `measured_step`, `measured_pitch` | off the staff only: how many ledger strokes were counted, and the step and pitch the centre alone would give. A copyist packs the strokes close and low and sets the head high, so off the staff the centre reads a step or a third low; where the two differ, count the strokes on the picture |
| `hollow` | the head has a closed pocket of paper in it - a half or whole note |
| `stem` | `up`, `down`, or `null` when no stem ends near it |
| `flag` | ink leaves the stem's free end - a flag or a beam: an eighth or shorter |
| `size`, `solid` | width and height in spaces, and the share of it that is ink |

`measure_score_page` returns, besides the staves and the bar lines:

| field | meaning |
| --- | --- |
| `staves[].bend_steps` | how far the staff's lines stray from a straight line, in steps |
| `staves[].bar_lines` | each bar line found on that staff alone: `x`, `kind` (single, double, heavy), `grade`, the `impacts` behind the grade, and `joined` or `opens` where they apply |
| `gaps` | the bands between the staves, and above the first and below the last |
| `system_right` | where the staff lines stop, as a fraction of the page width |
| `bars_closed_at_staff_end` | the last bar boundary is the end of the staff, not an inked line |

`gaps` exists because **everything a page prints that is not a five-line staff
lives in one of them**: a one-line percussion staff, which the staff finder
never returns; every dynamic and hairpin, which are printed below their own
staff; every word, which is printed above it. A client that can only ask for a
staff index is blind to all of it, and a percussion part read that way comes
back empty rather than missing — which is not an error anything downstream will
report. `render_score_band` and `measure_score_hairpin` take a band rather than
a staff, and that is what reads them.

## Measuring the reader

`evaluate_score_reading` reads every staff of a page the way `read_score_staff`
does - or, with `handwritten`, as its candidate heads - and lines the result up
with the written notes of a corrected `.mscz`: how many of the part's notes
some head named at the right step (`recall`), how many of the heads read are
notes (`precision`), and how many are a step out. Each staff is aligned on its
own (a local alignment), looked for first after the staff before it, because
music repeats itself and a reprise matches its first statement as well as its
own bars, and anywhere in the file only when it is not there - so a part whose
file writes out a repeat or makes a cut is still measured. Pitch is compared as
the written step, since an accidental is not on the head.

It is the measure any change to the reader is judged by, and it says how far
to trust the reader on one kind of page. Run it with the defaults (heads read
at 600 dpi, `single_line`, stemmed heads only) on a page or two you have
corrected, and the numbers are a fair guide to the rest of the same part.
Expect a clean scan of print to score best, a phone photograph less well, and
a handwritten part least.

With `list_disagreements` the same alignment proof-reads a transcription that
has not been corrected yet. Every head lined up with a note on another step is
listed with the note's bar and beat and the head's place on the page. It helps
most on print, where the reader is right about most heads, so a disagreement
there usually means a note to read again. On a handwritten part most of what
it lists is the reader's own error: slanted heads measured a step low, flags
and rests taken for heads, and `/.` bars that shift the alignment. The errors
a transcriber makes there are mostly of kinds it cannot see: a misread
accidental, a wrong pitch the reader shares, a missing word or dynamic, a
quarter read as an eighth. On a hand like that the list is a check that the
transcription and the page agree, not a search for its errors.

## Which way a hairpin opens

`measure_score_hairpin` answers one question about one band: does the ink open
to the right, to the left, or neither. It exists because the eye is bad at it —
at the size an orchestral score is printed, a crescendo and a diminuendo are two
thin lines a couple of millimetres apart — and because a hairpin the wrong way
round passes every check a score can make on itself. Nothing downstream will
ever complain about it.

What separates them is not the shape, which is the same shape reversed, but
where the ink is *tall*: the two lines diverge towards the open end. The
`spreads` come back with the answer — the vertical distance from topmost to
bottommost ink in each column band, left to right — so the reading can be
checked later against the numbers that produced it rather than taken on trust.

The measurement cannot tell a hairpin from a slur, a bracket or a piece of a
beam, all of which have ink in a band and a spread of their own. Hand it a band
you already believe holds one — the gap below its own staff, between two bar
lines — and read `"unclear"` as the honest answer for a band whose two ends are
alike, which is what everything that is not a hairpin looks like.

## The procedure that worked

1. `measure_score_page` for the page. Check the staff count against the score
   order, and check the bar spans came back at all.
2. `render_score_staff` desk by desk, about a third of a page at a time, and
   read rhythm, articulation and ornaments off the picture. The ruled steps are
   named, so a notehead is matched to a label rather than counted up from a
   line.
3. `read_score_staff` for the pitches of the span you are about to enter.
4. Check anything doubtful against something independent: the same passage
   where the piece repeats it, the part that doubles it an octave away, or the
   chord the other staves spell on that beat. A reading that survives two of
   those is safe. A tune entered a third out for a bar or two and right after
   them often marks where the drift crosses half a step; the later statements
   of the tune, or a part doubling it an octave away, settle it.
5. Enter it in small batches, with `expected_revision` on every patch.
6. Ornaments and ties in a second pass, over music that is already right.
   Grace notes come back from `read_score_staff` in `grace_onsets`, separately,
   because a grace note takes no time from its bar and mixing the two lists
   breaks the arithmetic that checks the bar adds up.

## A PDF that a notation program wrote

Before measuring anything, ask what the PDF is. One exported by MuseScore,
Dorico or another program with a SMuFL music font is not a picture: it names
each symbol and says where it stands. `read_engraved_pdf` reads those symbols,
so a notehead's line, an accidental or a tuplet's number is known rather than
recognised. Selecting a notehead as text in a PDF viewer is a quick way to
tell, and the tool refuses a scan and says so.

1. Call it with the PDF alone. It lists the staves of the systems - printed
   name, clef, key, bars, how many bars have two voices - and the `problems`:
   the places where a symbol fitted no note or a bar did not add up.
2. Call it again with `parts`: for each part of the new score, the staff it is
   read from and its instrument. A staff two players share is named twice, with
   `player` `upper` and `lower`. A player who changes instrument gets the bar
   and the new instrument in `changes`; the notes after it then sound at the
   new transposition.

Where the parts exist as PDFs of their own, prefer them to the full score: a
score is often printed at concert pitch, and a part has more room around each
mark. The full score is then a second reading to check the parts against.

Fingers printed over the notes are read too (upright small digits; a
tuplet's number is italic), each on the note it stands at.

What it cannot know: the sound of a percussion staff (name it with
`percussion_note`), and which player a single note on a shared staff is for.
The reader is `src/omr/engraved.py`; it needs MuPDF's `mutool`.

**A scan can carry a layer of text.** A PDF made from a scan may hold its
accents, fingerings, rehearsal numbers and words (`a2`, `div.`, `pizz.`) as text
over the picture. Render the page (`pdftoppm`, as the tools here do) and never
extract the embedded image: the image alone looks complete and has lost them.
Some pages of one file can have the layer and others not.

## A first draft from a recogniser

### Audiveris, for print

For a clean **printed** score of many pages - a part from a publisher, a
score from an archive - typing every note is the slow part, and a recogniser
that reads them does the typing. `recognize_score_pages` runs Audiveris (open
source, AGPL; installed by the user, run as a separate program and never
bundled), imports its MusicXML as a canonical document like any other, and
then checks it against the page: the bar lines on every staff are measured as
above and compared with the bars the draft puts in each system. A system the
draft missed or invented, or a bar it dropped, shows up there before a single
note is checked.

The draft is then a transcription like any other: read it against
`render_score_staff`, check the chords and the reprises, and correct it. Do not
use it for handwriting - Audiveris does not read it - or for a phone photograph
of a curled page, which it does not straighten.

`check_musescore_setup` says whether Audiveris was found. Set
`AUDIVERIS_EXECUTABLE` when it is installed somewhere unusual.

### copisteria, for a handwritten part too

[copisteria](https://github.com/kobimusic/copisteria) is KobiMusic's reader
(Apache-2.0; its models are called copista): a symbol detector and a learned
evidence model that read a page image into MusicXML. It reads handwriting as
well as print. `recognize_score_pages(recognizer="copista")` runs it - and
`recognizer="auto"`, the default, prefers it when it is installed. Like
Audiveris it is the user's install, run as a separate program by the Python it
is installed in (it needs torch); its code and weights are never copied into
this project.

With `part=true` every staff is read as a system of its own, as in a part. That
matters on a handwritten part: copisteria groups staves into systems by the
ink between them, and a clef or a slur drawn into the gap joins two staves
that are separate. A PDF is rendered by poppler first, because copisteria's own
PDF reading ignores a page's rotation and reads a scan stored sideways as an
empty page. The pages come back as one document, each starting a new page.

copisteria does not mark where its systems break, so for a part the bars are
checked page by page: the bars of the draft against the bars counted on every
staff. A draft whose bars do not add up - a misread rhythm - is first mended
where one reading fits (see "Bars that do not add up" below). What is still
wrong keeps it from becoming a document; the tool keeps the draft MusicXML and
lists the bars to correct.

On a handwritten part read with `part=true` it finds most of the notes, and
most of what it reads is right. How well depends on the hand, so measure it on
a page you have corrected, as in "Measuring the reader" above.

That is a draft to read, not a reading: where it and a reading by eye disagree
by a step, either can be the wrong one (see `docs/TRANSCRIBING.md`). A page
takes it about a minute on a CPU.

On print its commonest error is an **accidental the page does not print**. A
flat that belongs to one bar reappears in the bars after it, each of them
adding up and validating. So read every accidental of a draft against the
page, at the note where it starts: an accidental printed once lasts to its bar
line, and a draft that keeps it beyond has invented the rest.

To install it, see ["Optional: copisteria for handwritten
parts"](GUIDE.md#optional-copisteria-for-handwritten-parts) in the guide:
the repository cloned into the data folder as `copisteria`
(`~/.local/share/copisteria` on Linux, `~/Library/Application Support/copisteria`
on macOS, `%LOCALAPPDATA%\copisteria` on Windows), a virtual environment
inside it with torch and copisteria, and the weights downloaded into its
`models/` folder (read the model card for their licence). Elsewhere, set
`COPISTERIA_HOME` to it, and `COPISTERIA_PYTHON` if its Python is not `.venv`
inside it. `check_musescore_setup` says whether it was found.

### HanNoReE, for a handwritten part

[HanNoReE](https://github.com/OmniOMR/HanNoReE) is OmniOMR's recogniser of
handwritten notation. It reads the image of **one staff** into MusicXML, so
`recognize_score_pages(recognizer="hannoree")` lets the page reader do the
rest: the staves are found on the page, each is cut out straightened with three
staff spaces above and below it, and the staves read are joined into one part,
each starting a new system, so the draft's systems are the page's.

A staff with nothing written on it is left out. Music paper prints more staves
than a part fills, and a recogniser shown an empty staff reads bars of rest
into it; the test is the ink off the five lines, which on an empty staff is
almost nothing and on a staff with even a clef on it is several square staff
spaces. The tool reports how many staves it left out, and a page with nothing
written on it gives no music (`pages_without_music`). With `check_bars` the
bars of every staff read are counted on the page, as a handwritten part's are,
and compared staff by staff with the draft's systems; a pen's bar line is
easily missed, so a staff a bar short there is worth a look, not proof of a
wrong draft.

On handwritten parts it was the most accurate of the recognisers tried, by a
wide margin over copisteria in notes found, notes right and rhythm; on printed
pages copisteria stays the better one. On thirty handwritten pages of a public
benchmark its note F1 was 0.77, against 0.29 for copisteria reading a part; on
thirty printed pages copisteria's was 0.99 and HanNoReE's 0.94. Its weak
point is the key signature: on handwritten parts it often reads a wrong one,
and a different one from staff to staff, and every sharp and flat it writes
follows the signature it read. The reply's `key_changes` names the staves where
the key read changes; with copisteria's second opinion (below) the draft takes
copisteria's key signatures instead. Its model is released under **CC
BY-NC-SA 4.0, for non-commercial use only**: it is the user's install, run as a
separate program by its own Python, and never bundled with this project. To
install it, see ["Optional: HanNoReE for handwritten
parts"](GUIDE.md#optional-hannoree-for-handwritten-parts) in the guide.

### A second opinion

Two recognisers built differently rarely make the same mistake in the same
bar. `recognize_score_pages(..., second_opinion="copista")` (or `"hannoree"`)
reads the same pages a second time with the other recogniser and compares the
two drafts bar by bar, after aligning their bars, since one of them often
merges, splits or misses a bar the other reads. Two bars agree when their
notes do - each note's or chord's letters, octaves and duration, in order. The
draft is the first recogniser's; the reply sorts its bars into:

- `read_again`: the notes differ. Read these against the page first.
- `only_in_this_draft`: the second recogniser has no bar for it.
- `accidentals_differ`: the notes agree but their sharps or flats do not -
  usually a key signature one of them misread.
- `rests_differ`: only the rests differ, which are often written more than one
  correct way.
- the rest, counted in `agreed`.

Bars whose notes both recognisers read alike are rarely wrong, while where
they disagree either of them can be the wrong one. Sharps and flats are
different: where the notes agree and the accidentals do not, the cause is
usually a key signature HanNoReE misread. So a HanNoReE draft with copisteria's second opinion takes
copisteria's key signature system by system (the one copisteria reads on the
bars aligned with the system) and spells its notes again from it: a note that
took its sharp or flat from the key takes the new key's, and a sharp, flat or
natural written on the page is kept. The reply lists those systems in
`key_signatures_taken`. It costs the second recogniser's time.

### Bars that do not add up

A recogniser misreads rhythm far more often than pitch, and in a few typical
ways: an augmentation dot missed or invented, a note one beam or flag off,
three notes that are a triplet, a rest too many, a stray note repeating its
neighbour, a gap where it lost the time. A bar that holds more than its time
signature is refused as a document, so `recognize_score_pages` (with
`repair_bars`, the default) mends the draft before importing it, and only where
one reading fits:

- A voice that holds more than its bar is tried with each single such change,
  and changed only if exactly one reading fills the bar; when two fit, nothing
  is guessed.
- A reading that halves a note is listed, not made. Measured against corrected
  references, it filled the bar but moved the notes after it off their beats
  more often than it set them right.
- A bar that holds less is listed, not filled: it usually lacks a symbol the
  recogniser missed, and the rhythm alone cannot say where. An upbeat, a bar at
  a repeat or double bar line, and the first and last bar are not listed.
- A lone rest with no note type, or a whole rest, becomes the bar's rest.
- When most bars of a system hold one other length, the time signature is in
  doubt, not the notes, and none of those bars is changed.
- With `check_bars`, a stretch whose bar count disagrees with the page's bar
  lines (a system for Audiveris and HanNoReE; a page of a part read by
  copisteria) is divided again: a bar holding two whole bars is split, and two
  short bars making one are joined - only where every cut falls between notes
  and the result agrees with both the time signature and the page's count.
- A recogniser's invisible filler rests are always left out; they hold no
  music.

Every change is a doubt in `bar_repair` (bar, voice, what was assumed), with
the counts repaired, re-barred and still wrong. The full list is in
`report_path`, the draft as read in `draft_path`, and the mended draft in
`repaired_draft_path`; read those bars against the page first.
`repair_bars=false` imports the draft as read.

Measured on single-staff pages of a public benchmark with references, the
repair never made a printed page worse, cut over-full bars on handwriting by 5
to 15 in 100, and raised the bars read exactly, mostly through the bar-rest
rule. It does not make a poor draft good. Re-barring restored every bar it
changed in drafts made by merging two full bars, but on real pages the page's
bar count was rarely more reliable than the recogniser's own.

## What it will not do

* It does not read durations. Beams, flags, dots and rests are on the picture.
* It does not read accidentals, so it cannot tell F from F sharp.
* It does not separate voices on a shared staff, and it does not know which of
  two heads at one onset belongs to which player.
* It does not tell a tie from a slur. `src.omr.reader.PageReader.tie_ink`
  measures how much tie-shaped ink straddles a bar line at a given pitch, which
  narrows the question to "did the engraver draw one", but the pitches either
  side have to be the same note before the question is worth asking.
* It does not find clefs, key signatures or time signatures. Read those off the
  page; the clef is an argument to every call here because a crop of the middle
  of a system does not contain one.
* It does not find the one-line staves. `gaps` says where to look and
  `render_score_band` renders it, but what is on that line is read by eye.
* It does not know whether a band holds a hairpin. `measure_score_hairpin` says
  which way the ink in it opens, which is a different question.
