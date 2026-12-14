# SPDX-License-Identifier: Apache-2.0
"""CityJSON collection reader and independent 3D quantity calculations."""

import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import lru_cache

import numpy as np

from .core import Summary, number, pct, power, pretty, surface
from .timetable import display


@lru_cache(6)
def city(path, stamp):
    if (
        path.suffix.lower() not in (".json", ".geojson")
        or path.stat().st_size > 100_000_000
    ):
        return
    with path.open("rb") as f:
        prefix = f.read(65536)
        if not (b"CityObjects" in prefix or b'"transform"' in prefix):
            return
        f.seek(0)
        data = json.load(f)
    if not isinstance(data, dict):
        return
    if data.get("type") == "CityJSON":
        data = dict(
            data, features=[data], metadata={"transform": data.get("transform", {})}
        )
    feats = data.get("features") or []
    if not any(isinstance(x, dict) and "CityObjects" in x for x in feats):
        return
    return data


def gather(sources):
    result = {}
    for sid, p in sources.items():
        if p.suffix.lower() not in (".json", ".geojson"):
            continue
        data = city(p, p.stat().st_mtime_ns)
        if data:
            result[sid] = data
    return result


def rings(shell):
    for face in shell:
        for loop in face:
            yield loop


def signed_volume(points, shell):
    loops = list(rings(shell))
    if not loops:
        return 0.0
    origin = points[loops[0][0]]
    six = 0.0
    for loop in loops:
        p = points[loop] - origin
        if len(p) >= 3:
            six += np.dot(np.cross(p[1:-1], p[2:]).sum(axis=0), p[0])
    return abs(float(six)) / 6


def attr(d, pattern):
    hit = [k for k, v in d.items() if v is not None and re.search(pattern, k, re.I)]
    return d[min(hit, key=len)] if hit else None


@dataclass
class House:
    source: str
    where: str
    code: str
    props: dict
    points: np.ndarray
    levels: dict

    def cite(self, out, field, detail):
        out.cite(self.source, self.where + " " + field, detail)

    def highest(self):
        lod = max(self.levels, key=float)
        z = []
        for g in self.levels[lod]:
            for shell, _, _ in pieces(g):
                for loop in rings(shell):
                    z.extend(self.points[loop, 2])
        return max(z) if z else None

    def roof(self, lod):
        for g in self.levels.get(lod, []):
            for shell, faces, indices in pieces(g):
                for poly, k in zip(shell, indices):
                    if (
                        isinstance(k, int)
                        and 0 <= k < len(faces)
                        and faces[k].get("type") == "RoofSurface"
                    ):
                        rings = [self.points[r, :] for r in poly]
                        face = surface(rings)
                        if face:
                            yield face, faces[k], rings

    def mass(self, lod):
        volumes = []
        faces = 0
        for g in self.levels.get(lod, []):
            if g["type"] != "Solid":
                continue
            vals = []
            for shell, _, _ in pieces(g):
                vals.append(signed_volume(self.points, shell))
                faces += len(shell)
            if vals:
                volumes.append(vals[0] - sum(vals[1:]))
        if volumes and min(volumes) > 0:
            return sum(volumes), faces


def pieces(geom):
    data = geom.get("semantics") or {}
    surfaces = data.get("surfaces", [])
    idx = data.get("values", [])
    if geom["type"] == "Solid":
        for n, arr in enumerate(geom["boundaries"]):
            yield arr, surfaces, idx[n] if len(idx) > n else []
    elif geom["type"] in ["MultiSurface", "CompositeSurface"]:
        yield geom["boundaries"], surfaces, idx


def parse(data):
    houses = {}
    pages = []
    seen = Counter()
    parts = set()
    for sid, d in data.items():
        transform = d.get("metadata", {}).get("transform") or d.get("transform", {})
        ids = []
        n = 0
        for i, f in enumerate(d["features"]):
            objects = f.get("CityObjects", {})
            n += len(objects)
            parts.update(
                k for k, o in objects.items() if o.get("type") == "BuildingPart"
            )
            pts = np.array(f.get("vertices", []), dtype=float)
            if len(pts):
                pts = pts * transform.get("scale", [1] * 3) + transform.get(
                    "translate", [0] * 3
                )
            for code, obj in objects.items():
                if obj["type"] != "Building":
                    continue
                ids.append(code)
                seen[code] += 1
                if code in houses:
                    continue
                groups = defaultdict(list)
                children = [
                    objects[k]
                    for k in obj.get("children", [])
                    if k in objects and objects[k].get("type") == "BuildingPart"
                ]
                for body in children:
                    for geom in body.get("geometry", []):
                        lod = str(geom.get("lod"))
                        if number(lod) is not None:
                            groups[lod].append(geom)
                # A separate parent geometry can describe the same enclosed region.
                child_lods = set(groups)
                for geom in obj.get("geometry", []):
                    lod = str(geom.get("lod"))
                    if number(lod) is not None and lod not in child_lods:
                        groups[lod].append(geom)
                houses[code] = House(
                    sid,
                    f"features[{i}].CityObjects[{code}]",
                    code,
                    obj.get("attributes", {}),
                    pts,
                    dict(groups),
                )
        pages.append((sid, len(d["features"]), n, ids))
    return houses, seen, pages, parts


def interval(text, field):
    m = re.search(
        r"\b(?:"
        + field
        + r")\b[^.\d]{0,26}(\d+(?:\.\d+)?)\s*°?\s*(?:to|and|[-–—])\s*(\d+(?:\.\d+)?)",
        text,
        re.I,
    )
    if m:
        return tuple(map(float, m.groups()))


def solve(q, c, data):
    lower = q.lower()

    def ask(regex):
        return re.search(regex, lower)

    out = Summary()
    houses, seen, pages, parts = parse(data)
    if not houses:
        return
    count = len(houses)
    keys = list(houses)
    aliases = set(re.findall(r"\d{6,}", q))
    named = [
        k for k in keys if k.lower() in lower or any(k.endswith(t) for t in aliases)
    ]
    if aliases and not named:
        return
    if not named and not aliases:
        focus_names = set(re.findall(r"\d{6,}", c))
        only = [
            k
            for k in keys
            if k.lower() in c.lower() or any(k.endswith(v) for v in focus_names)
        ]
        if len(only) == 1:
            named = only
    levels = sorted({v for h in houses.values() for v in h.levels}, key=float)
    asked = list(dict.fromkeys(re.findall(r"\blod\s*([0-9](?:\.[0-9])?)", lower)))
    allowed = [t for t in asked if t in levels]
    if asked and not allowed:
        return
    if not allowed:
        allowed = [
            t
            for t in re.findall(r"\blod\s*([0-9](?:\.[0-9])?)", c, re.I)
            if t in levels
        ]
    chosen = (allowed or levels[-1:] or [None])[0]
    if ask(
        r"solar|kwp|watt|photovoltaic|electric|panel|energy|irradian|generation|screen|capacity"
    ):
        if not chosen:
            return
        inputs = q + " " + c
        tilt = interval(inputs, r"tilt|inclination|(?:[A-Za-z0-9]+_)*helling|slope")
        aspect = interval(inputs, r"azimuth?|(?:[A-Za-z0-9]+_)*azimuth?|orientation")
        selected = []
        for house in houses.values():
            if (
                named
                and house.code not in named
                and not ask(r"all|across|combined|whole|each")
            ):
                continue
            accepted = []
            gross = []
            miss = 0
            for f, d, _ in house.roof(chosen):
                gross.append(f.area)
                x = number(attr(d, "helling|tilt|slope|pitch"))
                y = number(attr(d, "azimut|aspect|orientation"))
                if (tilt and x is None) or (aspect and y is None):
                    miss += 1
                    continue
                if tilt and not tilt[0] <= x <= tilt[1]:
                    continue
                if aspect:
                    lo, hi = aspect
                    if not ((lo <= y <= hi) if lo <= hi else (y >= lo or y <= hi)):
                        continue
                accepted.append(f.area)
            if gross:
                selected.append((house.code, sum(accepted), sum(gross), miss))
                house.cite(
                    out,
                    f"child geometry LoD {chosen}, RoofSurface indices and transformed vertices",
                    f"{len(accepted)} of {len(gross)} planes pass. {sum(accepted):.3f} of {sum(gross):.3f} m². {miss} unknown orientations.",
                )
        if not selected:
            return
        total = sum(v for _, v, _, _ in selected)
        out.say(
            f"LoD {chosen} 3D roof area {sum(x for _, _, x, _ in selected):.2f} m². Eligible area {total:.2f} m² across {len(selected)} buildings"
        )
        if tilt or aspect:
            out.say("Inclusive bounds: " + pretty({"tilt": tilt, "azimuth": aspect}))
        out.say(display(f"{k} {v:.2f} m²" for k, v, _, _ in selected))
        if sum(x for *_, x in selected):
            out.say("Excluded faces with incomplete orientation values")
        power(out, inputs, total)
        if ask("generation|electric|irradian|annual") and not re.search(
            "annual|electric|generat", inputs, re.I
        ):
            out.say(
                "Annual electricity generation also requires irradiance and loss data"
            )
        return out.finish(
            bool(ask("screen|criteria|pass|eligible") and not (tilt or aspect))
        )
    if (
        not named
        and ask(
            "how many|distinct|different building|duplicate|unique|complete|inventory|pages?|whole area|count|all (?:the )?buildings?|total number"
        )
        and not ask("volume|height|roof|tall|mesh|solid|geometry")
    ):
        matches = []
        for sid, n, total, ids in pages:
            d = data[sid]
            rels = [r.get("rel") for r in d.get("links", []) if isinstance(r, dict)]
            claim = f"{n} features containing {total} objects. Building IDs {display(ids)}. numberMatched {d.get('numberMatched', 'unreported')}, numberReturned {d.get('numberReturned', 'unreported')}, link relations {display(rels)}"
            out.cite(
                sid,
                "features[].CityObjects.type, numberMatched, numberReturned, links",
                claim,
            )
            if number(d.get("numberMatched")) is not None:
                matches.append(int(d["numberMatched"]))
        reps = [k for k, v in seen.items() if v > 1]
        out.say(
            f"{count} distinct Building objects ({display(keys, 25)}) in {sum(p[1] for p in pages)} returned features across {len(pages)} pages, {sum(p[2] for p in pages)} total CityObjects including {len(parts)} distinct BuildingPart IDs"
        )
        out.say(
            f"Repeated building IDs: {display(reps)}. Count each parent once, regardless of its part count"
        )
        if matches and max(matches) > count:
            out.say(
                f"These pages cannot establish a complete inventory. The largest reported numberMatched is {max(matches)}, larger than the {count} observed distinct buildings"
            )
        else:
            out.say(
                "These figures cover the supplied pages. Completeness requires a consistent query and coverage of all pages"
            )
        return out.finish()
    if (
        not named
        and ask("tall|lowest|smallest|highest|largest|maximum|minimum|ranking")
        and ask("roof|tall|height|elevation")
    ):
        values = {}
        for k, h in houses.items():
            v = number(attr(h.props, r"dak.*max|roof.*max|max.*roof"))
            if v is None and h.levels:
                v = h.highest()
            if v is None:
                return
            values[k] = v
            h.cite(
                out,
                "attributes or transformed vertex elevations",
                f"Highest elevation {v:.3f} m",
            )
        key = min if ask("low|small|min") else max
        result = key(values.values())
        out.say(
            f"{display(k for k in values if values[k] == result)} at {result:.3f} m. The ranking uses maximum roof elevations in the common vertical datum. Elevation is separate from height above local grade"
        )
        out.say(
            display(
                f"{k} {x:.3f} m"
                for k, x in sorted(values.items(), key=lambda row: -row[1])
            )
        )
        return out.finish()
    if not named and len(houses) == 1 and not aliases:
        named = keys
    if not named:
        return
    for k in named:
        h = houses[k]
        d = h.props
        if ask("construction|built|register|date|bouwjaar|year"):
            y = attr(d, r"bouwjaar|year.*construct|built|constructionyear")
            timestamps = {
                s: v for s, v in d.items() if re.match(r"\d{4}-\d{2}-\d{2}", str(v))
            }
            if not y and not timestamps:
                return
            note = (
                f"{k} construction year: {y if y else 'not given'}. Registration or validity dates do not establish construction. "
                + pretty(timestamps)
            )
            out.say(note)
            h.cite(out, "attributes, year and timestamps", note)
        if ask("volume|cubic|solid|mesh|m³"):
            vals = {}
            for lod in asked or [chosen]:
                result = h.mass(lod)
                if not result:
                    continue
                volume, n = result
                vals[lod] = volume
                volume_fields = {
                    s: v
                    for s, v in d.items()
                    if "vol" in s.lower() and lod.replace(".", "") in s.replace(".", "")
                }
                note = (
                    f"{k}, LoD {lod}: {volume:.3f} m³ from {n} faces by summing signed tetrahedra after vertex scaling and subtracting inner shells. "
                    + pretty(volume_fields)
                )
                out.say(note)
                h.cite(
                    out,
                    "children.geometry.boundaries and metadata.transform, volume attributes",
                    note,
                )
            if len(vals) > 1:
                lo, hi = sorted(vals, key=float)[0], sorted(vals, key=float)[-1]
                diff = vals[hi] - vals[lo]
                out.say(
                    f"LoD {hi} minus LoD {lo} is {diff:+.3f} m³, {pct(diff, vals[lo])} relative to {lo}. Reverse change relative to {hi}: {pct(-diff, vals[hi])}"
                )
            if not vals:
                return
            if len(vals) < len(asked):
                return out.finish(True)
        if (
            chosen
            and ask(
                "roof|slope|inclined|ridge|nok|plan area|projection|footprint|top.down|tilt|azimuth"
            )
            and not ask("volume")
        ):
            faces = list(h.roof(chosen))
            if not faces:
                return
            total = sum(f.area for f, _, _ in faces)
            plan = sum(f.horizontal for f, _, _ in faces)
            z = [z for _, _, loops in faces for ring in loops for z in ring[:, 2]]
            detail = f"{k} LoD {chosen} gives {len(faces)} RoofSurface polygons with {total:.3f} m² actual area and {plan:.3f} m² horizontal projection. The difference is {total - plan:.3f} m² or {pct(total - plan, total)} of the 3D area. Roof z range {min(z):.3f}–{max(z):.3f} m"
            h.cite(
                out,
                "geometry.semantics and vertices, metadata.transform scale and translate",
                detail,
            )
            out.say(detail)
            fields = {
                s: v
                for s, v in d.items()
                if re.search(
                    "dak|nok|ridge|grond|maaiveld|flat|slope|roof|ground|opp.*(plat|schuin)",
                    s,
                    re.I,
                )
                and number(v) is not None
                or "dak_type" in s.lower()
            }
            if fields:
                out.say("Published fields: " + pretty(fields))
                h.cite(out, "attributes, roof and grade", pretty(fields))
            if ask("nok|ridge|roof height|height above"):
                ridge = attr(d, r"h_nok|ridgeheight|height.*ridge")
                ground = number(attr(d, r"maaiveld|ground"))
                if ridge is None:
                    out.say(
                        "No explicit ridge height is available. The maximum roof elevation alone does not establish a ridge, and an absent value is not zero"
                    )
                if ground is not None:
                    out.say(
                        f"Maximum transformed roof elevation minus ground is {max(z) - ground:.3f} m"
                    )
            if len(faces) <= 8:
                out.say(display(f.label() for f, _, _ in faces))
    return out.finish()
