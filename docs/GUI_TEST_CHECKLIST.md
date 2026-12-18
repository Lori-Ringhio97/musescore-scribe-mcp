# MuseScore GUI Acceptance Checklist

Headless tests cannot validate the exact MuseScore build, UI state, playback
engine, or plugin host on the target computer.

Most of this is automated: run
`python scripts/gui_runtime_test.py` against a running MuseScore first, and see
[../GUI_TEST_RESULTS.md](../GUI_TEST_RESULTS.md) for what that covers. This
list is for what a program cannot judge - how the score *looks* and *sounds* -
plus the environment-specific checks worth doing on a new machine.

## Installation and connection

- [ ] Plugin appears in **Plugins > Manage plugins**.
- [ ] Plugin enables and starts without a QML error.
- [ ] `connect_to_musescore` succeeds.
- [ ] `get_musescore_status` reports the expected protocol and current-score state.
- [ ] `get_musescore_capabilities` reports live chunks, file lifecycle, and native replacement capabilities expected for the installed build.

## Direct live notation

- [ ] Create a score with at least flute, B-flat clarinet, horn in F, E-flat saxophone, piano, strings, and percussion.
- [ ] Start `mode="direct"` with a clean score.
- [ ] Insert notes, rests, chords, four voices, multi-staff piano, unpitched percussion, dynamics, text, rehearsal marks, and tempo.
- [ ] Confirm only the changed measure range is rebuilt after a patch.
- [ ] Confirm an identical retried live chunk is not duplicated.
- [ ] Confirm undo restores the prior visual range as one logical command. The
      bridge wraps each write in a single MuseScore undo transaction, and
      dispatches the score's `action://notation/undo`; a plain `undo` is not a
      registered MuseScore action, and on 4.7.6 `action://undo` is not passed
      on for a plugin, so either would do nothing.

## Transposing pitch correctness

For B-flat, E-flat, and F instruments:

- [ ] Written note matches canonical spelling with concert pitch display OFF.
- [ ] Concert spelling matches expected pitch with concert pitch display ON.
      Switch it with MuseScore's own Concert pitch button: 4.7.5 to 4.7.8 do
      not run the concert-pitch action for a plugin.
- [ ] Playback pitch equals canonical sounding MIDI.
- [ ] Save the score as MSCZ **from MuseScore's own File menu**, close it, reopen
      it, and verify the spelling and playback are still correct. The bridge
      cannot do this: MuseScore's plugin API can neither write an MSCZ nor close
      a score (see [../COMPATIBILITY.md](../COMPATIBILITY.md)).
- [ ] Replace instrument while preserving sounding pitch and verify written interval/key update.

## Adaptive and fidelity behavior

- [ ] A direct-safe range causes `adaptive` to select direct synchronization.
- [ ] A range containing a tuplet/slur/hairpin/harmony causes `adaptive` to select fidelity before opening the session.
- [ ] Fidelity mode opens the generated MusicXML and preserves the represented advanced notation.
- [ ] Opening a second document: the bridge refuses with `SCORE_ALREADY_OPEN`
      while a score is on screen, because MuseScore would otherwise hand it the
      wrong score. Close the score in MuseScore, or restart MuseScore, and verify
      the retry succeeds.

## Orchestral structure

- [ ] Duplicate instruments remain in score order with correct names/abbreviations.
- [ ] Part groups/brackets are reasonable after MusicXML import.
- [ ] Multi-staff instruments use the expected staff count and clefs.
- [ ] Percussion staff and unpitched playback mappings are acceptable.
- [ ] Divisi/multiple voices remain rhythmically aligned.
- [ ] Mid-score instrument changes display and play as expected after fidelity import.

## File lifecycle

- [ ] Save current score.
- [ ] Save As to an allow-listed path.
- [ ] Export PDF and MusicXML.
- [ ] Close/reopen without losing notation.
- [ ] Export MusicXML, call `import_musicxml`, and compare the canonical structure.

## Recovery

- [ ] Create a checkpoint.
- [ ] Apply a visible edit.
- [ ] Restore the checkpoint and resynchronize.
- [ ] Simulate an MCP/WebSocket disconnect, reconnect, and confirm no duplicated write.

Record MuseScore version, operating system, Python version, and any failed item in the release test notes.
