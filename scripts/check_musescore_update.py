#!/usr/bin/env python3
"""Check the plugin against the MuseScore installed now - run it after an update.

    .venv/bin/python scripts/check_musescore_update.py

What it checks, in order:

1. **Which MuseScore the plugin will use.** The plugin chooses the newest
   MuseScore 4 installed (``src/musescore_versions.py``), or the one named by
   ``MUSESCORE_EXECUTABLE``. This step shows that choice, every installation it
   considered, and whether the chosen version has been verified.
2. **The bridge inside MuseScore.** Whether the plugin folder still holds the
   bridge, and whether it is the same as this repository's copy (compared
   without the session token, which is never printed).
3. **Everything that can run without a window.** The whole test suite, with
   the MuseScore found in step 1: the generated scores are round-tripped through
   it, and ``tests/test_musescore_behaviour.py`` checks the import behaviours
   the writer depends on. A real-MuseScore test that is *skipped* counts as a
   failure here, because skipping means MuseScore was not found.

What it cannot check: the live bridge, which needs MuseScore open with the
plugin started. For that, follow ``docs/GUI_TEST_CHECKLIST.md`` and run
``scripts/gui_runtime_test.py``.

The exit status is non-zero if anything failed. Nothing is written into the
repository: the test run leaves no caches behind.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# a check of the plugin leaves nothing behind in it
sys.dont_write_bytecode = True
PLUGIN_DIRS = ("~/Documents/MuseScore4/Plugins", "~/Documents/MuseScore4/plugins")


def _without_token(text: str) -> str:
    return "\n".join(line for line in text.splitlines() if "provisionedToken" not in line)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--skip-tests", action="store_true",
                        help="only report which MuseScore is used and the bridge")
    args = parser.parse_args()
    failures = 0

    print("1. The MuseScore the plugin uses")
    sys.path.insert(0, str(ROOT))
    from src.config import Settings
    from src.musescore_versions import Versions

    settings = Settings.from_env()
    versions = Versions(settings.workspace_dir)
    report = versions.report(settings.musescore_executable)
    if not report["used"]:
        print("   NONE found: install MuseScore 4 or set MUSESCORE_EXECUTABLE")
        return 1
    chosen, used = report["used"]["path"], report["used"]["version"]
    print(f"   {chosen}  ({used or 'not answering'}, chosen by: {report['chosen_by']})")
    print(f"   {report['message']}")
    if used is None:
        failures += 1
    for item in report["installed"]:
        if item["path"] != chosen:
            print(f"   other installation: {item['path']}  ({item['version'] or '?'})")

    print("2. The bridge inside MuseScore")
    source = (ROOT / "musescore-mcp-websocket.qml").read_text(encoding="utf-8")
    installed = [Path(os.path.expanduser(d)) / "musescore-mcp-websocket.qml" for d in PLUGIN_DIRS]
    installed = [p for p in installed if p.exists()]
    if not installed:
        print("   not installed: python scripts/install_plugin.py")
        failures += 1
    for path in installed:
        same = _without_token(path.read_text(encoding="utf-8")) == _without_token(source)
        print(f"   {path}: " + ("the same as the repository's" if same
                                 else "DIFFERENT - reinstall it with scripts/install_plugin.py"))
        failures += int(not same)
    minimum = re.search(r'minimumMuseScoreVersion:\s*"([\d.]+)"', source)
    if minimum and used:
        from src.musescore_versions import version_key
        ok = version_key(used) >= version_key(minimum.group(1))
        print(f"   lowest version the bridge needs: {minimum.group(1)} -> "
              + ("ok" if ok else "MUSESCORE TOO OLD"))
        failures += int(not ok)

    if not args.skip_tests:
        print("3. The checks without a window (the full test suite, with this MuseScore)")
        environment = dict(os.environ, MUSESCORE_EXECUTABLE=chosen,
                           PYTHONDONTWRITEBYTECODE="1", QT_QPA_PLATFORM="offscreen")
        # the project's own addopts make pytest quieter still, and then it prints
        # no summary line at all: override them, so the counts can be read
        done = subprocess.run([sys.executable, "-m", "pytest", "-p", "no:cacheprovider",
                               "-o", "addopts=", "-q", "-rs", "tests"], cwd=ROOT,
                              env=environment, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
        summary = [line for line in done.stdout.splitlines() if re.search(
            r"\b(passed|failed|error|skipped)\b", line)]
        if not summary:
            print("   no summary from the tests: read pytest's output")
            failures += 1
        else:
            print("   " + summary[-1].strip("= "))
        skipped_real = [line for line in done.stdout.splitlines()
                        if "SKIPPED" in line and "MuseScore" in line]
        for line in skipped_real:
            print("   SKIPPED: " + line.strip())
        if done.returncode != 0:
            failed = [line for line in done.stdout.splitlines() if line.startswith("FAILED")]
            for line in failed[:20]:
                print("   " + line)
        failures += int(done.returncode != 0) + len(skipped_real)

    print("4. To try by hand: the live bridge")
    print("   open MuseScore, start the plugin, then: python scripts/gui_runtime_test.py")
    print("   (the full procedure is in docs/GUI_TEST_CHECKLIST.md)")
    print()
    print("All good." if failures == 0 else f"{failures} problem(s) to look at.")
    if failures == 0 and used and not args.skip_tests:
        versions.mark_verified(used)
        if report["status"] != "verified":
            print(f"MuseScore {used} is now marked as verified on this computer;")
            print("add it to VERIFIED in src/musescore_versions.py and to COMPATIBILITY.md.")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
