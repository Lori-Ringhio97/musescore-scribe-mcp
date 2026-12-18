## What changes for the user

<!-- What a musician or a client sees differently after this change. -->

## How it was tested

- [ ] `python -m pytest -q`
- [ ] `python -m ruff check .` and `python -m mypy`
- [ ] `python scripts/quality_gate.py`
- [ ] With a real MuseScore (`scripts/check_musescore_update.py`), if it touches export, import or `.mscz` files
- [ ] Against the live bridge (`scripts/gui_runtime_test.py`), if it touches the QML plugin

## Impact

<!-- Delete what does not apply. -->
- Canonical score schema:
- MusicXML import or export:
- Live mode (QML bridge) and the MuseScore versions affected:

No score, scan or export that you do not own is included in this pull request.
