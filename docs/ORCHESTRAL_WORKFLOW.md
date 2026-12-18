# Orchestral Transcription Workflow

The assistant reads the source pages. The page tools, and a recognition program if one is installed, help it check what it reads; every note entered is one it has checked on the page.

## 1. Inventory before note entry

Determine the complete score order, staff grouping, labels, transpositions, clefs, percussion assignments, default meter/key, pickup behavior, printed measure numbers, and page/system boundaries. Create all parts before entering dense notation.

For condensed source notation, decide explicitly whether the canonical score represents a shared staff/voice arrangement or separate player parts. Do not silently split or merge voices based only on orchestral convention.

## 2. Work vertically

Process a short common measure range across all visible parts before advancing. This is more reliable than completing one instrument from beginning to end because meter changes, tempo, rehearsal marks, harmony, and rhythmic alignment can be validated across the system.

Enter bars with `enter_score_measures`, one line of measure notation per bar ([NOTATION.md](NOTATION.md)), with the latest `expected_revision`; `replace_measure` in `apply_score_patch` is the lower-level equivalent. Create checkpoints at page, rehearsal, or validated-section boundaries.

## 3. Draft versus complete rhythm

Use `strict_rhythm=false` while a measure is intentionally incomplete. Before declaring a system or section complete, run `validate_score_document(strict_rhythm=true)`.

The validator checks measure alignment, event overlap, overflow, optional completeness, staff and voice bounds, IDs, and spanning-element balance. Validation does not prove that the source was visually read correctly; visual comparison remains necessary.

## 4. Live review

Use `mode="adaptive"` for routine interactive work. Direct-safe ranges appear immediately in the open MuseScore score. Dense/advanced ranges can use fidelity synchronization.

For very large scores, limit synchronization to the current measure range and/or selected part IDs rather than resending the full score after every patch.

## 5. Interchange and recovery

Use:

- `create_score_checkpoint` before risky structural changes;
- `get_score_history` to inspect committed revisions/checkpoints;
- `generate_musicxml` for uncompressed interchange;
- `generate_mxl` for compressed interchange;
- `roundtrip_musicxml` as a structural serialization diagnostic;
- `import_musicxml` when an external MusicXML/MXL file should become canonical state.

## 6. Instrument replacement

Use `replace_score_instrument` for repeatable canonical changes. Preserve sounding pitch unless a different musical result is explicitly requested. Review absolute/standard/comfortable range diagnostics and do not enable automatic octave fitting unless changing register is intended.

## 7. Finalization

Run strict validation, create a final checkpoint, close any score open in MuseScore (*File > Close*, or restart MuseScore and run the plugin again), synchronize in fidelity mode, inspect the result in MuseScore, and export the required deliverables. Save the MSCZ from MuseScore's own File menu: the plugin API cannot write one (see [../COMPATIBILITY.md](../COMPATIBILITY.md)). If manual MuseScore edits must be preserved for later automation, export MusicXML/MXL and re-import it as a new canonical document before continuing.
