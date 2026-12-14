# SPDX-License-Identifier: Apache-2.0
"""Audit counts, rounding and reported sample sizes in text-layer survey tables."""

import re
from dataclasses import dataclass
from decimal import ROUND_CEILING, Decimal
from functools import lru_cache


@dataclass(frozen=True)
class Frequency:
    name: str
    count: int
    share: Decimal
    page: int
    line: int


def words(s):
    return {v.rstrip("s") for v in re.findall(r"\w{3,}", s.lower())} - set(
        "table figure result total number percent percentage respondents respondent survey given data count were survey from using each what with into this which how can the for state should reported and would could that are author estimate".split()
    )


def candidates(percent, n):
    """Find the interval of integral counts compatible with a printed percentage."""
    p = Decimal(percent)
    delta = Decimal(5).scaleb(p.as_tuple().exponent - 1)
    ceil = lambda a: int(a.to_integral_value(rounding=ROUND_CEILING))
    return max(0, ceil((p - delta) * n / 100)), min(n, ceil((p + delta) * n / 100) - 1)


def tables(lines):
    title = ""
    base = None
    block = []
    basepos = None
    for page, line, body in lines:
        t = " ".join(body.replace("|", " ").split())
        m = re.match(
            r"^(.{1,160}?)\s+(\d[\d,]*)\s*(?:\(\s*|\s+)(\d{1,3}(?:\.\d+)?)\s*%?\s*\)?$",
            t,
        )
        n = re.search(r"\bn\s*[=:]\s*([\d,]+)", t, re.I)
        if m and not n and float(m[3]) <= 100 and re.search(r"[a-zA-Z]", m[1]):
            block.append(
                Frequency(m[1], int(m[2].replace(",", "")), Decimal(m[3]), page, line)
            )
        else:
            if len(block) > 1:
                yield title, base, basepos, block
            block = []
            if n:
                base = int(n[1].replace(",", ""))
                title = t
                basepos = (page, line)
            elif re.match(r"(?:Table|Fig)\s*\d+", t, re.I):
                title = t
                base = None
                basepos = None
            elif 3 < len(t) < 100:
                title = t
    if len(block) > 1:
        yield title, base, basepos, block


@lru_cache(36)
def parse(path, mtime):
    import pdfplumber

    rows = []
    if path.stat().st_size > 42_000_000:
        return []
    with pdfplumber.open(path) as document:
        for pg in document.pages[:75]:
            content = pg.extract_text(x_tolerance=1.4) or ""
            rows.extend(
                (pg.page_number, j, t) for j, t in enumerate(content.splitlines(), 1)
            )
            pg.close()
    return list(tables(rows))


def match(sources):
    return 1 <= sum(p.suffix.lower() == ".pdf" for p in sources.values()) <= 8


def solve(question, context, sources):
    if not match(sources) or not re.search(
        r"percent|%|sample size|respondent|participant|denominator|survey|proportion|share|unaccounted|add up|rounding",
        question,
        re.I,
    ):
        return
    q = question.casefold()
    keys = words(q)
    options = []
    for sid, path in sources.items():
        if path.suffix.lower() != ".pdf":
            continue
        try:
            blocks = parse(path, path.stat().st_mtime_ns)
        except (OSError, ValueError, TypeError):
            continue
        for title, n, where, rows in blocks:
            score = (
                sum(len(words(r.name) & keys) for r in rows)
                + len(words(title) & keys) * 2
                + len(words(title) & words(context or ""))
            )
            if n and str(n) in q.replace(",", ""):
                score += 2
            score += sum(2 for r in rows if str(r.share) + "%" in q)
            if score:
                options.append((score, sid, title, n, where, rows))
    if not options:
        return
    options.sort(reverse=True, key=lambda x: x[0])
    if (
        len(options) > 1
        and options[0][0] == options[1][0]
        and options[0][5] != options[1][5]
    ):
        return
    _, sid, title, n, pos, rows = options[0]
    if len(rows) > 50:
        return
    refs = []

    def proof(r):
        return (
            sid,
            f"Page {r.page}, text line {r.line}",
            f"{r.name}: {r.count:,} ({r.share}%)",
        )

    if n:
        refs.append((sid, f"Page {pos[0]}, text line {pos[1]}", f"Printed base {n:,}"))
    target = [
        r
        for r in rows
        if f"{r.share}%" in q
        or len(words(r.name) & keys) >= max(1, len(words(r.name)) * 0.6)
    ]
    total = sum(r.count for r in rows)
    if n and re.search(
        r"denominator|add up|unaccounted|sums?|mismatch|inconsisten|rounded|rounding|missing|consistent",
        q,
    ):
        body = f"{title}. The listed counts add to {total:,} against a stated base of {n:,}. "
        body += f"The difference (base less sum) is {n - total:,}. "
        for r in (target or rows)[:8]:
            matched = [
                str(k)
                for k in dict.fromkeys([n, total])
                if k
                and candidates(r.share, k)[0] <= r.count <= candidates(r.share, k)[1]
            ]
            lo, hi = candidates(r.share, n)
            body += (
                f"{r.name}: {r.count:,} ({r.share}%). At n={n:,} the rounded percentage "
                + (
                    f"requires {lo}–{hi} cases"
                    if lo <= hi
                    else "has no integral solution"
                )
                + ". "
            )
            if matched:
                body += "Compatible listed bases: " + ", ".join(matched) + ". "
        body += "A gap alone does not establish the reason for missing responses."
        return body.strip(), refs + [proof(r) for r in rows]
    if target:
        response = []
        for r in target:
            msg = f"{r.name}: {r.count:,} ({r.share}%)."
            if n:
                msg += f" Based on {n:,}, the exact ratio is {r.count * 100 / n:.4f}%."
            response.append(msg)
            refs.append(proof(r))
        if len(target) == 2:
            a, b = target
            response.append(
                f"First minus second: {a.count - b.count:,} observations, {a.share - b.share} percentage points."
            )
        if re.search("highest|lowest|largest|smallest|most common|least common", q):
            lo, hi = min(rows, key=lambda r: r.share), max(rows, key=lambda r: r.share)
            response.append(
                f"Highest: {hi.name} ({hi.share}%). Lowest: {lo.name} ({lo.share}%)."
            )
            refs.extend([proof(hi), proof(lo)])
        return (
            " ".join(response),
            refs,
            (
                "partial"
                if re.search("why|explain|how would|recommend|assumption|threshold", q)
                else "full"
            ),
        )
