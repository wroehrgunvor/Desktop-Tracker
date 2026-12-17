"""BOSTCO Historical Dock Scheduler copy-paste parser, idempotent SQLite store,
fuzzy Scylla movement matcher, milestone/corridor backfiller, and empirical berth/tank analytics.

Kinder Morgan's BOSTCO portal exposes its "Historical Dock Scheduler" as an HTML table per berth
with no CSV export button. Operators highlight and copy the portal page text directly. This module:
1. Detects & parses raw tab-delimited portal text (handling KM's `Fleeted By` / `Fleeted Date/Time`
   column shift, single-digit months, missing trailing tabs, and `Start == Finish` anomalies).
2. Maps BOSTCO section headers + dock codes + tank grades/volumes to physical `corridor_id`s
   (`BD1A`, `BD1B`, `BD2A`, `BD3A`, `BD3B`, `SD1B_MAIN`, `SD12_SEG`, `SD2A_MAIN`).
3. Persists rows idempotently in `bostco_dock_logs` via deterministic `row_hash` upserts.
4. Auto-matches rows to Scylla `movements` (`location='BOSTCO'`) across barge abbreviations
   (`K 28750` <-> `Kirby 28750`), multi-barge shorthand (`CBC 339 / CBC 7037` <-> `CBC 339 & 7037`),
   tug prefixes, hull suffixes (`29701B`), spacing/typos (`ECO FUTURE`, `DAIQIRI`, `MMPLP`),
   `±7` day windows, tank overlap, direction, and parcel volume proximity.
5. Syncs ground-truth `corridor_id`, `multi_grade`, canonical `inspector`, and sub-day operational
   milestones (`tendered_at`, `terminal_cleared_at`, `berthed_at`, `commenced_at`, `completed_at`,
   `hose_off_at`) onto matched Scylla movements, and computes empirical `by_dock` & `tank_dock_matrix`
   rollups via `dock_logs_rollup(conn)`.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections import Counter, defaultdict
from datetime import date, datetime
from difflib import SequenceMatcher
from typing import Any

from . import bostco_topology as topo
from . import import_review as ir
from .constants import BOSTCO_CORRIDOR_IDS, contract_bbl, has_location

HSFO_TANKS = frozenset({"200-7", "100-14"})
LSFO_TANKS = frozenset({"30-1", "30-2", "100-16", "200-3"})
CANONICAL_TANK_ORDER = ("30-1", "30-2", "100-14", "100-16", "200-3", "200-7")

KNOWN_DOCK_CODES = frozenset({
    "BARGEDOCK1", "BARGEDOCK1A", "BARDCK1A",
    "BARDCK1B", "BARGEDOCK1B",
    "BARGEDOCK2", "BARGEDOCK2A", "BARDCK2A", "BARDCK2B", "BARGEDOCK2B",
    "BARGEDOCK3", "BARGEDOCK3A", "BARDCK3A",
    "BARDCK3B", "BARGEDOCK3B",
    "SHIPDOCK1", "SHIPDOCK1A", "SHIPDOCK1B",
    "SHIPDOCK2", "SHIPDOCK2A", "SHIPDOCK2B",
})

DOCK_SORT_ORDER = {
    "BARGE DOCK 1A": 1,
    "BARGE DOCK 1B": 2,
    "BARGE DOCK 2A": 3,
    "BARGE DOCK 2B": 4,
    "BARGE DOCK 3A": 5,
    "BARGE DOCK 3B": 6,
    "SHIP DOCK 1": 7,
    "SHIP DOCK 2": 8,
}

# Exact raw portal paste from Kinder Morgan BOSTCO Historical Dock Scheduler (09/01/2026 - 12/01/2026).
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


DOCK_LOG_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS bostco_dock_logs (
    id INTEGER PRIMARY KEY,
    row_hash TEXT NOT NULL UNIQUE,
    movement_id INTEGER REFERENCES movements(id) ON DELETE SET NULL,
    match_confidence TEXT,
    match_score REAL,
    match_reason TEXT,
    section_dock TEXT NOT NULL,
    dock_code TEXT NOT NULL,
    corridor_id TEXT NOT NULL,
    customer TEXT NOT NULL DEFAULT '',
    vessel_name TEXT NOT NULL,
    movement_type TEXT NOT NULL DEFAULT 'BARGE',
    status TEXT NOT NULL DEFAULT '',
    direction TEXT NOT NULL DEFAULT '',
    tanks_raw TEXT NOT NULL DEFAULT '',
    tank_ids_json TEXT NOT NULL DEFAULT '[]',
    multi_grade INTEGER NOT NULL DEFAULT 0,
    bbls REAL,
    tender_nbr TEXT,
    fleeted_by TEXT,
    fleeted_at TEXT,
    ready_at TEXT,
    call_dock_at TEXT,
    docked_at TEXT,
    inspector_raw TEXT,
    inspector TEXT,
    inspector_call_at TEXT,
    inspector_arrived_at TEXT,
    inspector_approved_at TEXT,
    hose_on_at TEXT,
    start_at TEXT,
    finish_at TEXT,
    hose_off_at TEXT,
    finish_missing INTEGER NOT NULL DEFAULT 0,
    est_hours REAL,
    actual_hours_portal REAL,
    comments TEXT,
    pmw_expiration_at TEXT,
    nor_at TEXT,
    agent TEXT,
    berth_wait_hrs REAL,
    pre_pump_hrs REAL,
    active_pump_hrs REAL,
    dock_occupancy_hrs REAL,
    achieved_rate_bbl_hr REAL,
    filter_from TEXT,
    filter_to TEXT,
    imported_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime'))
);
CREATE INDEX IF NOT EXISTS ix_bostco_dock_logs_move ON bostco_dock_logs (movement_id);
CREATE INDEX IF NOT EXISTS ix_bostco_dock_logs_dock ON bostco_dock_logs (dock_code, docked_at);
"""


# --------------------------------------------------------------------------- Parsing & Normalization Helpers

_SECTION_RE = re.compile(
    r"^(BARGE\s+DOCK\s+\d[AB]?|SHIP\s+DOCK\s+\d[AB]?|BOSTCO\s+UNDETERMINED)\b",
    re.IGNORECASE,
)
_STANDALONE_DATE_RE = re.compile(r"^\d{1,2}/\d{1,2}/\d{2,4}$")
_TANK_ID_RE = re.compile(r"\b(\d{2,3}-\d{1,2})\b")


def parse_dock_dt(value: str | None) -> datetime | None:
    """Parse BOSTCO portal timestamps ('9/01/2026 15:47', '09/01/2026 21:45', ISO) into naive datetime."""
    if not value:
        return None
    s = re.sub(r"\s+", " ", str(value).strip())
    if not s:
        return None
    for fmt in (
        "%m/%d/%Y %H:%M",
        "%m/%d/%Y %H:%M:%S",
        "%m/%d/%y %H:%M",
        "%m/%d/%y %H:%M:%S",
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%dT%H:%M",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
    ):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    return None


def norm_dock_iso(value: str | None) -> str | None:
    """Convert a BOSTCO portal timestamp into canonical 'YYYY-MM-DDTHH:MM'."""
    dt = parse_dock_dt(value)
    return dt.strftime("%Y-%m-%dT%H:%M") if dt else None


def _parse_filter_date(value: str | None) -> str | None:
    if not value:
        return None
    s = value.strip()
    for fmt in ("%m/%d/%Y", "%m/%d/%y", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


def _parse_float(value: str | None) -> float | None:
    if value is None:
        return None
    s = str(value).replace(",", "").strip()
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def parse_tank_ids(raw_tanks: str | None) -> list[str]:
    """Extract ordered, deduplicated shore tank IDs regardless of delimiter ('&', ',', '/', ';')."""
    if not raw_tanks:
        return []
    found: list[str] = []
    for part in re.split(r"\s*(?:&|,|/|;|\band\b|\+)\s*", str(raw_tanks).strip(), flags=re.IGNORECASE):
        token = re.sub(r"(?i)^tank\s*#?\s*", "", part).strip()
        if not token:
            continue
        m = _TANK_ID_RE.search(token)
        tid = m.group(1) if m else token
        if tid and tid not in found:
            found.append(tid)
    return found


def is_multi_grade_tanks(tank_ids: list[str]) -> bool:
    """True when both HSFO (200-7, 100-14) and LSFO (30-1, 30-2, 100-16, 200-3) shore tanks appear."""
    tset = set(tank_ids)
    return bool(tset & HSFO_TANKS) and bool(tset & LSFO_TANKS)


def canonical_inspector(raw_inspector: str | None) -> str | None:
    """Map Kinder Morgan portal inspection company strings to Scylla's canonical INSPECTORS values."""
    if not raw_inspector:
        return None
    u = raw_inspector.strip().upper()
    if not u or u in ("NONE", "N/A", "TBD", "TBN"):
        return None
    if "AMSPEC" in u:
        return "AMSPEC"
    if "CAMIN" in u:
        return "CAMIN"
    if "INTERTEK" in u:
        return "INTERTEK"
    if "NMK" in u:
        return "NMK"
    if "INSPECTORATE" in u or "BUREAU VERITAS" in u or "BV" == u:
        return "INSPECTORATE"
    if "SGS" in u:
        return "SGS"
    return u.split(",")[0].split()[0]


def map_dock_corridor(
    section_dock: str | None,
    dock_code: str | None,
    tank_ids: list[str],
    bbls: float | None,
) -> str:
    """Most likely line (`corridor_id`) for a Dock Scheduler row.

    The portal's "BARGE DOCK 1A / 1B" heading is where the barge lay (berth A or B at Barge Dock 1), not which pipe
    was used. So the dock comes from the heading and the line from the cargo: an LSFO parcel goes down the
    LSFO-only line (1A at Barge Dock 1, 3A at Barge Dock 3), anything with high-sulphur in it goes down the
    general-service line (1B / 3B). Barge Dock 2 has no LSFO-only line.
    """
    dock_id, _berth = topo.dock_and_berth(section_dock, dock_code)
    tset = set(tank_ids)
    high_sulfur = bool(tset & HSFO_TANKS)
    if dock_id == "BD1":
        return "BD1B" if high_sulfur else "BD1A"
    if dock_id == "BD2":
        return "BD2A"
    if dock_id == "BD3":
        return "BD3B" if high_sulfur else "BD3A"
    if dock_id == "SD2":
        return "SD2A_MAIN"
    if dock_id == "SD1":
        vol = float(bbls or 0.0)
        if tset and tset <= LSFO_TANKS:
            if "200-3" not in tset or vol <= 60_000.0:
                return "SD12_SEG"
        return "SD1B_MAIN"
    return "BD1B" if high_sulfur else "BD1A"


def _infer_section_from_dock_code(dock_code: str) -> str:
    dcode = dock_code.strip().upper()
    if dcode in ("BARDCK1B", "BARGEDOCK1B"):
        return "BARGE DOCK 1B"
    if dcode in ("BARGEDOCK1", "BARGEDOCK1A", "BARDCK1A"):
        return "BARGE DOCK 1A"
    if dcode in ("BARDCK2B", "BARGEDOCK2B"):
        return "BARGE DOCK 2B"
    if dcode in ("BARGEDOCK2", "BARGEDOCK2A", "BARDCK2A"):
        return "BARGE DOCK 2A"
    if dcode in ("BARDCK3B", "BARGEDOCK3B"):
        return "BARGE DOCK 3B"
    if dcode in ("BARGEDOCK3", "BARGEDOCK3A", "BARDCK3A"):
        return "BARGE DOCK 3A"
    if dcode.startswith("SHIPDOCK2"):
        return "SHIP DOCK 2"
    if dcode.startswith("SHIPDOCK1"):
        return "SHIP DOCK 1"
    return dcode or "BOSTCO UNDETERMINED"


def is_bostco_dock_scheduler_text(text: str | None) -> bool:
    """Detect whether pasted text comes from Kinder Morgan's BOSTCO Historical Dock Scheduler portal."""
    if not text or not isinstance(text, str):
        return False
    clean = text.lstrip("\ufeff").strip()
    if not clean or "\t" not in clean:
        return False
    low = clean.lower()
    if "historical dock scheduler" in low:
        return True
    if "barge/ship" in low and "load / disc" in low and ("dock date/time" in low or "ready in all respects" in low):
        return True
    for raw_line in clean.splitlines():
        if "\t" not in raw_line:
            continue
        cols = raw_line.split("\t")
        if len(cols) >= 13:
            dcode = cols[2].strip().upper()
            ldir = cols[4].strip().lower()
            if dcode in KNOWN_DOCK_CODES and ldir in ("load", "discharge", "disc"):
                return True
    return False


def _compute_row_hash(
    section_dock: str,
    dock_code: str,
    customer: str,
    vessel_name: str,
    direction: str,
    tender_nbr: str | None,
    ready_at: str | None,
    nor_at: str | None,
    docked_at: str | None,
    start_at: str | None,
    tank_ids: list[str],
    bbls: float | None,
) -> str:
    """Deterministic identity key so re-pasting overlapping ranges or status updates never duplicates a dock visit."""
    v_norm = re.sub(r"[^A-Z0-9]", "", vessel_name.upper())
    c_norm = re.sub(r"[^A-Z0-9]", "", customer.upper())
    t_clean = (tender_nbr or "").strip().upper()
    if t_clean and t_clean.isdigit():
        visit_anchor = f"TENDER:{t_clean}"
    else:
        ts_anchor = ready_at or nor_at or docked_at or start_at or ""
        tanks_key = ",".join(sorted(tank_ids))
        visit_anchor = f"TS:{ts_anchor}|TANKS:{tanks_key}|BBL:{int(round(bbls or 0))}"
    payload = "|".join([
        section_dock.strip().upper(),
        dock_code.strip().upper(),
        c_norm,
        v_norm,
        direction.strip().upper(),
        visit_anchor,
    ])
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


def parse_bostco_dock_scheduler(text: str | None) -> list[dict[str, Any]]:
    """Parse raw copy-pasted BOSTCO Historical Dock Scheduler text into normalized entry dicts."""
    if not text:
        return []

    lines = text.lstrip("\ufeff").splitlines()
    filter_from: str | None = None
    filter_to: str | None = None
    expect_filter: str | None = None
    current_section: str | None = None
    entries: list[dict[str, Any]] = []

    for raw_line in lines:
        stripped = raw_line.strip()
        if not stripped:
            continue

        if "\t" not in raw_line:
            upper = stripped.upper()
            if upper == "FROM":
                expect_filter = "from"
                continue
            if upper == "TO":
                expect_filter = "to"
                continue
            if _STANDALONE_DATE_RE.match(stripped) and expect_filter:
                parsed_d = _parse_filter_date(stripped)
                if expect_filter == "from":
                    filter_from = parsed_d
                elif expect_filter == "to":
                    filter_to = parsed_d
                expect_filter = None
                continue
            expect_filter = None

            if "HAS NOTHING SCHEDULED" in upper:
                current_section = None
                continue
            sec_match = _SECTION_RE.match(stripped)
            if sec_match:
                current_section = re.sub(r"\s+", " ", sec_match.group(1).strip().upper())
            continue

        cols = [c.strip() for c in raw_line.split("\t")]
        if len(cols) < 7:
            continue
        if cols[0].lower() == "customer" and "barge/ship" in cols[1].lower():
            continue

        # Pad missing trailing empty cells (e.g. final line copied without trailing tab on Agent col 26)
        if len(cols) < 27:
            cols.extend([""] * (27 - len(cols)))

        customer = cols[0]
        vessel_name = re.sub(r"\s+", " ", cols[1]).strip()
        dock_code = cols[2].upper()
        status = cols[3].upper()
        dir_raw = cols[4].strip()
        if not vessel_name or not dock_code:
            continue

        dir_low = dir_raw.lower()
        if dir_low.startswith("disc"):
            direction = "Discharge"
        elif dir_low.startswith("load"):
            direction = "Load"
        else:
            direction = dir_raw.title()

        section_dock = current_section or _infer_section_from_dock_code(dock_code)
        movement_type = (
            "VESSEL"
            if ("SHIP DOCK" in section_dock or dock_code.startswith("SHIPDOCK"))
            else "BARGE"
        )

        tanks_raw = cols[5]
        tank_ids = parse_tank_ids(tanks_raw)
        multi_grade = is_multi_grade_tanks(tank_ids)
        bbls = _parse_float(cols[6])
        corridor_id = map_dock_corridor(section_dock, dock_code, tank_ids, bbls)

        ready_at = norm_dock_iso(cols[7])
        tender_nbr = cols[8] or None

        # Kinder Morgan HTML-table copy-paste quirk: col[9] ('Fleeted By') frequently carries the
        # Fleeted timestamp while col[10] ('Fleeted Date/Time') is empty. Handle both cleanly.
        col9_iso = norm_dock_iso(cols[9])
        col10_iso = norm_dock_iso(cols[10])
        if col9_iso and not col10_iso:
            fleeted_by = None
            fleeted_at = col9_iso
        else:
            fleeted_by = (cols[9] or None) if not col9_iso else None
            fleeted_at = col10_iso or col9_iso

        call_dock_at = norm_dock_iso(cols[11])
        docked_at = norm_dock_iso(cols[12])
        inspector_raw = cols[13] or None
        inspector = canonical_inspector(inspector_raw)
        inspector_call_at = norm_dock_iso(cols[14])
        inspector_arrived_at = norm_dock_iso(cols[15])
        inspector_approved_at = norm_dock_iso(cols[16])
        hose_on_at = norm_dock_iso(cols[17])
        start_at = norm_dock_iso(cols[18])
        finish_at = norm_dock_iso(cols[19])
        hose_off_at = norm_dock_iso(cols[20])
        est_hours = _parse_float(cols[21])
        actual_hours_portal = _parse_float(cols[22])
        comments = cols[23] or None
        pmw_expiration_at = norm_dock_iso(cols[24])
        nor_at = norm_dock_iso(cols[25])
        agent = cols[26] or None

        # Compute operational durations
        dt_ready_ref = parse_dock_dt(ready_at or nor_at)
        dt_docked = parse_dock_dt(docked_at)
        dt_start = parse_dock_dt(start_at)
        dt_finish = parse_dock_dt(finish_at)
        dt_hose_off = parse_dock_dt(hose_off_at)

        berth_wait_hrs: float | None = None
        if dt_docked and dt_ready_ref:
            bw = (dt_docked - dt_ready_ref).total_seconds() / 3600.0
            if bw >= 0:
                berth_wait_hrs = round(bw, 2)

        pre_pump_hrs: float | None = None
        if dt_start and dt_docked:
            pp = (dt_start - dt_docked).total_seconds() / 3600.0
            if pp >= 0:
                pre_pump_hrs = round(pp, 2)

        finish_missing = False
        active_pump_hrs: float | None = None
        if dt_start and dt_finish and dt_finish > dt_start:
            active_pump_hrs = round((dt_finish - dt_start).total_seconds() / 3600.0, 2)
        elif dt_start and (dt_finish is None or dt_finish <= dt_start):
            finish_missing = True
            if dt_hose_off and dt_hose_off > dt_start:
                active_pump_hrs = round((dt_hose_off - dt_start).total_seconds() / 3600.0, 2)

        dock_occupancy_hrs: float | None = None
        if dt_hose_off and dt_docked:
            do = (dt_hose_off - dt_docked).total_seconds() / 3600.0
            if do >= 0:
                dock_occupancy_hrs = round(do, 2)

        achieved_rate_bbl_hr: float | None = None
        if bbls and bbls > 0 and active_pump_hrs is not None and active_pump_hrs > 0.25:
            achieved_rate_bbl_hr = round(bbls / active_pump_hrs, 1)

        row_hash = _compute_row_hash(
            section_dock=section_dock,
            dock_code=dock_code,
            customer=customer,
            vessel_name=vessel_name,
            direction=direction,
            tender_nbr=tender_nbr,
            ready_at=ready_at,
            nor_at=nor_at,
            docked_at=docked_at,
            start_at=start_at,
            tank_ids=tank_ids,
            bbls=bbls,
        )

        entries.append({
            "row_hash": row_hash,
            "section_dock": section_dock,
            "dock_code": dock_code,
            "corridor_id": corridor_id,
            "customer": customer,
            "vessel_name": vessel_name,
            "movement_type": movement_type,
            "status": status,
            "direction": direction,
            "tanks_raw": tanks_raw,
            "tank_ids": tank_ids,
            "multi_grade": multi_grade,
            "bbls": bbls,
            "tender_nbr": tender_nbr,
            "fleeted_by": fleeted_by,
            "fleeted_at": fleeted_at,
            "ready_at": ready_at,
            "call_dock_at": call_dock_at,
            "docked_at": docked_at,
            "inspector_raw": inspector_raw,
            "inspector": inspector,
            "inspector_call_at": inspector_call_at,
            "inspector_arrived_at": inspector_arrived_at,
            "inspector_approved_at": inspector_approved_at,
            "hose_on_at": hose_on_at,
            "start_at": start_at,
            "finish_at": finish_at,
            "hose_off_at": hose_off_at,
            "finish_missing": finish_missing,
            "est_hours": est_hours,
            "actual_hours_portal": actual_hours_portal,
            "comments": comments,
            "pmw_expiration_at": pmw_expiration_at,
            "nor_at": nor_at,
            "agent": agent,
            "berth_wait_hrs": berth_wait_hrs,
            "pre_pump_hrs": pre_pump_hrs,
            "active_pump_hrs": active_pump_hrs,
            "dock_occupancy_hrs": dock_occupancy_hrs,
            "achieved_rate_bbl_hr": achieved_rate_bbl_hr,
            "filter_from": filter_from,
            "filter_to": filter_to,
        })

    return entries


# --------------------------------------------------------------------------- Vessel / Barge Token Normalization & Matching

_CARRIER_ALIASES = {
    "K": "KIRBY",
    "KIRBY": "KIRBY",
    "MMLP": "MMLP",
    "MMPLP": "MMLP",
    "MM": "MM",
    "WEB": "WEB",
    "GM": "GM",
    "EMS": "EMS",
    "BUFFALO": "BUFFALO",
    "BUFF": "BUFFALO",
    "CBC": "CBC",
    "MAP": "MAP",
    "MPC": "MPC",
    "GONSULIN": "GONSULIN",
    "GONSOULIN": "GONSULIN",
    "HTCO": "HTCO",
    "BL": "BL",
    "ART": "ART",
    "INGRAM": "INGRAM",
    "FMT": "FMT",
}

_SHIP_STOPWORDS = frozenset({
    "MT", "MV", "SS", "TBN", "TBD", "BUY", "SELL", "LOAD", "LOADING",
    "DISCHARGE", "BARGE", "VESSEL", "ATB", "W", "WITH", "AND",
})


def normalize_vessel_signature(raw: str | None) -> dict[str, Any]:
    """Extract normalized barge (carrier, hull) pairs, bare hull numbers, and ship name tokens."""
    if not raw:
        return {"pairs": set(), "hulls": set(), "ship_compact": "", "ship_words": []}

    s = raw.upper()
    # Drop tugboat prefix before 'w/' (e.g. 'MISS ALLIE w/ GM3007 & GM1015', 'Roger Adams w/ WEB 241-258')
    if re.search(r"\bW/\s*", s):
        s = re.split(r"\bW/\s*", s, maxsplit=1)[1]

    # Separate concatenated prefix+hull tokens like 'GM3007' -> 'GM 3007' and 'MM-40' -> 'MM 40'
    s = re.sub(r"\b([A-Z]{1,8})-(\d{2,5}[A-Z]?)\b", r"\1 \2", s)
    s = re.sub(r"\b([A-Z]{1,8})(\d{2,5}[A-Z]?)\b", r"\1 \2", s)

    pairs: set[tuple[str, str]] = set()
    hulls: set[str] = set()
    last_carrier: str | None = None

    tokens = re.findall(r"[A-Z]+|\d+[A-Z]?", s)
    idx = 0
    while idx < len(tokens):
        tok = tokens[idx]
        if tok.isalpha():
            alias = _CARRIER_ALIASES.get(tok)
            if alias:
                last_carrier = alias
            idx += 1
            continue
        # Numeric or numeric+single-suffix token (e.g. '29701B' -> '29701')
        m_num = re.match(r"^(\d{2,5})[A-Z]?$", tok)
        if m_num:
            hull = m_num.group(1)
            hulls.add(hull)
            if last_carrier:
                pairs.add((last_carrier, hull))
        idx += 1

    # Clean ship name (strip MT / M/T / BUY/SELL etc.)
    ship_clean = re.sub(r"\bM/?[TV]\b", " ", raw.upper())
    ship_words = [
        w for w in re.findall(r"[A-Z0-9]+", ship_clean)
        if w not in _SHIP_STOPWORDS and not w.isdigit()
    ]
    ship_compact = "".join(ship_words)

    return {
        "pairs": pairs,
        "hulls": hulls,
        "ship_compact": ship_compact,
        "ship_words": ship_words,
    }


def _vessel_match_score(entry: dict[str, Any], m: dict[str, Any], unit_names: list[str]) -> tuple[float, str | None]:
    """Return (name_score, reason) comparing a dock log entry's vessel/barge against a movement & its delivery_units.
    Returns (0.0, None) when the vessel/barge identity does not plausibly match."""
    sig_dock = normalize_vessel_signature(entry["vessel_name"])
    candidates_raw = [m.get("transport") or "", *unit_names]
    candidates_raw = [c for c in candidates_raw if c and c.strip() and c.strip().upper() not in ("TBN", "TBD")]

    if entry["movement_type"] == "BARGE" and sig_dock["hulls"]:
        best_score = 0.0
        best_reason: str | None = None
        if candidates_raw:
            combined_sig = normalize_vessel_signature(" / ".join(candidates_raw))
            for sig_cand in [combined_sig, *(normalize_vessel_signature(c) for c in candidates_raw)]:
                if not sig_cand["hulls"]:
                    continue
                pair_overlap = sig_dock["pairs"] & sig_cand["pairs"]
                hull_overlap = sig_dock["hulls"] & sig_cand["hulls"]
                if pair_overlap:
                    coverage = len(pair_overlap) / len(sig_dock["pairs"])
                    sc = 45.0 + 15.0 * coverage
                    lbl = ", ".join(f"{c} {h}" for c, h in sorted(pair_overlap))
                    if sc > best_score:
                        best_score = sc
                        best_reason = f"barge match ({lbl})"
                elif hull_overlap and (len(hull_overlap) >= 2 or len(sig_dock["hulls"]) == 1):
                    coverage = len(hull_overlap) / len(sig_dock["hulls"])
                    if coverage >= 1.0:
                        sc = 42.0
                        lbl = "/".join(sorted(hull_overlap))
                        if sc > best_score:
                            best_score = sc
                            best_reason = f"hull match ({lbl})"
        if best_score == 0.0 and not candidates_raw and m.get("description") and sig_dock["pairs"]:
            desc_clean = re.sub(r"\b\d{2,3}-\d{1,2}\b", " ", str(m["description"]))
            desc_clean = re.sub(r"(?i)\b\d+(?:\.\d+)?\s*(?:kb|kt|mt|bbls?|cars?)\b", " ", desc_clean)
            sig_desc = normalize_vessel_signature(desc_clean)
            pair_overlap = sig_dock["pairs"] & sig_desc["pairs"]
            if pair_overlap:
                lbl = ", ".join(f"{c} {h}" for c, h in sorted(pair_overlap))
                return 42.0, f"barge in description ({lbl})"
        return best_score, best_reason

    # Ship / named vessel matching
    target = sig_dock["ship_compact"]
    if not target:
        return 0.0, None

    best_score = 0.0
    best_reason = None
    for raw_c in candidates_raw:
        sig_c = normalize_vessel_signature(raw_c)
        cand = sig_c["ship_compact"]
        if not cand:
            continue
        if cand == target:
            return 60.0, f"vessel exact ({entry['vessel_name']})"
        if len(target) >= 4 and (target in cand or cand in target):
            sc = 52.0
            if sc > best_score:
                best_score = sc
                best_reason = f"vessel token ({raw_c.strip()})"
        elif len(target) >= 6 and len(cand) >= 6:
            ratio = SequenceMatcher(None, target, cand).ratio()
            if ratio >= 0.84:
                sc = round(40.0 + ratio * 15.0, 1)
                if sc > best_score:
                    best_score = sc
                    best_reason = f"vessel fuzzy ({raw_c.strip()} ~ {entry['vessel_name']})"

    if best_score == 0.0 and not candidates_raw and m.get("description") and sig_dock["ship_words"]:
        pattern = r"\b" + r"\s*".join(re.escape(w) for w in sig_dock["ship_words"]) + r"\b"
        if len(target) >= 4 and re.search(pattern, str(m["description"]).upper()):
            return 45.0, f"vessel in description ({entry['vessel_name']})"

    return best_score, best_reason


def _entry_ref_dates(entry: dict[str, Any]) -> list[date]:
    out: list[date] = []
    for k in ("docked_at", "start_at", "ready_at", "nor_at", "finish_at", "hose_off_at"):
        dt = parse_dock_dt(entry.get(k))
        if dt:
            d = dt.date()
            if d not in out:
                out.append(d)
    return out


def _min_day_delta(entry: dict[str, Any], m: dict[str, Any]) -> int | None:
    ref_days = _entry_ref_dates(entry)
    if not ref_days:
        return None
    move_days: list[date] = []
    for k in ("move_date", "window_start", "window_end"):
        val = m.get(k)
        if val:
            try:
                move_days.append(date.fromisoformat(str(val)[:10]))
            except ValueError:
                pass
    if not move_days:
        return None
    # Primary check: move_date within ±7 days of docked_at / start_at / ready_at / nor_at
    primary_day = date.fromisoformat(str(m["move_date"])[:10])
    primary_refs = [
        parse_dock_dt(entry.get(k)).date()
        for k in ("docked_at", "start_at", "ready_at", "nor_at")
        if parse_dock_dt(entry.get(k))
    ] or ref_days
    return min(abs((primary_day - rd).days) for rd in primary_refs)


def score_movement_candidates(
    conn: sqlite3.Connection,
    entry: dict[str, Any],
    max_days: int = 7,
    limit: int = 3,
) -> list[dict[str, Any]]:
    """Score BOSTCO Scylla movements against a parsed Dock Scheduler entry."""
    moves = [
        m for m in (
            dict(r)
            for r in conn.execute(
                "SELECT * FROM movements WHERE UPPER(location) LIKE '%BOSTCO%' ORDER BY move_date, id"
            ).fetchall()
        )
        if has_location(m, "BOSTCO")
    ]
    if not moves:
        return []

    legs_by_mid: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for r in conn.execute("SELECT * FROM tank_legs").fetchall():
        legs_by_mid[r["movement_id"]].append(dict(r))

    deals_by_mid: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for r in conn.execute("SELECT * FROM deal_legs").fetchall():
        deals_by_mid[r["movement_id"]].append(dict(r))

    units_by_mid: dict[int, list[str]] = defaultdict(list)
    try:
        for r in conn.execute("SELECT movement_id, name FROM delivery_units").fetchall():
            if r["name"]:
                units_by_mid[r["movement_id"]].append(r["name"])
    except sqlite3.OperationalError:
        pass

    dock_tanks = set(entry.get("tank_ids") or [])
    dock_bbl = float(entry.get("bbls") or 0.0)
    is_discharge = (entry.get("direction") or "").lower() == "discharge"

    scored: list[tuple[float, dict[str, Any]]] = []
    for m in moves:
        mid = m["id"]
        if (m.get("movement_type") or "").upper() != entry["movement_type"]:
            continue

        day_delta = _min_day_delta(entry, m)
        if day_delta is None or day_delta > max_days:
            continue

        name_score, name_reason = _vessel_match_score(entry, m, units_by_mid.get(mid, []))
        if name_score <= 0 or not name_reason:
            continue

        score = name_score + max(0.0, 21.0 - day_delta * 3.0)
        reasons = [name_reason, f"{day_delta}d delta"]

        m_legs = legs_by_mid.get(mid, [])
        m_deals = deals_by_mid.get(mid, [])
        m_tanks = {l["tank_id"] for l in m_legs if l.get("tank_id")}

        # Tank overlap & flow direction check
        if m_legs:
            net_leg = sum(
                float(l["actual_bbl"] if l.get("actual_bbl") is not None else (l.get("bol_bbl") or l.get("planned_bbl") or 0.0))
                for l in m_legs
            )
            gross_leg = sum(
                abs(float(l["actual_bbl"] if l.get("actual_bbl") is not None else (l.get("bol_bbl") or l.get("planned_bbl") or 0.0)))
                for l in m_legs
            )
            dir_ok = (is_discharge and net_leg > 0) or ((not is_discharge) and net_leg < 0)
            if dir_ok:
                score += 12.0
                reasons.append(entry["direction"].lower())
            elif net_leg != 0:
                score -= 25.0

            overlap_tanks = dock_tanks & m_tanks
            if overlap_tanks:
                score += 20.0 + 5.0 * (len(overlap_tanks) / max(len(dock_tanks), 1))
                reasons.append(f"tanks {','.join(sorted(overlap_tanks))}")
            elif dock_tanks and m_tanks:
                score -= 12.0

            ref_vol = gross_leg
        else:
            # Fallback to deal legs when shore tank_legs are not populated (e.g. direct/back-to-back parcel)
            target_side = "BUY" if is_discharge else "SELL"
            side_deals = [d for d in m_deals if d.get("side") == target_side and d.get("contract_qty")]
            if side_deals:
                score += 4.0
            ref_vol = sum(
                abs(contract_bbl(d["contract_qty"], d.get("contract_unit"), d.get("grade"), d.get("est_bbl_per_unit")))
                for d in side_deals
            )

        if dock_bbl > 0 and ref_vol > 0:
            rel_err = abs(dock_bbl - ref_vol) / max(dock_bbl, ref_vol)
            if rel_err <= 0.15:
                score += 12.0
                reasons.append(f"vol ~{round(ref_vol / 1000.0, 1)}kb")
            elif rel_err <= 0.35:
                score += 5.0
            elif rel_err >= 0.75:
                score -= 18.0

        if score >= 50.0:
            confidence = "high" if score >= 75.0 else "medium"
            scored.append((score, {
                "movement_id": mid,
                "move_code": m["move_code"],
                "move_date": m["move_date"],
                "confidence": confidence,
                "score": round(score, 1),
                "reason": ", ".join(reasons),
            }))

    scored.sort(key=lambda x: x[0], reverse=True)
    return [item for _, item in scored[:limit]]


# --------------------------------------------------------------------------- SQLite Persistence, Movement Sync & Rollup

def ensure_dock_log_table(conn: sqlite3.Connection) -> None:
    """Create missing tables/columns without implicitly committing the enclosing import transaction."""
    for sql in DOCK_LOG_TABLE_SQL.split(";"):
        if sql.strip():
            conn.execute(sql)
    has_movements = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'movements'"
    ).fetchone()
    if has_movements:
        mv_cols = {r[1] for r in conn.execute("PRAGMA table_info(movements)").fetchall()}
        for col, kind in (
            ("departed_at", "TEXT"),
            ("hose_off_at", "TEXT"),
            ("vessel_loa_ft", "REAL"),
            ("vessel_beam_ft", "REAL"),
            ("vessel_rate_cap_bph", "REAL"),
        ):
            if col not in mv_cols:
                conn.execute(f"ALTER TABLE movements ADD COLUMN {col} {kind}")


def dock_observations(entry, movement):
    """The portal proves the berth, not the pipe, cast-off or shore clearance."""
    dock, _ = topo.dock_and_berth(entry["section_dock"], entry["dock_code"])
    line = entry["corridor_id"]
    return {
        "corridor_id": line if line in BOSTCO_CORRIDOR_IDS and not topo.line_serves_dock(
            movement.get("corridor_id"), dock) else None,
        "multi_grade": 1 if entry["multi_grade"] else None,
        "inspector": entry["inspector"], "tendered_at": entry["ready_at"] or entry["nor_at"],
        "terminal_cleared_at": entry["call_dock_at"], "berthed_at": entry["docked_at"],
        "commenced_at": entry["start_at"], "completed_at": None if entry["finish_missing"] else entry["finish_at"],
        "hose_off_at": entry["hose_off_at"],
    }


def dock_ref(dl_id, entry, m=None):
    return ir.source("dock", dl_id, f"{entry['vessel_name']} · {entry['section_dock']} · "
                     f"{entry['docked_at'] or entry['ready_at'] or 'date unknown'}", m)


_PERSISTED_ENTRY_FIELDS = (
    "section_dock", "dock_code", "corridor_id", "customer", "vessel_name",
    "movement_type", "status", "direction", "tanks_raw", "tank_ids_json",
    "multi_grade", "bbls", "tender_nbr", "fleeted_by", "fleeted_at",
    "ready_at", "call_dock_at", "docked_at", "inspector_raw", "inspector",
    "inspector_call_at", "inspector_arrived_at", "inspector_approved_at",
    "hose_on_at", "start_at", "finish_at", "hose_off_at", "finish_missing",
    "est_hours", "actual_hours_portal", "comments", "pmw_expiration_at",
    "nor_at", "agent", "berth_wait_hrs", "pre_pump_hrs", "active_pump_hrs",
    "dock_occupancy_hrs", "achieved_rate_bbl_hr", "filter_from", "filter_to",
)


def _db_payload_from_entry(entry: dict[str, Any]) -> dict[str, Any]:
    return {
        "section_dock": entry["section_dock"],
        "dock_code": entry["dock_code"],
        "corridor_id": entry["corridor_id"],
        "customer": entry.get("customer") or "",
        "vessel_name": entry["vessel_name"],
        "movement_type": entry["movement_type"],
        "status": entry.get("status") or "",
        "direction": entry.get("direction") or "",
        "tanks_raw": entry.get("tanks_raw") or "",
        "tank_ids_json": json.dumps(entry.get("tank_ids") or []),
        "multi_grade": 1 if entry.get("multi_grade") else 0,
        "bbls": entry.get("bbls"),
        "tender_nbr": entry.get("tender_nbr"),
        "fleeted_by": entry.get("fleeted_by"),
        "fleeted_at": entry.get("fleeted_at"),
        "ready_at": entry.get("ready_at"),
        "call_dock_at": entry.get("call_dock_at"),
        "docked_at": entry.get("docked_at"),
        "inspector_raw": entry.get("inspector_raw"),
        "inspector": entry.get("inspector"),
        "inspector_call_at": entry.get("inspector_call_at"),
        "inspector_arrived_at": entry.get("inspector_arrived_at"),
        "inspector_approved_at": entry.get("inspector_approved_at"),
        "hose_on_at": entry.get("hose_on_at"),
        "start_at": entry.get("start_at"),
        "finish_at": entry.get("finish_at"),
        "hose_off_at": entry.get("hose_off_at"),
        "finish_missing": 1 if entry.get("finish_missing") else 0,
        "est_hours": entry.get("est_hours"),
        "actual_hours_portal": entry.get("actual_hours_portal"),
        "comments": entry.get("comments"),
        "pmw_expiration_at": entry.get("pmw_expiration_at"),
        "nor_at": entry.get("nor_at"),
        "agent": entry.get("agent"),
        "berth_wait_hrs": entry.get("berth_wait_hrs"),
        "pre_pump_hrs": entry.get("pre_pump_hrs"),
        "active_pump_hrs": entry.get("active_pump_hrs"),
        "dock_occupancy_hrs": entry.get("dock_occupancy_hrs"),
        "achieved_rate_bbl_hr": entry.get("achieved_rate_bbl_hr"),
        "filter_from": entry.get("filter_from"),
        "filter_to": entry.get("filter_to"),
    }


# Compare core operational fields (excluding filter_from/filter_to so overlapping portal date filters skip cleanly).
_DIFF_FIELDS = tuple(f for f in _PERSISTED_ENTRY_FIELDS if f not in ("filter_from", "filter_to"))


def import_dock_scheduler_text(
    conn: sqlite3.Connection,
    raw_text: str,
    auto_link: bool = True,
    apply_to_movements: bool = True,
) -> dict[str, Any]:
    """Idempotently parse & persist BOSTCO Historical Dock Scheduler text, auto-match Scylla movements,
    and optionally backfill/sync berth corridors, multi-grade flags, inspectors, and operational milestones."""
    ensure_dock_log_table(conn)
    parsed = parse_bostco_dock_scheduler(raw_text)

    inserted = 0
    updated = 0
    skipped = 0
    row_ids_and_entries: list[tuple[int, dict[str, Any]]] = []

    for entry in parsed:
        rhash = entry["row_hash"]
        payload = _db_payload_from_entry(entry)
        existing = conn.execute(
            "SELECT * FROM bostco_dock_logs WHERE row_hash = ?",
            (rhash,),
        ).fetchone()

        if existing is None:
            cols_sql = ", ".join(["row_hash", *_PERSISTED_ENTRY_FIELDS])
            placeholders = ", ".join(["?"] * (1 + len(_PERSISTED_ENTRY_FIELDS)))
            cur = conn.execute(
                f"INSERT INTO bostco_dock_logs ({cols_sql}) VALUES ({placeholders})",
                (rhash, *(payload[k] for k in _PERSISTED_ENTRY_FIELDS)),
            )
            dl_id = int(cur.lastrowid)
            inserted += 1
        else:
            ex_dict = dict(existing)
            dl_id = int(ex_dict["id"])
            changed = any(ex_dict.get(k) != payload[k] for k in _DIFF_FIELDS)
            if changed:
                set_sql = ", ".join(
                    [*(f"{k} = ?" for k in _PERSISTED_ENTRY_FIELDS), "updated_at = strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime')"]
                )
                conn.execute(
                    f"UPDATE bostco_dock_logs SET {set_sql} WHERE id = ?",
                    (*(payload[k] for k in _PERSISTED_ENTRY_FIELDS), dl_id),
                )
                updated += 1
            else:
                skipped += 1

        row_ids_and_entries.append((dl_id, entry))

    has_movements = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'movements'"
    ).fetchone() is not None

    integration = ir.result()
    matches_out: list[dict[str, Any]] = []
    unmatched_out: list[dict[str, Any]] = []
    movements_updated = 0

    new_ids = set()
    if has_movements and row_ids_and_entries:
        # Respect already-linked movements in DB and greedily assign highest-confidence matches 1-to-1
        batch_dl_ids = {dl_id for dl_id, _ in row_ids_and_entries}
        used_mids: set[int] = {
            int(r["movement_id"])
            for r in conn.execute(
                "SELECT id, movement_id FROM bostco_dock_logs WHERE movement_id IS NOT NULL"
            ).fetchall()
            if int(r["id"]) not in batch_dl_ids
        }

        existing_links = {
            int(r["id"]): dict(r)
            for r in conn.execute(
                "SELECT id, movement_id, match_confidence, match_score, match_reason FROM bostco_dock_logs"
            ).fetchall()
        }

        # Pre-score unlinked entries in this batch and assign highest score first to avoid collisions
        pending_proposals: list[tuple[float, int, dict[str, Any], dict[str, Any]]] = []
        pre_linked: list[tuple[int, dict[str, Any], dict[str, Any]]] = []

        for dl_id, entry in dict(row_ids_and_entries).items():
            ex_link = existing_links.get(dl_id) or {}
            cur_mid = ex_link.get("movement_id")
            if cur_mid is not None:
                mv_row = conn.execute(
                    "SELECT id, move_code, move_date FROM movements WHERE id = ?",
                    (cur_mid,),
                ).fetchone()
                if mv_row:
                    used_mids.add(int(cur_mid))
                    pre_linked.append((dl_id, entry, {
                        "movement_id": int(cur_mid),
                        "move_code": mv_row["move_code"],
                        "move_date": mv_row["move_date"],
                        "confidence": ex_link.get("match_confidence") or "high",
                        "score": ex_link.get("match_score") or 100.0,
                        "reason": ex_link.get("match_reason") or "existing link",
                    }))
                    continue

            cands = score_movement_candidates(conn, entry, max_days=7, limit=5)
            if cands and auto_link and ex_link.get("match_confidence") != "manual-unlinked":
                pending_proposals.append((cands[0]["score"], dl_id, entry, {"candidates": cands}))
            else:
                unmatched_out.append({
                    **dock_ref(dl_id, entry), "candidates": cands,
                    "dock_log_id": dl_id,
                    "vessel_name": entry["vessel_name"],
                    "dock_code": entry["dock_code"],
                    "docked_at": entry.get("docked_at"),
                })

        pending_proposals.sort(key=lambda x: x[0], reverse=True)
        newly_linked: list[tuple[int, dict[str, Any], dict[str, Any]]] = []
        for score, dl_id, entry, bundle in pending_proposals:
            candidates = bundle["candidates"]
            chosen = candidates[0]
            close_rival = any(other_id != dl_id and other["candidates"][0]["movement_id"] == chosen["movement_id"]
                              and other_score >= score - 8 for other_score, other_id, _, other in pending_proposals)
            if (chosen["confidence"] == "high" and chosen["movement_id"] not in used_mids and not close_rival
                    and (len(candidates) == 1 or score - candidates[1]["score"] > 8)):
                used_mids.add(int(chosen["movement_id"]))
                conn.execute(
                    """UPDATE bostco_dock_logs
                       SET movement_id = ?, match_confidence = ?, match_score = ?, match_reason = ?
                       WHERE id = ?""",
                    (chosen["movement_id"], chosen["confidence"], chosen["score"], chosen["reason"], dl_id),
                )
                newly_linked.append((dl_id, entry, chosen))
                new_ids.add(dl_id)
            else:
                unmatched_out.append({
                    **dock_ref(dl_id, entry), "candidates": candidates,
                    "dock_log_id": dl_id,
                    "vessel_name": entry["vessel_name"],
                    "dock_code": entry["dock_code"],
                    "docked_at": entry.get("docked_at"),
                })

        for dl_id, entry, match_info in [*pre_linked, *newly_linked]:
            applied_fields: dict[str, Any] = {}
            m = dict(conn.execute("SELECT * FROM movements WHERE id=?", (match_info["movement_id"],)).fetchone())
            ref = dock_ref(dl_id, entry, m)
            ir.linked(conn, integration, ref, dl_id in new_ids)
            if apply_to_movements:
                fills, conflicts = ir.reconcile(conn, ref, m, dock_observations(entry, m))
                applied_fields = {i["field"]: i["incoming"] for i in fills}
                integration["changed"].extend(fills)
                integration["review"].extend(conflicts)
                if applied_fields:
                    movements_updated += 1
            matches_out.append({
                "dock_log_id": dl_id,
                "vessel_name": entry["vessel_name"],
                "section_dock": entry["section_dock"],
                "dock_code": entry["dock_code"],
                "corridor_id": entry["corridor_id"],
                "movement_id": int(match_info["movement_id"]),
                "move_code": match_info["move_code"],
                "move_date": match_info["move_date"],
                "confidence": match_info["confidence"],
                "score": match_info["score"],
                "reason": match_info["reason"],
                "applied_fields": applied_fields,
            })

    isos = [
        ts
        for e in parsed
        for ts in (e.get("docked_at"), e.get("start_at"), e.get("finish_at"), e.get("hose_off_at"))
        if ts
    ]

    integration["review"].extend(unmatched_out)
    return {
        "integration": integration,
        "rows_parsed": len(parsed),
        "rows_processed": len(parsed),
        "rows_inserted": inserted,
        "rows_updated": updated,
        "rows_skipped": skipped,
        "matched_movements": len(matches_out),
        "auto_linked": len(new_ids),
        "movements_updated": movements_updated,
        "matches": matches_out,
        "unmatched": unmatched_out,
        "date_min": min(isos) if isos else "",
        "date_max": max(isos) if isos else "",
        "filter_from": parsed[0]["filter_from"] if parsed else None,
        "filter_to": parsed[0]["filter_to"] if parsed else None,
    }


def link_dock_log(
    conn: sqlite3.Connection,
    dock_log_id: int,
    movement_id: int | None,
    apply_to_movement: bool = True,
) -> dict[str, Any]:
    """Manually link (or unlink when `movement_id=None`) a `bostco_dock_logs` row to a Scylla movement."""
    ensure_dock_log_table(conn)
    row = conn.execute("SELECT * FROM bostco_dock_logs WHERE id = ?", (dock_log_id,)).fetchone()
    if not row:
        raise ValueError(f"Dock log {dock_log_id} not found")
    entry = _hydrate_dock_row(dict(row))
    conn.execute(
        """UPDATE bostco_dock_logs
           SET movement_id = ?, match_confidence = ?, match_reason = ?,
               updated_at = strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime')
           WHERE id = ?""",
        (
            movement_id,
            "manual" if movement_id is not None else "manual-unlinked",
            "manually linked" if movement_id is not None else None,
            dock_log_id,
        ),
    )
    out = ir.result()
    if movement_id is not None:
        m = dict(conn.execute("SELECT * FROM movements WHERE id=?", (movement_id,)).fetchone())
        ref = dock_ref(dock_log_id, entry, m)
        ir.linked(conn, out, ref, row["movement_id"] != movement_id)
        if apply_to_movement:
            out["changed"], out["review"] = ir.reconcile(conn, ref, m, dock_observations(entry, m))
    return {"dock_log_id": dock_log_id, "movement_id": movement_id, "integration": out,
            "applied_fields": {i["field"]: i["incoming"] for i in out["changed"]}}


def _hydrate_dock_row(r: dict[str, Any]) -> dict[str, Any]:
    try:
        tank_ids = json.loads(r.get("tank_ids_json") or "[]")
        if not isinstance(tank_ids, list):
            tank_ids = parse_tank_ids(r.get("tanks_raw"))
    except (TypeError, ValueError):
        tank_ids = parse_tank_ids(r.get("tanks_raw"))
    out = dict(r)
    out["tank_ids"] = tank_ids
    out["multi_grade"] = bool(r.get("multi_grade"))
    out["finish_missing"] = bool(r.get("finish_missing"))
    # Dock and berth come from the portal heading; the line is worked out from dock + cargo on every read, so rows
    # imported before "1A / 1B" was understood as a berth position are shown correctly without touching stored data.
    dock_id, berth = topo.dock_and_berth(r.get("section_dock"), r.get("dock_code"))
    dock = topo.DOCKS.get(dock_id or "")
    out["dock_id"] = dock_id
    out["berth"] = berth
    out["dock_name"] = dock["name"] if dock else (r.get("section_dock") or r.get("dock_code"))
    out["corridor_id"] = map_dock_corridor(r.get("section_dock"), r.get("dock_code"), tank_ids, r.get("bbls"))
    return out


def _rate_sample(rows: list[dict[str, Any]]) -> list[float]:
    """Pumping rates worth averaging: rows with a real Finish time first, anything with a rate otherwise."""
    clean = [float(g["achieved_rate_bbl_hr"]) for g in rows
             if g.get("achieved_rate_bbl_hr") is not None and not g.get("finish_missing")]
    return clean or [float(g["achieved_rate_bbl_hr"]) for g in rows if g.get("achieved_rate_bbl_hr") is not None]


def observed_rates(entries: list[dict[str, Any]]) -> dict[tuple[str, str | None], dict[str, Any]]:
    """Average pumping rate actually achieved per dock, keyed (dock_id, direction) and (dock_id, None) for both ways.

    Shown on the dock cards of the dock log. Planning does not use these averages; it uses rate_visits().
    """
    groups: dict[tuple[str, str | None], list[dict[str, Any]]] = defaultdict(list)
    for e in entries:
        dock_id = e.get("dock_id")
        if not dock_id:
            continue
        groups[(dock_id, None)].append(e)
        direction = (e.get("direction") or "").lower()
        if direction in ("load", "discharge"):
            groups[(dock_id, direction)].append(e)
    out: dict[tuple[str, str | None], dict[str, Any]] = {}
    for key, rows in groups.items():
        sample = _rate_sample(rows)
        if sample:
            out[key] = {"n": len(sample), "rate": round(sum(sample) / len(sample), 0)}
    return out


def rate_visits(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One sample per finished visit (dock, kind of dock, direction, barrels, pumping hours) for planning rates.

    Planning picks the visits closest in size to the parcel being planned (see bostco._observed_rate), because the
    whole-visit rate depends far more on parcel size than on which dock it was.
    """
    out: list[dict[str, Any]] = []
    for e in entries:
        dock_id = e.get("dock_id")
        direction = (e.get("direction") or "").lower()
        bbls, hours = e.get("bbls"), e.get("active_pump_hrs")
        if not dock_id or direction not in ("load", "discharge") or e.get("finish_missing"):
            continue
        if not bbls or not hours or float(bbls) <= 0 or float(hours) < 0.25:
            continue
        out.append({
            "dock_id": dock_id,
            "kind": (topo.DOCKS.get(dock_id) or {}).get("kind"),
            "direction": direction,
            "bbls": float(bbls),
            "hours": float(hours),
        })
    return out


def load_for_dataset(conn: sqlite3.Connection) -> tuple[dict[int, dict[str, Any]], list[dict[str, Any]]]:
    """(latest dock-log row per linked movement, finished visits to draw planning rates from) for domain.load()."""
    try:
        rows = [
            _hydrate_dock_row(dict(r))
            for r in conn.execute(
                "SELECT * FROM bostco_dock_logs ORDER BY COALESCE(docked_at, start_at, ready_at, nor_at, fleeted_at, ''), id"
            ).fetchall()
        ]
    except sqlite3.OperationalError:
        return {}, []
    by_move = {int(r["movement_id"]): r for r in rows if r.get("movement_id") is not None}
    return by_move, rate_visits(rows)


def _mean(vals: list[float], ndigits: int = 2) -> float | None:
    return round(sum(vals) / len(vals), ndigits) if vals else None


def _sort_tank_ids(tanks: set[str] | list[str]) -> list[str]:
    rank = {tid: idx for idx, tid in enumerate(CANONICAL_TANK_ORDER)}
    return sorted(set(tanks), key=lambda t: (rank.get(t, 99), t))


def dock_logs_rollup(conn: sqlite3.Connection) -> dict[str, Any]:
    """Return enriched BOSTCO dock scheduler entries (newest first), empirical `by_dock` berth benchmarks,
    and the `tank_dock_matrix` proving physical tank <-> berth connectivity from historical operations."""
    try:
        has_table = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'bostco_dock_logs'"
        ).fetchone() is not None
    except sqlite3.OperationalError:
        has_table = False

    if not has_table:
        return {
            "entries": [],
            "by_dock": [],
            "by_dock_id": [],
            "tank_dock_matrix": {},
            "summary": {
                "total_entries": 0,
                "linked_entries": 0,
                "unlinked_entries": 0,
                "barge_entries": 0,
                "vessel_entries": 0,
                "total_bbls": 0.0,
            },
        }

    has_movements = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'movements'"
    ).fetchone() is not None

    if has_movements:
        raw_rows = [
            dict(r)
            for r in conn.execute(
                """SELECT d.*, m.move_code, m.move_date, m.transport AS move_transport, m.description AS move_description
                   FROM bostco_dock_logs d
                   LEFT JOIN movements m ON m.id = d.movement_id
                   ORDER BY COALESCE(d.docked_at, d.start_at, d.ready_at, d.nor_at, d.fleeted_at, '') DESC, d.id DESC"""
            ).fetchall()
        ]
    else:
        raw_rows = [
            dict(r)
            for r in conn.execute(
                """SELECT d.*, NULL AS move_code, NULL AS move_date, NULL AS move_transport, NULL AS move_description
                   FROM bostco_dock_logs d
                   ORDER BY COALESCE(d.docked_at, d.start_at, d.ready_at, d.nor_at, d.fleeted_at, '') DESC, d.id DESC"""
            ).fetchall()
        ]

    entries: list[dict[str, Any]] = []
    dock_groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    matrix_accum: dict[str, dict[str, dict[str, Any]]] = defaultdict(
        lambda: defaultdict(lambda: {"count": 0, "loads": 0, "discharges": 0, "total_bbls": 0.0})
    )

    for raw in raw_rows:
        item = _hydrate_dock_row(raw)
        if not item.get("move_code"):
            item["movement_id"] = None
            item["move_code"] = None
            item["move_date"] = None
            item["move_label"] = None
        else:
            lbl_tail = item.get("move_transport") or item.get("move_description") or item["vessel_name"]
            item["move_label"] = f"{item['move_code']} · {str(lbl_tail).splitlines()[0][:60]}"
        item.pop("move_transport", None)
        item.pop("move_description", None)
        entries.append(item)

        dock_groups[(item["section_dock"], item["dock_code"])].append(item)

        vol = float(item.get("bbls") or 0.0)
        is_load = (item.get("direction") or "").lower() == "load"
        is_disc = (item.get("direction") or "").lower() == "discharge"
        dcode = item["dock_code"]
        for tid in item["tank_ids"]:
            cell = matrix_accum[tid][dcode]
            cell["count"] += 1
            if is_load:
                cell["loads"] += 1
            elif is_disc:
                cell["discharges"] += 1
            cell["total_bbls"] = round(cell["total_bbls"] + vol, 1)

    by_dock: list[dict[str, Any]] = []
    sorted_keys = sorted(
        dock_groups.keys(),
        key=lambda k: (DOCK_SORT_ORDER.get(k[0], 99), k[0], k[1]),
    )
    for section_dock, dock_code in sorted_keys:
        grp = dock_groups[(section_dock, dock_code)]
        cor_counts = Counter(g["corridor_id"] for g in grp if g.get("corridor_id"))
        primary_corridor = cor_counts.most_common(1)[0][0] if cor_counts else map_dock_corridor(section_dock, dock_code, [], None)
        corridor_ids = [cid for cid, _ in cor_counts.most_common()]

        waits = [float(g["berth_wait_hrs"]) for g in grp if g.get("berth_wait_hrs") is not None]
        pre_pumps = [float(g["pre_pump_hrs"]) for g in grp if g.get("pre_pump_hrs") is not None]

        # Prefer verified Finish > Start rows for pump-hours & pumping-rate benchmarks so Start==Finish portal typos do not skew rates
        clean_pumps = [
            float(g["active_pump_hrs"])
            for g in grp
            if g.get("active_pump_hrs") is not None and not g.get("finish_missing")
        ]
        all_pumps = [float(g["active_pump_hrs"]) for g in grp if g.get("active_pump_hrs") is not None]
        pump_sample = clean_pumps if clean_pumps else all_pumps

        clean_rates = [
            float(g["achieved_rate_bbl_hr"])
            for g in grp
            if g.get("achieved_rate_bbl_hr") is not None and not g.get("finish_missing")
        ]
        all_rates = [float(g["achieved_rate_bbl_hr"]) for g in grp if g.get("achieved_rate_bbl_hr") is not None]
        rate_sample = clean_rates if clean_rates else all_rates

        occupancies = [float(g["dock_occupancy_hrs"]) for g in grp if g.get("dock_occupancy_hrs") is not None]
        tanks_served = _sort_tank_ids({tid for g in grp for tid in g["tank_ids"]})

        by_dock.append({
            "dock_code": dock_code,
            "section_dock": section_dock,
            "corridor_id": primary_corridor,
            "corridor_ids": corridor_ids,
            "count": len(grp),
            "loads": sum(1 for g in grp if (g.get("direction") or "").lower() == "load"),
            "discharges": sum(1 for g in grp if (g.get("direction") or "").lower() == "discharge"),
            "total_bbls": round(sum(float(g.get("bbls") or 0.0) for g in grp), 1),
            "avg_wait_hrs": _mean(waits, 2),
            "avg_pre_pump_hrs": _mean(pre_pumps, 2),
            "avg_pump_hrs": _mean(pump_sample, 2),
            "avg_occupancy_hrs": _mean(occupancies, 2),
            "avg_rate_bbl_hr": _mean(rate_sample, 1),
            "tanks_served": tanks_served,
        })

    # Benchmarks per physical dock (berths A and B of a barge dock together): what planning uses.
    dock_id_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for e in entries:
        if e.get("dock_id"):
            dock_id_groups[e["dock_id"]].append(e)
    rates = observed_rates(entries)
    by_dock_id: list[dict[str, Any]] = []
    for dock_id in ("BD1", "BD2", "BD3", "SD1", "SD2"):
        grp = dock_id_groups.get(dock_id)
        if not grp:
            continue
        waits = [float(g["berth_wait_hrs"]) for g in grp if g.get("berth_wait_hrs") is not None]
        clean_pumps = [float(g["active_pump_hrs"]) for g in grp
                       if g.get("active_pump_hrs") is not None and not g.get("finish_missing")]
        occupancies = [float(g["dock_occupancy_hrs"]) for g in grp if g.get("dock_occupancy_hrs") is not None]
        by_dock_id.append({
            "dock_id": dock_id,
            "dock_name": topo.DOCKS[dock_id]["name"],
            "count": len(grp),
            "loads": sum(1 for g in grp if (g.get("direction") or "").lower() == "load"),
            "discharges": sum(1 for g in grp if (g.get("direction") or "").lower() == "discharge"),
            "berths": sorted({g["berth"] for g in grp if g.get("berth")}),
            "lines": [cid for cid, _ in Counter(g["corridor_id"] for g in grp if g.get("corridor_id")).most_common()],
            "total_bbls": round(sum(float(g.get("bbls") or 0.0) for g in grp), 1),
            "avg_wait_hrs": _mean(waits, 2),
            "avg_pump_hrs": _mean(clean_pumps, 2),
            "avg_occupancy_hrs": _mean(occupancies, 2),
            "avg_rate_bbl_hr": (rates.get((dock_id, None)) or {}).get("rate"),
            "avg_load_rate_bbl_hr": (rates.get((dock_id, "load")) or {}).get("rate"),
            "avg_discharge_rate_bbl_hr": (rates.get((dock_id, "discharge")) or {}).get("rate"),
            "rate_visits": (rates.get((dock_id, None)) or {}).get("n", 0),
            "tanks_served": _sort_tank_ids({tid for g in grp for tid in g["tank_ids"]}),
        })

    tank_dock_matrix: dict[str, dict[str, dict[str, Any]]] = {
        tid: {dcode: dict(cell) for dcode, cell in sorted(matrix_accum[tid].items())}
        for tid in _sort_tank_ids(set(matrix_accum.keys()))
    }

    linked_cnt = sum(1 for e in entries if e.get("movement_id") is not None)
    return {
        "entries": entries,
        "by_dock": by_dock,
        "by_dock_id": by_dock_id,
        "tank_dock_matrix": tank_dock_matrix,
        "summary": {
            "total_entries": len(entries),
            "linked_entries": linked_cnt,
            "unlinked_entries": len(entries) - linked_cnt,
            "barge_entries": sum(1 for e in entries if e.get("movement_type") == "BARGE"),
            "vessel_entries": sum(1 for e in entries if e.get("movement_type") == "VESSEL"),
            "total_bbls": round(sum(float(e.get("bbls") or 0.0) for e in entries), 1),
        },
    }
