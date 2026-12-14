# SPDX-License-Identifier: Apache-2.0
"""Generated fixtures for arithmetic and evidence checks."""

import csv
import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path

from civiccalc.quantitative import solve


class Fixture(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)
        self.src = {}

    def add(self, sid, file, text=None):
        self.src[sid] = p = self.root / file
        if text is not None:
            p.write_text(text)
        return p

    def ask(self, q, *expected):
        a = solve(q, "", self.src)
        self.assertIsNotNone(a, q)
        self.assertGreater(len(a[1]), 0)
        for k, loc, text in a[1]:
            self.assertTrue(k in self.src and loc and text)
        for x in expected:
            self.assertIn(x, a[0])


class Meter(Fixture):
    def setUp(self):
        super().setUp()
        d = dt.datetime(2031, 1, 2)
        self.p = self.add(
            "A",
            "example.csv",
            "time;KV_056;KV_029\n"
            + "".join(
                f"{d + dt.timedelta(minutes=15 * i)};{i % 2 * 2},0;{3 + 2 * (i % 2 == 0)},0\n"
                for i in range(192)
            ),
        )
        self.add("B", "units.json", json.dumps({"metadata": {"units": "Power in kW."}}))

    def test_power(self):
        self.ask(
            "What energy was used by client 29 on 2 January 2031?",
            "96 kWh",
            "4 kW",
            "1.25 kWh",
        )
        self.ask(
            "What is the peak of KV_056 on 2031-01-02?", "2 kW", "2031-01-02 00:15"
        )
        self.ask("What was the coincident peak in 2031?", "5 kW", "7 kW")
        self.ask(
            "How much energy is removed by a 4.5 kW cap for the combined load on 2031-01-02?",
            "12 kWh",
        )
        self.ask(
            "For client 29 on 2031-01-02 how much is the charge at €0.10/kWh before 12:00, €0.20/kWh afterwards?",
            "14.40",
        )
        self.ask("What percentage of labels were zero for KV_056 on 2031-01-02?", "50%")

    def test_threshold_and_interval_controls(self):
        for unsupported in (
            "What is the median load in the full data?",
            "Forecast the peak of client 29 in 2035.",
            "Find the maximum of all the meters except client 56.",
            "What was the load for meter 200?",
            "What was the total kWh for meter 29 on 2031-01-01?",
            "Give the charge under my schedule for meter 29.",
            "Estimate meter 56 power on January 2, 2030.",
        ):
            self.assertIsNone(solve(unsupported, "", self.src), unsupported)
        self.ask("For 2031-01-02 what is the largest load for KV_029?", "5 kW")
        self.ask(
            "On 2031-01-02, budget €11. KV_056 90% for €4 and KV_029 20% for €11. Which saves most energy?",
            "select KV_056",
            "21.6 kWh",
        )
        self.ask("How many kWh for KV_029 on 2031-01-02 and 2031-01-03?", "0 kWh (0%)")
        self.p.write_text(self.p.read_text().replace(";5,0", ";7,0"))
        self.ask("For 2031-01-02 what is the largest load for KV_029?", "7 kW")

    def test_limits(self):
        self.assertIsNone(
            solve("What energy was used by client 31 on 2031-01-02?", "", self.src)
        )
        self.ask("Can I map these meters by district?", "no location")
        self.ask("How many clients are in this file?", "2 meter columns")
        self.ask("How many rows in 2031?", "192 rows")
        self.ask("When was the first positive load for KV_056?", "2031-01-02 00:15")
        self.src.pop("B")
        self.assertIsNone(solve("How many kWh for client 56?", "", self.src))


class Bike(Fixture):
    def setUp(self):
        super().setUp()
        d = dt.date(2031, 1, 2)
        daily = ["instant,dteday,workingday,weekday,wind,casual,registered,cnt"]
        hourly = [daily[0] + ",hr"]
        for j in range(4):
            records = [(j + k, k * 2) for k in range(24) if j != 2 or k != 10]
            a, b = map(sum, zip(*records))
            date = d + dt.timedelta(days=j)
            daily.append(
                f"{j + 1},{date},{j % 2},{date.weekday()},0.25,{a},{b},{a + b}"
            )
            for k in range(24):
                if j == 2 and k == 10:
                    continue
                a, b = j + k, k * 2
                hourly.append(
                    f"{len(hourly)},{date},{j % 2},{date.weekday()},0.25,{a},{b},{a + b},{k}"
                )
        self.add("D", "d.csv", "\n".join(daily))
        self.add("H", "h.csv", "\n".join(hourly))
        self.add(
            "Z", "notes.txt", "- wind: index divided by 70\n- workingday: Day of work."
        )

    def test_negative(self):
        for unsupported in (
            "How many dolphins were surveyed on 2031-01-04?",
            "How many journeys will be made next season?",
            "Predict the busiest hour for 2034.",
            "Estimate the median demand by workingday.",
            "Were there more records on 2055-01-04?",
        ):
            self.assertIsNone(solve(unsupported, "", self.src), unsupported)
        self.ask(
            "How many distinct users rode on 2031-01-04?", "Without person identifiers"
        )
        self.add("H2", "h2.csv", self.src["H"].read_text())
        self.assertIsNone(solve("Which hour was busiest?", "", self.src))

    def test_coverage(self):
        self.ask("Are there missing hours?", "1 absent across 1 dates")
        self.ask(
            "What was the mean wind for hourly data on 2031-01-04?",
            "0.239583",
            "0.250000",
            "Missing hours 10",
        )
        self.ask("Is 4 January 2031 a working day?", "workingday=0")
        self.ask(
            "How many hourly records are there on January 2, 2031?", "24 hourly records"
        )
        self.ask("What was the unscaled wind on the first day?", "17.5")

    def test_totals(self):
        self.ask(
            "Is it possible to join on instant = 3?", "2031-01-04", "2031-01-02 hour 2"
        )
        self.ask("Compute the total for January 2031.", "cnt 3,424")
        self.ask(
            "What was the difference in mean daily rentals by workingday?",
            "workingday=1",
            "workingday=0",
        )
        self.ask("What hour on working days has the highest average count?", "hour 23")
        self.ask(
            "Which day was busiest and what share were casual?",
            "2031-01-05",
            "38.6667%",
        )
        self.ask("How many days exceed 870 rentals?", "1 of 4 days")
        self.ask("Can a nearest station be identified?", "lack coordinates")


class Simulation(Fixture):
    def setUp(self):
        super().setUp()
        import openpyxl

        wb = openpyxl.Workbook()
        sh = wb.active
        sh.title = "Runs"
        header = ["X1", "X2", "X3", "Y1", "Y2"]
        sh.append(header)
        rows = [
            [1, 3, 7, 10.155, 20],
            [1, 4, 9, 11, 18],
            [2, 3, 8, 9, 22],
            [2, 4, 10, 8, 25],
        ]
        for row in rows:
            sh.append(row)
        wb.save(self.add("BOOK", "cases.xlsx"))
        with self.add("TAB", "cases.csv").open("w") as f:
            writer = csv.writer(f)
            writer.writerow(header)
            for row in reversed(rows):
                writer.writerow([round(k, 2) for k in row])
        self.add(
            "CAT",
            "key.json",
            json.dumps(
                {
                    "variables": [
                        dict(
                            name=k,
                            description=desc,
                            role="feature" if k.startswith("X") else "target",
                        )
                        for k, desc in zip(
                            header,
                            [
                                "Wall area",
                                "Roof area",
                                "Surface area",
                                "Heat load",
                                "Cool load",
                            ],
                        )
                    ]
                }
            ),
        )

    def test_data(self):
        self.ask("How many rows in the worksheet?", "4 nonempty records")
        self.ask("For Y1 and Y2 what units should I use?", "unspecified")
        self.ask("Is X3 = X1 + 2 × X2 true in all designs?", "4 of 4")
        self.ask(
            "Compare workbook cell D2 for Y1 to the CSV.", "10.155", "0.005", "line 5"
        )
        self.ask("If I join these files on X1, X2, X3, how many match?", "4 of 4")
        self.ask(
            "How many pairs of X1 and X2?", "4 distinct combinations", "0 are absent"
        )

    def test_missing_meta(self):
        self.assertIsNone(solve("What was the lowest Y1 for X9=4?", "", self.src))
        self.assertIsNone(solve("Forecast Y1 given X2=3.", "", self.src))
        page = json.loads(self.src["CAT"].read_text())
        page["missing_values_symbol"] = None
        for v in page["variables"]:
            v["units"] = "None"
        self.src["CAT"].write_text(json.dumps(page))
        self.assertNotIn(
            "None", solve("Is the workbook missing any entries?", "", self.src)[0]
        )
        self.assertNotIn("None", solve("What are the units of Y1?", "", self.src)[0])
        self.src.pop("CAT")
        self.assertIsNone(solve("Compute Y1 with X1=1.", "", self.src))

    def test_contrasts(self):
        self.ask("Which row minimizes Y1 subject to Y2 <= 20?", "2 of 4", "Row 2")
        self.ask("What is the change in Y1 for X1=1 as X2 moves from 3 to 4?", "0.845")
        self.ask("How many rows have Y1 > Y2?", "0 of 4")
        self.ask("List all Pareto designs, minimizing Y1 and Y2.", "4 configurations")
        self.ask("At which weight are rows 2 and 3 equal for Y1 and Y2?", "Tie at")
        self.ask("What is the lowest Y1 for X2=4?", "minimum 8")
        self.ask("Compute the sum of Y1.", "38.155")


class Utility(Fixture):
    def setUp(self):
        super().setUp()
        import openpyxl

        wb = openpyxl.Workbook()
        sh = wb.active
        sh.title = "Electric network"
        sh.append(
            [
                "Reporting period",
                "Peak demand (MVA)",
                "Growth",
                "Electricity purchased (MWh)",
                "Growth",
                "Energy sold (kWh)",
                "Growth",
                "Loss (%)",
                "Power factor",
                "Average load factor",
                "Customer accounts",
            ]
        )
        sh.append(["2030/31", 2, 0.02, 150, 0, 135000, 0.06, 0.1, None, 0.6, 1000])
        sh.append(
            [
                "2031/32",
                2.5,
                "=B3/B2-1",
                160,
                "=D3/D2-1",
                144000,
                "=(F3-F2)/F2",
                0.11,
                0.85,
                0.5,
                1100,
            ]
        )
        sh.append(
            [
                "2032/33",
                2.499,
                0,
                175,
                "=D4/D3-1",
                150000,
                "=F4/F3-1",
                0.145,
                0.9,
                0.6,
                1200,
            ]
        )
        wb.save(self.add("N", "grid.xlsx"))
        wb = openpyxl.Workbook()
        sh = wb.active
        sh.title = "Subsidy"
        sh.append(["Fiscal year", "Average claims per month"])
        sh.append(["30/31", 70.25])
        sh.append(["31/32", 110])
        sh.append(["32/33", 144])
        wb.save(self.add("C", "relief.xlsx"))
        self.add(
            "J",
            "catalogue.json",
            json.dumps(
                {
                    "info": "Consumption must be below 175 kWh per month for this allowance."
                }
            ),
        )

    def test_period(self):
        self.ask(
            "What is the loss for 2031/32, is the reported loss consistent with purchases and sales?",
            "10%",
            "11%",
            "1 percentage points",
        )
        self.ask(
            "Pooled loss across 2030/31 to 2031/32?", "310,000 kWh", "10%", "10.5%"
        )
        self.ask("How much energy was sold per customer in 2032/33?", "125 kWh")
        self.ask("What is the highest peak demand?", "2,500 kVA", "2031/32")
        self.ask(
            "Compare peak demand and sold energy from 2030/31 to 2031/32",
            "500 kVA",
            "25%",
            "9,000 kWh",
        )
        self.ask("How many period records in electricity table?", "3 period records")
        self.ask("Does the final period match calendar 2033?", "2032/33")
        self.ask(
            "Which years have peak demand above 2,100 kVA and have losses below 14%?",
            "1 of 3",
            "2031/32",
        )

    def test_units(self):
        self.ask("Does 2030/31 have a blank power factor?", "power factor", "imputed")
        self.ask(
            "If the power factor holds at peak demand, how many kW is that for 2031/32?",
            "2,125 kW",
        )
        self.ask(
            "Is the product of the load factor and peak kVA over 8760 hours an estimate for 2031/32?",
            "10,950,000 kVAh",
        )
        self.ask("Can I recompute peak growth for the first year?", "2%", "no prior")
        self.ask(
            "Does zero peak demand growth in 2032/33 imply no change?",
            "-1 kVA",
            "-0.04%",
        )
        self.ask("Can we compute billing revenue?", "no price schedule")
        self.ask("What is total energy sold?", "429,000 kWh")

    def test_claims(self):
        self.ask(
            "Are 175 kWh and 174 kWh eligible under the rule?",
            "175 kWh fails",
            "174 kWh passes",
        )
        self.ask("Why are claims fractional in 2030/31?", "70.25", "mean")
        self.ask(
            "Ratio of claims to accounts for 2031/32?", "10%", "eligible households"
        )
        self.ask("What was the change in claims from 2030/31 to 2032/33?", "73.75")

    def test_control(self):
        self.ask("Calculate revenue in 2030/31 at $0.11/kWh.", "$14,850")
        for unsupported in (
            "What is the median peak demand?",
            "Calculate energy sales for 2080/81.",
            "How many vehicles were registered for 2030/31?",
            "Predict growth for 2032/33.",
        ):
            self.assertIsNone(solve(unsupported, "", self.src), unsupported)

    def test_formula(self):
        import openpyxl

        from civiccalc.quantitative.utility import quantity

        sheet = openpyxl.Workbook().active
        sheet["A1"] = 0
        sheet["A2"] = "=A2"
        sheet["A3"] = "=A4"
        sheet["A4"] = "=A3"
        sheet["A5"] = "=9/0"
        sheet["A6"] = "=ROUND(3.1)"
        sheet["A7"] = "=8**2"
        sheet["A8"] = "=-8*$A$1+2"
        for i in range(2, 8):
            self.assertIsNone(quantity(sheet.cell(i, 1)))
        self.assertEqual(quantity(sheet["A8"]), 2)
