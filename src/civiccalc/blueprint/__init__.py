# SPDX-License-Identifier: Apache-2.0
"""Building audit from STEP spaces, quantity assignments, placements, and a companion dictionary."""

import re
from collections import Counter, defaultdict
from functools import lru_cache

from .step import load


def match(sources):
    return sum(p.suffix.casefold() == ".ifc" for p in sources.values()) == 1


def plain(s):
    return " ".join(re.findall(r"\w+", str(s).casefold().replace("_", " ")))


def present(s, text):
    return bool(s and " " + plain(s) + " " in " " + plain(text) + " ")


def clean(s):
    return " ".join(str(s).replace("|", "/").split())


def fmt(x):
    return f"{x:.4f}".rstrip("0").rstrip(".")


def ids(it):
    vals = sorted(set(it))
    return ", ".join(f"#{i}" for i in vals[:14]) + (
        f" and {len(vals) - 14} more" if len(vals) > 14 else ""
    )


def tally(values):
    return ", ".join(f"{k} ({v})" for k, v in Counter(values).most_common(16))


@lru_cache(2)
def notes(path, st):
    import openpyxl

    w = openpyxl.load_workbook(path, read_only=True, data_only=True)
    index = []
    try:
        for sheet in w:
            for n, row in enumerate(
                sheet.iter_rows(values_only=True, max_row=850, max_col=44), 1
            ):
                line = ", ".join(clean(v) for v in row if v is not None and clean(v))
                if line:
                    index.append((sheet.title, n, line))
    finally:
        w.close()
    return index


@lru_cache(2)
def mapping(f):
    storeys = set(f.labels["BUILDINGSTOREY"])
    rooms = set(f.labels["SPACE"])
    level = {}
    details = defaultdict(dict)
    links = defaultdict(dict)
    quantities = defaultdict(dict)
    for label in ["RELAGGREGATES", "RELCONTAINEDINSPATIALSTRUCTURE"]:
        for rid in f.labels[label]:
            a = f[rid]
            parent, children = (
                (a[4], a[5]) if label == "RELAGGREGATES" else (a[5], a[4])
            )
            if parent in storeys:
                for x in rooms.intersection(children):
                    if x in level and level[x][0] != parent:
                        raise ValueError("ambiguous membership")
                    level[x] = (parent, rid)
    for rid in f.labels["RELDEFINESBYPROPERTIES"]:
        args = f[rid]
        targets = rooms.intersection(args[4])
        if not targets:
            continue
        for ref in args[5] if isinstance(args[5], list) else [args[5]]:
            if f.type(ref) not in ("PROPERTYSET", "ELEMENTQUANTITY"):
                continue
            for prop in f[ref][-1]:
                typ = f.type(prop)
                if typ not in ("PROPERTYSINGLEVALUE", "QUANTITYAREA"):
                    continue
                attr = f[prop]
                for x in targets:
                    if typ == "QUANTITYAREA":
                        quantities[str(attr[0])][x] = (attr[3], prop)
                    else:
                        key = str(f[ref][2]) + "." + str(attr[0])
                        details[key][x] = attr[2]
                        links[key][x] = (rid, prop)
    return level, details, links, quantities


def solve(question, context, sources):
    if not match(sources):
        return
    sid, p = next((k, p) for k, p in sources.items() if p.suffix.lower() == ".ifc")
    f = load(p, p.stat().st_mtime_ns)
    spaces = f.labels["SPACE"]
    levels = f.labels["BUILDINGSTOREY"]
    if not spaces:
        return
    level, props, links, qty = mapping(f)
    q = question.casefold()

    def asks(pattern):
        return re.search(pattern, q)

    def find(kind):
        return [
            k
            for k in kind
            if ("#" + str(k) in q and re.search("#" + str(k) + r"\b", q))
            or (len(f.label(k)) > 1 and present(f.label(k), q))
        ]

    rooms = find(spaces)
    storeys = find(levels)
    flat = re.search(
        r"\b(?:flat|apartment|dwelling|unit|wohnung)\s*(?:no\.?|number|id|#)?\s*[\x22‘’“”\x27]?(\d+)\b",
        q,
    )
    loc = lambda k: f.label(level[k][0]) if k in level else "unassigned"

    def feature(query, condition):
        scores = []
        for name, values in props.items():
            attr = name.rsplit(".", 1)[-1]
            frac = sum(bool(condition(str(v))) for v in values.values()) / len(spaces)
            hit = bool(re.search(query, attr, re.I))
            if hit or frac > 0.6:
                weight = (
                    4 * hit
                    + frac
                    + int(present(attr, q))
                    + int("pset_spacecommon" not in name.lower())
                )
                scores.append((weight, name))
        return max(scores, default=(0, None))[1]

    area = feature(
        "area|fläche|flaeche|superficie", lambda s: re.fullmatch(r"[0-9]+[.,][0-9]+", s)
    )
    apartment = feature("wohnung|apartment|flat|dwelling", str.isdigit)
    category = feature("categor|kategor|nutzung|function", lambda s: False)
    heated = feature("heated|heiz|warm|climatis", lambda s: s in ("T", "F"))
    resp = []
    evidence = []
    partial = False

    def emit(text, where, src=sid):
        if text:
            resp.append(clean(text))
            evidence.append((src, clean(where)[:1350], clean(text)[:1700]))

    scale = f.scale.get("LENGTHUNIT")
    if asks(r"\b(schema|unit[s]?|millimet\w+|ifcsiunit)\b") and not flat and f.units:
        m = re.search(rb"FILE_SCHEMA\s*\(\s*\(\s*'([^']+)", f.buffer[:15000], re.I)
        info = (m[1].decode() + ". ") if m else ""
        info += (
            ", ".join(
                k.lower().replace("unit", "") + " in " + x.replace("_", " ")
                for _, k, x in f.units
            )
            + "."
        )
        if scale:
            info += f" Multiply lengths by {scale:g} for m and projected coordinate areas by {scale * scale:g} for m²."
        emit(info, "FILE_SCHEMA and assigned SI units " + ids(i for i, _, _ in f.units))
    if (
        asks("phase|as.built|renovat|built state|design stage|survey")
        and f.labels["PROJECT"]
    ):
        proj = f.labels["PROJECT"][0]
        phase = f[proj][6]
        detail = f"Project {f.label(proj)} lists phase {phase or 'unspecified'}."
        for name, values in props.items():
            if re.search("phase|renovat", name, re.I):
                detail += f" {name}: {tally(values.values())}."
        detail += " An export label alone cannot establish current site conditions. Verify the revision against field records."
        emit(detail, f"IfcProject #{proj} Phase and space property assignments")
    if asks(
        r"kwh|heating demand|energy use|consumption|heated|unheated|conditioning|boole"
    ):
        if heated:
            data = props[heated]
            counts = Counter(str(data.get(i)) for i in spaces)
            t = counts["T"] + counts["True"]
            b = counts["F"] + counts["False"]
            body = f"{heated} on {len(spaces)} rooms has {t} true, {b} false and {len(spaces) - t - b} other or unrecorded."
            if asks("kwh|demand|energy use|consumption"):
                body += " A design flag has no duration or load. Annual kWh requires metering or an energy balance with weather, occupancy, fabric losses and system efficiency."
            emit(
                body,
                "IfcSpace property links " + ids(x[1] for x in links[heated].values()),
            )
    if flat:
        if not apartment:
            return
        rooms = [
            x
            for x in spaces
            if str(props[apartment].get(x, "")).lstrip("0") == flat[1].lstrip("0")
        ]
        if rooms:
            emit(
                f"{apartment} = {flat[1]} includes {len(rooms)} spaces: "
                + ", ".join(f.label(x) for x in rooms)
                + ". Membership follows the attribute even if a room name uses another prefix.",
                ids(rooms) + " via " + ids(links[apartment][x][1] for x in rooms),
            )
        else:
            return
    if (
        not flat
        and asks(
            r"\b(?:flats|apartments|dwellings|flat numbers|flat labels|flat ids|apartment numbers)\b"
        )
        and apartment
    ):
        vals = [str(props[apartment].get(x, "")) for x in spaces]
        counts = Counter(v for v in vals if v.isdigit())
        emit(
            f"{len(counts)} different numeric dwelling labels on {sum(counts.values())} spaces. Counts by {apartment}: {tally(v for v in vals if v.isdigit())}. {len(vals) - sum(counts.values())} others lack a numeric label.",
            ids(r[1] for r in links[apartment].values()),
        )

    def area_sum(scope, title):
        if not area:
            return
        valid = {}
        bad = []
        for i in scope:
            text = str(props[area].get(i, "")).strip()
            if re.fullmatch(r"\d+(?:[.,]\d+)?", text):
                valid[i] = float(text.replace(",", "."))
            else:
                bad.append(i)
        if not valid:
            return
        total = sum(valid.values())
        msg = f"{title} has {len(scope)} spaces. The {len(valid)} numeric {area} labels sum to {total:.2f} m²."
        if bad:
            msg += (
                " This subtotal excludes "
                + ", ".join(
                    f"{f.label(i)} ({props[area].get(i, 'missing')})" for i in bad[:8]
                )
                + ". A complete total cannot be certified."
            )
        if asks("average|mean"):
            msg += f" Mean of valid entries {total / len(valid):.2f} m²."
        emit(
            msg,
            ids(scope)
            + " property references "
            + ids(links[area][i][1] for i in valid),
        )
        return total

    if flat:
        area_sum(rooms, "Dwelling " + flat[1])
    if (
        not rooms
        and asks(
            "storey|stor[yi]es|floor[s ]|level|how many spaces|ifcspace entities|count of spaces"
        )
        and levels
    ):
        populations = {
            s: [i for i in spaces if level.get(i, (0,))[0] == s] for s in levels
        }
        msg = f"{len(spaces)} IfcSpace records and {len(levels)} storeys. {sum(bool(a) for a in populations.values())} storeys have spaces. "
        msg += (
            ", ".join(f"{f.label(i)} ({len(populations[i])})" for i in levels[:24])
            + "."
        )
        if len(level) != len(spaces):
            msg += f" {len(spaces) - len(level)} spaces have no direct storey link."
        emit(
            msg,
            "IfcBuildingStorey "
            + ids(levels)
            + " and membership "
            + ids(j for _, j in level.values()),
        )
        if storeys and asks(r"area|difference|total|label|net|sum|larger|bigger"):
            results = [
                (f.label(i), area_sum(populations[i], f.label(i))) for i in storeys
            ]
            if len(results) == 2 and all(v is not None for k, v in results):
                (a, x), (b, y) = results
                resp.append(f"{a} minus {b} is {x - y:.2f} m² on numeric labels only.")
    if (asks(r"categor|room type|space use|classification") or flat) and category:
        target = rooms or spaces
        counts = Counter(str(props[category].get(i, "unspecified")) for i in target)
        emit(
            f"{len(counts)} distinct {category} values across {len(target)} spaces: "
            + tally(str(props[category].get(i, "unspecified")) for i in target)
            + ".",
            "IfcSpace "
            + ids(target)
            + " assignments "
            + ids(v[1] for v in links[category].values()),
        )
    mentioned = [
        k for k in props if len(k.split(".")[-1]) > 2 and present(k.split(".")[-1], q)
    ]
    if (
        asks(
            r"netfloor|net floor|quantity set|quantityarea|areameasure|qto_|machine.readable|typed|net area"
        )
        or mentioned
    ):
        net = [k for k in qty if re.sub(r"[^a-z]", "", k.lower()) == "netfloorarea"]
        if net:
            for k in net:
                items = [v for i, v in qty[k].items() if not rooms or i in rooms]
                if items:
                    factor = f.scale.get("AREAUNIT")
                    msg = f"{len(items)} linked IfcQuantityArea records called {k}."
                    if factor:
                        msg += f" Sum using project area units: {sum(v for v, _ in items) * factor:.2f} m²."
                    emit(msg, "IfcQuantityArea " + ids(ref for _, ref in items))
        elif area and asks("area|quantity|typed"):
            sample = next(iter(props[area].values()))
            emit(
                f"No linked IfcQuantityArea named NetFloorArea. {area} is a separate property on {len(props[area])} spaces with sample value {sample!r}. Validate its unit and completeness before converting it to an area measure.",
                ids(j[1] for j in links[area].values()),
            )
    if not rooms and not storeys and asks("total|sum|combined") and asks("area|m²"):
        area_sum(spaces, "The model")
    if not rooms and asks(
        "security|access|placeholder|unassigned|unknown|default|blank|missing value|missing label"
    ):
        quoted = re.findall(r'["“‘\x27]([^"”’\x27]{2,55})["”’\x27]', question)
        for name, values in props.items():
            if (
                name in mentioned
                or re.search("security|sicherheit|access|zugang", name, re.I)
                or set(map(str, values.values())) & set(quoted)
            ):
                emit(
                    f"{name}: {tally(values.values())}. {len(spaces) - len(values)} missing links. Repeated placeholders do not verify access permissions.",
                    ids(j[1] for j in links[name].values()),
                )
    if (
        rooms
        and not flat
        and not mentioned
        and asks(
            r"occupant|capacity|people|temperature|staff|insurance|price of|market value|furniture|seating|pollution|paint colour|paint color"
        )
    ):
        return
    geos = {}
    if rooms and len(rooms) <= 6 and not flat:
        for i in rooms:
            roles = list(dict.fromkeys(mentioned + [area, category, apartment, heated]))
            fields = [k for k in roles if k and i in props[k]]
            record = (
                f"{f.label(i)} (#{i}) is on {loc(i)}. "
                + ", ".join(f"{k} = {props[k][i]}" for k in fields[:10])
                + "."
            )
            emit(record, ids([i] + [links[k][i][1] for k in fields]))
            if asks(
                "footprint|area|charge|cost|budget|price|along|touch|z |z-|elevation|vertical|geometr|height|extent|coordinate|bound|dimension|overlap|adjacen|shared|repair|replac|fix|polygon|floor|m²"
            ):
                try:
                    g = f.geometry(i)
                except (ValueError, KeyError, IndexError, TypeError, ArithmeticError):
                    g = None
                if not g:
                    if asks(
                        "footprint|geometry|charge|touch|elevation|vertical|height|bound|overlap|adjacent"
                    ):
                        partial = True
                    continue
                geos[i] = g
                shape, lo, hi, refs = g
                x, y, X, Y = shape.bounds
                body = f"{f.label(i)} projects to {shape.area:.2f} m². X {fmt(x)} to {fmt(X)} m, Y {fmt(y)} to {fmt(Y)} m, Z {fmt(lo)} to {fmt(hi)} m (span {fmt(hi - lo)} m). Its {fmt(X - x)} × {fmt(Y - y)} m bounding rectangle covers {(X - x) * (Y - y):.2f} m²."
                if i in level and scale:
                    z = f[level[i][0]][-1]
                    if isinstance(z, float):
                        body += f" Storey elevation {z * scale:g} m. The geometry starts {lo - z * scale:+.3f} m from it."
                label = str(props.get(area, {}).get(i, ""))
                if re.fullmatch(r"\d+(?:[.,]\d+)?", label):
                    body += f" Projection minus reported area is {shape.area - float(label.replace(',', '.')):+.2f} m²."
                elif label:
                    body += " The area label is nonnumeric. Confirm against the schedule before replacing a label with a geometric measurement."
                prices = re.findall(
                    r"(?:[$€£]|\b(?:USD|EUR|GBP|MKD|R))\s*([\d,]+(?:\.\d+)?)",
                    question,
                    re.I,
                )
                if prices and asks("per|rate|charge|cost"):
                    nums = [float(v.replace(",", "")) for v in prices]
                    rate = min(nums)
                    body += f" At {rate:g} per m² the projected area costs {rate * shape.area:.2f}."
                    if len(nums) == 2:
                        body += (
                            f" Budget less cost: {max(nums) - rate * shape.area:+.2f}."
                        )
                emit(body, f"#{i} Body geometry " + ids(refs) + " and placement")
        if len(geos) == 2:
            a, b = geos
            u, v = geos[a][0], geos[b][0]
            emit(
                f"Horizontal overlap {u.intersection(v).area:.4f} m², common boundary {u.boundary.intersection(v.boundary).length:.4f} m, gap {u.distance(v):.4f} m. The footprints "
                + ("touch." if u.touches(v) else "do not touch at the boundary only."),
                ids([a, b]) + " projected boundaries",
            )
    if asks(
        "requirement|workbook|sheet|exchange|attribute|deliver|mapping|dictionary|specification|template|match|property set|netfloorarea|security"
    ):
        for key, pth in sources.items():
            if pth.suffix.lower() != ".xlsx":
                continue
            terms = set(re.findall(r"[a-z0-9_]{4,}", q)) - {
                "which",
                "what",
                "with",
                "this",
                "from",
                "that",
                "workbook",
                "sheet",
                "model",
                "have",
                "into",
                "each",
                "both",
                "does",
                "using",
                "were",
                "would",
                "only",
                "their",
                "field",
                "value",
                "also",
                "area",
                "should",
            }
            terms.update(str(k.split(".")[-1]).lower() for k in mentioned)
            if area and asks("area|label"):
                terms.add(area.split(".")[-1].lower())
            ranked = []
            for sheet, n, body in notes(pth, pth.stat().st_mtime_ns):
                hits = [v for v in terms if v in body.lower()]
                score = sum(min(16, len(v)) for v in hits)
                if score >= 8:
                    ranked.append((score, sheet, n, body))
            for _, sheet, n, body in sorted(ranked, reverse=True)[:2]:
                emit(
                    f"{sheet} row {n} specifies {body[:350]}.", f"{sheet} row {n}", key
                )
    if not resp:
        return
    text = " ".join(resp)
    if len(text) > 3900:
        partial = True
    return text[:3900], evidence[:50], "partial" if partial else "full"
