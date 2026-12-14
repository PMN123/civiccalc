# SPDX-License-Identifier: Apache-2.0
"""Reconcile mapped and observed trees via column semantics, corroborated links and geometry."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import lru_cache

import numpy as np
from shapely import get_coordinates, is_valid_reason, union_all
from shapely.geometry import shape

from .arbor import columns, epsg, read_json, share
from .base import (
    Result,
    cite,
    comparison,
    docs,
    filled,
    has,
    key,
    load,
    metric,
    norm,
    numeric,
    project,
    radius,
    stamp,
    text,
    transformer,
    unresolved_area,
    unsupported_goal,
    yes,
)


@dataclass
class Layer:
    sid: str
    props: list
    geom: list
    cols: dict
    keys: list
    source: int

    def ref(self, field, fact):
        return self.sid, f"features[*].{field}", fact

    def feature(self, idx, fact):
        return self.sid, f"features[{idx}]", fact

    def values(self, k):
        return [r.get(k) for r in self.props]

    def __len__(self):
        return len(self.props)


def fields(layer):
    return {k for row in layer[:100] for k in row}


def split(v):
    first, sep, last = str(v).partition("_")
    return (first, last) if sep else ("unprefixed", first)


def find_key(a, b):
    candidates = sorted(set(a.keys) & set(b.keys))
    choices = []
    for k in candidates:
        sample = [v.get(k) for v in a.props[:500] if filled(v.get(k))]
        if not sample or not isinstance(sample[0], (int, str)):
            continue
        score = len(set(sample)) / len(sample)
        if len(sample) > 4 and score < 0.75:
            continue
        links = set(map(str, sample))
        fraction = sum(split(r.get(k))[1] in links for r in b.props[:500]) / min(
            len(b), 500
        )
        rank = (
            score
            + fraction
            + int(isinstance(sample[0], str))
            + 0.6 * yes(k, "id|key|ident|nummer")
        )
        choices.append((rank, k))
    return max(choices)[1] if choices else None


def parse_layers(files):
    for sid, st in files:
        block = read_json(st[0])
        if not block or not isinstance(block, dict):
            continue
        features = block.get("features", [])
        if not features:
            continue
        geom = [item.get("geometry") for item in features]
        sample = next((g for g in geom if g and g.get("coordinates")), None)
        if not sample:
            continue
        co = sample.get("coordinates")
        while co and isinstance(co[0], list):
            co = co[0]
        if not co:
            continue
        props = [item.get("properties") or {} for item in features]
        yield (
            sample.get("type"),
            len(co),
            Layer(sid, props, geom, columns(props), sorted(fields(props)), epsg(block)),
        )


@dataclass
class Group:
    reg: Layer
    inv: Layer
    crown: Layer | None
    symbol: Layer | None
    parts: Layer | None
    idfield: str
    by_id: dict
    ii: dict
    aliases: dict
    streets: dict
    families: dict
    categories: dict
    uuid: str | None
    zkind: str | None
    total_height: str | None


@lru_cache(1)
def bind(files):
    pts = []
    areas = []
    surfaces = []
    for kind, n, layer in parse_layers(files):
        if kind == "Point":
            pts.append(layer)
        elif kind.endswith("Polygon"):
            (surfaces if n >= 3 else areas).append(layer)
    combos = []
    for reg in pts:
        if "road" not in reg.cols or not ("year" in reg.cols or "crown" in reg.cols):
            continue
        for inv in pts:
            if inv is reg or "road" in inv.cols:
                continue
            common = set(reg.keys) & set(inv.keys)
            if len(common) < 2:
                continue
            best = find_key(reg, inv)
            if not best:
                continue
            combos.append((len(common), best, reg, inv))
    if not combos:
        return
    _, uid, reg, inv = max(combos, key=lambda x: x[0])
    if len(reg) > 750000 or len(inv) > 750000:
        return

    def index(t):
        return {str(it[uid]): j for j, it in enumerate(t.props) if filled(it.get(uid))}

    by_id = index(reg)
    ii = index(inv)
    if not by_id or not ii:
        return
    aliases = {s.casefold(): s for s in by_id | ii}

    def specificity(l):
        return len(set(l.keys) & set(inv.keys) & set(reg.keys)), len(
            set(l.keys) & set(inv.keys)
        )

    areas = sorted([g for g in areas if uid in g.keys], key=specificity, reverse=True)
    crown = areas[0] if areas else None
    symbol = areas[1] if len(areas) > 1 else None
    parts = next((s for s in surfaces if uid in s.keys), None)
    streets = {norm(st): st for st in reg.values(reg.cols.get("road")) if filled(st)}
    families = defaultdict(list)
    for i, row in enumerate(inv.props):
        pre, tail = split(row.get(uid, ""))
        families[pre].append(i)
    uuid = None
    for k in inv.keys:
        if yes(k, "uuid") or any(
            yes(
                r.get(k) or "",
                r"^\{?[\da-f]{8}-[\da-f]{4}-[\da-f]{4}-[\da-f]{4}-[\da-f]{12}\}?$",
            )
            for r in inv.props[:100]
            if isinstance(r.get(k), str)
        ):
            uuid = k
            break
    cats = {}
    for k in reg.keys:
        vals = {r.get(k) for r in reg.props[:200] if isinstance(r.get(k), str)}
        if k != uid and 1 < len(vals) < 30:
            for v in reg.values(k):
                if not isinstance(v, str) or len(v) < 3:
                    continue
                cats[norm(v)] = (k, v)
                if len(cats) > 6000:
                    break
        if len(cats) > 6000:
            break
    zkind = total_height = None
    if parts:
        extra = sorted(set(parts.keys) - set(inv.keys))
        zkind = key(extra, "teil|part|component|type")
        total_height = key(extra, "hoehe|hohe|height|total")
        if not zkind:
            ss = [
                k
                for k in extra
                if any(isinstance(p.get(k), str) for p in parts.props[:80])
            ]
            if ss:
                zkind = min(ss, key=lambda k: len(set(parts.values(k))))
        if not total_height:
            total_height = next(
                (
                    k
                    for k in extra
                    if any(isinstance(p.get(k), (float, int)) for p in parts.props[:80])
                ),
                None,
            )
    return Group(
        reg,
        inv,
        crown,
        symbol,
        parts,
        uid,
        by_id,
        ii,
        aliases,
        streets,
        dict(families),
        cats,
        uuid,
        zkind,
        total_height,
    )


def findids(sentence, g):
    found = []
    for tok in re.findall(r"[\w.:-]+", sentence):
        v = tok.casefold().strip(".:-")
        if v in g.aliases and (len(v) >= 4 or not v.isdigit()):
            found.append(g.aliases[v])
    return list(dict.fromkeys(found))


def rawid(s, g):
    if s in g.by_id:
        return s
    t = split(s)[1]
    return t if t in g.by_id else s


@lru_cache(4)
def coords(files, dst, which):
    g = bind(files)
    t = g.reg if which == "reg" else g.inv
    xy = np.full((len(t), 2), np.nan)
    for j, a in enumerate(t.geom):
        if a and a.get("coordinates"):
            xy[j] = a["coordinates"][:2]
    return np.column_stack(transformer(t.source, dst).transform(xy[:, 0], xy[:, 1]))


@lru_cache(3)
def polygons(files, dst, label):
    g = bind(files)
    layer = getattr(g, label)
    if not layer:
        return
    mapped = []
    surface = Counter()
    bad = []
    bb = []
    for i, a in enumerate(layer.geom):
        if not a:
            continue
        ring = project(shape(a), layer.source, dst)
        tid = str(layer.props[i].get(g.idfield))
        if not ring.is_valid:
            bad.append((i, tid, is_valid_reason(ring)))
        mapped.append(ring)
        surface[tid] += ring.area
        bb.append(ring.bounds)
    footprint = union_all(mapped).area if not bad and len(mapped) <= 5000 else None
    return surface, bad, footprint


def source_info(g, metadata):
    result = []

    def walk(value, loc):
        if isinstance(value, dict):
            for k, v in value.items():
                yield from walk(v, loc + "." + k)
        elif isinstance(value, list):
            for i, v in enumerate(value):
                yield from walk(v, loc + f"[{i}]")
        elif isinstance(value, str):
            yield loc, value

    for sid, md in metadata:
        title = md.get("title") or md.get("name") or sid
        descs = list(walk(md, "result"))
        result.append((sid, text(title), descs))
    return result


def dated(rows, col, q):
    vals = [int(y) for row in rows if (y := numeric(row.get(col))) and 1000 <= y < 3000]
    n = len(rows)
    body = f"{len(vals):,} known planting years and {n - len(vals):,} unknown among {n:,} records."
    if vals:
        body += f" Known range {min(vals)}–{max(vals)}."
    years = re.findall(r"\b(?:1[6789]|20)\d{2}\b", q)
    if years:
        ref = int(years[0])
        if len(years) >= 2 and yes(q, "between|through|to "):
            low, high = sorted([int(y) for y in years[:2]])
            cond = lambda y: low <= y <= high
            label = f"{low} through {high}"
        elif yes(q, r"earlier than|before|prior to"):
            cond = lambda y: y < ref
            label = f"before {ref}"
        elif yes(q, r"after|later than") and not yes(q, f"{ref} or after"):
            cond = lambda y: y > ref
            label = f"after {ref}"
        elif yes(q, r"or earlier|or before|no later than|through"):
            cond = lambda y: y <= ref
            label = f"up to {ref}"
        elif yes(
            q, r"since|or later|or newer|from |onward|at least|or after|and later"
        ):
            cond = lambda y: y >= ref
            label = f"{ref} or later"
        else:
            cond = lambda y: y == ref
            label = f"in {ref}"
        hits = sum(cond(v) for v in vals)
        body += f" Planted {label}, {share(hits, len(vals))} among dated records, {share(hits, n)} overall."
    if yes(q, r"age|old|year[s]? since|missing|unknown|blank|zero"):
        body += " Calendar year minus planting year gives elapsed years at this site. The tree may have grown elsewhere first. Keep missing dates unknown."
    return body


def summary(g, out, include_uuid=False):
    reg, inv, field = g.reg, g.inv, g.idfield
    splits = []
    short = set()
    blanks = 0
    for label, idx in sorted(g.families.items(), key=lambda item: -len(item[1])):
        suffix = {split(inv.props[i].get(field, ""))[1] for i in idx}
        short.update(suffix)
        hits = len(suffix & g.by_id.keys())
        t = f"{label} group, {len(idx):,} rows, {share(hits, len(suffix))} distinct suffixes match register IDs"
        if include_uuid and g.uuid:
            missing = sum(not filled(inv.props[i].get(g.uuid)) for i in idx)
            blanks += missing
            t += f", {missing:,} missing {g.uuid}"
        splits.append(t)
    txt = f"{len(reg):,} register points versus {len(inv):,} inventory points, a difference of {abs(len(reg) - len(inv)):,}. {len(g.by_id):,} distinct register keys, {len(g.ii):,} distinct inventory keys. {len(g.by_id.keys() - g.ii.keys()):,} register keys have no exact match. After dropping the inventory prefix {len(g.by_id.keys() - short):,} remain unmatched."
    bits = ". ".join(splits[:7]) + "."
    if include_uuid and g.uuid:
        txt += f" Missing {g.uuid} in {share(blanks, len(inv))}. Missing secondary identifiers alone do not establish an invalid point."
    txt += " Different coverage can explain different totals. These counts do not identify new plantings."
    out.add(
        txt + " " + bits,
        reg.ref("properties." + field, txt),
        inv.ref(
            "properties."
            + field
            + (" and " + g.uuid if g.uuid and include_uuid else ""),
            bits,
        ),
    )


def solve(question, context, sources):
    files = tuple(
        (s, stamp(p)) for s, p in sources.items() if p.suffix.lower() == ".geojson"
    )
    if len(files) < 2 or any(p.suffix.lower() == ".gpkg" for p in sources.values()):
        return
    g = bind(files)
    if not g:
        return
    reg, inv, uid = g.reg, g.inv, g.idfield
    q = norm(question)
    norm(context)
    asks = lambda rx: yes(q, rx)
    if (
        unsupported_goal(q)
        or unresolved_area(q)
        or asks(
            r"\b(?:hospital|clinic|road closures?|nearest (?:parcel|stop|building|store|crossing|streetlight|street|school|bus)|unusual|sick|dying|disease|residential|households?|population|properties for sale|unhealthy|fountain|jobs?|residents?)\b"
        )
    ):
        return
    guide = list(docs(sources))
    metadata = []
    for sid, p in sources.items():
        if p.suffix.lower() == ".json" and p.stat().st_size < 3_000_000:
            obj = load(*stamp(p))
            if isinstance(obj, dict) and isinstance(obj.get("result"), dict):
                metadata.append((sid, obj["result"]))
    details = source_info(g, metadata)

    def getquote(pattern):
        for sid, title, fields in details:
            for loc, piece in fields:
                if not yes(piece, pattern):
                    continue
                t = re.sub(r"\s+|<[^>]*>", " ", piece)
                match = re.search(pattern, t, re.I)
                if match:
                    return (
                        sid,
                        loc,
                        text(t[max(0, match.start() - 95) : match.end() + 155]),
                    )

    centre = next(v for v in reg.geom if v and v.get("coordinates"))["coordinates"][:2]
    lon, lat = transformer(reg.source, 4326).transform(*centre)
    epsg = metric(
        lon,
        lat,
        question,
        context,
        *[v for k, v in guide],
        *[v for sid, t, fields in details for k, v in fields],
    )
    unit_proof = cite(guide, "epsg|projected|planar")
    ids = findids(question, g) or findids(context, g)
    bare = list(dict.fromkeys(rawid(v, g) for v in ids))
    out = Result()
    if g.parts and asks(
        r"height range|vertical|z range|z values|z coordinate|z span|z extent|span|part height|how tall"
    ):
        rows = []
        for i, v in enumerate(g.parts.props):
            label = str(v.get(uid))
            if label in ids or rawid(label, g) in bare:
                rows.append((i, label, v))
        for i, label, v in rows[:7]:
            obj = g.parts.geom[i]
            if not obj:
                continue
            z = get_coordinates(shape(obj), include_z=True)[:, 2]
            z = z[np.isfinite(z)]
            if not z.size:
                continue
            lo, hi = z.min(), z.max()
            span = hi - lo
            val = numeric(v.get(g.total_height))
            kind = v.get(g.zkind, "3D feature")
            msg = f"{label} ({kind}) spans Z {lo:.2f} to {hi:.2f} m, or {span:.2f} m vertically."
            if val and val > 0:
                msg += f" That is {100 * span / val:.2f}% of the {val:.2f} m whole-tree height, differing by {val - span:.2f} m. A single part may cover only part of a tree."
            out.add(msg, g.parts.feature(i, msg))
        if out.lines:
            return out.done()
    if asks(
        r"3d|parts|feature count|hits |numberoffeatures|wfs|how many|feature total"
    ):
        for sid, doc in docs(sources, (".xml",)):
            match = re.search(
                r'(?:numberOfFeatures|numberMatched)\s*=\s*["\'](\d+)', doc
            )
            if not match:
                continue
            total = int(match[1])
            if not asks(r"3d|parts|hits|wfs|feature count|numberoffeatures") and not (
                total > 100 and str(total) in question.replace(",", "")
            ):
                continue
            msg = f"WFS reports {total:,} features compared with {len(inv):,} inventory points ({total / len(inv):.3f} features per point). A feature count can include separate parts of the same tree."
            out.add(
                msg,
                (sid, "WFS header", match[0]),
                inv.ref("geometry", f"{len(inv)} point features"),
            )
            if g.parts:
                freq = Counter(g.parts.values(g.zkind)) if g.zkind else {}
                part = f"The available 3D file has {len(g.parts)} features and {len(set(g.parts.values(uid)))} distinct keys. {text(dict(freq))[:250]}."
                out.add(part, g.parts.ref(f"properties.{uid}", part))
            return out.done()
    if g.crown and asks(
        r"polygon|footprint|validation|invalid|validity|crown drawing|canopy cover|area|larger|smaller|largest|biggest"
    ):
        label = "symbol" if asks(r"symbol") and g.symbol else "crown"
        layer = getattr(g, label)
        areas, bad, foot = polygons(files, epsg, label)
        chosen = [v for v in areas if rawid(v, g) in bare]
        refs = layer.ref(
            "geometry",
            f"{len(layer)} {label} features, EPSG:{epsg} projected without geometric repair",
        )
        if asks("invalid|validity|validat|self intersection|repair|exclude|skip|drop"):
            msg = f"{len(bad)} of {len(layer)} {label} features fail geometric validity after projection to EPSG:{epsg}."
            if bad:
                msg += " Flag the failures and document any repair or omission before calculating a union."
            out.add(msg, refs)
            for i, tid, reason in bad[:10]:
                out.add(f"{tid}, {reason}.", layer.feature(i, reason))
        if chosen:
            s = ", ".join(f"{k} {areas[k]:.2f} m²" for k in chosen[:10])
            msg = f"{label.capitalize()} areas in EPSG:{epsg} are {s}."
            if len(chosen) > 1:
                chosen.sort(key=lambda k: areas[k])
                msg += f" Largest {chosen[-1]}, smallest {chosen[0]}, difference {areas[chosen[-1]] - areas[chosen[0]]:.2f} m²."
            missing = [v for v in bare if v not in {rawid(x, g) for x in chosen}]
            if missing:
                msg += " Missing keys " + ", ".join(missing[:6]) + "."
            out.add(msg, layer.ref("geometry and " + uid, s), unit_proof)
        if asks(r"total|sum|combined|canopy|union|whole|coverage|all .*area"):
            msg = f"The {len(layer)} supplied {label} polygons sum to {sum(areas.values()):.2f} m² in EPSG:{epsg}."
            if foot is not None:
                msg += f" Their union is {foot:.2f} m², counting overlaps once."
            elif bad:
                msg += f" {len(bad)} invalid polygons preclude an unchecked union."
            msg += " This is a file-level result. Citywide coverage needs complete geometry and clipped, dissolved area."
            out.add(msg, refs, cite(guide, "bound|subset|partial|sample"))
        if out.lines:
            return out.done()
    if (
        not bare
        and asks(r"\b(?:id|identifier|key|record) [a-z]*\d{3,}")
        and not asks("missing|uuid|without|identifier field|counts|prefix")
    ):
        return
    if g.uuid and (asks(r"uuid|guid") or has(q, norm(g.uuid))):
        summary(g, out, True)
        return out.done()
    if asks(
        r"coordinate|easting|northing|degrees|\bx\b.{0,16}\by\b|projection|crs|epsg"
    ) and not asks("closest|nearest|within|radius"):
        xk = key(inv.keys, r"(^| )x$|easting|x koordin|rechtswert")
        yk = key(inv.keys, r"(^| )y$|northing|y koordin|hochwert")
        if xk and yk:
            compare = coords(files, epsg, "inv")
            fields = np.array(
                [[numeric(row.get(xk)), numeric(row.get(yk))] for row in inv.props],
                dtype=float,
            )
            errors = np.linalg.norm(fields - compare, axis=1)
            err = errors[np.isfinite(errors)]
            if err.size:
                msg = f"Inventory geometry is EPSG:{inv.source}. Reprojecting to EPSG:{epsg} and comparing with {xk}, {yk} across {err.size:,} rows gives median offset {np.median(err):.3f} m and maximum {err.max():.3f} m. Use a common projected coordinate system for distance tests. Mixing geographic degrees with metres is invalid."
                out.add(msg, inv.ref("geometry and " + xk + ", " + yk, msg), unit_proof)
        for label in bare[:3]:
            if label in g.by_id:
                j = g.by_id[label]
                x, y = coords(files, epsg, "reg")[j]
                msg = f"{label} native {reg.geom[j]['coordinates'][:2]}, projected EPSG:{epsg} ({x:.3f}, {y:.3f}) m."
                out.add(msg, reg.feature(j, msg), unit_proof)
        if out.lines:
            return out.done()
    exact = sorted(
        (k for k in g.streets if len(k) > 2 and has(q, k)), key=len, reverse=True
    )
    selected = reg.props
    label = "Register"
    year = reg.cols.get("year")
    if (
        not exact
        and asks(
            r"\b(?:on|along|in|from|for|at) (?:the )?[a-z]{3,} (?:road|lane|street|avenue|boulevard)\b"
        )
        and not asks(
            "on each|each street|in the street|in all|for each|on the street|the same street"
        )
    ):
        return
    if exact:
        street = g.streets[exact[0]]
        selected = [p for p in reg.props if p.get(reg.cols["road"]) == street]
        label = f"{reg.cols['road']} = {street}"
    rad = radius(question)
    if bare and (
        asks("radius|near|closest|within|circle|buffer|metres of|distance|meters of")
        or rad
    ):
        rkeys = [v for v in bare if v in g.by_id]
        if not rkeys:
            return
        j = g.by_id[rkeys[0]]
        pts = coords(files, epsg, "reg")
        delta = pts - pts[j]
        dist = np.hypot(delta[:, 0], delta[:, 1])
        criterion = f"Planar distance from {rkeys[0]} (EPSG:{epsg})"
        out.add("", reg.feature(j, f"{criterion} at {pts[j]}"), unit_proof)
        if asks(r"closest|nearest|nearest neighbour"):
            dist[j] = np.inf
            if not np.isfinite(dist).any():
                return
            nidx = np.flatnonzero(
                np.isclose(dist, np.nanmin(dist), atol=0.0001, rtol=0)
            )
            out.add(
                f"{criterion}, excluding the centre. {len(nidx)} nearest match(es)."
            )
            for i in nidx[:6]:
                p = reg.props[i]
                names = [
                    p.get(k)
                    for k in reg.keys
                    if yes(k, "name|art|spec|gatt|strass|street|genus|baumtyp")
                ]
                msg = (
                    f"{p[uid]} at {dist[i]:.2f} m. "
                    + ", ".join(text(a) for a in names if filled(a))[:290]
                    + "."
                )
                out.add(msg, reg.feature(i, msg))
        if rad is not None:
            dist[j] = 0
            idx = np.flatnonzero(dist <= rad + 1e-8)
            if asks("exclude|other |without the (?:centre|center)"):
                idx = idx[idx != j]
            selected = [reg.props[a] for a in idx]
            label = f"{criterion} up to {rad:g} m inclusive"
            msg = f"{label} gives {len(idx):,} records, anchor {'included' if j in idx else 'excluded'}."
            if len(idx):
                msg += f" Farthest {dist[idx].max():.2f} m."
            out.add(msg, reg.ref("geometry", msg))
        elif len(rkeys) > 1:
            msg = f"{criterion} to {rkeys[1]} is {dist[g.by_id[rkeys[1]]]:.2f} m."
            out.add(msg, reg.feature(g.by_id[rkeys[1]], msg))
        if rad is None and out.lines:
            return out.done()
    if asks(r"diameter|crown width|kronendurch") and reg.cols.get("crown"):
        k = reg.cols["crown"]
        values = [numeric(p.get(k)) for p in selected]
        threshold = radius(question)
        cmp = comparison(question)
        if cmp and cmp[-1] not in ("percent", "%", "years", "year"):
            pred, sign, lim, unit = cmp
            if unit.startswith("c"):
                lim /= 100
            measured = [v for v in values if v is not None]
            hits = sum(pred(v, lim) for v in measured)
            msg = f"{label}, {k} {sign} {lim:g} m, {share(hits, len(selected))} overall and {share(hits, len(measured))} among known diameters."
            out.add(msg, reg.ref("properties." + k, msg))
            return out.done()
        if threshold is None:
            words = "zero one two three four five six seven eight nine ten".split()
            threshold = next((float(i) for i, w in enumerate(words) if has(q, w)), None)
        if threshold is not None:
            measure = sum(v == threshold for v in values)
            msg = f"{label}, {share(measure, len(selected))} exact {threshold:g} m entries in {k}. Missing diameters {values.count(None)}. A recorded value alone cannot distinguish field measurement from an estimate or fallback."
            out.add(
                msg,
                reg.ref("properties." + k, msg),
                getquote(r"kronendurch|crown diameter|schätzung|default|geschätzt"),
            )
            return out.done()
    if (
        (asks("year|plant|pflanz|age|since|planted|before|after") or exact)
        and year
        and (
            exact or rad or asks(r"plant|pflanz|\bsince\b|before|after|planted|age of")
        )
    ):
        y = dated(selected, year, q)
        out.add(f"{label}. {y}", reg.ref("properties." + year, label + " " + y))
    if reg.cols.get("genus") and asks(r"genus|gatt|genera|most common tax"):
        col = reg.cols["genus"]
        freq = Counter(p.get(col) for p in selected if filled(p.get(col)))
        if freq:
            focus = next((v for v in freq if has(q, norm(v))), None)
            msg = (
                f"{label}, {len(freq)} known genera. Leading genera "
                + ", ".join(
                    f"{k} {share(v, len(selected))}" for k, v in freq.most_common(5)
                )
                + "."
            )
            if focus:
                msg += f" {focus} {share(freq[focus], len(selected))}."
            out.add(msg, reg.ref("properties." + col, msg))
    if out.lines:
        return out.done()
    overall = asks(
        r"totals|discrepanc|record counts|both (?:data|layer|point)|inventory.*register|register.*inventory|prefix|namespace|match|join|overlap|same (?:tree|point)|duplicate|more trees|more entries|new plantings|coverage differ|combine|double count|number of entries"
    )
    if (
        asks(
            "recent|update|latest|newest|current|newer|older|observations?|years?|fresh|timestamp|dated|collected|survey date|survey year|capture|comparison"
        )
        or overall
    ):
        if asks(
            "recent|update|latest|newest|current|newer|older|observ|year|fresh|timestamp|survey|dated|capture|age|collected|download"
        ):
            dates = []
            for sid, title, rows in details:
                entries = [
                    (loc, v)
                    for loc, v in rows
                    if yes(
                        loc,
                        "dateLastUpdated|update.*date|last.*modif|interval|publish.*date|release.*date",
                    )
                    and len(v) < 120
                ]
                if entries:
                    msg = (
                        title
                        + ". "
                        + ", ".join(f"{k}={v}" for k, v in entries[:4])
                        + "."
                    )
                    out.add(msg, (sid, "update and issue metadata", msg))
                    for k, v in entries:
                        if yes(k, "update|modif") and yes(v, r"^\d{4}[-./]?\d{2}"):
                            dates.append((v[:10], title))
            if len({t for d, t in dates}) >= 2:
                most = max(d for d, t in dates)
                out.add(
                    "Latest documented update "
                    + ", ".join(t for d, t in dates if d == most)
                    + " on "
                    + most
                    + "."
                )
            date = inv.cols.get("date") or key(inv.keys, "stand|zeit|time|jahr")
            if date:
                tags = Counter(str(v) for v in inv.values(date) if filled(v))
                if tags:
                    msg = (
                        f"{date} in inventory "
                        + ", ".join(f"{v} ({n:,} rows)" for v, n in tags.most_common(5))
                        + ". A download or publication date cannot date individual field observations."
                    )
                    out.add(
                        msg,
                        inv.ref("properties." + date, msg),
                        getquote(
                            "laserscan|befliegung|observation|erhebung|stand (?:19|20)"
                        ),
                    )
        if (overall or asks(r"recent|newer")) and not (
            asks("street |radius|buffer|diameter|per hectare|per km") and not out.lines
        ):
            summary(g, out)
    hits = [
        (col, val)
        for k, (col, val) in g.categories.items()
        if has(q, k)
        and k not in ("tree", "register", "inventory", "all", "unknown", "yes", "no")
    ]
    if len(hits) == 1 and asks("many|count|number of|percentage|proportion|share"):
        col, val = hits[0]
        n = sum(p.get(col) == val for p in selected)
        msg = f"{label} with {col} = {val}, {share(n, len(selected))}."
        out.add(msg, reg.ref("properties." + col, msg))
    if bare and not out.lines:
        for k in bare[:3]:
            if k not in g.by_id:
                continue
            i = g.by_id[k]
            row = reg.props[i]
            matched = {
                col: v
                for col, v in row.items()
                if col != uid and has(q, norm(col)) and len(col) > 2
            }
            if matched:
                out.add(f"{k}, {text(matched)}.", reg.feature(i, text(matched)))
    return out.done()
