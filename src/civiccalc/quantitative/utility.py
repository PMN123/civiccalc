# SPDX-License-Identifier: Apache-2.0
"""Period-level accounting from grid workbooks.

Recognizes paired-year fields and resolves each period independently in each
workbook. Uses the worksheet's number formats, named units and raw growth
values. A bounded arithmetic interpreter accepts only same-sheet numeric formulas.
"""

import ast
import math
import re
from dataclasses import dataclass
from functools import lru_cache
from operator import add, ge, gt, le, lt, mul, sub, truediv
from zipfile import BadZipFile, ZipFile

import openpyxl
from openpyxl.utils import get_column_letter as letter
from openpyxl.utils.cell import coordinate_to_tuple

from .common import (
    MON,
    NUM,
    Result,
    catalogue,
    clean,
    fmt,
    norm_num,
    ratio,
    sig,
    sources_of,
    strings,
)

PERIOD = re.compile(r"(?<![\d/])(\d\d(?:\d\d)?)\s*[/–]\s*(\d\d(?:\d\d)?)(?![\d/])")
ROLES = {
    "factor": r"\bpower\s*factor|cos\s*(?:φ|phi)|\bpf\b",
    "load": r"\bload\s*factor|\blf\b",
    "loss": r"\bloss(?:es)?\b|\blost\b",
    "accounts": r"customer|account|connections?|consumers?|households?",
    "claims": r"claims?",
    "peak": r"\b[kmg]va\b|peak\s+(?:demand|load|power|growth)|max(?:imum)?\.? demand|apparent power",
    "sold": r"\b(?:sold|sales|billed|delivered|exported)\b",
    "bought": r"purchas|\b(?:buy|bought|imported|received)\b|energy input|bulk supply",
}
TITLES = {
    "factor": "power factor",
    "load": "load factor",
    "loss": "loss rate",
    "accounts": "accounts",
    "claims": "claims indicator",
    "peak": "peak demand",
    "sold": "energy sold",
    "bought": "energy purchased",
}
PERCENT = {"load", "factor", "loss"}
SWITCH = {"<": lt, ">": gt, "<=": le, ">=": ge}
PREDICATES = {
    ">=": r"at least|no less than|not less than|minimum of|>=|≥",
    "<=": r"at most|no more than|not more than|maximum of|up to|<=|≤",
    ">": r"above|greater than|over|exceed(?:ing|s)?|more than|>",
    "<": r"under|less than|below|fewer than|<",
}
CONDITION = re.compile(
    "("
    + "|".join(PREDICATES.values())
    + r")\s*(-?"
    + NUM
    + r")\s*(%|percent|[gmk]w\.?h|[gmk]va)?",
    re.I,
)


def compare_sym(s):
    return next(k for k, expr in PREDICATES.items() if re.fullmatch(expr, s, re.I))


def quantity(cell, visited=frozenset()):
    value = cell.value
    if value is None or isinstance(value, bool):
        return
    if isinstance(value, (float, int)):
        return float(value) if math.isfinite(value) else None
    if not isinstance(value, str):
        return
    if not value.startswith("="):
        s = value.strip().replace(",", "")
        if re.fullmatch(r"-?\d+(?:\.\d+)?%?", s):
            return float(s.strip("%")) / (100 if s.endswith("%") else 1)
        return
    if len(value) > 240 or len(visited) > 8 or cell.coordinate in visited:
        return
    expr = value[1:].replace("$", "").strip()
    if not re.fullmatch(r"[A-Z0-9.\s+\-*/()]+", expr):
        return
    arithmetic = {ast.Add: add, ast.Sub: sub, ast.Mult: mul, ast.Div: truediv}

    def calc(node):
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            return float(node.value)
        if isinstance(node, ast.Name) and re.fullmatch(
            r"[A-Z]{1,2}[1-9][0-9]{0,4}", node.id
        ):
            r, c = coordinate_to_tuple(node.id)
            if r > cell.parent.max_row or c > cell.parent.max_column:
                raise ValueError
            v = quantity(cell.parent[node.id], visited | {cell.coordinate})
            if v is None:
                raise ValueError
            return v
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            return (-1 if isinstance(node.op, ast.USub) else 1) * calc(node.operand)
        if isinstance(node, ast.BinOp) and type(node.op) in arithmetic:
            return arithmetic[type(node.op)](calc(node.left), calc(node.right))
        raise ValueError

    try:
        root = ast.parse(expr, mode="eval")
        if len(list(ast.walk(root))) > 60:
            return
        result = calc(root.body)
        if math.isfinite(result):
            return result
    except (ArithmeticError, ValueError, SyntaxError, RecursionError):
        return


def period(m):
    return int(m[1][-2:]), int(m[2][-2:])


def named(text):
    hits = [
        (m.start(), role)
        for role, pat in ROLES.items()
        if (m := re.search(pat, text, re.I))
    ]
    return [k for _, k in sorted(hits)]


def role_title(k):
    return TITLES[k.lstrip("+")] + (" growth" if k.startswith("+") else "")


def pct(k):
    return k.startswith("+") or k in PERCENT


def unit_scale(text):
    m = re.search(r"\b([kmg])(?:w\.?h|va)\b", text, re.I)
    return {"g": 1e6, "m": 1e3, "k": 1}[m[1].lower()] if m else 1.0


def shown(k, v):
    if v is None:
        return "unreported"
    if pct(k):
        return fmt(v * 100) + "%"
    if k in {"sold", "bought"}:
        return f"{fmt(v)} kWh ({fmt(v / 1e6, 6)} GWh)"
    if k == "peak":
        return f"{fmt(v)} kVA ({fmt(v / 1000, 6)} MVA)"
    return fmt(v, 6)


@dataclass
class Sheet:
    name: str
    headers: dict
    row: int
    col: dict
    records: dict
    extent: int

    def label(self, p):
        return self.records[p]["name"]

    def cell(self, p, k):
        return f"{self.name}!{letter(self.col[k])}{self.records[p]['row']}"

    def get(self, p, k):
        return self.records.get(p, {}).get(k)

    def order(self):
        # Infer the chronological order only for unambiguous full dates or
        # groups of two-digit labels within a common century.
        centuries = {
            int(m[1][:2])
            for p in self.records
            if (m := PERIOD.fullmatch(self.label(p))) and len(m[1]) == 4
        }
        if len(centuries) == 1 or (
            not centuries and max(self.records)[0] - min(self.records)[0] < 50
        ):
            return sorted(self.records)
        if len(centuries) > 1 and all(
            len(PERIOD.fullmatch(self.label(p))[1]) == 4 for p in self.records
        ):
            return sorted(
                self.records, key=lambda p: int(PERIOD.fullmatch(self.label(p))[1])
            )
        return list(self.records)

    def cite(self, out, sid, p, keys):
        r = self.records[p]
        fields = [k for k in dict.fromkeys(keys) if k in self.col]
        if not fields:
            raise ValueError
        loc = ", ".join(self.cell(p, k) for k in ["period"] + fields)
        notes = []
        for k in fields:
            value = r.get(k)
            raw = r["raw"][k]
            if value is None:
                detail = (
                    "empty cell"
                    if raw is None
                    else "unavailable or unsupported formula"
                )
            else:
                detail = shown(k, value)
            if raw is not None:
                detail += f" (stored {raw})"
            notes.append(f"{self.headers[self.col[k]]}: {detail}")
        out.cite(sid, loc, r["name"] + ", " + ", ".join(notes))

    def overview(self, out, sid):
        out.cite(
            sid,
            f"{self.name} row {self.row}",
            ", ".join(f"{letter(k)} {v}" for k, v in self.headers.items() if v),
        )


def parse_sheet(ws):
    if ws.max_row < 2 or ws.max_column > 256 or ws.max_row > 12000:
        return
    # Locate a split-year column based on content. A title over merged cells cannot
    # masquerade as the header, even if it contains the word "claims".
    for ix in range(1, min(10, ws.max_row)):
        hdr = {
            i: clean(cell or "")
            for i, cell in enumerate(
                next(ws.iter_rows(min_row=ix, max_row=ix, values_only=True)), 1
            )
        }
        cols = {}
        for col, text in hdr.items():
            ks = named(text)
            if re.search("growth|change|increase", text, re.I):
                prior = next(
                    (
                        k
                        for k, c in cols.items()
                        if c == col - 1 and not k.startswith("+")
                    ),
                    None,
                )
                if ks or prior:
                    cols.setdefault("+" + (ks[0] if ks else prior), col)
            elif ks:
                cols.setdefault(ks[0], col)
        if "claims" not in cols and len(set(cols) & {"sold", "bought", "peak"}) < 2:
            continue
        counts = {}
        for c in hdr:
            count = sum(
                bool(PERIOD.fullmatch(str(ws.cell(r, c).value or "").strip()))
                for r in range(ix + 1, min(ws.max_row + 1, ix + 42))
            )
            if count:
                counts[c] = count
        if not counts:
            continue
        cols["period"] = max(counts, key=counts.get)
        if cols["period"] in {c for k, c in cols.items() if k != "period"}:
            continue
        records = {}
        for r in range(ix + 1, ws.max_row + 1):
            label = clean(ws.cell(r, cols["period"]).value or "")
            m = PERIOD.fullmatch(label)
            if not m:
                continue
            t = period(m)
            if t in records:
                return
            rec = {"name": label, "row": r, "raw": {}}
            for k, c in cols.items():
                if k == "period":
                    continue
                cell = ws.cell(r, c)
                v = quantity(cell)
                rec["raw"][k] = cell.value
                if k in {"peak", "sold", "bought"} and v is not None:
                    v *= unit_scale(hdr[c])
                rec[k] = v
            records[t] = rec
        # Never convert a percent-formatted Excel fraction twice.
        for k, c in cols.items():
            if not pct(k):
                continue
            observed = [abs(v[k]) for v in records.values() if v[k] is not None]
            if (
                observed
                and max(observed) > 1.5
                and not any(
                    "%" in ws.cell(v["row"], c).number_format for v in records.values()
                )
            ):
                for rec in records.values():
                    if rec[k] is not None:
                        rec[k] /= 100
        if records:
            return Sheet(ws.title, hdr, ix, cols, records, ws.max_row)


@lru_cache(36)
def scan(path, stamp, size):
    if size > 12_000_000:
        return ()
    with ZipFile(path) as z:
        if sum(v.file_size for v in z.infolist()) > 36_000_000:
            return ()
    # A cheap header-only pass avoids loading unrelated large workbooks.
    book = openpyxl.load_workbook(path, read_only=True, data_only=False)
    try:
        focus = []
        for ws in book.worksheets:
            if (ws.max_row or 0) > 12000 or (ws.max_column or 0) > 256:
                continue
            for record in ws.iter_rows(max_row=8, values_only=True):
                keys = named(" ".join(str(t) for t in record if t is not None))
                if "claims" in keys or len(set(keys) & {"sold", "bought", "peak"}) >= 2:
                    focus.append(ws.title)
                    break
    finally:
        book.close()
    if not focus:
        return ()
    wb = openpyxl.load_workbook(
        path, read_only=False, data_only=False, keep_links=False
    )
    try:
        return tuple(table for k in focus if (table := parse_sheet(wb[k])))
    finally:
        wb.close()


def identify(sources):
    grid = {}
    for sid, p in sources_of(sources, "xlsx"):
        try:
            sheets = scan(*sig(p))
        except (ValueError, BadZipFile, OSError, KeyError):
            continue
        for t in sheets:
            for k in t.col:
                if k == "period":
                    continue
                if k in grid:
                    return
                grid[k] = (sid, t)
    return grid or None


@lru_cache(6)
def glossary(path, stamp, size):
    if size > 8_000_000:
        return []
    import pypdf

    try:
        doc = pypdf.PdfReader(path)
        if len(doc.pages) > 35:
            return []
        return [
            (i, t)
            for i, p in enumerate(doc.pages, 1)
            for t in (p.extract_text() or "").splitlines()
            if t.strip()
        ]
    except (ValueError, OSError, pypdf.errors.PdfReadError):
        return []


def answer(question, context, sources, spec):
    grid = spec
    out = Result()
    q = question.lower()

    def has(pattern):
        return re.search(pattern, q, re.I)

    def get(p, k):
        if k in grid:
            return grid[k][1].get(p, k)

    def ref(p, fields):
        visited = {}
        for k in fields:
            if k not in grid:
                continue
            sid, t = grid[k]
            if p not in t.records:
                continue
            visited.setdefault((sid, t.name), []).append(k)
        for ks in visited.values():
            sid, t = grid[ks[0]]
            t.cite(out, sid, p, ks)

    def description(k):
        for sid, p in sources_of(sources, "pdf"):
            lines = glossary(*sig(p))
            for i, (page, line) in enumerate(lines):
                if re.search(ROLES[k], line, re.I):
                    detail = clean(
                        " ".join(
                            [line]
                            + [
                                s
                                for pg, s in lines[i + 1 : i + 2]
                                if pg == page and not named(s)
                            ]
                        )
                    )[:245]
                    out.add(
                        "Dictionary: " + detail,
                        sid,
                        f"Page {page}, entry containing {role_title(k)}",
                        detail,
                    )
                    return True
        return False

    def statements():
        for sid, doc in catalogue(sources):
            for address, v in strings(doc):
                if len(v) > 5 and "://" not in v:
                    yield sid, address, v

    if has(
        r"\b(?:median|variance|standard deviation|forecast\w*|predict\w*|percentile|regression|correlation)\b"
    ):
        return
    fields = [k for k in named(q) if k in grid]
    periods = list(dict.fromkeys(period(m) for m in PERIOD.finditer(q)))
    if not periods:
        periods = list(dict.fromkeys(period(m) for m in PERIOD.finditer(context)))
    if len(periods) > 16:
        return
    sheets = {id(t): (sid, t) for sid, t in grid.values()}
    chosen = (
        fields[0]
        if fields
        else next(
            (k for k in ("peak", "sold", "bought", "claims") if k in grid),
            next(iter(grid)),
        )
    )
    sid, t = grid[chosen]
    if "claims" in fields and "accounts" not in fields:
        sid, t = grid["claims"]
    labels = t.order()
    first, last = labels[0], labels[-1]
    focus = periods[0] if periods else first if has("first|earliest|initial") else last
    if periods and not set(periods) <= set(labels):
        return
    label = t.label(focus)
    money = r"price|tariff|revenue|bill(?:ing|s)?\b|fees?\b|cents?|costs?\b|charges?|money|income|currency|[$£€]"
    if has(money):
        rate = has(r"([$€£])\s*(" + NUM + r")\s*(?:/\s*|per\s+)kwh")
        if (
            rate
            and len(periods) == 1
            and get(focus, "sold") is not None
            and not has("tier|tax|discount|fixed.*charge|service fee")
        ):
            volume = get(focus, "sold")
            out.add(
                f"{label}: {fmt(volume)} kWh sold × {rate[1]}{rate[2]}/kWh = {rate[1]}{fmt(volume * norm_num(rate[2]), 2)}. This flat-price scenario excludes rate tiers and fixed charges."
            )
            ref(focus, ["sold"])
            return out.finish()
        cols = []
        for key, tab in sheets.values():
            tab.overview(out, key)
            cols.extend(h for h in tab.headers.values() if re.search(money, h, re.I))
        if cols:
            out.add(
                "Financial fields: "
                + ", ".join(cols)
                + ". Full billing still requires the effective marginal and fixed charges for each account class."
            )
            out.partial = True
        else:
            out.add(
                "The workbook headers contain no price schedule or billed amounts. Revenue requires applicable unit prices, customer classes and fixed charges. An energy volume on its own cannot determine the bill."
            )
        for k, loc, s in statements():
            if re.search("tariff|revenue", s, re.I):
                out.add(
                    "The catalogue mentions "
                    + s[:120]
                    + ". A listing alone does not supply applicable prices.",
                    k,
                    loc,
                    s,
                )
                break
        return out.finish()
    if has(
        r"\bcalendar|january to december|start and end|fiscal year|financial year"
    ) and (not fields or has("calendar|months|dates|label")):
        out.add(
            f"The sheet labels this period {label}. "
            + (
                "The two years on the label do not identify a single calendar year. Preserve the original period."
                if focus[0] != focus[1]
                else "Its exact start and end require a date convention."
            ),
            sid,
            t.cell(focus, "period"),
            label,
        )
        docs = list(statements())
        for k, p in sources_of(sources, "pdf"):
            docs.extend((k, f"Page {i}", line) for i, line in glossary(*sig(p)))
        for k, p in sources_of(sources, "md", "txt"):
            if p.stat().st_size < 300000:
                docs.extend(
                    (k, f"Line {i}", line)
                    for i, line in enumerate(
                        p.read_text("utf-8-sig", errors="replace").splitlines(), 1
                    )
                )
        month = r"\b" + MON + r"\b"
        for k, loc, s in docs:
            m = re.search(
                month + r".{0,40}(?:to|until|through|[–-])\s*(?:\d+\s*)?" + month,
                s,
                re.I,
            )
            if m:
                out.add(
                    "A source gives the interval "
                    + m[0]
                    + ". Check that the stated convention applies to the series.",
                    k,
                    loc,
                    s,
                )
                break
        else:
            out.add("Start and end dates cannot be inferred from the period cell.")
        return out.finish()
    # A documented tariff eligibility rule is distinct from an invented screen.
    for k, loc, s in statements():
        match = CONDITION.search(s)
        if (
            match
            and match[3]
            and not periods
            and not has("growth|sold|purchas|loss|power factor|average demand")
        ):
            values = re.findall(
                r"(" + NUM + r")\s*" + re.escape(match[3]) + r"\b", q, re.I
            )
            if values:
                test = SWITCH[compare_sym(match[1])]
                out.add(
                    f"The catalogue uses {match[0]}. "
                    + ", ".join(
                        f"{v} {match[3]} "
                        + (
                            "passes"
                            if test(norm_num(v), norm_num(match[2]))
                            else "fails"
                        )
                        for v in values
                    )
                    + ". This evaluates only the stated threshold. Other eligibility conditions still apply.",
                    k,
                    loc,
                    s,
                )
                return out.finish()
    if has(
        r"\b(?:count|how many|number of)\b.{0,35}\b(?:rows?|periods?|records?|years?|entries|observations?)\b"
    ) and not CONDITION.search(q):
        out.add(
            f"{t.name} contains {len(labels)} period records from {t.label(first)} (row {t.records[first]['row']}) through {t.label(last)} (row {t.records[last]['row']}). The physical sheet extends to row {t.extent}.",
            sid,
            f"{t.cell(first, 'period')} to {t.cell(last, 'period')}",
        )
        if "claims" in fields:
            t.overview(out, sid)
            out.add(
                "Period labels: "
                + ", ".join(map(t.label, labels[:30]))
                + ". Value field: "
                + t.headers[t.col["claims"]]
                + "."
            )
        return out.finish()
    if has(r"\b(?:missing|blank|blanks|empty|unreported)\b") and not has(
        r"peak.*factor|convert"
    ):
        places = periods or ([focus] if has("first|last|initial|latest") else labels)
        if len(places) > 32:
            return
        missing = 0
        for p in places:
            empty = [
                role_title(k) for k in t.col if k != "period" and t.get(p, k) is None
            ]
            zero = [role_title(k) for k in t.col if k != "period" and t.get(p, k) == 0]
            if empty or zero or len(places) == 1:
                msg = f"{t.label(p)}: unavailable {', '.join(empty) or 'no fields'}, recorded zeros {', '.join(zero) or 'no fields'}."
                if get(p, "loss") is not None:
                    msg += " Loss " + shown("loss", get(p, "loss")) + "."
                out.add(msg)
                ref(p, [k for k in t.col if k != "period"])
                missing += len(empty)
        t.overview(out, sid)
        out.add(
            f"{missing} unavailable values across {len(places)} periods. Missing values cannot be imputed as zero from this record alone."
        )
        return out.finish()
    if "claims" in fields and (
        has(
            "decimal|fraction|valid|integer|household|percentage|proportion|per |ratio|share|take.up|coverage"
        )
        or "accounts" in fields
    ):
        k, cl = grid["claims"]
        val = cl.headers[cl.col["claims"]]
        averaged = bool(re.search("mean|average|avg|per month", val, re.I))
        if "accounts" in fields:
            overlaps = [
                p
                for p in cl.order()
                if get(p, "accounts") and get(p, "claims") is not None
            ]
            display = periods or overlaps[-1:]
            if not display or not set(display) <= set(overlaps):
                return
            for p in display:
                a, b = get(p, "claims"), get(p, "accounts")
                out.add(
                    f"For {cl.label(p)}, {fmt(a)} / {fmt(b)} = {ratio(a, b)}% ({fmt(1000 * a / b)} per 1,000 accounts)."
                )
                ref(p, ["claims", "accounts"])
            out.add(
                f"The numerator is “{val}”. A ratio to all accounts cannot establish uptake among eligible households without a matching eligibility denominator and a unique household count."
            )
            description("accounts")
        else:
            if not periods:
                focus = next(
                    (
                        p
                        for p in cl.order()
                        if get(p, "claims") and not get(p, "claims").is_integer()
                    ),
                    focus,
                )
            v = get(focus, "claims")
            if v is None:
                return
            out.add(
                f"{cl.label(focus)} reports {fmt(v)} under “{val}”. "
                + (
                    "A mean can be fractional even when each contributing count is integral. It cannot stand for unique households."
                    if averaged
                    else "A fractional count would require clarification of the measure."
                )
            )
            ref(focus, ["claims"])
        cl.overview(out, k)
        return out.finish()
    if "peak" in fields and (
        ("factor" in fields and has(r"\b(?:kw|mw|real power)\b"))
        or ("load" in fields and has(r"hour|kwh|energy"))
    ):
        peak = get(focus, "peak")
        want = "load" if "load" in fields and has("hour|kwh") else "factor"
        coef = get(focus, want)
        ref(focus, ["peak", want])
        if peak is None or coef is None:
            out.add(
                f"{label} lacks one of the required demand and factor values. Substitution by zero would be unjustified."
            )
        elif want == "load":
            hours = has(r"(" + NUM + r")\s*(?:hours?|hrs?|h)\b")
            out.add(
                f"{label} has {shown('peak', peak)} apparent demand and {shown(want, coef)} load factor. A single peak and a mean of monthly ratios cannot reconstruct annual real energy. kVA times hours gives apparent energy and conversion needs the power factor at corresponding times."
            )
            if hours:
                n = norm_num(hours[1])
                v = peak * n * coef
                out.add(
                    f"The assumed product {fmt(peak)} × {fmt(n)} × {fmt(coef)} = {fmt(v)} kVAh ({fmt(v / 1e6)} GVAh)."
                )
            for k in ["sold", "bought"]:
                if get(focus, k) is not None:
                    out.add(f"Recorded {role_title(k)}: {shown(k, get(focus, k))}.")
                    ref(focus, [k])
            absent = [t.label(p) for p in labels if get(p, "load") is None]
            if absent:
                out.add("Missing load factor in " + ", ".join(absent) + ".")
        else:
            v = peak * coef
            out.add(
                f"{label}: {fmt(peak)} kVA × {fmt(coef, 8)} = {fmt(v)} kW ({fmt(v / 1000)} MW) assuming the power factor applies at peak. This is an estimate, not a measured real-power peak."
            )
        description(want)
        description("peak")
        return out.finish()
    growth = has("growth|change|increase|decrease|recompute|previous|prior")
    quantities = [k for k in fields if k in ["peak", "bought", "sold"]]
    if (
        growth
        and len(periods) <= 1
        and quantities
        and not has("loss|minus|gap")
        and not CONDITION.search(q)
        and (periods or has(r"\bfirst\b|recompute|zero"))
    ):
        for k in quantities:
            target = "+" + k
            pos = focus
            if has("zero") and not periods:
                pos = next((p for p in labels if get(p, target) == 0), focus)
            n = labels.index(pos)
            if get(pos, target) is not None:
                out.add(
                    f"{t.label(pos)} published {role_title(target)}: {shown(target, get(pos, target))} (fraction {fmt(get(pos, target), 8)})."
                )
                ref(pos, [target])
            if n == 0:
                out.add(
                    "The first record has no prior value in this sheet. Independent growth reconstruction requires that earlier period."
                )
                ref(pos, [k])
            else:
                prev = labels[n - 1]
                u, v = get(prev, k), get(pos, k)
                if u and v is not None:
                    out.add(
                        f"{role_title(k)} changed by {shown(k, v - u)} from {t.label(prev)} ({shown(k, u)}) to {t.label(pos)} ({shown(k, v)}), or {ratio(v - u, u)}% against the earlier base. Coarse rounding can conceal a small change."
                    )
                    ref(prev, [k])
                    ref(pos, [k])
        return out.finish()
    constraints = []
    for hit in CONDITION.finditer(q):
        opts = named(q[: hit.start()])
        if not opts or opts[-1] not in grid:
            continue
        k = opts[-1]
        if (
            growth
            and q[max(0, hit.start() - 16) : hit.start()].find("growth") >= 0
            and "+" + k in grid
        ):
            k = "+" + k
        level = norm_num(hit[2])
        u = hit[3] or ""
        if pct(k) and (u or abs(level) > 1):
            level /= 100
        elif u:
            level *= unit_scale(u)
        constraints.append((k, compare_sym(hit[1]), level))
    if constraints:
        keep = []
        short = []
        for p in labels:
            ok = sum(
                get(p, k) is not None and SWITCH[op](get(p, k), v)
                for k, op, v in constraints
            )
            if ok == len(constraints):
                keep.append(p)
            elif ok == len(constraints) - 1:
                short.append(p)
        out.add(
            f"{len(keep)} of {len(labels)} periods qualify for "
            + ", ".join(
                f"{role_title(k)} {op} {shown(k, v)}" for k, op, v in constraints
            )
            + "."
        )
        for p in keep[:22]:
            out.add(
                f"{t.label(p)}: "
                + ", ".join(
                    f"{role_title(k)} {shown(k, get(p, k))}" for k, _, _ in constraints
                )
                + "."
            )
            ref(p, [k for k, _, _ in constraints])
        if 1 < len(constraints) and 0 < len(short) <= 4:
            out.add("Missed by one condition: " + ", ".join(map(t.label, short)) + ".")
        out.cite(
            sid,
            f"{t.name}, rows {t.records[first]['row']}–{t.records[last]['row']}",
            out.parts[0],
        )
        if len(keep) > 22:
            out.partial = True
        return out.finish()
    gap = has(
        r"\bloss(?:es)?\b|unsold|not (?:sold|billed)|gap|lost|minus|difference.*(?:sold|purchase)"
    )
    pooled = has("pool|combined|in total|total|overall|all periods|in aggregate")
    if (
        gap
        and {"sold", "bought"} <= set(grid)
        and (pooled or len(periods) < 2 or has("gap|minus|unsold|not sold"))
    ):
        if pooled:
            if len(periods) == 2:
                i, j = sorted(labels.index(p) for p in periods)
                use = labels[i : j + 1]
            else:
                use = periods or labels
        else:
            use = periods or [focus]
        if (
            not use
            or len(use) > 50
            or any(get(p, k) is None for p in use for k in ("sold", "bought"))
        ):
            return
        bought = sum(get(p, "bought") for p in use)
        sold = sum(get(p, "sold") for p in use)
        if not bought:
            return
        pctgap = (bought - sold) / bought
        out.add(
            f"{t.label(use[0])}"
            + (f" through {t.label(use[-1])}" if len(use) > 1 else "")
            + f": {fmt(bought)} kWh purchased minus {fmt(sold)} kWh sold leaves {shown('sold', bought - sold)}, or {shown('loss', pctgap)} of purchases."
        )
        published = [get(p, "loss") for p in use if get(p, "loss") is not None]
        if len(published) == 1 and len(use) == 1:
            delta = published[0] - pctgap
            out.add(
                f"Reported loss {shown('loss', published[0])} minus recalculated rate = {fmt(100 * delta, 6)} percentage points. "
                + (
                    "They agree to two decimals."
                    if round(published[0] * 100, 2) == round(pctgap * 100, 2)
                    else "Keep the published figure separate from the arithmetic check."
                )
            )
        elif len(published) > 1:
            out.add(
                f"The unweighted average of {len(published)} reported rates is {shown('loss', sum(published) / len(published))}. The pooled calculation weights each gap by the purchases in the same period."
            )
        for p in use:
            ref(p, ["bought", "sold", "loss"])
        description("loss")
        return out.finish()
    if (
        "accounts" in fields
        and has(r"\bper\b|households?|average use")
        and {"accounts", "sold"} <= set(grid)
    ):
        for p in periods or [focus]:
            a, b = get(p, "sold"), get(p, "accounts")
            if a is None or not b:
                return
            out.add(
                f"{t.label(p)}: {fmt(a)} kWh / {fmt(b)} accounts = {fmt(a / b)} kWh per account per period, or {fmt(a / b / 12)} kWh per month for a 12-month period. A household-only average requires residential sales and a matching household count."
            )
            ref(p, ["accounts", "sold"])
        description("accounts")
        return out.finish()
    if has("definition|define|meaning|what does .* mean|stand for") and not periods:
        for k in fields:
            if not description(k):
                h = grid[k][1]
                out.add(
                    f"{role_title(k)} is headed “{h.headers[h.col[k]]}”. A fuller definition requires a dictionary.",
                    grid[k][0],
                    f"{h.name}!{letter(h.col[k])}{h.row}",
                )
                out.partial = True
        return out.finish()
    if not fields:
        return
    least = has("lowest|least|minimum|smallest|fewest")
    highest = has("largest|highest|greatest|maximum|most|record peak|biggest")
    if not periods and (least or highest or pooled):
        for k in fields:
            if k == "claims" or "claims" not in fields:
                keyname = "+" + k if has("growth") and "+" + k in grid else k
                name, tab = grid[keyname]
                pairs = {
                    p: get(p, keyname)
                    for p in tab.order()
                    if get(p, keyname) is not None
                }
                if not pairs:
                    continue
                if least or highest:
                    for ask, fn, kind in (
                        (least, min, "minimum"),
                        (highest, max, "maximum"),
                    ):
                        if not ask:
                            continue
                        v = fn(pairs.values())
                        winners = [p for p, u in pairs.items() if u == v]
                        out.add(
                            f"{role_title(keyname)} {kind}: {shown(keyname, v)} in "
                            + ", ".join(tab.label(p) for p in winners)
                            + "."
                        )
                        for p in winners:
                            ref(p, [keyname])
                        if k == "peak":
                            out.add(
                                "Peak demand is apparent power. It cannot be read as energy in kWh."
                            )
                elif not pct(keyname):
                    out.add(
                        f"Total {role_title(k)} for {len(pairs)} reported periods: {shown(k, sum(pairs.values()))}."
                    )
                    if k == "peak":
                        out.add(
                            "The sum of individual peaks is not a simultaneous demand."
                        )
                out.cite(
                    name,
                    f"{tab.name}, {letter(tab.col[keyname])} column, rows {tab.records[tab.order()[0]]['row']}–{tab.records[tab.order()[-1]]['row']}",
                    f"{len(pairs)} numeric records of {role_title(keyname)}.",
                )
        return out.finish()
    if not periods:
        if has("last|latest|first|earliest|final|most recent"):
            periods = [focus]
        else:
            return
    chosen_periods = sorted(periods, key=labels.index)
    directions = []
    for k in fields:
        u = grid[k][1]
        if any(p not in u.records for p in periods):
            out.partial = True
            continue
        vals = [get(p, k) for p in chosen_periods]
        out.add(
            role_title(k).capitalize()
            + ": "
            + ", ".join(
                f"{u.label(p)} {shown(k, v)}" for p, v in zip(chosen_periods, vals)
            )
            + "."
        )
        for p in chosen_periods:
            ref(p, [k])
        if len(vals) > 1 and vals[0] is not None and vals[-1] is not None:
            delta = vals[-1] - vals[0]
            directions.append((delta > 0) - (delta < 0))
            if pct(k):
                out.add(f"Difference {fmt(100 * delta)} percentage points.")
            else:
                out.add(
                    f"Difference {shown(k, delta)}, {ratio(delta, vals[0])}% relative to the first displayed period."
                )
                kg = "+" + k
                if (
                    get(chosen_periods[-1], kg) is not None
                    and labels.index(chosen_periods[-1])
                    - labels.index(chosen_periods[0])
                    == 1
                ):
                    out.add(
                        f"Sheet growth {shown(kg, get(chosen_periods[-1], kg))} (fraction {fmt(get(chosen_periods[-1], kg), 8)})."
                    )
                    ref(chosen_periods[-1], [kg])
    if len(directions) > 1:
        out.add(
            "All changes have the same direction."
            if len(set(directions)) == 1
            else "The directions of change differ."
        )
    return out.finish()
