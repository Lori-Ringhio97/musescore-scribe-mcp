# Troubleshooting

Start with the assistant: ask it to run `check_musescore_setup`. It lists what
works, and says what to do about anything that does not.

| Symptom | Likely cause | Fix |
|---|---|---|
| The assistant has no MuseScore tools at all | The client was not configured, or not restarted | Run `scripts/print_client_configs.py`, paste the block for your client, restart it |
| "Path is outside the allow-list" | Your scores folder was not named | Add it to `MUSESCORE_MCP_ALLOWED_ROOTS` (`print_client_configs.py --scores FOLDER`), restart the client |
| The PDF-reading tools are missing | poppler's `pdftoppm` (or numpy) is not installed | Install poppler as [SETUP.md](SETUP.md#what-you-need) says, then restart the client; numpy comes with the setup |
| "Audiveris is not installed" | `recognize_score_pages` needs Audiveris, which is optional | Install it from its release page, or set `AUDIVERIS_EXECUTABLE` to the program; for handwriting use copisteria (`recognizer="copista"`) or `read_score_staff(handwritten=true)` |
| "copisteria is not installed" | `recognizer="copista"` needs copisteria and its weights | Install it as `docs/GUIDE.md` says ("Optional: copisteria for handwritten parts"), in the data folder's `copisteria`, or set `COPISTERIA_HOME` (and `COPISTERIA_PYTHON`) |
| "HanNoReE is not installed" | `recognizer="hannoree"` or `second_opinion="hannoree"` needs HanNoReE and its weights | Install it as `docs/GUIDE.md` says ("Optional: HanNoReE for handwritten parts"), in the data folder's `hannoree`, or set `HANNOREE_HOME` (and `HANNOREE_PYTHON`, `HANNOREE_WEIGHTS`) |
| "the draft was not made a document" | a recogniser's draft has bars that do not add up | Correct the bars listed in `bars_to_correct` in the draft MusicXML and import it with `import_musicxml`, or read those bars from the page |
| Exports fail, or "MuseScore executable was not found" | No MuseScore 4 found | Install MuseScore Studio 4.4+; or set `MUSESCORE_EXECUTABLE` to the program |
| "Connection refused" | The plugin is not running inside MuseScore | Open MuseScore, then **Plugins > MuseScore Scribe MCP Bridge** |
| "Authentication failed" | The installed plugin and the server disagree on the token | Run `scripts/install_plugin.py`, then restart MuseScore |
| An edit to the open score does not appear | The score is not bound to the canonical document | `sync_score_to_musescore(mode="adaptive")` with MuseScore and the plugin running |
| A long export is abandoned by the client | The client's time-out is shorter than MuseScore's export | Raise the client's tool time-out (Codex: `tool_timeout_sec`) |

## Installation checks

Run, with the project's own Python (on Windows, `.\.venv\Scripts\python.exe`
instead of `.venv/bin/python`):

```bash
.venv/bin/python scripts/doctor.py
.venv/bin/python scripts/smoke_test.py
```

`doctor.py` should report every `ok` field as `true`. The smoke test does not require a GUI and should end with `"ok": true`.

## Plugin is missing from MuseScore

1. Open MuseScore **Preferences > Folders > Plugins**.
2. Confirm the configured directory. The setup installs into
   `Documents/MuseScore4/Plugins` in your home folder; on Windows with
   OneDrive, Documents is often `OneDrive\Documents`, so the folder shown
   here can be a different one.
3. Run the installer with that folder (a copied file would miss the session
   token):

```bash
.venv/bin/python scripts/install_plugin.py --target "/the/configured/plugin/folder"
```

4. Restart MuseScore.
5. Enable the plugin under **Plugins > Manage plugins**.

## Connection refused

The Python server does not start the QML plugin. Run **MuseScore Scribe MCP Bridge** from MuseScore's Plugins menu. Then call `ping_musescore`.

Check that the port agrees between `MUSESCORE_MCP_PORT` (and `MUSESCORE_MCP_HOST`) and `bridgePort` in the QML file. The default is localhost port 8765.

## Changes create a MusicXML file but do not appear live

A canonical patch and MusicXML generation are offline operations. To bind the visible window, call `sync_score_to_musescore(mode="adaptive")` while MuseScore and the plugin are running.

If a live session exists, inspect the patch response's live update and `unsupported` fields. A change consisting only of advanced notation may require fidelity synchronization before it becomes visible.

## Live structure mismatch

The current MuseScore score does not have the same measure or staff count as the canonical document. Save it and close it in MuseScore (*File > Close*), or restart MuseScore and run the plugin again, then start a new live sync or call `sync_score_to_musescore(mode="fidelity")`.

## MuseScore writes notes by itself during note input

The symptom is that a note entered or played in note input mode turns into
another note, then another, each one lower, until the bottom of the range. Or
playback seems to write notes at random. The cause is MuseScore's own MIDI,
not the bridge. Linux has a loopback port, **Midi Through**, which sends back
whatever it receives. MuseScore may have both its MIDI input and its MIDI
output set to that port. Then every note it plays comes back as a note typed
on a keyboard, and in note input mode it is written. On a transposing
instrument each round trip moves it by the transposition: a tenor saxophone's
note falls a ninth at a time.

Set **Edit > Preferences > I/O > MIDI output** to **No device**. Playback is
audio and does not use it. Leave the MIDI input as it is, so that a keyboard
still works. `aconnect -l` should then show no MuseScore port "Connecting To"
Midi Through.

## Revision conflict

Reload the canonical document, inspect the latest revision, and rebase the intended patch. Do not resend an old patch with a changed revision number without checking intervening edits.

## Bridge restart required

`render_score_document(method="bridge")` opens a file through the plugin, which MuseScore allows once per plugin run; after that it reports `BRIDGE_RESTART_REQUIRED`. Use `method="cli"`, or save the current score, restart MuseScore, run the plugin again, and retry.

## Instrument replacement fails

- Confirm MuseScore Studio 4.4 or newer (verified on 4.7.4 to 4.7.8).
- Call `get_musescore_capabilities` and inspect `nativeReplaceInstrument`.
- Resolve the target with `get_instrument`.
- Ensure the target has a valid `musescore_instrument_id`.
- Use canonical replacement plus fidelity synchronization when native replacement is unavailable.

## Export fails

Read the whole error: the server's own errors carry a `Details:` line - what
MuseScore printed, its exit code, the parts a score does have when the one
asked for is not among them.

For CLI export, set `MUSESCORE_EXECUTABLE` to the actual executable. On macOS this is inside the application bundle. On Windows it is usually under the MuseScore `bin` directory.

**Exit code 127 and `fusermount: mount failed: Operation not permitted`** (Linux,
an AppImage). The MCP server was started with *no new privileges*, as some
desktop applications start everything they run, and an AppImage cannot mount
itself without them. The server detects this and runs MuseScore from an
unpacked copy in `~/.cache/musescore-mcp/appimages/` instead. Unpacking takes a
second and about 600 MB per MuseScore version; the folder can be deleted at any
time.

**`No such file or folder ...; the folder ... is missing`.** The score, or a
folder on its path, was moved or renamed after it was last opened. The message
names the first folder that is gone.

For bridge export, ensure the destination is under an allowed root and the plugin is running.

## Path is outside the allow-list

Add only the required trusted folder to `MUSESCORE_MCP_ALLOWED_ROOTS`, then restart the MCP server. Multiple roots use the operating system path separator.

## Dense score exceeds a live limit

Reduce:

```text
MUSESCORE_MCP_LIVE_CHUNK_MEASURES=1
```

or synchronize selected part IDs and smaller measure ranges. The canonical and fidelity paths are not limited to the direct live subset.
