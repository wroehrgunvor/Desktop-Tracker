"""
HTTP JSON API + Static Web Application Server for BOSTCO Map.
100% Python 3.14 standard library (sqlite3 + http.server) — zero external dependencies.
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from db import CORRIDOR_CATALOG, get_connection, init_db
from engine import (
    build_portal_orders_rollup,
    compute_congestion_thermometer,
    evaluate_schedule_and_lockouts,
)
from ingest import (
    import_line_segment_csv_text,
    import_nomination_csv_text,
    seed_initial_data_if_empty,
)

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"


def load_full_state() -> dict[str, Any]:
    conn = get_connection()
    try:
        corridor_rows = [dict(r) for r in conn.execute("SELECT * FROM corridors").fetchall()]
        for c in corridor_rows:
            c["shared_nodes"] = json.loads(c.pop("shared_nodes_json") or "[]")
        corridors_by_id = {c["corridor_id"]: c for c in corridor_rows}

        tank_rows = [dict(r) for r in conn.execute("SELECT * FROM tanks ORDER BY is_active_lease DESC, shell_capacity_bbl DESC, tank_id").fetchall()]
        for t in tank_rows:
            t["allowed_corridors"] = json.loads(t.pop("allowed_corridors_json") or "[]")

        planned_rows = [dict(r) for r in conn.execute("SELECT * FROM planned_movements ORDER BY planned_start_iso, id").fetchall()]
        matched_noms_by_order = {
            int(m["matched_order_nbr"]): {
                "id": m["id"],
                "conveyance_name": m["conveyance_name"],
                "counterparty": m["counterparty"],
                "volume_bbl": m["volume_bbl"],
            }
            for m in planned_rows
            if m.get("matched_order_nbr")
        }

        event_rows = [dict(r) for r in conn.execute("SELECT * FROM line_segment_events ORDER BY event_iso, order_nbr, order_sequence_nbr, id").fetchall()]
        portal_orders = build_portal_orders_rollup(event_rows, corridors_by_id, matched_noms_by_order)
        congestion = compute_congestion_thermometer(portal_orders)
        schedule_eval = evaluate_schedule_and_lockouts(tank_rows, corridors_by_id, planned_rows)

        incidents = [dict(r) for r in conn.execute("SELECT * FROM delay_incidents ORDER BY id DESC").fetchall()]
        imports = [dict(r) for r in conn.execute("SELECT * FROM import_batches ORDER BY id DESC LIMIT 30").fetchall()]

        # Corridor historical counts (Oct vs Nov vs Other)
        corridor_stats: dict[str, dict[str, Any]] = {
            cid: {"corridor_id": cid, "total_orders": 0, "oct_orders": 0, "nov_orders": 0, "other_orders": 0, "last_close_iso": ""}
            for cid in corridors_by_id
        }
        for o in portal_orders:
            cid = o["corridor_id"]
            st = corridor_stats.setdefault(
                cid, {"corridor_id": cid, "total_orders": 0, "oct_orders": 0, "nov_orders": 0, "other_orders": 0, "last_close_iso": ""}
            )
            st["total_orders"] += 1
            if o["month_key"].endswith("-10"):
                st["oct_orders"] += 1
            elif o["month_key"].endswith("-11"):
                st["nov_orders"] += 1
            else:
                st["other_orders"] += 1
            if o["closeout_iso"] > st["last_close_iso"]:
                st["last_close_iso"] = o["closeout_iso"]

        return {
            "corridors": corridor_rows,
            "corridor_stats": corridor_stats,
            "tanks": tank_rows,
            "portal_orders": portal_orders,
            "raw_event_count": len(event_rows),
            "congestion": congestion,
            "movements": schedule_eval["movements"],
            "alerts": schedule_eval["alerts"],
            "throughput": schedule_eval["throughput"],
            "tank_projections": schedule_eval["tank_projections"],
            "incidents": incidents,
            "imports": imports,
        }
    finally:
        conn.close()


class BostcoRequestHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args: Any) -> None:
        # Quiet clean logging
        pass

    def _send_json(self, payload: Any, status: int = HTTPStatus.OK) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length <= 0:
            return {}
        raw = self.rfile.read(length).decode("utf-8", errors="replace")
        return json.loads(raw) if raw else {}

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/api/state":
            self._send_json(load_full_state())
            return

        if path == "/api/templates/nominations.csv":
            csv_sample = (
                "conveyance_name,counterparty,mode,direction,tank_id,target_tank_id,corridor_id,"
                "volume_bbl,grade,h2s_vapor_ppm,tender_iso,planned_start_iso,railcar_count,status,notes\n"
                "KIRBY 29100,Bunker One,barge,outbound,200-3,,BD1A,32000,VLSFO,3.5,2026-12-04T06:00,2026-12-04T08:00,0,planned,Sample outbound VLSFO barge\n"
                "MMLP 340/341,Marathon,barge,inbound,100-16,,BD1B,50000,HSRMG 380,8.0,2026-12-05T10:00,2026-12-05T14:00,0,planned,<=10 ppm H2S spec clear\n"
                "UP UNIT 12,Whytecliff,rail,inbound,30-1,,RAIL_RC,7800,HSFO,4.0,2026-12-07T07:00,2026-12-07T09:00,12,planned,Weekday M-F rail slot\n"
            ).encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/csv; charset=utf-8")
            self.send_header("Content-Disposition", 'attachment; filename="gunvor_nominations_template.csv"')
            self.send_header("Content-Length", str(len(csv_sample)))
            self.end_headers()
            self.wfile.write(csv_sample)
            return

        # Serve static files
        rel = "index.html" if path in ("/", "") else path.lstrip("/")
        file_path = (STATIC_DIR / rel).resolve()
        if not str(file_path).startswith(str(STATIC_DIR.resolve())) or not file_path.is_file():
            file_path = STATIC_DIR / "index.html"

        if not file_path.is_file():
            self.send_error(HTTPStatus.NOT_FOUND, "Static UI not found")
            return

        ctype, _ = mimetypes.guess_type(str(file_path))
        data = file_path.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", f"{ctype or 'application/octet-stream'}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path

        try:
            data = self._read_json_body()

            if path == "/api/import/line-segments":
                csv_text = data.get("csv_text") or ""
                filename = data.get("filename") or "Line_Segment_Upload.csv"
                res = import_line_segment_csv_text(csv_text, filename)
                self._send_json({"ok": True, "import_result": res, "state": load_full_state()})
                return

            if path == "/api/import/nominations":
                csv_text = data.get("csv_text") or ""
                filename = data.get("filename") or "Gunvor_Nominations.csv"
                res = import_nomination_csv_text(csv_text, filename)
                self._send_json({"ok": True, "import_result": res, "state": load_full_state()})
                return

            if path == "/api/movements":
                c_map = {c["corridor_id"]: c for c in CORRIDOR_CATALOG}
                corridor_id = data.get("corridor_id") or "BD1A"
                c_meta = c_map.get(corridor_id, c_map["BD1A"])
                vol = abs(float(data.get("volume_bbl") or 0))
                rate = c_meta["default_pump_rate_bbl_hr"] or 3000.0

                pump_hrs = float(data["est_pump_hrs"]) if data.get("est_pump_hrs") not in (None, "") else round(max(1.5, vol / rate), 1)
                strip_hrs = float(data["est_strip_hrs"]) if data.get("est_strip_hrs") not in (None, "") else float(c_meta["default_strip_hrs"])
                verify_hrs = float(data["est_verify_hrs"]) if data.get("est_verify_hrs") not in (None, "") else float(c_meta["default_verify_hrs"])

                direction = data.get("direction") or "inbound"
                counts_in = 1 if direction in ("inbound", "internal") else 0
                pred_raw = data.get("predecessor_id")
                pred_id = int(pred_raw) if pred_raw not in (None, "", 0, "0") else None
                ord_raw = data.get("matched_order_nbr")
                ord_nbr = int(ord_raw) if ord_raw not in (None, "", 0, "0") else None

                conn = get_connection()
                try:
                    if data.get("id"):
                        conn.execute(
                            """
                            UPDATE planned_movements SET
                                conveyance_name=?, counterparty=?, mode=?, direction=?,
                                tank_id=?, target_tank_id=?, corridor_id=?, volume_bbl=?,
                                grade=?, h2s_vapor_ppm=?, tender_iso=?, planned_start_iso=?,
                                est_pump_hrs=?, est_strip_hrs=?, est_verify_hrs=?,
                                backload_first=?, multi_grade=?, railcar_count=?,
                                predecessor_id=?, matched_order_nbr=?, counts_prepaid_inbound=?,
                                status=?, notes=?
                            WHERE id=?
                            """,
                            (
                                (data.get("conveyance_name") or "Unnamed Move").strip(),
                                (data.get("counterparty") or "").strip(),
                                data.get("mode") or c_meta["mode"],
                                direction,
                                data.get("tank_id") or "200-3",
                                data.get("target_tank_id") or "",
                                corridor_id,
                                vol,
                                (data.get("grade") or "VLSFO").strip(),
                                float(data.get("h2s_vapor_ppm") or 0),
                                data.get("tender_iso") or data.get("planned_start_iso") or "",
                                data.get("planned_start_iso") or "",
                                pump_hrs,
                                strip_hrs,
                                verify_hrs,
                                1 if data.get("backload_first") else 0,
                                1 if data.get("multi_grade") else 0,
                                int(data.get("railcar_count") or 0),
                                pred_id,
                                ord_nbr,
                                counts_in,
                                data.get("status") or "planned",
                                (data.get("notes") or "").strip(),
                                int(data["id"]),
                            ),
                        )
                    else:
                        conn.execute(
                            """
                            INSERT INTO planned_movements (
                                conveyance_name, counterparty, mode, direction,
                                tank_id, target_tank_id, corridor_id, volume_bbl,
                                grade, h2s_vapor_ppm, tender_iso, planned_start_iso,
                                est_pump_hrs, est_strip_hrs, est_verify_hrs,
                                backload_first, multi_grade, railcar_count,
                                predecessor_id, matched_order_nbr, counts_prepaid_inbound,
                                status, notes
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                (data.get("conveyance_name") or "Unnamed Move").strip(),
                                (data.get("counterparty") or "").strip(),
                                data.get("mode") or c_meta["mode"],
                                direction,
                                data.get("tank_id") or "200-3",
                                data.get("target_tank_id") or "",
                                corridor_id,
                                vol,
                                (data.get("grade") or "VLSFO").strip(),
                                float(data.get("h2s_vapor_ppm") or 0),
                                data.get("tender_iso") or data.get("planned_start_iso") or "",
                                data.get("planned_start_iso") or "",
                                pump_hrs,
                                strip_hrs,
                                verify_hrs,
                                1 if data.get("backload_first") else 0,
                                1 if data.get("multi_grade") else 0,
                                int(data.get("railcar_count") or 0),
                                pred_id,
                                ord_nbr,
                                counts_in,
                                data.get("status") or "planned",
                                (data.get("notes") or "").strip(),
                            ),
                        )
                    conn.commit()
                finally:
                    conn.close()

                self._send_json({"ok": True, "state": load_full_state()})
                return

            if path == "/api/movements/delete":
                move_id = int(data["id"])
                conn = get_connection()
                try:
                    conn.execute("UPDATE planned_movements SET predecessor_id=NULL WHERE predecessor_id=?", (move_id,))
                    conn.execute("DELETE FROM planned_movements WHERE id=?", (move_id,))
                    conn.commit()
                finally:
                    conn.close()
                self._send_json({"ok": True, "state": load_full_state()})
                return

            if path == "/api/orders/match":
                order_nbr = int(data["order_nbr"])
                nom_raw = data.get("movement_id")
                conn = get_connection()
                try:
                    conn.execute("UPDATE planned_movements SET matched_order_nbr=NULL WHERE matched_order_nbr=?", (order_nbr,))
                    if nom_raw not in (None, "", 0, "0"):
                        conn.execute("UPDATE planned_movements SET matched_order_nbr=? WHERE id=?", (order_nbr, int(nom_raw)))
                    conn.commit()
                finally:
                    conn.close()
                self._send_json({"ok": True, "state": load_full_state()})
                return

            if path == "/api/tanks/update":
                tank_id = data["tank_id"]
                stock = max(0.0, float(data.get("current_stock_bbl") or 0))
                working = max(0.0, float(data.get("working_capacity_bbl") or 0))
                conn = get_connection()
                try:
                    if working > 0:
                        conn.execute(
                            "UPDATE tanks SET current_stock_bbl=?, working_capacity_bbl=? WHERE tank_id=?",
                            (stock, working, tank_id),
                        )
                    else:
                        conn.execute("UPDATE tanks SET current_stock_bbl=? WHERE tank_id=?", (stock, tank_id))
                    conn.commit()
                finally:
                    conn.close()
                self._send_json({"ok": True, "state": load_full_state()})
                return

            if path == "/api/incidents":
                conn = get_connection()
                try:
                    conn.execute(
                        """
                        INSERT INTO delay_incidents (
                            date_window, movement_title, matched_orders, tanks_involved,
                            corridor_id, primary_cause, wait_days, nomination_iso,
                            response_iso, h2s_ppm, summary, planning_rule
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            (data.get("date_window") or "").strip(),
                            (data.get("movement_title") or "New Hold").strip(),
                            (data.get("matched_orders") or "").strip(),
                            (data.get("tanks_involved") or "").strip(),
                            (data.get("corridor_id") or "").strip(),
                            (data.get("primary_cause") or "terminal_qa").strip(),
                            float(data.get("wait_days") or 0),
                            (data.get("nomination_iso") or "").strip(),
                            (data.get("response_iso") or "").strip(),
                            float(data["h2s_ppm"]) if data.get("h2s_ppm") not in (None, "") else None,
                            (data.get("summary") or "").strip(),
                            (data.get("planning_rule") or "").strip(),
                        ),
                    )
                    conn.commit()
                finally:
                    conn.close()
                self._send_json({"ok": True, "state": load_full_state()})
                return

            self._send_json({"ok": False, "error": f"Unknown endpoint: {path}"}, status=HTTPStatus.NOT_FOUND)
        except Exception as exc:
            self._send_json({"ok": False, "error": str(exc)}, status=HTTPStatus.BAD_REQUEST)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the BOSTCO Map local web server.")
    parser.add_argument("--host", default="127.0.0.1", help="Bind address (default 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8765, help="Port (default 8765)")
    parser.add_argument("--no-browser", action="store_true", help="Do not auto-open web browser on launch")
    args = parser.parse_args()

    init_db()
    seed_initial_data_if_empty()

    url = f"http://{args.host}:{args.port}"
    server = ThreadingHTTPServer((args.host, args.port), BostcoRequestHandler)
    print(f"BOSTCO Map running at {url}  (SQLite DB: data/bostco.db)")
    print("Press Ctrl+C to stop.")

    if not args.no_browser:
        webbrowser.open(url)

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down BOSTCO Map server.")
        server.server_close()


if __name__ == "__main__":
    main()
