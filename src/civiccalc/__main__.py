# SPDX-License-Identifier: Apache-2.0
"""Command-line interface. Run python -m civiccalc --demo for an invented example."""

import argparse
import json
from dataclasses import asdict
from pathlib import Path

from .engine import READERS, ask


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("question", nargs="?")
    parser.add_argument("files", type=Path, nargs="*")
    parser.add_argument("--context", default="")
    parser.add_argument("--reader", choices=READERS)
    parser.add_argument(
        "--demo", action="store_true", help="Run the included power meter example."
    )
    parser.add_argument("--json", action="store_true")
    a = parser.parse_args()
    if a.demo:
        if a.files or a.question or a.context or a.reader:
            parser.error("Use --demo on its own or with --json.")
        a.question = "How much energy did client 27 use on 2032-04-05?"
        a.files = sorted(Path(__file__).with_name("example").glob("*.*"))
    if not a.question or not a.files:
        parser.error("Provide a quoted question followed by the input files.")
    files = {p.name: p for p in a.files}
    if len(files) != len(a.files):
        parser.error("Use distinct basenames or the Python API with named paths.")
    try:
        result = ask(a.question, files, context=a.context, reader=a.reader)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    if a.json:
        print(json.dumps(asdict(result), ensure_ascii=False, indent=2))
    else:
        print(a.question)
        print(f"[{result.status}] {result.text}")
        for ref in result.evidence:
            print(f"  {ref.source} · {ref.location} — {ref.observation}")


if __name__ == "__main__":
    main()
