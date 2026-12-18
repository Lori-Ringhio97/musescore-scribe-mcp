# Transcribing a printed score

How to get from a scanned edition to a score that is right, with this server,
and what goes wrong on the way. Every rule is stated so that it applies to any
score rather than to one in particular. Where a judgement is unavoidable the
text says so.

Read this before starting. Most of it is about errors that **do not announce
themselves**: a bar that adds up and is wrong, a mark on the wrong staff, a
hairpin pointing the wrong way, a part that renders perfectly and is missing its
tempo. None of those is caught by validation.

The companion documents are `docs/OMR.md` (what the page measurement means),
`docs/NOTATION.md` (the compact measure notation), and the MusicXML section of
`docs/ARCHITECTURE.md` (what MuseScore does with a file that the specification
does not say).

## The order of work

The order matters, because each phase depends on the one before being right and
because two of them destroy the work of a third if run out of turn.

1. **Measure every page** before reading anything from it.
2. **Enter the notes**, one page of one desk at a time.
3. **Enter the marks** — dynamics, hairpins, words — as tables, after the notes.
4. **Enter the spanners last** — slurs and ties, which attach to notes.
5. **Check**: validate, render your own page and look at it, extract the parts.

Phases 3 and 4 come after 2 because entering a bar's notes replaces that
measure's events wholesale: a slur attached first is destroyed by the note pass
that follows it. That is not a subtlety of one implementation, it is what
"enter the bar" means.

## 1. Measure the page before reading it

Call `measure_score_page` for each page, with `bars` set to how many bars the
page engraves if you know it. Four things in the answer decide how much care
the page needs.

**`staves`** — how many five-line staves were found. Compare it with how many
the page prints. **A short count is not a harmless one**: the layout works by
counting staves, so one missing staff places every instrument below it one staff
high, which puts the violas' notes on the cellos' line and *reads as music*.
Nothing downstream will complain. If the count is wrong, look at the page.

**`drift_steps`** — `[a, b]`: the staff sits `a + b · x` diatonic steps from a
straight ruler at fraction `x` across the page. A printed staff is not straight;
on a scan a staff can drift by a step or two between the margins, differently
for each staff on the page. Beyond about half a step,
notes read against the page geometry alone come back as their neighbours — which
is the quietest error in the whole job, because a note a step out still fills the
bar, still sits on a step, and is often still in the chord. Always read pitches
through `read_score_staff`, which applies the drift.

**`bars`** — the bar spans, or empty. Empty means no ink threshold gave one bar
line per bar boundary, so this page's bars cannot be placed. Do not proceed on a
page whose bars cannot be placed: a threshold slightly too low finds beams and
stems and splits a bar in two, which moves every mark on the page by one bar.
`bars_closed_at_staff_end` says the last boundary is the end of the staff rather
than an inked line — normal for a system whose final bar is closed by the staff,
and worth a look at that last bar.

**`gaps`** — the bands between the staves, and above the first and below the
last. Everything a page prints that is not a five-line staff lives in one of
them: **a one-line percussion staff, which the staff finder never returns**, the
dynamics and hairpins under a staff, the words over the system. A percussion
part read by staff index comes back empty rather than missing, and a whole part
can be silently dropped that way. `render_score_band` and
`measure_score_hairpin` take a band, which is how any of that gets read.

## 2. Reading the notes

### Read three ways and require agreement

Nothing is worth trusting on one measurement. A bar has three independent
readings and they have to agree:

1. **The beams and flags** say how long each note is.
2. **Where the notes are printed** says when each one starts. Engraving inside
   a bar is close enough to proportional to time to be worth as much as the beam
   count, and the two together catch a missed rest, which neither catches alone
   — a missing rest simply moves every following note earlier and nothing
   complains. Anchor the frame on the *first event*, not the bar line: from the
   bar line every onset carries a constant lean to the right, bigger than the
   tolerance.
3. **The other parts** say what the harmony is. A staff read a third out shows
   up in the chord the other staves spell at that beat, and nowhere else.

A reading that survives two of those is safe. One that survives none is a guess,
and a guess entered is worse than a gap left, because a gap can be found again.

### What arithmetic cannot catch

A bar that closes is not a bar that is correct. These wrong readings all add up,
and each can sit unnoticed in the "clean" pile:

* **Tuplet values that do not group.** A twelfth, an eighth, a twelfth is not a
  rhythm anybody engraved; it is a solver having found a way to make the sum
  work.
* **A chord on a staff that cannot sound one.** One wind or brass instrument
  plays one note. A chord on its staff is a neighbouring staff's note taken in.
* **A chord wider than the hand.** A string player stopping two strings reaches
  an octave, not an eleventh.
* **A chord that thins out across a repeated figure.** The figure repeats one
  chord; a reading where it loses notes mid-bar is missed noteheads.
* **Two spellings of one pitch back to back.** A chromatic run cannot go E flat
  then D sharp — that is the same key twice.
* **Uneven values in a stepwise run.** A scale is written in even notes; one
  long note in the middle of one is a note stretched over a rest that was
  missed.
* **Two equal rests in a row**, which an engraver would have merged.
* **A second reading that also adds up.** This is the one to fear. A crotchet
  tied into eight semiquavers and two quavers fills a 4/4 bar; so does a minim
  tied into eight demisemiquavers and two quavers. Both are plausible, both
  validate, and only one is on the page. **Count the beams**: two over each
  short group means semiquavers, three means demisemiquavers, and the count is a
  measurement rather than a judgement. The same choice decides a triplet - two
  beams and it sounds a quaver, one and it sounds a crotchet - and getting it
  wrong changes which reading of the whole bar fills it.
* **A bar of nothing but rests.** It always adds up, so on the arithmetic alone
  it beats every reading with notes in it. A bar of silence that nothing
  complains about is the worst way to be wrong.
* **A rest inside the beat, moved to the front of it.** "Quaver, semiquaver
  rest, semiquaver" and "semiquaver, quaver rest, semiquaver" are the same
  quarter of a bar and the same three events, and the second is what a reader
  writes when the rest is seen before the note beside it. Two things settle it
  and both are measurements: the rest's hooks - one is a quaver rest, two a
  semiquaver - and the **beam's stub**, which is drawn over the shorter note. A
  stub at the right-hand end says the second note is the short one, so the first
  is the quaver.
* **A bracketed 3 that was not seen.** Three demisemiquavers under a triplet
  bracket fill exactly the time of two, which is a semiquaver, and six even
  semiquavers fill the beat just as well. Nothing in the bar can tell them
  apart; the bracket and its number can, and they are printed small.

### Things that fool a reader of ink

Worth knowing before trusting a machine reading of a new page. Each of these
gives a plausible, silent error:

* **An open notehead read as nothing.** A minim's rim is not the vertical run of
  ink a filled head is, so every half note reads as silence. What separates them
  is how much of the head's box is inked, and that the middle of a filled head
  is pure black and an open one's never is.
* **A beam drawn along a staff line read as no beam**, turning quavers into
  crotchets. A beam is two or three times the thickness of a printed line, so
  the line cannot account for it.
* **A run of demisemiquavers read as semiquavers.** Beams stack inwards from the
  stem end, so four of them need two spaces of window to be seen; a short window
  cuts the third beam off, and the bar closes as sixteenths and is wrong.
* **A cue-size note read as nothing.** Grace notes and written-out ornament
  resolutions are printed about three quarters the width of a full head. Keep
  them out of the bar's arithmetic entirely — a grace note takes no time, so a
  wrongly detected one can only add an ornament, never break a bar.
* **A dynamic read as a note.** A bold `f` under a staff is the size and
  darkness of a notehead. What it is not is *on* a step.
* **A neighbouring staff's note read as this staff's.** The window has to reach
  well past the staff, because a note on the third ledger line is still this
  staff's — and that reach lands where the staff below prints its high notes.
  Distance cannot separate them; the stem can, below the staff. Above it the
  same rule throws away every note of a group beamed above its heads.
* **A trill mark read as a notehead.** It sits a step or two above the staff, on
  a step, and is about the right size. Its size is the signature — a `tr` is
  narrower and flatter than a head — and the check is the harmony.
* **A trill's wavy line run past the note it trills.** A trill belongs to *one*
  note - the line starts on it and stops on it, or on the note it is tied to -
  and the note that resolves the trill is not part of it. Where two trilled
  notes follow one another the page prints a trill on each, not one line across
  both. What does cross the bar line is the **termination**: two small notes
  printed against the line, which belong to the trilled note and not to the one
  after it, and the note they resolve to usually carries a small note of its own
  leaning on it. Missing both is the commonest way to get the end of a trill
  wrong, and neither is visible to any check the file can make.
* **An accidental given to the note a step away.** On a transposing part this is
  the error to look for first, because the written pitch has no independent
  check: the harmony is in the sounding pitch, and a horn part read a step out
  is a plausible line in a plausible key. The accidentals are the check, and
  they work in pairs - a sharp printed on a note in one bar and the natural that
  cancels it in the next sit on the same line of the staff, and a reading where
  they sit on different lines is wrong however well it sounds.
* **An accidental read as the key signature's note, in every part at once.**
  The seventh of a dominant chord is an accidental, and the engraver prints it
  in each part that plays it - so when one part turns out to need one, every
  part sounding with it needs checking. Take a D seventh chord in D major: its
  C natural is an accidental. Read with the key signature's C sharp in, say,
  the second violins, a trombone and a bassoon arpeggio at once, it is one
  mistake made three times, and the chord they make is still a plausible one,
  so nothing in the score disagrees.
* **A chord read as one of its notes.** Two players on a staff play in octaves
  through a tutti and the page prints two noteheads on one stem. Read as a
  single line it is still a line, it still adds up, and half the chord is gone.
  Count noteheads per stem on the staves that carry two players - the
  brass and the horns especially - before believing a single-note reading of a
  loud bar.
* **A line that moves from one part to another.** A figure passed from the
  cello to the viola, or from one wind to the next, is read as belonging to
  whichever part the reader happened to be following; the part that takes it
  over keeps the accompaniment it was playing before. What catches it is
  reading the bar across the staves rather than the staff across the bars.
* **A ledger line splitting a head in two.** Above the staff the line runs
  through the middle of the head; remove long horizontal ink and the head
  arrives as two flat halves, each too flat to be believed.
* **Two heads a third apart read as one note between them.** They touch, so they
  are one blob, and its centre is a note nobody plays. `read_score_staff`
  returns heads struck together in one entry for exactly this reason.

### Enter it as one line per bar

Write each bar as one line of the compact notation and enter a page of bars
at once with `enter_score_measures`: measure numbers (or a range, `"17-20"`, for
a run of rests) mapped to their lines. It reads each bar in the key the part
prints there and enters nothing until every voice of every bar fills its
measure, listing each one that does not and by how much. The same bar as event
objects is a page of nesting in which the duration arithmetic disappears, and
copying events from `parse_measure_notation` into a patch by hand is where a
transcription picks up slips no check sees. `docs/NOTATION.md` is the grammar.

Two habits worth having from the start:

* **Never let a weaker reading overwrite a stronger one.** If machine readings
  and hand readings are both being entered, make the machine ones fill only
  what is still empty. A bar read at enlargement was read *because* the machine
  got it wrong, and a plain assignment silently puts the wrong version back.
* **Spend the looking where it pays.** The worst errors are the ones a whole
  page agrees on. One figure misread in every part that plays it costs one crop
  to fix and a reading of every part to find the hard way.

### Two players on one staff are two voices, not a chord

"Corno 1.2", "Trombone 1.2", "Fl. 1/2" - one staff, two players. Where they play
the same rhythm a chord is right and is what the page prints. Where they do not
- one holding while the other moves, one resting, one taking the phrase alone -
they are two voices, and writing that as a chord is not a notational preference:
it silently makes both players play the same rhythm, and no check on the file
has an opinion about it. `SHARED_STAFF_ONE_VOICE` warns when a part named for
two players never uses a second voice anywhere.

The words that go with it are worth entering too: **a2** where the pair plays
together, **1.** or **2.** where one of them plays alone. They are the reason the
notation changes, and a part extracted without them is ambiguous to the player.

Read the lower voice's heads one by one, even where the two go in octaves. A
lower line an octave down follows the upper line's motion, neighbour notes
included (E5 D♯5 E5 over E4 D♯4 E4). A repeated note filled in under a moving
upper line is almost always wrong.

Inside a divided bar, one line again means both players, just as it does for a
whole bar. Where the second player joins the first on a pickup, leave voice 2
empty there: no note and no rest. Write a rest in voice 2 only where the
second player is silent. `divide_score_desk` reads it the same way. A stretch
of voice 2 with nothing in it is given the first voice's notes, and a rest
written there stays a rest.

### Reading a shared staff back, when the players want one each

Splitting that staff later means reading the same conventions in the other
direction, and there are five of them, not three:

1. a **chord of two notes** is the pair divided, the upper player on top;
2. **two voices** are the pair divided where their rhythms differ;
3. a **single note** is both in unison - the state `a2` restores, and the one
   that holds until something says otherwise. A single note between two chords
   is a unison, which is why the engraver does not mark it;
4. a **word** hands the line to one of them and stays in force until a chord, a
   second voice or an `a2` puts both back. On a mixed desk the word is the
   instrument's own name: `Tuba` on a trombone-and-tuba staff means what `2.`
   means on a pair of horns;
5. a **voice holding nothing but rests** is that player tacet.

Inside a two-voice bar, a stretch where the second voice has nothing written,
not even a rest, is rule 3 again: one line, played by both. In MuseScore it
takes deleting the rests to get one. A written rest, visible or not, is
rule 5.

The fifth is the one that settles arguments, because it is written rather than
said. Where the first horn has a printed whole-bar rest and the notes below it
carry stems down, the second horn is playing alone - and no word says so. A few
bars later the same page can put a `1.` on the first horn's entry and stop
printing the second horn's rests at all, because the word now does the work. One
desk can use both notations on a single page.

Where a word is in force, the tacet player's rests are usually **not** printed.
So the absence of rests is not evidence of a unison: only a note is. Read the
word, then read the stems, then read the rests, and prefer the rests where they
disagree.

Two dynamics in one bar, one **above** the staff and one **below**, are one for
each player: above is the upper, below is the lower. The file keeps the side in
`<direction>`, and it is worth reading because nothing else records it - where
both dynamics sit in voice 1, reading only the voices can give the upper player
a `fz` over a rest they do not play. A side on its own proves
nothing, though: a desk's single dynamic goes wherever it fits, and below a bass
staff is simply where that is. Only a bar that uses both sides at two different
moments is saying anything. Expressions are not read this way at all - `cresc.`
under a staff whose dynamic is above is ordinary engraving, not a second player.

A slur, a tie or a hairpin that crosses **between** a two-voice bar and a chord
bar is the one thing dividing can break. The two-voice bar gives its end to one
player and the chord bar gives its end to both, so the other player ends up
holding half a spanner - a crescendo that begins nowhere. Half a spanner is not
a shorter spanner, so the divider keeps one only where both its ends are, and
names every one it drops. Read those lines: they say which bar to look at, and
whether the page meant that crescendo for one player or for the desk.

`divide_score_desk` does the reading; which player a
word means is the one thing it has to be told, because it is not in the file.
Where the page prints a word the transcription never recorded, give it as
`alone=["71:3/8:upper"]` rather than editing the notes to match.

### Clefs change inside the score, and inside the bar

A part that climbs out of its clef takes another one, and the change is printed
where the music leaves - which is often in the middle of a bar, before the run
that carries it up. A transcription that reads the notes correctly and omits the
clef prints them a sixth out of place with ledger lines through them, and looks
so obviously wrong on the page that it is easy to mistake for a pitch error and
"fix" the pitches instead. Give the clef its offset in the bar
(`ClefSpec.offset`); written at the head of the measure it moves the change to
the bar line and the run itself is still wrong.

The check is the page, not the range: a cello passage read in bass clef where
the print has tenor gives notes that sit comfortably on the staff and are a
fifth low for as long as the tenor clef lasts.

## 3. The marks

Dynamics, hairpins and words are read a page at a time, not a bar at a time,
and the reading is only as good as two questions that have nothing to do with
the marks themselves: **which bar is this column**, and **which staff is this**.
Both are measured — `measure_score_page` gives the bar spans and the staff
positions — so render the band with the bar numbers drawn on it
(`render_score_band` with `bars` and `first_bar`) and read the answer off the
picture instead of counting lines.

**A tempo the page gives only in words still plays at a tempo.** Most parts
print "Allegro moderato" and no number. Enter the words as the page prints
them, as a words direction or a tempo without `bpm`. On commit they become a
tempo text at the standard mark for the term (`src/tempo.py`): Allegro
moderato 116, Andante 92, Allegro 138, Adagio 72. The mark is the middle of the
range conductors' tables give, on the metronome's own scale, and counts the
metre's beat, a dotted quarter in 6/8. It plays and is not printed, because the
page prints none. "Tempo I" and "a tempo" take the tempo they return to.
Give `bpm` only when the page prints a number. Words that name no tempo
(Maestoso, Pesante) stay words.

**Tempo words are MuseScore's own tempo marks.** "Andante", "a tempo",
"Tempo I", "rit.", "rall.", "accel." are in MuseScore's Tempo palette, and the
file uses the palette's element for each, never a staff text in a bold or a
size of its own. A tempo word is a tempo text in the tempo style; "a tempo" and
"Tempo I" are the palette's kinds and return to the tempo before them or the
first one; "rit.", "poco rall." and the like are the palette's tempo-change
line, which plays the slowing down. Enter them as the page prints them, as
words: when the score is written, the words become the palette's marks (a
"rit." printed over several staves is one line over the system), and a line
the page draws no dashes for runs a bar, or to the next tempo mark if that
comes sooner. In an existing `.mscz`, `edit_score_file_marks` does the same
with a `text` that names a tempo, or `mark: "tempo_change"` with `to_bar` and
`to_beat` where the page shows where the change ends. The player's own words
("STOP", "IN 4", "Aspetta") stay staff text.

**A swing the page asks for in words is played.** A jazz or big band part
prints its eighths straight and writes "Swing", "Swing feel", "Medium swing"
or "Shuffle" over the first bar. Enter the words as printed, as words or in the
tempo text: they swing the eighths 2:1 (a ratio of 67, `src/swing.py`), from
there to the next words that say otherwise. "Straight 8ths", "Even 8ths",
"Straight", or a straight style named in a swing chart ("Latin", "Bossa nova",
"Rock") play them even again; "Straight mute" is a mute, not a feel. Give the
direction `swing` (50 to 80) only when the page asks for another ratio, and
`swing_unit: "16th"` for a sixteenth-note swing.

**Start a score copied from a page the way the page starts.** An upbeat is bar
0: `initialize_score(first_measure_number=0, pickup="1/4")`. Its `key_fifths`
is the key the music sounds in, and each transposing part is given the key it
prints. In E-flat, an E-flat baritone saxophone prints no sharps or flats; the
reply says each part's `written_key`. A single part copied from its own page
can pass the key it prints instead, with `key_is_written=true`. Mixing the two
up is silent: an E-flat baritone saxophone part given the concert key of E-flat
as its written key has every unmarked A, E and B come out flat.

Keep the marks in **tables keyed by bar and part**, applied in one pass after
the notes. Three reasons: the note pass replaces a measure's events and would
destroy anything attached earlier; a table is reviewable against the page in a
way scattered calls are not; and a mark that turns out to be one bar out is one
number to change.

**Compare the parts that double each other.** An orchestral page marks its
doubling staves alike: the same slur, the same dots, the same tie over the bar
line. So a bar in which five staves are slurred and the sixth is not is worth
looking at, and `check_score_desks` finds them - it groups the parts that share
a bar's *rhythm* (never its pitch: parts double at the octave and transposed)
and reports where one of them lacks a mark the rest carry. Two honest limits:
parts do legitimately differ, so a flag is a place to look and not a defect; and
a mark the *whole* desk is missing is invisible to it, which is the commoner
mistake, because a reader who misses a slur misses it on every staff they copy
it to.

**Compare a bar with the other bars that share its rhythm.** That is the axis
the desk check cannot see, and it is where the blind spot above is covered: a
piece states its figures over and over and an engraver marks a figure the same
way every time it is printed, so the bars where the mark *was* read - including
the bars a reader has already corrected - are the evidence for the bars where it
was not. `check_score_figures` does the comparison and reports only the
absences. If a figure such as "crotchet, two quavers" carries a slur over its
two quavers nearly everywhere it was read, the printings without one are the
bars to look at. Grace notes are kept out of the shape on
purpose and compared as a mark: otherwise a missing acciaccatura makes its bar a
different figure and hides itself.

**Neither of those can see an error that was made uniformly.** Both measure the
score against its own habits, so a convention applied wrongly *everywhere it
applies* has a majority that agrees with itself and is reported nowhere. Suppose
every triplet has been slurred and no phrase mark allowed to cross a bar line,
all through a passage: every bar agrees with every other, and neither check
flags a single one of those slurs, however many there are. There is no
threshold that fixes that. What fixes it is a check that measures the score
against something which is not the score.

**Compare a note with the chord sounding around it.** At any instant the
orchestra is sounding a chord, and a chord spells each letter once: the C in a
D7 is natural in every part that plays it or sharp in every part that plays it.
So a C natural and a C sharp sounding at the same moment on two staves cannot
both be right - and that is true whatever the rest of the score does, which is
exactly what the two comparisons above cannot offer. `check_score_chords` puts
every part into concert pitch, cuts each bar at every entry and exit, and
reports the moments where one letter is sounded two ways. It is also the only
check that sees through a transposition: on a horn part the written pitch has no
independent meaning, because a line read a step out is a plausible line in a
plausible key. Two limits worth knowing. A wrong note that spells a letter
nobody else is playing is invisible - nothing here knows what chord is being
played, only that two spellings of one letter cannot sound together. And a
passing note is allowed to clash: `least_overlap` is how long a disagreement has
to last before it is reported, a quaver by default, because a chromatic run
crosses every chord it passes through.

Three rules about where a mark belongs:

* **A dynamic belongs to the staff above it.** It is printed below its own
  staff, which puts it in the gap between two staves, nearer the one it belongs
  to. Reading it as the lower staff's is the classic way to give a mark to the
  wrong instrument.
* **Except on a staff shared by two parts**, where the upper part's mark is
  printed above the staff and the lower part's below. The music settles it: the
  part whose figure the mark covers is the part that owns it.
* **A hairpin's direction is a measurement, not a judgement.** At this size the
  eye reads a diminuendo as a crescendo about as often as not, and a hairpin the
  wrong way round passes every check a score can make on itself.
  `measure_score_hairpin` reads it off the ink's vertical spread, which grows
  towards the open end, and returns the numbers that decided it.

The offset within the bar matters less than the bar, but get it right where the
mark is clearly under a later note — a second-beat entry, a scale at the end of
the bar — because that is where a player looks for it.

## 4. The spanners, last

Slurs and ties attach to notes, so they come after the notes are final.

**Two arcs can sit on the same pair of notes.** A phrase slur over a figure and
a tie inside it are drawn one above the other and read as one arc at low
magnification. Where the two notes under the inner arc are the same pitch, that
arc is a tie and the outer one is the phrase - and a transcription that keeps
only the outer arc loses a note's length as well as its mark. Give the layers
different slur numbers so their ends cannot pair up wrongly.

**A grace note is slurred into the note it leans on.** Every one of them, in an
engraved part. `src.score.ornaments.slur_grace_runs` adds the arc where a
transcription entered the grace note without it, choosing a slur number free at
both ends.

**A tie is not a slur.** The two are the same curve. A tie joins two printings of
the *same* pitch and a slur joins different ones, so the pitches at either end
are what tell them apart — and on a chord, a tie can hold one note while the
others move. Validation checks ties by voice **and** pitch for that reason;
counting per voice calls the wrong version balanced. A tie that starts and never
arrives is an error in strict validation (`TIE_START_WITHOUT_STOP`), and it is
worth running that check on a score that was transcribed before it existed.

**Number the layers.** If short slurs read with the notes use slur number 1,
give the phrasing slurs entered later a different number, or the two will be
read as one another's ends.

**A slur that reaches the bar line usually goes over it.** The commonest single
mistake in a transcription read bar by bar is a phrase closed where the bar
closes, because the bar is the unit being read and the arc leaving the right
edge looks like an arc ending there. Look at the *next* bar's first note before
closing any slur that touches the bar line. A copyist's arc often stops short,
between the bar line and the next head: once it has crossed the bar line, it
ends on that head. A tie does the same: an arc under a long note that runs on
towards the bar line ties it to the next bar's first note when that note has
the same pitch, even where the arc stops before the line.

**A tuplet's bracket is not a slur.** A tuplet is printed with a bracket over it
and a number in the middle, and on a crowded page the bracket is read a second
time as a phrase mark. A slur whose two ends are exactly the tuplet's two ends
is more often that than a slur - `SLUR_MATCHES_A_TUPLET` in validation says so,
advisory, because the page does sometimes slur a tuplet whole.

**A tuplet's number goes where the page prints it.** The engraver puts it on
the beam side, which is under the notes whenever their stems point down: in a
drum fill, or in the lower voice of a shared staff. A copyist who writes the 3
over the heads there means it to be read there. Copy the side:
`{3:2u ...}` above, `{3:2d ...}` below, nothing where the page agrees with the
engraver. On a corrected file, `compare_scores` reports a moved number as a
`tuplet:above` or `tuplet:below` mark.

**The small notes after a trill belong to the trilled note.** A trill is written
out at its end - two or three small notes turning it into the note below and
back - and they are printed *before* the bar line, because they finish the note
they follow. Read at the left of the next bar they become an acciaccatura on its
first note, which both moves them a bar and detaches them from the trill.
`GRACE_RUN_AFTER_A_TRILL` finds them. The one thing that cannot be written this
way is a run in a part that rests through the trilled bar: MuseScore attaches a
run of small notes to a note, and a run with no note before it in the bar is
dropped on import without a word.

## 5. Checking it

### Validate, twice

`strict_rhythm=false` while drafting, `strict_rhythm=true` at the end. Strict
mode is what refuses a voice that does not fill its bar, a gap with no rest in
it, and an unclosed spanner. Read the warnings too: `PARTIAL_BEAMS` and
`OPEN_TIE_DRAFT` are warnings precisely because the file is valid MusicXML and
will still be drawn wrong.

### Ask where you are likeliest to be wrong

`check_score_reading_risks` lists the places in a finished `.mscz` to read
again on the page, likeliest first. Each suspect has its bar, beat, staff,
voice, the note as written, its kind and why, and its basis: `page` where the
page was measured and disagrees, `rule` where the note only has the shape of a
known mistake. Most suspects are right; the list says where to look, not what
to change. The kinds, in the order the tool reports them:

* **A repeat the page draws and the file lacks** (with `source`, the page). A
  bar line whose ends bend away from the staff, both ends long, is placed at
  the file's bars and paired with its repeats; one left over is a repeat that
  was missed. The suspect gives where on the page it stands, and a sign placed
  only by counting bar lines (`rough`) can be a few bars out. The finder sees
  about half of a copyist's repeats, and none from dots alone, so an empty
  list does not mean every repeat is in: look at the page as well.
* **A double bar the music runs through.** On a page written by hand the two
  strokes of a sharp right after a bar line look like a double bar. The note
  after it loses its sharp, and a bar line appears that the page does not
  print. Look at both.
* **A sharp on a note that is already sharp**, from the key or an earlier sign
  in the bar, or a double sharp. A copyist writes a sign to change a note, so
  it is usually a natural read as a sharp: look at this note and at the note of
  its letter before it. A copyist who writes reminder signs makes it a false
  alarm, so settle the first few and you know the hand.
* **A note on ledger lines above the staff.** Count the strokes. Read wrong, it
  is usually a step too low.
* **A hollow head inside or above the staff.** Read it by the loop's centre.
  Read wrong, it is usually a step too high.
* **A change of metre, or a tuplet of an unusual number.** Check that the page
  prints it. Where it does not, the bar holds a rest or a dot that was missed.
* **A multi-bar rest.** Count it against the copyist's bar numbers or a
  rehearsal mark.
* **A single bar of rest in a part written by hand** (`one_bar_rest`). A
  copyist's long rest is a number and a stroke across one bar's space, and an
  open 4 looks like an H: make sure the sign is a 1.
* **A held note struck again** (`untied_over_the_bar_line`, by hand). A long
  note held to the bar line and the same note, shorter, on the next downbeat
  is usually one note tied over: look for an arc under it that stops short of
  the bar line.
* **A score that does not end on a final bar line** (`no_final_bar_line`).
  Every piece ends on one, even where the page stops on a plain bar line; the
  MusicXML writer puts it there, and a file edited since may have lost it.
* **A head the page reader puts a step away** (with `source`, the page). On a
  page written by hand the reader is often fooled by the same hollow heads that
  fool the eye. It finds few real errors there, so it comes last.

The layout kinds, double bars and rests of one bar or more, are looked for only
in a score of one staff. In a score of many staves, bar lines and rests belong to
the whole score.

The order puts first the kinds whose suspects are most often real errors. A
natural read as a sharp is usually entered with no sign
at all, because the key already makes the note sharp; then nothing in the file
shows it, only the page does, and the head reader does not read signs - so
read the signs again yourself. Two rules are left out because their suspects
are rarely real errors: an accidental unlike the same letter nearby, and an
accidental that only the other staves support.

### Read at 1200 dpi, not 600

Two things that look identical at 600 dpi and are not: a notehead centred on its
line and a notehead one step above it, and a filled head next to an open one.
Either can be misread that way: a whole percussion part can sit one space high,
with a ledger stroke through every head, and still pass a look at 600 dpi as
"on the line". Crop smaller and enlarge instead of widening the crop.

And when the question is where a reader will *put* something rather than what
the page shows, ask the reader for its own number - MuseScore's stored drum
line, in that case - and do not accept a round trip as evidence. A file written
at some position comes back at that position; that proves only that the file
says what it was given.

### Render your own page and look at it

**This is the check that finds what nothing else does, and it is the one easiest
to skip.** Convert to `.mscz`, export a PDF, rasterise the page and crop the
staves that changed. Compare against the same bars of the print.

A file can be correct against the model, pass strict validation, round-trip
cleanly — and still be drawn wrong, because MuseScore's reading of MusicXML has
behaviour that is not in the specification. A percussion part can be printed
well above its own staff while the MusicXML says what the
catalogue says and every check that reads the file agrees with itself; one crop
of the rendered page shows it immediately.

### Audit the page's ink against your rests

`scripts/verify_score_against_pages.py` reports the bars a page has notes in
that the score has as rests. It is the only check that catches **a staff that
plays and was entered as silent**, because every other check a score can make
is internal and a whole-bar rest breaks none of them: it adds up, it validates,
it renders cleanly, and it is wrong.

Run it before calling a page finished. What it finds is what every other pass
misses: a percussion part left empty, or a bar of one instrument missing from
the middle of a figure the rest of the desk plays.

It is advisory in both directions: the reverse error — a note in the score the
page does not have — is not reported at all, and three kinds of ink that are not
notes are. Knowing them is most of the triage: **a whole-bar rest** is a black
rectangle sitting on a step; **a dashed tempo line and the words above a staff**
are ink at notehead height; and **the neighbouring staff's notes** arrive
because the window has to reach past this staff to catch its own ledger notes.
The last one is cut out by passing the part's written compass — a piccolo
reported as playing A2 is the flute below it — which is why the script takes
each part's range from the score itself.

Its staff-count guard is not a formality either: a page that omits an
instrument's staff prints one staff fewer and every staff below it shifts up, so
the script refuses to read a page whose count it cannot account for and asks you
to name what the page leaves out.

### Extract the parts

If the score is for players, run `scripts/verify_musescore_parts.py`. It has
MuseScore generate one PDF per part, reads the text of each, and reports any
word missing from a part or leaked in from another. What it catches is the class
of error a score cannot see: **a tempo heading is printed once, above the top
staff, and belongs to every player**. Left as ordinary staff text it reaches one
part and no other — every other part has no tempo indication at all, in a score
that looks perfect.

## What MuseScore does that MusicXML does not say

Nine behaviours that the MusicXML specification does not state. All are in the
MusicXML section of `docs/ARCHITECTURE.md` with the detail; here is what to do.

* **Beams are all or nothing.** A file with any `<beam>` in it is read as fully
  beamed, and every note without one is drawn with a flag — in every part. So
  either write no beams and let MuseScore group the music, or write them all:
  `src.score.beams.beam_score(score)` does that, in the grouping an engraver
  uses. The validator reports the mixture as `PARTIAL_BEAMS`.
* **A word belongs to a part unless the file says it belongs to the system.**
  Set `DirectionSpec.system = "only-top"` on tempo and character headings.
  (`"also-top"`, for a word printed at the top *and* over a lower staff, is not
  implemented by MuseScore 4 and is read as plain staff text.)
* **A one-line percussion staff has one position, and it is not the one the
  drumset gives.** The writer handles this; what it means for you is that a
  percussion staff declared with one line is a different thing from a five-line
  drum staff, and the display position is not transferable between them. When
  checking such a thing, ask MuseScore for the *drum line* it stored and look at
  the ink at 1200 dpi: a round trip through MuseScore agrees with whatever it
  was given, and at 600 dpi a head one step off its line looks like a head on
  it.
* **A credit is placed by coordinate, and a reader decides a credit *is* the
  title by how near the top of the page it sits.** The writer computes the
  coordinates from the score's own page, so state the layout before the credits
  matter.
* **Where a `<barline>` sits inside the measure decides what it is.** A barline
  written after the notes is the measure's *right* barline whatever its
  ``location`` says, so a left barline appended at the end is dropped. The
  writer puts left barlines first and every other one last; the symptom, if
  something else writes the file, is a double bar that is simply not there, with
  nothing in the file or the validator to say so.
* **A bar with no bar line ends on a plain one.** MusicXML reads a missing
  bar line as a regular one, and MuseScore then ends the score on it, where a
  player expects a final bar line. The writer gives every part's last bar a
  final bar line (an end repeat is kept), and the reader drops it again, so the
  model never holds a final bar line in the middle once bars are added.
* **A score of one part prints its name beside every system.** MuseScore's
  import turns off its own rule that hides the name when there is one
  instrument. A player's part names its instrument once, at the top left of
  the first page: the server hides the names beside the systems of every
  score of one part it makes and writes the part's name in the title frame.
  On a file that exists already, `set_score_typography(instrument_names="none")`
  and `set_score_credits(part_name=...)` do the same.
* **A tempo mark on a rehearsal mark's beat prints over it.** The writer
  puts it an eighth later, beside the box, as a player's part prints it; the
  reader puts it back on the box's beat, so the model keeps where it belongs.
* **A score of one part shows every empty bar.** MuseScore's import leaves
  multi-bar rests off, so a player's part would print a long rest bar by bar.
  The server turns them on in every score of one part it makes; on a file that
  exists already, `set_score_typography(overrides={"createMultiMeasureRests": "1"})`
  does the same.
* **A chord's marks belong to the chord, not to each of its notes.** A slur
  written on all three notes of a chord opens three slurs and closes three, and
  MusicXML pairs them by number: the extra opens stay open for the rest of the
  part, and a reader that tracks slurs by number then drops every later slur
  that reuses the number. It is silent both ways - the file looks right and the
  score has no slur. Ties and arpeggios are the exception and go on every note.
* **A MuseScore MusicXML export is not everything MuseScore holds.** It drops a
  left barline at a measure start, and some dynamics, and it renames a dashed
  line. So when comparing two versions of a score, compare exports with exports
  - put your own file through the same conversion first - and check anything
  that looks missing against the ``.mscx`` inside the ``.mscz`` before believing
  it. `compare_scores` does the first part for you.

## If you want the edition's own pages

Reproducing a printed layout takes two things, and one of them is easy to miss.

**Force the breaks.** Set `print_new_system` and `print_new_page` on the measure
that begins each printed system.

**Measure the staff space.** Breaks alone are not enough: asking eight bars of a
full orchestral system to fit at a reader's default staff size gives a page that
cannot hold them, and MuseScore then breaks the system itself - forced breaks
alone can turn a score into dozens of badly filled pages. Measure
the staff space on the scan: take the distance between two staff lines in pixels
at a known dpi, convert to millimetres, multiply by four. That number as
`LayoutSpec.millimeters` (with `tenths=40`) and the page size in tenths derived
from it give back the edition's own pages, bar for bar.

Expect this to interact with everything: the layout is the thing that makes a
system just fit, so anything that widens a bar — flags instead of beams, a mark
that needs room — can push a system onto a page of its own. Check the page count
after any change that touches how notes are drawn.

## What no amount of checking will find

On a full score there are details that no check will surface and that
re-reading the same pages will not either: a short slur in an inner part, an
accent on the second of two repeated chords, a bowing in a middle desk. The
measurements catch what is measurable, validation catches what is
self-contradictory, rendering catches what is drawn wrongly — and past that the
only instrument left is somebody reading or playing the result and saying
"bar 42, the second oboe". Ask for it that way, and treat what comes back as the
most valuable evidence available, because it is.

Hand it over laid out like the source. A reader corrects with the page beside
the score, and once MuseScore has filled its systems by width no page matches
any more. `lay_out_score_like_source` gives every page of the score the bars of
one page of the source, one system to a page. It narrows the bars, and if that
is not enough the staff space, until each page fits.

### And when it comes back, read it as a list of kinds

A reader hands back a corrected file, not a list of complaints, and the
temptation is to apply it bar by bar. Sort it by *kind* instead:
`compare_scores` puts the generated file through the same
MuseScore conversion the corrected one went through - without that the noise is
unreadable - and reports what changed as slurs, rhythm, pitches, clefs,
barlines, articulations, ties. The count of each kind is the finding. A kind
corrected hundreds of times is a habit, fixed once in how the reading is done.
A kind corrected only a few times can still be a blind spot whose consequences
show up as another kind: a handful of missing clefs turns up as dozens of wrong
pitches, not as a separate mistake. Checks such as `SHARED_STAFF_ONE_VOICE`,
`SLUR_MATCHES_A_TUPLET` and `GRACE_RUN_AFTER_A_TRILL` each target one such kind,
and a check is measured the same way: it should fire more on the uncorrected
file than on the corrected one.

Then apply what you have learned to the part the reader has *not* corrected -
and use `scripts/splice_measures.py` to put those bars into their file rather
than rebuilding over their work. Rebuilding and re-exporting loses the style
sheet a MuseScore file carries and re-engraves every page.

**Merge the corrections into the source before rebuilding anything that
reaches them.** A reader's corrections are easy to read as a list of rules and
then leave sitting in their file - and the next rebuild that reaches back that
far undoes all of them, silently, because the source never learned them. Put
them in, then diff the rebuilt export against their file bar by bar and iterate
until the only differences left are the ones being made on purpose. That diff is
the check that the merge is complete; nothing else is.

**A correction round is a sample, not a sweep.** "I corrected bars 60 to 70"
can mean "I corrected the woodwinds of bars 60 to 70", and the parts that were
not looked at stay wrong in a file that is now being treated as ground truth.
Ask which parts were read, and treat a returned file as authoritative only for
the parts the reader says they went through.

**And the corrected bars are evidence, not just a patch.** They are the only
part of the score whose marks are known to be right, and `check_score_figures`
turns them into a check on the rest: every bar a reader corrected votes on how
its figure is marked, and the bars nobody has read yet are compared against that
vote. Run it before reading the pages again, and read the pages it names
first.

The second round is worth expecting, and worth reading for what it says rather
than how much of it there is. A short remark - a kind of mark that goes
missing every time, a desk that keeps coming out as one line - names a whole
category of mark that nothing in the file can see. And a complaint about wrong
*notes* on a transposing part is usually a complaint about accidentals.


## Measuring a note head instead of guessing at it

Reading a pitch off a scan by eye fails in exactly one place, and it is the
place that matters: a note head is about one staff space tall, so the difference
between sitting *on* a line and sitting *in* the space beside it is half its own
height. Three rules make it a measurement.

* **Anchor on the printed lines, not on the staff finder.** A staff detector
  can be half a space out, and then every pitch read from its geometry is a
  step out with no sign that anything is wrong. Take the five darkest rows that
  run right across the window being read and fit the staff to those.
* **Draw the ruler.** Put a tick and a note name at every diatonic step across
  the crop before looking at it. A pitch then has a label beside it rather than
  a distance to be estimated.
* **On a line or in a space is the binary question.** A head on a line is
  visibly bisected by it; a head in a space is clear of both. That judgement is
  reliable where a measurement of the head's centre is not - and it is also why
  an automatic reader must not delete the staff lines before looking for heads,
  because doing so cuts every head that sits on one into two.

## A PDF from a notation program is read, not recognised

When the PDF was exported by a notation program and not scanned, start with
`read_engraved_pdf`: it reads the symbols the file names and returns the score
with a list of the places it could not settle. "A PDF that a notation program
wrote" in `docs/OMR.md` gives the steps. Check its `problems`, then compare the
result with the page as any transcription; what is left to find is mostly the
source's own slips, and those are reported to the musician, not corrected in
silence.

## A desk of three

Three trombones on one staff print chords of three notes. `divide_score_desk`
makes two staves at a time and keeps all the notes: divide once into the first
two players and the third, then divide the first of those staves again.
`bars_with_three_notes` in its reply lists the bars where one new staff still
holds two notes.

## A first draft from Audiveris, for a clean printed score

When the source is a clean printed score - not handwriting, not a curled
photograph - and Audiveris is installed, `recognize_score_pages` drafts the
whole document from it and counts the draft's bars against the bar lines
measured on every page. Start from the `bar_check` it returns: a system that
disagrees is where a bar was dropped or a system missed. Then treat the draft
exactly as a transcription of your own - every check in this guide applies,
and the recogniser's typical slips (a missed accidental, an accidental the page
does not print, a triplet read as straight quavers, a slur read as a tie) are
the kinds listed under "What a reader corrects".

## When the page is a photograph, not a scan

A part photographed with a phone scanner curves, and the curve is measurable:
the staves can run a step or two out of true between the left margin and the
right. `PageReader.crop` corrects that
drift at the midpoint of whatever span it is given, so a whole system read in
one call is ruled against a line that is right in the middle and half a step
out at both ends. Read such a page in narrow windows.

That gets the ruler right and still does not make the pitches safe, for a
reason peculiar to parts that sit below the staff: nearly every note is on a
ledger line, a ledger line puts ink at its own step, and the box that should
score the notehead scores the line too. So the detector can name a head C4 at
full confidence when it measures out on B3 - a step wrong, and scoring higher
than the truth.

So on a photographed page, use the reader for what it is good at - where the
onsets are, where the bar lines are, how many bars a system holds - and settle
the pitches against the lines the engraver printed. `PageReader.measure` does
exactly that, one column at a time: the rows inked all the way across a
notehead's column are the ruler, staff lines and ledger lines alike, and the
head is whatever ink is left. It is slower than `read` and it is right where
`read` is not. Give it the part's `compass`: below a staff a quarter rest holds
more ink than a notehead.

One more thing has to be settled before those printed lines can rule anything:
**which of them is the staff.** Inside a column one notehead wide a ledger line
and a staff line are the same thing - both run clean across it - and asking the
page fit which is which puts the drift straight back in. When it does, the head
reads two steps wrong *and* its ledger count agrees, because both were ruled by
the same bad line; that is the one failure this whole approach is supposed to
rule out, and it is silent.

What separates them is reach: a ledger line stops about a notehead past its
head, a staff line runs the width of the system. `staff_lines` looks at two
margins set several noteheads apart and keeps only what crosses **both**. Read
each margin on its own - across a column that wide a staff line on a
photographed page falls further than its own thickness, so summing the whole
width finds nothing at all.

Its `Reading` says how far the head sat from the step it was given and calls
itself `doubtful` past a third of a step, or where the ledger count disagrees.
Read the doubtful ones by eye; on a curved page there will be some, and they
cluster at the ends of a system and at the foot of a page, which is exactly
where the page fit is worst.

**Enlarge the photograph before looking at it.** A page image keeps the
camera's pixels whatever resolution is asked for. A printed part photographed
whole with a phone can leave only a handful of pixels between two staff lines, and at that
size a head on a line and a head in a space look the same. `render_score_staff`
and `render_score_band` enlarge such a page until a staff space measures what
print would at the `render_dpi` asked, and stretch its greys so the ink reads
as ink; the reply gives `enlarged` and the page's own spacing. Read the heads
off the enlarged crop. The measurements are unaffected: they are taken on the
page's own pixels.

## A part written by hand

A copyist's part on printed staff paper is the commonest thing a band player
owns, and the engraved-head reader cannot read it: `read_score_staff` finds no
heads, because a pen head is a wedge or a dot, not an engraved oval. The staves
are found, and that is what the reading stands on. Read every note by eye
against `render_score_staff(follow_lines=true)`, which rules each column of the
crop by the five lines printed there; a straight page fit can be a whole step
out at one end of a system. Read that way, the errors that remain fall into a
few kinds, and the bullets below are those kinds.

`read_score_staff(handwritten=true)` lists **candidates** for the heads -
places where the ink is thicker than the pen - with the pitch, whether the head
is hollow, which way a stem leaves it, and whether a flag or beam leaves the
stem. `render_score_staff(follow_lines=true, handwritten=true)` writes the
same names onto the ruled crop and numbers the bars it found. Use them as a
second pair of eyes, not as the reading: the candidates with a stem name most
notes at the right step but not all of them, and a good share of the
candidates are a flag, a rest, an accidental or the clef.
Walk the list against your own reading; a stemmed candidate you have no note
for is a note to look at again. Pass the part's written compass
(`compass_low`, `compass_high`) to drop what lies outside it.

The bar lines are found on a handwritten part too, and `measure_score_page`
gives each system's count: check it against the bars you entered system by
system, which is the check that finds a bar you skipped.
`check_score_bars_against_page` makes that check for you. Give it the bars of
each system as you read them (`systems=["92-100", "101-108", ...]`) and
`handwritten=true`. It says whether the systems cover every bar, with none left
out or entered twice, and which systems the page counts differently. On a hand
it sets aside what looks like a bar line and is not: a long stem, a sharp
drawn as two strokes, and the empty paper after the last bar. A faint bar line
can still escape it, so a system it names is a place to look, not an error.

* **Learn the copyist's hand before the notes.** Every writer has a few
  shapes and uses them throughout. Shapes like these are common: a filled dot
  with the stem set off to its right for an eighth note; a stem down ending in a
  **V** for an eighth (the V is the flag); `ʐ` for a quarter rest, a `)` with a
  hook for an eighth rest, a dash sitting on the middle line for a half rest; a
  slashed number for a multi-bar rest, a slashed `1` for a single bar. Settle
  these on a bar whose arithmetic leaves only one reading, then apply them
  everywhere.
* **A long rest is a number and a stroke.** Many copyists write a rest of
  several bars as its count followed by a long stroke across the staff, in the
  space of one bar: `4/`, `3/`, and `1/` for a single bar. A 4 written open at
  the top is two uprights joined by a bar, so `4/` looks like an H with a
  slash; entered as one bar of rest it loses three bars, and no arithmetic
  notices, because every bar still adds up. Where the page prints bar numbers
  they catch it; where it prints none, nothing else will. Settle what the
  copyist's 1 and 4 look like where a count is certain, and count every rest
  sign against the bar numbers, the rehearsal marks or the phrase: a run of
  four-bar phrases broken by one of one or two bars is a count read short.
  `check_score_reading_risks(handwritten=true)` lists every single silent bar
  as `one_bar_rest`. The same goes the other way: a stroke or a bar line
  standing just before the number is not a 1 - `6/` read as 16 adds ten bars.
  A player's pencil count beside a rest ("the 7th bar of the rest is S")
  settles it.
* **A hollow head is the least certain note on the page.** A copyist draws
  it as a loop, larger than a filled head, and hangs it off its line or space -
  some copyists below it, so a half note is read a step low; others above it,
  so it is read a step high. The loop's centre names the right step more often
  than not, though less often than a filled head's centre does, and its upper
  edge seldom does: read a hollow head by its centre, then settle it against a
  filled head beside it whose step is certain. The usual way it goes wrong is
  the line the loop's top touches: the head is entered on the line above
  instead of in the space the loop fills, worst where a tremolo stroke crosses
  the stem. The candidates' centres get most of these right. For the same
  reason, a doubt between two steps more often resolves to the lower one. But
  some hands go both ways, so no direction is a rule: settle each one against a
  neighbour.
* **A mistake in a repeated bar repeats.** `/.` copies the bar before as you
  entered it, and a run of one-note bars is usually one figure read once: a
  head misread in the first bar is misread again in every simile bar after it.
  Settle the first bar of a run with a certain neighbour or the harmony before
  writing the rest.
* **The chord settles a doubtful head.** The notes around a head usually
  spell one chord, and a long note on the beat belongs to it: a half note
  before an F♯-major arpeggio in the same bar is F♯, not G♯. A leap down from
  above the staff is almost always an arpeggio, where a short ledger stroke is
  easily missed or doubled. Read a step off, such a figure stops spelling a
  chord: D♯6-B5-G♯5-F♯5 spells one, C♯6-B5-A5-F♯5 does not.
* **An accompaniment stands on the key's main degrees.** A bass or an
  after-beat part moves between the tonic, the dominant, the subdominant and
  the second; a run whose notes sit mostly on the third and the sixth of a
  major key has been read a step off; read right, few of its notes sit there.
  (A minor key's tonic is the relative major's sixth: count from the mode the
  passage is in.)
* **A stem with no head has one, below the staff.** A stem that seems to end
  in nothing often has a faint head under the staff, which the candidates or a
  second reader can find. Look below before guessing a pitch from the stem.
* **A sign under a beam is a rest the beam passes over.** Two heads joined by
  a beam with a small "z" or "7" between them, and a short stroke on the
  second stem, are an eighth, a sixteenth rest and a sixteenth. The stroke is
  the sixteenth's second beam. Read as two eighths the bar adds up without the
  rest, and that is the trap: the sum then seems to say the sign cannot be a
  rest. A sign drawn inside a figure is never left out to make the bar fit. If
  it does not fit, a value next to it is wrong.
* **Count the beams on the short note after a dot.** A march figure is often
  a double-dotted note and a sixteenth, or a sixteenth pickup after a dotted
  rest; read as a dotted note and an eighth it still adds up, so no check
  catches it. In 3/4, a quarter, a dotted quarter and an eighth read as three
  quarters adds up too. Look for the dot, and for the flag on the last note.
* **A sharp may be two strokes.** Many hands draw a sharp as two upright
  strokes, `‖`, with the cross strokes faint or missing. It is still a sharp,
  and the note's letter is the line or space its head sits on. Read the letter
  from the head and the sign from its shape, separately: a head read one step
  high with the sign read as a flat gives the same sound and the wrong note
  (B♭ for A♯), which no pitch check can see. Never respell a chromatic line the
  way harmony would; write it the way the copyist did.
* **An accidental written again on a tied note is printed.** A copyist who
  starts a new system on a tied note often writes its sign again. MuseScore
  leaves it out unless told, so enter it (`%`).
* **A natural looks like a sharp.** In a hurried hand the two signs differ by
  a stroke, so a natural is easily read as a sharp. The common case is a
  chromatic step on one letter (F♮ F♯, C♮ C♯), which a copyist writes with two
  signs. Read that way it becomes F♯ F♯, and the second sign looks like a
  reminder. So a sign before a note the key already
  sharpens is first a natural. It is a reminder only where that letter was
  altered just before. Enter every sign as you see it (`%`), never drop it as
  a reminder. Then `ACCIDENTAL_REPEATED_IN_THE_BAR` catches the pair, which a
  dropped sign hides. A chromatic run moves by semitones, so count them. For
  example, E F♯ F𝄪 G♯ skips one and needs a double sharp, where E F♮ F♯ G♮
  does neither.
  The same two signs mislead the other way as well. In the bar after one
  that sharpened a letter, a sign before that letter is first the sharp written
  again - a copyist writes the sign anew in every bar - and only then a
  courtesy natural. A narrow sign, a stroke short or the crossbars faint,
  decides nothing. The harmony does: the leading tone over a dominant keeps
  its sharp.
* **A second reading is a place to look, and the hand decides who is right.**
  Where another reader disagrees with yours by a step, either can be wrong, and
  which one is usually right depends on the hand: with one copyist the second
  reader is mostly right, with another mostly wrong. Settle the first few on
  the page or by the harmony, and you know which way that copyist misleads.
* **An accidental lasts its bar.** A natural or a sharp the copyist writes
  in one bar does not carry into the next, even when the next bar repeats the
  figure: read whether the page writes it again. Pencil note names a player has
  added over the notes (FA#, SOL#) say what the player plays - where the
  key signature is hard to count, they settle it.
* **Read a player's pencil before deciding a doubt.** Where a note and its
  restatement disagree, trust the one under a pencil note name. Pencil names
  over the notes (DO RE MI FA SOL LA SI with ♯ or ♭, or C D E F G A B) are a
  second reading of the pitch, made by someone who played it: check every
  note that carries one against it, before handing the part over.
* **A crossed-out bar rewritten above the staff is a bar.** A copyist who
  slips scratches the bar out and writes it again over the staff, often in
  pencil. Read the rewrite in its place. A bar that cannot be found on the
  page means the count went wrong earlier: recount from the last certain bar,
  never pad the part with a rest.
* **An arc without a dot can be a fermata,** most often over the last note. So
  can a tick or a caret over a held note where a phrase ends: two ticks over the
  second of two notes, or a `^` over a final whole note that looks like a
  marcato.
* **A small 1 or 2 by a repeat is an ending, bracket or not.** A `1` over the
  bar before a repeat sign and a `2` at the bar after it number the endings even
  where no bracket is drawn. Without its bracket a `2.` is easy to mistake for
  something else, such as a dynamic.
* **A double bar is not a start repeat.** Where the page closes a repeat and
  draws no sign to open it, the repeat goes back to the start of the section -
  for example the rehearsal letter before it, not a double bar nearer the end.
  List it with the other doubts.
* **A repeat can be drawn with no dots, as a bar line with wings.** Some
  copyists mark a repeat by carrying the bar line past the staff and bending
  both ends away from it: strokes slanting up and down to the right open the
  repeat, slanting to the left they close it, like a `[` and a `]` drawn round
  the passage. The dots may be missing, or only one is drawn. A wing is easy to
  take for a pencil bracket, or for the arrow of a tempo word above - and a word
  often stands exactly there, because a section that repeats starts with one.
  Read that way, the repeat is simply lost: nothing in the file shows it, so no
  check of the file alone can find it. At every bar line where a section starts
  or a phrase ends, look above and below the staff for slanting strokes, and
  look for the closing pair wherever a 1st ending, a restated passage or a long
  phrase suggests a repeat. `check_score_reading_risks` with the page reads
  these signs and lists one the file lacks (`repeat_on_page`); it can miss a
  faint one, so look as well.
* **Below the staff, the harmony settles the step.** Some copyists write the
  notes under the staff with no ledger lines and hang them low, so a head there
  can measure a whole step out all through the part - and measuring it again
  only repeats the error. When the part is going into a score, the other parts
  are the certain neighbour: take the note's concert pitch against what they
  play in that bar. An accompaniment's bass that alternates root and fifth
  shows which of two steps it is at once. The harmony chooses between two
  steps; it does not supply an accidental. If heads under the staff could be C
  or D and the harmony says D, they are D - not a C♯ chosen to match an E♭ in
  another part. Where no sign is drawn, none is entered.
* **Two strokes before a note are a sharp, not a bar line,** in a hurried
  hand: they stand on the note's line or space and the note follows in the same
  bar. A stroke across a stem is a tremolo (one stroke, repeated eighths); `/.`
  repeats the bar before.
  Right after a bar line the pair looks like a double bar, and that is where it
  is missed. A double bar stands on the staff, close to the bar line. A sharp's
  strokes reach past the staff above and below, one starting higher than the
  other, and stand nearer the note than the bar line. The faint crossbars sit
  at the note's height. Such a sharp is often a leading tone before the tonic,
  and a reader who gets every sharp in mid-bar right can still miss it here. A
  double bar inside a phrase, where nothing ends, is the first thing to look at
  again.
* **The copyist's own bar numbers check the count - with the repeats in mind.**
  A copyist who numbers the bars may count a pair of 1st and 2nd endings once,
  or start again at a Coda, so the numbers drift from the score's by the length
  of each ending. Once the offset is known they still settle every multi-bar
  rest between them. A number over a bar that fits the count is one of them,
  circled or not, and is not entered as words.
* **The number over a multi-bar rest is the least legible thing on the page.**
  In a hurried hand a 1 and a 7 can both look like a 4, so 21 and 27 can both
  be read as 24. No check sees a wrong count, because every bar after it simply
  moves. List
  each count you are not sure of with the doubts, and count it again against
  the copyist's bar numbers or a rehearsal mark where there are any.
* **A metre the page does not print is read from the bars, not assumed.**
  After a double bar a section can change metre with no time signature, or
  with a lone numeral such as `4`. Write the first full bar as it stands (a
  dash on the middle line is a half rest) and let it say the metre: for
  example, quarter, quarter, quarter, eighth rest, eighth fills 4/4. Never
  invent a time change, a tuplet or an extra bar to make a reading fit. Where
  one seems needed, the page usually has a dot, an eighth rest, or a stem that
  has been taken for a bar line.
* **Your first reading is evidence; do not overwrite it to make the music
  come out.** These are typical ways a right first reading gets "fixed" into
  an error:
  * a stem first seen as a stem, later taken for a bar line, which makes an
    extra bar;
  * a hollow head measured on one step, moved because a sequence wants the
    next;
  * a dash read as a half rest, then shortened to fit an assumed 3/4;
  * a tempo word under a staff, moved to the staff below.

  Change a reading only when the page shows something new: a mark, a sign, a
  clearer head. A count or a pattern is not enough. Words written between two
  staves belong to the staff above.
* **Enter the marks you notice as you notice them.** A double bar or a fermata
  over a multi-bar rest that is written down in the reading notes and not
  entered is lost: nothing later brings it back. Staccato dots on an after-beat
  accompaniment are easy to miss. The opposite happens too: accents and dots
  copied into bars that look the same, where the page has none. A doubtful mark
  is entered and listed, not left out.
* **A bar that does not add up is the copyist's slip, not a reading to force.**
  Make it add up the way the parallel passage does, and say which bar and why.
* **A player's own marks go into the part.** These are words and signs
  in pencil or coloured marker. Enter a word as staff text where it stands
  ("STOP", a circled "IN 4" at a rehearsal number). A word that names
  notation goes in as that notation: "LEGATI" as slurs over the passage,
  "PIANO" as its dynamic, "IN 2" as a tempo mark. A bare sign whose meaning
  is private to the player who drew it (a pencil "+", a tick with no note
  under it) is left out. Never enter your own doubt ("missing", "?") as a
  word in the part: list it in the report. Enter a sign as the
  nearest symbol on the note it points at: a pencil `V` over a note, for
  example, as the bow mark. A coloured dot under a note in a divided
  passage is the second player's head.
* **Ask about everything else.** A circled number that is not a bar number,
  an arc under a rest, a
  word you cannot read: list them with the bar numbers for the player to
  decide, rather than guessing either way. Most will be performance notes -
  who gives the cue, *attacca*, *lunga* - that belong in the part as words.
* **Off the staff, count the ledger strokes; do not measure the head.** A
  copyist draws ledger lines as short strokes, packed closer than the staff's
  spaces and nearer the staff than they belong, and sets the head high on
  them. A ruler - even one that follows the printed lines - then reads a note
  above the staff a step or a third low, so a flute part's top notes come out
  low, and a part that doubles the flute inherits every error. Count instead.
  There is one stroke for every line position between the staff and the note.
  A stroke through the head makes a line note: one is A5, two C6, three E6
  above a treble staff. A head sitting on its last stroke is in the space
  beyond: B5, D6, F6. Below the staff it is
  the same downwards: in the bass clef a head hanging under the first stroke is
  D2, not E2 or C2. Count at 600 dpi or more. The handwritten candidates carry
  the count (`ledgers`) and give its step, with the centre's own step beside it
  (`measured_step`). The count is right more often than the centre, but neither
  is reliable alone: read every ledger note by eye all the same.
* **Two players on one staff often move in octaves, and the lower checks the
  upper.** Two flutes divided on one staff often move in octaves for whole
  phrases, with the lower inside the staff where it reads cleanly. The upper
  note is then the lower plus an octave, and an upper reading that is not is a
  reading to look at again. An instrument that doubles the part is the same
  check across staves: a first clarinet doubling the flute at the unison or the
  octave can settle ledger notes in both parts. Check every pair that doubles
  before handing over, not only where a note is in doubt. Where two parts that
  sound together everywhere else disagree in one bar, or a trombone stands a
  step above the bass on a downbeat they share, the part that disagrees has
  usually been misread.
* **The eye errs in one direction, and the direction depends on where the
  head is.** Heads inside the staff can lean one way - a step too high, say -
  while ledger notes above it lean the other, a step or a third too low, where
  the strokes are packed close. Once the first pages have been corrected, count
  both directions there, then look again at every head on the remaining pages
  where the count points.
* **A chord name pencilled under a transposing staff names the chord as that
  staff reads it.** For example, RE7 pencilled under a tenor saxophone, written
  in the B♭ instruments' key, is a concert C7, and RE a concert C. Transpose a
  chord name with its staff before checking notes against it. Read at concert
  pitch, such a name makes a bass pedal C look like a D.
* **Two arcs on one chord are two slurs.** A copyist slurring a two-note chord
  on a shared staff draws one arc above and one below, one for each player.
  Enter both.
* **A bar the page writes twice is read once and checked once.** If an
  introduction's first bar and the identical bar after it differ by a step in
  several staves, one of them was misread. Two bars of an ostinato that differ
  by one step in every part are one misreading. A passage that comes back
  later (a bass walk, a cadence) is the same check: read both places, and
  where they disagree look again at both.
* **A reader names bars by the page's numbers.** Where the page carries
  bar numbers and the score counts differently - an introduction left out of
  the count - a bar named in a correction is the page's number. Map it before
  acting on it, and do not renumber the score unless asked. Leaving bars out
  of the count is not enough to change what MuseScore prints. It keeps the
  numbers the MusicXML carries and adds an offset to each uncounted bar
  ("Add to measure number"), so after a two-bar introduction left out of the
  count, the first counted bar still prints 3. Look at the printed numbers on
  the first page before saying the score matches the page.

## A drum part written by hand

A drum staff is a legend more than a staff: where each instrument sits and what
its head looks like are the copyist's choice, and the copyist states them in the
first bars. In MuseScore they belong to the drum kit, not to the notes, so a
position read wrongly is one setting to change, not a part to re-enter.

* **Ask which convention to keep before entering.** A copyist may put the
  bass drum under the staff (D4), where MuseScore's kit puts it in the first
  space (F4) and keeps D4 for the pedal hi-hat. Both play a bass drum, so
  neither is wrong: ask the player which to keep. Changing a sound's line
  in the kit moves every note of that sound and leaves the sound alone:
  `set_score_drum_kit` does it in an existing `.mscz`, in the score and its
  part, or use Edit drumset in MuseScore.
* **A word under the staff changes the sound, not the head.** A copyist may
  write *Cerchio* (rim, cross-stick) under plain heads on the snare's line.
  MuseScore's way is an X on the snare's line, which plays the rim, and no
  word. If the page never writes the word off, the X runs to the end, fills
  included. When a sound changes, ask where it stops. A `swaps` entry of
  `set_score_drum_kit` rewrites the strokes from that bar on.
* **The page writes the kit in layers, each with its own rests, and each
  layer is a voice.** A groove bar can have three layers:
  * the hi-hat's eighths on top;
  * on the snare's line, rest-stroke-rest-stroke;
  * under the staff, bass drum-rest-bass drum-rest.

  The usual two-voice drum notation interleaves snare and bass drum in one
  voice, with no rests, which is not what the page shows. Copy the page:
  hi-hat in voice 1, the snare line in voice 2, the bass drum in voice 3, each
  layer's rests written, the stems of 2 and 3 down. A fill is the same. Where
  snare and bass drum share stems for a few strokes and a tom follows alone
  after rests, the tom goes in voice 3, with the rests before it hidden.
* **A sound the kit lacks is added to the kit** at the line the copyist uses -
  a tom in the second space, for example. It plays only once it is in the kit,
  and `set_score_drum_kit` adds it from its pitch, its line and its name.
* **A fill's triplets keep their 3 over the heads.** A copyist often writes
  each 3 above the notes while the stems point down. The engraver puts the
  number on the beam side, under the staff, unless told otherwise. Write
  `{3:2u ...}`: a tuplet's number goes where the page prints it.

## Laying out a jump: segno, Fine, To Coda and the Coda

A part read by one player has to be readable at the jump. Lay every jump out the
same way:

* **The segno** is the segno symbol as staff text in a circle, on the first
  note of its bar.
* **Fine** is bold staff text in a box, over the bar where the music stops.
* **To Coda** is bold staff text in a rounded box, over the last note played
  before the jump out.
* **D.S. (or D.C.) al Coda / al Fine** stands to the right of the bar line it
  jumps from, which is a double bar - not above the bar. Write it as a jump
  (MuseScore's `Jump`, jumping to the segno or the start, playing until the
  coda or the Fine, continuing at the coda) rather than as plain text, so
  MuseScore plays the repeat as well as printing it. The jump finds its way by
  markers: each sign above also carries an invisible MuseScore `Marker` with
  the label the jump names (segno, fine, coda, codab), which is what makes the
  playback follow it while the page shows the staff text.
* **The space it stands in is a horizontal frame** of about 20 spaces after
  that bar, ending the system with a line break; a second frame of about 10
  spaces opens the next system, so the Coda starts indented and the boxed
  **Coda** label stands in that indent.
* **No courtesy signature before the jump.** When the Coda changes key or
  metre, the courtesy signature MuseScore draws at the end of the jump's system
  would sit between the bar line and the words: keep it, but invisible.
* **When the jump's system is full** MuseScore puts the frame on a line of its
  own and the words hang off the page. Break the system a few bars earlier.
* **A jump from the last bar of the part** (D.C. al Fine at the very end) needs
  no frame: put the words under the final bar.

`lay_out_score_jumps` writes all of this into a finished `.mscz`: give it the
bars of the signs the page has - `segno_bar`, `fine_bar`, `to_coda_bar`,
`jump_bar`, `coda_bar` - and it chooses the jump's words, target and end from
them (D.S. when there is a segno, al Coda when there is a Coda). The signs go
into the extracted parts as well, linked to the score's. Where MuseScore's
command line is available it lays out the score and each part, and breaks the
system before the jump where the frame went onto a line of its own. Bars count
the real bars, a multi-bar rest counting as the bars it stands for; running it
again adds nothing that is already there.

Where the page omits a sign the score needs - a To Coda the original forgot -
enter everything else and say which sign is missing, for the player to add.

## A doubtful head is settled by a certain one, not by a better measurement

On a photographed page half a step of absolute error is normal, and a head that
lands between two steps cannot be measured out of it: measuring it again, or
more carefully, returns the same half step. What settles it is another head in
the same bar or the next whose pitch is **certain** - one with a ledger line
struck through it, or sitting plainly in a space - measured the same way. The
two carry the page's error equally, so the distance between them is exact even
where neither position is.

`Reading.ruled_by` says whether the reading was ruled by the lines printed
beside the head or by the fitted page staff. A page-ruled reading is doubtful
however clean its numbers look: the offset is near zero and the ledger count
agrees, because the count and the measurement were ruled by the same bad line,
and the answer is a clean third out. Where several come back page-ruled, crop
the passage and read it by eye rather than collecting more of them.

## Four things a part hides from every check but the page

These are errors a finished transcription of a scanned part can still contain.
None of them is visible from inside the score: the file adds up, validates,
renders and plays with all four in place.

**A system that was never entered.** A whole system, read off the scan and then
not written down. Count the systems off the page - `check_score_bars_against_page`
or `measure_score_page` - and check the
transcription has one block per system, *in order*. Count from the page, never from the transcription: a loop
over the blocks you have cannot report the block you do not. On a part the
page-wide `barlines()` finds nothing, because a part's bar lines stop at their
own staff; use `staff_barlines(index)`. A staff the detector invented closes no
bars, which is how you tell it from a system.

**An ending that covers more than one bar.** A 1ª volta over three bars, or
over a two-bar rest, is *one* ending three bars long - not an ending on its
first bar. Write `EndingSpec(type="start")` on the first bar and
`EndingSpec(type="stop")` on the **last**, and put the repeat bar line on that
last bar too, not after it. Getting this wrong is silent: the file renders a
tidy one-bar bracket and the player repeats the wrong music.

**A cue is notes, not a label.** `Hr. I` or `Viol. I` over a rest means the
engraver printed the other instrument's line in small type so the player can
find the entry. Write it with `EventSpec(cue=True)` - the notes, in their own
voice, over the player's own whole-bar rest. A text label alone loses the only
part of a cue that is any use.

**A multi-bar rest is one bar on the page and several in the file**, and an
engraver's grouping of them is not MuseScore's: MuseScore breaks a group at a
rehearsal mark or a double bar. So a printed-bar total and a score's bar count
never match, and comparing them proves nothing. Compare system by system.

## Transposing a part: the same file, not a second one

A part wanted in another transposition belongs in the **same** MuseScore file
as a second staff, not in a file of its own. One file keeps the two readings in
step - a correction to one is made against the other in front of you - and it
is what `add_score_doubling` already does: it copies an existing staff's music
onto a new part, respelled for that instrument's transposition, in the file it
was given. Writing a second file instead leaves two copies to correct twice,
and the second one silently goes stale the moment the first is edited.

Check the transposition by what cannot lie: the **sounding** pitches must be
identical note for note, and the written spelling must differ by the same
number of fifths everywhere. Then check the key signature, which is a separate
decision: an old part that prints no key signature and writes every accidental
out should keep that in the transposition too, or the two staves follow
different conventions and one of them fills with naturals cancelling a
signature the original never had.

A transposition also **creates cancellations the original did not have.** A
change of accidental across a bar line that the original prints with a sign -
because there it is a change *to* a flat or sharp - can become, a fifth higher,
a change back to a natural, which MuseScore prints nothing for. The player then
reads a bare note right after its sharpened form. Look for every letter whose
accidental changes across a bar line in the transposed staff and give it the
courtesy sign the original would have printed; `validate_score_document` reports them as
`ACCIDENTAL_CANCELLED_WITHOUT_A_SIGN`.

On the finished `.mscz`, these checks are tools. `check_score_transpositions`
compares each staff with the first: the same sounding notes, lengths and ties,
the same letters in concert pitch, each note written the way its own instrument
writes it, the same marks. `check_score_courtesy_accidentals` lists the
cancellations with nothing printed, and `add_score_courtesy_accidentals`
prints them, in the score and in its extracted part. `clear_score_key_signature`
takes a key signature off a staff that should have none, printing the flats and
sharps it covered, in the part as well.

## Adding the finished part to a score that already exists

A transcription is usually wanted *in* a score someone has already corrected by
hand, beside the parts it plays with. Rebuilding that score from the new
material loses the hand corrections, the page setup and the parts already
extracted from it, so the new staves go **into** the file instead.

Three facts about the MuseScore file make that safe:

* **A multi-bar rest is written twice.** Each collapsed group appears as one
  extra `<Measure>` carrying `<multiMeasureRest>N</multiMeasureRest>`, on top of
  the N real bars. So the `<Measure>` count is not the bar count - a part of 300
  bars with 50 collapsed groups has 350 of them - and a bar number taken from
  that count is wrong by as much as the rests are long. Take the real count from
  the MusicXML export, or by skipping every measure with that child. Those extra
  measures can simply be **deleted**: MuseScore rebuilds them on load, which is
  what lets a staff of 300 bars be put beside one written as 350.
* **Parts keep their ids; staves are numbered by position.** An extracted part
  (an `Excerpt`) points at its `<Part id=…>` by `initialPartId`. Leave the old
  parts' ids alone and give the new ones fresh numbers, and every part already
  extracted still works, however the staves are reordered. Only the score-level
  `<Staff id=…>` attributes have to be renumbered, top to bottom.
* **The title frame belongs to whichever staff is first.** The `VBox` with the
  title, subtitle and composer is written inside the first `<Staff>` only. Put a
  new staff above it without moving the frame and the score loses its title
  page.

Five more things go wrong after the splice rather than during it:

* **Marks for the whole score come once.** Rehearsal letters, tempo words and
  the like belong to the score, not to a staff. The score being added to
  already has them; written again into the new staves they arrive as a second
  set, and the full score prints each letter once per set. Write them into the
  new MusicXML only when building a new score.
* **A hidden staff's copy of the letters prints on the staff below it.** A
  score whose parts were imported can keep a copy of the letters on a hidden
  staff; while nothing visible follows that staff, nobody sees it. Put a new
  visible staff under it and every letter prints twice, the second time over
  the new staff. Place the new staves above such a staff
  rather than at the bottom, and render the page to count the letters.
* **Parts made before the splice do not learn about it.** An extracted part
  carries its own copy of the score's marks, made when it was extracted. A mark
  that exists only on the new staves never reaches it, and a mark deleted from
  the old staff - tidying up a duplicate - disappears from that part too. After
  adding staves, open every existing part and check its rehearsal letters, or
  regenerate it.
* **A part can stop a bar short of the score.** A copyist leaves off the final
  hit every other part plays, or stops at the double bar before it. The splice
  refuses staves whose bar count differs from the score's, and it is right to:
  enter the missing bar as a rest, and name it when handing the file over as a
  question for the musician - the page gives no reading of it at all.
* **A new transposition can bring a key signature.** Adding the same music for
  another instrument through MuseScore gives the new staff whatever key MuseScore
  derives for it, and an old part that prints none can come back with one flat
  in the new copy. Check the key signature of every transposed staff against
  the convention of the others.
* **A double bar before a key change can belong to the layout.** With the style
  setting `keySigCourtesyBarlineMode` at 2, MuseScore draws a double bar line
  before a key change only where the change opens a system, after a courtesy
  key signature, and a single one where it falls inside a line. The file holds
  no bar line there, so the new staves, which move the system breaks, add or
  take away the double bar. The splice lists those key changes. Where the page
  prints a double bar, write it into the bar before, so that it stays put.

Build the new staves by writing MusicXML and letting MuseScore convert it: the
slurs, ties, voltas, repeats and cue notes then come out in MuseScore's own
spelling rather than a hand-written approximation of it.
`add_score_parts_from_musicxml` does all of this - the conversion, deleting the
collapsed measures (moving a bar line stored in one to the bar it closes), fresh
part ids, renumbered staves, the title frame and the score's own letters,
voltas and repeats moved onto the new first staff, the staff that repeats the
system marks (`SystemObjects`) followed to its new number - and refuses new staves
whose bar count differs from the score's. `add_score_rehearsal_marks_to_parts`
then gives every extracted part the letters it is missing, linked to the
score's. Then check two things
before handing the file over - that the new staves still say what the
transcription says, bar by bar, and that the staves you did **not** touch are
byte-for-byte what they were.

## What a reader corrects, and the check that finds it first

A finished transcription handed to a musician comes back corrected. On a part
read off a photographed page the corrections fall into a few kinds, and most of
the kinds can be found before handing the part over:

* **A mark entered by bar instead of by note.** A table keyed by bar puts every
  mark on the downbeat. A dynamic belongs under the note it applies to, and in
  a bar that opens with a rest that is a beat or two later - `DYNAMIC_ON_A_REST`.
  A hairpin begins under the first note it shapes and ends at its point, often a
  bar or two on, and its open end is where the music gets louder - entered as
  "the bar it is in" it takes exactly one bar, `HAIRPIN_FILLS_ONE_BAR`. A fermata
  goes over the event it is printed over, which on a bar of one note and two
  rests is usually the last rest.
* **A mark that closes a multi-bar rest.** A double bar line printed after a
  multi-bar rest belongs to its last bar. A table that keys the rest by the bar
  it starts on puts it on the first.
* **An accidental the page prints and the rules do not.** An older engraver
  reprints the sign after a change of accidental in the previous bar, and
  repeats a flat later in the same bar. MuseScore draws neither unless told, so
  enter them (`%` in the measure notation). A note whose letter changes across
  the bar line with no sign entered is reported: either the sign is on the page,
  or the note did not change and the arc read as a slur is a **tie** - a tied
  note carries its accidental over the bar line without repeating it
  (`ACCIDENTAL_CANCELLED_WITHOUT_A_SIGN`). Inside the bar it goes the other
  way: a natural the copyist writes once lasts to the bar line, and a
  transcription entered note by note puts the key's sharp back on the next note
  of that letter (`ACCIDENTAL_NOT_CARRIED`).
* **A note read as the one before it.** A repeated rhythm invites reading a
  repeated pitch, and a second ending that starts like the first invites
  copying the first. Both are read note by note; a second ending is the place a
  composer changes the line, and a reprise that disagrees with its first
  statement is a reason to re-read both, not to copy one over the other. Run
  `check_score_reprises` on a single part too: it names the bar and its
  restatement where they differ. A restatement moved bodily - a last chorus
  a semitone lower, after a key change - is a second reading as well, often
  the only one a light-music part has: the check compares it under that
  interval and gives the pitches the first statement says it should have.
* **A curve read as a tie copies its note.** A tie's second note is the first
  note again, so a curve taken for a tie hands the reader a pitch without
  reading it. Before writing a tie, look at where the second head sits: on
  another line or space, the curve is a slur and the head is a new note.
* **Marks copied into a reprise.** The restatement's slurs and accents are
  read off its own bars, never copied from the first statement: a copyist
  phrases the two differently as often as not. The other way round, a
  restatement that lacks an accent its first statement has is more often an
  accent missed than one the copyist left out: look at both bars on the page.
  `check_score_reprises` lists these as `mark_differences`.
* **A word alone above the staff.** A word with no rehearsal mark or dynamic
  beside it - "in 2", "solo", "a tempo" - is easy to pass over once the notes
  of the system are in. Before leaving a page, read every word on it once more
  and find each in the file.
* **A tempo mark on a rehearsal mark's beat.** MuseScore prints both at the
  start of the bar, one over the other. A player's part puts the tempo mark
  beside the box: place it on the next subdivision of the bar.
* **A hairpin that reaches a note.** MuseScore ends a hairpin just before the
  note on its end beat. A hairpin that runs under a note on the page therefore
  ends one subdivision after that note starts, not on it.
* **A repeat that opens and never closes.** A forward repeat sign closes later,
  usually at the end of the passage and often under first- and second-ending
  brackets; a transcription that enters the sign that opens it and misses the
  rest plays the passage once. `REPEAT_NEVER_CLOSED` and `ENDING_NEVER_CLOSED`
  in validation say so.
* **A short note inside a figure.** A sixteenth rest and a sixteenth where two
  eighths were expected still add up, so the bar's arithmetic does not catch
  it: count the strokes on each stem and look for the small rest.
* **A ledger line through a hollow head.** The oval's own outline hides the
  stroke through its middle, so a minim on a ledger line reads as hanging below
  it, a third low. And "no ledger line" is never a finding from a coarse crop:
  zoom until the stroke either is or is not there.
* **Words the other part has.** A *rit.* missing from one part and present in
  the companion part is far more likely missed than absent. The companion
  part's words are a checklist for the part being read.

When a corrected part comes back, measure the page reader on it too:
`evaluate_score_reading` with the page and the corrected `.mscz` says how much
of the part the reader found, and on what kind of page and whose hand it does
well or badly - the number every change to the reader is judged by.

Before handing a part over, run `check_score_reading_risks` with the page. It
ranks the notes to look at again: a double bar the music runs through, a sharp
printed on a note that is already sharp, notes on ledger lines above the staff,
hollow heads, invented metres and multi-bar rests. Re-read those first, then
walk the proof sheet.

To compare a corrected file with the transcription, read both back as measure
notation - `read_score_file_notation` for the corrected `.mscz`,
`get_score_notation` for the canonical document - and compare the lines bar by
bar: a corrected note is a one-token difference, and nothing else in the bar
hides it. The lines come with each bar's marks (dynamics, words, hairpins,
rehearsal marks, repeats), so those are checked against the page too.

Before handing a part over, proof it against its page with
`proof_score_against_page`: one image per page, each system of the page with
the same bars of the transcription engraved under it. Reading two lines that
should be the same, one above the other, finds what the checks cannot: a note
a step out, a rest left out, a repeat in the wrong bar, a word missing. Walk
every pair, not only the ones it marks in orange.

To correct a finished `.mscz`, give the corrected bars to
`correct_score_file_measures`. Give a mark that is wrong or missing (a
dynamic, a word, a hairpin, a repeat, a rehearsal number) to
`edit_score_file_marks`. Do not rebuild the file and do not edit its XML. Only
what is named changes, and the layout the musician set stays as it was.

None of the first three is a reading error; they are what the table format does
to correct readings, which is why a check can find all of them and a closer look
at the page finds none.

## What the engraver does every time

These are habits of the printed page rather than facts about one piece, and
between them they are behind many of the corrections a reader makes. Each is
worth checking on the first page and then applying everywhere.

* **A tuplet bracket is not a slur.** The bracketed 3 says what the rhythm is.
  Whether the three notes are also slurred is a separate mark, drawn separately,
  and often absent. Adding an arc because a triplet is a triplet puts a wrong
  slur on every triplet in the score.
* **A phrase mark closes on its arrival note, and the arrival note is usually
  the first note of the next bar.** A slur that runs from the middle of one bar
  to the downbeat of the next is the commonest shape on an orchestral page. A
  transcription that keeps each slur inside its own bar is wrong about nearly
  all of them, and wrong in a way no self-comparison will report.
* **Two players on one staff are two voices whenever their rhythms differ.**
  Horns 1.2, trombones 1.2, a divided string section: where the parts move
  together they are one stem with two noteheads, and the moment one holds while
  the other moves they are two voices - which means the silent voice needs its
  written rests. A divided section under a tremolo is two voices each with its
  own stroke, not one chord with one.
* **The slur over a run closes at the end of the run.** The small notes printed
  after it start their own slur into the note they decorate. Carrying the run's
  arc through the grace notes to the following note is one slur where the page
  has two.
* **A long note on the timpani is a roll**, printed with the strokes on the
  stem, not a tied note.
* **A chromatic run is dotted on every note.** If the first note of the run
  carries a staccato dot, they all do.
* **Rests fill to the beat.** A note on the last quarter of a beat is written
  after a rest that reaches it - `r:3/4 x:1/4`, not `r:1/2 x:1/2` - and the
  difference is visible on the page as the position of the note head.
* **Do not invent an accent.** A figure that sounds accented is not an accented
  figure. If the wedge is not printed, it is not there.
* **A tie and a slur are the same curve.** Between two notes of the same pitch
  the page cannot tell you which one it is - and the two mean different things,
  one note held or two notes played. The evidence is always somewhere else:
  the same passage printed again, or a part doubling this one.
* **A tempo marking is not a place to put a heading.** In MuseScore only a
  tempo element carries a playback speed, so the quickest way to make a bar
  play at the right tempo is to type a tempo marking there - and if the bar
  already had a printed word, that word is gone. The page's heading and the
  performance tempo are different things and both belong in the file: keep the
  printed text and set the speed on it with *Follow text* turned off, so the
  number no longer depends on what the word says. Check the headings against
  the page after any tempo work.
* **A word does not have to sit in the same bar both times.** An expression
  mark can be printed under the last note of one bar the first time and under
  the downbeat of the next at the reprise. Read where it is; do not align the
  two statements by symmetry.
