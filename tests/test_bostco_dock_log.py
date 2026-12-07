"""Tests for `app.bostco_dock_log`:
- Verbatim `SEED_DOCK_SCHEDULER_TEXT` detection & parsing across all 28 portal rows
- Kinder Morgan `Fleeted By` / `Fleeted Date/Time` shift, `Start == Finish` handling, and tank delimiters
- Physical BOSTCO `corridor_id` & `multi_grade` mapping (`BD1A`..`BD3B`, `SD1B_MAIN` vs `SD12_SEG`, `SD2A_MAIN`)
- Idempotent `row_hash` persistence, overlapping filter-window re-paste, and `DOCKED -> DEPARTED` status upsert
- Fuzzy barge/ship matching (`K 28750` <-> `Kirby 28750`, `CBC 339 / CBC 7037` <-> `CBC 339 & 7037`, tug prefixes, typos)
- Milestone, `departed_at`, `corridor_id`, `multi_grade`, and blank `inspector` sync onto Scylla movements
- Empirical `dock_logs_rollup` (`entries`, `by_dock`, `tank_dock_matrix`)
- Read-only dry-run copy verification against `C:\\Users\\wroehr\\AppData\\Local\\FuelOilOpsTracker\\tracker.db` (when present).
"""
from __future__ import annotations

import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import bostco_dock_log as bdl, bostco_topology, db  # noqa: E402

ENV_KEYS = ("FOT_HOME", "FOT_CLOUD_ROOT", "FOT_DB_PATH", "FOT_TODAY", "FOT_NO_AUTO_BACKUP")
LIVE_DB_PATH = Path(r"C:\Users\wroehr\AppData\Local\FuelOilOpsTracker\tracker.db")

SEED_DOCK_SCHEDULER_TEXT = """Filter
From
09/01/2026
To
12/01/2026
Historical Dock Scheduler
BARGE DOCK 1A
Customer\tBarge/Ship\tDock\tStatus\tLoad / Disc\tTank #\tBBLs\tReady in All Respects\tTender #\tFleeted By\tFleeted Date/Time\tCall Dock Date/Time\tDock Date/Time\tInpsection Company\tInspector Call Date/Time\tInspector Arrived Date/Time\tInspector Approved Date/Time\tHose On\tStart Date/Time\tFinish Date/Time\tHose Off\tEstimated Time (hrs.)\tActual Time (hrs.)\tComments\tPMW Expiration\tNotice of Readiness\tAgent
CENTALION AMERICAS LLC\tMMLP 323 / MMLP 324\tBARGEDOCK1\tDEPARTED\tDischarge\t200-3 & 30-1\t25000\t9/01/2026 15:47\t83211\t08/25/2026 15:35\t\t09/01/2026 15:47\t09/01/2026 21:45\tAMSPEC SERVICES, LLC\t09/01/2026 15:48\t09/01/2026 22:10\t\t9/02/2026 00:30\t09/02/2026 01:55\t09/02/2026 19:35\t9/02/2026 20:05\t\t\t\t\t08/25/2026 15:35\t
CENTALION AMERICAS LLC\tK 28750\tBARGEDOCK1\tDEPARTED\tLoad\t30-1\t16000\t11/02/2026 09:31\t84372\t11/02/2026 09:30\t\t11/02/2026 13:45\t11/02/2026 16:10\tAMSPEC SERVICES, LLC\t11/02/2026 13:45\t11/02/2026 16:15\t11/02/2026 16:40\t11/02/2026 16:55\t11/02/2026 18:15\t11/03/2026 02:05\t11/03/2026 02:25\t\t\t\t\t11/02/2026 09:30\t
CENTALION AMERICAS LLC\tK 27771 / K 29701\tBARGEDOCK1\tDEPARTED\tDischarge\t30-1 & 200-3\t25600\t11/15/2026 02:48\t84525\t11/11/2026 20:03\t\t11/15/2026 02:48\t11/15/2026 06:30\tAMSPEC SERVICES, LLC\t11/15/2026 02:48\t11/15/2026 07:00\t11/15/2026 07:55\t11/15/2026 12:00\t11/15/2026 12:55\t11/16/2026 08:10\t11/16/2026 08:45\t\t\t\t\t11/11/2026 20:03\t
CENTALION AMERICAS LLC\tMM 40\tBARGEDOCK1\tDEPARTED\tDischarge\t200-3\t21000\t\t84598\t11/16/2026 20:09\t\t\t11/21/2026 10:20\tAMSPEC SERVICES, LLC\t\t11/21/2026 10:20\t\t11/21/2026 11:40\t11/21/2026 12:10\t11/21/2026 20:25\t11/21/2026 20:50\t\t\t\t\t11/16/2026 20:09\t
CENTALION AMERICAS LLC\tK 28750\tBARGEDOCK1\tDEPARTED\tLoad\t30-1\t15000\t11/18/2026 04:19\t84632\t11/18/2026 04:19\t\t11/19/2026 04:55\t11/19/2026 10:00\tAMSPEC SERVICES, LLC\t11/19/2026 04:55\t11/19/2026 11:10\t\t11/19/2026 10:50\t11/19/2026 15:00\t11/19/2026 22:25\t11/19/2026 23:30\t\t\t\t\t11/18/2026 04:19\t
CENTALION AMERICAS LLC\tWEB 280 / WEB 281\tBARGEDOCK1\tDEPARTED\tDischarge\t200-3 & 100-16\t45000\t11/22/2026 03:35\t84637\t11/18/2026 08:49\t\t11/22/2026 03:35\t11/22/2026 11:15\tAMSPEC SERVICES, LLC\t\t11/22/2026 11:50\t11/22/2026 12:50\t11/22/2026 13:35\t11/22/2026 13:55\t11/22/2026 13:55\t11/24/2026 14:55\t\t\t\t\t11/18/2026 08:49\t
BARGE DOCK 1B
Customer\tBarge/Ship\tDock\tStatus\tLoad / Disc\tTank #\tBBLs\tReady in All Respects\tTender #\tFleeted By\tFleeted Date/Time\tCall Dock Date/Time\tDock Date/Time\tInpsection Company\tInspector Call Date/Time\tInspector Arrived Date/Time\tInspector Approved Date/Time\tHose On\tStart Date/Time\tFinish Date/Time\tHose Off\tEstimated Time (hrs.)\tActual Time (hrs.)\tComments\tPMW Expiration\tNotice of Readiness\tAgent
CENTALION AMERICAS LLC\tMMLP 329 / MMLP 331\tBARDCK1B\tDEPARTED\tDischarge\t200-7\t43000\t9/11/2026 03:30\t83461\t09/09/2026 00:12\t\t09/11/2026 13:00\t09/11/2026 17:05\tAMSPEC SERVICES, LLC\t09/11/2026 13:00\t09/11/2026 19:15\t09/11/2026 20:00\t9/11/2026 23:00\t09/12/2026 01:15\t09/12/2026 17:30\t9/12/2026 17:55\t\t\t\t\t09/09/2026 00:12\t
CENTALION AMERICAS LLC\tGM 1015 / GM 3007\tBARDCK1B\tDEPARTED\tLoad\t100-16, 200-7\t45000\t\t\t\t\t\t10/28/2026 05:45\tAMSPEC SERVICES, LLC\t\t10/29/2026 06:55\t\t10/28/2026 08:15\t10/29/2026 16:55\t10/30/2026 09:40\t10/30/2026 12:05\t\t\t\t\t\t
BARGE DOCK 2A
Customer\tBarge/Ship\tDock\tStatus\tLoad / Disc\tTank #\tBBLs\tReady in All Respects\tTender #\tFleeted By\tFleeted Date/Time\tCall Dock Date/Time\tDock Date/Time\tInpsection Company\tInspector Call Date/Time\tInspector Arrived Date/Time\tInspector Approved Date/Time\tHose On\tStart Date/Time\tFinish Date/Time\tHose Off\tEstimated Time (hrs.)\tActual Time (hrs.)\tComments\tPMW Expiration\tNotice of Readiness\tAgent
CENTALION AMERICAS LLC\tGM 1010 / GM 3002\tBARGEDOCK2\tDEPARTED\tLoad\t200-7\t46000\t9/16/2026 05:55\t83585\t09/15/2026 14:50\t\t09/16/2026 05:55\t09/16/2026 09:40\tAMSPEC SERVICES, LLC\t09/16/2026 05:55\t09/16/2026 11:20\t09/16/2026 12:05\t9/16/2026 10:55\t09/16/2026 12:25\t09/17/2026 02:10\t9/17/2026 02:35\t\t\t\t\t09/15/2026 14:50\t
CENTALION AMERICAS LLC\tEMS 3013 / EMS 3047\tBARGEDOCK2\tDEPARTED\tDischarge\t200-7\t46000\t9/17/2026 13:49\t83623\t09/17/2026 13:49\t\t09/19/2026 11:48\t09/19/2026 15:10\tAMSPEC SERVICES, LLC\t09/19/2026 11:48\t09/19/2026 15:35\t09/19/2026 16:25\t9/19/2026 17:00\t09/19/2026 18:10\t09/20/2026 08:40\t9/20/2026 09:15\t\t\t\t\t09/17/2026 13:49\t
CENTALION AMERICAS LLC\tWEB 274 / WEB 276\tBARGEDOCK2\tDEPARTED\tDischarge\t200-7\t40400\t9/18/2026 05:56\t83634\t09/18/2026 05:56\t\t\t09/20/2026 14:20\tAMSPEC SERVICES, LLC\t\t09/20/2026 14:20\t09/20/2026 15:00\t9/20/2026 15:45\t09/20/2026 17:00\t09/21/2026 06:05\t9/21/2026 06:35\t\t\t\t\t09/18/2026 05:56\t
CENTALION AMERICAS LLC\tK 28710 / K 28711\tBARGEDOCK2\tDEPARTED\tDischarge\t200-3 / 30-1\t44000\t9/24/2026 01:29\t83720\t09/22/2026 09:25\t\t09/24/2026 01:15\t09/24/2026 04:40\tAMSPEC SERVICES, LLC\t09/24/2026 01:15\t09/24/2026 07:40\t\t9/24/2026 07:00\t09/24/2026 10:30\t09/25/2026 02:30\t9/25/2026 04:30\t\t\t\t\t09/22/2026 09:25\t
CENTALION AMERICAS LLC\tMMLP 329 / MMLP 331\tBARGEDOCK2\tDEPARTED\tDischarge\t200-7\t45000\t9/30/2026 17:10\t83841\t09/30/2026 17:10\t\t10/01/2026 10:15\t10/01/2026 12:55\tAMSPEC SERVICES, LLC\t\t10/01/2026 14:05\t10/01/2026 15:00\t10/01/2026 14:30\t10/01/2026 16:20\t10/02/2026 09:15\t10/02/2026 09:45\t\t\t\t\t09/30/2026 17:10\t
CENTALION AMERICAS LLC\tMMLP 311 / MMLP 312\tBARGEDOCK2\tDEPARTED\tDischarge\t200-7\t45000\t10/10/2026 22:38\t83966\t10/08/2026 21:40\t\t10/10/2026 22:39\t10/11/2026 01:50\tAMSPEC SERVICES, LLC\t10/10/2026 22:39\t10/11/2026 01:20\t\t10/11/2026 03:45\t10/11/2026 04:20\t10/11/2026 18:05\t10/11/2026 18:35\t\t\t\t\t10/08/2026 21:40\t
CENTALION AMERICAS LLC\tBUFFALO 806 / BUFFALO 807\tBARGEDOCK2\tDEPARTED\tDischarge\t200-7\t42000\t10/13/2026 16:15\t84032\t10/13/2026 16:15\t\t10/13/2026 21:30\t10/14/2026 03:40\tAMSPEC SERVICES, LLC\t\t10/14/2026 03:55\t10/14/2026 00:00\t10/14/2026 05:10\t10/14/2026 08:20\t10/15/2026 00:45\t10/15/2026 01:15\t\t\t\t\t10/13/2026 16:15\t
BARGE DOCK 2B has nothing scheduled at this time.
BARGE DOCK 3A
Customer\tBarge/Ship\tDock\tStatus\tLoad / Disc\tTank #\tBBLs\tReady in All Respects\tTender #\tFleeted By\tFleeted Date/Time\tCall Dock Date/Time\tDock Date/Time\tInpsection Company\tInspector Call Date/Time\tInspector Arrived Date/Time\tInspector Approved Date/Time\tHose On\tStart Date/Time\tFinish Date/Time\tHose Off\tEstimated Time (hrs.)\tActual Time (hrs.)\tComments\tPMW Expiration\tNotice of Readiness\tAgent
CENTALION AMERICAS LLC\tK 28750\tBARGEDOCK3\tDEPARTED\tLoad\t30-1\t17000\t9/22/2026 01:25\t83710\t09/22/2026 01:25\t\t09/22/2026 19:05\t09/22/2026 22:55\tNMK RESOURCES\t09/22/2026 19:05\t09/22/2026 22:55\t09/23/2026 00:01\t9/23/2026 00:40\t09/23/2026 01:10\t09/23/2026 07:55\t9/23/2026 08:20\t\t\t\t\t09/22/2026 01:25\t
CENTALION AMERICAS LLC\tWEB 222\tBARGEDOCK3\tDEPARTED\tDischarge\t30-1, 200-3\t15500\t11/03/2026 21:05\t84344\t10/31/2026 04:37\t\t11/03/2026 21:05\t11/04/2026 00:35\tCAMIN CARGO CONTROL, INC.\t\t11/04/2026 00:25\t11/04/2026 01:30\t11/04/2026 02:15\t11/04/2026 02:30\t11/04/2026 14:25\t11/04/2026 16:20\t\t\t\t\t10/31/2026 04:37\t
BARGE DOCK 3B
Customer\tBarge/Ship\tDock\tStatus\tLoad / Disc\tTank #\tBBLs\tReady in All Respects\tTender #\tFleeted By\tFleeted Date/Time\tCall Dock Date/Time\tDock Date/Time\tInpsection Company\tInspector Call Date/Time\tInspector Arrived Date/Time\tInspector Approved Date/Time\tHose On\tStart Date/Time\tFinish Date/Time\tHose Off\tEstimated Time (hrs.)\tActual Time (hrs.)\tComments\tPMW Expiration\tNotice of Readiness\tAgent
CENTALION AMERICAS LLC\tBUFFALO 804 / BUFFALO 805\tBARDCK3B\tDEPARTED\tDischarge\t200-7\t46500\t\t83511\t09/11/2026 15:14\t\t09/13/2026 03:30\t09/13/2026 12:20\tAMSPEC SERVICES, LLC\t09/13/2026 03:30\t09/13/2026 14:10\t09/13/2026 15:40\t9/13/2026 15:30\t09/13/2026 17:00\t09/14/2026 11:20\t9/14/2026 11:50\t\t\t\t\t09/11/2026 15:14\t
CENTALION AMERICAS LLC\tCBC 339 / CBC 7037\tBARDCK3B\tDEPARTED\tLoad\t200-3\t47000\t11/28/2026 06:01\t84722\t11/22/2026 18:05\t\t11/28/2026 06:01\t11/28/2026 08:45\tAMSPEC SERVICES, LLC\t11/28/2026 06:01\t11/29/2026 20:00\t11/29/2026 20:35\t11/28/2026 13:20\t11/30/2026 13:10\t12/01/2026 01:05\t12/01/2026 01:45\t\t\t\t\t11/22/2026 18:05\t
BOSTCO UNDETERMINED has nothing scheduled at this time.
SHIP DOCK 1
Customer\tBarge/Ship\tDock\tStatus\tLoad / Disc\tTank #\tBBLs\tReady in All Respects\tTender #\tFleeted By\tFleeted Date/Time\tCall Dock Date/Time\tDock Date/Time\tInpsection Company\tInspector Call Date/Time\tInspector Arrived Date/Time\tInspector Approved Date/Time\tHose On\tStart Date/Time\tFinish Date/Time\tHose Off\tEstimated Time (hrs.)\tActual Time (hrs.)\tComments\tPMW Expiration\tNotice of Readiness\tAgent
CENTALION AMERICAS LLC\tCECH\tSHIPDOCK1\tDEPARTED\tLoad\t100-14 & 200-7\t72000\t10/02/2026 11:30\tNOR\t10/02/2026 11:30\t\t10/03/2026 16:00\t10/03/2026 20:30\tAMSPEC SERVICES, LLC\t\t10/03/2026 20:30\t\t10/04/2026 01:30\t10/04/2026 02:50\t10/05/2026 11:05\t10/05/2026 13:00\t\t\t\t\t10/02/2026 11:30\t
CENTALION AMERICAS LLC\tDUBAI DIAMOND\tSHIPDOCK1\tDEPARTED\tDischarge\t200-7 & 100-14\t112000\t10/21/2026 11:05\tNOR\t10/18/2026 19:05\t\t10/21/2026 11:30\t10/21/2026 22:30\tAMSPEC SERVICES, LLC\t10/21/2026 11:30\t10/21/2026 23:00\t10/22/2026 01:30\t10/22/2026 01:00\t10/22/2026 02:45\t10/23/2026 20:00\t10/23/2026 21:50\t\t\t\t\t10/18/2026 19:05\t
CENTALION AMERICAS LLC\tECOFUTURE\tSHIPDOCK1\tDEPARTED\tLoad\t200-7\t42000\t10/22/2026 18:27\tNOR\t10/22/2026 18:27\t\t10/27/2026 03:30\t10/24/2026 09:05\tCAMIN CARGO CONTROL, INC.\t\t10/24/2026 09:05\t\t10/24/2026 10:35\t10/24/2026 12:25\t10/27/2026 08:30\t10/27/2026 09:20\t\t\t\t\t10/22/2026 18:27\t
CENTALION AMERICAS LLC\tDAIQUIRI\tSHIPDOCK1\tDEPARTED\tDischarge\t200-7 & 100-14\t194000\t11/13/2026 17:38\tNOR\t11/13/2026 17:38\t\t11/17/2026 10:05\t11/17/2026 20:05\tAMSPEC SERVICES, LLC\t\t11/17/2026 21:35\t11/17/2026 12:50\t11/17/2026 23:25\t11/18/2026 01:35\t11/19/2026 03:35\t11/19/2026 05:25\t\t\t\t\t11/13/2026 17:38\t
CENTALION AMERICAS LLC\tCHIP\tSHIPDOCK1\tDEPARTED\tLoad\t30-2\t15000\t11/25/2026 18:52\tNOR\t11/25/2026 18:52\t\t11/26/2026 00:10\t11/26/2026 09:00\tAMSPEC SERVICES, LLC\t11/26/2026 00:10\t11/26/2026 09:40\t\t11/26/2026 17:35\t11/26/2026 19:25\t11/29/2026 11:20\t11/29/2026 13:05\t\t\t\t\t11/25/2026 18:52\t
CENTALION AMERICAS LLC\tLOKHOLMEN\tSHIPDOCK1\tDEPARTED\tLoad\t200-3\t47200\t11/23/2026 10:29\tNOR\t11/23/2026 06:07\t\t11/23/2026 10:29\t11/23/2026 19:20\tAMSPEC SERVICES, LLC\t11/23/2026 10:29\t11/23/2026 20:20\t\t11/23/2026 23:10\t11/24/2026 01:25\t11/25/2026 12:50\t11/25/2026 13:45\t\t\t\t\t11/23/2026 06:07\t
SHIP DOCK 2
Customer\tBarge/Ship\tDock\tStatus\tLoad / Disc\tTank #\tBBLs\tReady in All Respects\tTender #\tFleeted By\tFleeted Date/Time\tCall Dock Date/Time\tDock Date/Time\tInpsection Company\tInspector Call Date/Time\tInspector Arrived Date/Time\tInspector Approved Date/Time\tHose On\tStart Date/Time\tFinish Date/Time\tHose Off\tEstimated Time (hrs.)\tActual Time (hrs.)\tComments\tPMW Expiration\tNotice of Readiness\tAgent
CENTALION AMERICAS LLC\tECOFUTURE\tSHIPDOCK2\tDEPARTED\tLoad\t200-7 & 30-1\t64000\t9/05/2026 06:36\tNOR\t09/05/2026 06:36\t\t09/08/2026 15:00\t09/08/2026 11:45\tCAMIN CARGO CONTROL, INC.\t09/08/2026 06:00\t09/08/2026 11:40\t09/08/2026 14:05\t9/08/2026 15:25\t09/08/2026 22:10\t09/11/2026 01:15\t9/11/2026 01:55\t\t\t\t\t09/05/2026 06:36\t
CENTALION AMERICAS LLC\tANAEL\tSHIPDOCK2\tDEPARTED\tLoad\t100-14 & 200-7\t108000\t10/05/2026 14:25\t\t\t\t10/05/2026 14:30\t10/06/2026 00:20\tINTERTEK COMMODITIES\t10/05/2026 14:30\t10/06/2026 00:01\t\t10/06/2026 05:55\t10/06/2026 07:00\t10/07/2026 14:35\t10/08/2026 08:35\t\t\t\t\t\t
CENTALION AMERICAS LLC\tECOFUTURE\tSHIPDOCK2\tDEPARTED\tLoad\t30-1 & 200-7\t54000\t11/05/2026 14:00\tNOR\t11/04/2026 13:32\t\t11/05/2026 14:00\t11/05/2026 19:45\tCAMIN CARGO CONTROL, INC.\t11/05/2026 14:00\t11/05/2026 20:05\t11/05/2026 21:40\t11/05/2026 21:30\t11/05/2026 22:45\t11/07/2026 20:15\t11/07/2026 20:55\t\t\t\t\t11/04/2026 13:32"""


class BostcoDockLogTest(unittest.TestCase):
    def setUp(self):
        self._saved_env = {k: os.environ.get(k) for k in ENV_KEYS}
        self._tmp_dir = tempfile.TemporaryDirectory(prefix="fot_dock_log_test_")
        self._tmp = Path(self._tmp_dir.name)
        home = self._tmp / "home"
        cloud = self._tmp / "cloud"
        home.mkdir(parents=True, exist_ok=True)
        cloud.mkdir(parents=True, exist_ok=True)
        os.environ["FOT_HOME"] = str(home)
        os.environ["FOT_CLOUD_ROOT"] = str(cloud)
        os.environ["FOT_DB_PATH"] = str(home / "tracker.db")
        os.environ["FOT_TODAY"] = "2026-12-01"
        os.environ["FOT_NO_AUTO_BACKUP"] = "1"
        db.set_active_path(os.environ["FOT_DB_PATH"])
        with db.session() as conn:
            db.init_db(conn)

    def tearDown(self):
        for k, v in self._saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self._tmp_dir.cleanup()

    def test_seed_constant_verbatim_and_detection(self):
        self.assertEqual(SEED_DOCK_SCHEDULER_TEXT, bdl.SEED_DOCK_SCHEDULER_TEXT)
        self.assertTrue(bdl.is_bostco_dock_scheduler_text(SEED_DOCK_SCHEDULER_TEXT))

        # Single data row pasted without page headers is also detected
        single_row = SEED_DOCK_SCHEDULER_TEXT.splitlines()[8]
        self.assertTrue(bdl.is_bostco_dock_scheduler_text(single_row))

        # Line Segment CSV, plain email, and blank text are rejected
        line_csv = "Date,Line Segment,Volume,UOM,TERM_NBR,ORDER_NBR\n11/24/2026 10:30,BRIDGE 4 TO END,361,BBL,024,153111\n"
        self.assertFalse(bdl.is_bostco_dock_scheduler_text(line_csv))
        self.assertFalse(bdl.is_bostco_dock_scheduler_text("Subject: Recap\nSeller: Valero\nBuyer: Centalion"))
        self.assertFalse(bdl.is_bostco_dock_scheduler_text(""))
        self.assertFalse(bdl.is_bostco_dock_scheduler_text(None))

    def test_parse_all_rows_corridors_and_edge_cases(self):
        rows = bdl.parse_bostco_dock_scheduler(SEED_DOCK_SCHEDULER_TEXT)
        self.assertEqual(len(rows), 28)
        self.assertEqual(len({r["row_hash"] for r in rows}), 28)
        self.assertEqual(rows[0]["filter_from"], "2026-09-01")
        self.assertEqual(rows[0]["filter_to"], "2026-12-01")

        # Row 0: MMLP 323 / MMLP 324 — single-digit month ('9/01/2026 15:47') & col[9] Fleeted shift
        r0 = rows[0]
        self.assertEqual(r0["section_dock"], "BARGE DOCK 1A")
        self.assertEqual(r0["dock_code"], "BARGEDOCK1")
        self.assertEqual(r0["corridor_id"], "BD1A")
        self.assertEqual(r0["tank_ids"], ["200-3", "30-1"])
        self.assertFalse(r0["multi_grade"])
        self.assertEqual(r0["ready_at"], "2026-09-01T15:47")
        self.assertEqual(r0["fleeted_at"], "2026-08-25T15:35")
        self.assertIsNone(r0["fleeted_by"])
        self.assertEqual(r0["docked_at"], "2026-09-01T21:45")
        self.assertEqual(r0["hose_on_at"], "2026-09-02T00:30")
        self.assertEqual(r0["start_at"], "2026-09-02T01:55")
        self.assertEqual(r0["finish_at"], "2026-09-02T19:35")
        self.assertEqual(r0["hose_off_at"], "2026-09-02T20:05")
        self.assertEqual(r0["nor_at"], "2026-08-25T15:35")
        self.assertEqual(r0["inspector"], "AMSPEC")
        self.assertAlmostEqual(r0["berth_wait_hrs"], 5.97, places=2)
        self.assertAlmostEqual(r0["pre_pump_hrs"], 4.17, places=2)
        self.assertAlmostEqual(r0["active_pump_hrs"], 17.67, places=2)
        self.assertAlmostEqual(r0["dock_occupancy_hrs"], 22.33, places=2)

        # Edge case: MM 40 (blank Ready -> falls back to NOR 11/16 20:09 -> 110.18h berth wait)
        mm40 = next(r for r in rows if r["vessel_name"] == "MM 40")
        self.assertIsNone(mm40["ready_at"])
        self.assertEqual(mm40["nor_at"], "2026-11-16T20:09")
        self.assertAlmostEqual(mm40["berth_wait_hrs"], 110.18, places=2)

        # Edge case: WEB 280 / WEB 281 (Start == Finish == 11/22 13:55, Hose Off == 11/24 14:55)
        web280 = next(r for r in rows if r["vessel_name"] == "WEB 280 / WEB 281")
        self.assertTrue(web280["finish_missing"])
        self.assertEqual(web280["start_at"], "2026-11-22T13:55")
        self.assertEqual(web280["finish_at"], "2026-11-22T13:55")
        self.assertEqual(web280["hose_off_at"], "2026-11-24T14:55")
        self.assertAlmostEqual(web280["active_pump_hrs"], 49.0, places=2)
        self.assertAlmostEqual(web280["dock_occupancy_hrs"], 51.67, places=2)

        # Edge case: GM 1015 / GM 3007 (blank Ready/Tender/Fleeted/NOR, comma delimiter, HSFO+LSFO multi_grade)
        gm1015 = next(r for r in rows if r["vessel_name"] == "GM 1015 / GM 3007")
        self.assertEqual(gm1015["corridor_id"], "BD1B")
        self.assertEqual(gm1015["tank_ids"], ["100-16", "200-7"])
        self.assertTrue(gm1015["multi_grade"])
        self.assertIsNone(gm1015["berth_wait_hrs"])
        self.assertAlmostEqual(gm1015["pre_pump_hrs"], 35.17, places=2)

        # Edge case: K 28710 / K 28711 ('/' tank delimiter on BARGEDOCK2)
        k28710 = next(r for r in rows if r["vessel_name"] == "K 28710 / K 28711")
        self.assertEqual(k28710["corridor_id"], "BD2A")
        self.assertEqual(k28710["tank_ids"], ["200-3", "30-1"])

        # Edge case: CBC 339 / CBC 7037 on BARDCK3B (52.42h pre-pump hold at berth).
        # "3B" is the berth it lay at, not the pipe: an LSFO parcel from 200-3 goes down the LSFO-only line 3A.
        cbc = next(r for r in rows if r["vessel_name"] == "CBC 339 / CBC 7037")
        self.assertEqual(cbc["corridor_id"], "BD3A")
        self.assertEqual(bostco_topology.dock_and_berth(cbc["section_dock"], cbc["dock_code"]), ("BD3", "B"))
        # ...and a high-sulphur parcel at the same berth would use the general-service line 3B.
        self.assertEqual(bdl.map_dock_corridor("BARGE DOCK 3B", "BARDCK3B", ["200-7"], 40000), "BD3B")
        self.assertEqual(bdl.map_dock_corridor("BARGE DOCK 1A", "BARDCK1A", ["100-14"], 40000), "BD1B")
        self.assertAlmostEqual(cbc["pre_pump_hrs"], 52.42, places=2)
        self.assertAlmostEqual(cbc["active_pump_hrs"], 11.92, places=2)
        self.assertGreater(cbc["achieved_rate_bbl_hr"], 3900.0)

        # SHIP DOCK 1 corridor split: CHIP (30-2, 15k) & LOKHOLMEN (200-3, 47.2k) -> SD12_SEG; HSFO ships -> SD1B_MAIN
        chip = next(r for r in rows if r["vessel_name"] == "CHIP")
        lok = next(r for r in rows if r["vessel_name"] == "LOKHOLMEN")
        daiq = next(r for r in rows if r["vessel_name"] == "DAIQUIRI")
        eco_sd1 = next(r for r in rows if r["vessel_name"] == "ECOFUTURE" and r["dock_code"] == "SHIPDOCK1")
        self.assertEqual(chip["corridor_id"], "SD12_SEG")
        self.assertEqual(lok["corridor_id"], "SD12_SEG")
        self.assertEqual(daiq["corridor_id"], "SD1B_MAIN")
        self.assertEqual(eco_sd1["corridor_id"], "SD1B_MAIN")

        # SHIP DOCK 2: ANAEL (blank Tender/Fleeted/NOR) + ECOFUTURE multi-grade loads
        anael = next(r for r in rows if r["vessel_name"] == "ANAEL")
        self.assertEqual(anael["corridor_id"], "SD2A_MAIN")
        self.assertFalse(anael["multi_grade"])
        self.assertEqual(anael["inspector"], "INTERTEK")
        self.assertAlmostEqual(anael["berth_wait_hrs"], 9.92, places=2)

        eco_sd2 = [r for r in rows if r["vessel_name"] == "ECOFUTURE" and r["dock_code"] == "SHIPDOCK2"]
        self.assertEqual(len(eco_sd2), 2)
        self.assertTrue(all(r["corridor_id"] == "SD2A_MAIN" and r["multi_grade"] for r in eco_sd2))

    def test_idempotent_import_status_upsert_and_rollup(self):
        with db.session() as conn:
            res1 = bdl.import_dock_scheduler_text(conn, SEED_DOCK_SCHEDULER_TEXT, auto_link=False, apply_to_movements=False)
            conn.commit()
            self.assertEqual(res1["rows_inserted"], 28)
            self.assertEqual(res1["rows_skipped"], 0)
            self.assertEqual(res1["rows_updated"], 0)

            # Second identical paste -> 0 duplicates
            res2 = bdl.import_dock_scheduler_text(conn, SEED_DOCK_SCHEDULER_TEXT, auto_link=False, apply_to_movements=False)
            conn.commit()
            self.assertEqual(res2["rows_inserted"], 0)
            self.assertEqual(res2["rows_updated"], 0)
            self.assertEqual(res2["rows_skipped"], 28)

            # Overlapping paste with different Filter From/To dates -> still 0 duplicates
            shifted_filter = SEED_DOCK_SCHEDULER_TEXT.replace("09/01/2026\nTo\n12/01/2026", "08/15/2026\nTo\n12/15/2026", 1)
            res3 = bdl.import_dock_scheduler_text(conn, shifted_filter, auto_link=False, apply_to_movements=False)
            conn.commit()
            self.assertEqual((res3["rows_inserted"], res3["rows_updated"], res3["rows_skipped"]), (0, 0, 28))

            # Simulate an in-progress DOCKED row later re-pasted once DEPARTED with Finish/Hose Off populated
            docked_paste = (
                "BARGE DOCK 1A\n"
                "Customer\tBarge/Ship\tDock\tStatus\tLoad / Disc\tTank #\tBBLs\tReady in All Respects\tTender #\t"
                "Fleeted By\tFleeted Date/Time\tCall Dock Date/Time\tDock Date/Time\tInpsection Company\t"
                "Inspector Call Date/Time\tInspector Arrived Date/Time\tInspector Approved Date/Time\tHose On\t"
                "Start Date/Time\tFinish Date/Time\tHose Off\tEstimated Time (hrs.)\tActual Time (hrs.)\tComments\t"
                "PMW Expiration\tNotice of Readiness\tAgent\n"
                "CENTALION AMERICAS LLC\tK 28750\tBARGEDOCK1\tDOCKED\tLoad\t30-1\t16500\t12/02/2026 08:00\t84999\t"
                "KIRBY MARINE\t12/02/2026 07:30\t12/02/2026 09:00\t12/02/2026 11:00\tAMSPEC SERVICES, LLC\t"
                "\t12/02/2026 11:15\t\t12/02/2026 12:00\t12/02/2026 13:00\t\t\t\t\t\t\t12/02/2026 08:00\t\n"
            )
            r_inprog = bdl.import_dock_scheduler_text(conn, docked_paste, auto_link=False, apply_to_movements=False)
            self.assertEqual(r_inprog["rows_inserted"], 1)

            departed_paste = docked_paste.replace("\tDOCKED\t", "\tDEPARTED\t").replace(
                "12/02/2026 13:00\t\t\t",
                "12/02/2026 13:00\t12/02/2026 19:00\t12/02/2026 19:30\t",
            )
            r_done = bdl.import_dock_scheduler_text(conn, departed_paste, auto_link=False, apply_to_movements=False)
            conn.commit()
            self.assertEqual((r_done["rows_inserted"], r_done["rows_updated"]), (0, 1))
            total_cnt = conn.execute("SELECT COUNT(*) FROM bostco_dock_logs").fetchone()[0]
            self.assertEqual(total_cnt, 29)

            # Remove the synthetic 29th row and verify empirical rollup on the 28 seed rows
            conn.execute("DELETE FROM bostco_dock_logs WHERE tender_nbr = '84999'")
            conn.commit()

            rollup = bdl.dock_logs_rollup(conn)
            self.assertEqual(rollup["summary"]["total_entries"], 28)
            self.assertEqual(rollup["summary"]["barge_entries"], 19)
            self.assertEqual(rollup["summary"]["vessel_entries"], 9)
            self.assertEqual(rollup["summary"]["total_bbls"], 1_378_200.0)
            # Entries ordered newest first (11/28 CBC 339 / CBC 7037 ahead of 09/01 MMLP 323 / 324)
            self.assertEqual(rollup["entries"][0]["vessel_name"], "CBC 339 / CBC 7037")
            self.assertEqual(rollup["entries"][-1]["vessel_name"], "MMLP 323 / MMLP 324")

            by_dock = {d["dock_code"]: d for d in rollup["by_dock"]}
            self.assertEqual(set(by_dock.keys()), {
                "BARGEDOCK1", "BARDCK1B", "BARGEDOCK2", "BARGEDOCK3", "BARDCK3B", "SHIPDOCK1", "SHIPDOCK2",
            })
            self.assertEqual(by_dock["BARGEDOCK1"]["tanks_served"], ["30-1", "100-16", "200-3"])
            self.assertEqual(by_dock["BARGEDOCK2"]["tanks_served"], ["30-1", "200-3", "200-7"])
            self.assertEqual(by_dock["BARDCK3B"]["tanks_served"], ["200-3", "200-7"])
            self.assertEqual(by_dock["SHIPDOCK1"]["tanks_served"], ["30-2", "100-14", "200-3", "200-7"])
            self.assertEqual(by_dock["SHIPDOCK2"]["tanks_served"], ["30-1", "100-14", "200-7"])

            matrix = rollup["tank_dock_matrix"]
            self.assertEqual(matrix["200-3"]["BARDCK3B"], {"count": 1, "loads": 1, "discharges": 0, "total_bbls": 47000.0})
            self.assertEqual(matrix["30-2"]["SHIPDOCK1"], {"count": 1, "loads": 1, "discharges": 0, "total_bbls": 15000.0})
            self.assertEqual(matrix["30-1"]["SHIPDOCK2"], {"count": 2, "loads": 2, "discharges": 0, "total_bbls": 118000.0})

    def test_fuzzy_matching_milestone_sync_and_decoy_rejection(self):
        with db.session() as conn:
            # 1. Non-BOSTCO decoy on same date & barge name -> must NOT match
            conn.execute(
                """INSERT INTO movements (id, move_code, move_date, movement_type, location, transport)
                   VALUES (1, 'FO-2611-001', '2026-11-02', 'BARGE', 'HOFTI', 'Kirby 28750')"""
            )
            # 2. Real BOSTCO Kirby 28750 on Nov 2 (blank inspector)
            conn.execute(
                """INSERT INTO movements (id, move_code, move_date, movement_type, location, transport, inspector)
                   VALUES (2, 'FO-2611-002', '2026-11-02', 'BARGE', 'BOSTCO', 'KIRBY  28750', NULL)"""
            )
            conn.execute("INSERT INTO tank_legs (movement_id, tank_id, planned_bbl) VALUES (2, '30-1', -16000)")

            # 3. Real BOSTCO CBC 339 & 7037 with a stale line to the wrong dock (BD1A) -> should move to Barge Dock 3
            conn.execute(
                """INSERT INTO movements (id, move_code, move_date, movement_type, location, transport, corridor_id)
                   VALUES (3, 'FO-2611-032', '2026-11-30', 'BARGE', 'BOSTCO', 'CBC 339 & 7037', 'BD1A')"""
            )
            conn.execute("INSERT INTO tank_legs (movement_id, tank_id, planned_bbl) VALUES (3, '200-3', -47000)")

            # 4. Tug prefix + swapped order + concatenated hull: MISS ALLIE w/ GM3007 & GM1015
            conn.execute(
                """INSERT INTO movements (id, move_code, move_date, movement_type, location, transport, inspector)
                   VALUES (4, 'FO-2610-018', '2026-10-26', 'BARGE', 'BOSTCO', 'MISS ALLIE w/ GM3007 & GM1015', 'N/A')"""
            )
            conn.execute("INSERT INTO tank_legs (movement_id, tank_id, planned_bbl) VALUES (4, '100-16', -9200)")
            conn.execute("INSERT INTO tank_legs (movement_id, tank_id, planned_bbl) VALUES (4, '200-7', -36400)")

            # 5. WEB 280 & 281: 45kb shore-tank receipt (id=5) vs 1.5kb off-barge decoy (id=6)
            conn.execute(
                """INSERT INTO movements (id, move_code, move_date, movement_type, location, transport)
                   VALUES (5, 'FO-2611-024', '2026-11-20', 'BARGE', 'BOSTCO', 'WEB 280 & 281')"""
            )
            conn.execute("INSERT INTO tank_legs (movement_id, tank_id, planned_bbl) VALUES (5, '200-3', 42000)")
            conn.execute("INSERT INTO tank_legs (movement_id, tank_id, planned_bbl) VALUES (5, '100-16', 3000)")

            conn.execute(
                """INSERT INTO movements (id, move_code, move_date, movement_type, location, transport)
                   VALUES (6, 'FO-2611-039', '2026-11-23', 'BARGE', 'BOSTCO', 'WEB 280 & 281')"""
            )
            conn.execute(
                "INSERT INTO deal_legs (movement_id, side, counterparty, grade, contract_qty, contract_unit) "
                "VALUES (6, 'SELL', 'Maersk', 'LSFO', 1500, 'BBL')"
            )

            # 6. Typo ship name 'DAIQIRI' + 'ECOFUTURE' multi-grade load + 'Lokholmen' LSFO load
            conn.execute(
                """INSERT INTO movements (id, move_code, move_date, movement_type, location, transport)
                   VALUES (7, 'FO-2611-022', '2026-11-18', 'VESSEL', 'BOSTCO', 'DAIQIRI')"""
            )
            conn.execute("INSERT INTO tank_legs (movement_id, tank_id, planned_bbl) VALUES (7, '200-7', 185000)")
            conn.execute("INSERT INTO tank_legs (movement_id, tank_id, planned_bbl) VALUES (7, '100-14', 9000)")

            conn.execute(
                """INSERT INTO movements (id, move_code, move_date, movement_type, location, transport, inspector)
                   VALUES (8, 'FO-2611-013', '2026-11-06', 'VESSEL', 'BOSTCO', 'ECOFUTURE', NULL)"""
            )
            conn.execute("INSERT INTO tank_legs (movement_id, tank_id, planned_bbl) VALUES (8, '30-1', -11000)")
            conn.execute("INSERT INTO tank_legs (movement_id, tank_id, planned_bbl) VALUES (8, '200-7', -43000)")

            conn.execute(
                """INSERT INTO movements (id, move_code, move_date, movement_type, location, transport)
                   VALUES (9, 'FO-2611-028', '2026-11-24', 'VESSEL', 'BOSTCO', 'Lokholmen')"""
            )
            conn.execute("INSERT INTO tank_legs (movement_id, tank_id, planned_bbl) VALUES (9, '200-3', -47200)")
            conn.commit()

            res = bdl.import_dock_scheduler_text(conn, SEED_DOCK_SCHEDULER_TEXT, auto_link=True, apply_to_movements=True)
            conn.commit()
            self.assertEqual(res["matched_movements"], 7)

            # HOFTI decoy untouched
            m_hofti = dict(conn.execute("SELECT * FROM movements WHERE id = 1").fetchone())
            self.assertIsNone(m_hofti["berthed_at"])
            self.assertIsNone(m_hofti["corridor_id"])

            # Kirby 28750 (id=2) synced with BD1A, milestones, and AMSPEC inspector
            m_k = dict(conn.execute("SELECT * FROM movements WHERE id = 2").fetchone())
            self.assertEqual(m_k["corridor_id"], "BD1A")
            self.assertEqual(m_k["inspector"], "AMSPEC")
            self.assertEqual(m_k["tendered_at"], "2026-11-02T09:31")
            self.assertEqual(m_k["terminal_cleared_at"], "2026-11-02T13:45")
            self.assertEqual(m_k["berthed_at"], "2026-11-02T16:10")
            self.assertEqual(m_k["commenced_at"], "2026-11-02T18:15")
            self.assertEqual(m_k["completed_at"], "2026-11-03T02:05")
            self.assertEqual(m_k["hose_off_at"], "2026-11-03T02:25")
            self.assertIsNone(m_k["departed_at"])

            # CBC 339 & 7037 (id=3): its stale line went to Barge Dock 1, the log shows Barge Dock 3 -> LSFO line 3A
            m_cbc = dict(conn.execute("SELECT * FROM movements WHERE id = 3").fetchone())
            self.assertEqual(m_cbc["corridor_id"], "BD1A")  # a different dock suggests review, not overwrite
            self.assertTrue(any(e.get("field") == "corridor_id" and e["movement_id"] == 3
                                for e in res["integration"]["review"]))
            self.assertEqual(m_cbc["berthed_at"], "2026-11-28T08:45")
            self.assertEqual(m_cbc["commenced_at"], "2026-11-30T13:10")
            self.assertEqual(m_cbc["hose_off_at"], "2026-12-01T01:45")

            # GM 1015 / GM 3007 (id=4) fills its blank line. Explicit N/A and stored flags need review.
            m_gm = dict(conn.execute("SELECT * FROM movements WHERE id = 4").fetchone())
            self.assertEqual(m_gm["corridor_id"], "BD1B")
            self.assertEqual(m_gm["multi_grade"], 0)  # stored 0 is indistinguishable from an explicit single-grade choice
            self.assertEqual(m_gm["inspector"], "N/A")

            # WEB 280 & 281 matched id=5 (not id=6), and completed_at left None because Finish == Start
            m_web = dict(conn.execute("SELECT * FROM movements WHERE id = 5").fetchone())
            m_web_decoy = dict(conn.execute("SELECT * FROM movements WHERE id = 6").fetchone())
            self.assertEqual(m_web["corridor_id"], "BD1A")
            self.assertEqual(m_web["commenced_at"], "2026-11-22T13:55")
            self.assertIsNone(m_web["completed_at"])
            self.assertEqual(m_web["hose_off_at"], "2026-11-24T14:55")
            self.assertIsNone(m_web_decoy["berthed_at"])

            # DAIQIRI (id=7), ECOFUTURE (id=8), Lokholmen (id=9)
            m_daiq = dict(conn.execute("SELECT * FROM movements WHERE id = 7").fetchone())
            m_eco = dict(conn.execute("SELECT * FROM movements WHERE id = 8").fetchone())
            m_lok = dict(conn.execute("SELECT * FROM movements WHERE id = 9").fetchone())
            self.assertEqual(m_daiq["corridor_id"], "SD1B_MAIN")
            self.assertEqual(m_eco["corridor_id"], "SD2A_MAIN")
            self.assertEqual(m_eco["multi_grade"], 0)
            self.assertEqual(m_eco["inspector"], "CAMIN")
            self.assertEqual(m_lok["corridor_id"], "SD12_SEG")

    def test_live_tracker_db_readonly_copy_dry_run(self):
        if not LIVE_DB_PATH.exists():
            self.skipTest("Live tracker.db not present on this machine")

        stat_before = LIVE_DB_PATH.stat()
        copy_path = self._tmp / "live_dry_run_copy.db"

        src = sqlite3.connect(LIVE_DB_PATH.as_uri() + "?mode=ro", uri=True)
        dst = sqlite3.connect(str(copy_path))
        try:
            src.backup(dst)
        finally:
            src.close()
            dst.close()

        conn = sqlite3.connect(str(copy_path))
        conn.row_factory = sqlite3.Row
        try:
            db.init_db(conn, safety_copy=False)  # migrate the disposable copy, as the launcher does on startup
            res1 = bdl.import_dock_scheduler_text(conn, SEED_DOCK_SCHEDULER_TEXT, auto_link=True, apply_to_movements=True)
            conn.commit()
            self.assertEqual(res1["rows_parsed"], 28)
            self.assertEqual(res1["matched_movements"], 28)
            self.assertEqual(res1["unmatched"], [])
            # Every dock row linked to a distinct movement
            matched_mids = {m["movement_id"] for m in res1["matches"]}
            self.assertEqual(len(matched_mids), 28)

            res2 = bdl.import_dock_scheduler_text(conn, SEED_DOCK_SCHEDULER_TEXT, auto_link=True, apply_to_movements=True)
            conn.commit()
            self.assertEqual((res2["rows_inserted"], res2["rows_updated"], res2["rows_skipped"]), (0, 0, 28))

            rollup = bdl.dock_logs_rollup(conn)
            self.assertEqual(rollup["summary"]["linked_entries"], 28)
            self.assertTrue(all(e["move_code"] is not None for e in rollup["entries"]))
        finally:
            conn.close()

        stat_after = LIVE_DB_PATH.stat()
        self.assertEqual(stat_before.st_mtime_ns, stat_after.st_mtime_ns)
        self.assertEqual(stat_before.st_size, stat_after.st_size)

    def test_http_api_dock_log_import_link_overview_and_xlsx(self):
        import io
        from fastapi.testclient import TestClient
        from openpyxl import load_workbook
        from app.api import app

        with TestClient(app) as c:
            # Create a matching BOSTCO movement in the isolated temp DB
            mv = c.post("/api/movements", json={
                "move_date": "2026-11-30",
                "movement_type": "BARGE",
                "location": "BOSTCO",
                "transport": "CBC 339 & 7037",
            }).json()
            c.post(f"/api/movements/{mv['id']}/tank-legs", json={"tank_id": "200-3", "planned_bbl": -47000})

            # Reject non-dock-log text cleanly
            bad = c.post("/api/bostco/dock-log/import", json={"text": "hello world"})
            self.assertEqual(bad.status_code, 422)

            # Import all 28 historical rows via JSON API
            imp = c.post("/api/bostco/dock-log/import", json={
                "text": SEED_DOCK_SCHEDULER_TEXT,
                "auto_link": True,
                "apply_to_movements": True,
            })
            self.assertEqual(imp.status_code, 200, imp.text)
            body = imp.json()
            self.assertEqual(body["rows_parsed"], 28)
            self.assertEqual(body["rows_inserted"], 28)
            self.assertEqual(body["matched_movements"], 1)
            self.assertEqual(len(body["unmatched_rows"]), 27)

            # Overview exposes dock_logs rollup + tank_dock_matrix
            ov = c.get("/api/terminal/overview?month=2026-11&horizon_days=14&past_days=14").json()
            self.assertIn("dock_logs", ov)
            self.assertEqual(ov["dock_logs"]["summary"]["total_entries"], 28)
            self.assertEqual(ov["dock_logs"]["summary"]["linked_entries"], 1)
            cbc_entry = next(e for e in ov["dock_logs"]["entries"] if e["vessel_name"] == "CBC 339 / CBC 7037")
            self.assertEqual(cbc_entry["movement_id"], mv["id"])

            # Manual unlink & relink endpoint
            unlink_res = c.post(f"/api/bostco/dock-log/{cbc_entry['id']}/link", json={"movement_id": None})
            self.assertEqual(unlink_res.status_code, 200)
            self.assertIsNone(unlink_res.json()["movement_id"])

            relink_res = c.post(f"/api/bostco/dock-log/{cbc_entry['id']}/link", json={"movement_id": mv["id"]})
            self.assertEqual(relink_res.status_code, 200)
            self.assertEqual(relink_res.json()["movement_id"], mv["id"])

            # Excel export includes BOSTCO Dock Log sheet with all 28 rows (+ header = 29 rows)
            xlsx_resp = c.get("/api/terminal/export.xlsx?month=2026-11")
            self.assertEqual(xlsx_resp.status_code, 200)
            wb = load_workbook(io.BytesIO(xlsx_resp.content))
            self.assertIn("BOSTCO Dock Log", wb.sheetnames)
            self.assertEqual(wb["BOSTCO Dock Log"].max_row, 29)


if __name__ == "__main__":
    unittest.main(verbosity=2)
