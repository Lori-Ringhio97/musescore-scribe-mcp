"""What every tool parameter means, as the client sees it in the tool's schema.

The MCP SDK builds a tool's input schema from its signature and does not read
the docstring into it, so without these a client sees ``staff: integer`` and
has to guess whether staves count from 0 or 1, whether a path may be a PDF, and
what ``ownership`` does. Most names mean the same thing in every tool that
takes them and are described once in :data:`DESCRIPTIONS`; where a name means
something else in one tool, :data:`OVERRIDES` says so for that tool.
``tests/test_server_registration.py`` fails if a parameter has no description or
an entry here describes a parameter no tool has.
"""

from __future__ import annotations

ONE_BASED_OPEN_SCORE = ("one-based index of the measure in the open MuseScore score "
                        "(not its printed number)")

DESCRIPTIONS: dict[str, str] = {
    # documents and files
    "document_id": "Canonical score document id. Omitted: the active document "
                   "(see set_active_score).",
    "source_path": "A MuseScore (.mscz) file inside an allowed root.",
    "output_path": "Where to write the result, inside an allowed root. Omitted: a new "
                   "file in the workspace.",
    "input_path": "MusicXML (.musicxml/.xml) or compressed MXL file to read, inside an "
                  "allowed root.",
    "musicxml_path": "MusicXML file holding the new parts, inside an allowed root.",
    "output_dir": "Folder to write the part files into, inside an allowed root. "
                  "Omitted: a new folder in the workspace.",
    "path": "File path inside an allowed root.",
    "format": "Output format. Omitted: taken from the path's extension.",
    "bitrate": "Audio bitrate in kbps; applies to the audio formats only.",
    # revisions and writes
    "expected_revision": "The document revision this change was made against. The call "
                         "is refused if the document has changed since, so a concurrent "
                         "edit is never overwritten.",
    "force": "Write even without a matching expected_revision.",
    "dry_run": "Report what would change without writing anything.",
    "strict_rhythm": "Also require every active voice to fill its measure with "
                     "explicit notes and rests.",
    "live_update": "Also update the score open in MuseScore, if one is bound to "
                   "this document.",
    "sync_live": "Also replace the instrument in the score open in MuseScore, if one "
                 "is bound to this document.",
    "ownership": "'managed' replaces only what the bridge wrote in this session and "
                 "keeps everything else; 'range' deletes every element in the range "
                 "on the affected staves and needs replace_range=true.",
    "replace_range": "Confirm that ownership='range' may delete everything in the "
                     "range. Run preview_live_replacement first.",
    "replace_current": "Allow closing the score already open in MuseScore to open "
                       "this one. Save it first: unsaved changes there are lost. "
                       "MuseScore may keep a score open that the plugin asked to "
                       "close; then the call refuses with SCORE_ALREADY_OPEN, and "
                       "the score has to be closed in MuseScore (File > Close), or "
                       "MuseScore restarted and the plugin run again, before a "
                       "retry.",
    "discard_unsaved_changes": "Close even if the score has unsaved changes, which "
                               "are then lost.",
    # ranges
    "start_measure": "First measure of the range, inclusive. Omitted: from the first.",
    "end_measure": "Last measure of the range, inclusive. Omitted: to the last.",
    "first_measure": "Report only from this measure on; the whole score is still used "
                     "as evidence.",
    "last_measure": "Report only up to this measure; the whole score is still used "
                    "as evidence.",
    "start_bar": "First bar to list, counting real bars from 1 (a multi-bar rest "
                 "counts as the bars it stands for).",
    "end_bar": "Last bar to list, inclusive. Omitted: to the end.",
    "part_ids": "Canonical part ids to include. Omitted: every part.",
    "part_id": "Canonical id of the part.",
    "staves": "Staves, each a number from 1 in score order or a part name or "
              "abbreviation. Omitted: every staff.",
    "staff": "Staff number from 1 in score order, or a part name or abbreviation.",
    "measure": f"Measure: {ONE_BASED_OPEN_SCORE}.",
    "voice": "Voice index in MuseScore's plugin API, zero-based (0-3).",
    # score content
    "score": "The complete score as a ScoreSpec (see get_score_schema).",
    "patch": "A ScorePatch: the operations to apply all-or-nothing, with the "
             "expected_revision they were made against (see get_score_schema).",
    "title": "Score title.",
    "composer": "Composer, as printed.",
    "measures": "Number of measures to create in every part.",
    "parts": "Instrument templates in score order. Repeat a profile for numbered "
             "duplicates (Violino 1, Violino 2).",
    "part_groups": "Brackets and braces joining consecutive parts.",
    "first_measure_number": "Printed number of the first measure (0 for a score that "
                            "opens with a pickup bar).",
    "time_signature": "Opening time signature, for example '4/4', '3/8', '2/2'.",
    "key_fifths": "Key signature in fifths: sharps positive, flats negative.",
    "key_mode": "Mode of the opening key, 'major' or 'minor'.",
    "divisions": "MusicXML divisions per quarter note used when writing.",
    "concert_pitch": "Whether the score is meant to be shown at sounding (concert) "
                     "pitch. The notes and keys are still each part's written ones; "
                     "this only records how the score is displayed.",
    "replace_existing": "Replace a document that already has this document_id; "
                        "without it the import is refused.",
    "include_content": "Return the score itself; false returns a compact summary.",
    "include_marks": "Also list each bar's dynamics, words, hairpins, tempo and rehearsal "
                     "marks, with their place in the bar, and its repeats, endings and "
                     "special bar lines.",
    "include_stems": "Write forced stem directions ('u', 'd') into the lines. Off by "
                     "default: a score that has been through MuseScore has one on "
                     "every note.",
    "document": "Which document: 'transcribing' (the method, start here), 'omr', "
                "'notation', 'transposition' or 'orchestral'.",
    "section": "A section to read in full: its heading, its number in the contents, or "
               "a word from the heading. Omitted: the contents.",
    "include_bridge": "Also check whether the plugin inside MuseScore answers. It is "
                      "only needed to edit the open score, so not running is reported "
                      "but is not a failure.",
    "first": "The version to compare from - usually the transcription: a .mscz, a "
             "MusicXML file inside an allowed root, or a canonical document id.",
    "second": "The version to compare with - usually the corrected file: a .mscz, a "
              "MusicXML file inside an allowed root, or a canonical document id.",
    "tempo_factor": "Play an audio or MIDI export this many times as fast: 0.75 for a "
                    "practice track at three quarters of the speed (0.25-2). Every tempo "
                    "change keeps its proportion; the score is not changed.",
    "include_annotations": "Include dynamics, texts and other annotations.",
    "tags": "MuseScore meta tags to set, as name to value: workTitle, composer, "
            "subtitle, lyricist, arranger, copyright and so on.",
    # catalog
    "query": "Text to match against instrument names, aliases and ids. Empty: all.",
    "family": "Only instruments of this family (see list_instrument_families).",
    "limit": "Maximum number of entries returned.",
    "instrument": "Instrument catalog id, MuseScore instrument id or alias.",
    "reference": "Percussion sound id, instrument id or sound name.",
    "target_instrument": "Catalog id or alias of the instrument to change to.",
    "range_tier": "Range to check against: 'absolute' (the instrument's limits), "
                  "'standard' or 'comfortable'.",
    # checks
    "least_agreeing": "How many parts must share a mark before one that lacks it is "
                      "reported.",
    "least_instances": "How many bars must share a rhythm before one marked unlike the "
                       "others is reported.",
    "least_overlap": "How long two contradicting notes must sound together to be "
                     "reported, as a fraction of a whole note; shorter clashes are "
                     "passing notes.",
    "least_run": "Shortest passage, in bars, that counts as a reprise.",
    "least_agreement": "Share of the orchestra (0-1) that must play the same rhythm "
                       "for two bars to be paired as a reprise.",
    "least_pitch_agreement": "Share of the paired notes (0-1) that must agree in pitch "
                             "for a passage to be a restatement rather than a sequence.",
    "include_fingerprints": "Include the full structural fingerprints, not only the "
                            "differences.",
    "difference_limit": "Maximum number of differences to report.",
    "include_suggestions": "Propose octave moves for passages that leave the range.",
    # checkpoints
    "label": "A name for the checkpoint, kept alongside its generated id.",
    "checkpoint_name": "The checkpoint to restore, as list_score_checkpoints names it.",
    # live synchronization
    "mode": "'direct' (alias 'live') writes the supported notation into the open "
            "score; 'fidelity' opens the complete MusicXML; 'adaptive' uses direct "
            "where the range allows it and fidelity otherwise.",
    "method": "'cli' renders with the MuseScore command line, 'bridge' through the "
              "open MuseScore, 'auto' the command line when available.",
    # instrument replacement
    "preserve": "'sounding_pitch' transposes the written notes so playback is "
                "unchanged; 'written_pitch' keeps the notes as written.",
    "update_key_signatures": "Transpose the key signatures with the notes.",
    "update_clefs": "Give the part the new instrument's clef; false keeps the clefs "
                    "exactly as they are.",
    "update_staves": "Give the part the new instrument's number of staves.",
    "transpose_harmonies": "Transpose chord symbols with the notes.",
    "instrument_changes_policy": "'preserve' keeps mid-score instrument changes; "
                                 "'replace_all' replaces those too.",
    "range_policy": "What to do with notes outside the new range: 'report', 'fail', "
                    "'suggest_octaves', or 'auto_octave' (moves passages by octaves, "
                    "which changes the orchestration).",
    "part_index": "Part position in the open score, zero-based.",
    # existing .mscz files
    "position": "Where the new staves go: 'first', 'last', 'before:NAME' or "
                "'after:NAME'.",
    "name": "Long name of the new part, as printed at the start of its staff.",
    "abbreviation": "Short name printed on the following systems.",
    "sources": "Staves to copy, as numbers from 1 or part names, each optionally "
               "followed by ':OCTAVES' (for example 'Fagotto 1:+1'); the first that "
               "plays in a bar provides it.",
    "after": "The staff the new one goes after, as a number from 1 or a part name.",
    "upper_name": "Long name of the upper player's new part.",
    "upper_abbreviation": "Short name of the upper player's new part.",
    "lower_name": "Long name of the lower player's new part.",
    "lower_abbreviation": "Short name of the lower player's new part.",
    "upper_words": "Printed words that give the line to the upper player alone, for "
                   "example ['1.'].",
    "lower_words": "Printed words that give the line to the lower player alone, for "
                   "example ['2.'] or ['Tuba'].",
    "together_words": "Printed words that give the line back to both players. "
                      "Default ['a2'].",
    "upper_instrument": "Catalog id for the upper part, where it differs from the "
                        "staff's instrument.",
    "lower_instrument": "Catalog id for the lower part, where it differs from the "
                        "staff's instrument.",
    "alone": "Words the page prints and the file lacks, each 'BAR:POSITION:SIDE', for "
             "example '71:3/8:upper'.",
    "segno_bar": "Bar whose first note carries the circled segno. Bars count from 1, "
                 "a multi-bar rest as the bars it stands for. Omitted: none written.",
    "fine_bar": "Bar whose first note carries the boxed Fine. Omitted: none written.",
    "to_coda_bar": "Bar whose last note carries To Coda in a rounded box. Omitted: "
                   "none written.",
    "jump_bar": "Bar the D.S. or D.C. jumps from; its words stand to the right of its "
                "double bar line. Omitted: no jump.",
    "jump_text": "The jump's words. Omitted: D.S. with a segno, else D.C.; al Coda with "
                 "a Coda or To Coda, else al Fine with a Fine.",
    "jump_to": "'segno' or 'start'. Omitted: segno when segno_bar is given, else start.",
    "play_until": "'coda', 'fine' or 'end'. Omitted: coda when coda_bar or to_coda_bar "
                  "is given, else fine when fine_bar is, else end.",
    "coda_bar": "First bar of the Coda; its boxed label stands in the indent the jump's "
                "frames open before it. Omitted: none written.",
    # low-level MuseScore editing
    "pitch": "MIDI pitch number (60 is middle C), sounding.",
    "add_to_chord": "Add the pitch to the chord already at that position instead of "
                    "replacing it.",
    "offset_numerator": "Position in the measure as a fraction of a whole note: "
                        "this numerator over offset_denominator.",
    "offset_denominator": "Denominator of the position in the measure.",
    "duration_numerator": "Length as a fraction of a whole note: this numerator over "
                          "duration_denominator.",
    "duration_denominator": "Denominator of the length.",
    "count": "Number of measures to append.",
    "start_staff": "First staff, zero-based as in MuseScore's plugin API.",
    "end_staff": "Last staff, zero-based and inclusive. Omitted: the last staff.",
    # measure notation
    "notation": "One measure of one voice, 'PITCHES:DURATION[FLAGS]' per token, for "
                "example 'd5:3/8 e5:1/8 {3:2 f5:1/8 g5:1/8 a5:1/8}'. See the "
                "musescore://notation/grammar resource.",
    "event_id_prefix": "Prefix for the generated event ids; pass the bar number so "
                       "events stay traceable to it.",
    "expected_duration": "The measure's length, for example '3/4'; the reply then "
                         "says whether the tokens fill it.",
    # reading a printed page
    "source": "A PDF or page image inside an allowed root.",
    "page": "Page number, from 1.",
    "bars": "How many bars the page or band engraves, if known.",
    "first_bar": "Number to give the first bar drawn.",
    "probe_dpi": "Resolution for finding the staves (150-600).",
    "read_dpi": "Resolution for measuring the noteheads.",
    "render_dpi": "Resolution of the image written.",
    "staff_index": "Staff on the page, from 0 at the top, as measure_score_page "
                   "lists them.",
    "clef": "Clef to name the positions in: treble, treble8vb, bass, alto or tenor.",
    "from_x": "Left edge of the span, as a fraction of the page width (0-1).",
    "to_x": "Right edge of the span, as a fraction of the page width (0-1).",
    "top": "Top of the band, as a fraction of the page height (0-1).",
    "bottom": "Bottom of the band, as a fraction of the page height (0-1).",
    "above": "Diatonic steps above the staff to include, room for ledger lines.",
    "below": "Diatonic steps below the staff to include, room for ledger lines.",
    "compass_low": "Lowest written note the part can have, for example 'g3'; ink "
                   "below it is ignored. Give compass_high too.",
    "compass_high": "Highest written note the part can have, for example 'e7'; ink "
                    "above it is ignored. Give compass_low too.",
    "include_grace": "Also report the small noteheads of grace notes.",
    "label_heads": "Name the noteheads the measurement found on the image.",
    "bands": "How many vertical slices the band is measured in.",
    "follow_lines": "Draw the guides through the staff lines printed in each column "
                    "instead of the page-wide fit: for a curved, slanting or "
                    "handwritten staff.",
}

OVERRIDES: dict[str, dict[str, str]] = {
    "open_score_in_musescore": {"path": "Score file to open in MuseScore, inside an "
                                        "allowed root."},
    "save_current_score_as": {
        "path": "Where to save the open score, inside an allowed root.",
        "format": "musicxml, mxl, pdf, png, svg or midi; the plugin cannot write "
                  "mscz or mscx. Omitted: taken from the path's extension."},
    "export_current_score": {
        "path": "Where to export the open score, inside an allowed root.",
        "format": "pdf, png, svg, musicxml, mxl or midi; for audio or mscz use "
                  "export_score. Omitted: taken from the path's extension."},
    "set_musescore_concert_pitch": {"concert_pitch": "True shows sounding pitch, false "
                                                     "each instrument's written pitch."},
    "get_current_score_range": {
        "start_measure": f"First measure: {ONE_BASED_OPEN_SCORE}.",
        "end_measure": f"Last measure, inclusive: {ONE_BASED_OPEN_SCORE}."},
    "select_measure_in_musescore": {"measure": f"Measure to select: "
                                               f"{ONE_BASED_OPEN_SCORE}."},
    "add_note_at": {"staff": "Staff index, zero-based as in MuseScore's plugin API."},
    "add_rest_at": {"staff": "Staff index, zero-based as in MuseScore's plugin API."},
    "parse_measure_notation": {
        "staff": "Staff within the part, from 1 (2 for a piano's lower staff).",
        "voice": "Voice, 1-4. Call once per voice.",
        "key_fifths": "The part's written key signature in fifths (sharps positive, "
                      "flats negative), applied to letters written without an "
                      "accidental."},
    "enter_score_measures": {
        "part_id": "Canonical id of the part the measures belong to.",
        "measures": "Measure number, or a range such as '17-20', mapped to that bar's "
                    "notation: a string for one voice, or voices keyed '1', '2' (and "
                    "'2.1' for voice 1 of a second staff). Each bar is read with the "
                    "key the part prints there."},
    "import_musicxml": {"document_id": "Id for the imported document. Omitted: "
                                       "generated."},
    "set_active_score": {"document_id": "The document tools use when document_id is "
                                        "omitted."},
    "delete_score_document": {"document_id": "The document to delete, with its "
                                             "exports, journal and checkpoints."},
    "replace_score": {"score": "The new score, replacing the whole document."},
    "replace_score_instrument": {"part_id": "Canonical id of the part to change."},
    "preview_live_replacement": {"ownership": "The ownership mode the replacement "
                                              "would use; 'range' shows everything it "
                                              "would delete."},
    "list_percussion_sounds": {"instrument": "Only this percussion instrument's sounds "
                                             "(catalog id). Omitted: every sound."},
    "add_score_doubling": {
        "instrument": "Catalog id of the new staff's instrument, for example "
                      "'alto-saxophone'.",
        "source_path": "The .mscz to add the staff to, inside an allowed root."},
    "divide_score_desk": {
        "middle_notes": "Which new staff takes the notes between the top and the bottom of "
                        "a chord of three or more: upper or lower.","staff": "The staff to split, counting from 1 in score "
                                   "order."},
    "check_score_transpositions": {"staves": "Staves holding the same part for "
                                             "different instruments, as numbers from "
                                             "1 or part names; each after the first "
                                             "is compared with the first."},
    "clear_score_key_signature": {"staff": "The staff whose key signature goes, as a "
                                           "number from 1 or a part name."},
    "lay_out_score_jumps": {"staff": "The staff the segno, Fine, To Coda and Coda go "
                                     "on: a number from 1 or a part name. The jump and "
                                     "its frames are the score's."},
    "set_score_drum_kit": {
        "staff": "The drum staff, as a number from 1 or a part name.",
        "sounds": "Sounds to change or add: {sound, line, head, stem, name}, with "
                  "only what changes. line: 0 is the top line, 8 the bottom, 9 the "
                  "space under the staff.",
        "swaps": "Strokes to write as another sound: {from, to, first_bar, "
                 "last_bar}, bars from 1; last_bar omitted is to the end."},
    "lay_out_score_like_source": {"bars_per_page": "The number of bars on each page of "
                                                   "the source, in order, from its "
                                                   "first page."},
    "export_score": {
        "source_path": "A .mscz or MusicXML file to export as it stands. Omitted: the "
                       "canonical document.",
        "output_path": "Where to write the export, inside an allowed root. Its "
                       "extension chooses the format, since MuseScore writes what "
                       "the extension says; without one, format is added.",
        "format": "pdf, png, svg, musicxml, mxl, midi, mscz, mp3, wav, ogg or flac. "
                  "With an output_path that has an extension, a format other than "
                  "the default pdf has to agree with it."},
    "export_score_parts": {
        "source_path": "A .mscz or MusicXML file whose parts to export. Omitted: the "
                       "canonical document.",
        "format": "pdf, png, svg, musicxml, mxl, midi, mscz, mp3, wav, ogg or flac.",
        "parts": "Parts to export, by name or by position from 1; matching ignores "
                 "case and punctuation. Omitted: every part."},
    "list_score_parts": {"source_path": "A .mscz or MusicXML file. Omitted: the "
                                        "canonical document."},
    "render_score_document": {"format": "pdf, png, svg, musicxml, mxl or midi; image "
                                        "formats give one file per page."},
    "save_score_document_file": {"path": "Where to write the copy, inside an allowed "
                                         "root.",
                                 "format": "'musicxml' or 'json' (the canonical "
                                           "document itself)."},
    "measure_score_page": {"bars": "How many bars the page engraves, if known: bar "
                                   "lines are then reported only when exactly that "
                                   "many are found."},
    "render_score_band": {"bars": "How many bars the band holds, if known: the bar "
                                  "lines are then drawn and numbered."},
    "check_score_bars_against_page": {
        "source": "The page the transcription was read from: a PDF or page image inside "
                  "an allowed root.",
        "score_path": "The transcription, a .mscz inside an allowed root.",
        "pages": "Pages of the source to read, from 1. Omitted: every page.",
        "first_staff": "Staff of the first page where the transcription starts, from 0 "
                       "at the top; the staves above it are left out.",
        "systems": "The bars of each system as read, in page order, such as "
                   "['92-100', '101-108']. Omitted: the page's own counts lay the bars "
                   "out.",
        "handwritten": "The page is written by hand: long stems, sharps drawn as two "
                       "strokes and empty staff paper are not counted as bar lines."},
    "proof_score_against_page": {
        "source": "The page the transcription was read from: a PDF or page image inside "
                  "an allowed root.",
        "score_path": "The transcription, a .mscz inside an allowed root.",
        "pages": "Pages of the source to read, from 1. Omitted: every page.",
        "first_staff": "Staff of the first page where the transcription starts, from 0 "
                       "at the top; the staves above it are left out.",
        "systems": "The bars of each system as read, in page order, such as "
                   "['92-100', '101-108']. Omitted: the page's own counts lay the bars "
                   "out.",
        "handwritten": "The page is written by hand: long stems, sharps drawn as two "
                       "strokes and empty staff paper are not counted as bar lines.",
        "output_dir": "Folder for the images, inside an allowed root. Omitted: a folder "
                      "in the workspace."},
    "check_score_reading_risks": {
        "score_path": "The finished transcription, a .mscz inside an allowed root.",
        "source": "The page the staff was read from, a PDF or page image inside an "
                  "allowed root: its heads are read and compared with the notes. "
                  "Omitted: the rules only.",
        "staves": "Staves to check, each a number from 1 or a part name. Omitted: every "
                  "staff. With source, name the one staff the page holds.",
        "pages": "Pages of the source to read, from 1. Omitted: every page.",
        "handwritten": "The page is written by hand: its heads are read as candidates, "
                       "and a sharp on a note that is already sharp is a suspect.",
        "limit": "Maximum number of suspects listed; the counts cover them all."},
    "edit_score_file_marks": {
        "source_path": "The .mscz to change, inside an allowed root.",
        "changes": "The changes, each a dict with action (add, move, change, remove, "
                   "bar_line, start_repeat), mark (dynamic, text, rehearsal, tempo, "
                   "tempo_change, hairpin, ending, swing), bar or position, beat, "
                   "optionally its own "
                   "staff, and what the action needs: see the tool's description.",
        "staff": "The part a dynamic, word or hairpin belongs to: its name, or a staff "
                 "number from 1. A change with its own staff goes there instead.",
        "output_path": "Where to write the changed file. The source itself replaces it, "
                       "after confirming it was not saved meanwhile and keeping a copy. "
                       "Omitted: a new file in the workspace."},
    "correct_score_file_measures": {
        "source_path": "The .mscz to correct, inside an allowed root.",
        "measures": "Bar number as read_score_file_notation shows it, or a range such as "
                    "'17-20', mapped to that bar's notation: a string for one voice, or "
                    "voices keyed '1', '2' (and '2.1' for voice 1 of a second staff).",
        "staff": "The part to correct: its name, or a staff number from 1.",
        "output_path": "Where to write the corrected file. The source itself replaces it, "
                       "after confirming it was not saved meanwhile and keeping a copy. "
                       "Omitted: a new file in the workspace."},
    "delete_score_file_bars": {
        "source_path": "The .mscz to take bars out of, inside an allowed root.",
        "first_bar": "The first bar to take out, counting real bars from 1 (a multi-bar "
                     "rest counts as the bars it stands for).",
        "last_bar": "The last bar to take out, inclusive.",
        "by_staff": "Instead of first_bar and last_bar: each staff number from 1 mapped "
                    "to the bars to take out of it, as '17' or '17-20'; every staff "
                    "named, each losing as many bars.",
        "output_path": "Where to write the shortened file. The source itself replaces it, "
                       "after confirming it was not saved meanwhile and keeping a copy. "
                       "Omitted: a new file in the workspace."},
    "read_score_file_notation": {
        "source_path": "The .mscz to read, inside an allowed root.",
        "parts": "Parts to read, by name or by position from 1. Omitted: every part."},
    "initialize_score": {
        "document_id": "Id for the new document. Omitted: generated.",
        "key_fifths": "The key the music sounds in, in fifths (sharps positive, flats "
                      "negative). Each transposing part prints its own key from it: "
                      "E-flat major gives an E-flat baritone saxophone no sharps or flats.",
        "key_is_written": "key_fifths is the key every part prints, not the concert key: "
                          "for a single part copied from its own page.",
        "pickup": "Length of an opening upbeat, such as '1/4': the first bar is made "
                  "that long. Required for first_measure_number 0.",
        "first_measure_number": "Printed number of the first measure: 0 for a score that "
                                "opens with a pickup bar (give pickup too)."},
    "compare_scores": {
        "limit": "Maximum number of changes listed; the counts and runs cover them all.",
        "include_marks": "Also compare articulations, fermatas, slurs, ornaments, "
                         "printed accidentals and the side a tuplet's number is "
                         "printed on."},
    "mark_score_differences": {
        "second": "The .mscz to colour a copy of, inside an allowed root.",
        "output_path": "Where to write the coloured copy. Omitted: a new file in the "
                       "workspace.",
        "include_marks": "Also colour notes whose ties or marks differ."},
    "read_score_staff": {"single_line": "The part plays one note at a time: keep the "
                                        "fullest step of each onset, not a chord.",
                         "handwritten": "Also look for heads written by hand - ink "
                                        "thicker than the pen - and list them as "
                                        "candidates, with stem and hollowness."},
    "render_score_staff": {"handwritten": "Name the candidate heads of a part written "
                                          "by hand instead of the engraved reader's.",
                           "output_path": "Where to write the PNG, inside an allowed "
                                          "root. Omitted: the workspace's omr folder."},
    "rename_score_part": {
        "staff": "The staff by number from 1, or the part's current name or abbreviation.",
        "name": "The new name, printed before the part's first system.",
        "abbreviation": "Printed before the systems after the first. Omitted: kept.",
        "output_path": "Where to write the result; the source itself replaces it, with "
                       "the old version kept in the workspace. Omitted: a new file in "
                       "the workspace."},
    "set_score_credits": {
        "title": "The title. Omitted: kept; an empty string removes it.",
        "subtitle": "The line under the title, centred.",
        "composer": "Printed at the right, above the music.",
        "lyricist": "Printed at the left, above the music.",
        "part_name": "The instrument's name at the top left, as a player's part prints it.",
        "arranger": "Printed on the right under the composer, at its size, as "
                    "\"arr. <name>\"; an empty string takes it away.",
        "output_path": "Where to write the result; the source itself replaces it, with "
                       "the old version kept in the workspace. Omitted: a new file in "
                       "the workspace."},
    "set_score_typography": {
        "instrument_names": "Names beside the systems: none (a player's part, named at "
                            "the top left instead), first-system, every-system, or keep.",
        "text_font": "The font of every text: Edwin is MuseScore 4's; FreeSerif, FreeSans, "
                     "Leland Text or an installed font also work. A music font is refused.",
        "music_font": "The font that draws the notes and symbols: Leland, Bravura, Petaluma.",
        "bar_numbers": "system (once over each system), every-staff, none, or keep.",
        "sizes": "musescore: every text size and style as in a new MuseScore 4 score; keep.",
        "overrides": "Further style settings by MuseScore's name, such as "
                     "{\"titleFontStyle\": \"1\"} for a bold title."},
    "read_engraved_pdf": {
        "source": "The PDF a notation program exported, inside an allowed root.",
        "parts": "The new score's parts in score order, each with the staff it is read "
                 "from. Omitted: only list the staves.",
        "pages": "Pages to read, from 1. Omitted: every page that holds music.",
        "title": "Title of the new score. Omitted: the file's name.",
        "document_id": "Id for the document. Omitted: the file's name.",
        "skip_opening_bars": "Leave out this many silent bars at the start; they must be "
                             "rests in every part.",
        "staff_height_mm": "Height of a printed staff on A4: about 4.4 for fifteen staves, "
                           "less for more."},
    "recognize_score_pages": {
        "source": "The score or part as a PDF or page image, inside an allowed root.",
        "document_id": "Id for the draft. Omitted: the source's file name; a score "
                       "Audiveris splits into movements gets -1, -2 and so on.",
        "pages": "Pages of the source to recognise, from 1. Omitted: every page.",
        "recognizer": "audiveris (clean print only), copista (copisteria: handwriting "
                      "too), hannoree (HanNoReE: a handwritten part, staff by staff; "
                      "non-commercial use only), or auto: copisteria when it is "
                      "installed, else Audiveris.",
        "part": "copisteria only: read every staff as a system of its own, as in a "
                "part, so staves a handwritten clef or slur nearly touches are not joined.",
        "check_bars": "Measure the page's bar lines and compare them with the draft: "
                      "per system for Audiveris, per page for a part read by copisteria "
                      "(needs numpy and pdftoppm).",
        "repair_bars": "Repair a bar that holds more than its time signature where one "
                       "typical misreading explains it, and (with check_bars) re-divide "
                       "bars by the page's count; every change is listed as a doubt.",
        "second_opinion": "copista or hannoree, whichever is not drafting: read the same "
                          "pages with it too and compare the drafts bar by bar, listing "
                          "the bars they read differently to check first; a HanNoReE "
                          "draft takes copisteria's key signatures.",
        "timeout_seconds": "How long each recogniser may run, 10 to 7200 seconds; a "
                           "page takes Audiveris about half a minute, copisteria about "
                           "a minute and HanNoReE a few seconds on a CPU."},
    "evaluate_score_reading": {
        "source": "The printed or handwritten page the part was read from, as a PDF or "
                  "page image inside an allowed root.",
        "corrected_path": "The .mscz the musician corrected, inside an allowed root.",
        "staff": "The staff in it: a number from 1 or a part name.",
        "pages": "Pages of the source to read, from 1. Omitted: every page.",
        "handwritten": "Read the page as a handwritten part: its candidate heads.",
        "single_line": "The part plays one note at a time (printed pages).",
        "stems_only": "Count only heads a stem leaves - most notes have one, most "
                      "marks that are not notes do not.",
        "read_dpi": "Resolution the printed heads are read at, 300 to 1200.",
        "list_disagreements": "Also list every head aligned to a note on another step: "
                              "the note's bar, beat and written pitch, the step the head "
                              "names and where it is on the page - the notes of a "
                              "transcription to look at again."},
    "get_score_history": {"limit": "Maximum number of journal entries returned."},
    "search_instruments": {"limit": "Maximum number of instruments returned."},
}


def describe(tool: str, parameter: str) -> str | None:
    """The description a tool's parameter is published with."""
    return OVERRIDES.get(tool, {}).get(parameter) or DESCRIPTIONS.get(parameter)
