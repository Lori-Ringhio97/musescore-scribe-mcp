# Guide

Everything about MuseScore Scribe MCP in detail: what it provides, how it is built, how to
install and configure it for each client, the workflows, the limits and the
troubleshooting. The [README](../README.md) is the short version.

## What it provides, in detail

What the server and the plugin provide:

1. **Reliable MCP and WebSocket transport** with request correlation, timeout handling, serialized commands, idempotent writes, capability discovery, and typed errors.
2. **Canonical score editing** with revision-checked atomic patches, persistent JSON, MusicXML 4.0 generation, validation, rendering, and file lifecycle tools.
3. **Generic full-score transcription** with ordered parts, repeated instruments, transpositions, part groups, percussion, multiple staves and voices, harmonies, instrument changes, and layout metadata.
4. **Prompt-driven instrument replacement and transposition** with optional sounding-pitch preservation, key-signature updates, clef updates, range checks, and native replacement in the open MuseScore score when supported.
5. **A compact measure notation** so a bar can be written as `{3:2 e6:1/8 d6:1/8 e6:1/8} d6:1/8( c#6:1/8)` and read back as canonical events, with every duration written as a fraction of a whole note so that a bar which does not add up is visible before it is sent. It covers what a printed part actually carries: articulations, ornaments, bowings, grace notes, tuplets, a tie on one note of a chord, and which percussion instrument is struck. See [docs/NOTATION.md](NOTATION.md).
6. **Help with reading a page.** The tools find the staves and bar lines of a PDF page or a photograph, straighten a bent or curled staff before reading it, count the bars of each line, report where the noteheads are and which way a hairpin opens, and draw a close-up of a staff with every line and space labelled with its note name. The assistant reads the music; these tools make the reading checkable. They need `numpy` and poppler's `pdftoppm`, and do not appear without them. `evaluate_score_reading` says how well they do on a page whose correct transcription you have.
7. **Reading back what was written.** `get_score_notation` and
   `read_score_file_notation` return measures - of a canonical score or of a
   `.mscz` a musician corrected - in the same one-line notation they are entered
   in, so a corrected bar is read, compared and entered back as a line of text.
   Chord symbols are part of the notation (`[Cm7] c4:1/2`).
8. **Handwritten parts.** `render_score_staff(follow_lines=true)` rules a crop
   by the staff lines printed in each column, which is what makes a part written
   by hand on staff paper and photographed readable by eye, and
   `read_score_staff(handwritten=true)` lists where the ink is thicker than the
   pen - the candidate heads, with their stems - as a second pair of eyes; the
   method for such parts is in [docs/TRANSCRIBING.md](TRANSCRIBING.md).
9. **A schema a client can follow.** Every tool parameter carries a
   description, every tool is listed with its parameters in
   [docs/TOOLS.md](TOOLS.md) (generated from the server), the server's own
   error messages reach the client under every MCP SDK 2.x, and
   `get_transcription_method` serves the written method a section at a time.
10. **Comparing two versions of a score.** `compare_scores` reads back what a
    musician corrected - note by note, with every difference given a kind
    (pitch with its interval, spelling, duration, missing bar, tie, mark) and
    runs of the same kind reported as one - and `mark_score_differences`
    writes a copy of their `.mscz` with those notes coloured, to see in
    MuseScore.
11. **The transcription method itself**, written down: [docs/TRANSCRIBING.md](TRANSCRIBING.md) is the order the phases have to go in and why, what to measure and what to judge, the wrong readings that still add up, and what MuseScore does with a MusicXML file that the specification does not say. `scripts/verify_musescore_parts.py` checks that a score's words survive MuseScore's own part extraction.

Everything this version claims about MuseScore was measured against MuseScore
Studio 4.7.4 to 4.7.8, not assumed - the full test suite and the GUI
acceptance run on 4.7.5 to 4.7.8, and 4.7.4 through the bridge's status and
the instrument check. Where MuseScore's plugin API cannot do something, the
bridge says so instead of reporting success - see
[COMPATIBILITY.md](../COMPATIBILITY.md) for the full list, and read it before
planning a workflow around the live bridge. The two scripts that do the
measuring, `scripts/verify_musescore_instruments.py` and
`scripts/verify_musescore_drumsets.py`, ship with the release so you can re-run
them after a MuseScore upgrade.

## Architecture

```text
PDF or page images
       |
       | interpreted by Codex / Claude vision
       v
MCP tools over stdio
       |
       v
Canonical ScoreSpec JSON  <---->  atomic ScorePatch operations
       |
       +----> MusicXML 4.0 ----> MuseScore import / export / final fidelity
       |
       +----> live core-notation chunks
                                  |
                                  v
                       local WebSocket 127.0.0.1:8765
                                  |
                                  v
                    MuseScore Scribe MCP QML bridge
                                  |
                                  v
                     visible open MuseScore window
```

The canonical score is the source of truth. MuseScore is the notation, layout, playback, and export engine.

## Live mode versus fidelity mode

The server exposes offline generation plus three synchronization strategies for an open MuseScore session.

### Synchronization modes

| Mode | MuseScore open? | Visible window changes? | Advanced notation | Intended use |
|---|---:|---:|---|---|
| Offline | No | No | Full canonical/MusicXML feature set | Batch transcription, validation, interchange |
| `direct` / `live` | Yes | Yes | Core notation only; unsupported details are reported | Fast note-entry preview |
| `adaptive` | Yes | Yes | Preflights the requested range and chooses direct or fidelity | Recommended interactive default |
| `fidelity` | Yes | Yes, by opening generated MusicXML | Full represented MusicXML feature set | Milestones and final review |

`live` remains an alias for `direct` for compatibility. In direct mode the bridge inserts notes, rests, chords, unpitched events, voices, staves, dynamics, text, rehearsal marks, and tempo into the visible score. The payload keeps written MIDI, sounding MIDI, concert TPC (`tpc1`), and transposed/written TPC (`tpc2`) separate for transposing instruments.

`adaptive` is the recommended mode. Before opening a score it scans the requested range. If every represented item is direct-safe, it starts direct live synchronization. If tuplets, grace notes, spanners, harmonies, instrument changes, detailed layout, or another deferred feature is present, it selects fidelity synchronization instead of silently dropping it. A later direct-session patch can still report `unsupported`; finalize such changes with fidelity synchronization.

### Fidelity mode

`sync_score_to_musescore(mode="fidelity")` generates a complete MusicXML 4.0 document and asks the plugin to open it in MuseScore. This path carries the advanced notation and layout represented by the canonical schema.

Fidelity synchronization replaces the currently displayed imported document rather than incrementally editing every advanced element. It is intended for milestone reviews and the final score.

### Offline mode

Canonical JSON creation, patching, validation, MusicXML/MXL generation, MusicXML/MXL import, round-trip diagnostics, checkpoints, and canonical transposition do not require an open MuseScore window. MuseScore is required only when a tool communicates with the QML bridge or when the MuseScore executable is used for rendering/export.

A minimal offline workflow is:

```text
initialize_score(...)
enter_score_measures(part_id="...", measures={...}, expected_revision=...)
validate_score_document(strict_rhythm=true)
create_score_checkpoint(label="validated")
generate_musicxml(...)
roundtrip_musicxml(...)
```

`enter_score_measures` takes one line of measure notation per bar
([docs/NOTATION.md](NOTATION.md)); `apply_score_patch` is the lower-level
equivalent, for parts, metadata and single events. Use `generate_mxl` when a compressed MusicXML deliverable is preferred. Use `import_musicxml` to make an external `.musicxml`, `.xml`, or `.mxl` file the canonical source for further editing.

## Interactive quick start

With MuseScore open and **MuseScore Scribe MCP Bridge** running:

```text
connect_to_musescore()
get_musescore_capabilities()
sync_score_to_musescore(document_id="...", mode="adaptive", replace_current=false)
apply_score_patch(..., live_update=true)
get_live_score_status()
```

Use `mode="direct"` only when you explicitly want incremental core-note entry. Use `mode="fidelity"` when the requested range must reproduce all represented advanced notation through MusicXML.

## Supported score content

The canonical model, MusicXML writer, and supported MusicXML/MXL import path cover:

- single parts, chamber music, concert band, big band, and orchestral scores;
- ordered parts, repeated instrument numbering, part groups and brackets;
- concert-pitch and transposed scores;
- pitched and unpitched percussion;
- one or more staves per part;
- up to four voices per staff;
- notes, rests, chords, cue notes, grace notes, and tuplets;
- rational offsets and durations independent of cursor state;
- accidentals and explicit pitch spelling;
- ties, slurs, beams, lyrics, articulations, ornaments, tremolos, arpeggiation, fermatas, glissandi, and wavy-line ornaments;
- dynamics, words, rehearsal marks, tempo, wedges, octave shifts, dashes, brackets, pedals, segno, and coda;
- key, meter, clef, barline, repeat, ending, pickup, multi-measure rest, and measure-repeat data;
- chord symbols and mid-score instrument changes;
- page/system breaks, page size, margins, scaling, metadata, and credits.

The validator checks part structure, measure alignment, rational tick conversion, voice overlap, measure overflow, optional rhythmic completeness, pitch/staff/voice bounds, IDs, and spanning-element balance.

## Requirements

- Python 3.10 or newer. CI (`.github/workflows/ci.yml`) runs the tests on
  Python 3.10-3.13 on Linux, macOS and Windows.
- MuseScore Studio 4.4 or newer for the plugin. Verified on 4.7.4 to 4.7.8, on
  the command line and through the live bridge. `Score.replaceInstrument` is
  present on 4.7.7 and 4.7.8; it was reported absent on 4.7.4 to 4.7.6 by a
  reading taken before a score was open, not re-measured. Where it is absent,
  the canonical replacement path is used instead. 4.7.5 to 4.7.8 do not
  let a plugin switch Concert Pitch, which is done with MuseScore's own button.
- Codex, Claude Code, Claude Desktop, or another MCP client that can launch a
  local stdio server.
- For PDF transcription, a client capable of viewing the PDF pages or rendered
  images.

Optional, each for one group of tools; without them everything else works:

- **poppler and numpy**, for the six tools that measure a PDF page
  (`measure_score_page`, `read_score_staff`, `render_score_staff`,
  `render_score_band`, `measure_score_hairpin`, `evaluate_score_reading`).
  numpy comes with `requirements.txt`; poppler is
  `brew install poppler`, `sudo apt install poppler-utils`, or the poppler build
  for Windows with its `bin` folder on PATH.
- **MuPDF's `mutool`**, to read a PDF that a notation program exported
  (`read_engraved_pdf`): `sudo apt install mupdf-tools` or
  `brew install mupdf-tools`.
- **copisteria**, for a first draft of a handwritten part (and of print) with
  `recognize_score_pages`. See "Optional: copisteria for handwritten parts"
  below.
- **Audiveris**, for a first draft of a clean printed score with
  `recognize_score_pages`, from its
  [release page](https://github.com/Audiveris/audiveris/releases).
- **HanNoReE**, for a first draft of a handwritten part with
  `recognize_score_pages(recognizer="hannoree")`, and, with copisteria
  installed too, for a second opinion. Its model is for non-commercial use only. See "Optional:
  HanNoReE for handwritten parts" below.

The QML bridge binds to `127.0.0.1` by default. Do not expose it to an untrusted
network.

### Working with the live bridge

Three properties of MuseScore's plugin API shape any live workflow. They are
limits of MuseScore, not of this project, and are documented with the evidence in
[COMPATIBILITY.md](../COMPATIBILITY.md):

- **Have no score open** when you ask the bridge to open one. MuseScore's
  `readScore` only opens a file when nothing is open; with a score already on
  screen it ignores the path and hands the plugin the score that is current. The
  bridge refuses rather than edit the wrong score.
- **The bridge cannot close a score.** Neither the plugin API's `closeScore` nor
  MuseScore's own close action has any effect when dispatched from a plugin, so
  one bridge-opened score per MuseScore session is the practical limit. Close a
  score in MuseScore, or restart it, to work on another.
- **Export, do not save.** MuseScore's plugin API cannot write an MSCZ; the
  bridge exports MusicXML, MXL, PDF, PNG, SVG and MIDI instead.
- **Open, close, undo and redo are asynchronous.** MuseScore carries them out on
  its event loop, after the plugin has replied, so the server polls until the
  result is observable and reports `PostconditionError` if it never is.

Offline work has none of these limits: creating, patching, validating,
transposing, exporting MusicXML/MXL and rendering through the MuseScore command
line all work with no MuseScore window at all.

## Installation

Clone the repository, or download the archive of a release from the
repository's Releases page and unpack it; then run the setup script from its
folder.

### Automated setup on macOS or Linux

```bash
./setup.sh
```

The script creates `.venv`, installs the Python dependencies, copies the QML plugin to the default MuseScore 4 plugin directory, and runs the local doctor checks.

To install into a custom plugin directory:

```bash
./setup.sh --target "/absolute/path/to/your/MuseScore4/Plugins"
```

### Automated setup on Windows PowerShell

```powershell
.\setup.ps1
```

Custom plugin directory:

```powershell
.\setup.ps1 --target "D:\MuseScore\Plugins"
```

### Manual Python setup

```bash
python3 -m venv .venv
```

macOS/Linux:

```bash
. .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python scripts/install_plugin.py
python scripts/doctor.py
python scripts/smoke_test.py
```

Windows PowerShell:

```powershell
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python .\scripts\install_plugin.py
python .\scripts\doctor.py
python .\scripts\smoke_test.py
```

### Optional: copisteria for handwritten parts

[copisteria](https://github.com/kobimusic/copisteria) (KobiMusic, Apache-2.0)
reads a page of music - handwritten too - into MusicXML, and
`recognize_score_pages` uses it for a first draft. It needs git, Python 3.12 or
newer and about 1.5 GB of disk, for torch and its weights. The server looks for
it in your data folder's `copisteria`, so install it there.

macOS or Linux (on macOS use `~/Library/Application Support/copisteria`
instead of `~/.local/share/copisteria`):

```bash
git clone https://github.com/kobimusic/copisteria ~/.local/share/copisteria
cd ~/.local/share/copisteria
python3 -m venv .venv
.venv/bin/pip install torch torchvision --index-url https://download.pytorch.org/whl/cpu
.venv/bin/pip install -e . huggingface_hub
.venv/bin/hf download kobimusic/copista-28m --include "*.pt" --local-dir models
```

Windows PowerShell:

```powershell
git clone https://github.com/kobimusic/copisteria "$env:LOCALAPPDATA\copisteria"
cd "$env:LOCALAPPDATA\copisteria"
python -m venv .venv
.\.venv\Scripts\pip install torch torchvision --index-url https://download.pytorch.org/whl/cpu
.\.venv\Scripts\pip install -e . huggingface_hub
.\.venv\Scripts\hf download kobimusic/copista-28m --include "*.pt" --local-dir models
```

The first `pip install` takes the CPU build of torch, a fraction of the size of
the GPU one; leave it out to let pip choose. The weights are on Hugging Face;
read their model card for the licence they are published under. Installed
anywhere else, set `COPISTERIA_HOME` to the folder (and `COPISTERIA_PYTHON` to
its Python, if that is not `.venv` inside it) in the MCP client's
configuration. `.venv/bin/python scripts/doctor.py`, or the `check_musescore_setup`
tool, says whether it was found.

### Optional: HanNoReE for handwritten parts

[HanNoReE](https://github.com/OmniOMR/HanNoReE) (OmniOMR) reads one handwritten
staff at a time into MusicXML. On handwritten parts it is the most accurate of
the recognisers the server knows; on a clean printed page copisteria is better.
`recognize_score_pages(recognizer="hannoree")` uses it: the server finds the
staves, cuts each one out, leaves out the empty staves of the music paper, and
joins what HanNoReE reads into one part.

Its code and model are released under **CC BY-NC-SA 4.0: non-commercial use
only**. It is never bundled with this project; you install it yourself, and the
server runs it as a separate program. It needs git, Python 3.10 or newer and
about 2.5 GB of disk. The weights file is a Python pickle, which can run code when loaded:
download it only from the project's own release page. The server looks for it
in your data folder's `hannoree`.

macOS or Linux (on macOS use `~/Library/Application Support/hannoree` instead
of `~/.local/share/hannoree`):

```bash
mkdir -p ~/.local/share/hannoree/weights && cd ~/.local/share/hannoree
python3 -m venv .venv
.venv/bin/pip install torch torchvision --index-url https://download.pytorch.org/whl/cpu
.venv/bin/pip install "hannoree @ git+https://github.com/OmniOMR/HanNoReE.git@v1.0.0"
.venv/bin/pip install --no-deps --ignore-requires-python "zeus @ git+https://github.com/OmniOMR/zeus.git@c8569eb1c8b5bb24511de6a5e53ef2450de6206c"
curl -L -o weights/hannoree.pt https://github.com/OmniOMR/HanNoReE/releases/download/v1.0.0/hannoree.pt
```

Windows PowerShell:

```powershell
New-Item -ItemType Directory -Force "$env:LOCALAPPDATA\hannoree\weights" | Out-Null
cd "$env:LOCALAPPDATA\hannoree"
python -m venv .venv
.\.venv\Scripts\pip install torch torchvision --index-url https://download.pytorch.org/whl/cpu
.\.venv\Scripts\pip install "hannoree @ git+https://github.com/OmniOMR/HanNoReE.git@v1.0.0"
.\.venv\Scripts\pip install --no-deps --ignore-requires-python "zeus @ git+https://github.com/OmniOMR/zeus.git@c8569eb1c8b5bb24511de6a5e53ef2450de6206c"
Invoke-WebRequest -OutFile weights\hannoree.pt https://github.com/OmniOMR/HanNoReE/releases/download/v1.0.0/hannoree.pt
```

The Zeus package provides the conversion of HanNoReE's output to MusicXML; it
is installed without its dependencies, at the commit HanNoReE v1.0.0 names in
its `requirements-zeus.txt`, as HanNoReE's own instructions say. These commands
install PyTorch for the CPU; for an NVIDIA GPU, which HanNoReE recommends,
install PyTorch from its CUDA index instead, as HanNoReE's README shows.
Installed anywhere else, set `HANNOREE_HOME` to the folder (and
`HANNOREE_PYTHON` or `HANNOREE_WEIGHTS` if the interpreter or the weights are
not in `.venv` and `weights/hannoree.pt` inside it) in the MCP client's
configuration. `check_musescore_setup` says whether it was found.

With both copisteria and HanNoReE installed, `second_opinion` has the other one
read the same pages and compares the two drafts bar by bar: the bars they read
differently come back as `read_again`, the ones to check against the page
first (see "A second opinion" in `docs/OMR.md`). Either way, a draft's bars
that do not add up are mended where one typical misreading explains them, and
every change is listed as a doubt to check against the page (`repair_bars`, on
by default; see "Bars that do not add up" in `docs/OMR.md`).

## Installing and starting the MuseScore plugin

The automated installer copies `musescore-mcp-websocket.qml` to:

```text
Documents/MuseScore4/Plugins
```

MuseScore can use a different path when configured under **Preferences > Folders > Plugins**. Pass that exact folder to `scripts/install_plugin.py --target ...` when needed.

The installer also writes the shared session token into the installed copy of
the plugin, and restricts that copy to your user account. This is what enables
token authentication: a QML plugin cannot read a file at run time, because Qt
blocks `XMLHttpRequest` access to local files. Reinstall the plugin whenever the
token changes, and never commit or share the installed copy.

Then:

1. Start MuseScore Studio 4.4 or newer.
2. Open **Plugins > Manage plugins**.
3. Enable **MuseScore Scribe MCP Bridge**.
4. Run **Plugins > MuseScore Scribe MCP Bridge**.
5. Keep MuseScore open while using live, inspection, save, export, or native replacement tools.

The plugin has to be run once per MuseScore session; MuseScore provides no way
for a plugin to start itself, and no command-line flag to start one. Assigning a
keyboard shortcut in **Plugins > Manage plugins > select the bridge > Edit
shortcut** makes that one key press.

To confirm it started, check MuseScore's log for the two `MCPBRIDGE` lines
(start MuseScore with `-d` to see them):

```text
MCPBRIDGE diagnostics version=1.0.0 ... tokenSource=provisioned
MCPBRIDGE READY 1.0.0 listening on port 8765 (protocol 1.0, auth provisioned)
```

`tokenSource=provisioned` means the shared token is in effect.
`trust-on-first-use` means the plugin was installed without one - reinstall it
with `scripts/install_plugin.py`.

The plugin has no remote service dependency. It opens a local WebSocket server on `127.0.0.1:8765` and waits for the Python MCP server.

Run these checks after plugin installation, with the project's own Python
(on Windows, `.\.venv\Scripts\python.exe` instead of `.venv/bin/python`):

```bash
.venv/bin/python scripts/doctor.py
.venv/bin/python scripts/smoke_test.py
```

`doctor.py` checks Python packages, server version, protocol markers, QML capabilities, and workspace access. `smoke_test.py` exercises canonical patching, MusicXML parsing, live payload generation, and sounding-pitch-preserving replacement without changing a real score.

## MCP client configuration generator

After setup, print ready-to-copy configuration for all supported clients:

```bash
.venv/bin/python scripts/print_client_configs.py
```

Windows:

```powershell
.\.venv\Scripts\python.exe .\scripts\print_client_configs.py
```

Use `--client` (`claude-code`, `claude-desktop`, `chatgpt-desktop`, `codex`, `chatgpt-web`, `cursor`, `windsurf`, `zed` or `continue`) to print one section, and `--scores FOLDER` to name a folder of scores (repeat it for several).

## Codex configuration

The Codex CLI, the Codex IDE extension and the ChatGPT desktop app read the same
file: `~/.codex/config.toml` on macOS and Linux, `%USERPROFILE%\.codex\config.toml`
on Windows (`CODEX_HOME` moves it). A server added in one is there in the
others.

### Codex config file

Add the generated block to the Codex `config.toml` file:

```toml
[mcp_servers.musescore]
command = "/absolute/path/to/musescore-scribe-mcp/.venv/bin/python"
args = ["/absolute/path/to/musescore-scribe-mcp/server.py"]
cwd = "/absolute/path/to/musescore-scribe-mcp"
required = true
startup_timeout_sec = 20
tool_timeout_sec = 240
default_tools_approval_mode = "writes"
```

The server allows only its own workspace and the folders named in `MUSESCORE_MCP_ALLOWED_ROOTS`; the working directory is not allowed implicitly. Name your scores folder in an `[mcp_servers.musescore.env]` table, as the generated block does. A 240-second tool timeout accommodates large MusicXML generation and full-score rendering.

On Windows the paths are written with doubled backslashes inside the quotes
(`"C:\\Users\\you\\..."`); the generated block already does this.

### Codex CLI registration

A direct registration is also possible. `--env` names your scores folder, and
goes before `--`:

```bash
codex mcp add musescore \
  --env MUSESCORE_MCP_ALLOWED_ROOTS="$HOME/Documents/MuseScore4/Scores" -- \
  /absolute/path/to/musescore-scribe-mcp/.venv/bin/python \
  /absolute/path/to/musescore-scribe-mcp/server.py
```

The command sets only the program and its environment. Add `cwd`, the
timeouts and the approval mode of the block above to the new
`[mcp_servers.musescore]` entry in `config.toml` afterwards.

### Suggested Codex workflow

1. Attach the PDF or page images to the Codex session.
2. Ask Codex to call the `transcribe_pdf_score` prompt.
3. Ask for a page-by-page inventory of instrumentation, transpositions, clefs, meters, keys, measure numbering, and system breaks before note entry.
4. Initialize all parts in score order with `initialize_score`, or provide a custom `ScoreSpec` to `create_score`.
5. Close any score open in MuseScore, then start `sync_score_to_musescore(mode="adaptive")`.
6. Transcribe a short common range across every part with `enter_score_measures`, one line of measure notation per bar.
7. Validate and visually review the current range before advancing.
8. Finish with strict validation. Close the live score in MuseScore (*File > Close*), or restart MuseScore and run the plugin again, then call `sync_score_to_musescore(mode="fidelity")`.
9. Export the requested files with `export_score` and `export_score_parts` (PDF, MusicXML, MIDI, audio or `.mscz`), which run MuseScore's command line and need no open window.

## ChatGPT configuration

ChatGPT reaches the server in two ways, and they are not alike.

### The ChatGPT desktop app

The desktop app (macOS, Windows and Linux) runs local servers itself, the same
way Codex does, and shares Codex's configuration file:

1. Print the block: `scripts/print_client_configs.py --client chatgpt-desktop --scores FOLDER`.
2. Either open *Settings → MCP servers → Add server* in the app, choose
   *STDIO* and enter the values from the block; or paste the block into
   `config.toml` as described under [Codex configuration](#codex-configuration).
3. Save, then select *Restart*.

The app starts the server as a local process: no tunnel and no open port are
involved.

### ChatGPT on the web

The website cannot start a program on your computer. It talks only to MCP
servers it can reach over HTTPS, added on ChatGPT's *Plugins* page with the plus
button and *Add custom MCP server* (or by a workspace administrator). To reach
this local server, OpenAI offers a **Secure MCP Tunnel**: a small program,
`tunnel-client`, runs on your computer, starts the server, and opens an
outbound connection to OpenAI that ChatGPT uses.
No port is opened on your computer.

1. Follow OpenAI's guide to install `tunnel-client` and create a tunnel in the
   OpenAI Platform's tunnel settings. Creating a tunnel needs permission to
   manage tunnels; `tunnel-client` itself runs with an API key, in
   `CONTROL_PLANE_API_KEY`, that may use it.
2. Print the commands: `scripts/print_client_configs.py --client chatgpt-web --scores FOLDER`.
   They register the server with the tunnel (`tunnel-client init … --mcp-command …`),
   check the profile (`tunnel-client doctor`) and start it
   (`tunnel-client run --profile musescore`). Fill in your tunnel's id. On
   macOS and Linux the allowed folders are part of the server's command; on
   Windows they are set in the PowerShell window, so run the tunnel from that
   same window. `check_musescore_setup` shows whether they reached the server.
3. In ChatGPT, open *Plugins*, select the plus button, then *Add custom MCP
   server*; under *Connection* choose *Tunnel* and select yours, as OpenAI's
   guide says.

Keep the tunnel running only while you work. Through it, ChatGPT can do what
the tools allow: read and write files in the folders you named. Keep those
folders narrow and leave write approvals on.

Which ChatGPT plans may add custom servers, and whether they may use tools that
write, is OpenAI's decision and has changed over time; check OpenAI's help
pages for your plan. The server itself still runs on your computer, so the
command-line tools and live editing in MuseScore work as they do with any other
client.

OpenAI's documentation:
[Secure MCP Tunnels](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels),
[connecting a server to ChatGPT](https://developers.openai.com/plugins/deploy/connect-chatgpt),
[MCP in Codex and the desktop app](https://learn.chatgpt.com/docs/extend/mcp).

## Claude Code configuration

Register the local stdio server:

```bash
claude mcp add --transport stdio --scope user musescore -- \
  /absolute/path/to/musescore-scribe-mcp/.venv/bin/python \
  /absolute/path/to/musescore-scribe-mcp/server.py
```

To work on scores kept outside the server's own workspace, name their folders
when registering (separate several with `:` on macOS and Linux, `;` on Windows;
the server's name goes before `-e`, which takes every argument after it up to
`--`):

```bash
claude mcp add --transport stdio --scope user musescore \
  -e MUSESCORE_MCP_ALLOWED_ROOTS="$HOME/Documents/MuseScore4/Scores" -- \
  /absolute/path/to/musescore-scribe-mcp/.venv/bin/python \
  /absolute/path/to/musescore-scribe-mcp/server.py
```

Confirm registration:

```bash
claude mcp list
```

Start a new Claude Code session after registering; `/mcp` in a session shows
whether the server is connected.

In the Claude Code session, attach or make the PDF pages accessible, then request the `transcribe_pdf_score` prompt. Use the same canonical/live/fidelity workflow described above.

A project-scoped registration can be used instead of `--scope user` when the MCP configuration should remain tied to one repository.

## Claude Desktop configuration

Open Claude Desktop's MCP configuration file and add:

```json
{
  "mcpServers": {
    "musescore": {
      "command": "/absolute/path/to/musescore-scribe-mcp/.venv/bin/python",
      "args": ["/absolute/path/to/musescore-scribe-mcp/server.py"],
      "cwd": "/absolute/path/to/musescore-scribe-mcp"
    }
  }
}
```

The file is `%APPDATA%\Claude\claude_desktop_config.json` on Windows, `~/Library/Application Support/Claude/claude_desktop_config.json` on macOS and `~/.config/Claude/claude_desktop_config.json` on Linux; *Settings → Developer → Edit Config* opens it. Add `"env": {"MUSESCORE_MCP_ALLOWED_ROOTS": "/path/to/your/scores"}` to name your scores folder, as the generated block does. On Windows, use an absolute path to `.venv\\Scripts\\python.exe`. Quit Claude Desktop completely and reopen it after saving the configuration; the server's own log is `mcp-server-musescore.log` in Claude's logs folder (`~/Library/Logs/Claude` on macOS, `%APPDATA%\Claude\logs` on Windows, `~/.config/Claude/logs` on Linux). Start MuseScore and run the QML bridge before invoking live tools.

## Generic PDF-to-score workflow

### 1. Inventory the source

Before creating the score, identify from the visible pages:

- score order and exact staff labels;
- doubled instruments and their numbering;
- transposing instruments and whether the source is written or concert pitch;
- clefs, key signatures, meters, pickup duration, and printed measure numbers;
- divisi, shared staves, condensed notation, percussion assignments, and multi-staff instruments;
- tempo, rehearsal marks, text, repeats, endings, and system/page breaks;
- obscured, cut-off, or genuinely uncertain notation.

Do not infer a hidden note merely to fill a rhythm. Record uncertainty in score metadata and return to it after contextual review.

### 2. Initialize every part

For common instruments, use `initialize_score`. Repeated profiles are numbered automatically:

```json
{
  "title": "Untitled transcription",
  "measures": 96,
  "first_measure_number": 1,
  "time_signature": "4/4",
  "key_fifths": 0,
  "parts": [
    {"instrument": "flute"},
    {"instrument": "flute"},
    {"instrument": "bb-clarinet"},
    {"instrument": "piano"},
    {"instrument": "percussion"}
  ]
}
```

Use `create_score` with an explicit `ScoreSpec` when an instrument is not in the built-in catalog, a custom staff setup is needed, or the source uses unusual transposition.

### 3. Work in synchronized measure batches

For a full score, do not finish one instrument from beginning to end before entering the others. Process a short common measure range across the complete system. This keeps meter changes, rehearsal marks, vertical harmony, and shared rhythmic structure aligned.

Use `enter_score_measures` with the latest `expected_revision` to enter bars written in the compact measure notation, keyed by measure number: it reads each bar in the part's written key and refuses the whole call if a bar does not fill its measure. `apply_score_patch` takes the same changes as event objects, and everything else - parts, metadata, single events. Multiple operations are committed atomically.

Use `strict_rhythm=false` while an intentionally incomplete draft is being assembled. Use `strict_rhythm=true` whenever a range is considered complete.

### 4. Review live progress

Start live mode once the structure is stable:

```text
sync_score_to_musescore(mode="adaptive", replace_current=false)
```

Each successful patch affecting measures refreshes that range when a live session is bound. The response lists notation deferred to fidelity mode.

### 5. Finalize advanced notation

After the notes and core rhythms have been reviewed:

```text
validate_score_document(strict_rhythm=true)
check_score_desks()
check_score_figures()
check_score_chords()
check_score_reprises()
sync_score_to_musescore(mode="fidelity")
```

The plugin cannot close a score, and MuseScore opens a file only when no score
is open. Before the last call, close the live score in MuseScore (*File >
Close*), or restart MuseScore and run the plugin again.

`check_score_desks` groups the parts that share a bar's rhythm and reports where
one of them lacks a mark the rest carry - an orchestral page marks its doubling
staves alike, so five staves slurred and a sixth not is worth a look. It is
advisory in both directions: parts do legitimately differ, and a mark the whole
desk is missing is invisible to it.

`check_score_figures` covers exactly that blind spot by comparing along the
other axis: a piece states its figures over and over and an engraver marks a
figure the same way each time, so a bar is checked against every *other* bar in
the score that shares its rhythm - which includes the bars that were read
correctly and the bars a reader has already corrected. Only absences are
reported, and grace notes are compared as a mark rather than as part of the
rhythm so that a missing acciaccatura cannot hide by making its bar a different
figure.

Both of those measure the score against its own habits, which means neither can
see a convention that was applied wrongly everywhere it applies - the majority
agrees with itself. `check_score_chords` is the check that does not depend on
the score's habits: at any instant the orchestra sounds a chord, and a chord
spells each letter once, so a C natural and a C sharp sounding at the same
moment on two staves cannot both be right. Everything is compared in concert
pitch, which makes it the only check that sees through a transposition - a horn
line read a step out is a plausible line in a plausible key until it is put
beside the parts playing with it. `least_overlap` keeps passing notes out.

`check_score_reprises` is the last axis and the one that catches a plain wrong
note. A piece states its music more than once and the two statements are the
same notes, so a bar and its restatement are two readings of one thing: where
they disagree, one was read wrong. The passage is found by rhythm; a sequence
and an ostinato are kept out by requiring that the two statements already
mostly agree and that the restatement not overlap what it repeats.

Review the imported MusicXML in MuseScore, adjust engraving where needed, and save to MSCZ from MuseScore's File menu.

### 6. Hand it out

```text
export_score(source_path="Orchestra.mscz", format="pdf")
export_score(source_path="Orchestra.mscz", format="mp3", bitrate=192)
export_score_parts(source_path="Orchestra.mscz", format="pdf")
export_score_parts(source_path="Orchestra.mscz", format="mp3", parts=["Violino 1"])
export_score_parts(source_path="Orchestra.mscz", format="mp3", tempo_factor=0.75)
```

`export_score` exports a whole score; `export_score_parts` exports the part each
player reads from, one file per instrument. MuseScore builds the parts itself, so
each carries the score's style sheet, its multi-bar rests and its own page turns -
a part, not a one-staff score, which is what a MusicXML round trip would give.
`tempo_factor` makes the audio or MIDI slower or faster for practice - every
tempo change in proportion, the score itself untouched.
Pass `source_path` to export a file on disk as it stands and keep its `.mscz`
layout; omit it to export the canonical document. The same two calls produce
audio: `format="mp3"` on the score is the play-through, and on the parts it is one
practice track per player, that line alone. `list_score_parts` names the
instruments first, and `parts` narrows the export by name or position, matching
loosely enough that `clarinetto 1` finds `Clarinetto 1 (B♭)`.

### 7. Split a desk, if the players want one staff each

```text
divide_score_desk(source_path="Orchestra.mscz", staff=10,
                  upper_name="Corno 1 (F)", upper_abbreviation="Cor. 1",
                  lower_name="Corno 2 (F)", lower_abbreviation="Cor. 2",
                  upper_words=["1."], alone=["71:3/8:upper"])

divide_score_desk(source_path="Orchestra.mscz", staff=15,
                  upper_name="Trombone 3", upper_abbreviation="Trbn. 3",
                  lower_name="Tuba", lower_abbreviation="Tb.",
                  lower_instrument="tuba", lower_words=["Tuba"])
```

A full score writes two players on one staff and says which of them is playing
with a chord of two notes, a second voice, a single note meaning both, or a
word - `1.`, `a2`, or on a mixed desk the instrument's own name. This reads
those off the `.mscz` and writes two staves, keeping the style sheet, the page
breaks, the slurs and the beams; the bracket is widened, the barline joins the
new pair, and every instrument keeps its own mixer track. A voice holding
nothing but rests is that player tacet whatever the words say, which is what
tells a bar where only the second horn plays from one where only the first does.

Two dynamics in one bar, one above the staff and one below, are one for each
player, and the file keeps the side even when both sit in the same voice. A
single dynamic says nothing by its side, so only a bar using both is read that
way. A slur or a hairpin whose two ends would land on different staves is kept
by neither and named in the report, with its bar and the player who lost it:
half a spanner is not a shorter spanner.

Which player a word means is yours to say, because the page cannot: pass
`upper_words` and `lower_words`. Pass `lower_instrument` where the two players
are different instruments, so the tuba gets a tuba's sound, clef and range.
Where the page prints a word the transcription never recorded, `alone` supplies
it as `"BAR:POSITION:SIDE"`.

### 8. Give a line to another instrument

```text
add_score_doubling(source_path="Orchestra.mscz", after="Fagotto 2",
                   name="Sax contralto (E♭)", abbreviation="Sax con.",
                   instrument="alto-saxophone", sources=["Fagotto 1:+1"])

add_score_doubling(source_path="Orchestra.mscz", after="Sax tenore (B♭)",
                   name="Sax baritono (E♭)", abbreviation="Sax bar.",
                   instrument="baritone-saxophone",
                   sources=["Trombone 3", "Tuba:+1"])
```

Adds a staff that plays music the score already has, written for an instrument
that may transpose and may read another clef. The sounding pitch is kept; the
written spelling and the key signature move by the new instrument's
transposition, the clef becomes its own, and the explicit accidentals are
dropped so MuseScore prints what the new key requires - a concert B flat is a B
flat on the oboe and a C on the soprano saxophone.

`sources` takes staff numbers or part names, each optionally followed by
`:OCTAVES` to move the line where the instrument can reach it. Name more than
one and they are tried in order, the first that plays in a bar providing it,
which is how a line written across a shared desk comes back together. The
report counts the notes falling outside the instrument's range, so the octave
is chosen on a count rather than a guess.

If somebody reads the result and corrects it by hand, `compare_scores`
says what they changed sorted by kind - slurs, rhythm, pitches, clefs,
barlines - which is what turns a list of bars into a list of habits, and
`scripts/splice_measures.py` puts newly rebuilt bars into their corrected file
without re-engraving the pages they have already fixed.

### 9. Check and correct a score that already exists

```text
read_score_file_staff(source_path="score.mscz", staff="Tromba 2 in F")
add_score_parts_from_musicxml(source_path="score.mscz",
                              musicxml_path="tromba1.musicxml", position="first")
check_score_transpositions(source_path="score.mscz",
                           staves=["Tromba 1 in F", "Tromba 1 in si♭", "Tromba 1 in C"])
check_score_courtesy_accidentals(source_path="score.mscz")
check_score_reading_risks(score_path="part.mscz", source="part.pdf", handwritten=true)
add_score_courtesy_accidentals(source_path="score.mscz")
add_score_rehearsal_marks_to_parts(source_path="score.mscz")
clear_score_key_signature(source_path="score.mscz", staff="Tromba 1 in C")
read_score_file_notation(source_path="score.mscz", parts=["Tromba 2 in F"],
                         start_measure=60, end_measure=64)
correct_score_file_measures(source_path="score.mscz", staff="Tromba 2 in F",
                            measures={"62": "e5:1/8 r:1/16 d5:1/16 c5:1/4 r:1/2"})
compare_scores(first="score.mscz", second="score-corrected.mscz")
```

These work on the `.mscz` a musician has corrected and laid out, directly, never
through MusicXML - which would lose the corrections, the style and the parts.
`read_score_file_staff` lists a staff's notes by real bar number (a multi-bar
rest counts as the bars it stands for), with the rehearsal letters, so a
companion part can be the checkpoint for a new one.
`add_score_parts_from_musicxml` puts a newly transcribed instrument into the
score without rebuilding it: the title, letters, voltas and repeats stay the
score's, and the parts already extracted keep working.
`check_score_transpositions` confirms that staves are one part for different
instruments - the same sounding notes, each spelled the way its own instrument
writes it, the same marks. The other three fix what a transposed part typically
lacks: the sign that cancels last bar's accidental, the letters of a part
extracted before they existed, and a key signature on an old part that writes
every accidental out.

To correct notes, read the bars back with `read_score_file_notation`: one line
per voice, plus each bar's dynamics, words, hairpins, rehearsal marks, repeats
and endings. Change only what is wrong and give the bars to
`correct_score_file_measures`. It replaces those bars of that part and nothing
else; the layout, the style and every other bar of the file stay as they were.
`compare_scores` then shows exactly what changed, marks moved inside a bar
included.

To check a transcription against the page it was read from,
`check_score_bars_against_page` counts the bars of every system of the page and
lines the transcription's bars up with them: given the bars of each system as
they were read, it says whether any bar is missing or entered twice, and which
systems the page counts differently. `proof_score_against_page` draws the same
thing: one image per page, each system of the page above the same bars of the
transcription, engraved by MuseScore. A multi-bar rest counts as the one bar
the page prints.

`check_score_reading_risks` lists the notes of a finished transcription
likeliest to be misread, to read again on the page before the part goes out: a
double bar the music runs through (a sharp right after a bar line, read as a
bar line), a sharp printed on a note that is already sharp, notes on ledger
lines above the staff, hollow heads, a change of metre or an unusual tuplet,
and multi-bar rests. With the page it also lists the heads the page reader puts
a step away. Each suspect says whether the page was measured or only a rule
applied.

A mark is changed on its own with `edit_score_file_marks`: an *ff* moved a bar
later, a word added or re-worded, a hairpin that starts on the second beat, a
double bar turned into the end of a repeat, a rehearsal number in a box. The
notes are not touched, the extracted parts follow, and either every change in
the list is made or none is.

The same tool swings a finished file for practice: `{"action": "add", "mark":
"swing", "bar": 15}` swings the eighths of every staff from bar 15 on and
prints nothing, `"text": "Swing feel"` prints the words as well, and a later
`"text": "Straight 8ths"` plays them even again. The ratio is the triplet
swing, 67, unless `ratio` gives another from 50 to 80. `read_score_file_notation`
lists the swing a file plays among each bar's marks (`swing 67`, `straight`),
printed or not.

MuseScore swings the eighths from a staff or system text that carries the
ratio. Its MusicXML import reads a `<swing>` the wrong way round (2 and 1 come
in as 50, straight) and drops one that stands with a tempo mark, and its
MusicXML export writes none. So a score exported from the canonical model has
its swing written into the `.mscz` after the import: the ratio set right, or a
text that plays and is not printed where MuseScore made none.

Every edit writes a new file in the workspace unless `output_path` names one. If
it names the source itself, the file is first checked to be unchanged since it
was read - a save made in MuseScore meanwhile is not overwritten - and the
previous version is kept in the workspace's `backups` folder. Every file written
is opened with MuseScore before the tool reports success.

## Prompt-driven instrument replacement and transposition

Two tools cover the replacement workflow.

### Canonical document replacement

```text
replace_score_instrument(
    document_id="...",
    part_id="...",
    target_instrument="baritone-saxophone",
    preserve="sounding_pitch",
    expected_revision=...
)
```

Range checking can use `range_tier="absolute"`, `"standard"`, or `"comfortable"`. Instrument profiles can store separate written and sounding limits for each tier. `range_policy="report"` is the safe default; `suggest_octaves` returns candidate register moves without editing, and `auto_octave` edits only when explicitly requested.

With `preserve="sounding_pitch"`, the server:

- computes the interval from the source and target written-to-sounding transpositions;
- transposes every written pitch with diatonic spelling;
- transposes written key signatures using the same interval;
- updates instrument name, abbreviation, MuseScore ID, MusicXML sound, playback metadata, transposition, default clefs, and configured ranges;
- verifies that sounding MIDI pitches remain unchanged;
- reports written and sounding notes outside the target range;
- attempts native replacement in a bound live MuseScore score.

With `preserve="written_pitch"`, notation remains unchanged while instrument metadata is replaced, so sounding pitch may change.

The default range policy is `report`, so the server never silently changes register. `fail`, `suggest_octaves`, and the explicitly requested `auto_octave` policy are also available. `auto_octave` is opt-in because it changes sounding register and therefore changes orchestration.

### Current MuseScore score replacement

```text
replace_current_musescore_instrument(
    part_index=0,
    target_instrument="baritone-saxophone"
)
```

This invokes MuseScore's native `Score.replaceInstrument` API on the zero-based part index. It is useful for a score that was not created from a canonical document. MuseScore determines its native instrument setup, playback sound, clef, and written transposition.

The built-in catalog stores MuseScore instrument IDs separately from MusicXML sound IDs. Native replacement sends the MuseScore `instruments.xml` ID first.

## File access and security

The MCP server accepts filesystem paths only inside configured roots.

The only default root is the canonical workspace (by default a `musescore-mcp/workspace`
folder in the platform's application-data directory, or the folder named by
`MUSESCORE_MCP_WORKSPACE`). The process working directory is not allowed implicitly.

Add trusted roots through `MUSESCORE_MCP_ALLOWED_ROOTS`. Do not add an entire home directory or system root merely for convenience.

The QML plugin:

- binds to localhost by default;
- requires a request ID;
- requires an idempotency key for every write;
- limits message size;
- serializes score writes into MuseScore undo transactions;
- caches recent write results to prevent duplicate application after a lost reply.

See [SECURITY.md](../SECURITY.md) for reporting and deployment guidance.

## Known limitations

Limits of this project:

- The repository has no bundled OMR engine. Accuracy depends on the client
  reading the source pages and on human review. The optional Audiveris draft is
  for clean printed scores only; the optional copisteria and HanNoReE drafts
  read handwriting too, but miss or misread a share of a handwritten part's
  notes, so every draft is checked bar by bar against the page.
- Direct live mode covers core notation, not every advanced MusicXML feature. The
  fidelity path is required for the complete represented score.
- Very dense orchestral pages should use small live chunks; configure
  `MUSESCORE_MCP_LIVE_CHUNK_MEASURES` when necessary.
- Unit, protocol, schema, MusicXML, and static QML tests do not replace a GUI run
  on the exact MuseScore build and operating system being used. Use
  `scripts/gui_runtime_test.py` for the automated GUI pass and
  `docs/GUI_TEST_CHECKLIST.md` for the manual one.

Limits of MuseScore's plugin API, verified on 4.7.4 to 4.7.8 and detailed with the
evidence in [COMPATIBILITY.md](../COMPATIBILITY.md):

- The bridge can open a file only when MuseScore has no score open, and cannot
  close a score at all. One bridge-opened score per MuseScore session.
- The bridge cannot write an MSCZ. MuseScore's plugin writer refuses and opens a
  modal dialog, so the bridge refuses first with `WRITE_FORMAT_UNSUPPORTED`.
  Export MusicXML, MXL, PDF, PNG, SVG or MIDI, or save the score in MuseScore.
- MuseScore reports no usable modified flag to a plugin, so the bridge cannot
  tell whether a score has unsaved changes. Closing therefore always requires an
  explicit `discard_unsaved_changes=true`.
- Opening, closing, undo and redo complete asynchronously; the server waits for
  the result rather than assuming it.
- `Score.replaceInstrument` is present on 4.7.7 and 4.7.8. It was reported
  absent on 4.7.4 to 4.7.6 by a reading taken before a score was open; not
  re-measured. It belongs to a score, so call `get_musescore_capabilities` with the
  score open before depending on native replacement: with none open it says no.
- MuseScore terminates on an internal assertion if a plugin replies to a
  WebSocket client that has already disconnected, and its API offers no
  disconnect signal. The bridge avoids every operation that could block long
  enough for that to happen, and the client sends no keepalive that could close a
  connection mid-command. Raise `MUSESCORE_MCP_COMMAND_TIMEOUT` for very large
  exports.

## After updating MuseScore

The server finds every MuseScore installed - on `PATH`, in the usual
application folders, and AppImages in `~/Applications`, `~/.local/bin` and
`~/Downloads` - and uses the newest MuseScore 4 from 4.4 on, so a new version is
picked up without changing any setting. `MUSESCORE_EXECUTABLE` names one
explicitly and overrides the choice; `MUSESCORE_MCP_DISCOVER=0` turns the
search off. `get_musescore_installation` says which one is in use, every other
installation found, and whether its version has been verified.

`.venv/bin/python scripts/check_musescore_update.py` checks which MuseScore the
server now uses, whether the bridge inside MuseScore is current, and runs every
test against the new version (install the test tools once first:
`.venv/bin/python -m pip install -r requirements-dev.txt`); when they pass, it records that version as
verified on this machine. What
each step means, and the one manual check left, is in
[COMPATIBILITY.md](../COMPATIBILITY.md#after-updating-musescore).

## Troubleshooting

### The score does not change in the open MuseScore window

Confirm all of the following:

1. MuseScore Studio is open.
2. The QML bridge is enabled and currently running.
3. `connect_to_musescore` succeeds.
4. The canonical document is bound with `sync_score_to_musescore(mode="adaptive")`.
5. The patch affected the requested live range.
6. The returned `unsupported` list does not indicate that only advanced notation was changed.

Generating MusicXML alone is an offline operation and will not modify the visible window.

### Connection refused on port 8765

Run the plugin again from the MuseScore **Plugins** menu. Check that no other process is using the port. Change both `bridgePort` in the QML file and `MUSESCORE_MCP_PORT` only when a different port is required.

### MuseScore already has a score open

The bridge refuses to open a file while a score is on screen, and reports
`SCORE_ALREADY_OPEN` with the name of the score in the way. This is not a policy
choice: MuseScore's `readScore` ignores the path when a score is open and returns
the current score instead, so continuing would edit the wrong one.

Close the score in MuseScore - the bridge cannot do it, because MuseScore's
plugin API has no working close - or restart MuseScore, then run the plugin
again.

### Native instrument replacement is unavailable

Open the score, then run `get_musescore_capabilities` and check `nativeReplaceInstrument`: with no score open it is always false. It is present on MuseScore 4.7.7 and 4.7.8; it was reported absent on 4.7.4 to 4.7.6 by a reading taken before a score was open, not re-measured. Canonical replacement and MusicXML export work regardless.

### A rendered PDF cannot be created

Set `MUSESCORE_EXECUTABLE` to the exact MuseScore executable, or use `method="bridge"` with the QML bridge running and no conflicting open score.

More diagnostics are in [docs/TROUBLESHOOTING.md](TROUBLESHOOTING.md).

## Development

```bash
python -m pip install -r requirements-dev.txt
python -m ruff check .              # lint
python -m mypy                      # type check
python -m pytest                    # unit, protocol, and integration tests
python scripts/check_server_startup.py   # the server really starts over stdio
python scripts/coverage_gate.py     # coverage thresholds
python scripts/quality_gate.py      # everything above, plus release checks
```

With a MuseScore command line available, these also run real MuseScore:

```bash
python scripts/verify_musescore_instruments.py    # every catalog instrument, 0 mismatches
python scripts/verify_musescore_drumsets.py       # 60 percussion sounds, 0 mismatches
python scripts/musescore_roundtrip.py             # generated fixtures through MuseScore
```

With MuseScore open and the bridge running, `scripts/gui_runtime_test.py` runs
the GUI acceptance suite. On X11, `scripts/restart_bridge.py` reinstalls the
plugin, restarts MuseScore and starts the bridge unattended, once the plugin has
a keyboard shortcut assigned.

The test suite covers score initialization, full-score MusicXML/MXL import/export, extended patch operations, recovery checkpoints, validation, live written/sounding pitch mapping, transposition and range invariants, WebSocket envelopes, idempotency, MCP registration, path allow-lists, archive safety, and QML static structure.

See [CONTRIBUTING.md](../CONTRIBUTING.md), [docs/ARCHITECTURE.md](ARCHITECTURE.md), [docs/SCORE_SCHEMA.md](SCORE_SCHEMA.md), [docs/NOTATION.md](NOTATION.md), [docs/OMR.md](OMR.md), [docs/TRANSCRIBING.md](TRANSCRIBING.md), [docs/LIVE_MODE.md](LIVE_MODE.md), [docs/TRANSPOSITION.md](TRANSPOSITION.md), and [docs/PROTOCOL.md](PROTOCOL.md).

## What was verified, and how

| Document | Contents |
|---|---|
| [COMPATIBILITY.md](../COMPATIBILITY.md) | Verified versions, and MuseScore's plugin-API behaviour measured operation by operation. **Read this before planning a live workflow.** |
| [GUI_TEST_RESULTS.md](../GUI_TEST_RESULTS.md) | The automated GUI acceptance run against a live MuseScore |
| [CHANGELOG.md](../CHANGELOG.md) | What each release contains |

Nothing in those documents is a claim without a command behind it. After a
MuseScore upgrade, re-run `scripts/verify_musescore_instruments.py` and
`scripts/verify_musescore_drumsets.py`: MuseScore's instrument and percussion
data are version-specific, and a non-zero exit means the catalog needs
regenerating from the script's output.
