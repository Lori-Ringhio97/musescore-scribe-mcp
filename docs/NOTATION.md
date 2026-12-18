# Writing a measure as one line of text

A full score is tens of thousands of notes. Entering them as JSON event objects
works and is slow to write and slower to check: a bar of eight notes with a slur
and a triplet is a page of nesting, and the duration arithmetic disappears into
it. This notation is the same bar in one line:

    {3:2 e6:1/8 d6:1/8 e6:1/8} d6:1/8( c#6:1/8)

`enter_score_measures` takes a page of such lines, keyed by measure number, and
enters them into a part in one checked patch; `parse_measure_notation` reads one
line and hands back the canonical events the patch tools take. Either way the
notation is a way of *writing* a measure, not a second score format. Nothing is
stored in it.

It was written for full orchestral scores.

## Why every token carries its own duration

    d5:3/8

not "a dotted quarter". A duration written as a fraction of a whole note is the
value the score model stores, so nothing is inferred, and - the point - a bar
that does not add up is visible in the line before it is sent:

    d5:3/8 e5:1/8 f5:1/2      1/2 too long in 2/4, and you can see it

Pass `expected_duration="2/4"` and the tool says so outright: `fills_measure`
false, `short_by` the difference. A bar that does not add up is the most common
transcription error and the cheapest one to catch here, before it becomes a
measure whose notes have all shifted one eighth to the left.

Dots are written into the fraction rather than as a separate flag, for the same
reason: `3/8` is arithmetic, `1/4.` is a convention to remember. The event still
comes back with `dots: 1` and `notated_duration: "1/4"`.

## The grammar

    PITCHES:DURATION[FLAGS]

Tokens are separated by spaces. That is the whole grammar, plus tuplet braces.

### PITCHES

| written | means |
| --- | --- |
| `r` | a rest |
| `d5` | D in octave 5 (`4` is the octave of middle C) |
| `d#5` `e_5` | sharp, flat |
| `d##5` `e__5` | double sharp, double flat |
| `fn4` | natural, forced against the key |
| `c4,e4,g4` | a chord: one event, several pitches |
| `c4,e4~` | a chord that ties only its E and moves the C |
| `c4+,e4` | the arrival of such a tie |
| `e5^1`, `a3^0,e4^2`, `d4^0^(4)` | the finger printed at that note; two at one note |
| `x` | an unpitched percussion note (the part's default sound) |
| `x@tambourine.hit` | the same, naming a sound from the percussion catalog |

A percussion sound's staff line comes from the catalog, which describes a
five-line drum staff. On a staff declared with one line every sound is written
on that line instead, because one line is one position; see the MusicXML
section of `docs/ARCHITECTURE.md` for why the two differ.

### NOTEHEAD

`PITCHES:DURATION[FLAGS][=HEAD]` - the head is named in full after `=`, because
there are twenty of them and a flag letter each would be unreadable:
`normal`, `x`, `circle-x`, `diamond`, `triangle`, `inverted-triangle`, `slash`,
`slashed`, `back-slashed`, `cross`, `square`, `circled`, `do`, `re`, `mi`,
`fa`, `so`, `la`, `ti`, `none`. MusicXML spells two of them with a space
(`inverted triangle`, `back slashed`); a token cannot hold a space, so the
notation writes them with a hyphen, both ways.

| written | means |
| --- | --- |
| `e5:1/32H=open-diamond` | a harmonic: the circle above, a hollow diamond head |
| `e5:1/8=filled-diamond` | the same head, filled in |
| `e5:1/8=diamond` | the head, with the fill left to the reader |

`open-` and `filled-` matter because a reader fills a head by duration unless
the file says otherwise: a diamond on a demisemiquaver comes out solid, where
an engraved harmonic is hollow whatever the note is worth.

### DURATION

A fraction of a whole note: `1/1`, `1/2`, `1/4`, `3/8`, `1/8`, `3/16`, `1/16`,
`1/32`, `1/64`. Inside a tuplet it is the *written* value; the sounding value is
scaled for you.

### FLAGS

Any number, any order, straight after the duration.

| | | | |
| --- | --- | --- | --- |
| `>` | accent | `^` | marcato |
| `!` | staccato | `_` | tenuto |
| `~` | tie starts here | `+` | tie ends here |
| `(` | slur starts here | `)` | slur ends here |
| `F` | fermata | `T` | trill |
| `P` | tremolo (3 strokes) | `H` | natural harmonic |
| `v` | up-bow | `b` | down-bow |
| `%` | print the accidental anyway | | |
| `G` | grace, slashed (acciaccatura) | `g` | grace, unslashed (appoggiatura) |
| `u` | force stem up | `d` | force stem down |

An unknown flag is an error, not a shrug. A silently dropped flag is a mark that
was on the page and is not in the score - the same class of loss the fractions
are there to prevent.

`%` is worth its own line. The pitch alone does not carry a printed accidental:
a natural the key already implies will not be drawn unless it is asked for, and
a printed score does ask for it - after a flat earlier in the bar, or in another
octave, an engraver reminds the player. Those reminders are on the page, so they
belong in the transcription.

### A tie on one note of a chord

`~` and `+` as flags belong to the whole event, which is right for a single
note and wrong for the chord an engraver ties on one note only - the horn that
holds its C while the third steps up:

    e4,c5~:3/8   f4,c5+:1/8

The C is tied across the bar line and the E is restruck. Written as a flag
(`e4,c5:3/8~`) the tie would be on both notes, and the arrival would then have
one tie ending on a note nothing was tied to - which the validator reports
rather than letting the exporter draw a tie to nowhere.

`v` and `b` are the bowings, and they are written as MusicXML `<technical>`
marks rather than articulations, because that is where a reader looks for them.

### Tuplets

    {3:2 d5:1/8 e5:1/8 f5:1/8}

"Three in the time of two". Each token's duration is what is printed; the
sounding duration is multiplied by `normal/actual`, which is what MusicXML
writes as `<time-modification>`. Every note of the group carries the ratio.

    {3:2u x:1/16d x:1/16d x:1/16d}   the 3 printed above the notes
    {3:2d c5:1/8 d5:1/8 e5:1/8}       the 3 printed below them

A letter after the ratio puts the number where the page puts it. Without one
the engraver chooses the beam side - under a drum fill whose stems point down,
where a copyist writes the 3 over the heads. MusicXML writes it as
`placement` on the tuplet; MuseScore's import drops it, and the export puts it
back into the `.mscz` (`src/score/tuplets.py`).

### Grace notes

    c#5:1/16G d5:1/4

A grace note takes no time from the measure: it keeps its written duration, its
offset is the offset of the note it leans on, and the bar still adds up to a
quarter. A run of them works the same way:

    a4:1/64g bn4:1/64g c#5:1/64g d5:1/4

To slur the run onto its note, open on the first grace and close on the note:

    a4:1/64g( bn4:1/64g c#5:1/64g d5:1/4)

### Chord symbols

    [Cm7] c4:1/2 [F7/A] a3:1/4 [Bb] b_3:1/4

A symbol in square brackets is written where it starts, before the note it
stands over, in lead-sheet spelling: `b` and `#` for the root and the bass
(`[Bb7/D]`, `[F#m7b5]`), not the `_` of a note's flat. It is not an event: it
comes back under `harmonies`, ready for the `upsert_harmony` patch operation,
and the reader that returns events only refuses a line that holds one rather
than drop it.

| written | kind |
| --- | --- |
| `[C]` `[Cmaj]` | major |
| `[Cm]` `[C-]` | minor |
| `[C7]` | dominant |
| `[Cmaj7]` `[CM7]` `[C^7]` | major-seventh |
| `[Cm7]` `[C-7]` | minor-seventh |
| `[Cm(maj7)]` | major-minor |
| `[Cdim]` `[Co]`, `[Cdim7]` `[Co7]` | diminished, diminished-seventh |
| `[Cm7b5]` `[Cø]` | half-diminished |
| `[Caug]` `[C+]`, `[C7#5]` | augmented, augmented-seventh |
| `[C6]` `[Cm6]` | major-sixth, minor-sixth |
| `[C9]` `[Cmaj9]` `[Cm9]` `[C11]` `[Cm11]` `[C13]` | the ninths, elevenths, thirteenth |
| `[Csus4]` `[Csus]` `[Csus2]` `[C5]` | suspended, power chord |

Any other suffix is kept as written, with MusicXML kind `other`, so the
symbol prints as the page has it.

## key_fifths is not optional

    parse_measure_notation("f5:1/4", key_fifths=2)   ->  F sharp 5
    parse_measure_notation("f5:1/4")                 ->  F natural 5

MusicXML pitch is absolute: `<step>F</step>` with no `<alter>` is F natural
however many sharps the key signature has. So the key has to be applied when the
text is read, or every unmarked F in a two-sharp part comes out a semitone flat.
That error is invisible - the note is on the right line of the staff, the bar
adds up, nothing is malformed - and audible. Pass the part's **written** key:
the transposing instruments have their own, and a clarinet in A reading a
concert-D score is not in the score's key.

`fn5` forces the natural back where the page prints one.

## Two voices on one staff

Call the tool once per voice and concatenate the event lists:

    parse_measure_notation("d5:1/4 e5:1/4", voice=1)
    parse_measure_notation("b4:1/2",        voice=2)

Each voice starts its own clock at the beginning of the measure, which is what
makes the second call independent of the first. Voices are 1-4.

## What the tool returns

```json
{
  "notation": "d5:3/8 e5:1/8",
  "events": [ { "id": "m-001", "kind": "note", "offset": "0/1",
                "duration": "3/8", "notated_duration": "1/4", "dots": 1,
                "pitches": [ { "step": "D", "alter": 0, "octave": 5 } ],
                "voice": 1, "staff": 1 }, ... ],
  "event_count": 2,
  "grace_count": 0,
  "total_duration": "1/2"
}
```

The events go straight into the `replace_measure` or `upsert_event` operations of `apply_score_patch`. Ids are
sequential from `event_id_prefix`, so pass the bar number and a reading stays
traceable to the bar it came from.

## Reading a measure back

The notation goes both ways. `get_score_notation` writes a canonical score's
measures back in it, and `read_score_file_notation` does the same for a
`.mscz` - a score a musician has corrected by hand - after MuseScore converts
it. Each measure comes back as one line per voice, with the part's key at that
point:

```json
{"number": 19, "voices": {"1": "a4:1/8 r:1/8 r:1/4 d5:1/8 r:1/8 g4:1/8 r:1/8"}}
{"number": 14, "voices": {"1": "c5:1/8 r:1/8 r:1/4 r:1/2"}, "key_fifths": 0, "time": "4/4"}
```

A line parses back to the same events, so correcting a bar is: read the line,
change it, parse it, patch it. It is also the cheap way to compare a
transcription with the corrected file bar by bar - a few hundred characters
where the JSON is pages. Whatever the notation has no token for - lyrics, a
glissando, an ornament other than a trill - is listed under `omitted` for that
measure rather than dropped without a word, and dynamics and words, which are
directions rather than events, come back beside the lines under `marks`
(`include_marks`). Stem directions are
left out unless asked for: a score that has been through MuseScore carries one
on every note.

## Where it sits in a transcription

Measuring the page (`docs/OMR.md`) says which steps carry a notehead. This says
what the notes are. The order that worked - all of it, then the details - is in
`docs/TRANSCRIBING.md` and in the `musescore://workflow/pdf-transcription`
resource.

The Python behind the tool is `src/score/notation.py`; `measure_events` and
`voices` are importable if you would rather build a score by script than through
the protocol.
