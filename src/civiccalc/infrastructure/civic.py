# SPDX-License-Identifier: Apache-2.0
"""Read-only city projection analysis, including crosswalk multiplicities and roof geometry."""

import json
import math
import re
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from functools import lru_cache
from statistics import fmean

from .core import Summary, fold, number, pct, power, pretty, surface


def connect(p):
    db = sqlite3.connect(p.resolve().as_uri() + "?immutable=1&mode=ro", uri=True)
    db.execute("PRAGMA trusted_schema=OFF")
    db.execute("PRAGMA query_only=ON")
    return db


@lru_cache(3)
def load(path, modified):
    with closing(connect(path)) as db:
        schema = set(
            r[0]
            for r in db.execute("select name from sqlite_master where type='table'")
        )
        if not {"projection_metadata", "nodes", "edges"} <= schema:
            return
        rows = {}
        labels = defaultdict(list)
        names = {}
        addr = defaultdict(list)
        for (
            key,
            code,
            l,
            p,
        ) in db.execute("""SELECT node_id,original_id,labels_json,properties_json FROM nodes
            WHERE lower(labels_json) LIKE '%osm%' OR lower(labels_json) LIKE '%"building"%' OR lower(labels_json) LIKE '%"dataset"%' """):
            props = json.loads(p or "{}") or {}
            rows[key] = props
            names[key] = str(code)
            for name in json.loads(l):
                labels[name].append(key)
                if name == "Building":
                    a = field(props, "address")
                    if a and len(str(props[a])) > 4:
                        addr[fold(props[a])].append(key)
        if not labels["Building"]:
            return
        incoming = defaultdict(set)
        outgoing = defaultdict(list)
        for a, b, details in db.execute(
            "SELECT start_node_id,end_node_id,properties_json FROM edges WHERE relationship_type='ENRICHED_BY'"
        ):
            incoming[b].add(a)
            outgoing[a].append((b, json.loads(details or "{}") or {}))
        info = dict(db.execute("SELECT key, value_json FROM projection_metadata"))
    return rows, labels, names, addr, incoming, outgoing, info


FIELD = {
    "address": r"address|street|osoite|adress|katuosoite|anschrift",
    "completion": r"year.of.construction|yearbuilt|constructionyear|complet|built|valmist|baujahr|fertig",
    "height": r"measured.?height|height|korkeus|hoehe|hohe|hauteur",
    "ground": r"ground|terrain|maanpinta|gelande",
    "storeys": r"storey|kerro|levels|floor|geschoss|etage",
}


def field(d, k, osm=False):
    keys = [
        s
        for s, v in d.items()
        if v is not None
        and v != ""
        and s.lower().startswith("osm_") == osm
        and re.search(FIELD[k], fold(s))
    ]
    if k in ("height", "ground", "storeys"):
        keys = [
            s
            for s in keys
            if number(d[s]) is not None and (k != "storeys" or 0 <= number(d[s]) < 500)
        ]
    if keys:
        return min(
            keys,
            key=lambda s: (
                bool(
                    re.search(r"ground|terrain|unit|area|roof|below|basement", s, re.I)
                ),
                "measured" not in s.lower(),
                len(s),
            ),
        )


def tags(d):
    z = d.get("other_tags", {})
    if isinstance(z, str):
        try:
            z = json.loads(z)
        except ValueError:
            z = {}
    return {
        **{
            k[4:]: v
            for k, v in d.items()
            if k.startswith("osm_") and v not in [None, ""]
        },
        **(z if isinstance(z, dict) else {}),
    }


def bbox(d):
    x = d.get("bbox") or [
        d.get("bbox_" + k) for k in ("min_x", "min_y", "max_x", "max_y")
    ]
    if isinstance(x, list) and len(x) == 4 and all(number(v) is not None for v in x):
        return tuple(map(float, x))


def center(d):
    if number(d.get("center_x")) is not None and number(d.get("center_y")) is not None:
        return (float(d["center_x"]), float(d["center_y"]))


def records(path, mtime, node):
    roofs = defaultdict(list)
    with closing(connect(path)) as db:
        # Organize all rings by their polygon before computing an area.
        for surf, props, polygon, rel, points in db.execute(
            """
        SELECT s.original_id,s.properties_json,c.start_node_id,c.relationship_type,v.properties_json
        FROM edges a JOIN nodes s ON s.node_id=a.end_node_id
        JOIN edges b ON b.start_node_id=s.node_id JOIN edges c ON c.start_node_id=b.end_node_id
        JOIN nodes v ON v.node_id=c.end_node_id
        WHERE a.start_node_id=? AND a.relationship_type='HAS_BOUNDARY' AND b.relationship_type='HAS_POLYGON'
        AND c.relationship_type IN ('HAS_EXTERIOR_RING','HAS_INTERIOR_RING')""",
            (node,),
        ):
            d = json.loads(props or "{}")
            if "roof" not in str(d.get("surface_type")).lower():
                continue
            xyz = json.loads(points)["pos_list"]
            vals = [float(v) for v in xyz.split()] if isinstance(xyz, str) else xyz
            if not vals:
                continue
            ring = (
                vals
                if isinstance(vals[0], list)
                else [vals[i : i + 3] for i in range(0, len(vals), 3)]
            )
            roofs[(surf, polygon, props)].append(("EXTERIOR" not in rel, ring))
    for (name, poly, d), loops in roofs.items():
        if sum(not k for k, _ in loops) != 1:
            continue
        face = surface([r for _, r in sorted(loops, key=lambda pair: pair[0])])
        if face:
            yield name, json.loads(d), face


def resolve(path, sid, q, context):
    mtime = path.stat().st_mtime_ns
    graph = load(path, mtime)
    if not graph:
        return
    props, groups, ids, addr, rev, links, meta = graph
    allb = groups["Building"]
    N = len(allb)
    question = q.lower()
    text = q + " " + context
    bag = fold(text)

    def has(p):
        return re.search(p, question) is not None

    out = Summary()

    def evidence(location, detail):
        out.cite(sid, location, detail)

    def val(i, k, osm=False):
        return props[i].get(field(props[i], k, osm))

    def name(i):
        return ids[i] + (" at " + str(val(i, "address")) if val(i, "address") else "")

    def census(what, claim):
        evidence("nodes.labels_json containing exact Building, " + what, claim)
        out.say(claim)

    # Original IDs and truncated UUIDs support varying field spellings. Resolve ambiguity explicitly.
    codes = {v.lower(): k for k, v in ids.items()}
    req = []
    for token in re.findall(r"[\w:/.-]+", text.lower()):
        v = token.rstrip(".:-")
        if v in codes:
            req.append(codes[v])
        elif len(v) >= 7 and any(c.isdigit() for c in v):
            match = [k for j, k in codes.items() if j.startswith(v)]
            if len(match) == 1:
                req += match
    for kind, nums in re.findall(
        r"\b(node|way|relation)s?\s*[#:]?\s*(\d+(?:(?:[\s,]+(?:and|or)?\s*)\d+)*)",
        text.lower(),
    ):
        for num in re.findall(r"\d+", nums):
            if "osm:" + kind + "/" + num in codes:
                req.append(codes["osm:" + kind + "/" + num])
    focus = next((v for v in req if v in allb), None)
    if focus is None:
        candidates = [v for v in addr if " " + v + " " in " " + bag + " "]
        if candidates:
            top = addr[max(candidates, key=len)]
            if len(top) == 1:
                focus = top[0]
    poi = list(
        dict.fromkeys(
            k
            for k in req
            if props[k].get("osm_type") or ids[k].lower().startswith("osm:")
        )
    )
    crs = ""
    for source in (
        [meta] + [props[k] for k in groups["Dataset"]] + [props[k] for k in allb[:2]]
    ):
        hit = re.search(r"epsg\D{0,18}(\d{4,5})", str(source), re.I)
        if hit:
            crs = "EPSG:" + hit[1]
            break
    if has("dataset") and has("extent|bbox|bounding"):
        if not groups["Dataset"]:
            return
        ref = bbox(props[groups["Dataset"][0]])
        boxes = {k: bbox(props[k]) for k in allb if bbox(props[k])}
        if not ref or not boxes:
            return
        x, y, X, Y = ref
        ext = [(min if j < 2 else max)(b[j] for b in boxes.values()) for j in range(4)]
        count = sum(a < x or b < y or c > X or d > Y for a, b, c, d in boxes.values())
        same = [name(k) for k, v in boxes.items() if v == ref]
        out.say(
            f"{count} of {len(boxes)} building extents fall outside the declared dataset box. The map should cover {ext} in x-min, y-min, x-max, y-max order ({crs or 'native coordinates'})"
        )
        out.say(
            f"Declared box {ref} spans {X - x:.3f} by {Y - y:.3f}"
            + (f" and is also the box of {same[0]}" if same else "")
        )
        evidence("Dataset.properties_json bbox fields", str(ref))
        evidence(
            "Building.properties_json bbox, coordinate-wise extrema",
            f"{len(boxes)} boxes, extent {ext}, {count} outside",
        )
        return out.finish()
    if (
        poi
        and focus is not None
        and has("distance|straight|how far|close|away|met(?:re|er)s? from")
    ):
        for k in [focus] + poi:
            if not center(props[k]):
                return
            evidence(
                "nodes.original_id="
                + ids[k]
                + ", properties_json.center_x and center_y",
                str(center(props[k])),
            )
        for k in poi:
            coordinate = crs or "local coordinates"
            a, b = center(props[focus]), center(props[k])
            description = "assuming metric projected coordinates"
            length = math.dist(a, b)
            if crs:
                from pyproj import CRS

                ref = CRS.from_user_input(crs)
                if ref.is_geographic:
                    length = ref.get_geod().inv(*a, *b)[2]
                    description = "ellipsoidal geodesic"
                elif ref.is_projected and ref.axis_info:
                    length *= ref.axis_info[0].unit_conversion_factor
                    description = "straight-line separation"
                else:
                    return
            out.say(
                f"{name(focus)} to {ids[k]} is {length:.2f} m between centres {a} and {b} in {coordinate} ({description}). Actual travel distance requires a route"
            )
        if crs:
            evidence("projection metadata or dataset CRS", crs)
        return out.finish()
    if focus is not None and has("roof|solar|slope|pitch|panel|tilt|photovoltaic|kwp"):
        planes = list(records(path, mtime, focus))
        if not planes:
            return
        total = sum(f.area for _, _, f in planes)
        plan = sum(f.horizontal for _, _, f in planes)
        out.say(
            f"{name(focus)} has {len(planes)} roof polygons. Total inclined area {total:.2f} m², projected area {plan:.2f} m². Using the projection loses {total - plan:.2f} m² ({pct(total - plan, total)})"
        )
        pitches = [plane.slope for _, _, plane in planes]
        if has("tilt|slope|pitch|inclination"):
            out.say(
                f"Mean plane tilt {fmean(pitches):.2f}°, area-weighted {sum(f.area * f.slope for _, _, f in planes) / total:.2f}°"
            )
        for label, d, f in planes[:10]:
            attributes = pretty(
                {
                    k: v
                    for k, v in d.items()
                    if "area" in k.lower() or "pitch" in k.lower()
                }
            )
            detail = f.label() + (" with stored " + attributes if attributes else "")
            if (
                (a := number(d.get("roofpitch"))) is not None
                and abs(a - f.slope) > 1
                and abs(a + f.slope - 90) < 1.5
            ):
                detail += ". Stored pitch matches the complementary angle to vertical"
            out.say(str(label) + ": " + detail)
            evidence(
                "nodes "
                + ids[focus]
                + " → HAS_BOUNDARY "
                + str(label)
                + " → HAS_POLYGON → ring pos_list",
                detail,
            )
        out.say(
            "Area is the 3D polygon sum after subtracting inner rings, and tilt is measured from horizontal"
        )
        power(out, text, total)
        return out.finish(len(planes) > 10)
    if poi and (
        focus is None or has("access|capacity|unmatched|park|hectare|rectangle")
    ):
        for k in poi[:5]:
            d = props[k]
            t = tags(d)
            fields = pretty(
                {
                    s: v
                    for s, v in {
                        **t,
                        **{
                            a: d[a]
                            for a in ("name", "matched", "unmatched_reason")
                            if a in d
                        },
                    }.items()
                    if len(str(v)) < 140
                }
            )[:480]
            if has("rectangle|hectare|bbox|bounding.box"):
                rect = bbox(d)
                if not rect:
                    return
                w, h = rect[2] - rect[0], rect[3] - rect[1]
                out.say(
                    f"{ids[k]} spans {w:.2f} × {h:.2f} m, yielding {w * h:.1f} m² ({w * h / 10000:.3f} ha) inside its bounding rectangle. The polygon itself can cover less"
                )
                evidence("nodes " + ids[k] + ", properties_json.bbox", str(rect))
                continue
            if not fields:
                return
            evidence(
                "nodes.original_id=" + ids[k] + ", properties_json and other_tags",
                fields,
            )
            out.say(f"{ids[k]} records {fields}")
            if (
                has("unmatched|match|exist|dropp?|omit|delete|absen|remov")
                and "matched" in d
            ):
                out.say(
                    "The match status describes the building join. A failed join does not erase the mapped object or its own tags"
                )
            if has("access|park|free|public|protect|conserv|enter|admi"):
                access = t.get("access")
                if access in ("private", "no", "customers", "permit"):
                    out.say("Do not assume unrestricted public entry")
                elif access == "yes":
                    out.say(
                        "Access is marked yes. A fee or opening time would require separate evidence"
                    )
                else:
                    out.say(
                        "Public entry is unverified. Site classification or a protection designation alone does not give permission to enter"
                    )
                if has("protect|conserv|park") and not re.search(
                    r"protect|conserv|reserve|heritage", fields, re.I
                ):
                    out.say("These tags do not establish legal protection")
            for prop, pattern in [
                ("wheelchair", r"wheelchair|accessible"),
                ("fee", r"free|fees?|charge"),
                ("covered", r"cover|shelter"),
                ("lit", r"illuminat|lit|light"),
            ]:
                if has(pattern):
                    out.say(f"{prop} is " + str(t.get(prop, "unrecorded")))
            threshold = re.search(
                r"\b(\d+)\s+(?:parking |bicycle |bike )?(?:spaces?|places?|bicycles?|bikes?|cars?|people|vehicles?|spots?)\b",
                question,
            )
            if threshold and "capacity" in t and number(t["capacity"]) is not None:
                meets = number(t["capacity"]) >= int(threshold[1])
                out.say(
                    f"Capacity {t['capacity']} "
                    + ("meets" if meets else "falls short of")
                    + f" the required {threshold[1]}"
                )
        return out.finish(len(poi) > 5)
    if focus is not None:
        d = props[focus]
        link = links.get(focus, [])
        if has(
            "longitude|latitude|lat.lon|lon.lat|wgs|pin|degrees|gps|srid|coordina"
        ) and center(d):
            x, y = center(d)
            ref = re.search(r"epsg\D{0,5}(\d{4,5})", text, re.I)
            src = crs or ("EPSG:" + ref[1] if ref and ref[1] != "4326" else "")
            if not src:
                return
            from pyproj import Transformer

            lon, lat = Transformer.from_crs(src, "EPSG:4326", always_xy=True).transform(
                x, y
            )
            if not abs(lat) <= 90 or not abs(lon) <= 180:
                return
            out.say(
                f"{name(focus)} in WGS84 is latitude {lat:.7f}°, longitude {lon:.7f}°. Transform x={x}, y={y} from {src} with x first. A location field alone cannot establish that the original values are degrees"
            )
            evidence(
                "nodes " + ids[focus] + ", center_x, center_y, location",
                f"{x}, {y}. {str(d.get('location', ''))[:290]}",
            )
            if src == crs:
                evidence("projection metadata or dataset CRS", crs)
        if has("height|tall|elevation"):
            details = {
                k: v
                for k, v in d.items()
                if re.search(FIELD["height"] + "|" + FIELD["ground"], fold(k))
                and number(v) is not None
            }
            if details:
                out.say(name(focus) + " has " + pretty(details))
                a, b = val(focus, "height"), val(focus, "ground")
                if a is not None:
                    out.say(f"Use {a} m for height above local ground")
                if a is not None and b is not None:
                    out.say(
                        f"Ground elevation {b} m plus height gives an estimated top elevation of {number(a) + number(b):.3f} m relative to the same datum"
                    )
                evidence("nodes " + ids[focus] + ", properties_json", pretty(details))
        if has("date|completed|completion|built|construct|finished|year"):
            dates = {
                k: v
                for k, v in d.items()
                if re.search(FIELD["completion"] + "|date|start|year", fold(k)) and v
            }
            if dates:
                out.say(name(focus) + " records " + pretty(dates))
                if val(focus, "completion"):
                    out.say(
                        f"The municipal completion field gives {val(focus, 'completion')}. Other date fields may record updates or mapping history"
                    )
                evidence(
                    "nodes " + ids[focus] + ", properties_json dates", pretty(dates)
                )
        if has(
            r"shar|exclus|unique|one.to.one|1:1|point to|storey|stori|levels?|floor|link|match"
        ):
            detail = {
                k: v
                for k, v in d.items()
                if re.search(FIELD["storeys"] + "|share|match", fold(k))
                and v is not None
            }
            evidence(
                "nodes " + ids[focus] + ", level and match fields",
                pretty(detail) or "No assigned attributes",
            )
            if detail:
                out.say(name(focus) + " records " + pretty(detail))
            for obj, info in link:
                related = rev[obj]
                line = (
                    f"{ids.get(obj, obj)} links to {len(related)} starts ({', '.join(ids.get(s, str(s)) for s in sorted(related)[:5])}). "
                    + pretty(info)[:240]
                )
                out.say(line)
                evidence(
                    f"edges ENRICHED_BY from {ids[focus]} and reverse by end_node_id={obj}",
                    line,
                )
                if len(related) > 1:
                    out.say(
                        "This target is shared. Its levels cannot be treated as an independent measurement of this one building"
                    )
            if has("storey|stori|levels?|floor"):
                v = val(focus, "storeys")
                out.say(
                    f"City storeys: {v if v is not None else 'not recorded'}. Linked OSM levels: {val(focus, 'storeys', True) or 'not recorded'}. Keep the city field for the individual building"
                )
        if out.refs:
            return out.finish()
    if has("enrich|linked|join|relationship") and has("building|citygml|enrich"):
        sources = {i for i in allb if links.get(i)}
        count = sum(len(links[i]) for i in sources)
        targets = len({b for i in sources for b, _ in links[i]})
        census(
            "node_id",
            f"{len(sources)} of {N} buildings ({pct(len(sources), N)}) have at least one ENRICHED_BY edge. {N - len(sources)} lack one",
        )
        detail = f"{count} edges map {len(sources)} building IDs to {targets} distinct targets. There are {count - len(sources)} edges beyond the first per matched building and {count - targets} beyond the first per target"
        out.say(detail)
        evidence(
            "edges.relationship_type ENRICHED_BY grouped by Building start and target ID",
            detail,
        )
        return out.finish()
    if has("building|height|citygml") and not has(
        r"\b(?:roads?|vegetation|parks?|highways?)\b"
    ):
        # Never answer a request for one unknown property with a citywide mean.
        if has(
            r"\b(?:district|neighbou?rhood|ward|postal|unoccupied|vacant|historic(?:al)?|paved|occupied|heated|demolished|south|north|east|west)\b"
        ):
            return
        if has(
            r"\b(?:where|whose|only|tagged|classified|marked|labelled|labeled|designated|residential|industrial|commercial|apartments?)\b"
        ) and not has("height|duplicate|unique"):
            # Literal cell contents in unambiguous, low-cardinality columns.
            search = " " + fold(q) + " "
            freq = defaultdict(Counter)
            for i in allb:
                for col, v in props[i].items():
                    if isinstance(v, str) and 2 < len(v) < 60 and not v.isnumeric():
                        token = fold(v)
                        if (
                            len(token) > 2
                            and token
                            not in (
                                "true",
                                "false",
                                "building",
                                "buildings",
                                "osm",
                                "citygml",
                                "data",
                                "source",
                            )
                            and " " + token + " " in search
                        ):
                            freq[col][v] += 1
            if len(freq) == 1:
                key, counts = next(iter(freq.items()))
                if len(counts) == 1 and not has(
                    r"\b(?:except|excluding|below|above|and|or|before|after)\b"
                ):
                    target, n = next(iter(counts.items()))
                    if has("not |without "):
                        missing = sum(props[i].get(key) in (None, "") for i in allb)
                        detail = f"{N - n - missing} of {N} Building records have a defined {key} value other than {target}. {missing} are missing, {n} match."
                    else:
                        detail = f"{n} of {N} Building records ({pct(n, N)}) have {key} equal to {target}."
                    census("properties_json " + key, detail)
                    return out.finish()
            if has("residential|industrial|commercial|tagged|classified|marked"):
                return
        if has("height|tall|measuredheight"):
            if not has(
                "average|mean|total|sum|range|median|distribution|many|percent|share|minimum|maximum|highest|lowest|tallest|shortest"
            ):
                return
            if has("district|neighbou?rhood|roof|storeys?|built|year|residential"):
                return
            values = [x for i in allb if (x := number(val(i, "height"))) is not None]
            if not values:
                return
            bound = re.search(
                r"\b(over|greater than|more than|taller than|at least|under|shorter than|less than|below|at most|above)\s+(\d+(?:\.\d+)?)\s*(?:m|metres?|meters?)\b",
                question,
            )
            if bound:
                op, limit = bound[1], float(bound[2])
                if has("not |except|excluding| and | or "):
                    return
                if op == "at least":
                    n = sum(x >= limit for x in values)
                elif op == "at most":
                    n = sum(x <= limit for x in values)
                elif op in ("under", "shorter than", "less than", "below"):
                    n = sum(x < limit for x in values)
                else:
                    n = sum(x > limit for x in values)
                census(
                    "height properties",
                    f"{n} buildings {op} {limit:g} m of {len(values)} measured ({pct(n, len(values))}). {N - len(values)} missing heights excluded.",
                )
                return out.finish()
            if has(
                r"\b(?:above|below|greater than|shorter than|taller than|more than|less than|over \d|at least|at most|feet|foot|ft)\b"
            ):
                return
            if has(r"median|sum|total"):
                from statistics import median

                census(
                    "height properties",
                    f"Median {median(values):.3f} m and total {sum(values):.3f} m",
                )
            census(
                "height properties",
                f"Mean height is {fmean(values):.3f} m for {len(values)} numeric heights of {N} buildings ({pct(len(values), N)} coverage). Range {min(values):g}–{max(values):g} m. Excluded {N - len(values)} missing or nonnumeric values",
            )
            return out.finish()
        if has("how many|count|distinct|unique|duplicate|number of|totals?"):
            M = sum(bool(props[i].get("source_gml_id")) for i in allb)
            distinct = len(
                {
                    props[i].get("source_gml_id") or props[i].get("id") or ids[i]
                    for i in allb
                }
            )
            census(
                "properties_json source_gml_id and id",
                f"{N} Building nodes, {M} with source_gml_id. Deduplicating by source_gml_id, falling back to id or original_id, gives {distinct} identifiers. {N - distinct} repeated records",
            )
            return out.finish(
                bool(
                    has("where|whose|only|tagged|classified|marked|built|before|after")
                )
            )
    choices = []
    for lab, group in groups.items():
        if not any(props[k].get("osm_type") for k in group):
            continue
        words = re.findall(r"[A-Z]?[a-z]+", lab)
        if not words:
            continue
        term = words[-1].lower()
        score = (
            4
            if lab.lower() in question and len(lab) > 4
            else 2
            if len(term) > 3 and term in question
            else 0
        )
        if term in ("vegetation", "green", "greenspace") and has(
            "tree|vegetation|green"
        ):
            score += 1
        if score:
            choices.append((score, len(lab), lab))
    if not choices:
        return
    if has(
        r"\b(?:paved|unpaved|asphalt|streetlight|toll|traffic|tunnels?|closed|private|not named|over \d+|longer|shorter|lengths?|distances?|radius|district|neighbou?rhood|not residential)\b"
    ):
        return
    if not has(
        r"count|record|many|number|unique|tag|distinct|split|breakdown|how|represent|mean|way|relation|node|object|total|road|vegetation|tree|segment"
    ):
        return
    label = max(choices)[2]
    group = groups[label]
    types = Counter(str(props[i].get("osm_type", "unspecified")) for i in group)
    names = Counter(
        props[i].get("name") or props[i].get("osm_name")
        for i in group
        if props[i].get("osm_type") == "way"
    )
    names.pop(None, None)
    names.pop("", None)
    detail = f"{len(group)} {label} records, by osm_type: {pretty(types)}"
    out.say(detail)
    evidence(f"nodes.labels_json includes {label}, group by osm_type", detail)
    tag = re.search(r'\btagged\s+["\x27]?(?:osm_)?([a-z_:]+)', question)
    if tag:
        k = tag[1]
        typ = re.search(
            r"\b(node|way|relation)\s+(?:records?|objects?|elements?)", question
        )
        subset = [i for i in group if not typ or props[i].get("osm_type") == typ[1]]
        vals = Counter(str(tags(props[i]).get(k, "")) for i in subset)
        n = len(subset) - vals.pop("", 0)
        exact = re.match(
            r'["\x27]?\s*(?:=|as|:)\s*["\x27]?([a-z0-9_-]+)', question[tag.end() :]
        )
        if exact:
            count = sum(v for t, v in vals.items() if t.lower() == exact[1])
            statement = (
                f"{count} records have {k}={exact[1]} among {len(subset)} records"
            )
            evidence(f"{label} tags.{k}", statement)
            out.say(statement)
        note = f"{n} of {len(subset)} carry {k}. " + pretty(dict(vals.most_common(8)))
        evidence(f"{label} properties_json, {k} tag", note)
        out.say(note)
    if names and has(r"\b(?:roads?|streets?|osmroad|way|ways|segments?|highways?)\b"):
        key, n = names.most_common(1)[0]
        out.say(
            f"There are {len(names)} distinct way names. {key} occurs on {n} ways. Segments and nodes are separate records, so the total cannot be used as a count of unique streets"
        )
        evidence(
            "nodes " + label + ", osm_type=way, group by name",
            f"{len(names)} names, {key}: {n}",
        )
    if has("tree|vegetation|green"):
        out.say(
            "Map features can denote whole areas. This is a record count and cannot establish a count of individual trees"
        )
    return out.finish()
