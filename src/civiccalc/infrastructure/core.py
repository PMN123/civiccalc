# SPDX-License-Identifier: Apache-2.0
"""Small numerical and evidence primitives shared by municipal sources."""

import math
import re
import unicodedata
from dataclasses import dataclass, field

import numpy as np


def fold(text):
    return " ".join(
        re.findall(
            r"[a-z0-9]+",
            unicodedata.normalize("NFKD", str(text))
            .encode("ascii", "ignore")
            .decode()
            .lower(),
        )
    )


def clean(s):
    return " ".join(str(s).replace("|", "/").split())


def number(x):
    try:
        if isinstance(x, bool):
            return
        v = float(str(x).replace(",", "."))
        if math.isfinite(v):
            return v
    except (ValueError, OverflowError):
        pass


def compact(x, n=3):
    return f"{x:.{n}f}".rstrip("0").rstrip(".")


def pretty(d):
    return ", ".join(f"{k}={v}" for k, v in d.items() if v is not None and v != "")


def pct(a, b):
    return f"{100 * a / b:.2f}%" if b else "undefined"


@dataclass
class Summary:
    parts: list = field(default_factory=list)
    refs: list = field(default_factory=list)

    def say(self, text):
        v = clean(text)
        if v:
            self.parts.append(v if v[-1] in ".!?" else v + ".")

    def cite(self, src, where, facts):
        r = (src, clean(where), clean(facts))
        if r not in self.refs and all(r):
            self.refs.append(r)

    def finish(self, partial=False):
        if not self.parts or not self.refs:
            return
        ans = " ".join(self.parts)
        if len(ans) > 3960 or len(self.refs) > 60:
            return
        r = (ans, self.refs)
        return r + ("partial",) if partial else r


@dataclass
class Facet:
    area: float
    horizontal: float
    slope: float
    bearing: float

    def label(self):
        return f"{self.area:.2f} m² on slope, {self.horizontal:.2f} m² in plan, tilt {self.slope:.2f}°"


def surface(polygons):
    """Triangulate each polygonal ring about its first vertex, remove openings."""
    areas = []
    for ring in polygons:
        p = np.asarray(ring, float)
        if p.ndim != 2 or p.shape[0] < 3 or p.shape[1] != 3 or not np.isfinite(p).all():
            return
        offset = p - p[0]
        vec = np.cross(offset[1:-1], offset[2:]).sum(axis=0) / 2
        if not areas:
            normal = vec
        areas.append((np.linalg.norm(vec), abs(vec[2])))
    if not areas:
        return
    a, xy = np.array(areas[0]) - np.array(areas[1:]).reshape(-1, 2).sum(axis=0)
    if a <= 0 or xy < 0:
        return
    x, y, z = normal * (1 if normal[2] >= 0 else -1)
    return Facet(
        float(a),
        float(xy),
        math.degrees(math.atan2(math.hypot(x, y), z)),
        math.degrees(math.atan2(x, y)) % 360,
    )


def power(out, q, area):
    capacity = re.search(r"(?i)(\d+(?:[.,]\d+)?)\s*(k?w(?:att)?s?p?)\b", q)
    cover = re.search(r"(\d+(?:[.,]\d+)?)\s*(?:%|percent)", q, re.I)
    share = number(cover[1]) / 100 if cover else 1.0
    if not (0 <= share <= 1):
        return
    if re.search(
        r"capacity|panel|solar|\bpv\b|kilowatt|k?wp|photovoltaic|electric|generat",
        q,
        re.I,
    ):
        out.say(f"At {share:.1%} coverage the available area is {area * share:.2f} m²")
        if capacity:
            watts = number(capacity[1]) * (
                1000 if capacity[2].lower().startswith("k") else 1
            )
            out.say(
                f"At {watts:g} Wp/m² this gives {watts * area * share / 1000:.3f} kWp of nominal peak capacity"
            )
        out.say(
            "Annual kWh also depends on irradiance, orientation, shading and losses. The geometry alone cannot establish actual output"
        )
