# MuseScore Scribe MCP

[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)
![MuseScore Studio 4.4+](https://img.shields.io/badge/MuseScore%20Studio-4.4%2B-blue.svg)

Let an AI assistant work on your scores in MuseScore Studio.

This is an [MCP](https://modelcontextprotocol.io) server. It connects an
assistant such as Claude or ChatGPT to MuseScore Studio 4. You ask in words,
and the assistant does the work in MuseScore:

- **Copy music from paper.** Give it a PDF or a photo of a part or a full score,
  printed or handwritten, and it writes the notes into a MuseScore file bar by
  bar. A bar that does not add up is refused before it is written.
- **Correct and compare.** It reads a score back as text, compares two versions
  note by note and says what changed, and colours the changed notes in a copy.
- **Transpose and rearrange.** It puts a line on another instrument with the
  right transposition and key, splits a shared staff into two players, adds a
  doubling, and checks every note against the instrument's range.
- **Lay out a part the way a player reads it:** repeats, D.C. and D.S. with
  Coda, rehearsal marks, courtesy accidentals.
- **Export** the score and its parts as PDF, MusicXML, MIDI or audio, including
  practice audio at a slower speed and swing where the part asks for it.

Most of the work is done on MuseScore files directly, through MuseScore's
command line, with MuseScore closed. A small plugin inside MuseScore lets the
assistant also edit the score open on your screen, so you can watch the notes
arrive.

## How it reads a page

The assistant reads the page itself, by looking at it, as you would. The
server does not decide what a note is. It helps with what is easy to get wrong
by eye:

- it finds the staves and the bar lines and counts the bars of each line, so a
  skipped bar shows up;
- it draws a close-up of a staff with every line and space labelled with its
  note name, so each note is read against a label instead of by counting
  ledger lines;
- it marks where it thinks the noteheads are, as a second opinion;
- it tells a crescendo from a diminuendo by the shape of the ink;
- it draws each line of the page above the same bars as they were entered, for
  proof-reading.

If you have a music-recognition program installed, the server can run it to
make a first draft: [Audiveris](https://github.com/Audiveris/audiveris) or
[copisteria](https://github.com/kobimusic/copisteria) for a printed score, and
[HanNoReE](https://github.com/OmniOMR/HanNoReE) (non-commercial use only) or
copisteria for a handwritten part. With two of them installed, it can read the
pages twice and name the bars they read differently. A draft is only a
starting point, and it is checked bar by bar like everything else.

What cannot be read on the page is not invented. It is reported as a doubt, for
you to decide.

## What you need

| | |
|---|---|
| MuseScore Studio | 4.4 or newer; verified on 4.7.4 to 4.7.8 ([COMPATIBILITY.md](COMPATIBILITY.md)) |
| Python | 3.10 or newer, on Windows, macOS or Linux |
| An MCP client | Claude Desktop, Claude Code, the ChatGPT desktop app, Codex, Cursor, Windsurf, Zed, Continue… |
| To read PDF pages (optional) | poppler: `brew install poppler`, `sudo apt install poppler-utils`, or the Windows build on PATH |
| To read a PDF a notation program exported (optional) | MuPDF's `mutool`: `brew install mupdf-tools` or `sudo apt install mupdf-tools` |
| First drafts (optional) | Audiveris, copisteria and/or HanNoReE ([docs/SETUP.md](docs/SETUP.md#what-you-need)) |

## Install

Download the project - the archive of the
[latest release](https://github.com/Lori-Ringhio97/musescore-scribe-mcp/releases/latest),
or `git clone https://github.com/Lori-Ringhio97/musescore-scribe-mcp.git` - and
unpack it where you will keep it. Open a terminal in that folder and run:

| Windows (PowerShell) | macOS / Linux |
|---|---|
| `.\setup.ps1` | `./setup.sh` |

This creates a private Python environment in the folder, installs what the
server needs, and copies the plugin into MuseScore's plugin folder.

If PowerShell says that running scripts is disabled, run
`powershell -ExecutionPolicy Bypass -File .\setup.ps1` instead. If the setup
stops because your Python is too old, [docs/SETUP.md](docs/SETUP.md#what-you-need)
says how to get a newer one.

Then print the configuration for your assistant, naming the folder your scores
are in. The tools may only open and save files there and in their own
workspace:

| Windows (PowerShell) | macOS / Linux |
|---|---|
| `.\.venv\Scripts\python.exe scripts\print_client_configs.py --scores "$HOME\Documents\MuseScore4\Scores"` | `.venv/bin/python scripts/print_client_configs.py --scores ~/Documents/MuseScore4/Scores` |

It prints a ready-to-paste block for every client, with this computer's paths
filled in, and says where each one goes. [docs/SETUP.md](docs/SETUP.md) walks
through it step by step.

## Connect your assistant

| Client | Where the configuration goes |
|---|---|
| **Claude Desktop** | *Settings → Developer → Edit Config*, which opens `claude_desktop_config.json`: `%APPDATA%\Claude\` on Windows, `~/Library/Application Support/Claude/` on macOS, `~/.config/Claude/` on Linux. If the file already has an `mcpServers` section, add only the `"musescore": {…}` entry inside it. Quit and reopen Claude. |
| **Claude Code** | One command: `claude mcp add --transport stdio --scope user musescore -- <python> <path>/server.py` (the printed version fills in the paths). |
| **ChatGPT desktop app and Codex** | *Settings → MCP servers → Add server* in the app, or `~/.codex/config.toml` (`%USERPROFILE%\.codex\config.toml` on Windows), shared by the app and the Codex CLI. |
| **ChatGPT on the web** | ChatGPT's website reaches only remote servers over HTTPS. OpenAI's *Secure MCP Tunnel* can carry this local server to it; see [ChatGPT configuration](docs/GUIDE.md#chatgpt-configuration). |
| **Cursor, Windsurf, Zed, Continue** | Their MCP settings file; the printed block names it. |

Then ask the assistant: *"Run check_musescore_setup."* It answers with what
works and, for anything that does not, what to change, in plain words.

### Live editing in MuseScore (optional)

Everything above works with MuseScore closed. To let the assistant also edit
the score open on your screen, start MuseScore, enable **MuseScore MCP
Orchestral Bridge** under *Plugins → Manage plugins*, and run it from the
*Plugins* menu once each time MuseScore starts. The plugin listens only on this
computer (`127.0.0.1`) and asks for the token the setup script wrote into it.

## What to ask for

- *"Transcribe this PDF into a MuseScore score."*
- *"Compare my corrected file with your transcription and tell me what I
  changed."*
- *"Export every part as a PDF, and an mp3 of each at 75% speed."*
- *"Add a baritone saxophone that doubles the bassoon."*
- *"Which accidentals is my transposed part missing?"*

## Documentation

| Document | What it is for |
|---|---|
| [docs/SETUP.md](docs/SETUP.md) | Installing, step by step, on each system |
| [docs/GUIDE.md](docs/GUIDE.md) | Everything in detail: how it works, live editing, configuring each client, workflows, limits |
| [docs/TRANSCRIBING.md](docs/TRANSCRIBING.md) | The method for copying music from a page, and the mistakes that are easy to make |
| [docs/NOTATION.md](docs/NOTATION.md) | The one-line notation a bar is written in |
| [docs/TOOLS.md](docs/TOOLS.md) | Every tool, with its parameters |
| [docs/OMR.md](docs/OMR.md) | How the page is measured, and the optional recognisers |
| [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) | When something does not work |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | How the server, the workspace and the plugin fit together |
| [COMPATIBILITY.md](COMPATIBILITY.md) | What each MuseScore version can and cannot do |

## Tools

<!-- tools:start -->

| Area | Tools |
|---|---|
| Connection | `check_musescore_setup`, `connect_to_musescore`, `get_musescore_capabilities`, `get_musescore_mcp_configuration`, `get_musescore_status`, `ping_musescore` |
| Scores open in MuseScore | `close_current_score`, `export_current_score`, `list_open_scores`, `open_score_in_musescore`, `save_current_score`, `save_current_score_as`, `set_musescore_concert_pitch`, `set_musescore_score_metadata` |
| Reading the open score | `get_current_score_metadata`, `get_current_score_range`, `get_musescore_selection` |
| Instrument catalog | `get_instrument`, `get_percussion_sound`, `list_instrument_families`, `list_percussion_sounds`, `search_instruments` |
| Canonical score, checks, live sync and recovery | `apply_score_patch`, `check_score_chords`, `check_score_desks`, `check_score_figures`, `check_score_part_range`, `check_score_reprises`, `create_score`, `create_score_checkpoint`, `delete_score_document`, `enter_score_measures`, `generate_musicxml`, `generate_mxl`, `get_live_score_status`, `get_score`, `get_score_history`, `get_score_notation`, `get_score_schema`, `get_synchronization_capabilities`, `get_workspace_integrity`, `import_musicxml`, `initialize_score`, `list_score_checkpoints`, `list_score_documents`, `preview_live_replacement`, `refresh_live_score`, `render_score_document`, `replace_current_musescore_instrument`, `replace_score`, `replace_score_instrument`, `restore_score_checkpoint`, `roundtrip_musicxml`, `save_score_document_file`, `set_active_score`, `suggest_score_part_octaves`, `sync_score_to_musescore`, `validate_score_document` |
| Measure notation | `parse_measure_notation` |
| The method | `get_transcription_method` |
| Exports, parts, desks and doublings | `add_score_doubling`, `divide_score_desk`, `export_score`, `export_score_parts`, `get_musescore_installation`, `list_score_parts` |
| Existing .mscz files | `add_score_courtesy_accidentals`, `add_score_parts_from_musicxml`, `add_score_rehearsal_marks_to_parts`, `check_score_bars_against_page`, `check_score_courtesy_accidentals`, `check_score_reading_risks`, `check_score_transpositions`, `clear_score_key_signature`, `compare_scores`, `correct_score_file_measures`, `delete_score_file_bars`, `edit_score_file_marks`, `lay_out_score_jumps`, `lay_out_score_like_source`, `mark_score_differences`, `proof_score_against_page`, `read_score_file_notation`, `read_score_file_staff`, `rename_score_part`, `set_score_credits`, `set_score_drum_kit`, `set_score_typography` |
| Reading a printed page | `evaluate_score_reading`, `measure_score_hairpin`, `measure_score_page`, `read_engraved_pdf`, `read_score_staff`, `recognize_score_pages`, `render_score_band`, `render_score_staff` |
| Low-level editing in MuseScore | `add_note_at`, `add_rest_at`, `append_measures_in_musescore`, `redo_musescore`, `select_measure_in_musescore`, `undo_musescore` |

Every tool, with its parameters: [docs/TOOLS.md](docs/TOOLS.md). 102 in all.

<!-- tools:end -->

The six page-measuring tools (`measure_score_page`, `read_score_staff`,
`render_score_staff`, `render_score_band`, `measure_score_hairpin`,
`evaluate_score_reading`) need numpy and poppler; without them the server
offers the other 96.

For transcribing, the assistant enters whole bars (`enter_score_measures`).
The note-by-note tools under *Low-level editing in MuseScore* are for small
fixes in the open score.

## Your files

The server reads and writes only inside the folders it is allowed: its own
workspace and the folders you list in `MUSESCORE_MCP_ALLOWED_ROOTS` (the
`--scores` folders of the printed configuration). The plugin inside MuseScore listens only on
this computer and requires a token. See [SECURITY.md](SECURITY.md).

## Contributing

Bug reports and pull requests are welcome; see
[CONTRIBUTING.md](CONTRIBUTING.md). When you report a problem, include the
answer of `check_musescore_setup`, or the output of
`.venv/bin/python scripts/doctor.py` (Windows:
`.\.venv\Scripts\python.exe scripts\doctor.py`).

## License

MIT. See [LICENSE](LICENSE).

Written from scratch with [Claude Code](https://claude.com/claude-code). A few
ideas were inspired by other MuseScore MCP servers -
[ghchen99/mcp-musescore](https://github.com/ghchen99/mcp-musescore),
[JordanSucher/musescore-mcp](https://github.com/JordanSucher/musescore-mcp),
[nukeop/musescore-mcp](https://github.com/nukeop/musescore-mcp),
[tskovlund/mcp-score](https://github.com/tskovlund/mcp-score) and
[raulkivi/sheet-music-mcp](https://github.com/raulkivi/sheet-music-mcp) - but no
code was taken from them. The page reader follows methods described by the
open-source music readers [Audiveris](https://github.com/Audiveris/audiveris),
[oemer](https://github.com/BreezeWhite/oemer),
[homr](https://github.com/liebharc/homr) and
[Moonlight](https://github.com/tensorflow/moonlight), and the papers they
cite; it was written from those descriptions, not from their code. The
optional draft of a handwritten part is made by
[copisteria](https://github.com/kobimusic/copisteria), developed by KobiMusic
(https://kobi.music) and released under the Apache License 2.0; the optional
draft read staff by staff is made by
[HanNoReE](https://github.com/OmniOMR/HanNoReE), developed by OmniOMR, whose
model is released under CC BY-NC-SA 4.0 for non-commercial use. Both are run
as the user installed them, and none of their code or weights are part of this
project.
