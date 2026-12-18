# GUI acceptance results, 1.0.0

An automated run of `scripts/gui_runtime_test.py` against a real, visible
MuseScore Studio session, on 2026-12-18 with MuseScore Studio 4.7.8. Every
check drove the running application through the QML bridge and read the result
back out of it; nothing here is simulated. The same suite passed on 4.7.7 on
2026-11-25 (19 passed, 1 skipped), on 4.7.6 on 2026-11-07 (18 passed, 2 skipped:
native instrument replacement was reported absent there) and on 4.7.5 on
2026-10-09 (19 passed, 1 skipped).

## Environment

| | |
|---|---|
| MuseScore Studio | **4.7.8** (encoded revision `40708`), AppImage mounted by itself. The 4.7.7 run was started from a process with *no new privileges*, where an AppImage cannot mount itself, and ran it unpacked |
| Operating system | Linux 6.14, Wayland session with XWayland (MuseScore reports `Gui platform: xcb`) |
| Bridge plugin | **1.0.0**, protocol **1.0** |
| Authentication | `provisioned` - a session token substituted into the installed plugin, and required |
| Bridge address | `ws://127.0.0.1:8765` |
| Native `Score.replaceInstrument` | **present** on 4.7.7 and 4.7.8; reported absent on 4.7.4 to 4.7.6, by a reading taken at the handshake (see below) |
| Plugin can close a score | **no** on 4.7.6 to 4.7.8, as on 4.7.4 (it could on 4.7.5) - established by the run itself, which therefore restarts MuseScore between documents; that is the 8 seconds most checks take |
| Concert pitch from a plugin | **refused** on 4.7.5 to 4.7.8: `no one can handle the action: concert-pitch` |

## Result

**19 passed, 0 failed, 1 skipped.** In the full run MuseScore once came back
from a restart with a score already open, and the checks after it could not open
their documents; those six (percussion, lifecycle, fidelity, resilience, undo)
were run again by category (`--only <category>`) and passed. Their times are
from those runs: a check that has to restart MuseScore waits out the close it
cannot make first, which is the minute some of them take.

The skip is something this MuseScore does not let a plugin do, reported as a
skip with its reason rather than as a pass. Concert pitch is switched with
MuseScore's own button; `set_musescore_concert_pitch` says so rather than
claiming a switch. Native instrument replacement runs on 4.7.7 and 4.7.8 and
passes. `replaceInstrument` is a method of a score, so the check asks for it
once its own score is open; the "absent" reported for 4.7.4 to 4.7.6 was read
before a score was open and has not been measured again.

The run restarts only the MuseScore it started itself, which it marks with
`MUSESCORE_MCP_TEST_COPY=1` in the environment. An AppImage that mounts itself
runs MuseScore from `/tmp/.mount_XXXX`, where the command line no longer names
the AppImage, so the mark, not the program's path, is what tells the two apart.

On 4.7.6 MuseScore ignores a plugin's `append-measure` action and does not pass
`action://undo` on to the score. The bridge therefore appends through the
score's own `appendMeasures` and undoes through the score's
`action://notation/undo`, and the undo check passes on 4.7.6 to 4.7.8.

| Category | Check | Result | Time |
|---|---|---|---:|
| connection | bridge handshake and capabilities | pass | 0.01 s |
| security | authentication rejects a wrong token | pass | 0.00 s |
| security | oversized payload is refused | pass | 0.03 s |
| editing | create a score and write notes, rests, chords, voices, staves | pass | 0.44 s |
| editing | dynamics, staff text, rehearsal marks and tempo | pass | 56.44 s |
| transposition | written and sounding pitch for transposing instruments | pass | 22.11 s |
| transposition | concert-pitch display does not change playback | **skip** - the concert-pitch action is not run for a plugin | 3.11 s |
| multi-staff | multi-staff parts: piano, harp and a three-staff organ | pass | 8.83 s |
| percussion | pitched and unpitched percussion | pass | 1.12 s |
| ownership | managed replacement preserves manual content | pass | 8.90 s |
| ownership | destructive replacement requires confirmation and offers a dry run | pass | 8.90 s |
| transposition | native instrument replacement | pass | 9.02 s |
| lifecycle | save-as, export, close, reopen and verify | pass | 68.29 s |
| lifecycle | closing a score is never reported as done when it is not | pass | 55.66 s |
| fidelity | advanced notation through the fidelity path | pass | 9.13 s |
| resilience | reconnect after a dropped connection | pass | 0.01 s |
| resilience | a retried write is not applied twice | pass | 55.50 s |
| resilience | errors are typed rather than crashes | pass | 0.00 s |
| undo | the selection is read, and undo and redo take back one named step | pass | 55.44 s |
| connection | MCP server reaches the bridge over stdio | pass | 2.13 s |

The checks near a minute each wait out a close MuseScore does not perform
before restarting it.

## What the passes establish

**Editing.** Nine events written into a fresh score and read back: the sounding
pitches came out as `[48, 55, 60, 64, 67, 79, 81, 83]` - flute G5/A5/B5, the
piano's C4-E4-G4 chord, its voice-2 G3, and the left-hand C3 - on three staves,
in two voices.

**Annotations.** Four directions written and identified in MuseScore by element
name: `Dynamic`, `RehearsalMark`, `StaffText`, `Tempo`, the tempo at the
value MuseScore derives from the beat unit.

**Transposition.** 37 events across the transposing parts, each written on middle
C; every part's sounding pitch matched its transposition, read back from
MuseScore. The concert-pitch check requires the display to change - a
transposed note shown in its concert spelling - so a toggle that does nothing
does not pass. On 4.7.5 to 4.7.8 MuseScore does not run the action for a
plugin, so the check is skipped with that reason. Setting the score's
`concertPitch` style is no substitute: exported afterwards, a B-flat clarinet's
written D showed as a concert C under the written key signature and chord
symbol.

**Native instrument replacement.** On 4.7.7 and 4.7.8 a flute was replaced with a bass
clarinet through the score's own `replaceInstrument`: the part kept its id and
place, and took the new instrument's id, name and abbreviation.

**Multi-staff parts and percussion.** Piano, harp and a three-staff organ: all
seven staves carried content where it was written. 22 percussion events, with
every expected unpitched playback note present.

**Ownership.** A note entered by hand in MuseScore survived a managed
replacement of the bridge's own material. A destructive replacement without
confirmation was refused with `DESTRUCTIVE_REPLACEMENT_NOT_CONFIRMED`, and the
dry run reported what it would delete without deleting it.

**Lifecycle.** An MSCZ write through the plugin was refused with
`WRITE_FORMAT_UNSUPPORTED` rather than attempted - attempting it makes MuseScore
open a modal dialog that blocks the bridge. MusicXML, MXL, PDF and MIDI were
written and verified, and the exported MusicXML read back with a B-flat
clarinet's written C and sounding B-flat intact. Closing a score was reported
exactly as it happened.

**Fidelity path.** The 22-instrument orchestral fixture opened through MuseScore
with 8 measures, 24 staves, its title, tuplets and annotations, and every
sounding pitch identical after re-export.

**Selection, undo and redo.** Measure 2 selected and read back through
`getSelection` as measures 2-2 on the first staff. A measure appended as one
undo step, through the score's own `appendMeasures`, was taken back by
`action://notation/undo` and restored by `action://notation/redo` (4 - 5 - 4 -
5 measures).

**Resilience.** Reconnected after a dropped connection. A retried write applied
once; reusing an idempotency key with other parameters was refused with
`IDEMPOTENCY_KEY_REUSED`. Unknown actions, missing parameters, out-of-range
measures and invalid part indexes came back as typed errors, with the session
still usable.

**End to end.** The MCP server, started as a separate process and driven over
stdio, connected to the same bridge and reported the same protocol.

## Reproducing it

Close MuseScore first: `restart_bridge.py` will not start beside a copy it
did not start itself.

```bash
python scripts/install_plugin.py            # provisions the session token too
# assign the plugin a keyboard shortcut in MuseScore, once
python scripts/restart_bridge.py            # restarts MuseScore, starts the bridge
python scripts/gui_runtime_test.py --json gui-report.json
```

MuseScore cannot start a plugin from the command line, so
`scripts/restart_bridge.py` installs the plugin, restarts the MuseScore the
plugin would choose, clears the crashed-session record so no restore prompt
appears, and sends the plugin's keyboard shortcut. `--only <category>` runs one
category. The manual checklist in
[docs/GUI_TEST_CHECKLIST.md](docs/GUI_TEST_CHECKLIST.md) covers what an
automated run cannot judge: engraving quality, playback, and how the score looks
on screen.
