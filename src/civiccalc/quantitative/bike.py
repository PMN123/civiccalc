# SPDX-License-Identifier: Apache-2.0
"""Paired date and date-hour counts. Verify additive totals before aggregation."""

import calendar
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
    clean,
    dates,
    fmt,
    header_rows,
    key,
    norm_num,
    probe,
    ratio,
    sig,
    sources_of,
    time_labels,
    yrs,
)


def identify(src):
    inventory = []
    for sid, p in sources_of(src, "csv"):
        names, row, sep = probe(*sig(p))
        if len(names) != len(row) or len(names) < 4:
            continue
        day = [
            c for c, r in zip(names, row) if re.fullmatch(r"\d{4}-\d{1,2}-\d{1,2}", r)
        ]
        if len(day) == 1:
            inventory.append((sid, p, dict(zip(names, row)), day[0], sep))
    pairs = []
    for (s1, p1, h1, date, sep1), (s2, p2, h2, dt, sep2) in itertools.permutations(
        inventory, 2
    ):
        if date != dt or not (h1.keys() < h2.keys() and len(h2) == len(h1) + 1):
            continue
        hr = (h2.keys() - h1.keys()).pop()
        if h2[hr].isdigit() and int(h2[hr]) < 24:
            pairs.append((s1, p1, sep1, s2, p2, sep2, date, hr))
    return pairs[0] if len(pairs) == 1 else None


@lru_cache(3)
def load(dfile, hfile, ds, hs, date, hr):
    df = pd.read_csv(dfile[0], sep=ds)
    hf = pd.read_csv(hfile[0], sep=hs)
    for f in df, hf:
        f.columns = f.columns.str.strip()
        f[date] = pd.to_datetime(f[date])
    if (
        df[date].duplicated().any()
        or hf.duplicated([date, hr]).any()
        or not hf[hr].between(0, 23).all()
    ):
        return
    if not hf[date].isin(df[date]).all():
        return
    names = list(df.select_dtypes("number"))
    integers = [
        n for n in names if pd.api.types.is_integer_dtype(df[n]) and df[n].max() > 1
    ]
    order = [
        n
        for n in integers
        if (df[n] == np.arange(1, len(df) + 1)).all()
        and (hf[n] == np.arange(1, len(hf) + 1)).all()
    ]
    possible = []
    for a, b in itertools.combinations((k for k in integers if k not in order), 2):
        x = df[a] + df[b]
        for z in integers:
            if z in (a, b) or z in order:
                continue
            if (x == df[z]).mean() >= 0.95 and (hf[a] + hf[b] == hf[z]).mean() >= 0.95:
                possible.append((df[z].sum(), z, a, b))
    if not possible:
        return
    _, total, a, b = max(possible)
    return df, hf, total, (a, b), order


@lru_cache(8)
def notes(path, stamp, size):
    return (
        path.read_text("utf-8-sig", errors="replace").splitlines()
        if size < 2_000_000
        else []
    )


def docs(src, field):
    for sid, p in sources_of(src, "txt", "md"):
        text = notes(*sig(p))
        for i, line in enumerate(text):
            if re.match(
                r"^\s*(?:[-*]\s*)?" + re.escape(field) + r"\s*[:=-]", line, re.I
            ):
                body = [line]
                for more in text[i + 1 : i + 6]:
                    if re.match(r"^\s*(?:[-*]\s*)?\d+\s*[:=-]", more):
                        body.append(more)
                    else:
                        break
                yield sid, f"lines {i + 1}–{i + len(body)}", " ".join(body)[:500]
    for sid, doc in catalogue(src):
        for i, e in enumerate(doc.get("variables") or []):
            if isinstance(e, dict) and key(e.get("name")) == key(field):
                desc = e.get("description") or e.get("definition")
                if desc and str(desc).strip().lower() not in {"none", "null", "nan"}:
                    yield (
                        sid,
                        f"variables[{i}], {field}",
                        str(desc)[:500]
                        + (
                            " (" + str(e["units"]) + ")"
                            if e.get("units")
                            and str(e["units"]).strip().lower()
                            not in {"none", "null", "nan"}
                            else ""
                        ),
                    )


def answer(question, context, sources, spec):
    sd, pd_, ds, sh, ph, hs, date, hr = spec
    tables = load(sig(pd_), sig(ph), ds, hs, date, hr)
    if not tables:
        return
    d, h, total, parts, index = tables
    q = question.lower().replace("–", "-")
    if re.search(
        r"\b(?:median|quartiles?|percentiles?|standard deviation|variance|forecast\w*|predict\w*|correlat\w*|regression)\b",
        q,
    ):
        return
    selected_dates = dates(question) or dates(context)
    years = yrs(q)

    def has(rx):
        return re.search(rx, q)

    def literal(field):
        return has(r"(?<!\w)" + re.escape(field.lower()) + r"(?!\w)")

    out = Result()
    fields = [k for k in d.columns if literal(k)]
    flags = [k for k in d if set(d[k].unique()) == {0, 1}]
    flags = [
        k
        for k in flags
        if len(set(d[date].dt.year)) != len(set(d[k]))
        or d.groupby(k)[date].agg(lambda x: x.dt.year.nunique()).max() != 1
        or key(k) not in ("yr", "year", "jahr")
    ]
    for pattern, role in [
        ("work(?:ing)?[ -]?day", "work|arbeit"),
        ("holidays?", "holiday|feier"),
        ("weekend", "weekend|wochenend"),
        ("humid", "hum"),
        ("wind", "wind"),
        ("weather", "weather|wetter"),
        ("temperature", "temp"),
        ("week[ -]?day", "weekday|wochentag"),
    ]:
        candidates = [k for k in d.columns if re.search(role, key(k))]
        if has(pattern) and len(candidates) == 1 and candidates[0] not in fields:
            fields.append(candidates[0])
    flags_q = [k for k in flags if k in fields]
    normals = [
        k
        for k in fields
        if pd.api.types.is_float_dtype(d[k]) and d[k].between(0, 1).all()
    ]
    measures = [k for k in parts if k in fields]
    metric = (
        measures[0]
        if len(measures) == 1
        and not literal(total)
        and not has(r"total|share|percent|proportion")
        else total
    )
    filters = {}
    for k in fields:
        hit = has(
            r"\b"
            + re.escape(k.lower())
            + r"\b\s*(?:(?:code|value|equals?|is|of|=|:|#)\s*){0,3}(\d+)\b"
        )
        if hit and k != date and k != total and k not in parts:
            filters[k] = int(hit[1])

    def daily_details(r):
        return ", ".join(k + "=" + fmt(r[k]) for k in [*parts, total])

    def explain_field(k, val=None):
        labels = set()
        for sid, loc, text in docs(sources, k):
            if val is not None:
                m = re.search(r"\b" + str(val) + r"\s*[-=:]\s*([^,;\)\n]{1,80})", text)
                if m:
                    labels.add(m[1].strip().lower())
            out.add(
                ("Catalogue" if "variables[" in loc else "Guide") + " — " + clean(text),
                sid,
                loc,
                text,
            )
        if len(labels) > 1:
            out.add(
                "The legends disagree. Preserve the code and identify which legend was used."
            )

    def info_day(x):
        date_label = x.date().isoformat()
        daily = d[d[date] == x]
        if daily.empty:
            return False
        r = daily.iloc[0]
        hourly = h[h[date] == x]
        absent = sorted(set(range(24)) - set(hourly[hr]))
        out.add(
            f"{date_label}: {daily_details(r)}.", sd, f"Row {r.name + 2}, {date_label}"
        )
        if has("share|percent|proportion|fraction|split"):
            out.add(
                "Shares of total: "
                + ", ".join(f"{k} {ratio(r[k], r[total])}%" for k in parts)
                + ". Counts refer to recorded events, so unique customers cannot be inferred."
            )
        if "hour" in q or normals or has("missing|coverage"):
            out.add(
                f"{len(hourly)} hourly records, total {fmt(hourly[total].sum())}, difference from day {fmt(hourly[total].sum() - r[total])}. "
                + (
                    "Missing hours "
                    + ", ".join(map(str, absent))
                    + ". Missing rows alone do not establish zero activity."
                    if absent
                    else "All 24 hours represented."
                ),
                sh,
                f"{date}={date_label}, {hr} and {total}",
            )
            for k in normals:
                if hourly.empty:
                    continue
                a = hourly[k].mean()
                b = hourly[k].sum() / 24
                c = r[k]
                precision = has(r"(\d+|four|five|six|three|two)\s+decimal")
                nd = (
                    {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6}.get(
                        precision[1], int(precision[1]) if precision[1].isdigit() else 6
                    )
                    if precision
                    else 6
                )
                nd = min(nd, 10)
                labels = [
                    y
                    for y, value in [("recorded", a), ("zero-filled", b)]
                    if round(value, nd) == round(c, nd)
                ]
                out.add(
                    f"{k}: recorded mean {a:.{nd}f}, zero-filled mean {b:.{nd}f}, daily {c:.{nd}f}. Match to {nd} decimals: {', '.join(labels) if labels else 'neither'}.",
                    sh,
                    f"{date}={date_label}, {k}",
                    f"Sum {hourly[k].sum():.9f} across {len(hourly)} rows.",
                )
                out.cite(sd, f"Row {r.name + 2}, {k}", f"{k}={c}")
        if flags_q or has("weekday|weekend|flag|workday|holiday"):
            cols = [k for k in d if k in flags or "weekday" in key(k)]
            if cols:
                out.add(
                    f"{x.day_name()}, " + ", ".join(f"{k}={r[k]}" for k in cols) + ".",
                    sd,
                    f"Row {r.name + 2}, " + ", ".join(cols),
                )
        return True

    def cite_both():
        for sid, f in [(sd, d), (sh, h)]:
            out.cite(
                sid,
                f"Rows 2–{len(f) + 1}, {date} and {total}",
                f"{len(f):,} rows for {f[date].nunique()} dates, total {f[total].sum():,}.",
            )

    if has(
        r"coordinates?|geograph|nearest|closest|within \d+|latitude|longitude|street|distance|neighbou?rhood"
    ):
        if any(
            key(c)
            in {
                "latitude",
                "lat",
                "lon",
                "longitude",
                "address",
                "station",
                "stationid",
            }
            for c in h
        ):
            return
        for sid, f in [(sd, d), (sh, h)]:
            out.cite(sid, "Header row 1", ", ".join(f.columns))
        out.add(
            f"The {len(d):,} daily records and {len(h):,} hourly records are grouped by time and lack coordinates or a station key. Distance or proximity needs geocoded locations tied to those observations."
        )
        return out.finish()
    if selected_dates:
        if not fields and not has(
            r"\b(?:rent\w*|rides?|riders?|counts?|bikes?|bicycl\w*|hour\w*|rates?|record\w*|row\w*|sum|total|day|date|flag\w*|weekday\w*|weekend\w*|working|holiday\w*|coverage|people|unique users|distinct users|individual riders)\b"
        ):
            return
        if has(r"\b(?:people|unique users|distinct users|individual riders)\b"):
            out.add(
                "The count fields describe rental activity. Without person identifiers there is no way to deduplicate riders.",
                sd,
                "Header row 1",
                ", ".join(d.columns),
            )
            return out.finish()
        if len(selected_dates) > 6:
            return
        periods = [pd.Timestamp(v) for v in selected_dates]
        if any(not info_day(v) for v in periods):
            return
        for k in flags_q:
            explain_field(k)
        rates = {}
        for k in [total, *parts]:
            amt = has(
                r"(?<![\d.-])("
                + NUM
                + r")\s*(?:[a-z]+\s+){0,2}per\s+"
                + re.escape(k.lower())
                + r"\b"
            )
            if amt:
                rates[k] = norm_num(amt[1])
        if rates:
            f = d[d[date].isin(periods)]
            fixed = has(r"(" + NUM + r")\s*(?:[a-z]+\s+){0,2}for each (?:day|date)")
            cutoff = has(r"at least (\d[\d,]*|one|two|three)")
            threshold = (
                {"one": 1, "two": 2, "three": 3}.get(
                    cutoff[1], norm_num(cutoff[1]) if cutoff[1][0].isdigit() else 1
                )
                if cutoff
                else 1
            )
            extra = norm_num(fixed[1]) if fixed else 0.0
            count = int((f[total] >= threshold).sum())
            value = extra * count + sum(f[k].sum() * r for k, r in rates.items())
            out.add(
                "Weighted amount "
                + f"{value:.2f} = "
                + " + ".join(f"{f[k].sum()} × {r:g}" for k, r in rates.items())
                + f" + {count} qualifying dates × {extra:g}."
            )
        return out.finish()
    if has(r"\bjoin|same (?:day|date|key|row)|merge|match .*files|primary key"):
        for k in index:
            v = filters.get(k)
            if v is not None:
                for f, sid in [(d, sd), (h, sh)]:
                    if not (f[k] == v).any():
                        return
                    r = f[f[k] == v].iloc[0]
                    out.add(
                        f"{k}={v} points to {r[date].date()}"
                        + (f" hour {r[hr]}" if sid == sh else "")
                        + ".",
                        sid,
                        f"Row {r.name + 2}",
                    )
            else:
                cite_both()
            out.add(
                f"{k} runs from 1 separately in each file. Match on {date}, which identifies one daily record and up to {h.groupby(date).size().max()} hourly records."
            )
            return out.finish()
    if (
        has(
            "miss|absen|gaps|complete grid|reconcil|add up|agree|consistent|check|records|instances|period|date range|coverage|both files"
        )
        or all(k in fields for k in [*parts, total])
        or ("daily" in q and "hourly" in q and has("sum|total"))
    ):
        if not filters and not (
            has("mean|average|highest|smallest|largest|peak|lowest") and flags_q
        ):
            cite_both()
            joined = h.groupby(date)[total].sum().reindex(d[date], fill_value=0)
            diff = joined.values - d[total].values
            holes = 24 - h.groupby(date)[hr].nunique().reindex(d[date], fill_value=0)
            out.add(
                f"{d[date].min().date()} through {d[date].max().date()}: {len(d):,} daily and {len(h):,} hourly rows. The full grid has {24 * len(d):,} slots, with {holes.sum():,} absent across {(holes > 0).sum()} dates. There are {int(h.isna().sum().sum())} blank hourly cells. Missing rows are distinct from missing fields."
            )
            out.add(
                f"Daily sum {fmt(d[total].sum())}, hourly sum {fmt(h[total].sum())}. Daily totals differ from hourly sums on {int(np.count_nonzero(diff))} dates. Maximum absolute gap {fmt(abs(diff).max())}."
            )
            for sid, f in [(sd, d), (sh, h)]:
                n = int((f[parts[0]] + f[parts[1]] != f[total]).sum())
                out.add(
                    f"{parts[0]} + {parts[1]} = {total} fails on {n} of {len(f):,} rows.",
                    sid,
                    f"Rows 2–{len(f) + 1}, {parts[0]}, {parts[1]}, {total}",
                )
            for n in re.findall(r"\d{1,3}(?:,\d{3})+|\b\d{5,}\b", q):
                out.add(
                    f"{n} differs from the observed "
                    + ("hourly" if "hour" in q else "daily")
                    + f" count by {fmt(abs(norm_num(n) - (len(h) if 'hour' in q else len(d))))}."
                )
            for sid, doc in catalogue(sources):
                for k, v in doc.items():
                    if (
                        re.search("instance|missing", k)
                        and not isinstance(v, (dict, list))
                        and v is not None
                        and str(v).lower() not in ("none", "null", "nan", "")
                    ):
                        out.add(f"Catalogue {k}={v}.", sid, k)
            return out.finish()
    if normals and has(r"\b(?:first|last|original|convert|units?|scale)\b"):
        f, sid = (h, sh) if "hour" in q else (d, sd)
        r = f.iloc[-1 if "last" in q else 0]
        for k in normals:
            out.add(f"{k}={r[k]} on {r[date].date()}.", sid, f"Row {r.name + 2}, {k}")
            scales = []
            for ref, loc, txt in docs(sources, k):
                m = re.search(r"divid\w*\s+(?:to|by)\s*([-+.\d]+)", txt, re.I)
                a = re.search(r"(?:min|minimum)\s*=\s*(-?\d+(?:\.\d+)?)", txt, re.I)
                b = re.search(r"(?:max|maximum)\s*=\s*(-?\d+(?:\.\d+)?)", txt, re.I)
                if m:
                    scales.append(r[k] * float(m[1].rstrip(".")))
                elif a and b:
                    scales.append(float(a[1]) + (float(b[1]) - float(a[1])) * r[k])
                else:
                    continue
                out.add(f"{loc} gives {fmt(scales[-1], 6)}. {txt}", ref, loc, txt)
            if len(scales) > 1:
                out.add(
                    f"Difference between conversions {fmt(max(scales) - min(scales), 6)}."
                )
            if not scales:
                out.partial = True
        return out.finish()
    small = has(r"\b(?:fewest|smallest|least|lowest|minimum|quietest|slowest)\b")
    extreme = small or has(
        r"\b(?:largest|highest|greatest|most|busiest|maximum|peak|top|biggest)\b"
    )
    if len(years) == 1 and has(r"change|increase|growth|previous year|year.on.year"):
        years.insert(0, years[0] - 1)
    if years:
        d = d[d[date].dt.year.isin(years)]
        h = h[h[date].dt.year.isin(years)]
        if d.empty or h.empty:
            return
    months = [
        MONTHS[w]
        for w in re.findall("[a-z]+", q)
        if w in MONTHS and w != "may" or w == "may" and not q.startswith("may ")
    ]
    if months:
        d = d[d[date].dt.month.isin(months)]
        h = h[h[date].dt.month.isin(months)]
        if d.empty or h.empty:
            return
    if len(years) >= 2 and not extreme:
        grouped = d.groupby(d[date].dt.year)[metric].sum()
        if len(grouped) != len(years):
            return
        for y in years:
            out.add(
                f"{y}: {fmt(grouped[y])} {metric}.", sd, f"{date} year {y}, {metric}"
            )
        a, b = grouped[years[0]], grouped[years[-1]]
        out.add(f"Change {fmt(b - a)} ({ratio(b - a, a)}% relative to {years[0]}).")
        return out.finish()
    if extreme and "month" in q:
        g = (
            d.groupby(d[date].dt.to_period("M"))[metric]
            .sum()
            .sort_values(ascending=bool(small))
        )
        out.add(
            ("Lowest" if small else "Highest")
            + " month totals: "
            + ", ".join(
                f"{k.strftime('%B %Y')} {fmt(v)}" for k, v in g.iloc[:3].items()
            )
            + ".",
            sd,
            header_rows(d) + ", " + metric + " by " + date,
        )
        return out.finish()
    for k, v in filters.items():
        if k in flags:
            continue
        f, sid = (h, sh) if "hourly" in q else (d, sd)
        sample = f[f[k] == v]
        if sample.empty:
            return
        nums = sample[metric]
        out.add(
            f"{k}={v}: {len(sample):,} records, {sample[date].nunique()} dates, {metric} sum {fmt(nums.sum())}, mean {fmt(nums.mean())}, min {fmt(nums.min())}, max {fmt(nums.max())}. Months: "
            + ", ".join(
                calendar.month_abbr[j] for j in sorted(sample[date].dt.month.unique())
            )
            + ".",
            sid,
            f"{k}={v}, {date}, {metric}",
        )
        explain_field(k, v)
        return out.finish()
    perhour = "hour" in q or literal(hr) or time_labels(q)
    requested = has(r"\b(?:hour|hr)\s*[=:]?\s*(\d{1,2})\b")
    at = (
        int(requested[1])
        if requested
        else int(time_labels(q)[0][:2])
        if time_labels(q)
        else None
    )
    if extreme and (
        not perhour
        or (has("day|date|daily") and not has("mean|average|which hour|what hour"))
    ):
        subset = d
        for k in flags_q:
            v = filters.get(k, 0 if has("non[ -]?working|not a work") else 1)
            subset = subset[subset[k] == v]
        if subset.empty:
            return
        idx = subset[metric].idxmin() if small else subset[metric].idxmax()
        out.add(
            ("Smallest" if small else "Largest")
            + f" daily {metric}, among {len(subset)} dates."
        )
        if not info_day(subset.at[idx, date]):
            return
        out.cite(sd, header_rows(subset), f"Compared daily {metric} by date.")
        return out.finish()
    if perhour or flags_q:
        if not has("mean|average|typical|total|hour|number|count|rent|ride"):
            return
        k = flags_q[0] if flags_q else None
        for flag in sorted(d[k].unique()) if k else [None]:
            di = d[d[k] == flag] if k else d
            hi = h[h[k] == flag] if k else h
            lab = f"{k}={flag}" if k else "All dates"
            if di.empty or hi.empty:
                continue
            out.cite(sd, header_rows(di), f"{lab} covers {len(di)} dates.")
            if not perhour:
                out.add(
                    f"{lab}: {len(di)} days, {metric} total {fmt(di[metric].sum())}, mean {fmt(di[metric].mean())}.",
                    sd,
                    f"{lab}, {metric}",
                )
            elif at is not None:
                sub = hi[hi[hr] == at][metric]
                out.add(
                    f"{lab}, hour {at}: total {fmt(sub.sum())}, recorded mean {fmt(sub.mean())} over {len(sub)} entries. With {len(di) - len(sub)} absent entries set to zero the mean is {fmt(sub.sum() / len(di))} over {len(di)} days.",
                    sh,
                    f"{lab}, {hr}={at}, {metric}",
                )
            elif extreme:
                g = hi.groupby(hr)[metric].agg(["size", "mean", "sum"])
                col = "sum" if "total" in q and not has("mean|average") else "mean"
                ix = g[col].idxmin() if small else g[col].idxmax()
                out.add(
                    f"{lab}: hour {ix} has the {'lowest' if small else 'highest'} {col}, mean {fmt(g.at[ix, 'mean'])} {metric}, sum {fmt(g.at[ix, 'sum'])} across {g.at[ix, 'size']} records.",
                    sh,
                    f"{lab}, {metric} by {hr}",
                )
        return out.finish() if out.parts else None
    cut = has(
        r"\b(at least|above|more than|exceed\w*|over|greater than|at most|below|less than|under|fewer than)\s+("
        + NUM
        + ")"
    )
    if cut:
        n = norm_num(cut[2])
        op = cut[1]
        x = d[metric]
        hits = (
            x >= n
            if op == "at least"
            else x <= n
            if op == "at most"
            else x < n
            if op in ["below", "less than", "under", "fewer than"]
            else x > n
        )
        out.add(
            f"{hits.sum()} of {len(d)} days have {metric} {op} {fmt(n)}.",
            sd,
            header_rows(d) + ", " + metric,
        )
        return out.finish()
    if has("total|sum|how many|average|mean") and (months or years):
        out.add(
            f"{len(d)} dates from {d[date].min().date()} to {d[date].max().date()}: "
            + ", ".join(
                f"{k} {fmt(d[k].sum())} (mean {fmt(d[k].mean())})"
                for k in [total, *parts]
            )
            + ".",
            sd,
            header_rows(d) + ", " + ", ".join([date, total, *parts]),
        )
        return out.finish()
