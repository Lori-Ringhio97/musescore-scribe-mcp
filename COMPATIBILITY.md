# Compatibility

Everything in this file was measured on the machine and versions named below. A
row that says "not supported" means the behaviour was attempted and observed to
fail, not that it was assumed to fail. Where MuseScore's plugin API imposes a
limit, the limit is stated together with what the bridge does about it.

## Verified environment

| Component | Version | How it was verified |
|---|---|---|
| MuseScore Studio | 4.7.4 (portable AppImage, revision `40704`) | Reported by the bridge's `getStatus`, and by `scripts/verify_musescore_instruments.py` |
| MuseScore Studio | 4.7.5 (AppImage `4.7.5.260831071`, revision `40705`) | `scripts/check_musescore_update.py`: the full suite with none skipped; `scripts/gui_runtime_test.py` against the live bridge: 19 passed, 1 skipped (see [GUI_TEST_RESULTS.md](GUI_TEST_RESULTS.md)) |
| MuseScore Studio | 4.7.6 (AppImage `4.7.6.261022093`) | `scripts/check_musescore_update.py`: the full suite with none skipped, run from a process with *no new privileges*, so through the unpacked AppImage (see [After updating MuseScore](#after-updating-musescore)); part extraction of a large score through `export_score_parts`; `scripts/gui_runtime_test.py` against the live bridge: 18 passed, 2 skipped (see [GUI_TEST_RESULTS.md](GUI_TEST_RESULTS.md)); 4.7.6 needs measures appended by the score itself, and undo and redo through the score's own actions, which is what the bridge does |
| MuseScore Studio | 4.7.7 (AppImage `4.7.7.261109195`, revision `40707`) | `scripts/check_musescore_update.py`: the full suite with none skipped, through the unpacked AppImage; `scripts/gui_runtime_test.py` against the live bridge: 19 passed, 1 skipped (see [GUI_TEST_RESULTS.md](GUI_TEST_RESULTS.md)). `Score.replaceInstrument` is present from this version, so native instrument replacement is run and passes |
| MuseScore Studio | 4.7.8 (AppImage `4.7.8.261202124`, revision `40708`) | `scripts/check_musescore_update.py` and `scripts/quality_gate.py`: the full suite with none of the real-MuseScore tests skipped, the AppImage mounting itself; `scripts/gui_runtime_test.py` against the live bridge as released: 19 passed, 1 skipped (see [GUI_TEST_RESULTS.md](GUI_TEST_RESULTS.md)) |
| Operating system | Linux 6.14 (Ubuntu, X11/XWayland and Wayland/XWayland sessions) | `uname`, MuseScore reports `Gui platform: xcb` |
| Python | **3.12.3** (virtual environment) | `python -V`, used for every test run below |
| MCP Python SDK | 2.x (`mcp[cli]>=2.0,<3` in `requirements.txt`); tested with 2.0.0 and 2.3.0 | `pip show mcp`: 2.0.0 in the development environment, used for the runs in this table; `scripts/verify_release.py` installs `requirements.txt` into a fresh environment, which gets the newest 2.x (2.3.0), and runs the suite with it. The runtime tests drive `mcp.ClientSession` over stdio |
| pydantic | 2.13.4 | `pip show pydantic` |
| websockets | 16.1.1 | `pip show websockets` |
| Plugin protocol | 1.0 | `MCPBRIDGE READY 1.0.0 listening on port 8765 (protocol 1.0, auth provisioned)`, MuseScore 4.7.5 to 4.7.8 |

CI (`.github/workflows/ci.yml`) runs the tests on Python 3.10-3.13 on Linux,
macOS and Windows. Only the Linux/3.12.3 combination above was also exercised
against a real MuseScore GUI, because that is the machine that has one.

## After updating MuseScore

Install the test tools once:

```
.venv/bin/python -m pip install -r requirements-dev.txt
```

Then run one command:

```
.venv/bin/python scripts/check_musescore_update.py
```

It answers three questions and says which one failed:

1. **Which MuseScore does the server use now?** Unless told otherwise, the
   server chooses for itself (`src/musescore_versions.py`): it collects every
   MuseScore it can find - the usual names on the `PATH`, every
   `MuseScore*`/`mscore*` program in each `PATH` folder, and the platform's
   install locations, including AppImages in `/opt`, `~/Applications`,
   `~/.local/bin` and `~/Downloads` - asks each for its version (remembered
   until the file changes), and uses the **newest MuseScore 4 at or above the
   bridge's minimum, 4.4**. A link and the file it points at count once. So an
   update that installs a new AppImage next to the old one is followed without
   touching a setting, which a link by file name never did. The check prints
   the one chosen and every other one found, each with its status:

   | Status | Meaning |
   |---|---|
   | `verified` | Measured for this release; listed in the table above |
   | `verified_here` | Passed `check_musescore_update.py` on this machine |
   | `untested` | Recent enough, never checked: run this script |
   | `too_old` | Below 4.4, or MuseScore 3: never chosen |

   `MUSESCORE_EXECUTABLE` names one MuseScore and overrides the choice (to stay
   on an old version, or to test one); `MUSESCORE_MCP_DISCOVER=0` turns the
   search off and falls back to the first name on the `PATH`. The MCP tool
   `get_musescore_installation` answers the same question from a session.
2. **Is the bridge still installed, and current?** It compares the copy in
   MuseScore's plugin folder with the repository's, ignoring the session token
   (which it never prints), and checks the version against the oldest MuseScore
   the bridge accepts. If it differs, run `scripts/install_plugin.py` again.
3. **Does everything that can run without a window still work?** It runs the
   whole test suite against that MuseScore. The real-MuseScore tests round-trip
   the generated scores through it (`tests/test_musescore_roundtrip.py`) and
   check the import behaviours the MusicXML writer depends on
   (`tests/test_musescore_behaviour.py` - for instance that a courtesy
   accidental written cautionary is kept and drawn without brackets). A
   real-MuseScore test that is skipped counts as a failure there, because it
   means MuseScore was not found.

**An AppImage that cannot mount.** An AppImage runs by mounting itself
through `fusermount`, a setuid program. A process started with *no new
privileges* cannot gain setuid rights - and some desktop applications start
every program they launch that way, the MCP servers they run included. Then
every MuseScore command ends at once with exit code 127 and `fusermount: mount
failed: Operation not permitted`, and the server reports that MuseScore
produced nothing. The server checks for this (`NoNewPrivs` in
`/proc/self/status`, or no `/dev/fuse`) and runs such an AppImage from an
unpacked copy instead: `--appimage-extract` needs no FUSE, takes about a
second, and is done once per build, into
`~/.cache/musescore-mcp/appimages/` (about 600 MB a version; an older build
under the same file name is removed when a new one is unpacked, and the folder
can be deleted at any time). Set `APPIMAGE_EXTRACT_AND_RUN=1` to leave the
choice to the AppImage itself.

The one thing it cannot check is the **live bridge**, which needs MuseScore open
with the plugin started: follow `docs/GUI_TEST_CHECKLIST.md`, then run
`scripts/gui_runtime_test.py`. When everything passes on a new version, the
script records it as `verified_here`; to make it `verified` for everyone, add it
to `VERIFIED` in `src/musescore_versions.py` and to the table above.

## Selection, undo steps and undo codes

| Feature | What it does | Verified |
|---|---|---|
| `getSelection` (tool `get_musescore_selection`) | Reads `curScore.selection`: a range as measures and staves, a list selection as its elements | Live on 4.7.5: a selected measure 2 reads back as measures 2-2 on the first staff |
| Named undo steps | `curScore.startCmd("MCP: add note")`, so MuseScore's Edit menu says what an undo takes back; an anonymous step if the build refuses a name | Live on 4.7.5 to 4.7.8: writes made under a named step are taken back by one undo |
| Undo and redo codes by version | The score's own `action://notation/undo`/`action://notation/redo` from 4.7; the plain `undo`/`redo` before 4.7 | Live on 4.7.5 to 4.7.8 for the score's codes; `action://undo`, which 4.7.4 and 4.7.5 passed on to them, stops there on 4.7.6. The plain codes for 4.4-4.6 are what MuseScore registers there, but have not been run here on those versions |

## MuseScore plugin API: what works and what does not

These are properties of MuseScore 4.7's `apiv1` plugin surface (4.7.4 to 4.7.8), established by
running each operation against the live application and reading MuseScore's own
log. They shape what the bridge can offer, so they are stated plainly rather
than worked around silently.

| Operation | Result | What the bridge does |
|---|---|---|
| `api.websocketserver.listen` / `onMessage` / `send` | Works | The whole bridge is built on it |
| A disconnect signal for a websocket client | **Not available** — the API exposes only `listen`, `onMessage`, `send` | The bridge cannot detect a client that went away; it therefore keeps every command short so a client never times out. See the crash note below. |
| `readScore(path)` with **no** score open | Works; the file opens and becomes current | `openScore` |
| `readScore(path)` with a score **already** open | **Ignores the path** and returns the score that is already current | `openScore` refuses with `SCORE_ALREADY_OPEN` and names the score in the way, rather than editing the wrong one |
| `curScore` immediately after `readScore` | Still the previous score: MuseScore switches on its own event loop | The plugin reports `becameCurrent`; the Python side polls until the switch is observable, then proceeds |
| `closeScore(score)` | **No effect** on 4.7.4, on both plugin-opened and application-opened scores, returning without raising. On **4.7.5 a score is closed**; on 4.7.6 to 4.7.8 again no effect (the GUI acceptance run establishes which, every time) | `closeCurrentScore` also dispatches MuseScore's own `file-close` action, then reports `closed: false`. It never claims a close that did not happen |
| `cmd("file-close")` dispatched from a plugin | Dispatched (visible in MuseScore's log) but **no effect** | As above |
| `writeScore(score, path, format)` | Works for `musicxml`, `mxl`, `pdf`, `png`, `svg`, `mid` | `saveScoreAs`, `exportScore`; the Python side verifies the file appeared and grew |
| `writeScore(..., "mscz")` | **Not supported.** MuseScore logs `MscNotationWriter::writeList \| Not supported!!`, leaves a zero-byte file, and opens a **modal error dialog** that blocks the bridge indefinitely | Refused up front with `WRITE_FORMAT_UNSUPPORTED`, naming the formats that work. Attempting it is what makes the crash below reachable |
| `cmd("undo")` / `cmd("redo")` | **Not registered.** MuseScore logs `not a registered action: undo` and does nothing; nothing reaches the caller | The registered codes are the URI forms. The bridge dispatches the score's own `action://notation/undo` and `action://notation/redo`: on 4.7.6 the shortcut's `action://undo` logs `try call action` from a plugin and goes no further |
| `cmd("append-measure")` | Acted at once on 4.7.5; on **4.7.6** MuseScore logs `no one can handle the action: append-measure` and the score keeps its length | `appendMeasures` calls the score's own `appendMeasures(count)` inside the named command, so one undo takes it back; the action is only a fallback |
| `cmd("concert-pitch")` | **Not run** for a plugin on 4.7.5 to 4.7.8: `no one can handle the action: concert-pitch`, with the score clicked or not | `set_musescore_concert_pitch` reads the state back and says the display did not change, pointing to MuseScore's own Concert pitch button. Setting the `concertPitch` style instead is not a substitute: it respells the notes but leaves the key signature and chord symbols written |
| `curScore.style.value("concertPitch")` | Works: the score's concert-pitch state. The plugin's `Score` has no `concertPitch` property | Read into the score metadata and range readings as `concertPitch` |
| `cmd("save")` on a score with no file path | Opens a modal file dialog | `saveScore` refuses with `SAVE_REQUIRES_PATH` instead of blocking the bridge |
| `curScore.dirty` | **Not usable.** Absent on 4.7.8 (the bridge reads nothing); on 4.7.4 it read false even immediately after the plugin had edited the score | `lifecycleState` reports `dirty: null` with `dirtyKnown: false` unless the flag says the score is modified, rather than passing off a missing or false flag as knowledge, and `closeCurrentScore` refuses with `UNSAVED_CHANGES_UNKNOWN` unless `discardUnsavedChanges` is explicit. Treating an unreadable flag as "clean" would discard someone's edits |
| `Score.replaceInstrument(part, id)` | Reported **not present** on 4.7.4 to 4.7.6 by a reading taken before a score was open; not re-measured. **Present on 4.7.7 and 4.7.8**: the GUI run replaced a flute with a bass clarinet through it. It is a method of a score, so it is seen only with a score open: the handshake's `nativeReplaceInstrument`, given before any score is, says no on every version | `replaceInstrument` looks for it on the current score when it is called, reports the capability as absent where it is, and the canonical replacement path is used there instead |
| `scores` (the application's open-score list) | Reports an empty list even when a score is open | `listOpenScores` returns what the API reports; it is not used for decisions |
| Reading a file with `XMLHttpRequest` from QML | **Blocked.** Qt 6 refuses `file://` access unless the host application opts in, and the synchronous form is a no-op: `send()` returns with the request in state `OPENED`, and reading `status` throws `Invalid state` | The session token is substituted into the installed plugin by `scripts/install_plugin.py`, so no file is read at run time |
| Starting a plugin from the command line | **Not possible.** No CLI flag, autobot script, or exec point starts a plugin; the action `action://extensions/v1/<file>.qml` exists only in GUI mode | The plugin is started once per MuseScore session from the Plugins menu, or by a keyboard shortcut (see below) |

### A MuseScore crash worth knowing about

If a plugin calls `api.websocketserver.send` for a client that has already
disconnected, MuseScore fails an internal assertion and terminates:

```
ASSERT FAILED: it != m_clients.end()  src/framework/network/api/websocketserverapi.cpp:118
Segmentation fault (core dumped)
```

This is reachable whenever a command takes longer than the client's timeout -
for instance because a modal dialog blocked MuseScore's main thread - and the
client gave up before the reply was produced. Since the plugin API offers no
disconnect signal, the bridge cannot check first. It mitigates the risk by
never issuing an operation that can open a modal dialog, and by keeping every
command handler short and non-blocking. Raising the client's
`MUSESCORE_MCP_COMMAND_TIMEOUT` reduces it further.

## What this means for the workflow

* MuseScore can hold **one bridge-opened score per session**. To work on another
  document, close the current score in MuseScore, or restart MuseScore.
* Have **no score open** when you ask the bridge to open one. With a score
  already open, MuseScore would hand the plugin the wrong one, and the bridge
  refuses rather than proceed.
* **An MSCZ cannot be produced through the bridge.** Export MusicXML or MXL, or
  save the score in MuseScore. Rendering through the MuseScore *command line*
  has no such limit.
* **The bridge cannot tell whether a score has unsaved changes**, so any close
  needs `discard_unsaved_changes=true`. Decide deliberately; the bridge will not
  guess on your behalf.
* Offline work has none of these limits: creating, patching, validating,
  transposing, exporting MusicXML/MXL, and rendering through the MuseScore
  command line all work without an open MuseScore window.

## Starting the bridge

The plugin has to be run once per MuseScore session; MuseScore has no way to
start it automatically. Two options:

1. **Plugins > MuseScore Scribe MCP Bridge** in the menu.
2. Assign a keyboard shortcut in **Plugins > Manage plugins > select the bridge >
   Edit shortcut**, then press it. This is what makes an unattended run possible:
   `scripts/restart_bridge.py` sends the shortcut over X11 so the GUI suite can
   restart MuseScore and reconnect without anyone present.

`scripts/restart_bridge.py` and `scripts/start_bridge_shortcut.py` need X11 (they
work under XWayland, where MuseScore reports `Gui platform: xcb`) and are test
infrastructure only. Neither the server nor the plugin depends on them.

## Export formats

Verified by writing each format through the bridge and checking the resulting
file, and by the MuseScore command line for rendering:

| Format | Extension | Notes |
|---|---|---|
| MuseScore file | `.mscz` | **Cannot be written through the plugin API** - see the table above. Save it in MuseScore instead |
| MusicXML | `.musicxml`, `.xml` | Uncompressed; the interchange format this project treats as canonical output |
| Compressed MusicXML | `.mxl` | Written and read; ZIP guards apply on read |
| PDF | `.pdf` | One file, all pages |
| PNG | `.png` | Paginated. A multi-page score becomes `name-1.png`, `name-2.png`, ...; a single-page score can also arrive as plain `name.png`. The renderer resolves whichever MuseScore produced and reports `pages` |
| SVG | `.svg` | Paginated in the same way as PNG |
| MIDI | `.mid` | Playback only; no notation detail |

## Percussion and instrument data

The instrument catalog and the percussion mapping (60 sounds) are
checked against the installed MuseScore rather than maintained by hand:

| Script | What it compares | Last result |
|---|---|---|
| `scripts/verify_musescore_instruments.py` | Instrument id, sound, transposition, staff count against MuseScore's own instrument data | every catalog profile, 0 mismatches |
| `scripts/verify_musescore_drumsets.py` | Playback note, staff line, notehead, and stem of every percussion sound against MuseScore's `<Drum>` definitions | 60 sounds, 0 mismatches, 0 MuseScore sounds left uncovered (4.7.8) |

Re-run both after a MuseScore upgrade. Two results in them look like mistakes
and are not: MuseScore's instrument id `cymbal` is the crash pair while
`crash-cymbal` is the suspended cymbal, and both play MIDI note 57 - MuseScore
distinguishes them by instrument, not by note.
