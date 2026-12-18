#!/usr/bin/env python3
"""Reinstall the plugin, restart MuseScore, and start the bridge unattended.

MuseScore loads a plugin's QML when the plugin is run, but it builds its plugin
registry at startup, so a changed plugin needs a full MuseScore restart to be
picked up reliably. Doing that by hand for every edit is slow and easy to get
wrong - forgetting the restart makes an old build look like a live bug.

This drives the whole cycle on X11:

1. install the working-copy plugin and the shared session token,
2. quit MuseScore and clear its crashed-session record, so the restore prompt
   does not appear and block startup,
3. relaunch MuseScore with a score open and MuseScore's own log enabled,
4. wait for its window, then send the plugin's keyboard shortcut,
5. wait for the bridge port and print the MCPBRIDGE lines from the log.

The shortcut has to be assigned once, by hand, in
Plugins > Manage plugins > select the bridge > Edit shortcut. Everything after
that is automatic. This is test infrastructure: neither the server nor the
plugin needs it.

Usage:

    python scripts/restart_bridge.py --score /path/to/probe.mscz
    python scripts/restart_bridge.py --no-install --keys ctrl+alt+shift+b
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from start_bridge_shortcut import (
    MUSESCORE_WM_CLASS,
    X11,
    parse_keys,
    port_open,
)

MUSESCORE_DATA = Path.home() / ".local/share/MuseScore/MuseScore4"
SESSION_FILE = MUSESCORE_DATA / "session" / "session.json"
RECENT_FILES = MUSESCORE_DATA / "recent_files.json"
LOG_DIR = MUSESCORE_DATA / "logs"
MUSESCORE_PROGRAMS = ("mscore4portable", "mscore", "mscore4", "musescore")


def find_musescore() -> str:
    # the MuseScore the plugin itself would choose: the newest MuseScore 4,
    # unpacked first if it is an AppImage that cannot mount itself here
    from src.musescore_versions import Versions, launcher

    from_env = os.environ.get("MUSESCORE_EXECUTABLE")
    if from_env and Path(from_env).exists():
        return launcher(from_env)
    chosen = Versions().choose()
    if chosen is not None:
        return launcher(chosen.path)
    raise SystemExit("No MuseScore command line found; set MUSESCORE_EXECUTABLE.")


#: Set in the environment of the MuseScore this script starts. Every process
#: that copy runs inherits it, which is how the script knows its own copy from
#: the user's when both run the same program.
TEST_COPY = "MUSESCORE_MCP_TEST_COPY"


def running_pids(executable: str) -> list[int]:
    """The MuseScore processes this script started.

    They are found by the mark in their environment, not by the program: where
    an AppImage can mount itself, MuseScore runs from /tmp/.mount_XXXX and its
    command line no longer names the AppImage, while a MuseScore the user opens
    from the desktop runs that very AppImage too. An unpacked AppImage is also
    matched by its folder, which only this script runs: it starts as AppRun, a
    shell script that runs bin/mscore4portable beside it without replacing
    itself, and both carry the folder in their command line.
    """
    path = Path(executable)
    pids = set(marked_pids())
    if path.name == "AppRun":
        completed = subprocess.run(
            ["pgrep", "-f", f"{path.parent}/"], capture_output=True, text=True, encoding="utf-8", errors="replace", check=False
        )
        pids.update(int(line) for line in completed.stdout.split() if line.isdigit())
    return sorted(pids)


def marked_pids() -> list[int]:
    wanted = f"{TEST_COPY}=1".encode()
    found: list[int] = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            environment = (entry / "environ").read_bytes().split(b"\0")
        except OSError:
            continue
        if wanted in environment:
            found.append(int(entry.name))
    return found


def other_musescores(executable: str) -> list[int]:
    """MuseScore processes this script did not start: the user's own.

    The script stops only the copy it runs, matched by its folder. A MuseScore
    the user opened from the desktop runs from somewhere else, and a second copy
    started beside it is not harmless. The bridge's shortcut can reach the
    user's window instead of the test copy, both copies read and write one
    preferences file, and the run then works on whichever score has focus.
    """
    ours = set(running_pids(executable))
    found: list[int] = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit() or int(entry.name) in ours:
            continue
        try:
            program = (entry / "cmdline").read_bytes().split(b"\0", 1)[0]
        except OSError:
            continue
        # The program itself, not any command line that mentions it.
        if Path(program.decode(errors="replace")).name in MUSESCORE_PROGRAMS:
            found.append(int(entry.name))
    return found


def stop_musescore(executable: str, timeout: float = 25.0) -> int:
    """Ask MuseScore to quit, then insist. Returns how many processes were ended."""
    pids = running_pids(executable)
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and running_pids(executable):
        time.sleep(0.5)
    for pid in running_pids(executable):
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    time.sleep(1.0)
    return len(pids)


def clear_session_record() -> None:
    """Remove the record that makes MuseScore offer to restore a session.

    After a forced quit MuseScore shows a modal "restore the previous session?"
    prompt on the next start. A modal blocks MuseScore's main thread, and with
    it the plugin, so an unattended run has to start from a clean record.
    """
    try:
        SESSION_FILE.parent.mkdir(parents=True, exist_ok=True)
        SESSION_FILE.write_text("[]\n", encoding="utf-8")
    except OSError as error:
        print(f"could not clear {SESSION_FILE}: {error}", file=sys.stderr)


def prune_recent_files() -> int:
    """Drop the recent-file entries whose files are gone. Returns how many.

    Every score a GUI run opens lands in MuseScore's recent list, and the run
    deletes its files afterwards. MuseScore keeps the list in memory and writes
    it back when it quits, so this is done only while MuseScore is stopped.
    """
    try:
        entries = json.loads(RECENT_FILES.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0
    if not isinstance(entries, list):
        return 0
    kept = [entry for entry in entries
            if not isinstance(entry, str) or Path(entry).exists()]
    if len(kept) != len(entries):
        RECENT_FILES.write_text(json.dumps(kept, indent=2) + "\n", encoding="utf-8")
    return len(entries) - len(kept)


def newest_log() -> Path | None:
    try:
        logs = sorted(LOG_DIR.glob("*.log"), key=lambda item: item.stat().st_mtime)
    except OSError:
        return None
    return logs[-1] if logs else None


def bridge_lines(log: Path | None) -> list[str]:
    if log is None:
        return []
    try:
        text = log.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    return [line.strip() for line in text.splitlines() if "MCPBRIDGE" in line]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--score", default=None, help="score to open on start")
    parser.add_argument("--keys", default="ctrl+alt+shift+b")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--timeout", type=float, default=90.0)
    parser.add_argument("--no-install", action="store_true")
    parser.add_argument("--stop", action="store_true",
                        help="only quit MuseScore and tidy up after a test run")
    parser.add_argument("--log", default=None, help="write MuseScore's output here")
    args = parser.parse_args()

    executable = find_musescore()
    root = Path(__file__).resolve().parents[1]

    if not args.stop:
        others = other_musescores(executable)
        if others:
            print("MuseScore is open (process "
                  + ", ".join(str(pid) for pid in others)
                  + "): save and close it first, then run this again.", file=sys.stderr)
            return 2

    if not args.no_install and not args.stop:
        completed = subprocess.run(
            [sys.executable, str(root / "scripts" / "install_plugin.py")],
            capture_output=True,
            text=True, encoding="utf-8", errors="replace",
            check=False,
        )
        if completed.returncode != 0:
            print(completed.stdout + completed.stderr, file=sys.stderr)
            raise SystemExit("plugin installation failed")
        # A stale .previous copy is only clutter once the new build is in place.
        backup = Path.home() / "Documents/MuseScore4/Plugins/musescore-mcp-websocket.qml.previous"
        backup.unlink(missing_ok=True)
        print("plugin and token installed")

    ended = stop_musescore(executable)
    print(f"stopped {ended} MuseScore process(es)")
    clear_session_record()
    print(f"removed {prune_recent_files()} missing file(s) from MuseScore's recent list")
    if args.stop:
        return 0

    command = [executable, "-d"]
    if args.score:
        command.append(str(args.score))
    output = Path(args.log) if args.log else None
    with contextlib.ExitStack() as stack:
        # The child keeps its own descriptor, so this process closes ours as
        # soon as the child has it. Leaving it open would keep the file handle
        # for the lifetime of this script and confuse a reader about ownership.
        handle: Any = subprocess.DEVNULL
        if output is not None:
            handle = stack.enter_context(output.open("w", encoding="utf-8"))
        subprocess.Popen(
            command,
            env={**os.environ, TEST_COPY: "1"},
            stdout=handle,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )
    print(f"launched {' '.join(command)}")

    x11 = X11()
    try:
        deadline = time.monotonic() + args.timeout
        window = None
        while time.monotonic() < deadline:
            window = x11.find_window(MUSESCORE_WM_CLASS)
            if window is not None:
                break
            time.sleep(1.0)
        if window is None:
            print("MuseScore's window never appeared", file=sys.stderr)
            return 1
        print("window mapped")
        # The plugin registry is built during startup; sending the shortcut
        # before it is ready is silently ignored.
        time.sleep(5.0)

        modifiers, key = parse_keys(args.keys)
        while time.monotonic() < deadline:
            # Re-find each round: MuseScore replaces its window during startup,
            # and activating a destroyed one does nothing useful.
            window = x11.find_window(MUSESCORE_WM_CLASS) or window
            x11.activate(window)
            time.sleep(0.6)
            x11.send_chord(modifiers, key)
            waited = time.monotonic() + 12.0
            while time.monotonic() < min(waited, deadline):
                if port_open(args.port):
                    print(f"bridge listening on port {args.port}")
                    for line in bridge_lines(newest_log())[-6:]:
                        print(f"  {line}")
                    return 0
                time.sleep(0.5)
    finally:
        x11.close()

    print(f"the bridge did not start; port {args.port} is closed", file=sys.stderr)
    for line in bridge_lines(newest_log())[-10:]:
        print(f"  {line}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
