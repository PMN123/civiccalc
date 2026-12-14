# SPDX-License-Identifier: Apache-2.0
"""Regenerate an arithmetic regression panel, independent of any competition data."""

from __future__ import annotations

import argparse
import csv
import json
import random
import re
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from openpyxl import Workbook

from civiccalc import ask


def cases(folder: Path, rng: random.Random):
    """Each draw rewrites the data, field order, identifiers and input values."""
    start = datetime(2031, 1, 1) + timedelta(days=rng.randrange(700))
    day = start.date().isoformat()
    step = rng.choice([10, 15, 20, 30, 60])
    count = 1440 // step
    data = [[rng.randint(0, 14) for _ in range(count)] for _ in range(2)]
    serials = rng.sample(range(11, 90), 2)
    target = rng.randrange(2)
    s = serials[target]
    readings = folder / "measurements.csv"
    unit = folder / "units.json"
    unit.write_text(
        json.dumps(
            {
                "survey": {
                    "units": "Meter readings in kW, averaged over each reported interval."
                }
            }
        )
    )
    with readings.open("w", newline="") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["timestamp", *(f"Q_{x:03}" for x in serials)])
        for j in range(count):
            w.writerow([start + timedelta(minutes=step * j), data[0][j], data[1][j]])
    files = {"measurements": readings, "units": unit}
    meter_terms = rng.choice(["meter", "client", "customer"])
    expected = sum(data[target]) * step / 60
    yield (
        "interval energy",
        f"How many kWh did {meter_terms} {s} use on {day}?",
        files,
        r"([\d.]+) kWh from",
        expected,
    )
    peak = max(x + y for x, y in zip(*data))
    yield (
        "coincident demand",
        f"What was the coincident peak on {day}?",
        files,
        r"coincident maximum ([\d.]+) kW",
        peak,
    )
    yield (
        "unknown meter",
        f"How many kWh did meter 999 use on {day}?",
        files,
        None,
        None,
    )
    yield (
        "no unit",
        f"How much energy did meter {s} use on {day}?",
        {"measurements": readings},
        None,
        None,
    )
    records = folder / "buildings.csv"
    guide = folder / "variables.xlsx"
    header = ["Ward", "Layout", "Heat_Index", "Peak_Load"]
    rng.shuffle(header)
    vals = [rng.randint(20, 90) for _ in range(rng.randint(8, 20))]
    threshold = rng.randrange(25, 85)
    with records.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=header)
        w.writeheader()
        for j, v in enumerate(vals):
            w.writerow(
                {
                    "Ward": "Vale" if j % 2 == 0 else "Grove",
                    "Layout": "Atrium" if j % 3 == 0 else "Studio",
                    "Heat_Index": v,
                    "Peak_Load": v + 5,
                }
            )
    book = Workbook()
    sheet = book.active
    sheet.append(["Field", "Type", "Label", "Units", "Notes"])
    for h in reversed(header):
        sheet.append(
            [
                h,
                "variable",
                h,
                {"Heat_Index": "kWh/m²", "Peak_Load": "kW"}.get(h, ""),
                "Invented buildings",
            ]
        )
    book.save(guide)
    book.close()
    sources = {"design": records, "guide": guide}
    i = rng.randrange(len(vals))
    size = rng.randint(12, 70)
    yield (
        "per area",
        f"Scale Heat_Index on line {i + 2} to {size} m².",
        sources,
        r"area units gives ([\d.]+)",
        vals[i] * size,
    )
    yield (
        "threshold",
        f"How many rows have Heat_Index above {threshold}?",
        sources,
        r"^(\d+) of ",
        sum(v > threshold for v in vals),
    )
    yield (
        "row change",
        f"Change in Heat_Index between lines 2 and {len(vals) + 1}?",
        sources,
        r"changes by (-?[\d.]+) kWh",
        vals[-1] - vals[0],
    )
    yield "absent row", "Find Heat_Index on CSV line 5000.", sources, None, None
    model = folder / "space.ifc"
    width, height, depth = [rng.randrange(2, 15) for _ in range(3)]
    multiplier = rng.choice([1, 1000])
    prefix = ".MILLI." if multiplier == 1000 else "$"
    model.write_text(f"""ISO-10303-21;
HEADER;
FILE_SCHEMA(('IFC4'));
ENDSEC;
DATA;
#1=IFCBUILDINGSTOREY('floor',$,'East',$,$,$,$,$,$,0.);
#2=IFCSPACE('room',$,'Loft',$,$,$,#5,'Room',$);
#3=IFCSIUNIT(*,.LENGTHUNIT.,{prefix},.METRE.);
#4=IFCUNITASSIGNMENT((#3));
#5=IFCPRODUCTDEFINITIONSHAPE($,$,(#6));
#6=IFCSHAPEREPRESENTATION($,'Body','SweptSolid',(#7));
#7=IFCEXTRUDEDAREASOLID(#8,$,#9,{depth * multiplier}.);
#8=IFCRECTANGLEPROFILEDEF(.AREA.,$,$,{width * multiplier}.,{height * multiplier}.);
#9=IFCDIRECTION((0.,0.,1.));
#10=IFCRELAGGREGATES('link',$,$,$,#1,(#2));
ENDSEC;
END-ISO-10303-21;
""")
    yield (
        "projected area",
        "What is the footprint of Loft?",
        {"model": model},
        r"projects to ([\d.]+) m²",
        width * height,
    )
    yield (
        "vertical span",
        "What is the vertical extent of Loft?",
        {"model": model},
        r"\(span ([\d.]+) m\)",
        depth,
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--seed", type=int, default=7821)
    p.add_argument("--draws", type=int, default=24)
    opts = p.parse_args()
    if opts.draws < 1:
        p.error("Choose at least one draw.")
    rng = random.Random(opts.seed)
    total = Counter()
    passed = Counter()
    for _ in range(opts.draws):
        with TemporaryDirectory() as folder:
            for group, q, files, pattern, expected in cases(Path(folder), rng):
                total[group] += 1
                result = ask(q, files)
                if expected is None:
                    ok = result.status == "deferred" and not result.evidence
                else:
                    m = re.search(pattern, result.text.replace(",", ""))
                    ok = (
                        result.status == "candidate"
                        and m is not None
                        and abs(float(m[1]) - expected) < 1e-5
                        and result.evidence
                        and {e.source for e in result.evidence} == set(files)
                        and all(e.location and e.observation for e in result.evidence)
                    )
                if ok:
                    passed[group] += 1
    print(f"Seed {opts.seed} • {opts.draws} draws")
    for group, n in total.items():
        print(f"{group:24} {passed[group]:4}/{n}")
    print(f"All checks               {sum(passed.values()):4}/{sum(total.values())}")
    if total != passed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
