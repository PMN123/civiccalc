# SPDX-License-Identifier: Apache-2.0
"""Generated service, transfer and building geometry fixtures."""

import json
import tempfile
import zipfile
from pathlib import Path
from unittest import TestCase

from civiccalc.infrastructure import archived


def bus(path, route, departures, origin, dest):
    t = ["trip_id,route_id,service_id"]
    st = [
        "trip_id,stop_sequence,stop_id,arrival_time,departure_time,pickup_type,drop_off_type"
    ]
    for i, (a, b) in enumerate(departures):
        name = f"{route}_{i}"
        t.append(f"{name},{route},wk")
        st.extend(
            [f"{name},1,{origin[0]},{a},{a},0,0", f"{name},2,{dest[0]},{b},{b},0,0"]
        )
    with zipfile.ZipFile(path, "w") as z:
        z.writestr(
            "agency.txt",
            f"agency_id,agency_name,agency_timezone\n{route},public {route},UTC",
        )
        z.writestr("trips.txt", "\n".join(t))
        z.writestr("routes.txt", f"route_id,route_short_name\n{route},{route}")
        z.writestr(
            "stops.txt",
            f"stop_id,stop_name,stop_lat,stop_lon\n{origin[0]},{origin},1,2\n{dest[0]},{dest},1,3",
        )
        z.writestr("stop_times.txt", "\n".join(st))
        z.writestr(
            "calendar.txt",
            "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date\nwk,1,1,1,1,1,1,1,20300101,20300101",
        )


def buildings(path, name):
    points = [
        [0, 0, 0],
        [10, 0, 0],
        [10, 10, 0],
        [0, 10, 0],
        [0, 0, 10],
        [10, 0, 10],
        [10, 10, 10],
        [0, 10, 10],
    ]
    faces = [
        [0, 3, 2, 1],
        [4, 5, 6, 7],
        [0, 1, 5, 4],
        [1, 2, 6, 5],
        [2, 3, 7, 6],
        [3, 0, 4, 7],
    ]
    geom = {
        "type": "Solid",
        "lod": "2.2",
        "boundaries": [[[ring] for ring in faces]],
        "semantics": {
            "surfaces": [
                {"type": "WallSurface"},
                {"type": "RoofSurface", "tilt": 20, "azimuth": 150},
            ],
            "values": [[0, 1, 0, 0, 0, 0]],
        },
    }
    part = name + "-a"
    objects = {
        name: {
            "type": "Building",
            "attributes": {
                "constructionYear": 1912,
                "validFrom": "2060-07-18",
                "ground": 2,
            },
            "children": [part],
        },
        part: {"type": "BuildingPart", "geometry": [geom]},
    }
    j = {
        "type": "FeatureCollection",
        "numberMatched": 21,
        "numberReturned": 1,
        "metadata": {"transform": {"scale": [1, 2, 3], "translate": [8, 0, 2]}},
        "features": [{"CityObjects": objects, "vertices": points, "id": name}],
    }
    path.write_text(json.dumps(j))


class Combination(TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        p = Path(temp.name)
        self.files = {
            "SRC_1": p / "route_a.zip",
            "SRC_2": p / "route_b.zip",
            "SRC_3": p / "homes.json",
        }
        bus(
            self.files["SRC_1"],
            "T40",
            [("07:30", "07:40"), ("08:00", "08:10"), ("08:30", "08:40")],
            "Willow",
            "Crossing",
        )
        bus(
            self.files["SRC_2"],
            "R10",
            [("07:42", "08:02"), ("08:18", "08:38"), ("08:46", "09:06")],
            "Crossing",
            "Oak Airport",
        )
        buildings(self.files["SRC_3"], "house.81201233")
        self.chain = (
            "Allow at least five minutes between legs. Willow → Crossing → Oak Airport."
        )

    def ask(self, q, *terms, c=""):
        a = archived(q, c, self.files)
        self.assertIsNotNone(a, q)
        self.assertEqual(len(a), 2)
        for term in terms:
            self.assertIn(term, a[0])
        self.assertTrue(
            all(s in self.files and loc and detail for s, loc, detail in a[1])
        )

    def test_schedules(self):
        self.ask(
            "How many T40 departures go from Willow to Crossing from 07:30 up to but not including 08:30?",
            "2 departures",
            "08:00",
        )
        self.ask(
            "What is the earliest arrival if I depart after 07:20?",
            "08:38",
            "T40",
            "R10",
            c=self.chain,
        )
        self.ask(
            "Can I transfer from T40 at 07:40 to R10 departing 07:42?",
            "fails",
            "07:45",
            c=self.chain,
        )
        self.ask(
            "The 08:00 T40 is five minutes late. Can I reach the airport by 08:50?",
            "08:38",
            "07:30",
            c=self.chain,
        )
        self.ask(
            "Does the calendar cover tomorrow?",
            "2030-01-02: 0 trips",
            c="Today is 1 January 2030.",
        )

    def test_directory(self):
        self.ask(
            "How many distinct physical stops are there?",
            "4 feed-scoped IDs",
            "3 unique identifier strings",
        )
        self.ask("Do fare rules make this free?", "fare prices")
        self.ask("Are there wheelchair boarding data?", "wheelchair_boarding absent")
        self.ask(
            "How many route IDs are contributed by operator B?",
            "2 distinct route labels",
            "T40",
        )

    def test_geometry(self):
        self.ask(
            "What is the volume of building 81201233 in the solid model?", "6000.000 m³"
        )
        self.ask("What is the construction year of building 81201233?", "1912", "2060")
        self.ask("What is the projected roof area for 81201233?", "200.000 m²")
        self.ask(
            "How many buildings are in the supplied pages?", "1 distinct Building", "21"
        )
        self.ask(
            "Calculate solar capacity at 50% coverage and 100 Wp/m² using tilt 10–30° and azimuth 100–180°.",
            "10.000 kWp",
        )
        self.ask(
            "Calculate solar capacity at 50% coverage and 100 Wp/m² using tilt 10–15° and azimuth 100–180°.",
            "0.000 kWp",
        )

    def test_unknown(self):
        for q in [
            "What is the volume of building 91233434?",
            "How many departures from Willow to Crossing on route R300?",
            "How many departures from Willow to Larch?",
            "What is the volume for building 81201233 at LoD 4.0?",
        ]:
            self.assertIsNone(archived(q, "", self.files), q)
