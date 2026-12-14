# SPDX-License-Identifier: Apache-2.0
"""GTFS file binding, service dates, path optimizations and timetable evidence."""

import calendar
import datetime as dt
import heapq
import math
import re
import zipfile
from collections import Counter, defaultdict
from contextlib import contextmanager
from functools import cached_property, lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

from .core import Summary, fold, number, pretty

FILES = set(
    "agency stops routes trips transfers calendar calendar_dates stop_times levels pathways shapes frequencies feed_info fare_attributes fare_rules fare_products fare_leg_rules fare_media".split()
)
DAYS = [x.lower() for x in calendar.day_name]
MODES = dict(
    enumerate(
        (
            "passage",
            "walkway",
            "stairs",
            "moving walkway",
            "escalator",
            "elevator",
            "fare gate",
            "exit gate",
        )
    )
)
ROLES = dict(
    enumerate(
        (
            "stop or platform",
            "station",
            "entrance or exit",
            "connector node",
            "boarding area",
        )
    )
)


@lru_cache(32)
def archive(p, stamp):
    if not zipfile.is_zipfile(p):
        return {}
    with zipfile.ZipFile(p) as f:
        files = {}
        for obj in f.infolist():
            entry = Path(obj.filename)
            if entry.suffix.lower() != ".txt" or entry.stem.lower() not in FILES:
                continue
            if entry.stem in files or obj.file_size > 425_000_000:
                return {}
            files[entry.stem.lower()] = obj.filename
        if {"trips", "routes", "stop_times", "stops"} <= files.keys():
            return files
    return {}


def discover(sources):
    loose = {}
    bundles = []
    for sid, path in sources.items():
        path = Path(path)
        ext = path.suffix.lower()
        if ext == ".zip":
            names = archive(path, path.stat().st_mtime_ns)
            if names:
                bundles.append(
                    {key: (sid, path, entry) for key, entry in names.items()}
                )
        elif ext in (".csv", ".txt"):
            key = path.stem.split("__")[-1].lower()
            if key not in FILES:
                continue
            if key in loose:
                return [], []
            loose[key] = (sid, path, None)

    def make(d):
        return instance(
            tuple(
                sorted(
                    (name, sid, p, p.stat().st_mtime_ns, z)
                    for name, (sid, p, z) in d.items()
                )
            )
        )

    has = (
        "pathways" in loose
        or "stops" in loose
        and bool({"trips", "routes", "stop_times", "transfers"} & loose.keys())
    )
    return ([make(loose)] if has else []), [make(d) for d in bundles]


@lru_cache(8)
def instance(signature):
    return Feed({name: (sid, p, z) for name, sid, p, mtime, z in signature})


def seconds(label):
    try:
        v = [int(f) for f in str(label).strip().split(":")]
        if len(v) in (2, 3) and 0 <= v[1] < 60 and (len(v) == 2 or 0 <= v[2] < 60):
            return v[0] * 3600 + v[1] * 60 + (v[2] if len(v) == 3 else 0)
    except ValueError:
        pass
    return None


def clock(t):
    t = round(t)
    hour, tod = divmod(t, 3600)
    m, s = divmod(tod, 60)
    return f"{hour:02}:{m:02}:{s:02}"


def duration(t):
    return f"{clock(t)} ({t:g} s)"


def date_label(d):
    return d.strftime("%Y%m%d")


def read_day(raw):
    if not raw:
        return
    return dt.datetime.strptime(raw, "%Y%m%d").date()


def dates(q, c):
    combined = q + " " + c
    base = re.search(r"\b(?:19|20)\d{2}\b", combined)
    results = []
    for line in (q, c):
        found = []
        for m in re.finditer(r"\b((?:19|20)\d{2})[-/]?(\d\d)[-/]?(\d\d)\b", line):
            try:
                found.append((m.start(), dt.date(*map(int, m.groups()))))
            except ValueError:
                continue
        for k, month in enumerate(calendar.month_name[1:], 1):
            name = "(?:" + month + "|" + month[:3] + r"\.?)"
            for fmt in (
                r"(\d{1,2})(?:st|nd|rd|th)?\s+" + name,
                name + r"\s+(\d{1,2})(?:st|nd|rd|th)?",
            ):
                for m in re.finditer(
                    r"\b" + fmt + r"\b(?:,?\s+((?:19|20)\d{2}))?", line, re.I
                ):
                    year = m[2] or (base[0] if base else "")
                    if year:
                        try:
                            found.append((m.start(), dt.date(int(year), k, int(m[1]))))
                        except ValueError:
                            pass
        if base:
            year = int(base[0])
            from dateutil.easter import easter

            for key, d in [
                (r"new year(?:['’]s)? day", dt.date(year, 1, 1)),
                ("christmas eve", dt.date(year, 12, 24)),
                ("christmas(?! eve)", dt.date(year, 12, 25)),
                ("boxing day", dt.date(year, 12, 26)),
                ("easter monday", easter(year) + dt.timedelta(days=1)),
                ("good friday", easter(year) - dt.timedelta(days=2)),
                ("easter sunday", easter(year)),
                ("anzac day", dt.date(year, 4, 25)),
                ("australia day", dt.date(year, 1, 26)),
            ]:
                m = re.search(key, line, re.I)
                if m:
                    found.append((m.start(), d))
        results.extend(d for _, d in sorted(found))
    return list(dict.fromkeys(results))


def sublabels(text, pool):
    # ID tokens are validated against the dataset and kept in mention order.
    hits = []
    for t in re.findall(r"[\w.:/-]+", text):
        v = t.strip(".:,/-")
        if v in pool and (len(v) > 2 or any(c.isalpha() for c in v)):
            hits.append(v)
    return list(dict.fromkeys(hits))


def display(seq, limit=12):
    values = list(map(str, seq))
    if not values:
        return "empty"
    return ", ".join(values[:limit]) + (
        f" and {len(values) - limit} more" if len(values) > limit else ""
    )


def normflag(v):
    if not v:
        return "0"
    return str(v)


def role(row):
    return normflag(row.get("location_type"))


def secs(s):
    v = number(s)
    return int(v) if v is not None and v >= 0 and v.is_integer() else None


def signed(n):
    return f"{n:+g}"


class Feed:
    def __init__(self, mapping):
        self.files = mapping
        self.data = {}
        self.short = next(iter(mapping.values()))[1].name.split("__")[-1]

    @contextmanager
    def open(self, tab):
        _, file, z = self.files[tab]
        if z:
            with zipfile.ZipFile(file) as f, f.open(z) as data:
                yield data
        else:
            with file.open("rb") as data:
                yield data

    def frame(self, tab):
        if tab not in self.files:
            return pd.DataFrame()
        if tab not in self.data:
            with self.open(tab) as f:
                df = pd.read_csv(
                    f,
                    encoding="utf-8-sig",
                    dtype=str,
                    keep_default_na=False,
                    na_filter=False,
                )
            df.columns = [s.strip() for s in df.columns]
            df.index += 2
            self.data[tab] = df
        return self.data[tab]

    def rows(self, tab):
        df = self.frame(tab)
        for idx, d in enumerate(df.to_dict("records"), 2):
            d["_line"] = idx
            yield d

    def cite(self, out, key, detail, where=""):
        if key not in self.files:
            return
        sid, path, z = self.files[key]
        label = (self.short + "!" + z) if z else path.name.split("__")[-1]
        if isinstance(where, dict):
            where = "row " + str(where["_line"])
        out.cite(sid, f"{label}, {where or 'all data rows'}", detail)

    @cached_property
    def stops(self):
        return {r["stop_id"]: r for r in self.rows("stops")}

    @cached_property
    def children(self):
        idx = defaultdict(list)
        for sid, row in self.stops.items():
            if row.get("parent_station"):
                idx[row["parent_station"]].append(sid)
        return idx

    @cached_property
    def tripids(self):
        return set(self.frame("trips").get("trip_id", []))

    @cached_property
    def zones(self):
        return list(dict.fromkeys(self.frame("agency").get("agency_timezone", [])))

    @cached_property
    def adjacency(self):
        g = defaultdict(list)
        for row in self.rows("pathways"):
            a, b = row["from_stop_id"], row["to_stop_id"]
            time = secs(row.get("traversal_time"))
            if time is None:
                continue
            g[a].append((b, time, row, False))
            if row.get("is_bidirectional") == "1":
                g[b].append((a, time, row, False))
            else:
                # Only used to calculate effects of disregarding one-way constraints.
                g[b].append((a, time, row, True))
        return g

    @cached_property
    def ranges(self):
        calendar_rows = self.frame("calendar")
        if not calendar_rows.empty:
            return (
                read_day(calendar_rows.start_date.min()),
                read_day(calendar_rows.end_date.max()),
            )
        exceptions = self.frame("calendar_dates")
        if not exceptions.empty:
            return (read_day(exceptions.date.min()), read_day(exceptions.date.max()))
        return ()

    def services(self, day):
        active = set()
        add = set()
        drop = set()
        stamp = date_label(day)
        for entry in self.rows("calendar"):
            if (
                entry["start_date"] <= stamp <= entry["end_date"]
                and entry[DAYS[day.weekday()]] == "1"
            ):
                active.add(entry["service_id"])
        for entry in self.rows("calendar_dates"):
            if entry["date"] == stamp:
                if entry["exception_type"] == "1":
                    add.add(entry["service_id"])
                if entry["exception_type"] == "2":
                    drop.add(entry["service_id"])
        return active, add, drop

    def indicate(self, out, day):
        normal, added, removed = self.services(day)
        active = (normal | added) - removed
        key = day.isoformat()
        self.cite(
            out,
            "calendar",
            f"{day:%A} IDs: {display(sorted(normal))}",
            f"start_date to end_date inclusive on {key}",
        )
        self.cite(
            out,
            "calendar_dates",
            f"Type 1 {display(sorted(added))}. Type 2 {display(sorted(removed))}",
            "date=" + date_label(day),
        )
        return normal, added, removed, active

    def triprows(self, tid):
        times = self.frame("stop_times")
        if times.empty:
            return []
        subset = times.loc[times["trip_id"] == tid].copy()
        subset["_line"] = subset.index
        subset["ord"] = pd.to_numeric(subset.stop_sequence)
        return subset.sort_values("ord").to_dict("records")

    def named(self, q, c):
        ordered = []
        for t in (q, c):
            for m in re.finditer(r"(?i)\btrip(?:_id)?\s*[:#=]?\s*([\w./:-]+)", t):
                label = m[1].rstrip(".,")
                if label in self.tripids:
                    ordered.append(label)
            ordered += sublabels(t, self.tripids)
        return list(dict.fromkeys(ordered))


def shortest(feed, a, b, modes, ignore_direction=False):
    dist = {a: 0}
    prev = {}
    todo = [(0, a)]
    while todo:
        t, v = heapq.heappop(todo)
        if t != dist[v]:
            continue
        if v == b:
            chain = []
            while v != a:
                old, row, wrong = prev[v]
                chain.append((old, v, row, wrong))
                v = old
            return t, chain[::-1]
        for u, d, row, wrong in feed.adjacency.get(v, []):
            if wrong and not ignore_direction:
                continue
            if int(row["pathway_mode"]) not in modes:
                continue
            if t + d < dist.get(u, math.inf):
                dist[u] = t + d
                prev[u] = v, row, wrong
                heapq.heappush(todo, (t + d, u))
    return None


def mode_set(text):
    m = re.search(
        r"\bstep[ -]free[^.]{0,120}?\bmodes?\b\s*[:=]?\s*((?:[1-7]\b[,\s/]*(?:(?:and|or)\s+)?)+)",
        text,
        re.I,
    )
    if m:
        return set(int(v) for v in re.findall(r"[1-7]", m[1]))
    return {1, 3, 5, 6, 7}


def identify(feed, q, c):
    """Find a parent station and the requested graph endpoints by name and identifier."""
    requested = sublabels(q, feed.stops)
    combined = list(dict.fromkeys(requested + sublabels(c, feed.stops)))
    stoprows = feed.stops
    parents = [k for k in combined if role(stoprows[k]) == "1"]
    mention_station = []
    for k in feed.children:
        nm = fold(stoprows.get(k, {}).get("stop_name", ""))
        base = re.sub(r" (?:railway |train )?station$", "", nm)
        if len(base) < 3:
            continue
        for pos, prompt in enumerate((fold(q), fold(c))):
            if " " + base + " " in " " + prompt + " ":
                mention_station.append((pos, -len(base), k))
    if mention_station:
        parents.insert(0, sorted(mention_station)[0][2])
    parent = parents[0] if parents else None
    platform = [k for k in combined if role(stoprows[k]) == "0"]
    if platform and stoprows[platform[0]].get("parent_station") and not parent:
        parent = stoprows[platform[0]]["parent_station"]
    kids = feed.children.get(parent, [])
    allgates = [k for k in kids if role(stoprows[k]) == "2"]
    gates = [k for k in combined if role(stoprows[k]) == "2"]
    for string in (q, c):
        code = re.search(r"(?i)\bplatform\s+(?!stop\b|number\b|id\b)(\w+)", string)
        if code:
            opts = [
                k
                for k in kids
                if role(stoprows[k]) == "0"
                and stoprows[k].get("platform_code", "").lower() == code[1].lower()
            ]
            if len(opts) == 1:
                platform = [opts[0]] + platform
                break
    best = []
    for gate in allgates:
        words = set(fold(stoprows[gate].get("stop_name", "")).split())
        words -= {
            "entrance",
            "station",
            "the",
            "exit",
            "and",
            "street",
            "st",
            "road",
            "rd",
            "north",
            "south",
            "of",
        }
        if parent in stoprows:
            words -= set(fold(stoprows[parent].get("stop_name", "")).split())
        score = len(words & set(fold(q).split()))
        # Entrance aliases may only occur beside the ID in the context.
        gate_pos = c.find(gate)
        if gate_pos >= 0:
            suffix = fold(c[:gate_pos]).split()[-4:]
            score += len(
                set(suffix)
                & set(fold(q).split())
                - {"the", "and", "entrance", "station", "a", "an", "at", "to"}
            )
        if score:
            best.append((score, gate))
    if best and not any(x in requested for x in gates):
        best.sort(reverse=True)
        if len(best) == 1 or best[0][0] > best[1][0]:
            gates.insert(0, best[0][1])
    if not gates and len(allgates) == 1:
        gates = allgates
    return (
        parent,
        allgates,
        gates[0] if gates else None,
        platform[0] if platform else None,
    )


def path_summary(feed, out, title, result):
    if not result:
        out.say(f"{title}: no directed path with recorded traversal times")
        return
    t, edges = result
    links = []
    for a, b, r, illegal in edges:
        mode = MODES.get(int(r["pathway_mode"]), r["pathway_mode"])
        reverse = a != r["from_stop_id"]
        why = (
            " against one-way rule"
            if illegal
            else (" reversed, two-way" if reverse else "")
        )
        links.append(f"{a} → {b} by {mode} {r['traversal_time']} s{why}")
        feed.cite(
            out,
            "pathways",
            pretty(
                {
                    k: r[k]
                    for k in (
                        "pathway_id",
                        "from_stop_id",
                        "to_stop_id",
                        "pathway_mode",
                        "is_bidirectional",
                        "traversal_time",
                    )
                    if k in r
                }
            ),
            r,
        )
    out.say(f"{title} takes {duration(t)}. " + " / ".join(links))


def distance(feed, p, keys):
    from pyproj import Geod

    focus = feed.stops[p]
    lon, lat = float(focus["stop_lon"]), float(focus["stop_lat"])
    valid = [
        k
        for k in keys
        if feed.stops[k].get("stop_lat") and feed.stops[k].get("stop_lon")
    ]
    if not valid:
        return []
    g = Geod(ellps="WGS84")
    _, _, dist = g.inv(
        [lon] * len(valid),
        [lat] * len(valid),
        [float(feed.stops[k]["stop_lon"]) for k in valid],
        [float(feed.stops[k]["stop_lat"]) for k in valid],
    )
    return sorted(zip(dist, valid))


def station(feed, q, c):
    out = Summary()
    text = q + " " + c

    def asks(s):
        return bool(re.search(s, q, re.I))

    parent, gates, gate, platform = identify(feed, q, c)
    kids = feed.children.get(parent, [])

    def cite_stop(k):
        row = feed.stops[k]
        feed.cite(
            out,
            "stops",
            pretty(
                {
                    field: row.get(field)
                    for field in (
                        "stop_id",
                        "stop_name",
                        "location_type",
                        "stop_lat",
                        "stop_lon",
                        "parent_station",
                        "platform_code",
                        "level_id",
                        "wheelchair_boarding",
                    )
                }
            ),
            row,
        )

    def label(k):
        return f"{k} ({feed.stops[k].get('stop_name', '')})"

    if (
        asks(r"wheelchair|inherit|accessib|child flags")
        and parent
        and kids
        and not asks("pathway|fastest|shortest|travel time|step.free (path|route)")
    ):
        row = feed.stops[parent]
        flag = normflag(row.get("wheelchair_boarding"))
        desc = {
            "0": "unknown",
            "1": "some accessible boarding is available",
            "2": "no accessible boarding",
        }
        note = {"0": "unrecorded", "1": "accessible", "2": "inaccessible"}
        cite_stop(parent)
        out.say(f"{label(parent)} has wheelchair_boarding={flag} ({desc[flag]})")
        for r in ["0", "2"]:
            selected = [k for k in kids if role(feed.stops[k]) == r]
            if not selected:
                continue
            by = defaultdict(list)
            for k in selected:
                by[normflag(feed.stops[k].get("wheelchair_boarding"))].append(k)
            groups = [f"{f}: {len(a)} ({display(a, 6)})" for f, a in sorted(by.items())]
            out.say(
                f"{ROLES[int(r)]} records by wheelchair_boarding: " + ", ".join(groups)
            )
            feed.cite(
                out,
                "stops",
                ", ".join(groups),
                f"parent_station={parent}, location_type={r}",
            )
        out.say(
            "A child 0 or blank inherits the parent status. A specific child 1 or 2 overrides it. A parent 1 need not mean every child is accessible"
        )
        for v in dict.fromkeys([gate, platform]):
            if v and v in kids:
                cite_stop(v)
                own = normflag(feed.stops[v].get("wheelchair_boarding"))
                out.say(
                    f"{label(v)} has {own}, effective flag {flag if own == '0' else own} ({note[flag if own == '0' else own]})"
                )
        return out.finish()
    if not platform:
        return
    if asks(r"level[ _]?index|levels?|elevation") and gate and "levels" in feed.files:
        levels = {r["level_id"]: r for r in feed.rows("levels")}
        a, b = [levels[feed.stops[v]["level_id"]] for v in (gate, platform)]
        x, y = float(a["level_index"]), float(b["level_index"])
        for k, v in [(gate, a), (platform, b)]:
            cite_stop(k)
            feed.cite(
                out,
                "levels",
                pretty(
                    {
                        field: v.get(field)
                        for field in ("level_id", "level_name", "level_index")
                    }
                ),
                v,
            )
        out.say(
            f"{label(gate)} level {x:g} to {label(platform)} level {y:g} changes by {signed(y - x)}, an absolute difference of {abs(y - x):g} index units. Indices order floors and do not give a vertical distance in metres"
        )
        return out.finish()
    radius = re.search(r"(\d+(?:\.\d+)?)\s*(?:m|metres?|meters?)\b", q, re.I)
    if radius and asks("within|radius|metres|meters"):
        r = float(radius[1])
        in_range = [i for d, i in distance(feed, platform, feed.stops.keys()) if d <= r]
        kinds = Counter(role(feed.stops[j]) for j in in_range)
        distinct = {
            feed.stops[j].get("parent_station") or j
            for j in in_range
            if role(feed.stops[j]) == "0"
        }
        cite_stop(platform)
        breakdown = ", ".join(f"{ROLES[int(k)]}: {v}" for k, v in sorted(kinds.items()))
        msg = f"{len(in_range)} locations within {r:g} m of {platform} including the centre on WGS84. {breakdown}. {kinds['0']} actual stops or platforms group to {len(distinct)} station or standalone-stop identifiers"
        out.say(msg)
        feed.cite(
            out,
            "stops",
            msg,
            "stop_lat, stop_lon, location_type and parent_station, all rows",
        )
        return out.finish()
    if asks("nearest|closest|straight.line|as the crow|geodesic") and gates:
        ranked = distance(feed, platform, gates)
        if not ranked:
            return
        cite_stop(platform)
        for d, i in ranked[:3]:
            out.say(f"{label(i)} is {d:.2f} m from {platform} by WGS84 geodesic")
            cite_stop(i)
        out.say(
            f"Nearest by distance: {display(k for d, k in ranked if round(d, 2) == round(ranked[0][0], 2))}. Walking time depends on pathway direction and traversal times"
        )
        if not asks("fastest|quickest|walking time|travel time"):
            return out.finish()
    if "pathways" not in feed.files:
        return out.finish()
    permitted = mode_set(text)
    if (
        asks(
            "fastest|quickest|which entrance|least time|entrances? (?:gives|has|takes|is the)|shortest walking"
        )
        and gates
    ):
        scores = []
        for v in gates:
            r = shortest(
                feed,
                v,
                platform,
                permitted
                if re.search("step.free|accessible", text, re.I)
                else set(MODES),
            )
            if r:
                scores.append((r[0], v, r))
        scores.sort()
        if scores:
            best = scores[0][0]
            out.say(
                f"To {platform}, fastest: {display(label(v) for t, v, _ in scores if t == best)}. Times across {len(gates)} entrances: "
                + display([f"{v} {t} s" for t, v, _ in scores], 18)
            )
            path_summary(feed, out, "Fastest entrance path", scores[0][-1])
            return out.finish()
    if not gate:
        return out.finish()
    if not asks(
        r"route|direct|bidirec|each way|link|walk|elevator|lift|step.free|time|buffer|margin|slack|seconds?|travel|pathway|restrict|travers|path|both ways|entrance"
    ):
        return
    cite_stop(gate)
    cite_stop(platform)
    sf = shortest(feed, gate, platform, permitted)
    back = shortest(feed, platform, gate, permitted)
    general = shortest(feed, gate, platform, set(MODES))
    path_summary(
        feed, out, "Step-free inbound, modes " + display(sorted(permitted)), sf
    )
    if asks(
        "both|either|outbound|reverse|return|each|direction|same|out of|from the platform|exit"
    ):
        path_summary(feed, out, "Step-free outbound", back)
        if sf and back:
            out.say(f"Outbound minus inbound is {signed(back[0] - sf[0])} s")
    if asks("bidirectional|one.way|understat|two.way|undirected|ignore direction"):
        wrong = shortest(feed, gate, platform, permitted, True)
        path_summary(feed, out, "Counterfactual all links two-way", wrong)
        if wrong and sf:
            out.say(
                f"That would save {sf[0] - wrong[0]} s on paper but the one-way constraints still apply"
            )
    if asks(
        "unrestricted|without [^.,]{0,18}restriction|all mode|normal|ordinary|minimum|compare|extra|both|longer"
    ):
        path_summary(feed, out, "All modes inbound", general)
        if sf and general:
            out.say(f"Step-free adds {sf[0] - general[0]} seconds")
    if asks(r"lift|elevator|outage|stairs|escalator|without|walk(?:ing)?[ -]only"):
        alt = shortest(feed, gate, platform, permitted - {5})
        path_summary(feed, out, "Step-free with lifts removed", alt)
        if sf:
            lifts = [
                f"{s} → {t} ({r['pathway_id']})"
                for s, t, r, _ in sf[1]
                if r["pathway_mode"] == "5"
            ]
            out.say(
                ("Requires a lift on " + display(lifts))
                if lifts
                else "The shortest step-free path uses no lift"
            )
    timer = re.search(r"(\d+)[ -]*(seconds?|secs?|s\b|minutes?|mins?)", q, re.I)
    start = re.search(r"\b\d{1,2}:\d\d(?::\d\d)?\b", q)
    if timer and start and sf and asks("slack|margin|buffer|latest|start|leave"):
        gap = int(timer[1]) * (60 if timer[2].lower().startswith("m") else 1)
        out.say(
            f"To meet {start[0]} with {gap} seconds in reserve, start by {clock(seconds(start[0]) - gap - sf[0])} (allow {gap + sf[0]} seconds)"
        )
    if asks("outage|running|out of service"):
        out.say(
            "This is a schedule scenario. The static feed cannot establish today's lift status"
        )
    return out.finish()


def absent(feed, topic):
    out = Summary()
    if topic == "fares":
        if any(s.startswith("fare") for s in feed.files):
            return
        out.say(
            "No fare amount can be derived. The supplied GTFS tables do not include a price table (fare_attributes or fare_products), fare rules or fare leg rules. Service on the schedule does not imply a free ride"
        )
    else:
        out.say(
            "This is a static timetable. It gives no observation of actual arrival, running status, delays, cancellations, or live equipment outages. Those require trip updates, vehicle reports or service alerts"
        )
        if "pathways" in feed.files:
            out.say(
                "A pathway link supplies a planned traversal time, not a live lift inspection"
            )
    for key in ("agency", "trips", "stop_times", "pathways", "routes"):
        if key in feed.files:
            # Cite the count or schema directly rather than assert prices from a time.
            with feed.open(key) as fh:
                columns = (
                    fh.readline(2048).decode("utf-8-sig", errors="replace").strip()
                )
            feed.cite(out, key, columns, "header, offered fields")
    return out.finish()


def transfer(feed, q, c):
    if "transfers" not in feed.files:
        return
    pair = feed.named(c, q)
    if len(pair) < 2:
        return
    df = feed.frame("transfers")
    if not {"from_trip_id", "to_trip_id"} <= set(df.columns):
        return
    match = df[df.from_trip_id.isin(pair) & df.to_trip_id.isin(pair)]
    if len(match) != 1:
        match = match[(match.from_trip_id == pair[0]) & (match.to_trip_id == pair[1])]
    if len(match) != 1:
        return
    idx = match.index[0]
    row = match.loc[idx]
    a, b = row.from_trip_id, row.to_trip_id
    kind = row.get("transfer_type", "") or "0"
    desc = {
        "0": "recommended connection",
        "1": "timed connection",
        "2": "connection with a required minimum time",
        "3": "transfer forbidden",
        "4": "in-seat continuation, stay aboard the same vehicle",
        "5": "no in-seat continuation, alight and board again",
    }
    if kind not in desc:
        return
    out = Summary()
    out.say(f"{a} to {b} is transfer_type={kind}, {desc[kind]}")
    minimum = row.get("min_transfer_time", "")
    out.say(
        (
            f"The explicit minimum is {minimum} s."
            if minimum
            else "min_transfer_time is blank, so it does not specify a zero-second walk."
        )
        + " The row applies to that trip pair only"
    )
    feed.cite(
        out,
        "transfers",
        pretty(row.to_dict()) + (", min_transfer_time unfilled" if not minimum else ""),
        "row " + str(idx),
    )
    sets = [feed.triprows(a), feed.triprows(b)]
    sa = [r for r in sets[0] if r["stop_id"] == row.get("from_stop_id")]
    sb = [r for r in sets[1] if r["stop_id"] == row.get("to_stop_id")]
    if sa and sb:
        left, right = sa[-1], sb[0]
        elapsed = seconds(right["departure_time"]) - seconds(left["arrival_time"])
        out.say(
            f"Arrival at {left['stop_id']} is {left['arrival_time']}, onward departure at {right['stop_id']} is {right['departure_time']}. The scheduled interval is {elapsed} s ({elapsed / 60:g} minutes)"
        )
        for v in (left, right):
            feed.cite(
                out,
                "stop_times",
                pretty(
                    {
                        k: v[k]
                        for k in [
                            "trip_id",
                            "stop_id",
                            "arrival_time",
                            "departure_time",
                        ]
                    }
                ),
                v,
            )
    return out.finish()


def overnight(feed, q, c, when, trips):
    if not trips:
        return
    out = Summary()
    tid = trips[0]
    events = feed.triprows(tid)
    if not events:
        return
    start, end = events[0], events[-1]
    dests = [
        x
        for x in sublabels(c + " " + q, feed.stops)
        if x in {r["stop_id"] for r in events}
    ]
    dest = next(
        (v for v in reversed(events) if dests and v["stop_id"] == dests[-1]), end
    )
    depart, arrive, through = [
        seconds(v[k])
        for v, k in [
            (start, "departure_time"),
            (dest, "arrival_time"),
            (end, "arrival_time"),
        ]
    ]
    if any(t is None for t in (depart, arrive, through)) or through < depart:
        return
    for r in [start, end, dest]:
        feed.cite(
            out,
            "stop_times",
            pretty(
                {
                    k: r[k]
                    for k in (
                        "trip_id",
                        "stop_sequence",
                        "stop_id",
                        "arrival_time",
                        "departure_time",
                    )
                }
            ),
            r,
        )
    out.say(
        f"{tid} runs from {start['stop_id']} at {start['departure_time']} to {end['stop_id']} at {end['arrival_time']}, an end-to-end duration of {duration(through - depart)} ({(through - depart) / 60:g} min)"
    )
    if when:
        day = when[0]
        # A day attached explicitly to the service controls post-midnight clock conversion.
        ref = re.search(r"\bservice (?:day|date)\b.{0,65}", c, re.I)
        if ref:
            named = dates(ref[0], "")
            if named:
                day = named[0]
        row = feed.frame("trips")
        r = row[row.trip_id == tid]
        if len(r) != 1:
            return
        service = r.service_id.iat[0]
        feed.cite(out, "trips", f"{tid} uses {service}", "row " + str(r.index[0]))
        local = dt.datetime.combine(day, dt.time()) + dt.timedelta(seconds=arrive)
        when_txt = local.strftime("%A %Y-%m-%d %H:%M:%S")
        out.say(
            f"{dest['stop_id']} at service time {dest['arrival_time']} falls on {when_txt} local time. Its service day is {day:%A %Y-%m-%d}, since extended GTFS hours count from that day even past midnight"
        )
        if len(feed.zones) == 1:
            tz = feed.zones[0]
            stamp = local.replace(tzinfo=ZoneInfo(tz))
            out.say(
                f"{tz} ({stamp:%Z}, UTC{stamp:%z}) gives {stamp.astimezone(dt.timezone.utc):%Y-%m-%d %H:%M:%S} UTC"
            )
            feed.cite(out, "agency", tz, "agency_timezone")
        if {"calendar", "calendar_dates"} & feed.files.keys():
            _, _, _, active = feed.indicate(out, day)
            out.say(
                f"Service {service} is "
                + ("active" if service in active else "inactive")
                + f" on {day} after calendar exceptions"
            )
            if day != local.date():
                _, _, _, nxt = feed.indicate(out, local.date())
                out.say(
                    f"On {local.date()} it is "
                    + ("active" if service in nxt else "inactive")
                    + ". Filtering only that date would use the wrong trip instance"
                )
    return out.finish(
        not when and bool(re.search(r"utc|date|service day|local", q, re.I))
    )


def trip_scope(feed, out, q, c):
    """Distinguish a route filter from a feed-wide count. Do not guess route aliases."""
    tr = feed.frame("trips")
    if tr.empty:
        return
    if re.search(
        r"\b(?:early|express|delayed|late|low.floor|crowded|night.bus|paved|articulated)\s+(?:bus|trips?|services?)\b|\b(?:before|after|starting|between)\s+\d{1,2}:\d{2}",
        q,
        re.I,
    ):
        return
    request = re.search(
        r'\b(?:(not\s+(?:on|using)|except|excluding|without|on|using|for)\s+)?(?:route|line)(?:[_ ]id)?\s+[“"\x27]?([A-Za-z0-9_-]+)\b',
        q,
        re.I,
    )
    if not request:
        return tr
    key = request[2].lower()
    if key in (
        "records",
        "type",
        "or",
        "of",
        "with",
        "in",
        "on",
        "table",
        "and",
        "ids",
        "id",
        "field",
        "file",
        "is",
        "only",
    ):
        return tr
    options = {rid for rid in set(tr.route_id) if rid.casefold() == key}
    for item in feed.rows("routes"):
        if key in {
            str(item.get(k, "")).casefold() for k in ("route_id", "route_short_name")
        }:
            options.add(item["route_id"])
    if len(options) != 1:
        return
    mask = tr.route_id.isin(options)
    reverse = (
        (request[1] or "").lower().startswith(("not", "without", "except", "excluding"))
    )
    if reverse:
        mask = ~mask
    out.say(("Omitting" if reverse else "Selecting") + " route " + next(iter(options)))
    feed.cite(
        out,
        "trips",
        f"{int(mask.sum())} matching rows",
        "route_id filter " + request[0],
    )
    return tr.loc[mask]


def facts(feed, q, c, all_sources):
    low = q.lower()

    def asks(s):
        return bool(re.search(s, low))

    out = Summary()
    days = dates(q, c)
    if asks(r"\bfare\w*|tickets?|cost of (?:the |a )?(?:trip|journey)|ticket price"):
        return absent(feed, "fares")
    if asks(
        r"transfer[ _]time|in.seat|aboard|on.?board|through (?:pair|trip|transfer)|stay on|change (?:train|vehicle)|alight"
    ):
        x = transfer(feed, q, c)
        if x:
            return x
    if asks(
        r"outage|real.time|live|on.time|actual(?:ly)? (?:run|operat|arrival)|delayed|track.*running|lift.*(?:working|at the moment)"
    ) and not asks("without|remov|exclu|path remains|recalculate"):
        if not any(
            re.search(r"real.?time|\.pb$|vehicle.?position|alert", p.name, re.I)
            for p in all_sources.values()
        ):
            return absent(feed, "status")
    if (
        asks("agency|time.?zone|publish|who operates|who runs")
        and "agency" in feed.files
        and not asks("utc|overnight|midnight")
    ):
        for item in feed.rows("agency"):
            zone = item.get("agency_timezone", "")
            out.say(
                f"{item.get('agency_name', 'Unnamed agency')} lists {zone}"
                + (" at " + item["agency_url"] if item.get("agency_url") else "")
            )
            feed.cite(
                out,
                "agency",
                pretty({k: v for k, v in item.items() if k != "_line"}),
                item,
            )
            if zone:
                for day in sorted(set(days or feed.ranges)):
                    instant = dt.datetime.combine(
                        day, dt.time(12), tzinfo=ZoneInfo(zone)
                    )
                    out.say(
                        f"At midday on {day} this is {instant:%Z} (UTC{instant:%z})"
                    )
        return out.finish()
    if (
        asks(r"shapes\.txt|shape[ _]ids?|shape points|geometry points")
        and "shapes" in feed.files
    ):
        shape = feed.frame("shapes")
        note = f"{len(shape)} vertices grouped into {shape.shape_id.nunique()} shape IDs. Vertices trace routes and cannot be counted as boarding locations"
        out.say(note)
        feed.cite(out, "shapes", note, "shape_id, shape_pt_sequence")
        return out.finish()
    if (
        asks(r"pathway|traversal")
        and asks(r"\bzero\b|\b0\b|instant")
        and "pathways" in feed.files
    ):
        pw = feed.frame("pathways")
        times = pd.to_numeric(pw.traversal_time, errors="coerce")
        zero = pw.loc[times.eq(0)]
        msg = f"{len(zero)} of {len(pw)} pathways have explicit zero seconds, {int(times.isna().sum())} have no numeric time. Keep zero as the graph cost. It does not prove instantaneous physical movement"
        out.say(msg)
        feed.cite(out, "pathways", msg, "traversal_time, all rows")
        if len(zero):
            out.say("Examples include " + display(zero.pathway_id, 3))
        return out.finish()
    if (
        asks("stop|location.type")
        and asks(
            "location.type|how many rows|composition|break.?down|row count|categor|boarding point|count.*record"
        )
        and not asks("within|radius|wheelchair|parent station")
        and feed.stops
    ):
        group = Counter(role(v) for v in feed.stops.values())
        msg = f"{len(feed.stops)} stop table records. " + ", ".join(
            f"{ROLES[int(k)]} ({k}): {n}" for k, n in sorted(group.items())
        )
        out.say(msg)
        out.say(
            f"Only {group['0']} are platform or stop records. Treating every row as such would overcount by {len(feed.stops) - group['0']}"
        )
        feed.cite(out, "stops", msg, "location_type, blank included with 0")
        return out.finish()
    if asks(r"route[ _]type") and "routes" in feed.files:
        rt = feed.frame("routes")
        names = (rt.route_short_name + " " + rt.route_long_name).str.lower()
        split = None
        for word in re.findall(r"\b[a-z]{4,}\b", low):
            if word in (
                "route",
                "type",
                "buses",
                "trains",
                "stop",
                "service",
                "name",
                "short",
                "long",
            ):
                continue
            option = names.str.contains(word, regex=False)
            if option.any() and not option.all():
                split = (word, option)
                break
        category = rt.route_type.value_counts().to_dict()
        out.say(f"{len(rt)} routes split by route_type: {pretty(category)}")
        feed.cite(out, "routes", pretty(category), "route_type")
        if split:
            key, sel = split
            a = set(rt.route_type[sel])
            b = set(rt.route_type[~sel])
            shared = a & b
            detail = f"{int(sel.sum())} routes have “{key}” in the short or long name ({display(sorted(a))}). The other {int((~sel).sum())} use {display(sorted(b))}"
            out.say(detail)
            feed.cite(
                out, "routes", detail, "route_short_name, route_long_name, route_type"
            )
            if shared:
                out.say(
                    "The groups share "
                    + display(sorted(shared))
                    + ". Filter route names or route IDs instead of relying on the mode code alone"
                )
        return out.finish(
            not split and bool(asks("exclude|remove|filter|keep|distinguish"))
        )
    if (
        asks(r"wheelchair|bikes?|bicycle|cycling|cycle|accessible")
        and asks("trip|vehicle|train|bus|bikes?|bicycle|cycling|cycle")
        and not asks("child|parent|station record|entrance|platform flag|inherit")
    ):
        selected = feed.named(q, c)
        tr = feed.frame("trips")
        if selected and not asks("how many|count|prohibit.*trip[s]|total"):
            kind = re.search(r"\b(?:that|this|the|selected)\s+([\w-]+)\s+trip\b", low)
            if kind:
                m = re.search(
                    r"\b" + re.escape(kind[1]) + r"\s+trip[: ]+(\S+)", c, re.I
                )
                if m and m[1].strip(".,") in selected:
                    selected = [m[1].strip(".,")]
            active = feed.indicate(out, days[0])[3] if days else None
            for t in selected[:4]:
                r = tr[tr.trip_id == t]
                if len(r) != 1:
                    continue
                v = r.iloc[0]
                data = []
                for key, title in [
                    ("bikes_allowed", "bicycles"),
                    ("wheelchair_accessible", "wheelchair"),
                ]:
                    code = normflag(v.get(key))
                    status = {
                        "0": "unknown",
                        "1": "allowed",
                        "2": "not accommodated",
                    }.get(code, "unknown")
                    data.append(f"{title} {code} ({status})")
                if active is not None:
                    data.append(
                        f"{v.service_id} is "
                        + ("active" if v.service_id in active else "inactive")
                        + f" on {days[0]}"
                    )
                desc = f"{t}: " + ", ".join(data)
                feed.cite(out, "trips", desc, "row " + str(r.index[0]))
                out.say(desc)
            return out.finish()
    if asks(
        r"\butc\b|\bgmt\b|universal time|local|clock|midnight|overnight|service day|end.to.end|duration|how long|journey|calendar date|extended hour|service date|24:|25:|26:"
    ):
        tids = feed.named(q, c)
        if tids and not asks("how many|count|all trips|end.date|exceptions? added"):
            x = overnight(feed, q, c, days, tids)
            if x:
                return x
    if asks(
        "level|lift|station|path|step.free|platform|entrance|in either|both direction|nearest|closest|straight.line|within|radius|wheelchair|gate|buffer|safety margin|slack|mode|time|accessible|bidirectional|fastest|travel|shortest|walk"
    ):
        x = station(feed, q, c)
        if x:
            return x
    if (
        asks(
            r"last service|end[ _]date|latest|expir|valid (?:until|through)|how far (?:out|ahead)|calendar range|feed coverage"
        )
        and feed.ranges
    ):
        early, late = feed.ranges
        note = f"The scheduled range is {early} through {late}, inclusive"
        out.say(note)
        feed.cite(
            out,
            "calendar" if "calendar" in feed.files else "calendar_dates",
            note,
            "date bounds",
        )
        ex = feed.frame("calendar_dates")
        if not ex.empty:
            d = read_day(ex.date.max())
            out.say(f"Latest listed exception is {d}")
            feed.cite(out, "calendar_dates", str(d), "maximum date")
        out.say(
            "No service after the last supplied dates can be confirmed from this release"
        )
        return out.finish()
    if days and asks(
        r"trips?|service|exception|bikes?|bicycle|weekly|operat|calendar|running|remain|active|cancel|schedules?"
    ):
        tr = trip_scope(feed, out, q, c)
        if tr is None or not {"calendar", "calendar_dates"} & feed.files.keys():
            return
        for d in days[:3]:
            normal, added, removed, active = feed.indicate(out, d)
            baseline = int(tr.service_id.isin(normal).sum())
            rows = tr[tr.service_id.isin(active)]
            n = len(rows)
            summary = f"{d:%A %Y-%m-%d}: {n} active trip rows out of {len(tr)}, with {len(tr) - n} inactive. Regular calendar alone gives {baseline}, a net change of {signed(n - baseline)} after exceptions"
            out.say(summary)
            out.say(
                f"Removed {display(sorted(removed))}, added {display(sorted(added))}. Active service IDs and trip counts: {pretty(rows.service_id.value_counts().head(16).to_dict()) or 'no trips'}"
            )
            feed.cite(
                out,
                "trips",
                summary,
                "service_id matched to active calendar IDs for " + str(d),
            )
            if asks("bike|cycle|wheelchair"):
                for field, title in [
                    ("bikes_allowed", "bikes"),
                    ("wheelchair_accessible", "wheelchairs"),
                ]:
                    if field not in tr or (
                        title == "wheelchairs" and not asks("wheelchair")
                    ):
                        continue
                    count = int(rows[field].eq("2").sum())
                    total = int(tr[field].eq("2").sum())
                    detail = f"{title}: {count} active trips explicitly prohibit them (flag 2), against {total} in the full table. {int(rows[field].eq('1').sum())} explicitly permit them. Blank and 0 mean unspecified"
                    out.say(detail)
                    feed.cite(out, "trips", detail, field + " grouped by service_id")
        return out.finish()
    if asks("how many trips|trip (?:rows|records|table)|trips.txt") and feed.tripids:
        tr = trip_scope(feed, out, q, c)
        if tr is None:
            return
        msg = f"{len(tr)} rows and {tr.trip_id.nunique()} distinct trip IDs. A trip definition is not a guarantee it operates on every day"
        out.say(msg)
        feed.cite(out, "trips", msg, "trip_id")
        return out.finish(
            bool(asks("day|date|active|weekday|weekend|week|bicycle|bike|wheelchair"))
        )
    return None
