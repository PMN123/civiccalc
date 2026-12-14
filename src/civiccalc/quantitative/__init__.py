# SPDX-License-Identifier: Apache-2.0
"""Independent calculations for metering, transportation, buildings and utilities."""

from importlib import import_module
from pathlib import Path


def match(sources):
    return any(
        Path(p).suffix.lower() in (".txt", ".csv", ".xlsx", ".tsv")
        for p in sources.values()
    )


def solve(question, context, sources):
    if not question or not match(sources):
        return
    for engine in ("meter", "bike", "simulation", "utility"):
        m = import_module("." + engine, __name__)
        spec = m.identify(sources)
        if spec is not None:
            return m.answer(question, context or "", sources, spec)
