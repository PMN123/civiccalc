# SPDX-License-Identifier: Apache-2.0
"""Nested building inventories. Relational joins are explicit to avoid area multiplication."""

import re
from collections import Counter, defaultdict
from functools import lru_cache

from .base import (
    Result,
    cite,
    comparison,
    docs,
    filled,
    geom,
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
    unparsed_modifiers,
    unresolved_area,
    unsupported_goal,
    yes,
)


def arrays(blob):
    values = blob.values() if isinstance(blob, dict) else [blob]
    for vals in values:
        if not isinstance(vals, list) or not vals or not isinstance(vals[0], dict):
            continue
        cols = vals[0].keys()
        ident = key(cols, r"(^| )id$")
        add = key(cols, r"^(?:ad+d?res|adr |adr$)")
        if (
            ident
            and add
            and any(isinstance(row.get(add), list) for row in vals[:30])
            and any(geom(v) is not None for r in vals[:8] for v in r.values())
        ):
            yield vals, ident, add


def sub(row, k):
    return [r for r in row.get(k) or [] if isinstance(r, dict)]


def first(row, rx):
    return row.get(key(row, rx))


def address(entry):
    parts = [
        first(entry, t) for t in ("number|numero", "rep|suffix", "street|voie|road")
    ]
    return " ".join(str(v) for v in parts if filled(v))


def sources_of(row, field):
    return {
        str(first(e, "source|origin"))
        for e in sub(row, field)
        if first(e, "source|origin")
    }


@lru_cache(maxsize=3)
def catalog(files):
    tables = []
    scope = []
    for sid, st in files:
        o = load(*st)
        if isinstance(o, dict) and key(o, "complete|random|continuation|selection"):
            scope.append((sid, o))
        if isinstance(o, dict) and o.get("type") == "FeatureCollection":
            continue
        for a, i, f in arrays(o):
            plots = key(a[0], r"plot|parcel|lot ")
            tables.append((bool(plots), len(a), sid, a, i, f, plots))
    if not tables:
        return
    tables.sort(key=lambda x: x[:2], reverse=True)
    if len(tables) > 1 and tables[0][:2] == tables[1][:2]:
        return
    _, n, sid, a, i, ad, pl = tables[0]
    ext = key(a[0], r"^ext|foreign")
    index = defaultdict(list)
    points = {}
    areas = {}
    headers = set()
    for j, row in enumerate(a):
        if not filled(row.get(i)):
            return
        headers.update(row)
        bid = str(row[i])
        index[bid].append(j)
        for obj in row.values():
            g = geom(obj)
            if g is None or g.is_empty:
                continue
            if g.geom_type == "Point":
                points[j] = g
            if g.geom_type.endswith("Polygon"):
                areas[j] = g
    return a, i, sid, ad, pl, ext, index, points, areas, headers, scope


@lru_cache(maxsize=3)
def measured(files, epsg):
    *_, points, areas, headers, scope = catalog(files)
    return (
        {j: project(g, 4326, epsg) for j, g in points.items()},
        {j: project(g, 4326, epsg).area for j, g in areas.items()},
    )


def solve(question, context, sources):
    files = tuple(
        (sid, stamp(p))
        for sid, p in sources.items()
        if p.suffix.lower() in (".json", ".geojson") and p.stat().st_size < 45_000_000
    )
    if not files:
        return
    bundle = catalog(files)
    if not bundle:
        return
    rows, ident, sid, ad, pl, ext, index, points, polys, headers, scope = bundle
    if not points and not polys:
        return
    q = norm(question)
    ctx = norm(context)
    asks = lambda r: yes(q, r)
    if (
        unsupported_goal(q)
        or unresolved_area(q)
        or asks(
            r"\b(?:garages?|bedrooms?|apartments?|unoccupied|fireplaces?|heating|height|capacity|residents?|built (?:before|during|after|since|in [0-9])|constructed (?:before|during|after|since|in [0-9])|stories|roof slope|elevation|flood|distance to the river|parks?|schools?|road distance|nearest road|bus stops?|units for sale|age of the building|population|offices|industrial|tallest|nearest shop|taxes)\b"
        )
    ):
        return
    if not asks(
        "active|occupancy|construction|coverage|complete|entire|sample|status"
    ) and unparsed_modifiers(
        q,
        r"buildings?",
        "register rnb id urban linked total api extract file many city object dataset full public point only polygon other nearby surrounding separate",
    ):
        return
    n = len(rows)
    guide = list(docs(sources))
    focal = next(iter(points.values()), next(iter(polys.values()), None)).centroid
    epsg = metric(focal.x, focal.y, question, context, *[v for k, v in guide])
    xy, area = measured(files, epsg)
    units = f"EPSG:{epsg}"

    def find(t):
        return sorted(
            (bid for bid in index if has(t, norm(bid)) and len(bid) > 2),
            key=lambda x: t.index(norm(x)),
        )

    ids = find(q) or find(ctx)

    def name(j):
        return str(rows[j][ident])

    def ref(ix, field, fact):
        k = (
            "objects 0–" + str(n - 1)
            if ix is None
            else f"object {ix} ({ident}={name(ix)})"
        )
        return sid, k + " / " + field, fact

    def evidence(term):
        return cite(guide, term)

    out = Result()
    wants_plot = asks(r"parcel|plot|cadastr")
    wants_shape = asks(
        r"polygon|footprint|geometr|outline|shape|point only|hectare|surface area"
    )
    wants_addr = asks(r"add?res|street|postal|postcode|zip code")
    wants_ext = asks(r"external|reference|source id|version|linked id")
    if scope and asks(
        r"complete|representative|whole |entire |sample|acquir|coverage of|every building|selection|all buildings in"
    ):
        for meta_sid, m in scope:
            fields = {
                k: v
                for k, v in m.items()
                if yes(
                    norm(k),
                    "complete|random|selection|continuation|acquir|filter|total|page|count",
                )
            }
            if not fields:
                continue
            caveat = (
                " City-wide estimates are unsupported by this extract."
                if first(m, "complete") is False or first(m, "random") is False
                else ""
            )
            out.add(
                f"The supplied file contains {n} buildings. {text(fields)[:650]}.{caveat}",
                (meta_sid, "collection metadata", text(fields)),
                ref(None, ident, f"{n} records"),
            )
        if (
            not ids
            and out.lines
            and not asks("area|average|share|percent|mean|sum|total number")
        ):
            return out.done()
    if asks(r"\bactive\b") and key(headers, "active"):
        f = key(headers, "active")
        freq = Counter(str(v.get(f)) for v in rows)
        proof = evidence(r"\bactive\b|is_active|status")
        msg = (
            f"{f} in the supplied register has "
            + ", ".join(f"{v} = {k} buildings" for v, k in freq.items())
            + ". A register flag alone cannot establish physical occupancy or condition."
        )
        if proof:
            msg += " " + proof[2]
        if asks(r"which|how many|count|list"):
            expected = not asks(r"not active|inactive|marked false")
            hits = [
                name(j)
                for j, v in enumerate(rows)
                if str(v.get(f)).lower() == str(expected).lower()
            ]
            msg += f" {len(hits)} with {f}={expected}. " + ", ".join(hits[:18]) + "."
        out.add(msg, ref(None, f, str(freq)), proof)
        if not ids:
            return out.done()
    if not ids and asks(
        r"\b(?:building|building id|identifier|building number) [a-z]*\d{3,}"
    ):
        return
    if ids:
        if any(len(index[k]) != 1 for k in ids):
            return
        ix = [index[k][0] for k in ids]
        j = ix[0]
        row = rows[j]
        bid = ids[0]
        addr = sub(row, ad)
        plots = sub(row, pl)
        ex = sub(row, ext)
        if asks(r"join|flatten|explode|cartesian|cross product|fan out") and ad and ext:
            m = len(addr)
            k = len(ex)
            if asks("left join"):
                v = max(1, m) * max(1, k)
            else:
                v = m * k
            out.add(
                f"{bid} links to {m} addresses and {k} external identifiers. Joining both lists on the building key yields {v} rows for {int(v > 0)} distinct building key. Count distinct {ident} to avoid duplication.",
                ref(j, ad + " and " + ext, f"{m} and {k} entries"),
            )
            return out.done()
        if j in xy and asks(
            r"distance|near|within|apart|closest|gap|radius|far |metres away|meters away"
        ):
            linked = sorted(
                (g.distance(xy[j]), k)
                for k, g in xy.items()
                if k != j and (len(ix) == 1 or k in ix)
            )
            r = radius(question) or radius(context)
            if r is not None:
                linked = [v for v in linked if v[0] <= r]
            nearest = asks("nearest|closest") and r is None
            if nearest and linked:
                linked = [a for a in linked if abs(a[0] - linked[0][0]) < 0.000001]
            if r or nearest or len(ix) > 1:
                summary = ", ".join(f"{name(k)} at {d:.2f} m" for d, k in linked[:18])
                clause = (
                    f"within {r:g} m " if r else "nearest " if nearest else "selected "
                )
                out.add(
                    f"From {bid}, {len(linked)} other {clause}building point(s) in {units}. {summary}.",
                    ref(
                        None,
                        "point geometries",
                        f"Distances from {bid}, excluding itself. " + summary,
                    ),
                )
                if not wants_plot:
                    return out.done()
        for j in ix[:6]:
            row = rows[j]
            bid = name(j)
            a = sub(row, ad)
            ex = sub(row, ext)
            plots = sub(row, pl)
            if wants_plot and pl:
                ratios = {
                    str(first(p, "(^| )id$|parcel|plot")): numeric(
                        first(p, "cover|ratio|fraction")
                    )
                    for p in plots
                }
                valid = {k: v for k, v in ratios.items() if v is not None}
                body = f"{bid} has {len(plots)} parcel links."
                if valid:
                    high = max(valid, key=valid.get)
                    body += f" Largest fraction on {high}, {valid[high]:.8g} ({100 * valid[high]:.2f}%)."
                    if len(valid) == len(plots):
                        total = sum(valid.values())
                        body += f" Sum {total:.8g} ({100 * total:.2f}%)."
                        if j in area and total <= 1.0000001:
                            body += f" Footprint {area[j]:.2f} m² in {units}, leaving {max(0, 1 - total) * 100:.2f}% or {max(0, 1 - total) * area[j]:.2f} m² uncovered."
                    relevant = [k for k in valid if has(q, norm(k))] or [high]
                    if asks(r"built|percent|fraction|proportion|share|coverage|ratio"):
                        for k in relevant[:3]:
                            p = next(
                                p
                                for p in plots
                                if str(first(p, "(^| )id$|parcel|plot")) == k
                            )
                            land_area = numeric(first(p, "area|surface|contenance"))
                            body += f" Parcel {k} covers {100 * valid[k]:.2f}% of the building."
                            if land_area and j in area:
                                body += f" The building covers {100 * valid[k] * area[j] / land_area:.2f}% of the parcel."
                            elif not land_area:
                                body += " The parcel area needed for the inverse percentage is absent."
                out.add(
                    body,
                    ref(j, pl, text(plots)[:1050]),
                    evidence("cover[_ ]?ratio|parcel|plot"),
                )
            if wants_addr:
                rendered = "; ".join(f"{address(e)} ({text(e)})" for e in a)
                out.add(
                    f"{bid} has {len(a)} linked addresses. {rendered[:950]}",
                    ref(j, ad, rendered or "Empty list"),
                )
            if ext and (
                wants_ext or asks("creat|timestamp|date|built in|construction|source")
            ):
                hits = [e for e in ex if has(q, norm(first(e, "source")))] or ex
                detail = "; ".join(text(e) for e in hits)
                suffix = (
                    " The timestamp describes the linked record and cannot date construction."
                    if asks("creat|timestamp|date|construction")
                    else ""
                )
                out.add(
                    f"{bid} has {len(ex)} external links. {detail[:900]}.{suffix}",
                    ref(j, ext, detail or "Empty list"),
                    evidence("external[_ ]id|created_at"),
                )
            if j in points and asks(
                r"longitude|latitude|web map|coordinates|where|pin|lat lon|map link"
            ):
                pt = points[j]
                out.add(
                    f"{bid} is at longitude {pt.x:.7f}, latitude {pt.y:.7f}. Map display order (latitude, longitude) is {pt.y:.7f}, {pt.x:.7f}.",
                    ref(j, "point", pt.wkt),
                )
            if wants_shape and not wants_plot:
                desc = (
                    f"{area[j]:.2f} m² in {units}"
                    if j in area
                    else "no polygon area available"
                )
                out.add(f"{bid} has {desc}.", ref(j, "footprint geometry", desc))
            for col, val in row.items():
                if (
                    has(q, norm(col))
                    and isinstance(val, (int, str, float, bool))
                    and len(text(val)) < 128
                ):
                    out.add(f"{bid} {col} = {text(val)}.", ref(j, col, text(val)))
        return out.done()
    if ext and (wants_ext or asks("but no|without")):
        roles = [sources_of(r, ext) for r in rows]
        mentioned = sorted(
            (q.replace(" ", "").index(norm(v).replace(" ", "")), v)
            for v in set().union(*roles)
            if norm(v).replace(" ", "") in q.replace(" ", "")
        )
        if mentioned:
            labels = [v for _, v in mentioned]
            negative = asks(r"without|but no|missing|lack")
            match = [
                name(j)
                for j, t in enumerate(roles)
                if set(labels[:-1]) <= t and (labels[-1] in t) != negative
            ]
            body = (
                f"{len(match)} buildings have "
                + (
                    " and ".join(labels[:-1]) + " without " + labels[-1]
                    if negative
                    else " and ".join(labels)
                )
                + ". "
                + ", ".join(match[:40])
            )
            out.add(body, ref(None, ext, body))
            return out.done()
    addresses = [(j, e) for j, r in enumerate(rows) for e in sub(r, ad)]
    linked = [
        (j, e)
        for j, e in addresses
        if has(q, norm(address(e)))
        or (len(str(e.get("id", ""))) > 4 and has(q, norm(e.get("id"))))
    ]
    if linked and not wants_shape and not wants_plot:
        keys = sorted({name(j) for j, e in linked})
        out.add(
            f"These address links resolve to {len(keys)} distinct building IDs. "
            + ", ".join(keys)
            + ".",
            *[ref(j, ad, text(e)) for j, e in linked[:24]],
        )
        for j, e in linked[:9]:
            out.add(f"{address(e)} → {name(j)}, {text(e)[:180]}.")
        return out.done()
    address_scope = None
    streets = sorted(
        {
            v
            for j, e in addresses
            if isinstance(v := first(e, "street|voie|road"), str)
            and len(v) > 2
            and has(q, norm(v))
        }
    )
    if len(streets) > 1:
        return
    if streets:
        address_scope = {
            j for j, e in addresses if first(e, "street|voie|road") == streets[0]
        }
    elif asks(
        r"\b(?:on|along|in) [a-z]{3,} (?:lane|street|road|plaza|row|avenue|boulevard)\b"
    ) and not asks("all streets|the street"):
        return
    if asks(r"zip|postal|postcode|insee"):
        counts = Counter(str(first(e, "zip|postal|postcode")) for j, e in addresses)
        cities = Counter(str(first(e, "insee|municipality")) for j, e in addresses)
        body = (
            "Address-link counts by postal code "
            + text({k: v for k, v in counts.items() if filled(k)})
            + "."
        )
        missing = counts["None"]
        if missing:
            body += f" Postal code missing on {missing} links."
        if set(cities) - {"None"}:
            body += (
                " Municipality codes "
                + text({k: v for k, v in cities.items() if filled(k)})
                + "."
            )
        m = re.search(
            r"(?:zip(?: code)?|postal code|postcode|insee(?: code)?)\s*(\d+)\b", q
        )
        if m:
            term = "insee" if asks("insee") else "zip|postal|postcode"
            chosen = [name(j) for j, e in addresses if str(first(e, term)) == m[1]]
            body += (
                f" {m[1]} matches {len(chosen)} links on {len(set(chosen))} buildings."
            )
        out.add(body, ref(None, ad, body))
        return out.done()
    if wants_plot and wants_addr and pl:
        m = re.search(
            r"(?:over|above|more than|greater than|>)\s*([\d ,]+(?:\.\d+)?)\s*m",
            question,
            re.I,
        )
        threshold = float(re.sub("[ ,]", "", m[1])) if m else 0

        def amount(rx):
            t = re.search(
                r"(\d+|one|two|three|four|five)\s+(?:or more |linked |distinct |different )?(?:"
                + rx
                + ")",
                q,
            )
            if not t:
                return 0
            return (
                int(t[1])
                if t[1].isdigit()
                else "zero one two three four five".split().index(t[1])
            )

        a = amount("address")
        b = amount("parcel|plot")
        if a or b or threshold:
            found = [
                f"{name(j)} ({v:.2f} m², {len(sub(rows[j], ad))} addresses, {len(sub(rows[j], pl))} parcels)"
                for j, v in area.items()
                if v > threshold
                and len(sub(rows[j], ad)) >= a
                and len(sub(rows[j], pl)) >= b
            ]
            body = (
                f"{len(found)} buildings above {threshold:g} m² with at least {a} addresses and {b} parcel links. "
                + ", ".join(found[:12])
            )
            out.add(
                body, ref(None, f"{ad}, {pl}, projected footprints in {units}", body)
            )
            return out.done()
    if not wants_shape and pl and wants_plot and not wants_addr:
        test = comparison(question)
        if test and not test[3]:
            pred, sign, threshold, u = test
            subset = [
                name(j) for j, r in enumerate(rows) if pred(len(sub(r, pl)), threshold)
            ]
            msg = (
                f"{len(subset)} of {n} buildings ({100 * len(subset) / n:.2f}%) have parcel link count {sign} {threshold:g}. "
                + ", ".join(subset[:20])
            )
            out.add(msg, ref(None, pl, msg))
            return out.done()
    if wants_shape:
        selected = set(range(n)) if address_scope is None else address_scope
        if address_scope is not None:
            area = {j: v for j, v in area.items() if j in selected}
            n = len(selected)
            if not n:
                return
            out.add(
                f"For {streets[0]} only.",
                ref(None, ad, f"{n} buildings on {streets[0]}"),
            )
        test = comparison(question)
        if test and test[3] in ("m2", "m²", "m", ""):
            pred, sign, threshold, u = test
            if u == "m" and not asks(r"area|square|footprint"):
                return
            subset = [j for j, v in area.items() if pred(v, threshold)]
            msg = (
                f"{len(subset)} of {n} buildings ({100 * len(subset) / n:.2f}%) have footprint area {sign} {threshold:g} m² in {units}, with {n - len(area)} missing outlines. "
                + ", ".join(name(j) for j in subset[:15])
            )
            out.add(msg, ref(None, "footprint areas", msg))
            return out.done()
        non = [name(k) for k in sorted(selected) if k not in area]
        body = f"{len(area)}/{n} buildings ({100 * len(area) / n:.2f}%) have polygon outlines. {len(non)} lack them ({100 * len(non) / n:.2f}%)."
        if non:
            body += " " + ", ".join(non[:20]) + "."
        if area and asks(
            "total|largest|smallest|biggest|average|mean|area|hectare|widest|maximum|sum|m2|highest"
        ):
            total = sum(area.values())
            lo = min(area, key=area.get)
            hi = max(area, key=area.get)
            body += f" Using {units} and excluding absent outlines, the sum is {total:.2f} m² ({total / 1e4:.4f} ha), mean {total / len(area):.2f} m². Largest {name(hi)} at {area[hi]:.2f} m². Smallest {name(lo)} at {area[lo]:.2f} m²."
        out.add(body, ref(None, ident + " and footprint geometries", body))
    elif wants_addr:
        test = comparison(question)
        if test and not test[3]:
            pred, sign, threshold, u = test
            subset = [
                name(j) for j, r in enumerate(rows) if pred(len(sub(r, ad)), threshold)
            ]
            msg = (
                f"{len(subset)} of {n} buildings ({100 * len(subset) / n:.2f}%) have address link count {sign} {threshold:g}. "
                + ", ".join(subset[:20])
            )
            out.add(msg, ref(None, ad, msg))
            return out.done()
        empty = [name(j) for j, row in enumerate(rows) if not sub(row, ad)]
        count = len({str(e.get("id")) for j, e in addresses if e.get("id")})
        body = (
            f"{len(addresses)} address links ({count} distinct address IDs) for {n} buildings. {len(empty)} have no address links. "
            + ", ".join(empty[:20])
        )
        out.add(body, ref(None, ad, body))
    elif asks("duplicate|building|identifier|records|distinct|repeat|objects|entries"):
        if (
            not wants_ext
            and not wants_plot
            and asks("total|count|many|number|repeat|distinct|duplicate|unique")
        ):
            if asks(
                r"\b(?:with|without|except|excluding|before|after|under|over|within|less than|more than|higher than|greater than|at least|below|above|which have|that have|whose|where)\b|\d{2,}"
            ):
                return
            body = f"{n} building records, {len(index)} distinct {ident} values and {n - len(index)} repeated rows by identifier."
            out.add(body, ref(None, ident, body))
    return out.done()
