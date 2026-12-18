# Canonical Score Schema

The canonical schema is defined by Pydantic models in `src/models/score.py`. Retrieve the current JSON Schema through the MCP resource `musescore://score/schema` or the tool `get_score_schema`.

## Addressing model

A notation event is addressed by:

- `part_id`: stable canonical part ID;
- `measure_number`: printed/canonical measure number;
- `staff`: one-based local staff number inside the part;
- `voice`: one-based voice number from 1 through 4;
- `offset`: rational distance from the beginning of the measure.

This address does not depend on the current MuseScore selection or cursor.

## Rational durations

Durations and offsets are strings measured in whole notes:

| Notated value | Canonical value |
|---|---|
| whole | `1/1` |
| half | `1/2` |
| quarter | `1/4` |
| eighth | `1/8` |
| sixteenth | `1/16` |
| triplet eighth performed duration | `1/12` |

A tuplet event can carry both its performed `duration` and its `notated_duration` plus a `tuplet` ratio.

## ScoreSpec

Top-level fields include:

- document ID, schema version, and revision;
- title, subtitle, composer, lyricist, arranger, rights, and custom metadata;
- MusicXML divisions;
- default meter, key, and clefs;
- concert-pitch flag;
- ordered `parts`;
- `part_groups` for braces, brackets, and score families;
- optional layout and credit data.

All parts must use the same ordered canonical measure numbers in a conventional full score.

## PartSpec

A part contains:

- name and abbreviation;
- MuseScore instrument ID;
- MusicXML instrument sound ID;
- written-to-sounding transposition;
- MIDI channel/program or unpitched mapping;
- staff count and default clefs;
- preferred accidental policy;
- standard, absolute, and comfortable written/sounding range tiers;
- optional instrument variant metadata;
- percussion and visibility flags;
- ordered measures.

## MeasureSpec

A measure can override meter, key, and clefs and contains:

- notation events;
- directions;
- harmony symbols;
- instrument changes;
- barlines, repeats, and endings;
- implicit/pickup status;
- width and print controls;
- multi-measure rest and measure-repeat metadata.

## EventSpec

`kind` is one of `note`, `rest`, or `unpitched`.

A note contains one or more `pitches`; more than one pitch represents a chord. An unpitched event contains display pitch and optional MIDI unpitched data. A rest contains no pitch data.

Optional notation includes dots, accidental display, grace type, tuplet data, ties, slurs, articulations, ornaments, fermata, tremolo, glissandi, wavy lines, lyrics, notehead, stem, and explicit beams.

## DirectionSpec

Supported direction kinds are:

- `dynamic`;
- `words`;
- `rehearsal`;
- `wedge`;
- `octave_shift`;
- `tempo`;
- `segno`;
- `coda`;
- `dashes`;
- `bracket`;
- `pedal`.

Point directions are live-synchronized where supported. Spanning directions are carried by the fidelity path.

## ScorePatch

Patch operations include:

- metadata update;
- add, replace, or delete part;
- append or delete measure;
- replace a complete measure;
- set selected measure fields;
- upsert or delete event;
- upsert or delete direction;
- upsert or delete harmony;
- upsert or delete instrument change.

A patch contains `expected_revision`, `strict_rhythm`, and `dry_run`. For PDF transcription, enter whole bars with `enter_score_measures` (one line of measure notation per bar, see [NOTATION.md](NOTATION.md)); it builds the same `replace_measure` operations and refuses a bar that does not fill its measure. A complete measure is easier to validate and review atomically.
