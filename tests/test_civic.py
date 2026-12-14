# SPDX-License-Identifier: Apache-2.0
"""All records here are invented."""

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from civiccalc.infrastructure import graph


class City(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        p = Path(temp.name) / "city.sqlite"
        self.src = {"SRC_1": p}
        with closing(sqlite3.connect(p)) as con:
            con.executescript(
                "create table nodes(node_id integer primary key, original_id text,labels_json text,properties_json text);create table edges(start_node_id integer,end_node_id integer,relationship_type text,properties_json text);create table projection_metadata(key text,value_json text);"
            )

            def add(k, code, label, **kw):
                con.execute(
                    "insert into nodes values(?,?,?,?)",
                    (k, code, json.dumps([label]), json.dumps(kw)),
                )

            add(
                1,
                "block.309",
                "Building",
                measuredHeight=20,
                groundHeight=5,
                address="Willow Walk 37",
                storeys=5,
                osm_levels="6",
                completionDate="2050-01-02",
                center_x=7,
                center_y=11,
                bbox=[1, 1, 7, 11],
            )
            add(2, "block.310", "Building", measuredHeight=10, bbox=[-1, -1, 5, 7])
            add(3, "block.311", "Building", bbox=[2, 3, 4, 5])
            add(
                4,
                "osm:way/8923",
                "OsmRoad",
                osm_type="way",
                other_tags='{"access":"private","capacity":10}',
                name="Willow",
                center_x=10,
                center_y=15,
            )
            add(5, "osm:way/8924", "OsmRoad", osm_type="way", name="Willow")
            add(
                6,
                "osm:relation/6543",
                "OsmLanduse",
                osm_type="relation",
                bbox=[0, 15, 500, 35],
            )
            add(
                7,
                "dataset",
                "Dataset",
                bbox_min_x=1,
                bbox_min_y=1,
                bbox_max_x=7,
                bbox_max_y=11,
            )
            add(8, "facet", "Roof", surface_type="RoofSurface", roofpitch=36.87)
            add(9, "pl", "Polygon")
            add(10, "ring", "Ring", pos_list="0 0 0 3 0 4 3 10 4 0 10 0")
            con.executemany(
                "insert into edges values(?,?,?,'{}')",
                [
                    (1, 4, "ENRICHED_BY"),
                    (2, 4, "ENRICHED_BY"),
                    (1, 8, "HAS_BOUNDARY"),
                    (8, 9, "HAS_POLYGON"),
                    (9, 10, "HAS_EXTERIOR_RING"),
                ],
            )
            con.commit()

    def check(self, q, *words, c=""):
        x = graph(q, c, self.src)
        self.assertIsNotNone(x, q)
        self.assertEqual(len(x), 2)
        self.assertTrue(all(s in self.src and loc and claim for s, loc, claim in x[1]))
        for w in words:
            self.assertIn(w, x[0])

    def test_join(self):
        self.check(
            "What percentage of buildings have enrichment edges?",
            "66.67%",
            "1 distinct targets",
        )
        self.check("Does block.309 have a unique OSM match?", "shared")

    def test_metrics(self):
        self.check("What is the mean building height?", "15.000 m", "66.67%")
        self.check(
            "What is the height of this building?",
            "20 m",
            "25.000",
            c="Focus on Willow Walk 37.",
        )
        self.check("When was block.309 completed?", "2050")
        self.check(
            "Number of storeys for block.309?", "City storeys: 5", "OSM levels: 6"
        )

    def test_geometry(self):
        self.check(
            "Compute roof projected area and potential at 40% cover and 200 Wp/m² for block.309.",
            "50.00 m²",
            "30.00 m²",
            "4.000 kWp",
            "complementary",
        )
        self.check(
            "How far apart are the two sites?", "5.00 m", c="block.309 and osm:way/8923"
        )
        self.check(
            "How many hectares in the bounding rectangle of relation 6543?", "1.000 ha"
        )
        self.check("Is the Dataset bounding box usable?", "1 of 3")

    def test_osm(self):
        self.check("How many OsmRoad records?", "2 OsmRoad", "1 distinct way names")
        self.check(
            "Does osm:way/8923 have public access and capacity for 9 bikes?",
            "private",
            "meets",
        )

    def test_filter(self):
        self.check(
            "How many buildings are taller than 16 m?", "1 buildings", "2 measured"
        )
        for q in [
            "How many buildings are vacant?",
            "How many OsmRoad ways are paved?",
            "What is the height of building block.567?",
            "How many buildings are in district East?",
            "How many buildings are taller than 25 feet?",
        ]:
            self.assertIsNone(graph(q, "", self.src), q)
