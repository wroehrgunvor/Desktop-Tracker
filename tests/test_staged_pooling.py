"""Unit & API integration tests for Multi-Stage, Multi-Parcel Pooling & Joint Optimization (`app/pooling.py`)."""
from __future__ import annotations

import copy
import os
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from app import api, db, pooling


def _specs(
    api_g: float,
    visc50: float,
    sulfur: float,
    flash_f: float = 185.0,
    pour_f: float = 35.0,
    alsi: float = 20.0,
):
    return [
        {"key": "api", "value": str(api_g), "unit": "°API"},
        {"key": "visc50", "value": str(visc50), "unit": "cSt"},
        {"key": "sulfur", "value": str(sulfur), "unit": "wt%"},
        {"key": "flash", "value": str(flash_f), "unit": "°F"},
        {"key": "pour", "value": str(pour_f), "unit": "°F"},
        {"key": "alsi", "value": str(alsi), "unit": "mg/kg"},
    ]


def _two_tank_plan(cutter_to_a: float = 2000.0, cutter_to_b: float = 2000.0, *, max_s: float = 0.55):
    """Legacy single-parcel 2-tank cutter routing fixture (verifies 1D draws/bypass backwards compatibility)."""
    return {
        "feeds": [
            {
                "id": "cutter",
                "label": "Low-S Cutter",
                "source_kind": "BARGE",
                "avail_bbl": 4000,
                "cost_per_bbl": 80.0,
                "allow_bypass": False,
                "solvency_role": "stabilizer",
                "specs": _specs(15.0, 20.0, 0.10),
            },
            {
                "id": "base",
                "label": "High-S Base",
                "source_kind": "VESSEL",
                "avail_bbl": 30000,
                "cost_per_bbl": 58.0,
                "allow_bypass": False,
                "solvency_role": "asphaltenic",
                "specs": _specs(15.0, 340.0, 0.60),
            },
        ],
        "pools": [
            {
                "id": "TANK-A",
                "tank_id": "TANK-A",
                "label": "Tank A",
                "opening_bbl": 5000,
                "opening_cost_per_bbl": 58.0,
                "opening_specs": _specs(15.0, 340.0, 0.60),
                "gross_safe_fill": 20000,
                "critical_heel": 2000,
                "min_circ": 4000,
                "transfer_cost_per_bbl": 0.50,
                "max_draw_bbl": 5000,
            },
            {
                "id": "TANK-B",
                "tank_id": "TANK-B",
                "label": "Tank B",
                "opening_bbl": 5000,
                "opening_cost_per_bbl": 58.0,
                "opening_specs": _specs(15.0, 340.0, 0.60),
                "gross_safe_fill": 20000,
                "critical_heel": 2000,
                "min_circ": 4000,
                "transfer_cost_per_bbl": 0.50,
                "max_draw_bbl": 15000,
            },
        ],
        "parcel": {
            "name": "Two-Tank Cutter Routing Study",
            "target_date": "2026-12-10",
            "volume_mode": "exact",
            "target_total_bbl": 20000,
            "spec_profile": "CUSTOM",
            "custom_limits": {"sulfur": {"max": max_s}, "visc50": {"max": 380}},
            "sell_price_per_bbl": 70.0,
            "model_config": {"drain_floor_mode": "critical_heel", "visc_basis": "vol"},
        },
        "flows": {
            "receipts": [
                [cutter_to_a, cutter_to_b],
                [15000 - cutter_to_a, 15000 - cutter_to_b],
            ],
            "bypass": [0, 0],
            "draws": [5000, 15000],
        },
    }


def _multi_sulfur_campaign_plan():
    """3 shore tanks (Low / Mid / High S) + 3 incoming supplies -> 3 outgoing specs (0.50% VLSFO, 1.00% S, 3.50% HSFO)."""
    return {
        "name": "Multi-Sulfur Terminal Campaign",
        "target_date": "2026-12-10",
        "location": "BOSTCO",
        "headroom_pct": 0.0,
        "model_config": {"drain_floor_mode": "critical_heel", "visc_basis": "vol"},
        "feeds": [
            {
                "id": "feed_vlsfo_cut",
                "label": "Sweet Cutter Barge (0.12% S)",
                "source_kind": "BARGE",
                "avail_bbl": 22000,
                "cost_per_bbl": 77.5,
                "allow_bypass": False,
                "solvency_role": "stabilizer",
                "specs": _specs(21.5, 22.0, 0.12, flash_f=172.0, pour_f=25.0, alsi=12.0),
            },
            {
                "id": "feed_mid_s",
                "label": "Intermediate Sweet Resid (0.85% S)",
                "source_kind": "BARGE",
                "avail_bbl": 28000,
                "cost_per_bbl": 64.0,
                "allow_bypass": False,
                "solvency_role": "neutral",
                "specs": _specs(16.0, 145.0, 0.85, flash_f=185.0, pour_f=40.0, alsi=25.0),
            },
            {
                "id": "feed_hsfo",
                "label": "Cracked HSFO Cargo (3.25% S)",
                "source_kind": "VESSEL",
                "avail_bbl": 38000,
                "cost_per_bbl": 51.0,
                "allow_bypass": False,
                "solvency_role": "asphaltenic",
                "specs": _specs(11.6, 370.0, 3.25, flash_f=198.0, pour_f=35.0, alsi=38.0),
            },
        ],
        "pools": [
            {
                "id": "TK-LOW-S",
                "tank_id": "TK-LOW-S",
                "label": "Low-S Tank",
                "opening_bbl": 12000,
                "opening_cost_per_bbl": 72.0,
                "opening_specs": _specs(18.5, 75.0, 0.35, flash_f=178.0, pour_f=35.0, alsi=18.0),
                "gross_safe_fill": 50000,
                "critical_heel": 2500,
                "min_circ": 5000,
                "transfer_cost_per_bbl": 0.20,
            },
            {
                "id": "TK-MID-S",
                "tank_id": "TK-MID-S",
                "label": "Intermediate-S Tank",
                "opening_bbl": 14000,
                "opening_cost_per_bbl": 63.0,
                "opening_specs": _specs(15.2, 195.0, 1.15, flash_f=186.0, pour_f=42.0, alsi=28.0),
                "gross_safe_fill": 55000,
                "critical_heel": 2500,
                "min_circ": 5000,
                "transfer_cost_per_bbl": 0.20,
            },
            {
                "id": "TK-HIGH-S",
                "tank_id": "TK-HIGH-S",
                "label": "High-S Tank",
                "opening_bbl": 16000,
                "opening_cost_per_bbl": 52.5,
                "opening_specs": _specs(12.0, 350.0, 2.90, flash_f=194.0, pour_f=38.0, alsi=35.0),
                "gross_safe_fill": 65000,
                "critical_heel": 3000,
                "min_circ": 6000,
                "transfer_cost_per_bbl": 0.20,
            },
        ],
        "parcels": [
            {
                "id": "parcel_vlsfo",
                "name": "VLSFO 0.50% Cargo",
                "volume_mode": "exact",
                "target_total_bbl": 30000,
                "spec_profile": "USGC_MF_05",
                "sell_price_per_bbl": 76.0,
            },
            {
                "id": "parcel_eca10",
                "name": "Utility 1.0% S Parcel",
                "volume_mode": "exact",
                "target_total_bbl": 25000,
                "spec_profile": "USGC_NO6_10",
                "sell_price_per_bbl": 68.5,
            },
            {
                "id": "parcel_hsfo",
                "name": "HSFO 3.50% Cargo",
                "volume_mode": "exact",
                "target_total_bbl": 35000,
                "spec_profile": "USGC_HSFO",
                "sell_price_per_bbl": 57.5,
            },
        ],
        # Intentionally unoptimized desk split (contaminates Low-S & Mid-S tanks with HSFO / wastes cutter)
        "flows": {
            "receipts": [
                [8000, 8000, 6000],
                [10000, 10000, 8000],
                [6000, 10000, 18000],
            ],
            "bypass": [
                [0, 0, 0],
                [0, 0, 0],
                [0, 0, 0],
            ],
            "draws": [
                [26000, 4000, 0],
                [4000, 19000, 5000],
                [0, 2000, 30000],
            ],
        },
    }


def _shore_loop_plan():
    plan = _two_tank_plan()
    plan.pop("flows")
    plan["pools"] = []
    for f in plan["feeds"]:
        f.pop("allow_bypass")
    template = plan.pop("parcel")
    plan["parcels"] = [dict(template, name=name, target_total_bbl=10000) for name in ("A", "B")]
    return plan


class StagedPoolingUnitTests(unittest.TestCase):
    def test_shared_shore_loops_still_fit_after_rounding_to_sheet_precision(self):
        plan = _shore_loop_plan()
        plan["parcels"].append(dict(plan["parcels"][0], name="C"))
        for parcel, qty in zip(plan["parcels"], [10000.06, 10000.06, 10000.08]):
            parcel["target_total_bbl"] = qty
        plan["feeds"][0]["avail_bbl"] = 3000.02
        plan["feeds"][1]["avail_bbl"] = 27000.18
        result = pooling.optimize_staged_plan(plan, objective="min_giveaway")["optimized"]
        self.assertTrue(result["feasible"], result["ledger_issues"])
        replay = pooling.evaluate_staged_plan({**plan, "flows": result["flows"]})
        self.assertEqual(replay["ledger_issues"], [])
        for feed, routes in zip(plan["feeds"], result["flows"]["bypass"]):
            self.assertAlmostEqual(sum(routes), feed["avail_bbl"])

    def test_shore_loop_opt_out_and_minimum_use_with_shared_supply(self):
        plan = _shore_loop_plan()
        plan["feeds"][0]["min_use_bbl"] = 3500
        result = pooling.optimize_staged_plan(plan, objective="min_giveaway")["optimized"]
        self.assertTrue(result["feasible"])
        self.assertEqual(result["flows"]["draws"], [])
        self.assertEqual(sum(result["flows"]["bypass"][0]), 3500)
        self.assertEqual(result["summary"]["total_transfer_cost"], 0)
        plan["feeds"][0]["allow_bypass"] = False
        self.assertFalse(pooling.optimize_staged_plan(plan)["optimized"]["feasible"])
        plan["feeds"][1]["allow_bypass"] = False
        with self.assertRaisesRegex(ValueError, "shore looping"):
            pooling.optimize_staged_plan(plan)

    def test_unpriced_selection_optimizes_mixed_routes_from_scratch(self):
        plan = _multi_sulfur_campaign_plan()
        plan.pop("flows")
        for feed in plan["feeds"]:
            feed.pop("allow_bypass")
            feed.pop("cost_per_bbl")
        for pool in plan["pools"]:
            pool.pop("opening_cost_per_bbl")
        for pr in plan["parcels"]:
            pr.pop("sell_price_per_bbl")
        result = pooling.optimize_staged_plan(plan, objective="min_giveaway")["optimized"]
        flows = result["flows"]
        self.assertGreater(sum(map(sum, flows["bypass"])), 0)
        self.assertGreater(sum(map(sum, flows["draws"])), 0)
        replay = pooling.evaluate_staged_plan({**plan, "flows": flows})
        self.assertTrue(replay["feasible"], replay["ledger_issues"])
        self.assertEqual(replay["summary"]["feasible_parcel_count"], 3)
        for i, feed in enumerate(plan["feeds"]):
            self.assertLessEqual(sum(flows["receipts"][i]) + sum(flows["bypass"][i]), feed["avail_bbl"])

    def test_existing_tank_stock_can_be_optimized_without_incoming_parcels(self):
        plan = _two_tank_plan(max_s=0.65)
        plan.pop("flows")
        plan["feeds"] = []
        plan["parcel"]["target_total_bbl"] = 6000
        result = pooling.optimize_staged_plan(plan, objective="min_giveaway")["optimized"]
        self.assertTrue(result["feasible"])
        self.assertEqual(result["flows"]["draws"], [[3000], [3000]])

    def test_equal_proportion_mixing_matches_exact_sulfur_and_inventory(self):
        # All 4,000 bbl cutter into Tank A (25% drawn) -> only 1,000 bbl reaches ship => S = 0.575% (FAILS <= 0.55%)
        ev_a = pooling.evaluate_staged_plan(_two_tank_plan(4000, 0, max_s=0.55))
        self.assertFalse(ev_a["feasible"])
        self.assertEqual(ev_a["ledger_issues"], [])
        self.assertEqual(ev_a["off_spec_count"], 1)
        self.assertAlmostEqual(ev_a["parcel"]["headline"]["sulfur"], 0.575, places=3)
        self.assertAlmostEqual(ev_a["summary"]["total_ending_bbl"], 20000.0, places=1)
        self.assertAlmostEqual(ev_a["summary"]["total_transfer_cost"], 10000.0, places=2)  # $0.50 * 20,000 once!

        # All 4,000 bbl cutter into Tank B (75% drawn) -> 3,000 bbl reaches ship => S = 0.525% (PASSES <= 0.55%)
        ev_b = pooling.evaluate_staged_plan(_two_tank_plan(0, 4000, max_s=0.55))
        self.assertTrue(ev_b["feasible"])
        self.assertAlmostEqual(ev_b["parcel"]["headline"]["sulfur"], 0.525, places=3)
        # Verify equal proportion in Tank B: 20% cutter in both draw (3,000 bbl) and ending stock (1,000 bbl)
        b_shares = {s["id"]: s for s in ev_b["pools"][1]["source_shares"]}
        self.assertAlmostEqual(b_shares["cutter"]["share_pct"], 20.0, places=2)
        self.assertAlmostEqual(b_shares["cutter"]["in_draw_bbl"], 3000.0, places=1)
        self.assertAlmostEqual(b_shares["cutter"]["in_ending_bbl"], 1000.0, places=1)

    def test_joint_optimizer_routes_cutter_into_high_draw_tank_and_beats_desk_plan(self):
        # Start from infeasible desk plan (all cutter wrongly placed in Tank A) with tight 0.535% S cap
        desk = _two_tank_plan(4000, 0, max_s=0.535)
        res = pooling.optimize_staged_plan(desk, objective="max_margin")
        self.assertFalse(res["desk"]["feasible"])
        self.assertTrue(res["optimized"]["feasible"])
        self.assertLessEqual(res["optimized"]["parcel"]["headline"]["sulfur"], 0.5351)
        # Optimizer should route cutter into Tank B (where 75% reaches the ship) rather than Tank A!
        opt_rec = res["optimized"]["flows"]["receipts"]
        self.assertGreater(opt_rec[0][1], opt_rec[0][0])
        self.assertIsNotNone(res["direct_benchmark"])
        self.assertIsNotNone(res["deltas"])

    def test_ledger_enforces_availability_safe_fill_bypass_and_drain_floor(self):
        bad = _two_tank_plan(3000, 2500)  # 5,500 > 4,000 avail!
        bad["flows"]["bypass"] = [500, 0]  # bypass not allowed!
        bad["flows"]["draws"] = [19000, 19500]  # exceeds drawable & max_draw & exact parcel target!
        bad["parcel"]["model_config"]["drain_floor_mode"] = "min_circ"
        ev = pooling.evaluate_staged_plan(bad)
        self.assertFalse(ev["feasible"])
        joined = "\n".join(ev["ledger_issues"])
        self.assertIn("exceeds available supply", joined)
        self.assertIn("direct bypass", joined)
        self.assertIn("min circulation", joined)

    def test_intermediate_pool_compatibility_risk_screened_per_tank(self):
        # Paraffinic waxy stream mixed into asphaltenic opening heel creates HIGH compat risk in Tank A!
        plan = _two_tank_plan(0, 0, max_s=0.65)
        plan["feeds"][0]["solvency_role"] = "paraffinic"
        plan["pools"][0]["opening_solvency_role"] = "asphaltenic"
        plan["flows"]["receipts"] = [[4000, 0], [11000, 15000]]
        ev = pooling.evaluate_staged_plan(plan)
        self.assertEqual(ev["pools"][0]["compatibility_risk"], "high")
        self.assertIn("Tank A", ev["high_compat_pools"])

    def test_multi_parcel_equal_proportion_and_shared_drawable_cap(self):
        plan = _multi_sulfur_campaign_plan()
        ev = pooling.evaluate_staged_plan(plan)
        self.assertEqual(len(ev["parcels"]), 3)
        self.assertEqual(ev["summary"]["parcel_count"], 3)
        self.assertAlmostEqual(ev["summary"]["parcel_gross_bbl"], 90000.0, places=1)

        # Verify equal-proportion mixing across multiple sister parcel draws from Intermediate-S Tank (pool 1):
        # Pool 1 draws [4000, 19000, 5000] = 28000 total out of 42000 post-receipt, leaving 14000 ending stock.
        mid_pool = ev["pools"][1]
        self.assertAlmostEqual(mid_pool["post_receipt_gross_bbl"], 42000.0, places=1)
        self.assertAlmostEqual(mid_pool["draw_bbl"], 28000.0, places=1)
        self.assertAlmostEqual(mid_pool["ending_bbl"], 14000.0, places=1)
        for sh in mid_pool["source_shares"]:
            frac = sh["share_pct"] / 100.0
            for j, y_val in enumerate([4000.0, 19000.0, 5000.0]):
                self.assertAlmostEqual(sh["in_draws_by_parcel_bbl"][j], frac * y_val, delta=5.0)
            self.assertAlmostEqual(
                sum(sh["in_draws_by_parcel_bbl"]) + sh["in_ending_bbl"],
                sh["in_tank_bbl"],
                delta=5.0,
            )

        # Now over-commit Low-S Tank across VLSFO + 1.0% S parcels (each < drawable individually, sum > drawable)
        over = copy.deepcopy(plan)
        # Low-S post-receipt = 12k + 24k = 36k, drawable = 33.5k; set draws to 25k + 12k = 37k (> 33.5k!)
        over["flows"]["draws"][0] = [25000, 12000, 0]
        over["flows"]["draws"][1] = [5000, 11000, 5000]
        ev_over = pooling.evaluate_staged_plan(over)
        self.assertFalse(ev_over["feasible"])
        self.assertTrue(any("total draw" in m and "exceeds drawable" in m for m in ev_over["ledger_issues"]))

    def test_multi_parcel_joint_optimizer_solves_05_10_hsfo_and_niche_custom_specs(self):
        plan = _multi_sulfur_campaign_plan()
        # Also add a 4th niche 0.80% S custom contract parcel (8,000 bbl) while trimming HSFO to 27,000 bbl
        plan["parcels"][2]["target_total_bbl"] = 27000
        plan["parcels"].append({
            "id": "parcel_custom_08",
            "name": "Niche 0.80% S Industrial Parcel",
            "volume_mode": "exact",
            "target_total_bbl": 8000,
            "spec_profile": "CUSTOM",
            "custom_limits": {"sulfur": {"max": 0.80}, "visc50": {"max": 280}},
            "sell_price_per_bbl": 71.5,
        })
        plan["flows"]["draws"] = [
            [24000, 4000, 0, 2000],
            [6000, 19000, 0, 6000],
            [0, 2000, 27000, 0],
        ]
        plan["flows"]["bypass"] = [[0, 0, 0, 0] for _ in range(3)]

        res = pooling.optimize_staged_plan(plan, objective="max_margin")
        self.assertFalse(res["desk"]["feasible"], "Contaminated desk split should fail tight 0.50% / 0.80% S specs")
        opt = res["optimized"]
        self.assertTrue(opt["feasible"], f"Expected feasible 4-parcel optimum, got issues: {opt['ledger_issues']} / {[p['issues'] for p in opt['parcels']]}")
        self.assertEqual(opt["summary"]["feasible_parcel_count"], 4)
        self.assertAlmostEqual(opt["summary"]["parcel_gross_bbl"], 90000.0, places=1)

        # Check every outgoing parcel's sulfur cap individually!
        p_by_id = {p["id"]: p for p in opt["parcels"]}
        self.assertLessEqual(p_by_id["parcel_vlsfo"]["headline"]["sulfur"], 0.5001)
        self.assertLessEqual(p_by_id["parcel_custom_08"]["headline"]["sulfur"], 0.8001)
        self.assertLessEqual(p_by_id["parcel_eca10"]["headline"]["sulfur"], 1.0001)
        self.assertLessEqual(p_by_id["parcel_hsfo"]["headline"]["sulfur"], 3.5001)

        # Single-ledger feed conservation & shared pool drawable checks
        opt_flows = opt["flows"]
        for i, f in enumerate(plan["feeds"]):
            used = sum(opt_flows["receipts"][i]) + sum(opt_flows["bypass"][i])
            self.assertLessEqual(used, f["avail_bbl"] + 1e-3)
        for l, pr_pool in enumerate(opt["pools"]):
            self.assertLessEqual(sum(opt_flows["draws"][l]), pr_pool["drawable_bbl"] + 1e-3)

        # Direct benchmark should also cover all 4 parcels
        self.assertIsNotNone(res["direct_benchmark"])
        self.assertEqual(len(res["direct_benchmark"]["parcels"]), 4)
        for route in (res["desk"], opt, res["direct_benchmark"]):
            totals = route.get("summary", route)
            self.assertIsNotNone(totals["total_margin"])
            self.assertAlmostEqual(totals["total_margin"], sum(p["total_margin"] for p in route["parcels"]), places=2)
            self.assertAlmostEqual(totals["margin_per_bbl"], totals["total_margin"] / totals["parcel_net_bbl"], places=4)
        self.assertAlmostEqual(res["deltas"]["total_margin"],
                               opt["summary"]["total_margin"] - res["desk"]["summary"]["total_margin"], places=2)


class StagedPoolingApiTests(unittest.TestCase):
    def setUp(self):
        from unittest.mock import patch

        tmp = tempfile.TemporaryDirectory(prefix="fot_staged_test_")
        self.addCleanup(tmp.cleanup)
        p = Path(tmp.name)
        self.db_path = p / "staged_test.db"
        env = patch.dict(os.environ, {
            "FOT_HOME": str(p / "home"),
            "FOT_DB_PATH": str(self.db_path),
            "FOT_CLOUD_ROOT": str(p / "cloud"),
            "FOT_NO_AUTO_BACKUP": "1",
            "FOT_TODAY": "2026-12-10",
        })
        env.start()
        self.addCleanup(env.stop)
        old = db._active_path
        db.set_active_path(self.db_path)
        self.addCleanup(setattr, db, "_active_path", old)
        client_cm = TestClient(api.app)
        self.client = client_cm.__enter__()
        self.addCleanup(client_cm.__exit__, None, None, None)

    def test_shore_loop_saves_only_outgoings_and_reserves_sister_parcel_volumes(self):
        plan = _shore_loop_plan()
        result = self.client.post("/api/charybdis/staged/optimize", json=plan).json()["optimized"]
        self.assertTrue(result["feasible"])
        plan["flows"] = result["flows"]
        plan["pools"] = _two_tank_plan()["pools"]  # selected but untouched
        save = "/api/charybdis/staged/materialize"
        plan["feeds"][0]["allow_bypass"] = False
        self.assertEqual(self.client.post(save, json=plan).status_code, 422)
        del plan["feeds"][0]["allow_bypass"]
        res = self.client.post(save, json=plan)
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json()["intermediates"], [])
        saved = res.json()["parcel_blends"]
        self.assertEqual(len(saved), 2)
        for j, parcel in enumerate(saved):
            components = parcel["raw_components"]
            self.assertEqual(len(components), 2)
            for i, feed in enumerate(plan["feeds"]):
                c = next(c for c in components if c["label"] == feed["label"] + " (Shore loop)")
                self.assertEqual(c["max_bbl"], feed["avail_bbl"] - plan["flows"]["bypass"][i][1-j])

    def test_staged_evaluate_optimize_and_materialize_linked_blends(self):
        plan = _two_tank_plan(4000, 0, max_s=0.54)

        r_ev = self.client.post("/api/charybdis/staged/evaluate", json=plan)
        self.assertEqual(r_ev.status_code, 200, r_ev.text)
        self.assertFalse(r_ev.json()["feasible"])

        r_opt = self.client.post("/api/charybdis/staged/optimize", json={**plan, "objective": "max_margin"})
        self.assertEqual(r_opt.status_code, 200, r_opt.text)
        opt_body = r_opt.json()
        self.assertTrue(opt_body["optimized"]["feasible"])

        # Materialize the optimized staged plan into linked saved blends!
        opt_plan = {**plan, "flows": opt_body["optimized"]["flows"]}
        r_mat = self.client.post("/api/charybdis/staged/materialize", json=opt_plan)
        self.assertEqual(r_mat.status_code, 200, r_mat.text)
        mat = r_mat.json()
        self.assertEqual(len(mat["intermediates"]), 2)
        parcel = mat["parcel_blend"]
        self.assertEqual(parcel["blend_mode"], "inline_out")
        inter_ids = {x["id"] for x in mat["intermediates"]}
        linked_ids = {c["source_blend_id"] for c in parcel["raw_components"] if c.get("source_blend_id")}
        self.assertTrue(linked_ids.issubset(inter_ids))
        self.assertGreaterEqual(len(linked_ids), 1)
        for c in parcel["raw_components"]:
            if c.get("source_blend_id"):
                self.assertIsNotNone(c.get("source_forecast_id"))
                self.assertIsNotNone(c.get("max_bbl"))
                self.assertGreater(float(c["max_bbl"]), 0.0)

    def test_multi_parcel_api_optimize_and_materialize_creates_all_outgoing_blends(self):
        plan = _multi_sulfur_campaign_plan()
        r_opt = self.client.post("/api/charybdis/staged/optimize", json={**plan, "objective": "max_margin"})
        self.assertEqual(r_opt.status_code, 200, r_opt.text)
        opt_body = r_opt.json()
        self.assertTrue(opt_body["optimized"]["feasible"])
        self.assertEqual(len(opt_body["optimized"]["parcels"]), 3)

        opt_plan = {**plan, "flows": opt_body["optimized"]["flows"]}
        r_mat = self.client.post("/api/charybdis/staged/materialize", json=opt_plan)
        self.assertEqual(r_mat.status_code, 200, r_mat.text)
        mat = r_mat.json()
        self.assertEqual(len(mat["intermediates"]), 3)
        self.assertEqual(len(mat["parcel_blends"]), 3)

        inter_ids = {x["id"] for x in mat["intermediates"]}
        profiles = [pb["spec_profile"] for pb in mat["parcel_blends"]]
        self.assertEqual(profiles, ["USGC_MF_05", "USGC_NO6_10", "USGC_HSFO"])
        for pb in mat["parcel_blends"]:
            self.assertEqual(pb["blend_mode"], "inline_out")
            linked = [c for c in pb["raw_components"] if c.get("source_blend_id")]
            self.assertGreaterEqual(len(linked), 1)
            for c in linked:
                self.assertIn(c["source_blend_id"], inter_ids)
                self.assertIsNotNone(c["source_forecast_id"])


if __name__ == "__main__":
    unittest.main()
