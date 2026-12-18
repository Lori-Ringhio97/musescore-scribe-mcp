"""Run HanNoReE on staff images; run by HanNoReE's own interpreter, not this plugin's.

    python -I -B hannoree_runner.py --weights hannoree.pt --out folder staff1.png [more ...]

This file imports nothing from the plugin: it is executed by the Python that
HanNoReE is installed in, as a separate program, so the plugin never loads torch
or HanNoReE's code into its own process.

For every image it writes ``<stem>.musicxml`` into the output folder, or
``<stem>.failed`` with the reason when the model's output cannot be turned into
MusicXML, and prints one JSON line saying which.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path


def _arguments(argv: list[str]) -> tuple[Path, Path, int, list[Path]]:
    weights = out = None
    threads = os.cpu_count() or 1
    images: list[Path] = []
    position = 0
    while position < len(argv):
        name = argv[position]
        if name in ("--weights", "--out", "--threads"):
            if position + 1 >= len(argv):
                raise SystemExit(f"{name} needs a value")
            value = argv[position + 1]
            if name == "--weights":
                weights = Path(value)
            elif name == "--out":
                out = Path(value)
            else:
                threads = max(1, int(value))
            position += 2
            continue
        images.append(Path(name))
        position += 1
    if weights is None or out is None or not images:
        raise SystemExit("usage: hannoree_runner.py --weights FILE --out FOLDER IMAGE [IMAGE ...]")
    return weights, out, threads, images


def main(argv: list[str]) -> int:
    weights, out, threads, images = _arguments(argv)
    out.mkdir(parents=True, exist_ok=True)

    import torch

    torch.set_num_threads(threads)
    from hannoree import load_model
    from zeus.musicxml.lmx_to_musicxml import lmx_to_musicxml

    model = load_model(str(weights), device="cpu")
    texts = model.transcribe([str(image) for image in images], batch_size=8)
    for image, text in zip(images, texts, strict=False):
        try:
            (out / f"{image.stem}.musicxml").write_text(lmx_to_musicxml(text), encoding="utf-8")
            print(json.dumps({"image": image.name, "status": "ok"}), flush=True)
        except Exception as error:      # the model wrote something that is not music
            reason = f"{type(error).__name__}: {str(error)[:200]}"
            (out / f"{image.stem}.failed").write_text(reason, encoding="utf-8")
            print(json.dumps({"image": image.name, "status": "failed", "reason": reason}),
                  flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
