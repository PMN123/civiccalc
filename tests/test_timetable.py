# SPDX-License-Identifier: Apache-2.0
"""Invented station, directional walkway network and service calendar."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from civiccalc.infrastructure import flat

DATA = {
    "agency": """agency_name,agency_url,agency_timezone
Red Rails,https://example.com,Asia/Kolkata""",
    "stops": """stop_id,stop_name,stop_lat,stop_lon,location_type,parent_station,platform_code,level_id,wheelchair_boarding
STN,Everton Station,30.0001,20,1,,,,1
GT1,North St,30.0001,20,2,STN,,C,1
GT2,Oak St,30.0003,20,2,STN,,C,0
LK1,Concourse,30.0000,20,3,STN,,C,
PL1,Platform 1,30.0000,20,0,STN,1,H,2
ET9,Maple Stand,31,20,0,,,H,0""",
    "levels": """level_id,level_index
C,1
H,-3""",
    "pathways": """pathway_id,from_stop_id,to_stop_id,pathway_mode,is_bidirectional,traversal_time
wa,GT1,LK1,1,1,0
wb,GT2,LK1,1,1,10
wc,LK1,PL1,5,1,20
wd,PL1,GT1,1,0,3
we,GT1,PL1,2,0,4""",
    "trips": """trip_id,route_id,service_id,bikes_allowed,wheelchair_accessible
RTA,Blue,X,2,1
RTB,Blue,Y,0,0
RTC,Blue,X,1,0""",
    "calendar": """service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date
X,1,1,1,1,1,0,0,20300101,20301231
Y,1,1,1,1,1,0,0,20300101,20301231""",
    "calendar_dates": """service_id,date,exception_type
Y,20300101,2""",
    "stop_times": """trip_id,stop_sequence,stop_id,arrival_time,departure_time
RTA,1,PL1,23:49:00,23:50:00
RTA,2,ET9,24:02:15,24:02:30
RTC,1,ET9,24:03:15,24:04:15
RTC,2,PL1,24:12:15,24:12:30""",
    "transfers": """from_trip_id,to_trip_id,from_stop_id,to_stop_id,transfer_type,min_transfer_time
RTA,RTC,ET9,ET9,4,""",
    "shapes": """shape_id,shape_pt_sequence
AX,1
AX,2""",
    "routes": """route_id,route_short_name,route_long_name,route_type
Blue,B,Blue Train,2
Red,R,Spare bus,3""",
}


class Rail(TestCase):
    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.src = {}
        for i, (name, table) in enumerate(DATA.items()):
            p = Path(root.name) / (f"SRC_{i}__{name}.txt")
            p.write_text(table)
            self.src[f"SRC_{i}"] = p

    def ask(self, q, *expected, c=""):
        r = flat(q, c, self.src)
        self.assertIsNotNone(r, q)
        self.assertEqual(len(r), 2, q)
        self.assertTrue(all(s in self.src and loc and claim for s, loc, claim in r[1]))
        for item in expected:
            self.assertIn(item, r[0])

    def test_dates(self):
        self.ask(
            "How many active trips are there after calendar exceptions on 1 January 2030?",
            "2 active",
            "alone gives 3",
        )
        self.ask(
            "How many trips prohibit bikes on 2030-01-01?",
            "1 active trips explicitly prohibit",
        )
        self.ask(
            "What time is the local arrival and UTC time?",
            "00:02:15",
            "18:32:15 UTC",
            c="Trip RTA on service day Tuesday 1 January 2030, destination stop ET9.",
        )
        self.ask("What is the trip duration for RTA?", "735 s")

    def test_network(self):
        c = "Everton station, North St entrance GT1 and Oak St entrance GT2. Platform 1, stop PL1."
        self.ask(
            "How long do the unrestricted and step-free paths take in each direction?",
            "20 s",
            "4 s",
            "3 s",
            "16 seconds",
            c=c,
        )
        self.ask("What if a lift outage removes elevators?", "no directed path", c=c)
        self.ask("Which entrance is nearest?", "GT1", "11.09", c=c)
        self.ask(
            "How many locations are within 50 m of the platform?",
            "5 locations",
            "1 station",
            c=c,
        )
        self.ask(
            "How much time is understated treating pathways as bidirectional?",
            "17 s",
            c=c,
        )
        self.ask("What is the level index difference?", "4 index units", c=c)
        self.ask(
            "Which time should I start walking to have a 2-minute buffer for 10:00?",
            "09:57:40",
            c=c,
        )

    def test_transfer(self):
        self.ask(
            "Does this through pair stay aboard?",
            "in-seat",
            "120 s",
            c="Through pair: RTA → RTC.",
        )

    def test_metadata(self):
        self.ask("How many shape points are there?", "2 vertices", "1 shape IDs")
        self.ask("Who publishes this service?", "Red Rails")
        self.ask("Does the timetable tell us the fare?", "No fare")
        self.ask("Are these real-time data?", "static timetable")
        self.ask(
            "Does the parent wheelchair flag apply to all children?",
            "overrides",
            "inaccessible",
            c="Everton station PL1",
        )

    def test_bound_filter(self):
        self.ask(
            "How many trips are not on route Blue on 1 January 2030?",
            "0 active trip rows",
        )
        self.ask(
            "How many trips are on route Blue on 1 January 2030?", "2 active trip rows"
        )
        self.ask("How many trips are not on route Blue?", "0 rows and 0 distinct")
        for query in [
            "How many express trips are there on 2030-01-01?",
            "How many trips are on route D29 on 2030-01-01?",
            "How many trips on route D29?",
        ]:
            self.assertIsNone(flat(query, "", self.src), query)
