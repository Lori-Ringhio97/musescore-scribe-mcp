# Setting it up, step by step

This page is for musicians: no programming is needed, only copying a few
commands. It takes about ten minutes. At the end, an AI assistant such as
Claude can read your PDFs, write scores, correct parts and export them, and -
when MuseScore is open - edit the score on your screen.

## What you need

- **MuseScore Studio 4.4 or newer**, from [musescore.org](https://musescore.org).
- **Python 3.10 or newer.** Type `python3 --version` in a terminal (`python
  --version` on Windows): it must say 3.10 or higher.
  - On macOS the built-in `python3` is often 3.9. Install a newer one from
    [python.org](https://www.python.org) or with `brew install python`, then
    name it when you run the setup, for example `PYTHON=python3.12 ./setup.sh`.
  - On Ubuntu or Debian, also run `sudo apt install python3-venv`, or the
    setup cannot create its environment.
  - On Windows, install it from [python.org](https://www.python.org) and tick
    *Add Python to PATH*.
- **An AI client that speaks MCP**: Claude Desktop, Claude Code, the ChatGPT
  desktop app, Codex, Cursor, Windsurf, Zed or Continue. ChatGPT in a web
  browser needs an extra step, described below.
- *Optional, to read PDF pages:* poppler. On macOS `brew install poppler`; on
  Ubuntu or Debian `sudo apt install poppler-utils`; on Windows, the poppler
  build for Windows, with its `bin` folder added to PATH. Without it,
  everything works except the tools that measure a printed page.
- *Optional, to read a PDF exported by a notation program:* MuPDF's `mutool`
  (`brew install mupdf-tools`, or `sudo apt install mupdf-tools`). Only
  `read_engraved_pdf` needs it.
- *Optional, for a first draft of a clean printed score:*
  [Audiveris](https://github.com/Audiveris/audiveris/releases), installed
  from its release page. The server runs it as a separate program when you
  ask for `recognize_score_pages`; if it is installed somewhere unusual, set
  `AUDIVERIS_EXECUTABLE` to the program in the client's configuration.
- *Optional, for a first draft of a handwritten part (and of print):*
  [copisteria](https://github.com/kobimusic/copisteria) with its weights, in
  its own virtual environment in your data folder (git, Python 3.12+ and about
  1.5 GB). On Linux - on macOS use `~/Library/Application Support/copisteria`,
  on Windows `%LOCALAPPDATA%\copisteria` and `.venv\Scripts\`:

  ```bash
  git clone https://github.com/kobimusic/copisteria ~/.local/share/copisteria
  cd ~/.local/share/copisteria
  python3 -m venv .venv
  .venv/bin/pip install torch torchvision --index-url https://download.pytorch.org/whl/cpu
  .venv/bin/pip install -e . huggingface_hub
  .venv/bin/hf download kobimusic/copista-28m --include "*.pt" --local-dir models
  ```

  Somewhere else, set `COPISTERIA_HOME` (and `COPISTERIA_PYTHON`) in the
  client's configuration. ["Optional: copisteria for handwritten
  parts"](GUIDE.md#optional-copisteria-for-handwritten-parts) in the guide has
  the Windows commands.
- *Optional, for the most accurate first draft of a handwritten part:*
  [HanNoReE](https://github.com/OmniOMR/HanNoReE), in its own virtual
  environment in your data folder's `hannoree`, with its weights (about 2.5 GB in
  all).
  It is for **non-commercial use only** (CC BY-NC-SA 4.0). ["Optional:
  HanNoReE for handwritten parts"](GUIDE.md#optional-hannoree-for-handwritten-parts)
  in the guide has the commands for each system.

## 1. Download and install

Download this project - the green **Code** button, then *Download ZIP*, or a
release from the Releases page - and unpack it somewhere you will keep it, for
example in your Documents folder. Open a terminal in that folder and run:

- macOS or Linux: `./setup.sh`
- Windows (PowerShell): `.\setup.ps1`

If PowerShell says that running scripts is disabled on this system, run
`powershell -ExecutionPolicy Bypass -File .\setup.ps1` instead.

This creates a private Python environment in the folder, installs what the
server needs, and copies the plugin into MuseScore's plugin folder.

## 2. Tell your AI client about it

Run, in the same terminal, naming the folder where you keep your scores.

On macOS or Linux:

```bash
.venv/bin/python scripts/print_client_configs.py --scores ~/Documents/MuseScore4/Scores
```

On Windows (PowerShell):

```powershell
.\.venv\Scripts\python.exe scripts\print_client_configs.py --scores "$HOME\Documents\MuseScore4\Scores"
```

It prints the configuration for every common client with the right paths
already filled in; each one says where it goes. Add `--client NAME` to print
only yours. Then:

| Client | What to do |
|---|---|
| **Claude Desktop** | *Settings → Developer → Edit Config* opens `claude_desktop_config.json` (`%APPDATA%\Claude\` on Windows, `~/Library/Application Support/Claude/` on macOS, `~/.config/Claude/` on Linux). Paste the block; if the file already has an `mcpServers` section, add only the `"musescore": {…}` entry inside it. Save, quit Claude completely and reopen it. |
| **Claude Code** | Run the printed `claude mcp add …` command once. The tools appear in the next session. |
| **ChatGPT desktop app** | *Settings → MCP servers → Add server*, choose *STDIO* and enter the values of the printed block; or paste the block into `~/.codex/config.toml` (`%USERPROFILE%\.codex\config.toml` on Windows). Then select *Restart*. |
| **Codex** | The same `config.toml` as the ChatGPT desktop app. |
| **ChatGPT in a browser** | The website cannot start a program on your computer. OpenAI's *Secure MCP Tunnel* connects it: see [ChatGPT configuration](GUIDE.md#chatgpt-configuration) in the guide. It needs an OpenAI Platform API key and a plan that allows custom servers. |
| **Cursor, Windsurf, Zed, Continue** | Paste the block into the settings file the printout names, and restart. |

The tools can only open and save files in the folders you name here - and in
the server's own workspace folder - so name the folder your scores are in. Several
folders are allowed: repeat `--scores`.

## 3. Check it

Ask your assistant: *"Run check_musescore_setup."* It answers with what works
and, for anything that does not, what to do about it in plain words. If you
report a problem, include that answer.

## 4. Use MuseScore live (optional)

Everything above works with MuseScore closed: transcribing, correcting `.mscz`
files, exporting PDFs, parts and practice audio. To let the assistant edit the
score open on your screen:

1. Start MuseScore.
2. **Plugins > Manage plugins**: enable *MuseScore Scribe MCP Bridge*.
3. Run it from the **Plugins** menu - once each time you start MuseScore.
   Assigning it a keyboard shortcut under **Manage plugins > Edit shortcut**
   makes that one key.

## What to ask for

- *"Transcribe this PDF into a MuseScore score."*
- *"Compare my corrected file with your transcription and tell me what I
  changed."*
- *"Export every part as a PDF, and an mp3 of each at 75% speed."*
- *"Add a baritone saxophone that doubles the bassoon."*
- *"Which accidentals is my transposed part missing?"*

When something does not work, [TROUBLESHOOTING.md](TROUBLESHOOTING.md) starts
with the common cases.
