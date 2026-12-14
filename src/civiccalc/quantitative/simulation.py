# SPDX-License-Identifier: Apache-2.0
"""Audit numerical experiments with a catalogue, an XLSX table and its CSV export.

The dataframe index is the physical worksheet row. A feature vector, never the
row index, connects a spreadsheet observation to the delimited export.
"""

import collections
import re
import zipfile
from functools import lru_cache

import numpy as np
import openpyxl
import pandas as pd
from openpyxl.utils import get_column_letter

from .common import Result, catalogue, clean, fmt, key, probe, ratio, sig, sources_of


def identify(sources):
    books = sources_of(sources, "xlsx")
    files = sources_of(sources, "csv")
    if not books or not files:
        return
    for sid, doc in catalogue(sources):
        specs = doc.get("variables")
        if not isinstance(specs, list):
            continue
        inputs = {}
        outputs = {}
        for i, item in enumerate(specs):
            if not isinstance(item, dict):
                continue
            k = clean(item.get("name") or "")
            r = key(item.get("role"))
            if not k:
                continue
            # Some catalogue exports stringify an absent unit or description.
            item = {
                key: (
                    None
                    if str(v).casefold().strip() in {"none", "null", "nan", ""}
                    else v
                )
                for key, v in item.items()
            }
            if r in {"target", "response", "output", "label", "outcome"}:
                outputs[k] = (i, item)
            elif r in {"feature", "input", "predictor"}:
                inputs[k] = (i, item)
        if len(outputs) != 2 or not 2 <= len(inputs) <= 40:
            continue
        matches = []
        names = set(inputs) | set(outputs)
        for cid, p in files:
            h, _, sep = probe(*sig(p))
            if names <= set(h):
                matches.append((cid, p, sep))
        if len(matches) == 1:
            return books, matches[0], sid, doc, inputs, outputs


@lru_cache(6)
def workbook(spec, names):
    path = spec[0]
    if spec[-1] > 40_000_000:
        return
    with zipfile.ZipFile(path) as z:
        if sum(i.file_size for i in z.infolist()) > 180_000_000:
            return
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        extents = {}
        discovered = []
        for ws in wb.worksheets:
            if (ws.max_row or 0) * (ws.max_column or 0) > 3_000_000 or (
                ws.max_column or 0
            ) > 500:
                continue
            first = next(ws.values, ())
            header = [clean(v or "") for v in first]
            extents[ws.title] = [ws.calculate_dimension(), 0]
            if not set(names) <= set(header) or any(
                header.count(k) != 1 for k in names
            ):
                continue
            positions = {k: header.index(k) for k in names}
            records = {}
            for rn, row in enumerate(ws.iter_rows(min_row=2, values_only=True), 2):
                values = [row[j] for j in positions.values()]
                if any(x is not None for x in values):
                    records[rn] = values
            if not records:
                continue
            extents[ws.title][1] = len(records)
            data = pd.DataFrame.from_dict(records, orient="index", columns=names).apply(
                pd.to_numeric, errors="coerce"
            )
            discovered.append(
                (
                    data,
                    ws.title,
                    {k: get_column_letter(v + 1) for k, v in positions.items()},
                    ws.max_row,
                    ws.max_column,
                )
            )
        if len(discovered) == 1:
            return (*discovered[0], extents)
    finally:
        wb.close()


@lru_cache(6)
def csv_table(file, sep):
    tab = pd.read_csv(file[0], sep=sep)
    tab.index += 2
    tab.columns = tab.columns.str.strip()
    return tab


def assign(text, keys):
    # Extract fixed values, contrast values and inequality restrictions into distinct lists.
    group = (
        "(" + "|".join(re.escape(k) for k in sorted(keys, key=len, reverse=True)) + ")"
    )
    symbol = r"(?<!\w)" + group + r"(?!\w)"
    num = r"([-+]?(?:\d+(?:\.\d+)?|\.\d+)(?:e[+-]?\d+)?)"
    names = {k.casefold(): k for k in keys}
    resolve = lambda s: names[s.casefold()]
    used = list(dict.fromkeys(resolve(m[1]) for m in re.finditer(symbol, text, re.I)))
    fixed = collections.defaultdict(list)
    bounds = []
    for m in re.finditer(
        symbol
        + r"\s*(=|==|is(?: equal to)?|at|<=|>=|<|>|≤|≥|under|above|below|at least|at most)\s*"
        + num,
        text,
        re.I,
    ):
        k = resolve(m[1])
        v = float(m[3])
        op = m[2].lower()
        if op in {"=", "==", "is", "is equal to", "at"}:
            if v not in fixed[k]:
                fixed[k].append(v)
        else:
            bounds.append((k, op, v))
    for m in re.finditer(
        symbol + r"(?:\s+\w+){0,2}\s+from\s+" + num + r"\s+to\s+" + num, text, re.I
    ):
        fixed[resolve(m[1])] = [float(m[2]), float(m[3])]
    return symbol, resolve, used, dict(fixed), bounds


def answer(question, context, sources, spec):
    books, (cid, p, sep), meta, doc, inputs, outputs = spec
    x = list(inputs)
    y = list(outputs)
    names = x + y
    pairs = []
    for bid, bp in books:
        z = workbook(sig(bp), tuple(names))
        if z:
            pairs.append((bid, z))
    if len(pairs) != 1:
        return
    bid, (df, title, letters, length, width, extents) = pairs[0]
    twin = csv_table(sig(p), sep)
    q = question.replace("−", "-")

    def has(pat):
        return re.search(pat, q, re.I)

    if has(
        r"\b(?:forecast\w*|predict\w*|confidence interval|covariance|standard deviation|median|percentile|interpolat\w*)\b"
    ):
        return
    # A reference to a variable outside the declared schema cannot silently drop out of a query.
    stems = {
        m[1].casefold() for k in names if (m := re.fullmatch(r"([a-zA-Z]+)\d+", k))
    }
    if any(
        m[1].casefold() in stems
        and m[0].casefold() not in {k.casefold() for k in names}
        for m in re.finditer(r"\b([a-zA-Z]+)\d+\b", q)
    ):
        return
    out = Result()

    def desc(k):
        return (inputs | outputs)[k][1].get("description") or k

    def cite_doc(k):
        i, e = (inputs | outputs)[k]
        out.cite(
            meta,
            f"variables[{i}]",
            f"{k}, {desc(k)}. Unit {e.get('units') or 'unspecified'}.",
        )

    def rowname(k, i):
        return letters[k] + str(i)

    def rowstr(i, cols=names):
        return ", ".join(f"{k}={fmt(df.at[i, k], 9)}" for k in cols)

    def cite_table(cols, claim, idx=None):
        if idx is not None and len(idx) <= 16:
            loc = "rows " + ", ".join(str(i) for i in idx)
        else:
            loc = f"rows {df.index.min()}–{df.index.max()}"
        out.cite(
            bid,
            f"{title}, {loc}, columns "
            + ", ".join(f"{letters[k]} ({k})" for k in cols),
            claim,
        )

    def report_row(i, cols=names):
        out.add(
            f"Row {i}: {rowstr(i, cols)}.",
            bid,
            title + " " + ", ".join(rowname(k, i) for k in cols),
        )

    def guide(pattern):
        for sid, path in sources_of(sources, "txt", "md"):
            if path.stat().st_size > 500000:
                continue
            for ix, line in enumerate(
                path.read_text("utf-8-sig", errors="replace").splitlines(), 1
            ):
                for sent in re.split(r"(?<=[.!?])\s+", line):
                    if re.search(pattern, sent, re.I) and not re.search(
                        r"\b(?:none|null|nan)\b", sent, re.I
                    ):
                        out.add("Guide: " + clean(sent)[:325], sid, f"Line {ix}")
                        return

    def basis():
        descs = "; ".join(
            f"{k} ({desc(k)}), units {outputs[k][1].get('units') or 'unspecified'}"
            for k in y
        )
        for k in y:
            cite_doc(k)
        out.add(descs + ".")
        if any(not e[1].get("units") for e in outputs.values()):
            out.add(
                "A physical unit cannot be assigned to an unspecified response from its magnitude."
            )

    symbol, resolve, mentioned, conditions, bounds = assign(q, names)
    chosen_y = [k for k in mentioned if k in y]
    chosen_x = [k for k in mentioned if k in x]
    for k in names:
        if k in mentioned or len(str(desc(k))) < 5:
            continue
        phrase = r"\b" + re.escape(str(desc(k)).strip().lower()) + r"s?\b"
        if has(phrase):
            (chosen_x if k in x else chosen_y).append(k)
    if has(r"\bunits?\b|label.{0,35}kwh") and chosen_y and not conditions:
        basis()
        guide(r"\bunits?\b")
        return out.finish()
    if has("missing|blank|empty|\\bnull\\b|formatted|worksheet|sheets?") and (
        has(
            r"missing|blank|\bnull\b|empty|formatted|how many (?:data )?(?:rows|records|sheets|worksheets|columns|samples)|which sheet"
        )
        and not conditions
    ):
        n_blank = int(df.isna().sum().sum())
        out.add(
            f"Data sheet {title} has {len(df):,} nonempty records below the header and {len(names)} variables. {n_blank} entries are empty or nonnumeric within those records. There are {length - 1 - len(df)} additional blank rows and {width - len(names)} columns outside the selected fields in its sheet extent.",
            bid,
            f"{title} {extents[title][0]}",
        )
        out.add(
            "Worksheet extents: "
            + ", ".join(t + " " + v[0] for t, v in extents.items())
            + "."
        )
        out.add(
            f"The delimited export has {len(twin)} records, {twin[names].isna().sum().sum()} missing values among matching fields.",
            cid,
            f"Lines 2–{len(twin) + 1}",
        )
        for k, v in doc.items():
            if (
                "missing" in k
                and isinstance(v, (int, str, bool))
                and str(v).strip().lower() not in ("none", "null", "nan", "")
            ):
                out.add(f"Catalogue {k}: {v}.", meta, k)
        guide("missing|blank|empty")
        return out.finish()
    if df.isna().any().any() or not np.isfinite(df.to_numpy(dtype=float)).all():
        return
    cells = []
    for m in re.finditer(r"\b([A-Z]{1,2})(\d+)\b", q, re.I):
        if m[0].upper() in map(str.upper, names):
            continue
        for k, v in letters.items():
            if v == m[1].upper() and int(m[2]) in df.index:
                cells.append((k, int(m[2])))
    if cells or has(
        r"join|merge|match.{0,55}csv|csv.{0,55}(?:workbook|sheet|differ|same|match|column)|rounded copy"
    ):
        a = df.reset_index(names="_row").copy()
        b = twin[names].reset_index(names="_line").copy()
        for z in (a, b):
            z[x] = z[x].astype(float).round(9)
        hits = a.merge(b, how="left", on=x, suffixes=("_book", "_csv"))
        counts = hits.groupby("_row")["_line"].count()
        solo = hits[hits._row.isin(counts[counts == 1].index)]
        out.add(
            f"Using the complete {len(x)}-feature key, {int((counts > 0).sum())} of {len(df)} workbook rows have a match. {int((counts == 1).sum())} have one and {int((counts > 1).sum())} have several among {len(twin)} CSV records.",
            cid,
            f"Lines 2–{len(twin) + 1}, columns " + ", ".join(x),
        )
        cite_table(
            names,
            f"{len(df)} records with {len(df.drop_duplicates(x))} distinct input vectors.",
        )
        eps = has(
            r"(?:more than|tolerance(?: of)?)\s*([0-9]+(?:\.[0-9]+)?(?:e[-+]?\d+)?)"
        )
        tol = float(eps[1]) if eps else 1e-9
        for k in y:
            delta = abs(solo[k + "_book"] - solo[k + "_csv"])
            out.add(
                f"{k}: {int((delta > tol).sum())} unique matches differ by more than {tol:g}."
            )
            if (delta > tol).any() and not cells:
                cells.append((k, int(solo.loc[delta.idxmax(), "_row"])))
        for k, i in cells[:4]:
            report_row(i, [*x, *([k] if k in y else [])])
            loc = solo[solo._row == i]
            if loc.empty:
                out.add(f"No unique exported record for {rowname(k, i)}.")
                continue
            line = int(loc.iloc[0]._line)
            v = twin.at[line, k]
            w = df.at[i, k]
            diff = float(w) - float(v)
            digits = len(str(float(v)).partition(".")[2])
            out.add(
                f"{rowname(k, i)} holds {w}. CSV line {line} has {v} for {k}. Workbook minus CSV = {fmt(diff, 10)}, absolute gap {fmt(abs(diff), 10)}."
                + (
                    " This fits rounding to the displayed CSV precision."
                    if abs(diff) > tol and abs(diff) <= 0.5 * 10 ** (-digits) + 1e-12
                    else ""
                ),
                cid,
                f"Line {line}, {k}",
            )
        return out.finish()
    ids = []
    for m in re.finditer(
        r"\brows?\s*#?(\d+)(?:\s*(?:and|&|,|versus|vs\.?)\s*(?:row\s*)?(\d+))?", q, re.I
    ):
        ids.extend(int(v) for v in m.groups() if v)
    ids = list(dict.fromkeys(ids))
    if ids and (len(ids) > 6 or not set(ids) <= set(df.index)):
        return
    if ids and not conditions:
        for i in ids:
            report_row(i)
        if (
            len(ids) == 2
            and len(chosen_y) == 2
            and has("weight|tie|score|equal|prefer|alpha|α|λ")
        ):
            a, b = ids
            first, second = chosen_y
            diff0 = df.at[a, second] - df.at[b, second]
            slope = df.at[a, first] - df.at[b, first] - diff0
            out.add(
                f"For weight w on {first} and 1−w on {second}, the score difference (row {a} minus {b}) is {fmt(diff0, 8)} + {fmt(slope, 8)} w."
            )
            if abs(slope) < 1e-12:
                out.add(
                    "All weights tie."
                    if abs(diff0) < 1e-12
                    else f"The smaller score is always row {a if diff0 < 0 else b}."
                )
            else:
                w = -diff0 / slope
                if 0 <= w <= 1:
                    out.add(
                        f"Tie at w={fmt(w, 9)} and score {fmt(w * df.at[a, first] + (1 - w) * df.at[a, second], 8)}. Row {a if slope > 0 else b} has the smaller score below that weight and row {b if slope > 0 else a} above it."
                    )
                else:
                    out.add(
                        f"Equality would require w={fmt(w, 9)}, outside [0,1]. Row {a if diff0 < 0 else b} is smaller throughout."
                    )
        for i in ids:
            div = has(
                symbol
                + r"\s+(?:as\s+)?(?:a\s+)?(?:percentage|percent|fraction|share)\s+of\s+"
                + symbol
            )
            if div:
                a, b = map(resolve, div.groups())
                out.add(
                    f"{a} as a percentage of {b}: {ratio(df.at[i, a], df.at[i, b])}%."
                )
            comp = has(
                symbol
                + r"\s*\+\s*"
                + symbol
                + r"\s*(?:is\s+)?(?:less than|below|<|compared to)\s*"
                + symbol
            )
            if comp:
                a, b, c = map(resolve, comp.groups())
                total = df.at[i, a] + df.at[i, b]
                gap = df.at[i, c] - total
                out.add(
                    f"{a}+{b}={fmt(total)}. Subtracting this sum from {c} gives {fmt(gap)}."
                )
                for k in (a, b):
                    if abs(gap - df.at[i, k]) < 1e-8:
                        n = int(
                            np.isclose(
                                df[c], df[a] + df[b] + df[k], atol=1e-7, rtol=0
                            ).sum()
                        )
                        out.add(
                            f"This equals {k} here, and the identity holds in {n} of {len(df)} rows."
                        )
                        cite_table([a, b, c], f"{c}={a}+{b}+{k} in {n} rows.")
        return out.finish()
    relation = has(
        symbol + r"\s*=\s*" + symbol + r"\s*\+\s*(\d+(?:\.\d+)?)\s*[*x×]\s*" + symbol
    )
    if relation:
        a, b, k = map(resolve, relation.group(1, 2, 4))
        c = float(relation[3])
        err = abs(df[a] - df[b] - c * df[k])
        bad = err > 1e-7
        out.add(
            f"{a} = {b} + {c:g} × {k}: {len(df) - int(bad.sum())} of {len(df)} rows agree, {int(bad.sum())} violations. Maximum absolute residual {fmt(err.max(), 9)}."
            + (f" First violation row {err[bad].index[0]}." if bad.any() else "")
        )
        cite_table([a, b, k], out.parts[-1])
        return out.finish()
    frame = df
    comparisons = {k: v for k, v in conditions.items() if len(v) > 1}
    for k, vals in conditions.items():
        frame = frame[frame[k].isin(vals)]
    cmp = {
        "<": np.less,
        "≤": np.less_equal,
        "<=": np.less_equal,
        ">": np.greater,
        ">=": np.greater_equal,
        "≥": np.greater_equal,
        "at most": np.less_equal,
        "at least": np.greater_equal,
        "below": np.less,
        "above": np.greater,
        "under": np.less,
    }
    for k, op, v in bounds:
        frame = frame[cmp[op](frame[k], v)]
    if conditions or bounds:
        restriction = ", ".join(
            [f"{k} in {', '.join(map(fmt, vs))}" for k, vs in conditions.items()]
            + [f"{k}{op}{fmt(v)}" for k, op, v in bounds]
        )
        out.add(f"{len(frame)} of {len(df)} configurations satisfy {restriction}.")
        cite_table(names, out.parts[-1])
        if frame.empty:
            return out.finish()
    if len(comparisons) == 1:
        k, levels = next(iter(comparisons.items()))
        rest = [a for a in x if a != k]
        replicate = []
        for v in levels:
            group = frame[frame[k] == v]
            if group.empty:
                return
            replicate.append(
                collections.Counter(group[rest].itertuples(index=False, name=None))
            )
            out.add(
                f"{k}={fmt(v)} ({len(group)} cases): "
                + ", ".join(
                    f"mean {a} {fmt(group[a].mean(), 8)}" for a in (chosen_y or y)
                )
                + "."
            )
            cite_table(names, out.parts[-1], group.index)
        if len(levels) == 2:
            a, b = [frame[frame[k] == v] for v in levels]
            for z in chosen_y or y:
                u, v = a[z].mean(), b[z].mean()
                out.add(f"{z} changes by {fmt(v - u, 8)} ({ratio(v - u, u)}%).")
            common = sum((replicate[0] & replicate[1]).values())
            diff = [t for t in rest if set(a[t]) != set(b[t])]
            out.add(
                f"{common} paired rows match on every other feature."
                + (
                    " The contrast mixes settings for " + ", ".join(diff) + "."
                    if diff
                    else " The groups have identical remaining input vectors."
                    if replicate[0] == replicate[1]
                    else " Different joint input distributions remain."
                )
            )
        return out.finish()
    compare = has(
        symbol
        + r"\s*(?:is\s+)?(>|greater than|higher than|exceeds?|above|larger than|<|less than|below)\s*"
        + symbol
    )
    if compare:
        a, b = map(resolve, compare.group(1, 3))
        n = int(
            (
                (frame[a] < frame[b])
                if compare[2].lower() in {"<", "less than", "below"}
                else (frame[a] > frame[b])
            ).sum()
        )
        out.add(
            f"{compare[0]} holds for {n} of {len(frame)} configurations ({ratio(n, len(frame))}%)."
        )
        cite_table([a, b], out.parts[-1])
        return out.finish()
    minim = has(
        "lowest|minimum|smallest|minimi|best|least|lower|optimal|pareto|dominat"
    )
    maxim = has("highest|maximum|largest|maximi|greatest|spread")
    if (
        len(chosen_y) == 2
        and not conditions
        and not bounds
        and (minim or has("trade.off"))
    ):
        a, b = chosen_y
        frontier = []
        best = np.inf
        for _, group in frame.sort_values([a, b]).groupby(a):
            lo = group[b].min()
            if lo < best:
                frontier.extend(group.index[group[b] == lo])
                best = lo
        out.add(
            f"{len(frontier)} configurations are undominated when minimizing both outputs. They are the records attaining a new low {b} as {a} increases, including exact ties."
        )
        for i in frontier[:14]:
            report_row(i, chosen_y)
        cite_table(y, f"Nondominated set, rows {frontier[:20]}.")
        if len(frontier) > 14:
            out.partial = True
        return out.finish()
    if (minim or maxim or bounds) and (chosen_y or conditions or bounds):
        responses = (
            [k for k in chosen_y if k not in {t[0] for t in bounds}]
            or [k for k in y if k not in {t[0] for t in bounds}]
            or y
        )
        metrics = {k: frame[k] for k in responses}
        avg = has(r"\(\s*" + symbol + r"\s*\+\s*" + symbol + r"\s*\)\s*/\s*(\d+)")
        if avg and int(avg[3]):
            metrics = {
                "score " + avg[0]: (frame[resolve(avg[1])] + frame[resolve(avg[2])])
                / int(avg[3])
            }
        varied = [k for k in x if frame[k].nunique() > 1]
        by = [k for k in chosen_x if k in varied]
        target = by[0] if len(by) == 1 else varied[0] if len(varied) == 1 else None
        for k, series in metrics.items():
            if target and (has("average|mean|by setting") or len(varied) == 1):
                values = series.groupby(frame[target]).mean()
                out.add(
                    f"{k} grouped by {target}: "
                    + ", ".join(
                        f"{fmt(code)} → {fmt(v, 8)}"
                        for code, v in values.iloc[:15].items()
                    )
                    + "."
                )
                for label, best in [
                    ("minimum", values.min()),
                    ("maximum", values.max()),
                ]:
                    levels = values[np.isclose(values, best, rtol=0, atol=1e-9)].index
                    out.add(
                        f"{label} {fmt(best, 8)} at {target}="
                        + ", ".join(map(fmt, levels[:15]))
                        + "."
                    )
                    selected = frame.index[frame[target].isin(levels)]
                    if len(selected) < 5:
                        for i in selected:
                            report_row(i, [target, *y])
                out.add(f"Spread {fmt(values.max() - values.min(), 8)}.")
            else:
                for label, best in [
                    ("minimum", series.min()),
                    ("maximum", series.max()),
                ]:
                    indices = series.index[np.isclose(series, best, rtol=0, atol=1e-9)]
                    out.add(
                        f"{k} {label} {fmt(best, 8)} in {len(indices)} configurations."
                    )
                    for i in indices[:3]:
                        report_row(i)
                out.add(f"Spread {fmt(series.max() - series.min(), 8)}.")
        cite_table(
            names,
            f"{len(frame)} matching rows, compared " + ", ".join(metrics),
            frame.index,
        )
        return out.finish()
    rng = has(symbol + r"\s*(?:through|to|-|–|\.\.)\s*" + symbol)
    if chosen_y and has("total|sum|add up|aggregate|summe"):
        for z in chosen_y:
            out.add(
                f"The numeric sum of {z} is {fmt(frame[z].sum(), 6)} across {len(frame)} configurations."
            )
            cite_table([z], out.parts[-1])
        geom = [
            k
            for k in x
            if re.search(r"compact|surface|height|wall|roof|area", str(desc(k)), re.I)
            and not re.search("glaz|window", str(desc(k)), re.I)
        ]
        if geom:
            groups = frame[geom].drop_duplicates()
            out.add(
                f"The {len(groups)} distinct combinations of {', '.join(geom)} are reused across design settings. Summed model outputs do not establish real consumption across a population of buildings."
            )
            cite_table(geom, out.parts[-1])
        basis()
        guide("simulat")
        return out.finish()
    if chosen_x and not conditions and not chosen_y:
        group = chosen_x
        if rng:
            i, j = [names.index(resolve(k)) for k in rng.groups()]
            group = names[min(i, j) : max(i, j) + 1]
        summary = frame.groupby(group).size()
        out.add(
            f"{len(summary)} distinct combinations of {', '.join(group)} in {len(frame)} rows. Multiplicities range from {summary.min()} to {summary.max()}."
        )
        cite_table(group, out.parts[-1])
        if len(group) == 1:
            k = group[0]
            rest = [a for a in x if a != k]
            out.add(
                f"{k} ({desc(k)}), observed value and frequency: "
                + ", ".join(
                    f"{fmt(v)} → {freq}" for v, freq in summary.iloc[:25].items()
                )
                + "."
            )
            cite_doc(k)
            if not re.search(r"\d+\s*[:=]", str(desc(k))):
                out.add(
                    "The catalogue description gives no explicit code-to-label mapping. Numeric codes alone cannot establish physical labels."
                )
            g = frame.groupby(rest)[k].nunique()
            out.add(
                f"Holding all other features fixed yields {len(g)} groups. {int((g == len(summary)).sum())} include every observed {k} value."
            )
            cite_table(x, out.parts[-1])
        if len(group) == 2:
            a, b = group
            n, m = frame[a].nunique(), frame[b].nunique()
            out.add(
                f"{n} values of {a} and {m} of {b} allow {n * m} possible pairs. {n * m - len(summary)} are absent."
            )
            for aa, bb in ((a, b), (b, a)):
                grp = frame.groupby(aa)[bb].nunique()
                multi = list(grp[grp > 1].index)
                out.add(
                    f"At fixed {aa}, the number of {bb} values ranges from {grp.min()} to {grp.max()}. "
                    + (
                        "Multiple values occur at "
                        + ", ".join(map(fmt, multi[:12]))
                        + "."
                        if multi
                        else "No independent contrast is possible."
                    )
                )
                if (frame[aa] == 0).any():
                    t = frame.loc[frame[aa] == 0, bb]
                    out.add(
                        f"{aa}=0 occurs {len(t)} times with {bb} in "
                        + ", ".join(map(fmt, t.unique()[:12]))
                        + "."
                    )
        return out.finish()
    if conditions or (chosen_y and has("mean|average|value|how many|count")):
        for k in chosen_y or y:
            out.add(
                f"{k}: mean {fmt(frame[k].mean(), 8)}, min {fmt(frame[k].min(), 8)}, max {fmt(frame[k].max(), 8)} over {len(frame)} rows."
            )
            cite_table([k], out.parts[-1], frame.index)
        if len(frame) < 4:
            for i in frame.index:
                report_row(i)
        return out.finish()
