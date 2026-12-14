# SPDX-License-Identifier: Apache-2.0
"""Cross-feed schedule queries with explicit stop clusters, route labels and cutoffs."""

import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import timedelta
from functools import lru_cache

from .core import Summary, fold, pretty
from .timetable import DAYS, clock, dates, display, read_day, seconds


def numeral(word):
    msg = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty".split()
    if word.isdigit():
        return int(word)
    if word.lower() in msg:
        return msg.index(word.lower())


def shorthand(s):
    return fold(s).replace(" ", "")


def label(z):
    return z.short.rsplit(".", 1)[0]


def feed_pair(feeds, q):
    ranks = []
    for idx, z in enumerate(feeds):
        names = [label(z), re.split(r"[-_ .]", label(z))[-1]]
        for item in z.rows("agency"):
            names.extend([item.get("agency_name", ""), item.get("agency_id", "")])
        markers = [
            r"\b(?:feed|operator|archive|gtfs)\s+" + re.escape(v) + r"\b"
            for v in names
            if v
        ]
        markers.extend(r"\b" + re.escape(v) + r"\b" for v in names if len(v) > 3)
        if idx < 3:
            markers.append(
                r"\b(?:"
                + ["first|1st", "second|2nd", "third|3rd"][idx]
                + r") (?:archive|feed|gtfs|operator)\b"
            )
        positions = [m.start() for s in markers if (m := re.search(s, q, re.I))]
        ranks.append((min(positions, default=len(q) + 1), idx))
    return [feeds[i] for _, i in sorted(ranks)]


def metadata(feeds, q, c):
    out = Summary()

    def ask(p):
        return re.search(p, q, re.I)

    if ask(r"\bfare|free|price|cost|ticket") and not ask("step.free"):
        for z in feeds:
            present = sorted(s for s in z.files if s.startswith("fare"))
            if present:
                return
            sid = z.files["routes"][0]
            fields = display(sorted(z.files), 24)
            out.cite(sid, z.short + " ZIP table inventory", fields)
        out.say(
            "No supplied operator archive provides fare prices or rules. The timetable can establish a connection, but cannot give the ticket price or whether it is free. Check current operator tariffs, fare zones and transfer rules"
        )
        return out.finish()
    if ask("wheelchair|accessible|accessibility"):
        for z in feeds:
            facts = []
            for key, flag in [
                ("stops", "wheelchair_boarding"),
                ("trips", "wheelchair_accessible"),
            ]:
                df = z.frame(key)
                desc = (
                    f"{flag} counts {pretty(df[flag].value_counts().to_dict())}"
                    if flag in df
                    else f"{flag} absent"
                )
                z.cite(out, key, desc, "header and flags")
                facts.append(desc)
            out.say(label(z) + ": " + ", ".join(facts))
        out.say(
            "Confirm accessibility of both boarding points and the trip vehicle. Missing fields, blank values and code 0 cannot guarantee suitability or prove exclusion"
        )
        return out.finish()
    if ask(
        "tomorrow|calendar|another day|another date|other dates?|weekday|next day|validity|valid.*date|following day"
    ):
        on = dates(q, c)
        if on and ask("tomorrow|following day|next day"):
            on.insert(0, on[0] + timedelta(days=1))
        for z in feeds:
            windows = Counter()
            for row in z.rows("calendar"):
                flags = "/".join(k[:3] for k in DAYS if row.get(k) == "1")
                windows[(row["start_date"], row["end_date"], flags)] += 1
            info = display(
                [
                    f"{n} rows {read_day(a)} to {read_day(b)} ({w})"
                    for (a, b, w), n in windows.items()
                ],
                5,
            )
            if not windows and "calendar_dates" not in z.files:
                return
            z.cite(out, "calendar", info, "start_date, end_date and weekday flags")
            out.say(
                f"{label(z)}: {info}. calendar_dates.txt "
                + ("included" if "calendar_dates" in z.files else "absent")
            )
            out.cite(
                z.files["trips"][0],
                z.short + " ZIP inventory",
                display(sorted(z.files), 25),
            )
            for day in on[:2]:
                _, _, _, active = z.indicate(out, day)
                n = z.frame("trips").service_id.isin(active).sum()
                out.say(f"{day}: {n} trips scheduled in {label(z)}")
                z.cite(out, "trips", f"{n} rows for active IDs on {day}", "service_id")
        out.say(
            "Weekly flags apply only between the inclusive start and end dates. Equal start and end dates constrain a pattern to one day, regardless of which weekday flags are set"
        )
        return out.finish()
    if ask("route") and ask(
        r"enough|complet|additional|add\b|contribut|miss|route IDs?|distinct routes?|how many routes?|union"
    ):
        order = feed_pair(feeds, q)
        by_feed = {z: set(z.frame("routes").route_id) for z in order}
        all_routes = set.union(*by_feed.values())
        for z, values in by_feed.items():
            detail = (
                f"{label(z)} has {len(values)} route IDs ({display(sorted(values))})"
            )
            out.say(detail)
            z.cite(out, "routes", detail, "distinct route_id")
            names = list(z.frame("agency").get("agency_name", []))
            if names:
                z.cite(out, "agency", display(names), "agency_name")
        out.say(
            f"Union: {len(all_routes)} distinct route labels. A repeated identifier across operators is not a guaranteed physical match"
        )
        for z, values in by_feed.items():
            added = all_routes - values
            out.say(
                f"With {label(z)} alone, {len(added)} missing IDs: {display(sorted(added), 25)}"
            )
        return out.finish()
    if (
        ask("stop")
        and ask(
            "physical|unique|distinct|how many|exceed|more|less|fewer|count|difference"
        )
        and not ask(
            "depart|arriv|airport|board|connection|route|transfer|trip|buses|first bus|last bus"
        )
    ):
        order = feed_pair(feeds, q)
        coords = set()
        names = set()
        ids = set()
        counts = []
        has_parent = False
        aliases = []
        for z in order:
            n = len(z.stops)
            counts.append(n)
            z.cite(
                out,
                "stops",
                f"{n} identifiers, {len(z.frame('stops'))} rows",
                "stop_id, stop_lat, stop_lon, stop_name",
            )
            out.say(f"{label(z)} has {n} distinct stop IDs")
            ids.update(z.stops)
            for k, row in z.stops.items():
                pt = (row.get("stop_lat"), row.get("stop_lon"))
                if all(pt):
                    coords.add(pt)
                names.add(fold(row.get("stop_name", "")))
                if row.get("parent_station"):
                    has_parent = True
                if k[-1:].isalpha() and k[:-1] in z.stops:
                    aliases.append(k)
        if len(order) >= 2:
            d = counts[0] - counts[1]
            out.say(
                f"{label(order[0])} has {abs(d)} "
                + ("more" if d >= 0 else "fewer")
                + f" than {label(order[1])}"
            )
        out.say(
            f"{sum(counts)} feed-scoped IDs give {len(ids)} unique identifier strings, {len(names)} normalized names and {len(coords)} distinct coordinate pairs. A stop ID is local to a feed. Repeated names or coordinates need not describe the same boarding location"
        )
        if aliases:
            out.say(
                "Examples of related-looking codes include "
                + display(aliases[:4])
                + ". A suffix alone is insufficient to collapse records"
            )
        if not has_parent:
            out.say("No parent links are supplied to identify physical station groups")
        return out.finish()
    return None


@dataclass(frozen=True)
class Ride:
    feed: object
    trip: str
    route: str
    service: str
    values: tuple


@dataclass(frozen=True)
class Leg:
    ride: Ride
    origin: int
    dest: int
    delay: int = 0

    @property
    def dep(self):
        return self.ride.values[self.origin][2] + self.delay

    @property
    def arr(self):
        return self.ride.values[self.dest][1] + self.delay

    def evidence(self, out):
        z = self.ride.feed
        a, b = [self.ride.values[i] for i in (self.origin, self.dest)]
        z.cite(
            out,
            "trips",
            f"route {self.ride.route}, service {self.ride.service}",
            "trip_id=" + self.ride.trip,
        )
        z.cite(
            out,
            "stop_times",
            f"{a[0]} departure {clock(a[2])}, {b[0]} arrival {clock(b[1])}. Pickup and drop-off permitted"
            + (
                " with missing times imputed from adjacent records"
                if a[-1] or b[-1]
                else ""
            ),
            f"trip_id={self.ride.trip}, rows {a[3]} and {b[3]}",
        )

    def show(self):
        a, b = [self.ride.values[i][0] for i in (self.origin, self.dest)]
        return (
            f"{self.ride.route} ({self.ride.trip}): {a} {clock(self.dep)} → {b} {clock(self.arr)}"
            + (f" including {self.delay / 60:g} min delay" if self.delay else "")
        )


@lru_cache(6)
def rides(z):
    groups = defaultdict(list)
    mapping = {r["trip_id"]: (r["route_id"], r["service_id"]) for r in z.rows("trips")}
    for r in z.rows("stop_times"):
        key = r["trip_id"]
        if key in mapping:
            groups[key].append(r)
    built = []
    for key, rows in groups.items():
        items = []
        for v in sorted(rows, key=lambda r: int(r["stop_sequence"])):
            if v["stop_id"] not in z.stops:
                continue
            st = z.stops[v["stop_id"]]["stop_name"].strip()
            a, b = seconds(v.get("arrival_time")), seconds(v.get("departure_time"))
            items.append(
                (
                    st,
                    a if a is not None else b,
                    b if b is not None else a,
                    v["_line"],
                    v.get("pickup_type") != "1",
                    v.get("drop_off_type") != "1",
                    a is None and b is None,
                )
            )
        if not items:
            continue
        first = next((a[1] for a in items if a[1] is not None), None)
        if first is None:
            continue
        events = []
        for rec in items:
            if rec[-1]:
                rec = (rec[0], first, first, *rec[3:])
            first = rec[2]
            events.append(rec)
        built.append(Ride(z, key, *mapping[key], tuple(events)))
    return built


def labels(feeds, q):
    choices = {}
    for z in feeds:
        for route in z.rows("routes"):
            for name in (route.get("route_id"), route.get("route_short_name")):
                if not name:
                    continue
                for hit in re.finditer(
                    r"(?<!\w)" + re.escape(name) + r"(?!\w)", q, re.I
                ):
                    if name.isdigit() and not re.search(
                        r"(?:route|line|bus)\s+$", q[: hit.start()], re.I
                    ):
                        continue
                    if len(name) == 1 and not re.search(
                        r"(?:route|line|bus)\s+$", q[: hit.start()], re.I
                    ):
                        continue
                    choices[hit.start()] = route["route_id"]
    return list(dict.fromkeys(choices[k] for k in sorted(choices)))


def names(feeds, q):
    d = defaultdict(set)
    for z in feeds:
        for rec in z.stops.values():
            label = rec["stop_name"].strip()
            if label:
                d[shorthand(label)].add(label)
    target = fold(q)
    hits = []
    for group in d.values():
        for name in group:
            s = fold(name)
            if len(s) < 3 or s in {
                "airport",
                "station",
                "city",
                "park",
                "street",
                "stop",
                "bus",
                "main",
                "terminal",
            }:
                continue
            for m in re.finditer(r"\b" + re.escape(s) + r"\b", target):
                hits.append((m.start(), -len(s), group))
    used = []
    stop = -1
    for pos, length, group in sorted(hits, key=lambda hit: hit[:2]):
        if pos >= stop and group not in used:
            used.append(group)
            stop = pos - length
    return used, d


def between(alltrips, begin, finish=None, shift=None):
    legs = []
    for trip in alltrips:
        delay = shift(trip) if shift else 0
        for i, e in enumerate(trip.values[:-1]):
            if e[0] not in begin or not e[4]:
                continue
            for j in range(i + 1, len(trip.values)):
                event = trip.values[j]
                if (
                    (finish is None or event[0] in finish)
                    and event[5]
                    and event[1] >= e[2]
                ):
                    legs.append(Leg(trip, i, j, delay))
                    break
    return sorted(legs, key=lambda x: (x.dep, x.arr, x.ride.route))


def plan(trips, stops, min_gap, delay=None):
    paths = [(ride,) for ride in between(trips, stops[0], stops[-1], delay)]
    if len(stops) == 3:
        second = between(trips, stops[1], stops[2], delay)
        for first in between(trips, stops[0], stops[1], delay):
            viable = [
                v
                for v in second
                if v.dep - first.arr >= min_gap and v.ride is not first.ride
            ]
            if viable:
                paths.append((first, min(viable, key=lambda x: x.arr)))
    return paths


def solve(q, c, feeds):
    out = metadata(feeds, q, c)
    if out:
        return out
    out = Summary()

    def ask(p):
        return re.search(p, q, re.I)

    day = dates(q, c)
    trips = []
    for z in feeds:
        if day and ("calendar" in z.files or "calendar_dates" in z.files):
            svc = z.indicate(out, day[0])[-1]
            trips.extend(t for t in rides(z) if t.service in svc)
        else:
            trips.extend(rides(z))
    if not trips:
        return
    requests = labels(feeds, q)
    if not requests and ask(r"\b(?:bus|route|line)\s+[a-z]{0,3}\d+[a-z]?\b(?!:)"):
        return
    if ask(r"\b(?:exclude|excluding|other than|not on)\s+(?:line|bus|route)\b"):
        return
    clocks = [
        seconds(v.replace(".", ":"))
        for v in re.findall(r"\b\d{1,2}[:.]\d{2}(?::\d{2})?\b", q)
    ]
    clocks = [v for v in clocks if v is not None]
    groups, table = names(feeds, q)
    # A named interchange may allow several signed names to be treated as a single transfer point.
    chain = []
    for material in [c, q]:
        for line in re.split(r"[\n;]|\.\s+", material):
            if not re.search("→|->", line):
                continue
            groups_line = re.split(r"\s*(?:→|->)\s*", line)
            legs = []
            for part in groups_line:
                cluster = set()
                for option in part.split("/"):
                    key = shorthand(option)
                    if key in table:
                        cluster.update(table[key])
                    else:
                        candidates = [
                            k
                            for k in table
                            if len(k) > 3 and (key.startswith(k) or key.endswith(k))
                        ]
                        if candidates:
                            cluster.update(table[max(candidates, key=len)])
                if not cluster:
                    break
                legs.append(cluster)
            if len(legs) == len(groups_line) and len(legs) in (2, 3):
                chain = legs
                break
        if chain:
            break
    if not chain and len(groups) == 3 and ask("transfer|interchange|connect| via "):
        chain = groups
    if chain:
        duration = re.search(
            r"(?:at least|minimum(?: of)?|require[sd]?|allow)\s+(\w+)[ -]*(?:min|minute)",
            c + " " + q,
            re.I,
        )
        gap = numeral(duration[1]) if duration else 0
        if gap is None:
            return
        wait = 60 * gap
        late = ask(
            r"(\w+)[ -]+minutes?\s+(?:late|behind)|delay(?:ed)?\s+(?:by\s+)?(\w+)[ -]+minute"
        )
        shift = None
        if late and requests and clocks:
            mins = numeral(late[1] or late[2])
            if mins is None:
                return

            def shift(t):
                return (
                    mins * 60
                    if t.route == requests[0] and t.values[0][2] == clocks[0]
                    else 0
                )

        if (
            len(chain) == 3
            and len(requests) >= 2
            and len(clocks) >= 2
            and not late
            and ask("transfer|connect|make|catch")
        ):
            incoming = [
                a
                for a in between(trips, chain[0], chain[1])
                if a.ride.route == requests[0] and a.arr == clocks[0]
            ]
            onward = between(trips, chain[1], chain[-1])
            next_bus = [
                l for l in onward if l.ride.route == requests[1] and l.dep == clocks[1]
            ]
            if not incoming or not next_bus:
                return
            for x in (incoming[0], next_bus[0]):
                x.evidence(out)
            elapsed = next_bus[0].dep - incoming[0].arr
            out.say(
                f"{incoming[0].show()}. {next_bus[0].show()}. The {elapsed / 60:g} min gap "
                + ("meets" if elapsed >= wait else "fails")
                + f" the minimum of {gap} minutes. First permitted departure time is {clock(incoming[0].arr + wait)}"
            )
            later = [v for v in onward if v.dep >= incoming[0].arr + wait]
            if later:
                best = min(later, key=lambda x: x.arr)
                best.evidence(out)
                out.say("Earliest legal arrival uses " + best.show())
            return out.finish()
        options = plan(trips, chain, wait, shift)
        if shift and not any(shift(t) for t in trips):
            return
        deadline = (
            clocks[-1]
            if clocks
            and (
                ask(
                    "by [0-9]|deadline|before [0-9]|no later|latest|reach .* by|arrive .* by"
                )
                or late
                and len(clocks) > 1
            )
            else None
        )
        earliest = (
            clocks[0]
            if clocks and not late and (len(clocks) > 1 or not deadline)
            else 0
        )
        viable = [
            v
            for v in options
            if v[0].dep >= earliest and (deadline is None or v[-1].arr <= deadline)
        ]
        if not viable and not options:
            return
        if viable:
            chosen = min(
                viable,
                key=(lambda p: (-p[0].dep, p[-1].arr))
                if deadline
                else (lambda p: (p[-1].arr, len(p), -p[0].dep)),
            )
            if deadline:
                out.say(
                    f"The latest feasible departure is {clock(chosen[0].dep)} to arrive by {clock(deadline)}"
                )
            else:
                out.say(
                    f"The earliest arrival for departures from {clock(earliest)} is {clock(chosen[-1].arr)}"
                )
        else:
            candidates = [v for v in options if v[0].dep >= earliest]
            if not candidates:
                return
            chosen = min(candidates, key=lambda p: p[-1].arr)
            out.say(
                "No itinerary meets the time constraint with this stop grouping. The earliest alternative follows"
            )
        for x in chosen:
            out.say(x.show())
            x.evidence(out)
        if len(chosen) > 1:
            out.say(
                f"Allow {(chosen[1].dep - chosen[0].arr) / 60:g} minutes at the transfer, minimum {gap}"
            )
        out.say(f"Elapsed time {(chosen[-1].arr - chosen[0].dep) / 60:g} minutes")
        if late and len(chain) == 3:
            delayed = [r for r in between(trips, chain[0], chain[1], shift) if r.delay]
            if delayed:
                first = delayed[0]
                first.evidence(out)
                out.say(
                    f"Delayed option {first.show()} can connect from {clock(first.arr + wait)}"
                )
                onward = [
                    r
                    for r in between(trips, chain[1], chain[2])
                    if r.dep >= first.arr + wait
                ]
                if onward:
                    best = min(onward, key=lambda x: x.arr)
                    out.say("Earliest onward arrival uses " + best.show())
                    best.evidence(out)
        return out.finish()
    if not groups:
        return
    if not ask(
        "depart|arriv|route|bus|goes|connect|first|last|service|times?|earliest|trip|ride|journey|schedule|airport|board|direct|travel|from"
    ):
        return
    target = groups[1] if len(groups) >= 2 else None
    if not target and ask(r"airport|airfield|terminal"):
        target = {
            s
            for nameset in table.values()
            for s in nameset
            if re.search(
                r"airport|a[eé]roport|flughafen|aeropuerto|luchthaven|lotnisko|international airport|\b[A-Z]{1,2}IA(?:\s|\d|$)",
                s,
                re.I,
            )
        }
        if not target:
            return
    if target is None and ask(
        r"\b(?:toward[s]?|to)\s+(?!\d|before|but|and|the end|and including)\w+"
    ):
        return
    trips = [t for t in trips if not requests or t.route in requests]
    legs = between(trips, groups[0], target)
    if not legs:
        return
    origin = display(sorted(groups[0]), 2)
    if (
        (len(requests) > 1 or ask("compare|direct|fastest|which departure"))
        and target
        and not ask("how many|number of|count")
    ):
        found = []
        for route in requests or sorted({v.ride.route for v in legs}):
            valid = [
                v
                for v in legs
                if v.ride.route == route and (not clocks or v.dep >= clocks[0])
            ]
            if not valid:
                out.say(f"No later qualifying departure found on {route}")
                continue
            first = valid[0]
            found.append(first)
            out.say(first.show())
            first.evidence(out)
        if found:
            winner = min(found, key=lambda x: x.arr)
            out.say(
                f"Earliest arrival among those first departures is {winner.ride.route} at {clock(winner.arr)}"
            )
            if len(found) == 2:
                out.say(
                    f"The arrivals differ by {abs(found[1].arr - found[0].arr) / 60:g} min"
                )
        return out.finish()
    if len(clocks) == 1:
        if ask(r"before |until |earlier than "):
            legs = [v for v in legs if v.dep < clocks[0]]
        elif ask(r"at or after |from |after |later than "):
            legs = [v for v in legs if v.dep >= clocks[0]]
    if len(clocks) > 1:
        inclusive = ask(r"inclusive|including|through|to and including") and not ask(
            "excluding|not including|before"
        )
        legs = [
            v
            for v in legs
            if clocks[0] <= v.dep
            and (v.dep <= clocks[1] if inclusive else v.dep < clocks[1])
        ]
    if not legs:
        return
    lines = [f"{clock(v.dep)} {v.ride.route}" for v in legs]
    out.say(
        f"{len(legs)} departures from {origin}"
        + (f" with later service to {display(sorted(target), 4)}" if target else "")
        + f". First {lines[0]}, last {lines[-1]}"
    )
    if len(legs) < 38:
        out.say(display(lines, 38))
    else:
        out.say("By route: " + pretty(Counter(l.ride.route for l in legs)))
    for l in legs if len(legs) <= 12 else [legs[0], legs[-1]]:
        l.evidence(out)
    for z in feeds:
        match = [x for x in legs if x.ride.feed is z]
        if match:
            z.cite(
                out,
                "stop_times",
                f"{len(match)} qualifying departures, direction established using stop_sequence",
                f"{origin} departures with pickup allowed, grouped by trip_id",
            )
    return out.finish()
