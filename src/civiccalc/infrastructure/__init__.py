# SPDX-License-Identifier: Apache-2.0
"""Read a municipal property graph or transport records from assigned files."""

import re
import sqlite3
import zipfile
from functools import wraps
from pathlib import Path

from pyproj.exceptions import ProjError

from . import civic, itinerary, models, timetable


def parts(sources):
    return {s: Path(p) for s, p in sources.items()}


def match(sources):
    return any(
        Path(p).suffix.lower() in (".db", ".sqlite", ".sqlite3", ".zip")
        or Path(p).stem.lower().split("__")[-1]
        in (
            "stops",
            "pathways",
            "stop_times",
            "trips",
            "transfers",
            "routes",
            "agency",
            "levels",
        )
        for p in sources.values()
    )


def guarded(fn):
    """Malformed or unsupported source files should defer to the next reader."""

    @wraps(fn)
    def wrapped(q, c, sources):
        if not isinstance(q, str) or not q.strip() or len(q) > 12000:
            return
        try:
            return fn(q, c or "", sources)
        except (
            ArithmeticError,
            OSError,
            LookupError,
            TypeError,
            ValueError,
            AttributeError,
            sqlite3.Error,
            zipfile.BadZipFile,
            ProjError,
        ):
            return

    return wrapped


@guarded
def graph(q, c, sources):
    paths = [
        (sid, p)
        for sid, p in parts(sources).items()
        if p.suffix.lower() in (".db", ".sqlite", ".sqlite3")
    ]
    if len(paths) != 1:
        return
    sid, p = paths[0]
    return civic.resolve(p, sid, q, c or "")


@guarded
def flat(q, c, sources):
    files = parts(sources)
    feeds, _ = timetable.discover(files)
    if feeds:
        return timetable.facts(feeds[0], q, c or "", files)


@guarded
def archived(q, c, sources):
    files = parts(sources)
    _, feeds = timetable.discover(files)
    if not feeds:
        return
    c = c or ""
    if re.search(
        r"build|roof|cityjson|volume|azimuth|ridge|geometry|3d|nok|pages?|feature|solar|panel|capacity|generation|kwp|height|lod|register|solid|projection|plan area|footprint|inventory",
        q,
        re.I,
    ):
        data = models.gather(files)
        if data:
            ans = models.solve(q, c, data)
            if ans:
                return ans
    return itinerary.solve(q, c, feeds)


def solve(question, context, sources):
    if not question or not match(sources):
        return
    return (
        graph(question, context, sources)
        or flat(question, context, sources)
        or archived(question, context, sources)
    )
