"""COAs tab: reading a certificate, filing it against a tank, and how current it is.

The certificates here are made up, in the two table layouts seen in real inspector text ("label ... value"
on one line, and one cell per line). Everything runs in a temp folder; the real local DB, settings and
OneDrive are never touched.
"""
import os
import shutil
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import coa, db  # noqa: E402

ENV = ("FOT_HOME", "FOT_CLOUD_ROOT", "FOT_DB_PATH", "FOT_TODAY", "FOT_NO_AUTO_BACKUP")
TODAY = date(2026, 11, 16)
TANKS = ["30-1", "30-2", "100-14", "100-16", "200-3", "200-7"]

ONE_LINE = """AmSpec LLC                         CERTIFICATE OF ANALYSIS
Report Date: November 12, 2026        Job No: 440-0091234
Terminal: BOSTCO     Shore Tank 200-3    Product: Low Sulfur Fuel Oil
Sample Date: 11/10/2026     Sample type: Running (all levels composite)

Test                               Method         Units       Specification   Result
API Gravity @ 60 F                 ASTM D4052     °API                        11.7
Specific Gravity 60/60 F           ASTM D4052                                 0.9881
Density @ 15 C                     ASTM D4052     kg/m3       991.0 max       987.6
Viscosity, Kinematic @ 50 C        ASTM D445      cSt         380.0 max       312.4
Sulfur                             ASTM D4294     wt%         0.50 max        0.47
Flash Point (PMCC)                 ASTM D93       °F          140 min         205
Pour Point                         ASTM D97       °F          86 max          45
Water by Distillation              ASTM D95       vol%        0.50 max        0.10
Sediment by Extraction             ASTM D473      wt%         0.10 max        0.02
Vanadium                           IP 501         mg/kg       350 max         42
Aluminium + Silicon                IP 501         mg/kg       60 max          21
Hydrogen Sulfide (H2S) in liquid   IP 570         mg/kg       2.00 max        <0.50
CCAI                               ISO 8217:2017              870 max         842
Free water found: 0 bbl
"""

CELLS = """Intertek
Certificate of Quality
Tank
100-14
Date sampled
14-Nov-2026
Date reported
15-Nov-2026
API Gravity @ 60 °F (T)
 11.7
Viscosity @ 122 °F
ASTM D445
93
cst
TYPICAL
Sulfur
ASTM D4294
2.87
wt%
Flash Point
ASTM D93
>200
°F
Vanadium (V)
IP 501
128
mg/kg
"""


def values(specs):
    return {s["key"]: (s["value"], s["unit"]) for s in specs}


class ReaderTest(unittest.TestCase):
    def test_one_line_table_takes_the_result_not_the_limit(self):
        got = coa.propose("COA LSFO Nov.pdf", ONE_LINE, TANKS, TODAY)
        self.assertEqual((got["tank_id"], got["sample_date"], got["date_source"], got["lab"], got["text_found"]),
                         ("200-3", "2026-11-10", "sample date", "AMSPEC", True))
        self.assertEqual(values(got["specs"]), {
            "api": ("11.7", "°API"), "sg": ("0.9881", ""), "density": ("987.6", "kg/m³"),
            "visc50": ("312.4", "cSt"), "sulfur": ("0.47", "wt%"), "flash": ("205", "°F"), "pour": ("45", "°F"),
            "water": ("0.10", "vol%"), "sediment": ("0.02", "wt%"), "vanadium": ("42", "mg/kg"),
            "alsi": ("21", "mg/kg"), "h2s": ("<0.50", "mg/kg"), "ccai": ("842", ""),
        })
        # shown in the catalog's order, whatever order the lab lists them in
        self.assertEqual([s["key"] for s in got["specs"]][:4], ["api", "sg", "density", "visc50"])

    def test_one_cell_per_line(self):
        got = coa.propose("COQ.pdf", CELLS, TANKS, TODAY)
        self.assertEqual((got["tank_id"], got["sample_date"], got["date_source"], got["lab"]),
                         ("100-14", "2026-11-14", "sample date", "INTERTEK"))
        self.assertEqual(values(got["specs"]), {
            "api": ("11.7", "°API"), "visc50": ("93", "cSt"),  # 122 °F is the test temperature, not the unit
            "sulfur": ("2.87", "wt%"), "flash": (">200", "°F"), "vanadium": ("128", "mg/kg"),
        })

    def test_result_before_spec_and_nmk_shore_tank_levels(self):
        nmk_tank = """Sample Source File No.:
Movement Type: Sample ID:
Client: Date Sampled:
Location: Date Reported:
Product: Client Reference:
     Test Method Unit Result
Upper Middle Lower Suction Min Max
API Gravity  ISO 12185 API @ 60°F 14.6 14.6 14.6 14.6
Density  ISO 12185 Kg/m³ @15°C 968.1 968.1 968.2 968.2 991.0
Sulfur ISO 8754 Weight% 0.810 0.800 0.807 0.814 0.500
COMP
Viscosity, Kinematic D-445 CST @ 50°C 24.80 380.0
Pour Point ISO 3016 °F 43 86
Flash Point D-93B °F >220 140
Water by Distillation ISO 3733 volume% 0.10
Ash  ISO 6245 weight% 0.042 0.50
TSA ISO 10307 weight% 0.13 0.10
TSP  ISO 10307 weight% 0.17 0.10
Micro Carbon Residue  ISO 10370 weight% 4.8 18.0
Total Clorides D-7536 PPM 105.1
Vanadium IP-501 PPM 13 350
Sodium IP-501 PPM 28 100
Aluminum IP-501 PPM 14
Silicon IP-501 PPM 12
Aluminum+Silicon Calculation PPM 26 60
Calcium IP-501 PPM 42 30
Zinc IP-501 PPM 12 15
Phosphorus IP-501 PPM 18 15.0
Total Acid #  ISO 6619 mg KOH/g 0.35 2.50
H2S, Liquid IP-570 mg / kg <2 2.00
CCAI 866 870
BOSTCO - La Porte, TX
Fuel Oil
46342
TBN
www.nmkresources.com
CERTIFICATE OF ANALYSIS
ST 30-2
Sample & Analysis
Customer Co
004-26-01418
P2611-167
11/16/26
     Test Method Unit Result
Marine Fuel Contaminants D-7845 Modified
1,1-Dichloroethene mg/kg <50
Benzene mg/kg 78
Naphthalene mg/kg 6784
"""
        got = coa.propose("004-26-1418-COA-ST 30-2- SAMPLE_AND_ANALYSIS.pdf", nmk_tank, TANKS, date(2026, 11, 24))
        self.assertEqual((got["tank_id"], got["sample_date"], got["date_source"], got["lab"]),
                         ("30-2", "2026-11-16", "sample date", "NMK"))
        self.assertEqual(values(got["specs"]), {
            "api": ("14.6", "°API"),
            "density": ("968.2", "kg/m³"),
            "visc50": ("24.80", "cSt"),
            "sulfur": ("0.808", "wt%"),
            "flash": (">220", "°F"),
            "pour": ("43", "°F"),
            "water": ("0.10", "vol%"),
            "tsa": ("0.13", "wt%"),
            "tsp": ("0.17", "wt%"),
            "ash": ("0.042", "wt%"),
            "carbon": ("4.8", "wt%"),
            "vanadium": ("13", "mg/kg"),
            "sodium": ("28", "mg/kg"),
            "alsi": ("26", "mg/kg"),
            "aluminium": ("14", "mg/kg"),
            "silicon": ("12", "mg/kg"),
            "calcium": ("42", "mg/kg"),
            "zinc": ("12", "mg/kg"),
            "phosphorus": ("18", "mg/kg"),
            "h2s": ("<2", "mg/kg"),
            "tan": ("0.35", "mg KOH/g"),
            "ccai": ("866", ""),
            "chlorides": ("105.1", "mg/kg"),
            "x_benzene": ("78", "mg/kg"),
            "x_naphthalene": ("6784", "mg/kg"),
        })

        # Single-line Result-before-Spec vs Spec-before-Result without inline "min"/"max" words on rows
        res_before_spec = """Test   Method   Unit   Results   Min   Max
Sulfur   ASTM D4294   wt%   0.47   0.10   0.50
Flash Point   ASTM D93   °F   205   140
Viscosity @ 50°C   ASTM D445   cSt   312.4   380.0
"""
        self.assertEqual(values(coa.read_specs(res_before_spec)), {
            "visc50": ("312.4", "cSt"), "sulfur": ("0.47", "wt%"), "flash": ("205", "°F"),
        })
        spec_before_res = """Method   Test   Min   Max   Result   Units
ASTM D4294   Sulfur   0.10   0.50   0.47   wt%
ASTM D93   Flash Point   140      205   °F
ASTM D445   Viscosity @ 50°C      380.0   312.4   cSt
"""
        self.assertEqual(values(coa.read_specs(spec_before_res)), {
            "visc50": ("312.4", "cSt"), "sulfur": ("0.47", "wt%"), "flash": ("205", "°F"),
        })

    def test_date_tank_and_lab(self):
        text = "Certificate\nReport date: 12 Nov 2026\nTested on behalf of Gunvor"
        self.assertEqual(coa.find_sample_date(text, TODAY), (date(2026, 11, 12), "report date"))
        both = "Date of analysis: 2026-11-11\nReport date: 12 Nov 2026\nDate sampled: 9-Nov-26"
        self.assertEqual(coa.find_sample_date(both, TODAY), (date(2026, 11, 9), "sample date"))
        self.assertEqual(coa.find_sample_date("Sample date: 03/04/2019", TODAY), (None, None))   # implausibly old
        self.assertEqual(coa.find_sample_date("no dates here", TODAY), (None, None))

        self.assertEqual(coa.find_tank("COA tk 30-2.pdf", "Tanks 200-3 and 200-7", TANKS), "30-2")  # the name wins
        self.assertIsNone(coa.find_tank("COA.pdf", "Tanks 200-3 and 200-7", TANKS))                 # a tie: ask
        self.assertIsNone(coa.find_tank("COA.pdf", "Job 1200-30 on 2026-100-14", TANKS))            # part of other numbers
        self.assertEqual(coa.find_lab("Sampled by SGS North America"), "SGS")
        self.assertEqual(coa.find_lab("nothing here", "ops.houston@camincargo.com"), "CAMIN")
        self.assertIsNone(coa.find_lab("Messages about tests"))

        # an email with no date in it falls back to when it was sent; a scan gives nothing to read
        from datetime import datetime
        sent = coa.propose("x.msg", "Sulfur 0.5 wt%\n" + "." * 60, TANKS, TODAY, sent=datetime(2026, 11, 13, 9, 30))
        self.assertEqual((sent["sample_date"], sent["date_source"]), ("2026-11-13", "the email's date"))
        scan = coa.propose("scan0001.pdf", " \n", TANKS, TODAY)
        self.assertEqual((scan["text_found"], scan["specs"], scan["tank_id"], scan["sample_date"]), (False, [], None, None))

    def test_words_that_are_not_specs(self):
        text = "Free water: 120 bbl\nProduct: Low Sulfur Fuel Oil 0.5\nBallast water 300\nWater 0.15 vol%"
        self.assertEqual(values(coa.read_specs(text)), {"water": ("0.15", "vol%")})

    def test_specs_typed_in_the_dialog(self):
        got = coa.clean_specs([
            {"label": "sulfur", "value": " 0.47 ", "unit": "wt%"}, {"label": "", "value": ""},
            {"label": "Compatibility  spot", "value": "1"}, {"label": "API gravity", "value": "11.7", "unit": "°API"},
        ])
        self.assertEqual([(s["key"], s["label"], s["value"], s["unit"]) for s in got], [
            ("api", "API gravity", "11.7", "°API"), ("sulfur", "Sulfur", "0.47", "wt%"),
            ("x_compatibility_spot", "Compatibility spot", "1", ""),
        ])
        for bad, says in (([{"label": "Sulfur", "value": ""}], "Enter a value"), ([{"label": "", "value": "3"}], "Name the spec"),
                          ([{"label": "Sulfur", "value": "1"}, {"label": "sulfur", "value": "2"}], "listed twice"),
                          ("x", "must be a list"), ([{"label": f"s{i}", "value": "1"} for i in range(61)], "At most")):
            with self.assertRaises(ValueError) as caught:
                coa.clean_specs(bad)
            self.assertIn(says, str(caught.exception))


class CoaApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from fastapi.testclient import TestClient
        from app.api import app

        cls.tmp = Path(tempfile.mkdtemp(prefix="fot_coa_"))
        cls.saved_env = {k: os.environ.get(k) for k in ENV}
        cls.saved_db = db._active_path
        os.environ.update({
            "FOT_HOME": str(cls.tmp / "home"), "FOT_CLOUD_ROOT": str(cls.tmp / "cloud"),
            "FOT_DB_PATH": str(cls.tmp / "home" / "tracker.db"), "FOT_TODAY": "2026-11-16", "FOT_NO_AUTO_BACKUP": "1",
        })
        db.set_active_path(os.environ["FOT_DB_PATH"])
        cls.app = app
        cls.saved_hosting = getattr(app.state, "hosting", False)
        app.state.hosting = False
        cls.TestClient = TestClient

    @classmethod
    def tearDownClass(cls):
        cls.app.state.hosting = cls.saved_hosting
        for key, value in cls.saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        db._active_path = cls.saved_db
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def movement(self, c, day, bbl, tank="200-3", **more):
        m = c.post("/api/movements", json={"move_date": day, "movement_type": "BARGE", **more}).json()
        r = c.post(f"/api/movements/{m['id']}/tank-legs", json={"tank_id": tank, "planned_bbl": bbl})
        self.assertEqual(r.status_code, 200, r.text)
        return m

    def drop(self, c, name, text, **form):
        r = c.post("/api/documents/upload", files=[("files", (name, text.encode("utf-8"), "text/plain"))], data=form)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()["results"][0]

    def file_of(self, c, doc_id):
        doc = next(d for d in c.get("/api/documents").json() if d["id"] == doc_id)
        return doc, Path(os.environ["FOT_CLOUD_ROOT"]) / doc["rel_path"]

    def test_filing_and_how_current(self):
        from app import api

        with self.TestClient(self.app, client=("127.0.0.1", 50001), headers={"X-FOT-Client": "w1"}) as c:
            self.movement(c, "2026-11-05", 10000)                        # before the sample
            after = self.movement(c, "2026-11-12", 30000, description="Valero barge")
            self.movement(c, "2026-11-13", -8000)                        # out of the tank: does not change what is in it
            self.movement(c, "2026-11-14", 5000, is_potential=True)      # not firm
            self.movement(c, "2026-11-20", 7000)                         # not yet
            self.movement(c, "2026-11-12", 9000, tank="200-7")           # another tank

            empty = c.get("/api/coas").json()
            self.assertEqual((empty["coas"], empty["waiting"], [t["latest"] for t in empty["tanks"]]), ([], [], [None] * 6))
            self.assertEqual([t["id"] for t in empty["tanks"]], TANKS)

            # --- drop a certificate: it is filed as a COA and read, but nothing is saved yet
            up = self.drop(c, "COA LSFO Nov.txt", ONE_LINE, doc_type="COA")
            self.assertEqual(up["status"], "added")
            doc_id = up["document_id"]
            self.assertEqual(c.get("/api/board").json()["unassigned_docs"], 1)
            # (The feed is read directly: polling /api/changes would show this window as "online" to the
            # sharing tests, which share the process.)
            rev = api.feed.rev
            read = c.get(f"/api/coas/read/{doc_id}").json()
            self.assertEqual((read["tank_id"], read["sample_date"], read["lab"], read["existing"], read["problem"]),
                             ("200-3", "2026-11-10", "AMSPEC", None, None))
            self.assertEqual(values(read["specs"])["sulfur"], ("0.47", "wt%"))
            self.assertEqual(api.feed.rev, rev)                          # reading is not a change
            c.post("/api/coas", json={"document_id": doc_id, "sample_date": ""})
            self.assertEqual(api.feed.rev, rev)                          # nor is a save that was refused
            waiting = c.get("/api/coas").json()
            self.assertEqual(([w["id"] for w in waiting["waiting"]], waiting["coas"]), ([doc_id], []))

            # --- what must be right before it is saved
            good = {"document_id": doc_id, "tank_id": "200-3", "sample_date": "2026-11-10", "lab": " AMSPEC ",
                    "notes": "running sample", "specs": read["specs"]}
            for change, status in (({"sample_date": ""}, 422), ({"sample_date": "2026-11-30"}, 422),
                                   ({"tank_id": "200-9"}, 422), ({"document_id": 9999}, 404), ({"document_id": None}, 422),
                                   ({"specs": [{"label": "Sulfur", "value": "1"}, {"label": "Sulfur", "value": "2"}]}, 422)):
                r = c.post("/api/coas", json={**good, **change})
                self.assertEqual(r.status_code, status, f"{change}: {r.text}")
            self.assertEqual(c.get("/api/coas").json()["coas"], [])

            # --- save: the file moves in with the tank's certificates and stops being "unassigned"
            r = c.post("/api/coas", json=good)
            self.assertEqual(r.status_code, 200, r.text)
            self.assertEqual((r.json()["tank_id"], r.json()["lab"], r.json()["age_days"]), ("200-3", "AMSPEC", 6))
            doc, path = self.file_of(c, doc_id)
            self.assertEqual(doc["rel_path"], "Documents/COA/200-3/COA LSFO Nov.txt")
            self.assertTrue(path.is_file())
            self.assertEqual(c.get("/api/board").json()["unassigned_docs"], 0)
            self.assertEqual(c.get("/api/documents?unassigned=true").json(), [])

            got = c.get("/api/coas").json()
            tank = next(t for t in got["tanks"] if t["id"] == "200-3")
            latest = tank["latest"]
            self.assertEqual((latest["document_id"], latest["sample_date"], latest["age_days"], tank["count"]),
                             (doc_id, "2026-11-10", 6, 1))
            self.assertEqual((latest["since"]["bbl"], latest["since"]["count"]), (30000, 1))
            self.assertEqual(latest["since"]["movements"][0]["movement_id"], after["id"])
            self.assertEqual(values(latest["specs"])["visc50"], ("312.4", "cSt"))
            self.assertEqual((got["waiting"], [x["latest"] for x in got["coas"]]), ([], [True]))
            self.assertIsNone(next(t for t in got["tanks"] if t["id"] == "200-7")["latest"])

            # --- an older certificate for the same tank does not replace the current one
            old = self.drop(c, "COA old.txt", "Sulfur 0.44 wt%\nSample date: 01-Oct-2026\nTank 200-3", doc_type="COA")
            r = c.post("/api/coas", json={"document_id": old["document_id"], "tank_id": "200-3", "sample_date": "2026-10-01",
                                          "specs": [{"label": "Sulfur", "value": "0.44", "unit": "wt%"}]})
            self.assertEqual(r.status_code, 200, r.text)
            got = c.get("/api/coas").json()
            tank = next(t for t in got["tanks"] if t["id"] == "200-3")
            self.assertEqual((tank["latest"]["document_id"], tank["count"]), (doc_id, 2))
            self.assertEqual([(x["document_id"], x["latest"]) for x in got["coas"]],
                             [(doc_id, True), (old["document_id"], False)])

            # --- saving the same document again changes its record; moving it to another tank moves the file
            r = c.post("/api/coas", json={**good, "tank_id": "200-7", "sample_date": "2026-11-12",
                                          "specs": [{"label": "Sulfur", "value": "0.49", "unit": "wt%"}]})
            self.assertEqual(r.status_code, 200, r.text)
            self.assertEqual(self.file_of(c, doc_id)[0]["rel_path"], "Documents/COA/200-7/COA LSFO Nov.txt")
            got = c.get("/api/coas").json()
            self.assertEqual(len(got["coas"]), 2)
            seven = next(t for t in got["tanks"] if t["id"] == "200-7")["latest"]
            self.assertEqual((values(seven["specs"]), seven["since"]["count"]), ({"sulfur": ("0.49", "wt%")}, 0))  # same-day receipt is not "since"
            self.assertEqual(next(t for t in got["tanks"] if t["id"] == "200-3")["latest"]["document_id"], old["document_id"])
            again = c.get(f"/api/coas/read/{doc_id}").json()
            self.assertEqual((again["existing"]["tank_id"], again["tank_id"]), ("200-7", "200-3"))  # saved vs what the file says

            # --- dropping the same file again finds the one on file
            self.assertEqual(self.drop(c, "copy.txt", ONE_LINE, doc_type="COA"), {
                "filename": "copy.txt", "status": "duplicate", "document_id": doc_id,
                "existing_filename": "COA LSFO Nov.txt", "linked_to": None})

            # --- a report on a movement can carry a tank's specs without leaving the movement
            report = self.drop(c, "Final report.txt", CELLS, movement_id=str(after["id"]), doc_type="Final inspection report")
            before, _ = self.file_of(c, report["document_id"])
            r = c.post("/api/coas", json={"document_id": report["document_id"], "tank_id": "100-14", "sample_date": "2026-11-14"})
            self.assertEqual(r.status_code, 200, r.text)
            now, path = self.file_of(c, report["document_id"])
            self.assertEqual((now["doc_type"], now["rel_path"], now["movement_id"]),
                             ("Final inspection report", before["rel_path"], after["id"]))
            r = c.delete(f"/api/coas/{r.json()['id']}")
            self.assertEqual(r.json()["file_kept"], True)
            self.assertTrue(path.is_file())
            self.assertEqual(self.file_of(c, report["document_id"])[0]["movement_id"], after["id"])

            # --- removing a certificate that is on no movement removes its file; deleting a document removes its record
            old_id = next(x["id"] for x in c.get("/api/coas").json()["coas"] if x["document_id"] == old["document_id"])
            _, old_path = self.file_of(c, old["document_id"])
            self.assertTrue(old_path.is_file())
            self.assertEqual(c.delete(f"/api/coas/{old_id}").json()["file_kept"], False)
            self.assertFalse(old_path.exists())
            self.assertEqual(c.delete(f"/api/coas/{old_id}").status_code, 404)
            self.assertEqual(c.delete(f"/api/documents/{doc_id}").status_code, 200)
            self.assertEqual(c.get("/api/coas").json()["coas"], [])

            # The other operator can file certificates too: nothing here acts on the host PC itself.
            self.assertFalse(api._host_only("/api/coas"))
            self.assertFalse(api._host_only("/api/coas/read/1"))

    def test_existing_database_gets_the_table(self):
        """A database from before the COAs tab gains the table on the next start, with nothing else touched."""
        path = self.tmp / "older.db"
        conn = db.connect(path)
        db.init_db(conn, safety_copy=False)
        conn.execute("DROP TABLE coas")
        conn.commit()
        conn.close()
        conn = db.connect(path)
        db.init_db(conn, safety_copy=True)
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        conn.close()
        self.assertIn("coas", tables)
        self.assertEqual(list(self.tmp.glob("**/older_before_*")), [])  # additive: no upgrade step, so no safety copy

    def test_sediment_method_round_trip_tank_and_parcel(self):
        body = ("Sample ID: HB-3\nCertificate Revision: 5\n"
                "ASTM D4870 Potential Total Sediment Pending %m/m\n"
                "ASTM D4870 Accelerated Total Sediment 0.11 %m/m")
        with self.TestClient(self.app, client=("127.0.0.1", 50003)) as c:
            doc_id = self.drop(c, "HB-3 v5.txt", body, doc_type="COA")["document_id"]
            specs = c.get(f"/api/coas/read/{doc_id}").json()["specs"]
            payload = {"document_id": doc_id, "specs": specs, "sample_date": "2026-11-16", "tank_id": "30-1"}
            self.assertEqual(c.post("/api/coas", json=payload).status_code, 200)
            saved = c.get(f"/api/coas/read/{doc_id}").json()["existing"]["specs"]
            self.assertEqual(saved, specs)
            self.assertEqual([(s["key"], s["value"], s["status"], s["method"], s["sample_id"], s["coa_revision"])
                              for s in saved], [
                ("tsp", "Pending", "pending", "ASTM D4870", "HB-3", "5"),
                ("tsa", "0.11", "reported", "ASTM D4870", "HB-3", "5")])

            move = self.movement(c, "2026-11-16", 2000, tank="30-1")
            r = c.post(f"/api/movements/{move['id']}/units",
                       json={"unit_type": "BARGE", "name": "HB-3", "specs": specs})
            self.assertEqual(r.status_code, 200, r.text)
            unit = r.json()["delivery_units"][0]
            saved = unit["specs"]
            saved[1].update(value="0.12", user_override=True)
            r = c.put(f"/api/delivery-units/{unit['id']}", json={"specs": saved})
            self.assertEqual(r.status_code, 200, r.text)
            self.assertEqual(c.get(f"/api/movements/{move['id']}").json()["delivery_units"][0]["specs"], saved)


if __name__ == "__main__":
    unittest.main()
