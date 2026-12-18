# Changelog

## 1.0.0

First public release.

**MCP server** (Python 3.10 or newer, MCP SDK 2.x, stdio)

*Scores*

- A canonical score model - parts, staves, voices, tuplets, grace notes, ties,
  slurs, articulations, dynamics, harmonies, lyrics, repeats, transpositions,
  percussion - stored as revision-checked JSON with checkpoints and a journal.
- MusicXML 4.0 and MXL export and import, with a round-trip comparison. A
  score written from the model ends on a final bar line, and a score of one
  part names its instrument once, at the top left of the first page.
- A one-line measure notation for entering bars and reading them back, chord
  symbols included. `enter_score_measures` enters a page of bars at once, each
  read in the key the part prints there, and enters nothing until every voice
  of every bar fills its measure.
- `initialize_score` takes the key the music sounds in and gives each
  transposing part the key it prints (`key_is_written` for a part copied from
  its own page), and starts a score on an upbeat numbered 0 (`pickup`).
- Tempo words become MuseScore's own tempo marks, and a tempo given only in
  words plays at the standard metronome mark for it. Words that ask for a
  swing ("Swing", "Shuffle", "16th swing") swing the eighths or sixteenths, and
  "Straight 8ths" or a straight style plays them even again.
- A tuplet's number is printed on the side the page prints it (`{3:2u ...}`,
  `{3:2d ...}`).
- Instrument catalog with transpositions, clefs and ranges; instrument
  replacement with written and sounding pitch kept apart; range checks and
  octave suggestions.

*Checks*

- Validation of rhythm, voices, ties, dynamics, hairpins, repeats and endings
  that never close, courtesy accidentals, accidentals not carried to the end
  of their bar, and a sharp printed twice on one note in a bar.
- Score-wide checks that hold a bar against something outside itself: the
  parts of one desk (`check_score_desks`), repeated figures
  (`check_score_figures`), chord spelling across staves (`check_score_chords`)
  and reprises, including one moved by an interval (`check_score_reprises`).

*Existing `.mscz` files*, edited directly rather than through MusicXML, with
the extracted parts following every edit:

- Read a staff, or bars as measure notation with each bar's marks
  (`read_score_file_staff`, `read_score_file_notation`).
- Correct bars (`correct_score_file_measures`), add, move or remove marks,
  swing included (`edit_score_file_marks`), and take bars out
  (`delete_score_file_bars`).
- Compare two versions note by note, every difference given a kind, and colour
  the differing notes in a copy (`compare_scores`, `mark_score_differences`).
- Check one part written in several transpositions
  (`check_score_transpositions`), print the courtesy accidentals a
  transposition needs (`check_score_courtesy_accidentals`,
  `add_score_courtesy_accidentals`), and take a key signature off a staff that
  writes every accidental out (`clear_score_key_signature`).
- Split a shared staff into two players (`divide_score_desk`), add a doubling
  staff (`add_score_doubling`), add newly transcribed parts
  (`add_score_parts_from_musicxml`), give extracted parts their rehearsal marks
  (`add_score_rehearsal_marks_to_parts`), change a drum kit
  (`set_score_drum_kit`) and rename a part (`rename_score_part`).
- Lay a part's jumps out as a player sets them - segno, Fine, To Coda, the
  D.S. or D.C. and the Coda (`lay_out_score_jumps`) - and lay a score out page
  for page like its source, for proof-reading (`lay_out_score_like_source`).
- Set the title, subtitle, composer, lyricist, arranger and part name
  (`set_score_credits`), and the fonts, text sizes, bar numbers and instrument
  names (`set_score_typography`).
- Check a transcription against its page: the bars of every system
  (`check_score_bars_against_page`), a proof sheet with each system of the page
  above the same bars engraved by MuseScore (`proof_score_against_page`), and
  the notes likeliest to be misread (`check_score_reading_risks`).

*Export*

- Scores and parts to PDF, PNG, SVG, MusicXML, MIDI, `.mscz` and audio through
  the MuseScore command line (`export_score`, `export_score_parts`), with
  practice audio at any speed from a quarter to double.
- The newest MuseScore 4 installed is found and used, and each version is
  reported as verified or untested (4.7.4 to 4.7.8 verified). An AppImage that
  cannot mount itself is run from a copy unpacked once per build. A file from
  MuseScore 1 or 2 is opened too, and the reply says so.

*Reading a page*

- Page measurement for PDF scans and photographs: staves and their drift, bar
  lines graded staff by staff, repeat signs, notehead positions, hairpin
  direction, and crops ruled by the printed lines. Every staff is straightened
  before it is read. On a handwritten part, candidate noteheads are listed
  where the ink is thicker than the pen. `evaluate_score_reading` measures the
  reader against a corrected `.mscz`.
- `read_engraved_pdf` reads a PDF exported by a notation program symbol by
  symbol, without recognition.
- Optional first drafts with `recognize_score_pages`, from Audiveris (printed
  scores), copisteria (KobiMusic, Apache-2.0; print and handwriting) or
  HanNoReE (OmniOMR, CC BY-NC-SA 4.0; handwriting, read staff by staff), each
  installed by the user and run as its own program. A draft's bars are counted
  against the page, bars that do not add up are mended where one typical
  misreading explains them, and every change is listed as a doubt. With
  `second_opinion` the other recogniser reads the same pages, and the bars the
  two read differently are listed to read again.

*For the client*

- The transcription method, served a section at a time
  (`get_transcription_method`).
- Every tool parameter described in the schema, and a generated tool reference
  in `docs/TOOLS.md`.
- `check_musescore_setup` says what works and what to change, in plain words.
  A tool's error carries its details to the client, and long MuseScore runs
  send progress notifications.

**Installation**

- Setup scripts for Windows (PowerShell), macOS and Linux that create the
  Python environment and install the plugin into MuseScore.
- `scripts/print_client_configs.py` prints a ready configuration, with this
  computer's paths, for Claude Desktop, Claude Code, the ChatGPT desktop app,
  Codex, ChatGPT on the web (through OpenAI's Secure MCP Tunnel), Cursor,
  Windsurf, Zed and Continue.

**MuseScore plugin** (QML, MuseScore Studio 4.4 or newer)

- A localhost WebSocket bridge with token authentication, request
  correlation, idempotent writes and one named undo step per change.
- Live editing of the open score, file lifecycle commands, structured reading
  of measure ranges and of the current selection.
- Measures are appended through the score itself, and undo and redo use the
  score's own actions.
- Concert pitch is read from the score's style. MuseScore 4.7.5 to 4.7.8 do
  not run their concert-pitch action for a plugin, and the tool says so.

Verified with MuseScore Studio 4.7.4 to 4.7.8 on Linux; see
[COMPATIBILITY.md](COMPATIBILITY.md).
