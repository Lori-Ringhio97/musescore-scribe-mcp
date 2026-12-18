# Live, Adaptive, and Fidelity Synchronization

The canonical JSON document is always the automation source of truth. MuseScore is the visible notation, playback, engraving, and export surface.

## Mode summary

| Mode | MuseScore required | How the window is updated | Best use |
|---|---:|---|---|
| Offline | No | No GUI update | Batch transcription, validation, MusicXML/MXL generation |
| `direct` | Yes | Core events are inserted directly through the QML bridge | Fast visual feedback |
| `live` | Yes | Alias for `direct` | Compatibility with older prompts |
| `adaptive` | Yes | Preflight chooses `direct` or `fidelity` | Recommended interactive mode |
| `fidelity` | Yes | Complete MusicXML is generated and opened in MuseScore | Milestones and final review |

## Requirements

- MuseScore Studio 4.4 or newer is open, verified on 4.7.4 to 4.7.8.
- `musescore-mcp-websocket.qml` is installed, enabled, and has been run once this
  MuseScore session.
- The Python MCP server can reach `ws://127.0.0.1:8765`.
- **MuseScore has no score open** when the bridge is asked to open one.

That last point is a MuseScore limitation, not a policy: `readScore` only opens a
file when nothing is open, and with a score already on screen it ignores the path
and returns the score that is current. The bridge refuses with
`SCORE_ALREADY_OPEN` instead of editing the wrong score, and it cannot close the
score for you - MuseScore 4 gives a plugin no working close. Close it in
MuseScore, or restart MuseScore, and run the plugin again.

One consequence worth planning around: **one bridge-opened score per MuseScore
session.** See [../COMPATIBILITY.md](../COMPATIBILITY.md) for the evidence.

## Operations you must not assume completed

MuseScore performs a project open or close, and an undo or redo, on its own event
loop - after the plugin has already replied. The server therefore polls until the
result is observable and raises `PostconditionError` if it never is. When calling
`undo_musescore` or `redo_musescore`, read the score again to see the effect
rather than trusting the reply.

## Recommended interactive start

```text
connect_to_musescore()
get_musescore_capabilities()
sync_score_to_musescore(
    document_id="...",
    mode="adaptive",
    replace_current=false
)
```

`adaptive` scans the requested range before opening a score. If all represented notation is direct-safe, it creates a notation-empty structural scaffold and uses direct live chunks. If deferred notation is already present, it selects fidelity synchronization instead.

## Direct synchronization

Direct mode maps canonical part/staff/voice/measure addresses to absolute MuseScore addresses and inserts:

- pitched notes, rests, and chords;
- unpitched events;
- up to four voices per staff;
- multiple staves and multiple parts;
- dynamics;
- text;
- rehearsal marks;
- tempo marks and tempo values.

For transposing instruments, the live payload keeps four independent pitch concepts:

- written MIDI;
- sounding MIDI used for MuseScore `Note.pitch`;
- concert tonal pitch class (`tpc1`);
- transposed/written tonal pitch class (`tpc2`).

This separation prevents a written note spelling from being incorrectly reused as its concert spelling.

The canonical event may also contain ties, slurs, tuplets, grace notes, articulations, ornaments, lyrics, explicit beams, harmonies, instrument changes, spanners, and layout data. Direct mode reports such features in the `unsupported` array instead of silently discarding them.

## Automatic range refresh

After a direct session is bound, `apply_score_patch(..., live_update=true)` computes the changed measure range and resends only that range. Structural edits such as adding/removing a part require a full resynchronization.

A patch can introduce notation that direct mode cannot materialize. In that case the canonical commit remains valid and the live response lists the deferred features. Finish the range with fidelity synchronization.

## Fidelity synchronization

```text
sync_score_to_musescore(
    document_id="...",
    mode="fidelity"
)
```

Fidelity mode serializes the complete represented score to MusicXML 4.0 and asks the QML bridge to open it. Use it for tuplets, grace notes, ties, slurs, articulations, ornaments, lyrics, harmonies, instrument changes, wedges, octave lines, repeats, detailed layout, and other advanced notation.

MuseScore opens a file only when no score is open, and the plugin cannot close one. Before a fidelity synchronization - after a live session, for instance - close the score in MuseScore (*File > Close*), or restart MuseScore and run the plugin again. If the server returns `SCORE_ALREADY_OPEN`, do that and retry.

## Atomicity and idempotency

Each write request carries a request ID and idempotency key. Live chunks also include a deterministic document/revision/range identity. The QML bridge caches recent write results, so retrying after a lost network reply does not intentionally insert the same chunk twice.

Score writes are wrapped in MuseScore command transactions. Canonical patches are separately revision-checked and committed atomically in the workspace.

## Manual GUI edits

Direct GUI edits are not automatically merged back into canonical JSON. If a substantial manual edit must become the new automation source:

1. save/export MusicXML or MXL from MuseScore;
2. call `import_musicxml` on that file;
3. continue automation from the imported canonical document.

This explicit handoff avoids silently overwriting manual changes with stale canonical state.
