# SPDX-License-Identifier: Apache-2.0
"""Reconcile alternate encodings of an urban tree register and solve field and point questions."""

import json
import math
import re
import sqlite3
import statistics
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import dataclass
from functools import lru_cache

from defusedxml import ElementTree as ET
from pyproj import CRS
from shapely import STRtree, from_wkb
from shapely.geometry import Point

from .base import (
    Result,
    cite,
    comparison,
    docs,
    filled,
    has,
    norm,
    numeric,
    radius,
    stamp,
    text,
    transformer,
    unparsed_modifiers,
    unresolved_area,
    unsupported_goal,
    yes,
)

TERMS = {
    "age": r"\bage\b|alter|baumalter",
    "year": r"jahr|plant.*(?:yr|year|annee)|annee.*plant|year.*plant|pflanzj",
    "road": r"strasse|strassenname|\bstr\b|street|road|rue\b|weg\b|streetname|avenue",
    "district": r"district|bezirk|ward\b|arrond|quartier",
    "crown": r"kron|couronne|crown|canopy",
    "trunk": r"umfan|girth|circum|circonf|stamm|trunk|tronc",
    "height": r"h[oö]e?he|height|hauteur",
    "genus": r"gatt|genus|genre|genera",
    "species": r"\bart|baumart|species|espece|botan|scientific",
    "ident": r"gis.*id|identif|key\b|(^| )id$|objectid|treeid|baumid|uuid",
    "date": r"datum|date|survey|observ",
}


def columns(rows):
    keys = list(dict.fromkeys(k for row in rows[:400] for k in row))
    found = {
        label: [k for k in keys if yes(norm(k), rx)] for label, rx in TERMS.items()
    }
    roles = {}
    for label, opts in found.items():
        if not opts:
            continue
        if label in ("species", "genus"):
            opts.sort(key=lambda k: ("lat" not in norm(k), "deut" in norm(k), len(k)))
            if len(opts) > 1:
                roles["local_" + label] = opts[1]
        if label == "ident":
            opts.sort(
                key=lambda k: ("gis" not in norm(k), not yes(k, "tree|baum"), len(k))
            )
        if label == "road":
            opts.sort(key=lambda k: "name" not in norm(k))
        roles[label] = opts[0]
    if found["genus"] and found["species"]:

        def coherence(g, s):
            n = 0
            for row in rows[:500]:
                v = row.get(g)
                if filled(v) and str(row.get(s, "")).startswith(str(v) + " "):
                    n += 1
            return n

        top = max(
            ((coherence(g, s), g, s) for g in found["genus"] for s in found["species"]),
            key=lambda t: t[0],
        )
        if top[0]:
            for label, v in zip(("genus", "species"), top[1:]):
                if roles.get(label) != v:
                    roles["local_" + label] = roles[label]
                    roles[label] = v
    return roles


@dataclass
class Tree:
    layer: str
    sid: str
    origin: str
    attrs: dict
    keys: dict
    x: float
    y: float
    ident: str
    crs: int

    def field(self, role):
        return self.attrs.get(self.keys.get(role))

    def number(self, role):
        return numeric(self.field(role))

    def evidence(self):
        details = ", ".join(
            f"{k}={text(self.attrs[k])}"
            for k in dict.fromkeys(self.keys.values())
            if k in self.attrs
        )
        return (
            self.sid,
            self.origin + f" / {self.ident}",
            f"Point ({self.x}, {self.y}). " + details,
        )


@lru_cache(6)
def schema(files):
    defs = {}
    for sid, st in files:
        if st[2] > 3_000_000:
            continue
        try:
            for e in ET.parse(st[0]).iter():
                if not e.tag.endswith("}element") or "name" not in e.attrib:
                    continue
                for field in e.iter():
                    if field.tag.endswith("}documentation") and field.text:
                        defs[e.attrib["name"]] = (
                            sid,
                            "XSD element " + e.attrib["name"],
                            text(field.text.strip())[:420],
                        )
        except (ET.ParseError, ValueError):
            pass
    return defs


def read_json(p):
    if p.stat().st_size > 180_000_000:
        return
    try:
        with p.open("rb") as f:
            if b"FeatureCollection" not in f.read(12000):
                return
        return json.loads(p.read_bytes())
    except ValueError:
        return


def epsg(obj):
    code = re.search(r"EPSG\D+(\d{4,6})\b", str(obj.get("crs", "")), re.I)
    return int(code[1]) if code else 4326


def tables(sid, p):
    try:
        with closing(
            sqlite3.connect(p.as_uri() + "?mode=ro&immutable=1", uri=True)
        ) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA query_only=ON")
            db.row_factory = sqlite3.Row
            for t, col, code in db.execute(
                "select table_name,column_name,srs_id from gpkg_geometry_columns where upper(geometry_type_name) like '%POINT%'"
            ):
                if not isinstance(t, str) or not yes(t, r"^[\w.\- ]+$"):
                    continue
                cur = db.execute('select * from "' + t + '" limit 250001')
                keys = columns([{f[0]: 0 for f in cur.description}])
                if not {"crown", "trunk"} <= keys.keys():
                    continue
                props = []
                xy = []
                for row in cur:
                    vals = dict(row)
                    buf = vals.pop(col, None)
                    if not buf or buf[:2] != b"GP":
                        continue
                    skip = (0, 32, 48, 48, 64)[(buf[3] >> 1) & 7]
                    point = from_wkb(buf[8 + skip :])
                    if point.geom_type == "MultiPoint":
                        point = point.geoms[0]
                    xy.append((point.x, point.y))
                    props.append(vals)
                if len(props) <= 250000:
                    yield sid, t, code, props, xy, "table"
    except (ValueError, sqlite3.Error):
        return


def streams(files):
    for sid, st in files:
        p = st[0]
        if p.suffix.lower() == ".gpkg":
            yield from tables(sid, p)
        elif p.suffix.lower() in (".json", ".geojson"):
            with p.open("rb") as fh:
                head = fh.read(16000).decode("utf-8", "ignore")
            if not yes(head, TERMS["crown"]) or not yes(head, TERMS["trunk"]):
                continue
            obj = read_json(p)
            if not obj:
                continue
            features = obj.get("features", [])
            if not features:
                continue
            rows = []
            xy = []
            for ft in features:
                geo = ft.get("geometry") or {}
                if geo.get("type") not in ("Point", "MultiPoint"):
                    continue
                coords = geo["coordinates"]
                if not coords:
                    continue
                if geo["type"] == "MultiPoint":
                    coords = coords[0]
                rows.append(ft.get("properties") or {})
                xy.append(tuple(coords[:2]))
            title = (
                str(features[0].get("id", "")).split(".")[0]
                + " "
                + p.stem.split("__")[-1]
            )
            if rows:
                yield sid, title, epsg(obj), rows, xy, "features"


@lru_cache(3)
def spatial(files):
    by_id = defaultdict(list)
    repeats = {}
    layers = defaultdict(list)
    for sid, title, crs, rows, xy, kind in streams(files):
        ids = columns(rows)
        if not {"crown", "trunk", "ident"} <= ids.keys():
            continue
        role = (
            "street"
            if yes(norm(title), r"strass|street|road|\bstr\b|rue|avenue")
            else "park"
            if yes(norm(title), "park|anlage|green|grun|parc|garten")
            or "road" not in ids
            else "street"
        )
        layer = (sid, title, role)
        for i, (row, pt) in enumerate(zip(rows, xy)):
            label = row.get(ids["ident"])
            if not filled(label):
                continue
            ident = str(label)
            item = Tree(role, sid, f"{title}, {kind}[{i}]", row, ids, *pt, ident, crs)
            by_id[ident].append(item)
            layers[layer].append(item)
        repeats[layer] = set(r.ident for r in layers[layer])
    if not by_id:
        return
    # Prefer a single coherent record per ID, using GeoJSON to keep feature order reproducible.
    trees = {
        i: min(entries, key=lambda t: ("features[" not in t.origin, t.origin))
        for i, entries in by_id.items()
    }
    return trees, repeats


def metric_pair(a, b):
    if a.crs != b.crs or a.crs == 4326:
        raise ValueError("incompatible projection")
    dist = math.hypot(a.x - b.x, a.y - b.y)
    return dist


def pair_answer(a, b):
    d = metric_pair(a, b)
    msg = f"{a.layer} tree {a.ident} and {b.layer} tree {b.ident} are {d:.2f} m apart by their centres (EPSG:{a.crs})."
    widths = [r.number("crown") for r in (a, b)]
    if any(v is None or v <= 0 for v in widths):
        return msg
    small, big = sorted(v / 2 for v in widths)
    edge = d - small - big
    if edge >= 0:
        overlap = 0
    elif d <= big - small:
        overlap = math.pi * small**2
    else:
        split = 0.5 * (d + (small * small - big * big) / d)

        def segment(r, x):
            t = math.acos(max(-1, min(1, x / r)))
            return r * r * (t - 0.5 * math.sin(2 * t))

        overlap = segment(small, split) + segment(big, d - split)
    total = math.pi * (small**2 + big**2)
    distance = (
        f"edge gap {edge:.2f} m"
        if edge >= 0
        else f"edge overlap {-edge:.2f} m along the centreline"
    )
    return (
        msg
        + f" Modelling the two crowns as discs of diameters {widths[0]:g} m and {widths[1]:g} m gives {distance}, intersection {overlap:.2f} m² and union {total - overlap:.2f} m². Adding both areas gives {total:.2f} m² and counts the intersection twice."
    )


def share(k, n):
    return f"{k} of {n} ({100 * k / n:.2f}%)" if n else "no eligible rows"


def eligible_streets(rows, question, genus):
    names = [r for r in rows if filled(r.field("road"))]
    if not names:
        return
    count = Counter(r.field("road") for r in names)
    target = Counter(r.field("road") for r in names if r.field("genus") == genus)
    q = question.lower()
    m = re.search(
        r"\b(at least|no fewer than|more than|over)\s+(\d+|one|two|three|four|five|six|seven|eight|nine|ten)(?![.\d%])(?!\s*%)",
        q,
    )
    threshold = 1
    if m:
        threshold = (
            int(m[2])
            if m[2].isdigit()
            else "zero one two three four five six seven eight nine ten".split().index(
                m[2]
            )
        )
        threshold += int(m[1] in ("more than", "over"))
    limit = re.search(
        r"(at most|less than|below|under|at least|above|not more than|over|no (?:more|higher) than|higher than|more than)\s*(\d+(?:\.\d+)?)\s*(?:%|percent)",
        q,
    )

    def qualifies(s):
        if not limit:
            return True
        x = 100 * target[s] / count[s]
        v = float(limit[2])
        if limit[1] == "at least":
            return x >= v
        if limit[1] in ("higher than", "above", "over", "more than"):
            return x > v
        return x < v if limit[1] in ("below", "less than", "under") else x <= v

    candidates = [s for s, t in count.items() if t >= threshold]
    focused = genus and (
        yes(q, "percent|share|proportion|fraction|%") or genus.lower() in q
    )
    ranked = sorted(
        [s for s in candidates if qualifies(s)],
        key=lambda s: (-(target[s] / count[s] if focused else count[s]), s),
    )
    top = ranked[:5]
    summary = f"{len(candidates)} streets have at least {threshold} records. {len(ranked)} qualify."
    if not top:
        return summary

    def val(k):
        return target[k] / count[k] if focused else count[k]

    ties = sum(val(i) == val(top[0]) for i in ranked)
    if focused:
        summary += (
            f" Highest {genus} shares ({ties} at the maximum) "
            + ", ".join(f"{s} {share(target[s], count[s])}" for s in top)
            + "."
        )
    else:
        summary += (
            f" Highest counts ({ties} at the maximum) "
            + ", ".join(f"{s} {share(count[s], len(rows))}" for s in top)
            + "."
        )
    return summary + " The result covers the supplied street points only."


def solve(question, context, sources):
    files = tuple(
        (s, stamp(p))
        for s, p in sources.items()
        if p.suffix.lower() in (".geojson", ".json", ".gpkg")
    )
    if not files:
        return
    data = spatial(files)
    if not data:
        return
    trees, formats = data
    q = norm(question)
    norm(context)
    asks = lambda pat: yes(q, pat)
    if (
        unsupported_goal(q)
        or unresolved_area(q)
        or asks(
            r"\b(?:sick|sickness|dying|diseased|disease|dangerous|danger|poor condition|damaged|condition score|marital|parking|repair|hospital|fountains?|tenant|households?|watering cost|arborist assessment|per person)\b"
        )
    ):
        return
    guide = list(docs(sources, (".txt", ".md", ".xml")))
    definitions = schema(
        tuple((s, stamp(p)) for s, p in sources.items() if p.suffix.lower() == ".xsd")
    )
    allrows = list(trees.values())
    if len({r.crs for r in allrows}) > 1:
        return
    code = allrows[0].crs
    street = asks(r"street|strasse|\broad")
    park = asks(r"\bpark|green space|grun")
    multi = asks(
        "each layer|both|together|combined|across|overall|pooled|whole extract|entire|all layers"
    )
    groups = {k: [r for r in allrows if r.layer == k] for k in ("street", "park")}
    groups = {k: v for k, v in groups.items() if v}
    selected = (
        groups.get("street" if street else "park", [])
        if park != street and not multi
        else allrows
    )
    if not selected:
        selected = allrows
    gens = Counter(r.field("genus") for r in selected if filled(r.field("genus")))
    named = [g for g in gens if has(q, norm(g))]
    if not named:
        named = list(
            dict.fromkeys(
                r.field("genus")
                for r in selected
                if filled(r.field("local_genus"))
                and has(q, norm(r.field("local_genus")))
                and r.field("genus") in gens
            )
        )
    genus = named[0] if named else gens.most_common(1)[0][0] if gens else None

    def anchors(token):
        words = {str(x).casefold(): x for x in trees}
        hits = []
        for piece in re.findall(r"[\w.:-]+", token.casefold()):
            v = piece.strip(".:-")
            if v in words and (not v.isdigit() or len(v) > 4):
                hits.append(trees[words[v]])
        return list(dict.fromkeys(r.ident for r in hits))

    ids = anchors(question) or anchors(context)
    out = Result()

    def refs(rows, roles, fact):
        seen = {}
        for t in rows:
            seen.setdefault((t.layer, t.sid), t)
        return [
            (
                s,
                t.layer
                + " layer, "
                + ", ".join(t.keys.get(k, k) for k in roles.split()),
                fact[:920],
            )
            for (l, s), t in seen.items()
        ]

    def bygroup(rows):
        return ", ".join(f"{sum(r.layer == k for r in rows)} {k}" for k in groups)

    if asks("licen[cs]|attribut|reuse|re use|credit|redistribut|copyright"):
        for sid, document in guide:
            candidates = []
            for find in re.finditer(
                r'(?i)https?://[^\s<>"\']*(?:lizenz|licen[sc]|creativecommons|dl-de|by-2-|datenlizenz)[^\s<>"\']*|(?:datenlizenz|attribution|lizenz|licen[sc]e|credit)[^<>\n]{4,200}',
                document,
            ):
                part = text(find[0]).strip()
                if part not in candidates:
                    candidates.append(part)
                if len(candidates) >= 3:
                    break
            if candidates:
                body = " ".join(candidates)
                out.add(body, (sid, "attribution and license declarations", body))
        if out.lines:
            return out.done()
    for field, e in definitions.items():
        if has(q, norm(field)) and asks(
            r"mean|definition|unit|interpret|represent|diameter|circumfer"
        ):
            out.add(f"{field} is documented as “{e[2]}”.", e)
    if not ids and asks(r"(?:gis ?id|tree id|feature id|identifier) [a-z]*\d+"):
        return
    if len(ids) >= 2 and (
        asks(
            "distance|area|cover|union|overlap|gap|touch|intersection|circle|disc|separate|apart|radius|radii|crown|canop"
        )
    ):
        a, b = [trees[s] for s in ids[:2]]
        if code != 4326:
            out.add(
                pair_answer(a, b),
                a.evidence(),
                b.evidence(),
                definitions.get(a.keys.get("crown")),
            )
            return out.done()
    if len(ids) == 1:
        t = trees[ids[0]]
        proof = t.evidence()
        if (
            asks("trunk|girth|circumfer|stamm|diameter of the stem")
            and t.number("trunk") is not None
        ):
            f = t.keys["trunk"]
            defn = definitions.get(f)
            value = t.number("trunk")
            hints = " ".join((f, defn[2] if defn else "", question, context))
            if yes(hints, "girth|umfan|circumf|circonf"):
                cm = bool(yes(hints, "centimet|\\bcm\\b|_cm"))
                unit = "cm" if cm else "source units"
                msg = f"{t.ident} has {f} = {value:g} {unit} circumference. Under a circular section, diameter is {value:g}/π = {value / math.pi:.2f} {unit}."
                if cm:
                    msg += f" In metres this is {value / 100:.3f} m circumference and {value / (100 * math.pi):.3f} m diameter."
                out.add(msg, proof, defn)
        if asks("coordinate|longitude|latitude|lat lon|easting|northing|map|crs|epsg"):
            lon, lat = transformer(code, 4326).transform(t.x, t.y)
            out.add(
                f"{t.ident} uses EPSG:{code} ({CRS.from_epsg(code).name}). Native (x, y) = ({t.x:.3f}, {t.y:.3f}). WGS84 longitude {lon:.7f}°, latitude {lat:.7f}°.",
                proof,
            )
        if asks("within|neighbou?r|radius|nearby|closest|nearest") and code != 4326:
            distance = radius(question) or radius(context)
            pool = selected if asks(r"\bonly\b") else allrows
            hits = sorted(((metric_pair(t, v), v.ident) for v in pool if v != t))
            if distance is not None:
                inside = [trees[v] for d, v in hits if d <= distance + 1e-7]
                edge = sum(abs(d - distance) < 1e-7 for d, v in hits)
                beyond = next(((v, d) for d, v in hits if d > distance + 1e-7), None)
                fact = f"Within {distance:g} m of {t.ident} in EPSG:{code}, {len(inside)} other points ({bygroup(inside)}), of which {edge} are on the edge."
                if t in pool:
                    fact += f" Including the centre gives {len(inside) + 1}."
                if beyond:
                    fact += f" Nearest outside {beyond[0]} ({beyond[1]:.2f} m)."
                out.add(fact, proof, *refs(pool, "geometry ident", fact))
            elif hits and asks("closest|nearest"):
                out.add(
                    pair_answer(t, trees[hits[0][1]]),
                    proof,
                    trees[hits[0][1]].evidence(),
                )
        elif asks(r"crown|canopy|\barea|circle") and t.number("crown") is not None:
            width = t.number("crown")
            out.add(
                f"Treating the {width:g} m crown diameter at {t.ident} as circular gives radius {width / 2:g} m and area {math.pi * width**2 / 4:.2f} m².",
                proof,
                definitions.get(t.keys["crown"]),
            )
        if asks(
            r"genus|gatt|latin|botanic|species|scientific|local name|tree name|taxon"
        ):
            label = ", ".join(
                f"{f}={text(t.attrs[f])}"
                for k, f in t.keys.items()
                if k in ("species", "genus", "local_species", "local_genus")
            )
            if label:
                out.add(f"{t.layer.title()} record {t.ident} has {label}.", proof)
        if not out.lines:
            fields = [
                k
                for role, k in t.keys.items()
                if role != "ident"
                and (has(q, norm(k)) or yes(q, TERMS[role]) if role in TERMS else False)
            ]
            if fields:
                out.add(
                    f"{t.ident} "
                    + ", ".join(f"{f}={text(t.attrs[f])}" for f in fields)
                    + ".",
                    proof,
                )
        if out.lines:
            return out.done()
    if (
        asks("near|closest|smallest distance|shortest distance")
        and len(groups) == 2
        and code != 4326
    ):
        pos = asks("positive|crown|canopy")
        pool = lambda k: [
            r for r in groups[k] if not pos or (r.number("crown") or 0) > 0
        ]
        a = pool("street")
        b = pool("park")
        if a and b:
            lookup = STRtree([Point(t.x, t.y) for t in b])
            pairs = [(v, b[int(lookup.nearest(Point(v.x, v.y)))]) for v in a]
            m, n = min(pairs, key=lambda ab: metric_pair(*ab))
            out.add(
                f"Nearest pair among {len(a)} street and {len(b)} park trees. "
                + pair_answer(m, n),
                m.evidence(),
                n.evidence(),
            )
            return out.done()
    nums = [
        float(x)
        for x in re.findall(
            r"(?<!\d)\d{5,8}(?:\.\d+)?(?!\d)",
            question.replace(",", "")
            if re.search(r"\d,\d{3},\d{3}", question)
            else question,
        )
    ]
    if len(nums) < 4 and asks(r"box|rectangle|bbox|extent|outside"):
        for sid, d in guide:
            z = re.search(r"(?:bbox|bounding box)[^\d]{0,15}([\d., ]{17,100})", d, re.I)
            if z:
                nums = [float(v) for v in re.findall(r"\d{5,8}(?:\.\d+)?", z[1])]
                if len(nums) == 4:
                    out.add("", (sid, "bounding box", z[0]))
                    break
    if len(nums) == 4 and code != 4326:
        X = statistics.median(r.x for r in allrows)
        Y = statistics.median(r.y for r in allrows)
        x0, x1 = sorted(sorted(nums, key=lambda v: abs(v - X))[:2])
        y0, y1 = sorted(sorted(nums, key=lambda v: abs(v - Y))[:2])
        if x1 > x0 and y1 > y0 and {x0, x1}.isdisjoint({y0, y1}):
            excluded = [
                r for r in allrows if not x0 <= r.x <= x1 or not y0 <= r.y <= y1
            ]
            facts = f"Inclusive box x {x0:g} to {x1:g}, y {y0:g} to {y1:g} retains {len(allrows) - len(excluded)} of {len(allrows)} points. Outside {len(excluded)} ({bygroup(excluded)})."
            for r in excluded[:5]:
                crossing = ", ".join(
                    f"{d} by {v:.2f} m"
                    for d, v in [
                        ("west", x0 - r.x),
                        ("east", r.x - x1),
                        ("south", y0 - r.y),
                        ("north", r.y - y1),
                    ]
                    if v > 0
                )
                facts += f" {r.ident} ({r.x:.2f}, {r.y:.2f}) crosses {crossing}."
            out.add(facts, *refs(allrows, "geometry ident", facts))
            return out.done()
    # Numeric comparisons demand one identifiable field and the same measurement unit.
    cutoff = comparison(question)
    if (
        cutoff
        and cutoff[3] not in ("%", "percent")
        and not asks(
            "street with|streets|per street|per road|on each street|each street"
        )
    ):
        fields = [
            k for k in ("crown", "trunk", "height", "year", "age") if yes(q, TERMS[k])
        ]
        if asks("taller|shorter") and "height" not in fields:
            fields.append("height")
        if asks("old|older|younger") and "age" not in fields:
            fields.append("age")
        if len(fields) == 1:
            role = fields[0]
            pred, sign, val, unit = cutoff
            if role == "year" and unit.startswith("year") and val < 1000:
                return
            actual = [r for r in selected if r.number(role) is not None]
            if not actual:
                return
            field = actual[0].keys[role]
            defn = definitions.get(field)
            hint = field + " " + (defn[2] if defn else "")
            in_cm = (
                yes(hint, r"centimet|_cm|\bcm\b")
                or role == "trunk"
                and not yes(hint, r"\bmet(?:er|re)|_m\b")
            )
            if unit and not unit.startswith("year") and role not in ("year", "age"):
                if in_cm and unit.startswith("m"):
                    val *= 100
                if not in_cm and unit.startswith("c"):
                    val /= 100
            if role in ("year", "age") and unit and not unit.startswith("year"):
                return
            final = [r for r in actual if pred(r.number(role), val)]
            msg = f"{field} {sign} {val:g} in source units, {share(len(final), len(selected))} overall and {share(len(final), len(actual))} among known values. {len(selected) - len(actual)} missing."
            if 0 < len(final) <= 12:
                msg += " " + ", ".join(r.ident for r in final) + "."
            out.add(msg, *refs(selected, role, msg), defn)
            return out.done()
    if asks(r"\bzero\b|both 0|equal to 0|stored as 0"):
        dims = [k for k in ["height", "crown", "trunk"] if yes(q, TERMS[k])]
        if not dims:
            dims = ["height", "crown"]
        hits = [r for r in selected if all(r.number(k) == 0 for k in dims)]
        msg = (
            f"{len(hits)} rows have recorded zero for "
            + ", ".join(dims)
            + ". "
            + ", ".join(r.ident for r in hits[:15])
            + ". Zero measures alone do not establish tree removal."
        )
        out.add(msg, *refs(selected, " ".join(dims), msg))
        return out.done()
    missing = asks(
        r"missing|blank|empty|null|unknown|absent|unrecorded|not recorded|without"
    )
    years = [int(v) for v in re.findall(r"\b(?:1[6789]|20)\d\d\b", question)]
    if (
        years
        and asks(r"\bspecies|cultivar|taxonomic|genera|taxa\b")
        and asks(r"distinct|unique|different")
    ):
        if len(years) > 2:
            return
        dated = [r for r in selected if r.number("year") is not None]
        if not dated:
            return
        if asks("before|earlier"):
            dated = [t for t in dated if t.number("year") < years[0]]
        elif asks("since|from") and len(years) == 1:
            dated = [t for t in dated if t.number("year") >= years[0]]
        else:
            dated = [t for t in dated if min(years) <= t.number("year") <= max(years)]
        nums = {
            k: len({r.field(k) for r in dated if filled(r.field(k))})
            for k in ("species", "genus")
        }
        msg = f"{len(dated)} dated records in the selected period, {nums['species']} distinct species labels and {nums['genus']} genera."
        out.add(msg, *refs(selected, "year genus species", msg))
        return out.done()
    if asks(r"plant|year|stored age|baumalter|\bage\b") and any(
        "year" in r.keys for r in selected
    ):
        known = [r for r in selected if r.number("year") is not None]
        both = [r for r in known if r.number("age") is not None]
        just_age = [
            r
            for r in selected
            if r.number("year") is None and r.number("age") is not None
        ]
        msg = f"{len(known)} of {len(selected)} have a planting year, {len(both)} also have age. {len(selected) - len(known)} lack the year. {len(just_age)} have only age ({bygroup(just_age)}), which alone cannot establish a planting year."
        if missing:
            msg += f" Missing age {sum(r.number('age') is None for r in selected)}, including {len(known) - len(both)} with a year."
        if (
            len(years) == 1
            and asks(r"age|difference|match|compare|agree|inconsistent")
            and both
        ):
            y = years[0]
            bad = [r for r in both if r.number("age") + r.number("year") != y]
            msg += f" Against {y} minus planting year, {len(both) - len(bad)} match and {len(bad)} differ ({bygroup(bad)})."
        elif years:
            threshold = years[0]
            keep = (
                (lambda v: min(years) <= v <= max(years))
                if len(years) > 1
                else (lambda v: v < threshold)
                if asks("before|earlier")
                else (lambda v: v > threshold)
                if asks("after|later")
                else (lambda v: v >= threshold)
                if asks("since|from")
                else (lambda v: v == threshold)
            )
            count = sum(keep(r.number("year")) for r in known)
            msg += f" The requested planting interval accounts for {share(count, len(known))} among dated rows and {share(count, len(selected))} overall."
        elif not missing and not asks("how many|share|count|present|available|both"):
            msg = ""
        if msg:
            out.add(msg, *refs(selected, "year age", msg))
            return out.done()
    if asks(r"genus|genera|gattung|latin|taxon") and missing:
        empty = [r for r in selected if not filled(r.field("genus"))]
        recover = [r for r in empty if filled(r.field("species"))]
        body = f"The genus field is missing in {share(len(empty), len(selected))} ({bygroup(empty)}). {len(recover)} of these have species labels. Keep inferred genera separate from recorded values."
        for r in recover[:6]:
            body += f" {r.ident}, {r.field('species')} suggests {str(r.field('species')).split()[0]}."
        out.add(body, *refs(selected, "genus species", body))
        return out.done()
    if asks(r"species|cultivar|hybrid|taxonomic|distinct.*label"):
        labels = {v for r in selected if filled(v := r.field("species"))}
        if labels:
            msg = f"{len(labels)} distinct species labels and {len(gens)} genera."
            for rx, title in [
                (r"['‘’]", "cultivar"),
                (r"\b(?:sp|spec)\.", "unresolved"),
                (r"×| x ", "hybrid"),
            ]:
                vals = sorted(x for x in labels if yes(x, rx))
                msg += f" {len(vals)} {title} labels" + (
                    f", e.g. {vals[0]}." if vals else "."
                )
            msg += " Labels alone do not establish species richness."
            out.add(msg, *refs(selected, "species genus", msg))
            return out.done()
    if asks(
        r"duplicate|distinct|unique|counted twice|double count|same (?:record|tree)|formats?|geojson|geopackage|gml|gpkg|combine .*files"
    ):
        listed = []
        for (s, t, k), values in formats.items():
            desc = f"{t} has {len(values)} IDs"
            listed.append(desc)
            out.add("", (s, t + " / identifiers", desc))
        for s, p in sources.items():
            if p.suffix.lower() == ".gml" and p.stat().st_size < 20_000_000:
                vals = (
                    set(re.findall(r">([^<>\s]{2,100})<", p.read_text(errors="ignore")))
                    & trees.keys()
                )
                if vals:
                    listed.append(f"GML matches {len(vals)} IDs")
                    out.add("", (s, "GML feature identifiers", listed[-1]))
        out.add(
            f"Using tree identifiers yields {len(trees)} distinct trees ({bygroup(allrows)}). "
            + ". ".join(listed)
            + ". Repeated encodings of an ID count once."
        )
        return out.done()
    if (
        street
        and ("street" in groups)
        and asks(
            r"streets\b|which street|which road|street name|on a street|street with|per street"
        )
    ):
        body = eligible_streets(groups["street"], question, genus)
        if body:
            out.add(
                body,
                *refs(groups["street"], "road genus", body),
                cite(guide, "partial|bbox|bounding box|extract"),
            )
            return out.done()
    if named and asks(r"\bnot |other than |excluding |except |non "):
        remain = [
            r
            for r in selected
            if filled(r.field("genus")) and r.field("genus") not in named
        ]
        body = f"Excluding {', '.join(map(str, named))}, {share(len(remain), gens.total())} records with a known genus remain. {len(selected) - gens.total()} unknown genera omitted."
        out.add(body, *refs(selected, "genus", body))
        return out.done()
    if genus and (
        asks("genus|genera|gatt|pooled|each layer|combined share|top tax") or named
    ):
        chosen = named or [genus]
        for g in chosen[:3]:
            every = []
            for layer, gp in groups.items():
                k = sum(r.field("genus") == g for r in gp)
                every.append(100 * k / len(gp))
                msg = f"{layer.title()} {g} share {share(k, len(gp))}."
                out.add(msg, *refs(gp, "genus", msg))
            body = f"{g} accounts for {share(gens[g], len(selected))} in the requested scope and {share(gens[g], gens.total())} among known genera."
            if len(every) == 2:
                body += f" Layer shares differ by {abs(every[0] - every[1]):.2f} percentage points. Their unweighted mean is {statistics.mean(every):.2f}%, which gives both layers equal weight."
            out.add(body, *refs(selected, "genus", body))
        out.add(
            "Leading genera by count "
            + ", ".join(f"{k} {n}" for k, n in gens.most_common(4))
            + "."
        )
        return out.done()
    for k in ["crown", "trunk", "height", "age", "year"]:
        if yes(q, TERMS[k]) and asks(
            "mean|average|median|maximum|largest|minimum|smallest|highest|tallest|sum"
        ):
            values = [
                (r.number(k), r.ident) for r in selected if r.number(k) is not None
            ]
            if not values:
                continue
            v = [n for n, s in values]
            msg = f"{k} on {len(v)} measured trees. Mean {statistics.mean(v):.2f}, median {statistics.median(v):.2f}, sum {sum(v):.2f}. Minimum {min(v):g} ({min(values)[1]}), maximum {max(v):g} ({max(values)[1]})."
            out.add(msg, *refs(selected, k, msg))
            return out.done()
    if not out.lines and not asks(
        "complete|whole|coverage|representative|every tree|entire city|city wide"
    ):
        if unparsed_modifiers(
            q, r"trees?", "park street road layer parkland live"
        ) or asks(
            r"\b(?:within|outside|near|beside|under|over|above|below|exceed\w*|more than|less than|fewer than|taller than|across the river|excluding|except|not|sick|damaged)\b"
        ):
            return
        if asks(
            r"(?:how many|number of|count) (?:street |park )?trees (?:were|are|have|with|on|along|in) (?!there|recorded|listed|supplied|returned|in the (?:register|extract|file)|the (?:park|street|register|extract|file|layer|dataset)|all\b|both\b)"
        ):
            return
    if asks(
        r"representative|complete|every tree|whole|all trees|city wide|entire|how many trees|how many records|coverage"
    ):
        body = f"{len(selected)} separate tree IDs ({bygroup(selected)}). Counts apply only to the supplied register extract. These records alone do not establish exhaustive city coverage."
        out.add(
            body,
            *refs(selected, "ident", body),
            cite(guide, "partial|bbox|bounding box|extract"),
        )
    return out.done()
