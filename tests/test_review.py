# SPDX-License-Identifier: Apache-2.0
"""Exercise the installed package on included quarter-hour readings."""

from pathlib import Path
from unittest import TestCase

from civiccalc import engine
from civiccalc.engine import ask, validate


class MeterFilters(TestCase):
    def setUp(self):
        self.src = {
            p.name: p for p in Path(engine.__file__).with_name("example").glob("*.*")
        }

    def test_dayparts(self):
        for spec, want in [
            ("", "78 kWh"),
            ("before noon", "36 kWh"),
            ("from 12:00", "42 kWh"),
        ]:
            r = ask(
                f"How much energy did client 27 use {spec} on 2032-04-05?", self.src
            )
            self.assertIn(want, r.text)
            self.assertEqual({e.source for e in r.evidence}, set(self.src))
        self.assertIn(
            "40 of 96",
            ask(
                "How many readings of client 27 were greater than 3 kW?", self.src
            ).text,
        )

    def test_absence(self):
        for when in [
            "on weekends",
            "in March 2032",
            "in Q1 2032",
            "on 05/04/2032",
            "on 2033-02-29",
        ]:
            with self.subTest(when=when):
                self.assertEqual(
                    ask(
                        "How much load did meter 27 consume " + when + "?", self.src
                    ).status,
                    "deferred",
                )

    def test_proof(self):
        for v in [
            ("12", []),
            ("42", [("unassigned", "row 1", "42")]),
            ("7", [("units.json", "", "7")]),
        ]:
            self.assertIsNone(validate("example", v, self.src))
