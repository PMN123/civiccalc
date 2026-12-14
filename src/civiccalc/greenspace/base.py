# SPDX-License-Identifier: Apache-2.0
"""Shared GIS utilities. Preserve input CRS and evidence locators."""

from __future__ import annotations

import json
import math
import re
import unicodedata
from functools import lru_cache

from pyproj import CRS, Transformer
from shapely import transform, wkt
from shapely.geometry import shape


def norm(s):
    t = unicodedata.normalize("NFKD", str(s)).casefold()
    return " ".join(
        re.findall(
            r"[a-z0-9]+", "".join(ch for ch in t if not unicodedata.combining(ch))
        )
    )


def has(text, key):
    return bool(key) and " " + key + " " in " " + text + " "


def yes(text, rx):
    return bool(re.search(rx, text, re.I))


def key(keys, pat):
    return next((k for k in keys if yes(norm(k), pat)), None)


def filled(value):
    return value is not None and str(value).strip().lower() not in {
        "",
        "nan",
        "none",
        "null",
        "n/a",
        "-",
    }


def numeric(v):
    try:
        n = float(str(v).strip().replace(",", "."))
        return n if math.isfinite(n) else None
    except (ValueError, TypeError):
        return None


def text(v):
    if isinstance(v, dict):
        return ", ".join(str(k) + "=" + text(a) for k, a in v.items() if filled(a))
    if isinstance(v, list):
        return ", ".join(map(text, v))
    return str(v).replace("|", "/").replace("\n", " ") if filled(v) else "missing"


def stamp(p):
    st = p.stat()
    return p, st.st_mtime_ns, st.st_size


@lru_cache(maxsize=10)
def load(p, mtime, size):
    if size > 45_000_000:
        return
    try:
        return json.loads(p.read_bytes())
    except (OSError, ValueError):
        return


def docs(sources, exts=(".md", ".txt"), cap=2_000_000):
    for sid, p in sources.items():
        if p.suffix.lower() in exts and p.stat().st_size <= cap:
            yield sid, p.read_text("utf-8-sig", errors="replace")


def cite(docs, rx):
    for sid, doc in docs:
        for i, line in enumerate(doc.splitlines(), 1):
            if not yes(line, rx):
                continue
            best = next(
                (t for t in re.split(r"(?<=[.!?])\s+", line) if yes(t, rx)), line
            )
            return sid, f"line {i}", text(best.strip(" -#*"))[:480]


class Result:
    def __init__(self):
        self.refs = []
        self.lines = []
        self.partial = False

    def add(self, msg, *refs):
        if msg and msg not in self.lines:
            self.lines.append(msg)
        for item in refs:
            if item is None:
                continue
            sid, loc, fact = item
            row = (sid, text(loc)[:1400], text(fact)[:1600])
            if row not in self.refs:
                self.refs.append(row)

    def done(self):
        if not self.lines or not self.refs:
            return
        out = " ".join(self.lines)
        if len(out) > 3900 or len(self.refs) > 60:
            return
        return (out, self.refs, "partial") if self.partial else (out, self.refs)


def geom(o):
    if isinstance(o, dict) and "coordinates" in o:
        return shape(o)
    if isinstance(o, str) and yes(o, r"^\s*(?:multi)?(?:polygon|point)\s*[zZ]?\s*\("):
        return wkt.loads(o)


@lru_cache(maxsize=30)
def transformer(src, dst):
    return Transformer.from_crs(src, dst, always_xy=True)


def project(g, src, dst):
    return (
        g
        if not g or str(src) == str(dst)
        else transform(g, transformer(src, dst).transform, interleaved=False)
    )


def metric(x, y, *strings):
    for s in strings:
        for crs in re.findall(r"(?i)EPSG[\s:/]+(\d{4,6})\b", s):
            try:
                c = CRS.from_epsg(int(crs))
                if c.is_projected and c.axis_info[0].unit_name == "metre":
                    return int(crs)
            except Exception:
                pass
        if yes(s, r"lambert[ -]?93"):
            return 2154
        z = re.search(r"(?i)\bUTM(?:\s+zone)?\s+(\d\d)\s*([NS])\b", s)
        if z:
            return (32600 if z[2].casefold() == "n" else 32700) + int(z[1])
    return (32600 if y >= 0 else 32700) + min(60, 1 + int((x + 180) // 6))


def radius(s):
    m = re.search(
        r"(?<![.\d])(\d+(?:[.,]\d+)?)\s*(km|kilomet(?:er|re)s?|met(?:er|re)s?|m)(?![\w²])",
        s,
        re.I,
    )
    if m:
        return numeric(m[1]) * (1000 if m[2].lower().startswith("k") else 1)


RELATIONS = {
    ">=": r"at least|no (?:less|fewer) than|minimum of|or more|>=|≥",
    "<=": r"at most|no (?:more|greater|higher) than|maximum of|or less|<=|≤",
    ">": r"greater than|more than|exceed(?:s|ing)?|longer than|higher than|taller than|older than|above|over|>",
    "<": r"less than|lower than|fewer than|younger than|smaller than|shorter than|below|under|<",
    "=": r"exactly|equal to|equals|=",
}


def comparison(question):
    import operator

    ops = {
        ">=": operator.ge,
        "<=": operator.le,
        ">": operator.gt,
        "<": operator.lt,
        "=": operator.eq,
    }
    forms = "|".join(f"(?P<c{n}>{expr})" for n, expr in enumerate(RELATIONS.values()))
    matches = list(
        re.finditer(
            rf"(?:{forms})\s*(?P<v>-?\d+(?:[.,]\d+)?)\s*(?P<u>cm|centimet(?:er|re)s?|m²|m2|m\b|met(?:er|re)s?|percent|%|years?)?",
            question,
            re.I,
        )
    )
    if len(matches) == 1:
        item = matches[0]
        sign = next(k for n, k in enumerate(RELATIONS) if item["c" + str(n)])
        value = numeric(item["v"])
        unit = (item["u"] or "").lower()
        return ops[sign], sign, value, unit


def unresolved_area(q):
    return yes(
        q,
        r"\b(?:north|south|east|west|upstream|downstream) of\b|\b(?:within|inside|outside|near|along|in) (?:the )?[\w -]{1,25} (?:district|ward|precinct|parkland|neighborhood|neighbourhood)\b|\b(?:district|ward|neighbou?rhood) of [a-z]",
    )


def unsupported_goal(q):
    return yes(
        q,
        r"\b(?:revenue|cheapest|affordable|market value|rent(?:s|al)?|price|salary|income|forecast|predict|tomorrow|next month|medical|traffic lights?|elections?|tourists?|crime|school enrollment|school enrolment|patronage|scheduled (?:arrival|departures?)|nightly|passengers?|household income|sewer|maintenance cost|emissions?|fuel|fees?|ticket|water bill|bills?|daily charge|kwh|gwh|per capita|journey)\b",
    )


def unparsed_modifiers(q, noun, allowed):
    m = re.search(
        r"(?:how many|count of|number of|count the|count all) ([a-z ]{1,50}?) "
        + noun
        + r"\b",
        q,
    )
    if not m:
        return False
    return bool(
        set(m[1].split())
        - set(
            (
                "distinct unique individual supplied total all the separate different returned registered recorded listed mapped given available these those data "
                + allowed
            ).split()
        )
    )
