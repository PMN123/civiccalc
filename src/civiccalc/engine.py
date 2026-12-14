# SPDX-License-Identifier: Apache-2.0
"""Dispatch questions against assigned files. A result carries a source trail for review."""

from __future__ import annotations

import re
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path
from typing import Mapping

READERS = (
    "infrastructure",
    "quantitative",
    "greenspace",
    "blueprint",
    "dictionary",
    "survey",
)


@dataclass(frozen=True)
class Citation:
    source: str
    location: str
    observation: str


@dataclass(frozen=True)
class Answer:
    status: str
    reader: str | None
    text: str
    evidence: tuple[Citation, ...]


def validate(reader, result, files):
    """Validate the evidence shape and scope. Meaning must be checked separately."""
    if not result:
        return
    text, refs = result[:2]
    status = result[2] if len(result) > 2 else "full"
    if (
        status not in {"partial", "full"}
        or not isinstance(text, str)
        or not text.strip()
    ):
        return
    if len(text) > 4800 or re.search(
        r"(?im)^\s*#|<value>|\b(?:nan|inf|null|TODO|DECLINE|None)\b|[\x00-\x08\x0b\x0c\x0e-\x1f]",
        text,
    ):
        return
    trail = []
    for sid, position, fact in refs:
        if sid not in files or not all(
            isinstance(t, str) and t.strip() and "\0" not in t for t in (position, fact)
        ):
            return
        ref = Citation(sid, " ".join(position.split()), " ".join(fact.split()))
        if len(ref.location) > 1700 or len(ref.observation) > 3000:
            return
        if ref not in trail:
            trail.append(ref)
    if not 0 < len(trail) <= 60:
        return
    return Answer(
        "candidate" if status == "full" else "partial",
        reader,
        text.strip(),
        tuple(trail),
    )


def ask(
    question: str,
    sources: Mapping[str, str | Path],
    *,
    context: str = "",
    reader: str | None = None,
) -> Answer:
    """Compute one answer from named local files without sending their contents anywhere."""
    if not question.strip():
        raise ValueError("A question is required.")
    if reader is not None and reader not in READERS:
        raise ValueError("Unknown reader.")
    files = {k: Path(p).expanduser().resolve(strict=True) for k, p in sources.items()}
    if not files or any(not k or not p.is_file() for k, p in files.items()):
        raise ValueError("Expected a mapping of names to files.")
    if len(set(files.values())) != len(files):
        raise ValueError("Each file must have a single source name.")
    best = None
    for name in (reader,) if reader else READERS:
        unit = import_module("." + name, __package__)
        if hasattr(unit, "match") and not unit.match(files):
            continue
        result = validate(name, unit.solve(question, context, dict(files)), files)
        if result is None:
            continue
        if result.status == "candidate":
            return result
        if best is None:
            best = result
    return best or Answer(
        "deferred",
        None,
        "No supported calculation with traceable inputs was found.",
        (),
    )
