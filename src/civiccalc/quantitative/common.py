# SPDX-License-Identifier: Apache-2.0
"""Shared provenance, source probes, calendar recognition and arithmetic."""

import calendar
import csv
import datetime as dt
import json
import math
import re
from functools import lru_cache
from pathlib import Path


def clean(s):
    return re.sub(r"[\s|\x00]+", " ", str(s)).strip()


def key(s):
    return re.sub("[^a-z0-9]", "", str(s).lower())


def fmt(v, n=4):
    try:
        if not math.isfinite(float(v)):
            return "undefined"
        a = f"{float(v):,.{n}f}"
        return a.rstrip("0").rstrip(".") if n else a
    except (TypeError, ValueError):
        return clean(v)


def ratio(x, y, scale=100):
    return "undefined (zero base)" if y == 0 else fmt(scale * x / y)


def sources_of(src, *suffixes):
    return [
        (k, Path(p))
        for k, p in sorted(src.items())
        if Path(p).suffix.lower().strip(".") in suffixes
    ]


def sig(path):
    stat = path.stat()
    return path, stat.st_mtime_ns, stat.st_size


@lru_cache(512)
def probe(path, stamp, size):
    if size > 200_000_000:
        return [], [], None
    with path.open("r", encoding="utf-8-sig", errors="replace") as f:
        h, r = f.readline(50000), f.readline(50000)
    sep = max(";\t,", key=h.count)
    try:
        head, row = list(csv.reader([h, r], delimiter=sep))
        return [c.strip() for c in head], row, sep
    except (csv.Error, ValueError):
        return [], [], None


@lru_cache(64)
def metadata(path, stamp, size):
    if size > 3_000_000:
        return {}
    try:
        blob = json.loads(path.read_text("utf-8-sig"))
        if isinstance(blob, dict):
            item = blob.get("data", blob)
            if isinstance(item, dict):
                return item
    except (UnicodeError, ValueError):
        pass
    return {}


def catalogue(src):
    for sid, p in sources_of(src, "json"):
        doc = metadata(*sig(p))
        if doc:
            yield sid, doc


def strings(doc, here=""):
    if isinstance(doc, dict):
        for k, x in doc.items():
            yield from strings(x, here + "." + str(k))
    elif isinstance(doc, list):
        for i, x in enumerate(doc[:250]):
            yield from strings(x, here + "[" + str(i) + "]")
    elif isinstance(doc, str):
        yield here, clean(doc)


class Result:
    def __init__(self):
        self.parts = []
        self.refs = []
        self.partial = False

    def add(self, s, sid=None, loc=None, claim=None):
        if s:
            self.parts.append(clean(s))
        if sid:
            self.cite(sid, loc, claim or s)

    def cite(self, sid, loc, claim):
        if not sid or not loc or not claim:
            raise ValueError
        entry = sid, clean(loc)[:1200], clean(claim)[:1400]
        if entry not in self.refs:
            self.refs.append(entry)

    def finish(self):
        if not self.parts or not self.refs:
            return
        a = " ".join(self.parts)
        if len(self.refs) > 60 or len(a) > 3950:
            return
        return (a, self.refs, "partial") if self.partial else (a, self.refs)


MONTHS = {
    name.lower(): i
    for seq in (calendar.month_name, calendar.month_abbr)
    for i, name in enumerate(seq)
    if i
}
MON = r"(?:" + "|".join(MONTHS) + ")"


def dates(s):
    # Day-month-year, month-day-year and ISO. No inferred US date order.
    s = s.lower()
    out = []
    for m in re.finditer(
        r"\b(?:(\d{4})[-/](\d{1,2})[-/](\d{1,2})|(\d{1,2})(?:st|nd|rd|th)?\s+("
        + MON
        + r")\.?,?\s+(\d{4})|("
        + MON
        + r")\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4}))\b",
        s,
    ):
        if m[1]:
            d = dt.date(*map(int, m.group(1, 2, 3)))
        elif m[4]:
            d = dt.date(int(m[6]), MONTHS[m[5]], int(m[4]))
        else:
            d = dt.date(int(m[9]), MONTHS[m[7]], int(m[8]))
        if d not in out:
            out.append(d)
    return out


def yrs(s):
    return list(dict.fromkeys(int(v) for v in re.findall(r"\b(?:19|20)\d{2}\b", s)))


def time_labels(s):
    return [
        f"{int(h):02d}:{m}" for h, m in re.findall(r"(?<!\d)([0-2]?\d):([0-5]\d)", s)
    ]


def header_rows(f):
    return f"rows {int(f.index.min()) + 2}–{int(f.index.max()) + 2} ({len(f)} selected)"


def norm_num(x):
    return float(x.strip().replace(",", ""))


NUM = r"[0-9]+(?:,\d{3})*(?:\.\d+)?"
