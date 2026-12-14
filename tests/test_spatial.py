# SPDX-License-Identifier: Apache-2.0
"""Generated point, nested JSON and labelled raster exercises for the spatial calculators."""

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

import numpy as np
import rasterio
from rasterio.transform import from_origin
from shapely import Point, Polygon, box
from shapely.geometry import mapping

from civiccalc.greenspace import solve


def ft(g, **p):
    return {"type": "Feature", "properties": p, "geometry": mapping(g)}


def features(rows, code=4326):
    return {
        "type": "FeatureCollection",
        "features": rows,
        "crs": {"type": "name", "properties": {"name": f"EPSG:{code}"}},
    }


class Basics(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.p = Path(td.name)
        self.files = {}

    def add(self, name, obj):
        p = self.p / name
        if obj is not None:
            p.write_text(
                obj if isinstance(obj, str) else json.dumps(obj), encoding="utf8"
            )
        self.files["SRC_" + str(len(self.files))] = p
        return p

    def check(self, q, *parts, context=""):
        result = solve(q, context, self.files)
        self.assertIsNotNone(result, q)
        a, ev = result[:2]
        self.assertTrue(0 < len(ev) <= 60)
        self.assertLess(len(a), 4000)
        for item in ev:
            self.assertEqual(len(item), 3)
            self.assertIn(item[0], self.files)
            self.assertTrue(item[1] and item[2])
            self.assertNotIn("|", item[1] + item[2])
        for p in parts:
            self.assertIn(p, a)
        return a

    def refuse(self, q):
        self.assertIsNone(solve(q, "", self.files), q)


class Buildings(Basics):
    def setUp(self):
        super().setUp()
        self.records = []
        for j in range(3):
            pt = Point(-85 + 0.0001 * j, 40)
            self.records.append(
                dict(
                    estate_id=f"HOUSE-{j}",
                    addresses=[
                        dict(id=10 + k, number=6 + k, street="Hill Row", zip_code="11")
                        for k in range(j)
                    ],
                    point=mapping(pt),
                    polygon=mapping(pt.buffer(0.0001 * (j + 1))) if j else None,
                    plots=[
                        dict(id="LotA", cover_ratio=0.6),
                        dict(id="LotB", cover_ratio=0.35),
                    ]
                    if j
                    else [],
                    external_ids=[
                        dict(source="NorthBase", id=900),
                        dict(source="BayIndex", id=901),
                    ]
                    if j == 2
                    else [dict(source="BayIndex", id=443)],
                    is_active=j > 0,
                )
            )
        self.add("buildings.json", {"objects": self.records})
        self.add(
            "collection.json",
            {"complete": False, "random": False, "selection": "invented sample"},
        )
        self.add(
            "method.md",
            "Coordinates WGS84, report in EPSG:32616.\nThe cover ratio measures fractions of a structure.",
        )

    def test_counts(self):
        self.check(
            "How many separate buildings are in this extract?", "3 building records"
        )
        self.check(
            "What percentage of buildings have a polygon?", "2/3", "66.67%", "HOUSE-0"
        )
        self.check(
            "Which polygon has the largest footprint area?",
            "Largest HOUSE-2",
            "EPSG:32616",
        )
        self.check(
            "Does the sample represent all buildings in the city?",
            "complete=False",
            "unsupported",
        )

    def test_links(self):
        self.check(
            "How many records when joining the addresses and external ID rows of HOUSE-2?",
            "4 rows",
            "2 addresses",
        )
        self.check("Find the addresses linked to HOUSE-2.", "6 Hill Row", "7 Hill Row")
        self.check(
            "Which buildings have external references to BayIndex but no NorthBase?",
            "2 buildings",
            "HOUSE-0",
            "HOUSE-1",
        )
        self.check(
            "Which building IDs share 6 Hill Row?", "2 distinct", "HOUSE-2", "HOUSE-1"
        )

    def test_area(self):
        self.check(
            "Which parcel has the biggest share of HOUSE-1? What proportion of this parcel is built?",
            "LotA",
            "60.00%",
            "95.00%",
            "absent",
        )
        self.check(
            "Which buildings have at least two addresses and at least two parcel links with area over 20 m²?",
            "1 buildings",
            "HOUSE-2",
        )

    def test_point(self):
        self.check("Which other building is nearest to HOUSE-0?", "HOUSE-1", "8.54")
        self.check(
            "How many other buildings are within 11 metres of HOUSE-0?",
            "1 other",
            "HOUSE-1",
        )

    def test_parcel_threshold(self):
        self.check(
            "What percentage of buildings have at least 12 parcel links?", "0 of 3"
        )
        self.check("How many addresses are in postcode 987?", "0 links on 0 buildings")
        self.check(
            "Show me the largest footprint on Hill Row.", "2/2", "Largest HOUSE-2"
        )

    def test_unavailable(self):
        self.refuse("How many buildings were built after 1980?")
        self.refuse("How many buildings with garages are in the extract?")
        self.refuse("How many external links does HOUSE-7 have?")
        self.refuse("Which HOUSE-1 address is cheapest?")
        self.refuse("What is the current price of HOUSE-1?")


class Register(Basics):
    def setUp(self):
        super().setUp()
        pts = [Point(-86 + j * 0.0001, 40) for j in range(4)]
        rows = [
            ft(
                p,
                tree_id=f"TID{j}",
                plant_year=[1999, 2024, None, 1990][j],
                crown_diameter=j + 2,
                street="Red Row" if j < 3 else "Green Lane",
                genus="Acer" if j % 2 == 0 else "Salix",
            )
            for j, p in enumerate(pts)
        ]
        self.add("reg.geojson", features(rows))
        other = [
            ft(
                p,
                tree_id=f"R_TID{j}",
                plant_year=2022,
                crown_diameter=8,
                uuid=f"ABC{j}" if j % 2 else "",
                observed_date="20240301",
            )
            for j, p in enumerate(pts)
        ]
        self.add("other.geojson", features(other))
        self.add(
            "crown.geojson",
            features(
                [
                    ft(p.buffer(0.00005 * (j + 1)), tree_id=f"TID{j}", plant_year=2020)
                    for j, p in enumerate(pts)
                ]
            ),
        )
        p = Polygon(
            [
                (-86, 40, 3),
                (-85.999, 40, 7),
                (-85.999, 40.01, 7),
                (-86, 40.01, 3),
                (-86, 40, 3),
            ]
        )
        self.add(
            "parts.geojson",
            features([ft(p, tree_id="R_TID0", part="base", total_height=10)]),
        )
        self.add("hit.xml", '<FeatureCollection numberOfFeatures="8"/>')
        self.add("guide.txt", "Project all points into EPSG:32616.")

    def test_circle(self):
        self.check(
            "How many register entries within 11 m of TID0 were planted since 2020?",
            "2 records",
            "1 of 2",
            "50.00%",
        )
        self.check("Which other register tree is nearest to TID0?", "TID1", "8.54")

    def test_fields(self):
        self.check("For Red Row, what is the most common genus?", "Acer 2 of 3")
        self.check(
            "What share of Red Row trees were planted in 2020 or later?",
            "1 of 2",
            "1 of 3",
            "1 unknown",
        )
        self.check(
            "What is the number of register trees planted before 2000?",
            "2 of 3",
            "2 of 4",
        )
        self.check("How many trees have crown diameter of 4 m?", "1 of 4")

    def test_reconciliation(self):
        self.check(
            "How many missing UUID values in the inventory?",
            "2 of 4",
            "4 of 4",
            "0 remain unmatched",
        )
        self.check(
            "Compare inventory and register totals.",
            "4 register",
            "4 inventory",
            "4 register keys have no exact match",
        )
        self.check(
            "Does a WFS hit count of 8 mean eight trees?", "2.000 features per point"
        )

    def test_areas(self):
        self.check(
            "Which crown polygon is larger for TID0 vs TID3?",
            "Largest TID3",
            "smallest TID0",
        )
        self.check(
            "What is the vertical extent of the part for R_TID0?",
            "4.00 m vertically",
            "40.00%",
        )
        self.check(
            "What is the total area of the available crown polygons?",
            "4 supplied",
            "union",
        )
        self.check("Are there invalid crown polygons?", "0 of 4")

    def test_refuse(self):
        self.refuse("How many rural households pay the new tap fee?")
        self.refuse("Which register trees are planted in Red Lane?")
        self.refuse("How many inventory records have unusual heights?")
        self.refuse("What is the nearest hospital to TID0?")
        self.refuse("How many inventory records are there in the north district?")
        self.refuse("Which register trees are not Acer?")

    def test_date_and_size(self):
        self.check("How many register rows were planted in 2090?", "0 of 3")
        self.check("How many trees have at least 8 m crown diameter?", "0 of 4", "8 m")
        self.check("How many trees have diameter under 3 metres?", "1 of 4")


class Arbor(Basics):
    def setUp(self):
        super().setUp()
        self.attrs = []
        for i in range(2):
            name = "Park" if i == 0 else "Street"
            self.attrs.append(
                dict(
                    GIS_ID=f"GIS{i}",
                    crown_diameter=6,
                    trunk_girth_cm=100,
                    tree_height=8,
                    age=2,
                    plant_year=2022,
                    latin_genus="Acer",
                    latin_species="Acer sp.",
                    street_name="Row",
                )
            )
            self.add(
                name + ".geojson",
                features([ft(Point(540000 + 4 * i, 4600000), **self.attrs[i])], 32616),
            )
        self.add("guide.txt", "Bounded partial extract.\nLicense CC-BY-4.0.")

    def test_pairwise(self):
        self.check(
            "What is the area of the union and intersection of crowns GIS0 and GIS1?",
            "4.00 m apart",
            "intersection 6.19",
            "union 50.35",
        )
        self.check(
            "Which park and street pair are closest?", "GIS0", "GIS1", "4.00 m apart"
        )
        self.check(
            "How many trees are within 4 metres of GIS0?",
            "1 other",
            "Including the centre gives 2",
        )

    def test_measurements(self):
        self.check(
            "Estimate the circular trunk diameter for GIS0 from girth in cm.",
            "31.83 cm",
        )
        self.check("What is the area for GIS1 crown?", "28.27 m²")
        self.check("Which coordinates and EPSG for GIS1?", "EPSG:32616", "longitude")
        self.check("What is the Latin genus of GIS1?", "Acer")

    def test_join(self):
        p = self.add("inventory.gpkg", None)
        with closing(sqlite3.connect(p)) as db:
            db.executescript(
                'create table gpkg_geometry_columns(table_name,column_name,srs_id,geometry_type_name);insert into gpkg_geometry_columns values ("Park","xy",32616,"POINT");create table Park(GIS_ID text,crown_diameter int,trunk_girth_cm int,xy blob);'
            )
            db.execute(
                "insert into Park values(?,?,?,?)",
                ("GIS0", 6, 100, b"GP" + bytes(6) + Point(540000, 4600000).wkb),
            )
            db.commit()
        self.check(
            "Count unique trees across the GeoPackage and GeoJSON formats.",
            "2 distinct trees",
            "1 street",
            "1 park",
        )

    def test_aggregate(self):
        self.check("What share of all trees are in genus Acer?", "2 of 2")
        self.check(
            "Compare stored age against 2024 minus planting year.",
            "2 match",
            "0 differ",
        )
        self.check(
            "How many distinct species labels?",
            "1 distinct species labels",
            "1 unresolved",
        )
        self.check("Which street has most records?", "Row 1 of 1")
        self.check("Which license applies?", "CC-BY-4.0")
        self.check(
            "Using easting 539999 to 540003 and northing 4599999 to 4600001, which tree is outside the box?",
            "GIS1",
            "east by 1.00",
        )

    def test_refuse(self):
        self.refuse("What does it cost to water GIS1?")
        self.refuse("How many trees are sick?")
        self.refuse("How many trees in the north district?")
        self.refuse("Find the mean height of trees west of the river.")

    def test_conditions(self):
        self.check("How many trees have crown diameters exceeding 7 m?", "0 of 2")
        self.check("How many trees are not Acer?", "0 of 2")
        self.check("How many street trees are over 100 years old?", "0 of 1")
        self.check(
            "How many distinct species are planted in 2022?", "1 distinct species"
        )
        self.check("What percentage of trees are taller than 5 m?", "100.00%")


class Land(Basics):
    def setUp(self):
        super().setUp()
        x, y = -86, 40
        for j, row in enumerate(
            [[[1, 1, 2], [2, 2, 3], [2, 3, 0]], [[2, 1, 2], [1, 1, 3], [1, 3, 0]]]
        ):
            p = self.add(f"{j}.tif", None)
            with rasterio.open(
                p,
                "w",
                driver="GTiff",
                count=1,
                width=3,
                height=3,
                transform=from_origin(x, y, 0.002, 0.002),
                dtype="uint8",
                nodata=0,
                crs="EPSG:4326",
            ) as d:
                d.write(np.array(row, dtype="uint8"), 1)
                d.update_tags(
                    title=f"Land cover for {2022 + j}",
                    legend="1 Tree cover\n2 Grassland\n3 Permanent water bodies",
                    algorithm_version=str(7 + j),
                )
        self.add(
            "boundaries.geojson",
            features(
                [
                    ft(box(x, y - 0.006, x + 0.006, y), name="Eden"),
                    ft(box(x, y - 0.006, x + 0.012, y), name="Annex"),
                ]
            ),
        )

    def test_share(self):
        self.check(
            "What share of Eden is grassland in 2022?",
            "4 pixels",
            "On land only",
            "66.67%",
        )
        self.check("What is the tree cover in Eden in 2023?", "4 pixels", "50.00%")
        self.check("What does the code 2 mean in Eden?", "2 = Grassland")
        self.check(
            "How many cells comprise the full rectangle for Eden?",
            "9 pixels",
            "8 valid",
        )

    def test_change(self):
        self.check(
            "Between 2022 and 2023, how many Eden cells switched from grassland to trees?",
            "4 cells",
            "Grassland to Tree cover 3 cells",
            "Tree cover to Grassland 1 cells",
            "differ",
        )
        self.check(
            "How much tree cover was gained in Eden between 2022 and 2023?",
            "Entered selected classes 3 cells",
            "left 1 cells",
        )

    def test_partial(self):
        self.check(
            "Does the supplied tile cover the whole Annex area?", "east", "50.00%"
        )

    def test_refuse(self):
        self.refuse("How many river cruises are scheduled to visit Eden in 2025?")
        self.refuse("What is the percentage of tree cover outside Eden?")
        self.refuse("How much grassland is there in Eden in 1952?")
        self.refuse("How far is it from Eden to the nearest water supply?")
        self.refuse("What is the average height of tree cover in Eden?")
        self.refuse("How much of Eden is wetland?")

    def test_complement(self):
        self.check(
            "What is the share of Eden that is not grassland?", "6 pixels", "75.00%"
        )
