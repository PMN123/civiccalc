# SPDX-License-Identifier: Apache-2.0
"""Bind a CSV to a variable catalogue by column overlap. Compute on unrounded values."""

import csv
import operator
import re
from functools import lru_cache

import pandas as pd
from openpyxl import load_workbook


def simple(s):
    return re.sub(r"\W+", " ", str(s).lower().replace("_", " ")).strip()


def clean(s):
    return " ".join(str(s).replace("|", "/").split())


def fmt(x):
    return f"{x:,.6f}".rstrip("0").rstrip(".") if not pd.isna(x) else "unavailable"


def words(s):
    return {w.rstrip("s") for w in simple(s).split() if len(w) > 2} - {
        "the",
        "per",
        "and",
        "from",
        "for",
        "total",
        "have",
        "that",
        "unit",
        "column",
        "value",
        "use",
    }


def match(sources):
    ext = [p.suffix.lower() for p in sources.values()]
    return ext.count(".csv") == 1 and any(x in ext for x in (".xlsx", ".xlsm"))


@lru_cache(8)
def catalogue(path, stamp):
    w = load_workbook(path, data_only=True, read_only=True)
    try:
        return [
            (
                s.title,
                [
                    tuple("" if v is None else clean(v) for v in row)
                    for row in s.iter_rows(
                        max_row=min(s.max_row or 1500, 1500),
                        max_col=min(s.max_column or 30, 30),
                        values_only=True,
                    )
                ],
            )
            for s in w.worksheets
        ]
    finally:
        w.close()


@lru_cache(4)
def bind(p, stamp, x, bookstamp):
    if p.stat().st_size > 850_000_000 or x.stat().st_size > 20_000_000:
        return
    with p.open(encoding="utf-8-sig", errors="replace") as f:
        first = f.readline(64000)
    sep = max("\t,;", key=first.count)
    labels = next(csv.reader([first], delimiter=sep))
    heads = {simple(k): k for k in labels}
    if len(heads) < 3 or len(labels) != len(heads):
        return
    for sheet, rows in catalogue(x, bookstamp):
        if not rows:
            continue
        for i, header in enumerate(rows[:12]):
            u = next(
                (k for k, h in enumerate(header) if re.search(r"\bunits?\b", h, re.I)),
                None,
            )
            if u is None:
                continue
            fields = rows[i + 1 :]
            if not fields:
                continue
            keys = max(
                range(len(header)),
                key=lambda j: len({simple(r[j]) for r in fields}.intersection(heads)),
            )
            used = {r[keys] for r in fields if r[keys]}
            meta = {
                heads[simple(r[keys])]: (
                    n,
                    r[u],
                    ", ".join(
                        f"{col or 'attribute'} = {v}" for col, v in zip(header, r) if v
                    ),
                )
                for n, r in enumerate(fields, i + 2)
                if simple(r[keys]) in heads
            }
            if len(meta) < max(3, len(heads) * 0.6):
                continue
            df = pd.read_csv(
                p,
                encoding="utf-8-sig",
                sep=sep,
                keep_default_na=False,
                low_memory=False,
            )
            if not len(df):
                return
            quantitative = {}
            categories = {}
            for k in labels:
                if pd.api.types.is_numeric_dtype(df[k]):
                    data = df[k]
                else:
                    df[k] = df[k].astype(str)
                    data = pd.to_numeric(
                        df[k].str.replace(",", "", regex=False), errors="coerce"
                    )
                if data.notna().mean() > 0.88:
                    quantitative[k] = data
                elif df[k].nunique() <= 180:
                    categories[k] = [s for s in df[k].unique() if s]
            return sheet, meta, used, df, quantitative, categories


def solve(question, context, sources):
    if not match(sources):
        return
    csv_id, p = next((k, v) for k, v in sources.items() if v.suffix.lower() == ".csv")
    for book_id, x in sources.items():
        if x.suffix.lower() not in (".xlsx", ".xlsm"):
            continue
        obj = bind(p, p.stat().st_mtime_ns, x, x.stat().st_mtime_ns)
        if obj:
            break
    else:
        return
    sheet, catalog, used, df, nums, cats = obj
    q = question.lower()
    body = simple(question)
    text = body + " " + simple(context)
    headers = list(df)
    out = []
    ev = []

    def say(s, loc, source=csv_id):
        out.append(clean(s))
        ev.append((source, clean(loc), clean(s)[:1850]))

    def done(status="full"):
        if not out:
            return
        result = " ".join(out)
        return result[:3950], ev[:55], ("partial" if len(result) > 3950 else status)

    def mentions(s, what):
        return re.search(r"(?<!\w)" + re.escape(simple(what)) + r"(?!\w)", s)

    def has(pattern):
        return re.search(pattern, q, re.I)

    def unit(k):
        return (" " + catalog[k][1]) if k in catalog and catalog[k][1] else ""

    def cite(k):
        if k in catalog:
            n, _, info = catalog[k]
            item = (book_id, f"{sheet} row {n}", info[:1200])
            if item not in ev:
                ev.append(item)

    positions = [(m.start(), -len(k), k) for k in headers if (m := mentions(body, k))]
    explicit = [k for _, _, k in sorted(positions)]
    for k in headers:
        if k not in explicit and mentions(body, simple(k) + "s"):
            explicit.append(k)
    if has(r"\b(?:without|neither|except|exclud\w*|not|omit\w*)\b"):
        return
    unknown = [
        k
        for k in re.findall(r"\b[A-Za-z]\w*_\w+\b", question)
        if simple(k) not in {simple(c) for c in headers}
    ]
    if unknown or has(
        "header|missing column|exact match|typo|spelling|unmatched|mismatch|absent variable"
    ):
        from difflib import get_close_matches

        csvonly = [k for k in headers if k not in catalog]
        extra = [
            k for k in sorted(used) if simple(k) not in {simple(c) for c in headers}
        ]
        say(
            f"{len(headers)} CSV fields. Only in the CSV after case and separator normalization: {', '.join(csvonly) or 'no extra fields'}.",
            "Header, line 1",
        )
        say(
            f"{len(catalog)} match the catalogue. Only in the dictionary: {', '.join(extra) or 'no extra fields'}.",
            f"{sheet} variable names, rows 1–{max(m[0] for m in catalog.values())}",
            book_id,
        )
        for v in unknown[:5]:
            near = get_close_matches(
                v.lower(), [k.lower() for k in headers], n=2, cutoff=0.55
            )
            out.append(
                f"{v} has no exact CSV match."
                + (" Check " + ", ".join(near) + " before mapping it." if near else "")
            )
        if not explicit or has("header|missing column|typo"):
            return done()
    amounts = [k for k in explicit if k in nums]
    if not amounts and nums:
        scored = []
        for k in nums:
            key = words(k)
            phrase = words(catalog.get(k, (0, 0, ""))[2])
            s = (
                4 * len(words(question) & key) / max(len(key), 1)
                + len(phrase & words(question)) * 0.4
            )
            scored.append((s, k))
        scored.sort(reverse=True)
        if scored[0][0] >= 2 and (len(scored) == 1 or scored[0][0] > scored[1][0]):
            amounts = [scored[0][1]]
    count = has(r"how many|number of|count|proportion|percentage|share")
    grouped = has(
        r"mean|average|higher|lower|maximum|minimum|highest|lowest|smallest|largest|extreme|difference|median|compare|by group"
    )
    lines = []
    # Remove numeric areas before scanning for "line A to B" ranges.
    numbered = re.sub(
        r"\d[\d,]*(?:\.\d+)?\s*(?:m²|m2|ft²|sq\.?\s*m\b|square (?:metres?|meters?|feet))",
        "SIZE",
        q,
    )
    for a, b in re.findall(
        r"(?:\b(?:csv )?(?:lines?|rows?|records?)\s*(?:numbers?|no\.?|#)?\s*)(\d[\d,]*)(?:\s*(?:and|to|vs|versus|&|,)\s*(?:(?:line|row) )?(\d[\d,]*))?",
        numbered,
    ):
        for s in (a, b):
            if s:
                lines.append(int(s.rstrip(",").replace(",", "")))
    shift = (
        1
        if re.search(
            "(?:first data|first record|without (?:the )?header|exclude (?:the )?header).{0,25}(?:1|one)|(?:line|row) 1.{0,20}first data",
            context,
            re.I,
        )
        else 2
    )
    if (
        has(r"first (?:data |simulation )?(?:row|record|line|example|case)")
        and not lines
    ):
        lines = [shift]
    select = [x - shift for x in dict.fromkeys(lines)]
    if any(i < 0 or i >= len(df) for i in select):
        return
    if (
        not count
        and not grouped
        and not select
        and explicit
        and has(
            r"defin|describe|meaning|what (?:is|are|does)|unit|dictionary|metadata|interpret|stored|stand for|represent|variable"
        )
    ):
        for k in explicit[:8]:
            if k in catalog:
                n, _, definition = catalog[k]
                say(f"{definition}.", f"{sheet} row {n}", book_id)
                s = df[k]
                if has("how many|distinct|range|example|sample|values|level"):
                    say(
                        f"{k} has {s.nunique()} distinct stored values. Examples: "
                        + ", ".join(map(str, s.unique()[:10]))
                        + ".",
                        f"{k} rows 2–{len(df) + 1}",
                    )
        if out:
            return done()
    if select:
        fields = (explicit or amounts)[:15]
        if not fields:
            return
        for k in fields:
            cite(k)
        area = re.search(
            r"(\d[\d,]*(?:\.\d+)?)\s*(m²|m2|sq\.? ?m\b|square met(?:er|re)s?|ft²|square feet|sq\.? ?ft)",
            q,
        )
        for i in select:
            desc = ", ".join(
                k + " = " + (fmt(nums[k][i]) + unit(k) if k in nums else str(df[k][i]))
                for k in fields
            )
            say(f"Line {i + shift}: {desc}.", f"CSV row {i + 2}, " + ", ".join(fields))
            if area:
                size = float(area[1].replace(",", ""))
                for k in amounts[:5]:
                    if re.search(
                        r"/|per|m.?2|ft.?2|intensit", simple(k) + " " + unit(k).lower()
                    ):
                        base = size
                        if re.search("feet|ft", area[2]) and "m" in unit(k).lower():
                            base *= 0.09290304
                        elif "m" in area[2] and "ft" in unit(k).lower():
                            base /= 0.09290304
                        amount = nums[k][i] * base
                        out.append(
                            f"{fmt(nums[k][i])}{unit(k)} × {fmt(base)} area units gives {fmt(amount)} {unit(k).split('/')[0].strip()}."
                        )
            if len(amounts) > 1 and has(
                r"total|add|sum|combined|plus|reconstruct|balance|equals"
            ):
                row = [nums[k][i] for k in amounts]
                if any(pd.isna(v) for v in row) or len({unit(k) for k in amounts}) > 1:
                    continue
                target = next(
                    (j for j, k in enumerate(amounts) if "total" in k.lower()), None
                )
                terms = [
                    (
                        -1
                        if re.search(
                            r"(?:subtract|minus|less|deduct)\s*" + re.escape(k.lower()),
                            q,
                        )
                        else 1
                    )
                    * v
                    for j, (v, k) in enumerate(zip(row, amounts))
                    if j != target
                ]
                out.append(
                    "Component sum "
                    + fmt(sum(terms))
                    + unit(amounts[0])
                    + (
                        "."
                        if target is None
                        else f". Reported total minus components: {fmt(row[target] - sum(terms))}."
                    )
                )
        if len(select) == 2:
            for k in amounts[:5]:
                a, b = [nums[k][i] for i in select]
                if pd.isna(a) or pd.isna(b):
                    continue
                out.append(
                    f"{k} changes by {fmt(b - a)}{unit(k)}"
                    + (
                        f" ({fmt(100 * (b - a) / a)}% relative to the first)."
                        if a
                        else ". Relative change from zero is undefined."
                    )
                )
        return done()
    filters = {}
    for k, values in cats.items():
        chosen = [
            v
            for v in values
            if (len(simple(v)) >= 3 or k in explicit) and mentions(text, v)
        ]
        if chosen and len(chosen) <= 8:
            filters[k] = chosen
    if (
        has(r"\b(?:distinct|unique)\b")
        and not explicit
        and not has(r"\b(rows|records|lines|columns|headers|variables)\b")
    ):
        return
    if (
        count
        and not explicit
        and not filters
        and not has(
            r"\b(rows?|records?|columns?|lines?|variables?|fields?|entries|observations?|simulations?|samples?|cases?|headers?)\b"
        )
    ):
        return
    if has(r"\bbetween\b") and count:
        return
    if (
        (count or grouped)
        and not filters
        and has(r"\b(?:where|whose|equals?|belong to|with the|having)\b")
    ):
        return
    for k in explicit:
        if (
            k in cats
            and k not in filters
            and re.search(
                r"\b(?:have|with|in|for|where|whose|matching)\s+(?:the )?"
                + re.escape(simple(k))
                + r"\s+(?!(?:and|by|in|or|values|for|with|from|of)\b)\w",
                body,
            )
        ):
            return
    alternative = bool(has(r"\bor\b")) and len(filters) > 1
    if alternative and (has(r"\band\b") or len(filters) > 2):
        return
    mask = pd.Series(not alternative, index=df.index)
    for k, vs in filters.items():
        if alternative:
            mask |= df[k].isin(vs)
        else:
            mask &= df[k].isin(vs)
    desc = (" or " if alternative else ", ").join(
        f"{k} in {'/'.join(vals)}" for k, vals in filters.items()
    ) or "all records"
    loc = f"CSV rows 2–{len(df) + 1}, {desc}"[:1200]
    if (
        count
        and amounts
        and has("above|below|exceed|under|greater|at least|less than|at most|[<>]")
    ):
        comps = list(
            re.finditer(
                r"(>=|<=|[<>≤≥]|over|under|above|below|exceed\w*|greater than|at least|less than|at most)\s*(-?\d[\d,]*(?:\.\d+)?)",
                q,
            )
        )
        if not comps or len(amounts) > 1:
            return
        k = amounts[0]
        for m in comps:
            v = float(m[2].replace(",", ""))
            fun = (
                operator.ge
                if m[1] in (">=", "≥", "at least")
                else operator.le
                if m[1] in ("<=", "≤", "at most")
                else operator.lt
                if m[1] in ("under", "below", "<", "less than")
                else operator.gt
            )
            mask &= fun(nums[k], v)
        say(
            f"{mask.sum():,} of {len(df):,} rows ({100 * mask.mean():.2f}% of file) meet "
            + desc
            + " and "
            + k
            + " "
            + " and ".join(c[0] for c in comps)
            + ".",
            loc + ", " + k,
        )
        cite(k)
        return done()
    group = next(
        (k for k in explicit if k in cats and len(filters.get(k, [])) != 1), None
    )
    if not group:
        group = next((k for k in filters if len(filters[k]) >= 2), None)
    if not group and grouped:
        hits = [k for k in cats if words(k) & words(question) and len(cats[k]) <= 18]
        if len(hits) == 1:
            group = hits[0]
    if amounts and grouped:
        for k in amounts[:4]:
            col = nums[k].loc[mask].dropna()
            if col.empty:
                continue
            cite(k)
            if group:
                summary = (
                    col.groupby(df.loc[col.index, group])
                    .agg(["size", "mean", "median", "min", "max"])
                    .sort_values("mean", ascending=False)
                )
                if len(summary) > 20:
                    return
                rows = [
                    f"{key} (n={int(row['size'])}, mean {fmt(row['mean'])}, median {fmt(row['median'])}, range {fmt(row['min'])}–{fmt(row['max'])})"
                    for key, row in summary.iterrows()
                ]
                say(
                    f"{k}{unit(k)} by {group} for {desc}: " + ", ".join(rows) + ".",
                    loc + f", {k}, {group}",
                )
                if len(summary) > 1:
                    a, b = summary["mean"].iloc[[0, -1]]
                    out.append(
                        f"Highest minus lowest mean {fmt(a - b)}{unit(k)}"
                        + (
                            f" ({100 * (a - b) / b:.2f}% of the lower mean)."
                            if b
                            else "."
                        )
                    )
                cite(group)
            else:
                say(
                    f"{k}{unit(k)}, {desc} (n={len(col)}): mean {fmt(col.mean())}, median {fmt(col.median())}, minimum {fmt(col.min())} on line {col.idxmin() + shift}, maximum {fmt(col.max())} on line {col.idxmax() + shift}. Ties use the first occurrence.",
                    loc + f", {k}",
                )
                matchrank = has(r"(\d+)(?:st|nd|rd|th)\b")
                if matchrank and 1 <= int(matchrank[1]) <= len(col):
                    j = int(matchrank[1]) - 1
                    ordered = col.sort_values(
                        kind="stable", ascending=bool(has("lowest|smallest|ascending"))
                    )
                    out.append(
                        f"Rank {j + 1} is line {ordered.index[j] + shift} at {fmt(ordered.iloc[j])} before rounding."
                    )
        return done()
    if count or has(
        "distinct|unique|cross.tab|different values|frequency|distribution|levels|codes"
    ):
        if has("exclude|except|without|neither") or (
            has("where|whose|equal to|belong to") and not filters
        ):
            return
        say(
            f"{int(mask.sum()):,} of {len(df):,} data rows ({100 * mask.mean():.3f}%) match {desc}. There are {len(headers)} fields. The header occupies physical line 1.",
            loc,
        )
        for k in explicit[:5]:
            sub = df.loc[mask, k]
            freq = sub.value_counts()
            out.append(
                f"{k}: {len(freq)} distinct entries."
                + (
                    " " + ", ".join(f"{v} ({n})" for v, n in freq.items()) + "."
                    if len(freq) <= 18
                    else ""
                )
            )
            cite(k)
        if len([k for k in explicit if k in cats]) == 2:
            keys = [k for k in explicit if k in cats]
            size = df.loc[mask].groupby(keys).size()
            if len(size) < 25:
                out.append(
                    "Joint counts: "
                    + ", ".join(f"{a} / {b} ({n})" for (a, b), n in size.items())
                    + "."
                )
        return done()
    return done()
