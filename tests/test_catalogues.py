# SPDX-License-Identifier: Apache-2.0
"""Artificial schedules, declared units, projected areas and table audits."""

from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from openpyxl import Workbook

from civiccalc import blueprint, dictionary, survey


class Building(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.file = Path(folder.name) / "garden.ifc"
        self.file.write_text("""ISO-10303-21;
HEADER;
FILE_SCHEMA(('IFC4'));
ENDSEC;
DATA;
#1=IFCBUILDINGSTOREY('a',$,'Tower',$,$,$,$,$,$,2000.);
#2=IFCSPACE('b',$,'Juniper',$,$,#10,#11,'Kitchen',$);
#3=IFCSPACE('c',$,'Holly',$,$,$,$,'Porch',$);
#4=IFCRELAGGREGATES('b',$,$,$,#1,(#2,#3));
#5=IFCSIUNIT(*,.LENGTHUNIT.,.MILLI.,.METRE.);
#6=IFCUNITASSIGNMENT((#5));
#7=IFCCARTESIANPOINT((1000.,2000.,3000.));
#8=IFCAXIS2PLACEMENT3D(#7,$,$);
#9=IFCDIRECTION((0.,0.,1.));
#10=IFCLOCALPLACEMENT($,#8);
#11=IFCPRODUCTDEFINITIONSHAPE($,$,(#12));
#12=IFCSHAPEREPRESENTATION($,'Body','SweptSolid',(#13));
#13=IFCEXTRUDEDAREASOLID(#14,$,#9,2750.);
#14=IFCRECTANGLEPROFILEDEF(.AREA.,$,$,4000.,3000.);
#15=IFCPROPERTYSINGLEVALUE('NetArea',$,IFCLABEL('11,25'),$);
#16=IFCPROPERTYSINGLEVALUE('Flat',$,IFCLABEL('32'),$);
#17=IFCPROPERTYSET('d',$,'Survey',$,(#15,#16));
#18=IFCRELDEFINESBYPROPERTIES('e',$,$,$,(#2,#3),#17);
ENDSEC;
END-ISO-10303-21;
""")
        self.src = {"building": self.file}

    def test_measure(self):
        ans, ev, status = blueprint.solve(
            "What is the projected footprint, height and charge at $4 per square metre for Juniper?",
            "",
            self.src,
        )
        self.assertEqual(status, "full")
        for t in ["12.00 m²", "2.75 m", "48.00", "+0.75"]:
            self.assertIn(t, ans)
        self.assertTrue(any("#13" in v[1] for v in ev))

    def test_flat(self):
        ans, *_ = blueprint.solve(
            "What is the total reported area of flat 32?", "", self.src
        )
        for t in ["22.50", "Juniper", "Holly"]:
            self.assertIn(t, ans)

    def test_occupancy(self):
        self.assertIsNone(
            blueprint.solve("How many occupants are in Juniper?", "", self.src)
        )

    def test_ambiguity(self):
        self.assertIsNone(
            blueprint.solve("What is the total reported area of flat 33?", "", self.src)
        )
        self.assertIsNone(
            blueprint.solve(
                "What is the footprint of Juniper?",
                "",
                self.src | {"mirror": self.file},
            )
        )
        self.file.write_text(self.file.read_text().replace(".MILLI.", ".UNSUPPORTED."))
        self.assertEqual(
            blueprint.solve("What is the footprint of Juniper?", "", self.src)[2],
            "partial",
        )


class Catalogue(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.data = Path(folder.name) / "samples.csv"
        self.lookup = self.data.with_suffix(".xlsx")
        self.data.write_text(
            "Town,Climate,Solar_Index,Heat_Net\nPine,Cool,9,24\nBay,Warm,4,8\nBay,Warm,5,10\nPine,Warm,3,40\n"
        )
        w = Workbook()
        t = w.active
        t.append(["Field", "Storage", "Label", "Units", "Meaning"])
        for k, u in [
            ("Town", ""),
            ("Climate", ""),
            ("Solar_Index", "points"),
            ("Heat_Net", "kWh/m²"),
        ]:
            t.append([k, "", k, u, "Fictional value"])
        w.save(self.lookup)
        w.close()
        self.src = {"A": self.data, "B": self.lookup}

    def ask(self, q):
        text, proof, status = dictionary.solve(q, "", self.src)
        self.assertTrue(all(s in self.src for s, _, _ in proof))
        return text

    def test_bind(self):
        self.assertIn("kWh/m²", self.ask("What units does Heat_Net have?"))
        self.assertIn("2 of 4", self.ask("How many rows have Heat_Net above 10?"))
        self.assertIn("minimum 8 on line 3", self.ask("Find the minimum Heat_Net."))
        self.assertIn("mean 32", self.ask("What is average Heat_Net by Town?"))
        self.assertIn(
            "changes by -16",
            self.ask("What is the change in Heat_Net between lines 2 and 3?"),
        )

    def test_modifiers(self):
        self.assertIn(
            "3 of 4", self.ask("How many rows have Town Bay or Climate Cool?")
        )
        self.assertIn("2 distinct", self.ask("How many distinct towns are there?"))
        for q in (
            "What is the mean Heat_Net excluding Bay?",
            "How many rows have Town Oslo?",
            "How many distinct residents are there?",
        ):
            self.assertIsNone(dictionary.solve(q, "", self.src), q)

    def test_scope(self):
        self.assertIn("2 of 4", self.ask("How many rows have Town Pine?"))
        self.assertIn("1 of 4", self.ask("How many rows have Pine and Warm?"))
        self.assertIn("240", self.ask("Scale Heat_Net on line 2 to 10 m²."))
        self.assertIsNone(dictionary.solve("Find Heat_Net on line 900.", "", self.src))
        self.assertIsNone(dictionary.solve("Explain the cost on Mars.", "", self.src))


class Report(TestCase):
    def test_rounding(self):
        self.assertEqual(survey.candidates(Decimal("25.0"), 400), (100, 100))
        self.assertEqual(survey.candidates("0.0", 100), (0, 0))
        self.assertEqual(survey.candidates("100", 100), (100, 100))
        lo, hi = survey.candidates("20.4", 10)
        self.assertGreater(lo, hi)

    def test_sample(self):
        title, n, pos, readings = next(
            survey.tables(
                [
                    (2, 5, "Attendees n = 32"),
                    (2, 6, "By tram 10 (31.25%)"),
                    (2, 7, "By bus 21 (65.6%)"),
                ]
            )
        )
        self.assertEqual(n - sum(v.count for v in readings), 1)
