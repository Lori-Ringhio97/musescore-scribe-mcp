#!/usr/bin/env python3
"""Check that a score's words survive MuseScore's own part extraction.

A score prints a tempo or a character heading once, above the top staff. Every
player still needs it, so when MuseScore makes the single parts that heading has
to appear in each of them - and a word that belongs to one player ("sul G",
"muta in Picc.", "Cymb.") has to appear in that player's part and in no other.
Neither is automatic. MuseScore decides which of the two a `<direction>` is by
what the file says:

* a `<words>` direction with `system="only-top"` becomes a *system* element and
  MuseScore copies it into every part;
* a plain `<words>` direction becomes staff text and stays in its own part;
* `system="also-top"` is *not* implemented by MuseScore 4 - it is read as plain
  staff text, so a word that the edition prints twice cannot be expressed that
  way.

So this script asks MuseScore. It converts the score, has MuseScore generate one
PDF per part, extracts the text of each with ``pdftotext``, and compares what it
finds against what the score says that part should have:

* **missing** - a word the score gives this part, or a system word every part
  should carry, that is not in the part;
* **leaked** - a word in the part that the score gives only to other parts.

A word the edition prints twice - above the winds and again above the strings -
is reported as a *duplicate* rather than as an error: the score is right to
print both, and the part that owns the second copy will show it twice.

Only text is checked. Dynamics, hairpins and articulations are drawn from a
music font and do not come out of ``pdftotext``, so they are counted in the
score and reported as a total, not matched one by one.

Exit status is 0 when nothing is missing and nothing has leaked.

Usage:

    python scripts/verify_musescore_parts.py "score.mscz"
    python scripts/verify_musescore_parts.py "score.musicxml" --keep out/
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections import defaultdict
from pathlib import Path
from xml.etree import ElementTree as ET

MSCORE = os.environ.get("MSCORE", "mscore4portable")

def _present(word: str, text: str) -> str | None:
    """How the word was found in the part's text: exactly, loosely, or not.

    A page's text is not a string of words. ``pdftotext`` breaks a run wherever
    the layout puts something else on the same line, so "molto espr." above a
    horn staff came out as "molto" on one line and "espr." four lines below,
    with the rest of the system in between. Looking for every word of the
    phrase instead of the phrase itself finds it; the looser match is reported
    as such rather than counted as a clean hit.
    """
    if word in text:
        return "exact"
    if all(piece in text for piece in word.split()):
        return "loose"
    return None


def _is_own(word: str, part_name: str, expected: set[str], title: str) -> bool:
    """Whether finding ``word`` in this part is explained by the part itself.

    The test is a substring search, because that is all the text of a PDF
    allows - so a word has to be discounted when it can only be there as part
    of something the page legitimately prints: "espr." inside "molto espr.",
    "1." inside the part name "Trombone 1.2", "Dance" inside the title.
    """
    if word in title or word in part_name:
        return True
    return any(word != other and word in other for other in expected)


def run(*command: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command,
        capture_output=True,
        text=True, encoding="utf-8", errors="replace",
        env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
        timeout=1800,
    )


def score_words(path: Path) -> tuple[dict[str, set[str]], set[str], int]:
    """The words of each part, the system words, and how many marks are drawn.

    Keys are part names as MuseScore names its parts, so that the comparison
    against the generated parts needs no mapping table.
    """
    text = path.read_text(encoding="utf-8")
    tree = ET.fromstring(text)
    names = {
        element.get("id"): (element.findtext("part-name") or element.get("id"))
        for element in tree.findall("part-list/score-part")
    }
    own: dict[str, set[str]] = defaultdict(set)
    system: set[str] = set()
    glyphs = 0
    for part in tree.findall("part"):
        name = names.get(part.get("id"), part.get("id") or "?")
        for direction in part.iter("direction"):
            for words in direction.iter("words"):
                value = (words.text or "").strip()
                if not value:
                    continue
                if direction.get("system") in {"only-top", "also-top"}:
                    system.add(value)
                else:
                    own[name].add(value)
            glyphs += len(list(direction.iter("dynamics")))
            glyphs += len(list(direction.iter("wedge")))
    return dict(own), system, glyphs


def part_pdfs(score: Path, into: Path) -> dict[str, Path]:
    """Have MuseScore generate one PDF per part, and save them."""
    result = run(MSCORE, "--score-parts-pdf", str(score))
    if result.returncode != 0 or not result.stdout.strip():
        raise SystemExit(f"{MSCORE} could not generate parts: "
                         f"{result.stderr.strip()[:400]}")
    data = json.loads(result.stdout)
    paths: dict[str, Path] = {}
    for name, blob in zip(data["parts"], data["partsBin"], strict=True):
        slug = re.sub(r"[^A-Za-z0-9]+", "-", name).strip("-")
        path = into / f"{slug}.pdf"
        path.write_bytes(base64.b64decode(blob))
        paths[name] = path
    return paths


def pdf_text(path: Path) -> str:
    result = subprocess.run(["pdftotext", "-layout", str(path), "-"],
                            capture_output=True, text=True, encoding="utf-8", errors="replace")
    return result.stdout


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("score", type=Path, help=".mscz or .musicxml")
    parser.add_argument("--keep", type=Path, default=None,
                        help="directory to leave the part PDFs in")
    args = parser.parse_args()

    if shutil.which("pdftotext") is None:
        raise SystemExit("pdftotext is needed to read the generated parts")

    work = Path(tempfile.mkdtemp(prefix="parts-"))
    try:
        source = args.score
        if source.suffix.lower() == ".musicxml":
            musicxml, mscz = source, work / "score.mscz"
            result = run(MSCORE, str(source), "-o", str(mscz))
            if result.returncode != 0:
                raise SystemExit(f"{MSCORE} could not read {source}")
        else:
            mscz, musicxml = source, work / "score.musicxml"
            result = run(MSCORE, str(source), "-o", str(musicxml))
            if result.returncode != 0:
                raise SystemExit(f"{MSCORE} could not read {source}")

        own, system, glyphs = score_words(musicxml)
        title = ET.fromstring(musicxml.read_text(encoding="utf-8")).findtext(
            "work/work-title") or ""
        into = args.keep or work
        into.mkdir(parents=True, exist_ok=True)
        parts = part_pdfs(mscz, into)

        print(f"{len(parts)} parts, {sum(len(v) for v in own.values())} "
              f"part words, {len(system)} system words, "
              f"{glyphs} dynamics and hairpins in the score")

        missing_total = leaked_total = duplicate_total = 0
        elsewhere = {
            name: {word for other, words in own.items() if other != name
                   for word in words}
            for name in parts
        }
        for name, path in sorted(parts.items()):
            text = pdf_text(path)
            expected = own.get(name, set()) | system
            found = {word: _present(word, text) for word in expected}
            missing = sorted(word for word, how in found.items() if how is None)
            loose = sorted(word for word, how in found.items()
                           if how == "loose")
            leaked = sorted(
                word for word in elsewhere[name] - expected
                if word in text and not _is_own(word, name, expected, title)
            )
            # The title is on the page too, so a system word that also
            # occurs in the title is not a second printing of the word.
            duplicates = sorted(
                word for word in own.get(name, set()) & system
                if text.count(word) - title.count(word) > 1
            )
            missing_total += len(missing)
            leaked_total += len(leaked)
            duplicate_total += len(duplicates)
            state = "ok" if not (missing or leaked) else "PROBLEM"
            print(f"  {state:>7}  {name}")
            if missing:
                print(f"           missing: {missing}")
            if leaked:
                print(f"           leaked from another part: {leaked}")
            if loose:
                print(f"           found word by word, the page having broken "
                      f"the line: {loose}")
            if duplicates:
                print(f"           printed twice (the edition prints it "
                      f"twice too): {duplicates}")

        print(f"\nmissing {missing_total}, leaked {leaked_total}, "
              f"duplicated {duplicate_total}")
        if args.keep:
            print(f"part PDFs in {args.keep}")
        return 0 if not (missing_total or leaked_total) else 1
    finally:
        if args.keep is None:
            shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
