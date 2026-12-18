# Instrument Replacement, Transposition, and Range Validation

## Written-to-sounding convention

`TransposeSpec` follows MusicXML/MuseScore written-to-sounding semantics. A B-flat clarinet therefore has a negative chromatic interval: its sounding pitch is lower than its written pitch.

For source transposition `S` and target transposition `T`, preserving sounding pitch requires this written interval:

```text
written interval = S - T
```

The implementation tracks both chromatic semitones and diatonic scale steps so the result can preserve musical spelling instead of operating as MIDI-only transposition.

## Canonical replacement

```text
replace_score_instrument(
    document_id="...",
    part_id="...",
    target_instrument="baritone-saxophone",
    preserve="sounding_pitch",
    expected_revision=...,
    transpose_harmonies=true,
    instrument_changes_policy="preserve",
    range_tier="standard",
    range_policy="report"
)
```

When `preserve="sounding_pitch"`, the replacement engine can update:

- written pitches;
- key signatures;
- chord-symbol roots and bass notes;
- clefs;
- instrument name and abbreviation;
- MuseScore and MusicXML instrument identifiers;
- playback metadata;
- instrument transposition;
- written and sounding range metadata.

The operation compares sounding MIDI before and after replacement and reports mismatch count.

`preserve="written_pitch"` changes instrument metadata without rewriting the notation, so sounding pitch can change.

## Mid-score instrument changes

`instrument_changes_policy="preserve"` keeps existing mid-score changes. Events after a preserved change are evaluated against that change's transposition instead of being blindly rewritten as if the base instrument still applied.

`instrument_changes_policy="replace_all"` removes existing changes and treats the target as the instrument for the full part. Use this only when the musical intent is to replace the complete doubling plan.

## Harmony transposition

With `transpose_harmonies=true`, chord-symbol roots and optional bass notes follow the same diatonic/chromatic interval as the written notes in the corresponding instrument region.

## Range tiers

Profiles can define separate written and sounding ranges for:

- `absolute`: physical/extended outer limit represented by the profile;
- `standard`: practical default validation range;
- `comfortable`: conservative tessitura suitable for routine writing.

Not every catalog entry has a distinct value for every tier. Missing absolute data falls back to the standard profile where appropriate; missing comfortable data is reported as unavailable rather than invented.

## Range policies

`range_policy` controls what replacement does when notes exceed the selected range tier:

- `report`: default; keep notation unchanged and return diagnostics;
- `fail`: reject the replacement when the selected range would be violated;
- `suggest_octaves`: preserve the score and return possible octave moves;
- `auto_octave`: explicitly opt in to applying octave fitting.

`auto_octave` is deliberately not the default because register is an orchestration decision. Moving a note by an octave changes sounding pitch, voice leading, blend, and balance even if it makes the pitch physically playable.

## Native MuseScore replacement

For a currently open score, the bridge can call MuseScore's native instrument replacement API through:

```text
replace_current_musescore_instrument(
    part_index=0,
    target_instrument="baritone-saxophone"
)
```

MuseScore's `Score.replaceInstrument` is present on 4.7.7 and 4.7.8, and was reported absent on 4.7.4 to 4.7.6 (see [../COMPATIBILITY.md](../COMPATIBILITY.md)); ask `get_musescore_capabilities` with the score open before relying on it. This path is useful for a score that is not bound to a canonical document. For automated transcription and repeatable transposition, prefer canonical replacement first, then synchronize or export.

## Verification checklist

For a transposing-instrument GUI test, verify all of the following in both concert-pitch display states:

- written note spelling;
- sounding playback pitch;
- key signature;
- clef;
- instrument name;
- `tpc1`/`tpc2` behavior after save and reopen;
- native playback sound;
- range report;
- mid-score instrument changes where present.
