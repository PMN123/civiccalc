# SPDX-License-Identifier: Apache-2.0
"""Strip-wise cell-centre zonal statistics and aligned-grid transitions."""

import math
import re
from collections import Counter, defaultdict
from contextlib import ExitStack
from dataclasses import dataclass
from functools import lru_cache

import numpy as np
import rasterio
from pyproj import Geod
from rasterio.features import geometry_mask
from rasterio.windows import Window
from shapely import from_wkb, orient_polygons
from shapely.geometry import box, shape

from .base import (
    Result,
    cite,
    docs,
    has,
    key,
    load,
    norm,
    project,
    stamp,
    text,
    unsupported_goal,
    yes,
)

EARTH = Geod(ellps="WGS84")


def area(p):
    return (
        abs(EARTH.geometry_area_perimeter(orient_polygons(p))[0])
        if not p.is_empty
        else 0
    )


@dataclass
class Tile:
    sid: str
    ref: tuple
    bounds: object
    year: int
    tags: dict
    legend: dict
    count: int


@lru_cache(14)
def metadata(sid, st):
    try:
        with rasterio.open(st[0]) as d:
            tags = {k.lower(): v for k, v in d.tags().items()}
            legend = {
                int(v): name.strip()
                for v, name in re.findall(
                    r"^\s*(\d{1,5})[\s:=,-]+([^\n]+)", tags.get("legend", ""), re.M
                )
            }
            if not legend or not yes(
                " ".join(tags.values())[:65000], r"land.?cover|worldcover"
            ):
                return
            yr = re.search(
                r"(?:19|20)\d\d",
                tags.get("time_start", "")
                + " "
                + tags.get("title", "")
                + " "
                + st[0].name,
            )
            if not d.crs or d.transform.b or d.transform.d:
                return
            return Tile(
                sid,
                st,
                project(box(*d.bounds), d.crs.to_string(), 4326),
                int(yr[0]) if yr else 0,
                tags,
                legend,
                d.count,
            )
    except (ValueError, OSError, rasterio.errors.RasterioError):
        return


def cell_area(d):
    tr = d.transform
    if d.crs.is_projected:
        return np.full(d.height, abs(tr.a * tr.e) * d.crs.linear_units_factor[1] ** 2)
    if d.crs.to_epsg() != 4326:
        raise ValueError("unknown geographic projection")

    def row(i):
        y = tr.f + tr.e * i
        bottom = y + tr.e
        return abs(
            EARTH.polygon_area_perimeter((0, tr.a, tr.a, 0), (y, y, bottom, bottom))[0]
        )

    return np.fromiter((row(k) for k in range(d.height)), dtype=float, count=d.height)


@lru_cache(14)
def histogram(bounds, files):
    """Count validated pixels per stratum and transition, preserving area weights."""
    with ExitStack() as stack:
        rs = [stack.enter_context(rasterio.open(f[0])) for f in files]
        d = rs[0]
        if any(
            r.transform != d.transform or r.crs != d.crs or r.shape != d.shape
            for r in rs
        ):
            return
        if d.width * d.height > 380_000_000:
            return
        zone = project(from_wkb(bounds), 4326, d.crs.to_string())
        weights = cell_area(d)
        out = defaultdict(Counter)
        mask_n = 0
        for y in range(0, d.height, 512):
            win = Window(0, y, d.width, min(512, d.height - y))
            mask = geometry_mask(
                [zone.__geo_interface__],
                (int(win.height), d.width),
                d.window_transform(win),
                invert=True,
            )
            mask_n += int(mask.sum())
            parts = []
            for r in rs:
                a = r.read(1, window=win, masked=True)
                mask &= ~np.ma.getmaskarray(a)
                if r.nodata is None and not yes(
                    r.tags().get("legend", ""), r"(?m)^0\s"
                ):
                    mask &= a.data != 0
                parts.append(a.data)
            if not mask.any():
                continue
            ri, ci = mask.nonzero()
            w = weights[ri + y]
            values = parts[0][ri, ci].astype(np.int32)
            if values.min() < 0 or values.max() > 65535:
                raise ValueError()
            if len(parts) == 2:
                b = parts[1][ri, ci].astype(np.int32)
                if b.min() < 0 or b.max() > 65535:
                    raise ValueError()
                values = values.astype(np.int64) * 65536 + b
            if len(parts) == 1:
                counts = np.bincount(values)
                totals = np.bincount(values, weights=w)
                keys = counts.nonzero()[0]
                for v in keys:
                    group = out[int(v)]
                    group["n"] += int(counts[v])
                    group["a"] += float(totals[v])
            else:
                # Group on code pairs with a compact index rather than allocating a dense 16-bit matrix.
                labels, ix = np.unique(values, return_inverse=True)
                freq = np.bincount(ix)
                sums = np.bincount(ix, weights=w)
                for v, n, m in zip(labels, freq, sums):
                    group = out[divmod(int(v), 65536)]
                    group["n"] += int(n)
                    group["a"] += float(m)
        return (
            dict(out),
            mask_n,
            d.width * d.height,
            float(weights.sum() * d.width),
            d.crs.to_string(),
        )


VOCAB = [
    r"tree\w*|forest\w*|woods?|canopy|baum\w*|wald\w*|arbres?",
    r"shrub\w*|bush\w*|strauch\w*",
    r"grass\w*|pasture\w*|meadow\w*|wiese\w*",
    r"agricultur\w*|crop\w*|farms?|farmland|arable|acker\w*",
    r"built|urban\w*|impervious|sealed|artificial|bebaut\w*|settlements?",
    r"bare|sparse\w*|barren",
    r"snow|ice|glacier\w*",
    r"water\w*|lake\w*|river\w*|wasser\w*",
    r"wetland\w*|marsh\w*|peatland\w*",
    r"mangrove\w*",
    r"moss\w*|lichen\w*",
]


def kinds(legend, q):
    hits = []
    for rx in VOCAB:
        asked = re.search(r"\b(" + rx + r")\b", q)
        if not asked:
            continue
        codes = [k for k, v in legend.items() if yes(norm(v), r"\b(" + rx + r")\b")]
        if len(codes) == 1:
            hits.append((asked.start(), codes[0]))
    for match in re.finditer(
        r"\b(?:class|code|value|category)\s*(?:of |is |equals? )?(\d+)\b", q
    ):
        code = int(match[1])
        if code in legend:
            hits.append((match.start(), code))
    return list(dict.fromkeys(i for p, i in sorted(hits)))


def citymatch(q, name):
    tokens = [
        s
        for s in norm(name).split()
        if s
        not in {
            "city",
            "of",
            "municipality",
            "the",
            "metropolitan",
            "area",
            "region",
            "district",
        }
    ]
    return has(q, norm(name)) or bool(tokens and all(has(q, s) for s in tokens))


def percentage(x, y):
    return f"{100 * x / y:.2f}%" if y else "undefined (empty denominator)"


def size(a):
    return f"{a / 1e6:,.3f} km²"


def tilelabel(x, y, step):
    a = math.floor(y / step) * step
    b = math.floor(x / step) * step
    return f"{'N' if a >= 0 else 'S'}{abs(a):02d}{'E' if b >= 0 else 'W'}{abs(b):03d}"


def solve(question, context, sources):
    rasters = [
        t
        for sid, p in sources.items()
        if p.suffix.lower() in (".tif", ".tiff") and (t := metadata(sid, stamp(p)))
    ]
    if not rasters:
        return
    q = norm(question)
    c = norm(context)
    asks = lambda rx: yes(q, rx)
    if unsupported_goal(q) or asks(
        r"\b(?:nearest|closest|how far|distance|height|age|trunk|tree species|river cruises?|depth|temperature|speed|days|species|people|population|housing|population density|water supply|demand|discharge|circulation|corridor|route|elevation|direction of flow)\b"
    ):
        return
    if asks(
        r"(?:share|percentage|fraction|area|count|how much).{0,70}outside"
    ) and not asks("tile|crop|window|boundar|extent|coverage|geograph|missing|gap"):
        return
    zones = []
    info = []
    for sid, p in sources.items():
        if p.suffix.lower() not in (".geojson", ".json"):
            continue
        j = load(*stamp(p))
        if not isinstance(j, dict):
            continue
        if j.get("type") != "FeatureCollection":
            info.append((sid, j))
            continue
        for i, f in enumerate(j["features"]):
            g = f.get("geometry") or {}
            if g.get("type") not in {"Polygon", "MultiPolygon"}:
                continue
            props = f.get("properties") or {}
            fkey = key(props, r"name$|^nom$|^city$|municipality$")
            if not props.get(fkey):
                continue
            z = shape(g)
            if z.is_empty or not z.is_valid:
                continue
            choices = sorted(
                (r for r in rasters if z.intersects(r.bounds)), key=lambda r: r.year
            )
            if choices:
                zones.append((str(props[fkey]), sid, i, z, choices))
    if not zones:
        return
    targets = [v for v in zones if citymatch(q, v[0])] or [
        v for v in zones if citymatch(c, v[0])
    ]
    if not targets:
        if len(zones) == 1 or asks(
            r"all (?:cities|municipalities)|each (?:city|municipality)|both cities"
        ):
            targets = zones
        elif asks("outside|missing|incomplete|gap|extra tile|partial|uncovered"):
            targets = [
                v for v in zones if not v[-1][-1].bounds.buffer(1e-8).covers(v[3])
            ]
    if len(targets) > 6:
        return
    out = Result()
    guide = list(docs(sources))
    scores = []
    for city, sid, k, zone, choices in targets:
        yrs = {t.year for t in choices if str(t.year) in q and t.year}
        requested_years = {int(t) for t in re.findall(r"\b(?:19|20)\d{2}\b", question)}
        if (
            requested_years
            and not yrs
            and not asks(
                "date|publication|metadata|release|update|algorithm|legend|code|edition|boundary|reference year"
            )
        ):
            if kinds(choices[-1].legend, q) or asks(
                "how many|share|percentage|area|pixels"
            ):
                continue
        multi = len(yrs) >= 2 or asks(
            r"change|gain|loss|lost|growth|became|converted|from .* to |transition|decline|increase|between editions|across editions|both editions|differences?|compare|switch|flip"
        )
        if len(targets) > 1 and len(yrs) < 2:
            multi = False
        if not yrs:
            yrs = {t.year for t in choices if str(t.year) in c and t.year}
        choices = (
            [t for t in choices if t.year in yrs]
            if yrs and (len(yrs) > 1 or not multi)
            else choices
        )
        if not choices:
            continue
        if not multi or len({t.year for t in choices}) == 1:
            choices = [
                choices[0] if asks("earlier|first edition|oldest") else choices[-1]
            ]
        elif len(choices) > 2:
            choices = [choices[0], choices[-1]]
        geomref = (
            sid,
            f"features[{k}].geometry ({city})",
            f"Municipal polygon extent {zone.bounds}",
        )
        main = choices[-1]
        legend = main.legend
        water = set(kinds(legend, "water"))
        cats = kinds(legend, q)
        if not cats and asks(r"class|share|land cover|area|percentage|cell|pixel"):
            cats = kinds(legend, c)
        if len(cats) > 1 and asks(
            "excluding water|excludes water|without water|including water|water excluded|water included|denominator|non water|land only|remove water|drop water"
        ):
            cats = [i for i in cats if i not in water]
        invert = bool(
            len(cats) == 1
            and asks(
                r"\b(?:not|non|except|excluding|other than)\s+(?:class |classified as |covered by )?(?:tree|grass|urban|built|shrub|crop|bare|snow|water|wetland|mangrove|moss|forest)"
            )
        )
        if invert and len(choices) > 1:
            return
        if asks(
            "probabilit|confidence|code mean|class mean|code stand|legend|what does|what is meant|value of|categorical"
        ) and not asks(r"share|how many|percentage|square| km"):
            if not cats:
                cats = [code for code in legend if has(q, str(code))]
            bit = ", ".join(f"{i} = {legend[i]}" for i in cats or legend)
            out.add(
                f"{bit}. Band 1 encodes land-cover categories. A class number carries no confidence percentage. The selected file contains {main.count} band(s).",
                (main.sid, "TIFF legend and band count", bit),
                cite(guide, "probabilit|class code"),
            )
            continue
        if (
            not cats
            and not multi
            and asks(
                r"date|release|year|license|licence|attribut|copyright|version|metadata|author|credit|sources?|resolution|algorithm|coordinate|projection|crs|reference system"
            )
        ):
            for m, fields in [(main.sid, main.tags), *info]:
                useful = {}
                for name, v in fields.items():
                    terms = [
                        w
                        for w in norm(name).split()
                        if len(w) > 2
                        and w not in {"start", "end", "product", "boundary", "time"}
                    ]
                    if (
                        (
                            any(has(q, w) for w in terms)
                            or (
                                asks("date|year|edition")
                                and yes(name, "date|time|year|version")
                            )
                            or (
                                asks("licence|license|attribut|credit")
                                and yes(
                                    name, "source|licen|author|copyright|attribution"
                                )
                            )
                        )
                        and isinstance(v, (int, str, float))
                        and name != "legend"
                    ):
                        useful[name] = text(v)[:150]
                if useful:
                    summary = text(useful)[:760]
                    out.add(
                        f"{city}, {main.year}. {summary}.",
                        (m, "metadata / " + ", ".join(useful), summary),
                        geomref,
                    )
            if asks("crs|coordinate|projection|resolution"):
                with rasterio.open(main.ref[0]) as d:
                    fact = f"{d.crs}, pixel size {d.res} in declared CRS units."
                    out.add(fact, (main.sid, "geotransform and projection", fact))
            if out.lines:
                continue
        if (
            not cats
            and any(yes(q, r"\b(" + rx + r")\b") for rx in VOCAB)
            and not asks(
                "meta|legend|code|edition|probabilit|tile|crop|rectangle|boundary|resolution"
            )
        ):
            continue
        if (
            not cats
            and not multi
            and not asks(
                r"cell|pixel|clip|tile|mask|all |every |crop|boundary|boundaries|coverage|rectang|whole|entire|area|missing|outside|within|inside|window|contain|extent|gap|map|valid"
            )
        ):
            continue
        a = area(zone)
        covered = area(zone.intersection(main.bounds))
        rest = zone.difference(main.bounds)
        if not rest.is_empty and a and covered < 0.999999 * a:
            gaps = []
            for ii, (side, sign) in enumerate(
                (("west", -1), ("south", -1), ("east", 1), ("north", 1))
            ):
                diff = (zone.bounds[ii] - main.bounds.bounds[ii]) * sign
                if diff > 1e-9:
                    gaps.append(f"{side} by {diff:.5f}°")
            tile = main.tags.get("product_tile", "")
            body = f"{city} extends {', '.join(gaps)} beyond the {main.year} crop {tile}. The overlap covers {size(covered)} out of {size(a)} ({percentage(covered, a)}), missing {size(a - covered)} ({percentage(a - covered, a)}). Totals cover only this window."
            pattern = r"(\d+)\s*(?:x|×|[- ]by[- ])\s*\d+[- ]degrees?"
            m = re.search(
                pattern, " ".join([q, question, context] + [v for s, v in guide]), re.I
            )
            if m and int(m[1]) > 0:
                t = rest.representative_point()
                body += (
                    f" A tile containing the gap is {tilelabel(t.x, t.y, int(m[1]))}."
                )
            out.add(
                body,
                geomref,
                (
                    main.sid,
                    "raster extent and product_tile",
                    f"{tile}, {main.bounds.bounds}",
                ),
                cite(guide, "degree|tile name"),
            )
        stats = []
        for t in choices:
            computed = histogram(zone.wkb, (t.ref,))
            if not computed:
                continue
            hist, inside, whole, rectangle, crs = computed
            n = sum(a["n"] for a in hist.values())
            total = sum(a["a"] for a in hist.values())
            target = {i for i in cats if i in hist}
            if invert:
                target = set(hist) - target
            cells = sum(hist[i]["n"] for i in target)
            sqm = sum(hist[i]["a"] for i in target)
            wet = sum(hist[i]["a"] for i in water if i in hist)
            if total <= 0:
                continue
            stats.append((n, total, cells, sqm))
            label = ", ".join(f"{legend[i]} ({i})" for i in cats)
            fact = f"{n:,} valid pixel centres of {inside:,} inside {city}, {size(total)}. Rectangle {whole:,} pixels, {size(rectangle)}."
            if invert:
                label = "Everything except " + label
            intro = f"{city} in {t.year or 'the supplied map'}"
            if cats:
                desc = f"{label} occupies {cells:,} pixels, {size(sqm)} of {size(total)}, or {percentage(sqm, total)} including water."
                if wet and not water.intersection(target):
                    desc += f" On land only, {percentage(sqm, total - wet)} of {size(total - wet)}."
                if len(cats) > 1:
                    desc += (
                        " Component areas "
                        + ", ".join(
                            f"{legend[i]} {size(hist.get(i, {}).get('a', 0))}"
                            for i in cats
                        )
                        + "."
                    )
                nominal = re.search(
                    r"(\d+(?:\.\d+)?)\s*(?:m²|m2\b|sq\s*m|square met)", question, re.I
                )
                if nominal:
                    naive = cells * float(nominal[1])
                    desc += f" Multiplication by {nominal[1]} m² gives {size(naive)}, a signed error of {size(naive - sqm)} ({percentage(naive - sqm, sqm)}). Angular pixels vary in area with latitude."
                out.add(
                    intro + ". " + desc,
                    geomref,
                    (
                        t.sid,
                        "band 1, legend and centre-in-polygon mask",
                        fact + " " + desc,
                    ),
                )
                scores.append(
                    (
                        city,
                        t.year,
                        sqm / (total - wet)
                        if asks(
                            "excluding water|without water|land only|water excluded|exclude water"
                        )
                        and total > wet
                        and not target.intersection(water)
                        else sqm / total,
                        sqm,
                    )
                )
            elif not multi or asks(r"all |each |every |rectangle|area|pixel|cell"):
                body = f"{intro}. {fact} {whole - n:,} cells are outside or invalid. The boundary mask excludes pixels whose centres fall outside and discards missing values. Cell areas use {crs} and geographic rows use WGS84 geodesics."
                out.add(
                    body,
                    geomref,
                    (t.sid, "band 1, valid mask and geotransform", fact),
                    cite(guide, "mask|centre|center"),
                )
        if len(stats) == 2 and len(choices) == 2:
            old, new = choices
            transition = histogram(zone.wkb, (old.ref, new.ref))
            intro = f"{city}, {old.year} to {new.year}"
            if transition:
                table, _, _, _, _ = transition
                total = sum(x["n"] for x in table.values())

                def block(pred):
                    chosen = [v for (i, j), v in table.items() if pred(i, j)]
                    cnt = sum(s["n"] for s in chosen)
                    a = sum(s["a"] for s in chosen)
                    return f"{cnt:,} cells ({size(a)})"

                desc = f"{intro}. Of {total:,} paired valid pixels, {block(lambda i, j: i != j)} switched category."
                if cats:
                    desc += f" Entered selected classes {block(lambda i, j: i not in cats and j in cats)}, left {block(lambda i, j: i in cats and j not in cats)}."
                    desc += f" Net change {size(stats[1][3] - stats[0][3])}, {100 * (stats[1][3] / stats[1][1] - stats[0][3] / stats[0][1]):+.2f} percentage points."
                if len(cats) == 2:
                    for x, y in [cats, cats[::-1]]:
                        desc += f" {legend[x]} to {legend[y]} {block(lambda i, j: i == x and j == y)}."
                out.add(
                    desc,
                    geomref,
                    *[(t.sid, "band 1, aligned valid cells", desc) for t in choices],
                )
            elif asks("switch|pixel|transition|changed class"):
                out.add(
                    "The grids are not aligned. A cell count of transitions needs resampling.",
                    *[(t.sid, "grid extent", str(t.bounds.bounds)) for t in choices],
                )
            versions = [
                t.tags.get("algorithm_version") or t.tags.get("product_version")
                for t in choices
            ]
            if not transition and len(cats) == 1:
                out.add(
                    f"{intro}. Net mapped difference {size(stats[1][3] - stats[0][3])}, {100 * (stats[1][3] / stats[1][1] - stats[0][3] / stats[0][1]):+.2f} percentage points. This compares independently masked areas."
                )
            if versions[0] != versions[1]:
                out.add(
                    f"Algorithm or product versions differ ({versions[0]} and {versions[1]}). The map difference may include classification changes and cannot establish physical change by itself.",
                    *[
                        (t.sid, "algorithm or product version", v)
                        for t, v in zip(choices, versions)
                    ],
                )
    if len(scores) == 2 and scores[0][0] != scores[1][0]:
        a, b = scores
        out.add(
            f"{a[0]} minus {b[0]} equals {100 * (a[2] - b[2]):+.2f} percentage points and {size(a[3] - b[3])}."
        )
    return out.done()
