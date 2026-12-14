# SPDX-License-Identifier: Apache-2.0
"""Calculate on the original meter labels. A label day and a physical day need not coincide."""

import itertools
import re
from functools import lru_cache

import numpy as np
import pandas as pd

from .common import (
    MONTHS,
    NUM,
    Result,
    catalogue,
    dates,
    fmt,
    header_rows,
    norm_num,
    probe,
    ratio,
    sig,
    sources_of,
    strings,
    time_labels,
    yrs,
)


# Column identity comes from the header. Never equate column ordinal to meter number.
def identify(src):
    candidates = []
    for sid, p in sources_of(src, "csv", "tsv", "txt"):
        h, r, sep = probe(*sig(p))
        if (
            len(h) < 3
            or len(h) != len(r)
            or not re.match(r"^\d{4}-\d\d-\d\d[ T]\d\d:", r[0])
        ):
            continue
        ids = [re.fullmatch(r"([A-Za-z]{1,16})[-_ ]?(\d+)", k) for k in h[1:]]
        if (
            not all(ids)
            or len({m[1] for m in ids}) != 1
            or len({int(m[2]) for m in ids}) != len(ids)
        ):
            continue
        candidates.append(
            (
                sid,
                p,
                tuple(h[1:]),
                sep,
                ids[0][1],
                dict((int(m[2]), n) for m, n in zip(ids, h[1:])),
            )
        )
    return candidates[0] if len(candidates) == 1 else None


@lru_cache(2)
def readings(path, stamp, size, sep, cols):
    if size > 200_000_000:
        raise ValueError
    dat = pd.read_csv(
        path,
        sep=sep,
        encoding="utf-8-sig",
        decimal="," if sep == ";" else ".",
        header=0,
        names=["label", *cols],
        low_memory=False,
    )
    if len(dat) < 3:
        raise ValueError
    clock = pd.to_datetime(dat.pop("label"), format="mixed")
    if clock.isna().any() or not clock.is_monotonic_increasing:
        raise ValueError
    if not all(pd.api.types.is_numeric_dtype(dat[k]) for k in cols):
        for k in cols:
            dat[k] = pd.to_numeric(
                dat[k].astype(str).str.replace(",", ".", regex=False)
            )
    spans = clock.diff().dropna().dt.total_seconds()
    seconds = spans.median()
    if seconds <= 0 or ((spans == seconds).mean() < 0.90):
        raise ValueError
    return dat, clock, int(seconds), clock.dt.strftime("%Y-%m-%d")


def metadata_for(sources):
    info = {}
    for sid, doc in catalogue(sources):
        for k, v in strings(doc):
            for sentence in re.split(r"(?<=[.!?])\s+", v):
                for role, pat in {
                    "power": r"\bkW\b",
                    "creation": r"creat|before.*zero|client.*zero|zero.*client",
                    "summer": r"\bmarch\b|spring",
                    "winter": r"\boctober\b|autumn|fall back",
                    "delimiter": r"comma|decimal|separat",
                    "complete": r"missing",
                    "description": r"consumption|electricity|clients?",
                }.items():
                    if role not in info and re.search(pat, sentence, re.I):
                        info[role] = (sid, "JSON " + k, sentence[:350])
    return info


def answer(question, context, sources, spec):
    sid, path, cols, sep, prefix, byid = spec
    info = metadata_for(sources)
    if "power" not in info:
        return
    allvals, clock, dt_sec, day = readings(*sig(path), sep, cols)
    result = Result()
    result.cite(*info["power"])
    q = question.lower()

    def has(expr):
        return re.search(expr, q, re.I)

    valunit = dt_sec / 3600
    labels = clock.dt.strftime("%H:%M")
    clients = (
        r"(?:client|customer|consumer|user|meter|load series|household|series|column|kunde|zähler|"
        + re.escape(prefix)
        + ")"
    )

    def parse_clients(s):
        out = []
        for hit in re.finditer(
            r"\b"
            + clients
            + r"s?(?:\s*(?:no\.?|id|number|#))?[_ -]*(\d+(?:(?:(?:\s*,\s*|\s+(?:and|und|&|or)\s+))\d+)*)(?![-:\d]|\.\d)",
            s,
            re.I,
        ):
            for v in re.findall(r"\d+", hit[1]):
                if int(v) not in byid:
                    raise LookupError
                if byid[int(v)] not in out:
                    out.append(byid[int(v)])
        return out

    try:
        names = parse_clients(question) or parse_clients(context)
    except LookupError:
        return
    chosen = names or list(cols)
    if re.search(r"\b\d{1,2}[/-]\d{1,2}[/-]\d{4}\b", q + " " + context):
        return
    try:
        ds = dates(q) or dates(context)
    except ValueError:
        return
    years = yrs(q)
    times = time_labels(q)
    if len(ds) > 6 or len(chosen) > 48:
        return
    if has(
        r"\b(?:variance|standard deviation|median|quartiles?|percentile|correlat\w*|regression|forecast\w*|predict\w*|extrapolat\w*|interpolat\w*)\b"
    ):
        return
    if has(r"\b(?:exclude|except|omit)\b") and not has(r"zero"):
        return
    if (
        not names
        and has(
            r"\b(?:one|a specific|an individual|this) (?:client|meter|customer|series)\b"
        )
        and not has(r"location|address|coordinate|district|identify")
    ):
        return
    year_mask = clock.dt.year.isin(years) if years else np.ones(len(day), bool)
    mask = day.isin([str(d) for d in ds]) if ds else year_mask
    # Resolve restrictions before aggregating. Intervals are selected by printed labels.
    if isinstance(mask, np.ndarray):
        mask = pd.Series(mask, index=clock.index)
    restrictions = []
    if not ds:
        source_text = q + " " + context.lower()
        months = {
            v
            for name, v in MONTHS.items()
            if re.search(
                r"\b(?:in|for|during|of) " + name + r"\b|\b" + name + r"\s+\d{4}\b",
                source_text,
            )
        }
        quarters = {
            int(v) for v in re.findall(r"\b(?:q|quarter\s*)([1-4])\b", source_text)
        }
        if len(quarters) + len(months) > 1:
            return
        if months:
            mask &= clock.dt.month.isin(months)
            restrictions.append(f"month {next(iter(months))}")
        if quarters:
            mask &= clock.dt.quarter.isin(quarters)
            restrictions.append(f"quarter {next(iter(quarters))}")
    if has(r"\bweekends?\b") and has(r"\bweekdays?\b"):
        return
    if has(r"\bweekends?\b"):
        mask &= clock.dt.weekday >= 5
        restrictions.append("Saturday and Sunday")
    if has(r"\bweekdays?\b"):
        mask &= clock.dt.weekday < 5
        restrictions.append("Monday through Friday")
    if has(
        r"\b(?:morning|evening|night|lunchtime|afternoon|overnight|business hours)\b"
    ) and not has(r"tariff|clock change|dst\b|spring|autumn"):
        return
    window = has(
        r"\b(before|until|after|from|through|at or after)\s+(noon|midnight|[0-2]?\d:\d\d)\b"
    )
    if window and not has(
        r"tariff|per kwh|/kwh|charge|price|first positive|last positive|time change|daylight|dst\b|spring|autumn"
    ):
        if len(times) > 1 or has(r"\bbetween\b"):
            return
        cutoff = {"noon": "12:00", "midnight": "00:00"}.get(
            window[2], window[2].zfill(5)
        )
        if cutoff > "23:59":
            return
        mask &= {
            "before": labels < cutoff,
            "until": labels < cutoff,
            "after": labels > cutoff,
            "from": labels >= cutoff,
            "through": labels <= cutoff,
            "at or after": labels >= cutoff,
        }[window[1]]
        restrictions.append(f"labels {window[1]} {cutoff}")
        times = []
    frame = allvals.loc[mask, chosen]
    if frame.empty or (ds and any((day == str(d)).sum() == 0 for d in ds)):
        return
    span = (
        ", ".join(map(str, ds))
        if ds
        else ", ".join(map(str, years))
        if years
        else "the whole file"
    )
    if restrictions:
        span += ", " + ", ".join(restrictions)
        result.add("Restricted to " + ", ".join(restrictions) + ".")
    where = header_rows(frame) + ", " + ", ".join(chosen)
    n = len(frame)

    def cite_stats():
        result.cite(
            sid,
            where,
            f"{span}, {n} selected labels. Step {dt_sec // 60:g} min. Power sums in kW: "
            + ", ".join(f"{k} {fmt(v)}" for k, v in frame.sum().items()),
        )

    def full_convention():
        return f"The {dt_sec / 60:g}-minute labels imply {fmt(valunit, 8)} hours per reading. Sum kW × interval hours to get kWh. Dates use the printed labels without shifting midnight."

    def quote(rule):
        if rule in info:
            ref = info[rule]
            result.add("Publisher note: " + ref[2])
            result.cite(*ref)

    def empty_word(v):
        return (
            "no readings"
            if not len(v)
            else f"{clock.loc[v.index[0]]} through {clock.loc[v.index[-1]]}"
        )

    def firstlast():
        counts = day.value_counts(sort=False)
        expect = 86400 // dt_sec
        result.add(
            f"{len(day):,} rows from {clock.iloc[0]} to {clock.iloc[-1]}, spaced nominally {dt_sec // 60} minutes apart. {int((counts == expect).sum()):,} of {len(counts):,} dates have {expect} rows. Dates with other counts: "
            + (
                ", ".join(
                    f"{d} ({c})" for d, c in counts[counts != expect].iloc[:8].items()
                )
                or "no exceptions"
            )
            + ".",
            sid,
            f"Timestamp field, rows 2–{len(day) + 1}",
            f"First {clock.iloc[0]}, final {clock.iloc[-1]}, {len(counts)} date groups.",
        )
        if counts.iloc[0] != expect or counts.iloc[-1] != expect:
            result.add(
                "The file starts or stops partway through a label date. Midnight belongs to its printed date."
            )
        for y in years:
            f = clock[clock.dt.year == y]
            if len(f):
                result.add(
                    f"{y} accounts for {len(f):,} labels, {empty_word(f)}.",
                    sid,
                    header_rows(f),
                )

    if has(
        r"\b(?:location|address|district|street|coordinates?|postcode|neighbou?rhood|latitude|longitude|customer names?|identity|identif(?:y|iable).*geogra)"
    ):
        result.add(
            f"The file records a timestamp and {len(cols)} numbered power series ({', '.join(cols[:14])}). There is no location or customer-identity key here. A meter register would be needed to map these columns.",
            sid,
            "Header row 1",
            ", ".join(cols),
        )
        return result.finish()
    if has(r"\b(?:commas?|decimal|digits?|separator|whole number)") and sep == ";":
        nums = re.findall(r"(?<!\d)(\d+,\d+)", q)
        with path.open("r", encoding="utf-8-sig") as stream:
            next(stream)
            for row, text in enumerate(stream, 2):
                fields = text.strip().split(";")
                for k in chosen:
                    raw = fields[cols.index(k) + 1].strip('"')
                    if "," in raw and (
                        (not nums and float(raw.replace(",", ".")) > 0)
                        or any(raw.startswith(n) or n.startswith(raw) for n in nums)
                    ):
                        v = float(raw.replace(",", "."))
                        result.add(
                            f"At {clock.iloc[row - 2]}, {k} records {raw}. Semicolons separate fields and the comma marks the decimal point. This is {v:.7f} kW or {fmt(v * valunit, 6)} kWh for the interval.",
                            sid,
                            f"Row {row}, {k}",
                            raw,
                        )
                        if "delimiter" in info:
                            result.cite(*info["delimiter"])
                        return result.finish()
        return
    if has(r"\b(?:missing|blanks?|empty values|no gaps)") and not times:
        missing = int(frame.isna().sum().sum())
        numzero = int(frame.eq(0).sum().sum())
        result.add(
            f"{span}: {missing} empty values in {frame.size:,} meter cells. {numzero:,} are explicit zeros, including {int((frame == 0).all(axis=1).sum()):,} all-zero labels. Recorded zeros can include placeholders. Completeness of the grid cannot establish actual demand.",
            sid,
            where,
        )
        quote("creation")
        return result.finish()
    if frame.isna().any().any():
        return
    if has(
        r"\b(?:how many|number of|count|list|which)\b.{0,30}\b(?:series|meters?|clients?|consumers?|customers?|columns?)\b"
    ) and not has(
        r"positive|zero|(?:kwh?|power|energy|peak|first|last|largest|highest|greatest|least|lowest|active|rank|maximum|minimum|date)\b"
    ):
        result.add(
            f"There are {len(cols)} meter columns plus one timestamp column. The series are "
            + ", ".join(cols)
            + ". Counts apply to this extract, not necessarily to the publisher’s entire collection.",
            sid,
            "Header, row 1",
        )
        return result.finish()
    predicate = has(
        r"(greater than|more than|higher than|less than|lower than|above|below|at least|at most|>=|<=|>|<)\s*([0-9]+(?:\.\d+)?)\s*kw\b"
    )
    if predicate and has(r"\b(count|number of|how many|percentage|share)\b"):
        if len(chosen) > 1 and not has(r"combined|summed|together"):
            return
        threshold = float(predicate[2])
        series = frame.sum(axis=1)
        test = predicate[1]
        selected = (
            series.ge(threshold)
            if test in ("at least", ">=")
            else series.le(threshold)
            if test in ("at most", "<=")
            else series.lt(threshold)
            if test in ("less than", "lower than", "below", "<")
            else series.gt(threshold)
        )
        matches = int(selected.sum())
        result.add(
            f"{span}, {', '.join(chosen)}: {matches} of {n} readings ({ratio(matches, n)}%) {test} {threshold:g} kW. They cover {fmt(matches * valunit)} nominal hours and {fmt(series.loc[selected].sum() * valunit, 6)} kWh.",
            sid,
            where,
        )
        return result.finish()
    change = has(
        r"daylight|spring|winter|fall back|autumn|extra hour|time change|shift.{0,20}clock|clock.{0,12}(?:back|forward)|repeated|duplicat|elapsed|physical|actual hours|real hours|missing hour|24 hours|dst\b"
    )
    lookup_time = (
        times
        and (ds or has(r"consistent|agree|match|\bfirst\b|\blast\b"))
        and not has(
            r"price|tariff|/kwh|per kwh|budget|daily (?:energy|total)|\bcap\b|consumption on|mean over"
        )
    )
    if change or lookup_time:
        sub = frame[labels.loc[frame.index].isin(times)] if times else frame
        if times and not len(sub):
            return
        result.add(
            f"{span}: {n} recorded labels, {int((frame == 0).all(axis=1).sum())} zero across the selected meters.",
            sid,
            where,
        )
        if change:
            result.add(
                f"A full grid of {86400 // dt_sec} nominal intervals alone cannot establish hours of real elapsed time during a clock change."
            )
            for d in ds:
                rows = frame[day.loc[frame.index] == str(d)]
                result.add(
                    f"{d}: {len(rows)} labels, {int(rows.eq(0).all(axis=1).sum())} all-zero rows and {int(clock.loc[rows.index].duplicated().sum())} duplicate labels.",
                    sid,
                    header_rows(rows),
                )
        if times and len(sub) <= 10:
            for i, row in sub.iterrows():
                result.add(
                    f"{clock.loc[i]}: "
                    + ", ".join(f"{k} {fmt(v)} kW" for k, v in row.items())
                    + ".",
                    sid,
                    f"Row {i + 2}, " + ", ".join(chosen),
                )
        elif times:
            result.partial = True
            result.add(
                f"{len(sub)} labels have a requested clock time. A single reading cannot be selected without a date."
            )
        if change or has("zero|consistent|expect|agree|match|label"):
            quote("summer")
            quote("winter")
            zero = frame.index[frame.eq(0).all(axis=1)]
            if 0 < len(zero) <= 12:
                result.add("Zero labels: " + ", ".join(map(str, clock.loc[zero])) + ".")
            if not info.keys() & {"summer", "winter"} and change:
                result.partial = True
        return result.finish()
    if has(
        r"\b(?:endpoints?|first and last|rows|timestamp range|readings per day|labels per day|start and end|coverage|records per day)\b"
    ) and not has(r"kw|energy|mean|positive|zero|peak|consum"):
        firstlast()
        return result.finish()
    if has(
        r"(?:first|last|earliest|latest|began|started|ends?|clos(?:ed|ure)|shut down).{0,55}(?:positive|report|non.zero|above zero|consumption|power)|(?:positive|non.zero|report).{0,32}(?:first|last|earliest|latest)|closure|shut down"
    ):
        for k in chosen:
            pos = frame[k] > 0
            if not pos.any():
                result.add(f"{k} has no positive values.", sid, where)
                continue
            i, j = frame.index[pos][[0, -1]]
            a, b = frame.index.get_loc(i), n - frame.index.get_loc(j) - 1
            result.add(
                f"{k}: first positive at {clock[i]} ({fmt(frame.at[i, k])} kW), last at {clock[j]} ({fmt(frame.at[j, k])} kW). {a} labels precede and {b} follow, with {int(frame[k].eq(0).sum())} zeros in total.",
                sid,
                f"{where}, positive endpoints at rows {i + 2} and {j + 2}",
            )
        result.add(
            "These labels do not establish when a customer opened or closed an account."
        )
        quote("creation")
        return result.finish()
    if has(r"\b(?:zero\w*|nonzero|0 kw)\b") and not has(
        r"\b(?:limit|cap|budget|tariff)\b"
    ):
        for k in chosen:
            x = frame[k]
            z = int(x.eq(0).sum())
            result.add(
                f"{k} in {span}: {z:,} of {n:,} labels are zero ({ratio(z, n)}%). Mean over all labels {fmt(x.mean())} kW, over {n - z:,} nonzero labels {fmt(x[x != 0].mean())} kW. Recorded energy {fmt(x.sum() * valunit)} kWh.",
                sid,
                where,
            )
        result.add(
            f"{int(frame.eq(0).all(axis=1).sum()):,} labels have zeros in every selected column. Removing zeros changes the mean’s denominator. Demand and inactivity cannot be separated from zero alone."
        )
        quote("creation")
        return result.finish()
    cite_stats()
    values = frame.sum() * valunit
    if has("budget"):
        m = has(r"budget[^\d]{0,24}(" + NUM + ")")
        offers = {}
        for k in chosen:
            deal = has(
                r"\b"
                + re.escape(k)
                + r"\b[^%;]{0,70}?("
                + NUM
                + r")\s*(?:%|percent)[^\d;]{0,55}("
                + NUM
                + ")"
            )
            if deal:
                offers[k] = (
                    float(values[k]) * norm_num(deal[1]) / 100,
                    norm_num(deal[2]),
                )
        if not m or set(offers) != set(chosen) or len(offers) > 16:
            return
        budget = norm_num(m[1])

        def choices():
            for k in range(len(offers) + 1):
                for keys in itertools.combinations(offers, k):
                    cost = sum(offers[t][1] for t in keys)
                    if cost <= budget:
                        yield sum(offers[t][0] for t in keys), -cost, keys

        savings, neg, best = max(choices())
        result.add(
            f"With a budget of {fmt(budget)}, select {', '.join(best) or 'no projects'} for {fmt(-neg)}. This saves {fmt(savings)} kWh in {span}. All affordable combinations were compared. "
            + ". ".join(
                f"{k}: {fmt(values[k])} kWh baseline, {fmt(v[0])} kWh saved for {fmt(v[1])}"
                for k, v in offers.items()
            )
            + "."
        )
    elif has(r"\btariff|per kwh|/\s*kwh|price|charge"):
        prices = [
            norm_num(x)
            for x in re.findall(
                r"(?:€|eur)?\s*(" + NUM + r")\s*(?:€|eur)?\s*(?:/|per)\s*kwh", q
            )
        ]
        if len(prices) != 2 or not times or not names or not ds:
            return
        cut = times[0]
        low = labels.loc[frame.index] < cut
        e1 = frame.loc[low].sum().sum() * valunit
        e2 = values.sum() - e1
        a = e1 * prices[0]
        b = e2 * prices[1]
        result.add(
            f"{span}, {', '.join(chosen)}. Before {cut}, {fmt(e1)} kWh × {prices[0]:g} = {a:.2f}. From {cut}, {fmt(e2)} kWh × {prices[1]:g} = {b:.2f}. Total {a + b:.2f} for {fmt(e1 + e2)} kWh in the stated currency."
        )
    elif has(r"cap\b|threshold|ceiling|limit|exceed|curtail"):
        loc = has(r"(" + NUM + r")\s*kw\b")
        if not loc:
            return
        cap = norm_num(loc[1])
        x = frame.sum(axis=1)
        y = (x - cap).clip(lower=0)
        idx = x.idxmax()
        result.add(
            f"{span}, {', '.join(chosen)} combined: {int((y > 0).sum())} of {n} labels breach {fmt(cap)} kW. The maximum {fmt(x.max())} kW occurs at {clock[idx]}. The largest overage is {fmt(y.max())} kW. Clipping without rebound removes {fmt(y.sum() * valunit)} kWh.",
            sid,
            f"Row {idx + 2}, all chosen meters",
            f"Peak {fmt(x.max())} kW.",
        )
    elif has(
        "coincident|simultaneous|same time|combined peak|peaks|individual maxima|sum of.*max"
    ):
        combo = frame.sum(axis=1)
        idx = combo.idxmax()
        result.add(
            f"{span}: coincident maximum {fmt(combo.max())} kW at {clock[idx]}. Individual maxima sum to {fmt(frame.max().sum())} kW, a difference of {fmt(frame.max().sum() - combo.max())} kW. Coincidence requires summing across meters at each timestamp first.",
            sid,
            f"Combined peak at row {idx + 2}",
            ", ".join(f"{k} {fmt(v)}" for k, v in frame.loc[idx].items()),
        )
        for k in chosen:
            i = frame[k].idxmax()
            result.add(
                f"{k} peaks at {fmt(frame.at[i, k])} kW on {clock[i]}.",
                sid,
                f"Row {i + 2}, {k}",
            )
    elif has(
        "energy|consum|kwh|kw\\b|kilowatt|load|demand|mean|average|peak|highest|lowest|maximum|minimum|power|retrofit|efficien|reduc|rank|reporting|savings|usage|total use"
    ) or (names and ds):
        if len(ds) * len(chosen) > 16:
            return
        if not restrictions and has(
            r"(?:\bbefore|\bafter|\buntil|\bfrom)\s+\d{1,2}:\d\d"
        ):
            return
        if len(ds) > 1 and has(
            r"\bbetween|through|inclusive|to the end|over the period"
        ):
            return
        for k in chosen:
            period_values = []
            for d in ds or [None]:
                x = (
                    frame[k]
                    if d is None
                    else frame.loc[day.loc[frame.index] == str(d), k]
                )
                energy = x.sum() * valunit
                period_values.append(energy)
                y = x.idxmax()
                result.add(
                    f"{k}, {d if d else span}: {fmt(energy, 6)} kWh from {len(x)} readings summing to {fmt(x.sum())} kW. Mean {fmt(x.mean())} kW. Maximum {fmt(x.max())} kW ({fmt(x.max() * valunit)} kWh) at {clock[y]} among {int(x.eq(x.max()).sum())} peak labels. Minimum {fmt(x.min())} kW at {clock[x.idxmin()]}.",
                    sid,
                    f"{header_rows(x)}, {k}, maximum row {y + 2}",
                )
            if len(period_values) == 2:
                a, b = period_values
                result.add(
                    f"{k}, {ds[1]} less {ds[0]}: {fmt(b - a)} kWh ({ratio(b - a, a)}%)."
                )
        if len(chosen) > 1:
            result.add(
                f"Total {fmt(values.sum())} kWh. Highest energy {values.idxmax()} ({fmt(values.max())} kWh), lowest {values.idxmin()} ({fmt(values.min())} kWh). Highest single load {frame.max().idxmax()} at {fmt(frame.max().max())} kW."
            )
        if has("retrofit|prove|efficien|attribute|caus|intervention|evidence|savings"):
            result.add(
                "A change in the reported loads cannot isolate a retrofit effect. Weather, occupancy, operating hours and the intervention record would be needed for a controlled comparison."
            )
        if has("mean|average"):
            result.add(
                "The mean is power in kW. To obtain energy, multiply it by the covered number of interval hours."
            )
    else:
        return
    result.add(full_convention())
    return result.finish()
